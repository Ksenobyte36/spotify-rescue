"""Этап 2: tracks_all.json → MP3.

Пайплайн: ytmusicapi (поиск, анонимно) → yt-dlp (аудио) → ffmpeg (mp3 320k +
теги title/artist; album намеренно не пишем — мешает обложкам). Spotify на этом
этапе не нужен. Пул потоков (по умолчанию 4), resume через skip-if-exists.
"""
import glob
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from ytmusicapi import YTMusic

from .common import canonical_stems, cookie_args, emit, is_present, norm, track_key
from .library import rebuild_m3u_all

# Кап длительности результата поиска: треки < 10 мин, 15 мин — с запасом.
# Иначе в fallback/подстроку пролезают часовые миксы и подборки (DXRKS -
# Tokyo Night: 147 MB вместо ~8 MB — 64-минутный микс).
MAX_TRACK_SEC = 900


def _match_video(res, nt, na):
    """Первый результат с точным матчем нормализованных title+artist.
    None, если точного матча нет. Миксы (>MAX_TRACK_SEC) отсеиваются."""
    for r in res:
        vid = r.get('videoId')
        if not vid:
            continue
        dur = r.get('duration_seconds') or 0
        if dur and dur > MAX_TRACK_SEC:
            continue                      # микс/подборка — не трек
        rt = norm(r.get('title'))
        ra = norm(((r.get('artists') or [{}])[0] or {}).get('name'))
        if rt == nt and (not na or ra == na or na in ra or ra in na):
            return vid
    return None


def _first_track(res):
    """Первый результат не длиннее MAX_TRACK_SEC (fallback)."""
    for r in res:
        vid = r.get('videoId')
        if not vid:
            continue
        dur = r.get('duration_seconds') or 0
        if dur and dur > MAX_TRACK_SEC:
            continue
        return vid
    return None


def find_video(yt, query, title, artists):
    """Поиск YTM: songs → (если точного матча нет) videos → fallback.

    Два фильтра, потому что оригинал иногда есть только в videos (Kenya Grace -
    Strangers: в songs — каверы Kay/TommyMuzzic, в videos — сама Kenya Grace).
    Слепой fallback (первый videoId Regardless) качал миксы — фикс капом."""
    nt = norm(title)
    na = norm(artists[0]) if artists else ''
    try:
        songs = yt.search(query, filter='songs', limit=8)
    except Exception:
        songs = []
    hit = _match_video(songs, nt, na)
    if hit:
        return hit
    # точного матча в songs нет — пробуем videos (там оригиналы)
    try:
        vids = yt.search(query, filter='videos', limit=8)
    except Exception:
        vids = []
    hit = _match_video(vids, nt, na)
    if hit:
        return hit
    # ни точного матча — fallback: первый трек из songs, иначе videos
    return _first_track(songs) or _first_track(vids)


def download_all(cfg, tracks, only=None, on_event=None, stop_event=None):
    """Скачивает все треки (или только плейлисты с префиксами only).
    Возвращает {'ok','skip','err','minutes','m3u'}. В конце пересобирает m3u."""
    yt = YTMusic()
    stems = canonical_stems(tracks)
    music = cfg.music_dir
    music.mkdir(parents=True, exist_ok=True)
    errors_f = cfg.errors_log.open('a', encoding='utf-8')
    errors_lock = threading.Lock()
    stats = {'ok': 0, 'skip': 0, 'err': 0, 'stopped': 0}
    stats_lock = threading.Lock()

    def report():
        """Прогресс каждые 10 завершений — в том числе на skip-пути (иначе
        all-skip прогон не emits-ит ничего)."""
        with stats_lock:
            n = stats['ok'] + stats['skip'] + stats['err']
            if n % 10 == 0:
                emit(on_event, {'type': 'progress', 'n': n, 'ok': stats['ok'],
                                'skip': stats['skip'], 'err': stats['err'],
                                'stopped': stats['stopped']})

    def download_one(plname, row):
        if stop_event is not None and stop_event.is_set():
            with stats_lock:
                stats['stopped'] += 1
            return
        dest = music / (stems[track_key(row)] + '.mp3')
        if is_present(dest):
            with stats_lock:
                stats['skip'] += 1
            emit(on_event, {'type': 'track', 'playlist': plname,
                            'query': row['query'], 'state': 'skip'})
            report()
            return
        tmp = Path(tempfile.mkdtemp(prefix='spot_'))
        try:
            emit(on_event, {'type': 'track', 'playlist': plname,
                            'query': row['query'], 'state': 'downloading'})
            vid = find_video(yt, row['query'], row['title'], row['artists'])
            if not vid:
                raise RuntimeError('no YTM result')
            cmd = [sys.executable, '-m', 'yt_dlp', '-x', '--audio-format', 'mp3',
                   '--audio-quality', '0', '--no-playlist',
                   '--js-runtimes', cfg.deno,
                   '-o', str(tmp / '%(title)s.%(ext)s')]
            cmd += cookie_args(cfg.cookies)
            cmd.append(f'https://music.youtube.com/watch?v={vid}')
            cp = subprocess.run(cmd, capture_output=True, text=True,
                                encoding='utf-8', errors='replace', timeout=300)
            srcs = [s for s in sorted(glob.glob(str(tmp / '*.*'))) if not s.endswith('.mp3')] \
                   or sorted(glob.glob(str(tmp / '*.*')))
            if not srcs:
                raise RuntimeError('yt-dlp produced no file: ' + (cp.stderr or '')[-300:])
            al = ', '.join(row['artists'])
            cp2 = subprocess.run([cfg.ffmpeg, '-y', '-i', srcs[0],
                                  '-codec:a', 'libmp3lame', '-b:a', '320k',
                                  '-metadata', f'title={row["title"]}',
                                  '-metadata', f'artist={al}', str(dest)],
                                 capture_output=True, text=True,
                                 encoding='utf-8', errors='replace', timeout=180)
            if not dest.exists():
                raise RuntimeError('ffmpeg failed: ' + (cp2.stderr or '')[-300:])
            with stats_lock:
                stats['ok'] += 1
            emit(on_event, {'type': 'track', 'playlist': plname,
                            'query': row['query'], 'state': 'ok'})
        except Exception as e:
            with stats_lock:
                stats['err'] += 1
            with errors_lock:
                errors_f.write(f'{plname} | {row["query"]} | {e}\n')
                errors_f.flush()
            emit(on_event, {'type': 'track', 'playlist': plname,
                            'query': row['query'], 'state': 'err', 'error': str(e)})
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
            report()

    jobs = []
    for plname, rows in tracks.items():
        if only and not any(plname.startswith(o) for o in only):
            continue
        rows = rows[:cfg.limit] if cfg.limit else rows
        emit(on_event, {'type': 'playlist_start', 'playlist': plname,
                        'tracks': len(rows)})
        for row in rows:
            jobs.append((plname, row))

    t0 = time.time()
    with ThreadPoolExecutor(max_workers=cfg.workers) as ex:
        futs = [ex.submit(download_one, p, r) for p, r in jobs]
        for f in as_completed(futs):
            f.result()
    errors_f.close()

    m3u = rebuild_m3u_all(tracks, music)
    result = {'ok': stats['ok'], 'skip': stats['skip'], 'err': stats['err'],
              'stopped': stats['stopped'],
              'minutes': round((time.time() - t0) / 60, 1), 'm3u': m3u}
    emit(on_event, {'type': 'done', **result})
    return result
