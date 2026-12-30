"""CLI: py retry_missing.py — добить треки, не скачавшиеся с первого раза.

Ищет по вариантам запросов (без пунктуации, videos вместо songs)."""
import json
from pathlib import Path

from spotify_rescue.config import load_config
from spotify_rescue.retriever import retry_missing

BASE = Path(__file__).parent
cfg = load_config(BASE)
tracks = json.loads(cfg.tracks_file.read_text(encoding='utf-8'))


def on_event(ev):
    t = ev['type']
    if t == 'missing':
        print('missing:', ev['count'], flush=True)
    elif t == 'track':
        print(f"{ev['playlist']} | {ev['query']} | [{ev['filter']}] "
              f"\"{ev['variant']}\" -> {ev['outcome']}", flush=True)
    elif t == 'still_missing':
        print(f"{ev['playlist']} | {ev['query']} | STILL MISSING", flush=True)


results = retry_missing(cfg, tracks, on_event)
still = [r for r in results if not r['ok']]
print(f'DONE: retry ok={len(results) - len(still)}, still missing={len(still)}')