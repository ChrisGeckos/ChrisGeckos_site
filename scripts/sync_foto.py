#!/usr/bin/env python3
"""
Sincronizza le foto degli esemplari: legge l'elenco dall'app web (la stessa usata dal sito),
scarica da Google Drive le foto nuove, le ridimensiona, le converte in WebP e le salva in foto/.
Le foto di esemplari non più presenti nell'elenco vengono rimosse da foto/.
Non modifica nulla su Drive (solo lettura).
"""
import io, json, os, re, sys, time
from pathlib import Path
import requests
from PIL import Image, ImageOps

API_URL = os.environ.get('ANIMALI_API_URL', 'https://script.google.com/macros/s/AKfycbzdkyKNjGa-nwdOid3cZEXq5MA5u4cowFNmelpje8W1LxxboSCAX77CADSUmHy12get/exec')
# Miniatura grande richiesta a Drive (il file originale può pesare diversi MB)
DRIVE_URLS = [
    os.environ.get('DRIVE_THUMB_URL', 'https://drive.google.com/thumbnail?id={id}&sz=w1600'),
    os.environ.get('DRIVE_ALT_URL', 'https://lh3.googleusercontent.com/d/{id}=w1600'),
]
OUT = Path(os.environ.get('OUT_DIR', 'foto'))
MAX_SIDE = int(os.environ.get('MAX_SIDE', '1200'))     # lato massimo in pixel
QUALITY = int(os.environ.get('WEBP_QUALITY', '80'))
MANIFEST = OUT / 'manifest.json'
API_TRIES = int(os.environ.get('API_TRIES', '3'))                   # tentativi verso l'app web del foglio
API_READ_TIMEOUT = int(os.environ.get('API_READ_TIMEOUT', '240'))   # secondi di attesa per ogni risposta (lo script di Drive a volte è lento)
RETRY_PAUSE = int(os.environ.get('RETRY_PAUSE', '20'))              # pausa tra un tentativo e il successivo (si allunga a ogni volta)
SNAPSHOT = OUT / 'animali.json'   # copia dell'elenco esemplari: il sito la legge subito, poi la confronta con il foglio dal vivo
FORCE = os.environ.get('FORCE', '0') == '1'   # 1 = riscarica e sostituisce tutte le foto, anche se l'ID su Drive non è cambiato


def safe_name(cod):
    # Deve restare identica alla funzione photoFileName() di script.js
    return re.sub(r'[^A-Za-z0-9\-]+', '_', str(cod)).strip('_')


def get(url, tries=3):
    for i in range(tries):
        try:
            r = requests.get(url, timeout=60, headers={'User-Agent': 'ChrisGeckos-sync/1.0'})
            if r.status_code == 200 and r.content:
                return r.content
        except requests.RequestException:
            pass
        time.sleep(2 * (i + 1))
    return None


def download(drive_id):
    for tpl in DRIVE_URLS:
        data = get(tpl.format(id=drive_id))
        if not data:
            continue
        try:
            im = Image.open(io.BytesIO(data)); im.load()
            return im
        except Exception:
            continue   # non è un'immagine (pagina di errore di Drive)
    return None


def to_webp(im, path):
    im = ImageOps.exif_transpose(im)
    if im.mode not in ('RGB', 'RGBA'):
        im = im.convert('RGB')
    im.thumbnail((MAX_SIDE, MAX_SIDE), Image.LANCZOS)
    path.parent.mkdir(parents=True, exist_ok=True)
    im.save(path, 'WEBP', quality=QUALITY, method=6)


def fetch_api():
    """Chiede l'elenco all'app web del foglio, riprovando se è lenta o non risponde."""
    for n in range(1, API_TRIES + 1):
        t0 = time.time()
        try:
            r = requests.get(API_URL, timeout=(15, API_READ_TIMEOUT), headers={'User-Agent': 'ChrisGeckos-sync/1.0'})
            r.raise_for_status()
            data = r.json()
            if data.get('ok') and isinstance(data.get('animali'), list):
                print(f'Elenco ricevuto al tentativo {n} in {time.time() - t0:.0f} s ({len(data["animali"])} esemplari).')
                return data
            err = 'risposta non valida: ' + str(data)[:200]
        except Exception as e:
            err = f'{type(e).__name__}: {str(e)[:200]}'
        print(f'Tentativo {n}/{API_TRIES} non riuscito dopo {time.time() - t0:.0f} s: {err}')
        if n < API_TRIES:
            time.sleep(RETRY_PAUSE * n)
    return None


def main():
    data = fetch_api()
    if data is None:
        print('L\'app web del foglio non ha risposto: nessuna modifica fatta. Si riproverà alla prossima esecuzione.')
        return 1

    OUT.mkdir(parents=True, exist_ok=True)
    manifest = json.loads(MANIFEST.read_text()) if MANIFEST.exists() else {}
    wanted, added, kept, failed = {}, [], 0, []
    for a in data['animali']:
        cod = str(a.get('cod', '')).strip()
        if not cod:
            continue
        for i, fid in enumerate(a.get('foto') or []):
            name = safe_name(cod) + ('' if i == 0 else f'_{i + 1}') + '.webp'
            wanted[name] = fid
            if not FORCE and manifest.get(name) == fid and (OUT / name).exists():
                kept += 1; continue
            im = download(fid)
            if im is None:
                failed.append(name)
                if name in manifest:                 # si tiene la vecchia versione, se c'è
                    wanted[name] = manifest[name]
                continue
            to_webp(im, OUT / name); added.append(name)

    removed = []
    for f in OUT.glob('*.webp'):
        if f.name not in wanted:
            f.unlink(); removed.append(f.name)
    # in caso di errore il file resta fuori dal manifest, così al prossimo giro si riprova
    new_manifest = {n: fid for n, fid in wanted.items() if (OUT / n).exists()}
    MANIFEST.write_text(json.dumps(new_manifest, indent=1, sort_keys=True))

    if FORCE:
        print('Modalità "ricarica tutto": tutte le foto sono state riscaricate e sostituite.')
    # Copia dell'elenco (stesso formato dell'app web). Si riscrive solo se cambia, per non creare salvataggi inutili.
    snap = json.dumps({'ok': True, 'animali': data['animali']}, ensure_ascii=False, indent=1) + '\n'
    if not SNAPSHOT.exists() or SNAPSHOT.read_text(encoding='utf-8') != snap:
        SNAPSHOT.write_text(snap, encoding='utf-8')
        print('Elenco esemplari aggiornato (foto/animali.json).')
    else:
        print('Elenco esemplari invariato.')

    print(f'Aggiunte/aggiornate: {len(added)} {added}')
    print(f'Già presenti: {kept}')
    print(f'Rimosse (esemplare non più in elenco): {len(removed)} {removed}')
    if failed:
        print(f'Non scaricate (si riproverà): {failed}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
