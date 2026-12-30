"""CLI: py extract.py — playlists.txt → tracks_all.json.

Нужен не-RU IP (web-player credentials spotapi добываются с open.spotify.com).
Своего developer-ключа не требуется."""
import sys
from pathlib import Path

from spotify_rescue.config import load_config
from spotify_rescue.extractor import extract_playlists

BASE = Path(__file__).parent
load_config(BASE)
urls = [l.strip() for l in open(BASE / 'playlists.txt', encoding='utf-8-sig') if l.strip()]


def on_event(ev):
    t = ev['type']
    if t == 'pl_done':
        print(f"{ev['i']:02d} {ev['name']}: {ev['rows']} items -> {ev['uniq']} unique tracks",
              flush=True)
    elif t == 'pl_fail':
        print(f"{ev['i']:02d} {ev['url']} FAILED: {ev['error']}", file=sys.stderr, flush=True)


res = extract_playlists(urls, BASE, on_event)
print('TOTAL tracks:', res['total'])
if res['errors']:
    print(f"FAILED playlists: {len(res['errors'])}", file=sys.stderr)
    if not res['tracks']:
        print('tracks_all.json НЕ перезаписан (ни один плейлист не извлёкся) — '
              'скорее всего нужен не-RU IP', file=sys.stderr)