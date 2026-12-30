"""CLI: py download_all.py — tracks_all.json → плоский music/ + m3u.

Запуск:  python download_all.py            # все плейлисты
         python download_all.py 01 03      # только плейлисты с префиксами 01/03
Переменные окружения (опционально): DL_LIMIT=N, COOKIES=cookies.txt
Остальное — config.json (music_dir, workers, cookies, limit, ffmpeg, deno)."""
import json
import os
import sys
from pathlib import Path

from spotify_rescue.config import load_config
from spotify_rescue.downloader import download_all

BASE = Path(__file__).parent
cfg = load_config(BASE,
                  cookies=os.environ.get('COOKIES', '') or None,
                  limit=int(os.environ.get('DL_LIMIT', '0')) or None)
tracks = json.loads(cfg.tracks_file.read_text(encoding='utf-8'))
only = sys.argv[1:] or None


def on_event(ev):
    t = ev['type']
    if t == 'playlist_start':
        print(f"== {ev['playlist']}: {ev['tracks']} tracks", flush=True)
    elif t == 'progress':
        extra = f" stopped={ev['stopped']}" if ev.get('stopped') else ''
        print(f"[{ev['n']}] ok={ev['ok']} skip={ev['skip']} err={ev['err']}{extra}", flush=True)
    elif t == 'done':
        extra = f" stopped={ev['stopped']}" if ev.get('stopped') else ''
        print(f"DONE in {ev['minutes']:.1f} min: ok={ev['ok']} skip={ev['skip']} "
              f"err={ev['err']}{extra}, m3u written for {len(ev['m3u'])} playlists", flush=True)


download_all(cfg, tracks, only=only, on_event=on_event)