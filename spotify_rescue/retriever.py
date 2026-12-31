"""Добивка: треки, не скачавшиеся с первого раза.

Ищет по вариантам запросов (без пунктуации, videos вместо songs — обычно там
topic-версия того же трека). Dest — канонический stem, как в downloader.
"""
import glob
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from ytmusicapi import YTMusic

from .common import cookie_args, emit, norm
from .library import missing_rows


def variants(row):
    """Варианты (query, filter) для одного трека — от точного к вольному."""
    t, a = row['title'], (row['artists'][0] if row['artists'] else '?')
    t2 = re.sub(r'^\.+|[.?!]+$|^\.{3}', '', t).strip() or t
    out = []
    for q, f in [(f'{a} - {t}', 'songs'), (f'{a} - {t2}', 'songs'),
                 (f'{a} {t2}', 'songs'), (f'{a} {t2}', 'videos'),
                 (t2, 'videos'), (f'{a} - {t}', 'videos')]:
        if (q, f) not in out:
            out.append((q, f))
    return out


def _dl(cfg, vid, row, dest):
    """yt-dlp + ffmpeg для одного videoId в готовый dest. 'ok' / причина."""
    tmp = Path(tempfile.mkdtemp(prefix='miss_'))
    try:
        cmd = [sys.executable, '-m', 'yt_dlp', '-x', '--audio-format', 'mp3',
               '--audio-quality', '0', '--no-playlist', '--js-runtimes', cfg.deno,
               '-o', str(tmp / '%(title)s.%(ext)s'),
               f'https://www.youtube.com/watch?v={vid}']
        cmd += cookie_args(cfg.cookies)
        subprocess.run(cmd, capture_output=True, text=True, encoding='utf-8',
                       errors='replace', timeout=300)
        srcs = [s for s in sorted(glob.glob(str(tmp / '*.*'))) if not s.endswith('.mp3')] \
               or sorted(glob.glob(str(tmp / '*.*')))
        if not srcs:
            return 'no file'
        al = ', '.join(row['artists'])
        subprocess.run([cfg.ffmpeg, '-y', '-i', srcs[0], '-codec:a', 'libmp3lame',
                        '-b:a', '320k', '-metadata', f'title={row["title"]}',
                        '-metadata', f'artist={al}', str(dest)],
                       capture_output=True, timeout=180)
        return 'ok' if dest.exists() else 'ffmpeg fail'
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def retry_missing(cfg, tracks, on_event=None, stop_event=None):
    """Добирает missing-строки. Возвращает [{'playlist','query','ok'}]."""
    yt = YTMusic()
    missing = missing_rows(cfg, tracks)
    emit(on_event, {'type': 'missing', 'count': len(missing)})
    results = []
    n_done = n_ok = 0
    for plname, row, dest in missing:
        if stop_event is not None and stop_event.is_set():
            break
        dest.parent.mkdir(parents=True, exist_ok=True)
        done = False
        for q, f in variants(row):
            try:
                res = yt.search(q, filter=f, limit=5)
            except Exception:
                continue
            nt = norm(row['title'])
            for r in res:
                vid = r.get('videoId')
                if not vid:
                    continue
                dur = r.get('duration_seconds') or 0
                if dur and dur > 900:
                    continue              # микс/подборка — не трек
                rt = norm(r.get('title'))
                if rt == nt or (len(nt) > 4 and (nt in rt or rt in nt)):
                    outcome = _dl(cfg, vid, row, dest)
                    emit(on_event, {'type': 'track', 'playlist': plname,
                                    'query': row['query'], 'filter': f,
                                    'variant': q, 'outcome': outcome})
                    if outcome == 'ok':
                        done = True
                        break
            if done:
                break
        if not done:
            emit(on_event, {'type': 'still_missing', 'playlist': plname,
                            'query': row['query']})
        results.append({'playlist': plname, 'query': row['query'], 'ok': done})
        n_done += 1
        n_ok += 1 if done else 0
        if n_done % 10 == 0:
            emit(on_event, {'type': 'progress', 'n': n_done, 'ok': n_ok,
                            'skip': 0, 'err': n_done - n_ok, 'stopped': 0})
    return results