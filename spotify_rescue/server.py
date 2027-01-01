"""FastAPI-сервер: UI на localhost + SSE-события пайплайна.

Запуск:  py app.py [port] [--host 0.0.0.0]   (дефолт 127.0.0.1:8765)

Одна job за раз (extract / download / retry). События — ring buffer с seq,
SSE-клиент добирает хвост по своему last-seq. jobs.json — crash-view:
job, записанная как running при старте сервера, помечается interrupted.
"""
import asyncio
import json
import shutil
import subprocess
import sys
import threading
import time
from collections import deque
from dataclasses import replace
from pathlib import Path

import requests
from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel

from .common import canonical_stems, is_present, track_key
from .config import load_config
from .downloader import download_all
from .extractor import extract_playlists
from .library import library_summary, missing_rows, rebuild_m3u_all
from .retriever import retry_missing
from .sync_lib import sync_library

DEFAULT_PORT = 8765
UA = {'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64)'}


def _exe_ok(path):
    try:
        return Path(path).exists() or shutil.which(path) is not None
    except Exception:
        return False


class JobRunner:
    """Одна job за раз. События модулей (on_event) попадают в ring buffer."""

    def __init__(self, base_dir):
        self.base_dir = Path(base_dir)
        self.jobs_file = self.base_dir / 'jobs.json'
        self.lock = threading.Lock()
        self.events = deque(maxlen=5000)
        self.seq = 0
        self.stop_event = threading.Event()
        self.job = None
        self._thread = None
        self._restore()

    def _restore(self):
        """Crash-view: «running» в jobs.json после рестарта = interrupted."""
        try:
            data = json.loads(self.jobs_file.read_text(encoding='utf-8'))
        except Exception:
            data = None
        if data and data.get('status') == 'running':
            data['status'] = 'interrupted'
            data['finished_at'] = time.time()
        self.job = data
        self._save()

    def _save(self):
        if self.job is not None:
            try:
                self.jobs_file.write_text(
                    json.dumps(self.job, ensure_ascii=False, indent=1), encoding='utf-8')
            except Exception:
                pass

    def _emit(self, ev):
        with self.lock:
            self.seq += 1
            ev = {**ev, 'seq': self.seq, 'ts': time.time()}
            self.events.append(ev)
            if self.job is None:
                return
            t = ev['type']
            if t == 'progress':
                self.job['stats'] = {k: ev[k] for k in
                                     ('n', 'ok', 'skip', 'err', 'stopped',
                                      'total', 'bytes')
                                     if k in ev}
            elif t == 'missing':
                self.job['stats'] = {'missing': ev['count']}
            elif t == 'done' and self.job['kind'] == 'extract':
                self.job['stats'] = {'total': ev.get('total'),
                                     'playlists': ev.get('playlists')}

    def running(self):
        return self.job is not None and self.job.get('status') == 'running'

    def start(self, kind, fn):
        """fn(on_event, stop_event) -> json-результат. (ok, msg)."""
        with self.lock:
            if self.running():
                return False, 'job уже выполняется'
            self.job = {'kind': kind, 'status': 'running', 'started_at': time.time(),
                        'finished_at': None, 'stats': {}, 'error': None,
                        'result': None, 'stop_requested': False}
            self.stop_event.clear()
            self.events.clear()
            self.seq = 0
            self._save()

        def _run():
            try:
                result = fn(self._emit, self.stop_event)
                with self.lock:
                    self.job['status'] = 'done'
                    self.job['result'] = result
            except Exception as e:
                with self.lock:
                    self.job['status'] = 'error'
                    self.job['error'] = f'{type(e).__name__}: {e}'
            finally:
                with self.lock:
                    self.job['finished_at'] = time.time()
                    kind_, status_, error_ = (self.job['kind'], self.job['status'],
                                              self.job.get('error'))
                    self._save()
                self._emit({'type': 'job_finished', 'kind': kind_,
                            'status': status_, 'error': error_})

        self._thread = threading.Thread(target=_run, daemon=True, name=f'job-{kind}')
        self._thread.start()
        return True, 'started'

    def stop(self):
        with self.lock:
            if not self.running():
                return False
            self.stop_event.set()
            self.job['stop_requested'] = True
            self._save()
            return True

    def state(self):
        with self.lock:
            return dict(self.job) if self.job else None

    def events_since(self, seq):
        with self.lock:
            return [e for e in self.events if e['seq'] > seq]


# ---------- pydantic-модели ----------

class ExtractBody(BaseModel):
    urls: list[str] = []


class DownloadBody(BaseModel):
    playlists: list[str] = []
    workers: int | None = None
    limit: int | None = None
    cookies: str | None = None


class CookiesBody(BaseModel):
    content: str = ''


class SyncBody(BaseModel):
    target: str = ''


class SettingsBody(BaseModel):
    music_dir: str | None = None
    workers: int | None = None
    limit: int | None = None
    cookies: str | None = None
    ffmpeg: str | None = None
    deno: str | None = None


class TrackSearchBody(BaseModel):
    key: list[str] = []


class TrackFixBody(BaseModel):
    key: list[str] = []
    videoId: str = ''


def create_app(base_dir=None):
    base_dir = Path(base_dir or Path(__file__).resolve().parent.parent)
    cfg = load_config(base_dir)
    runner = JobRunner(base_dir)
    web_dir = base_dir / 'web'
    app = FastAPI(title='Spotify Rescue', version='0.1.0')

    def reload_cfg():
        nonlocal cfg
        cfg = load_config(base_dir)

    def _save_sync_target(target):
        """Цель копирования запоминается в config.json (sync_target)."""
        f = base_dir / 'config.json'
        data = {}
        if f.exists():
            try:
                data = json.loads(f.read_text(encoding='utf-8'))
            except Exception:
                data = {}
        data['sync_target'] = target
        f.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
        reload_cfg()

    def load_tracks():
        if cfg.tracks_file.exists():
            try:
                return json.loads(cfg.tracks_file.read_text(encoding='utf-8'))
            except Exception:
                return {}
        return {}

    def playlists_txt():
        f = base_dir / 'playlists.txt'
        if not f.exists():
            return []
        return [l.strip() for l in open(f, encoding='utf-8-sig') if l.strip()]

    def playlist_urls():
        """Sidecar key→url (пишется extract'ом): канонический источник ссылок —
        merge-режим не терял бы плейлисты, которых нет в текущем playlists.txt."""
        f = base_dir / 'playlist_urls.json'
        if not f.exists():
            return []
        try:
            data = json.loads(f.read_text(encoding='utf-8'))
            return [data[k] for k in sorted(data)]
        except Exception:
            return []

    def playlist_stats(tracks):
        """Пер-плейлист: всего строк, уникальных треков, Present на диске."""
        stems = canonical_stems(tracks)
        out = []
        for pl, rows in tracks.items():
            seen, present = set(), 0
            for row in rows:
                k = track_key(row)
                if k in seen:
                    continue
                seen.add(k)
                if is_present(cfg.music_dir / (stems[k] + '.mp3')):
                    present += 1
            out.append({'name': pl, 'tracks': len(rows),
                        'unique': len(seen), 'present': present})
        return out

    # ---------- state ----------

    @app.get('/')
    def index():
        return FileResponse(web_dir / 'index.html')

    @app.get('/api/state')
    def state():
        tracks = load_tracks()
        music_exists = cfg.music_dir.exists()
        mp3s = list(cfg.music_dir.glob('*.mp3')) if music_exists else []
        m3us = sorted(p.name for p in cfg.music_dir.glob('*.m3u')) if music_exists else []
        miss = missing_rows(cfg, tracks)[:300] if tracks else []
        summ = library_summary(cfg, tracks) if tracks else None
        tf = cfg.tracks_file
        return {
            'base_dir': str(base_dir),
            'config': {
                'music_dir': str(cfg.music_dir),
                'workers': cfg.workers,
                'cookies': cfg.cookies,
                'limit': cfg.limit,
                'ffmpeg': cfg.ffmpeg,
                'deno': cfg.deno,
                'ffmpeg_ok': _exe_ok(cfg.ffmpeg),
                'deno_ok': _exe_ok(cfg.deno),
                'sync_target': cfg.sync_target,
            },
            'extraction': {
                'done': tf.exists(),
                'file_mtime': tf.stat().st_mtime if tf.exists() else None,
                'playlists': playlist_stats(tracks),
                'playlists_txt': playlists_txt(),
                'playlist_urls': playlist_urls(),
            },
            'download': {
                'job': runner.state(),
                'files': len(mp3s),
                'm3u': m3us,
                'gb': round(sum(p.stat().st_size for p in mp3s) / 1024 ** 3, 1),
            },
            'summary': summ,
            'missing_preview': [{'playlist': pl, 'query': row['query']}
                                for pl, row, _ in miss],
        }

    # ---------- jobs ----------

    @app.post('/api/extract')
    def api_extract(body: ExtractBody):
        urls = body.urls or playlists_txt()
        if not urls:
            return JSONResponse({'ok': False, 'error': 'нет ссылок: body.urls или playlists.txt'},
                                status_code=400)
        def _extract_job(ev, stop):
            r = extract_playlists(urls, base_dir, ev, stop)
            # m3u после экстракта: новый плейлист получает m3u сразу
            # (entries = только уже скачанные треки), полная версия — после download
            rebuild_m3u_all(load_tracks(), cfg.music_dir)
            return {'total': r['total'], 'playlists': len(r['tracks']),
                    'errors': r['errors']}

        ok, msg = runner.start('extract', _extract_job)
        return {'ok': ok, 'msg': msg}

    @app.post('/api/download')
    def api_download(body: DownloadBody):
        tracks = load_tracks()
        if not tracks:
            return JSONResponse({'ok': False, 'error': 'tracks_all.json пуст — сначала извлечение'},
                                status_code=400)
        job_cfg = cfg
        if body.workers:
            job_cfg = replace(job_cfg, workers=body.workers)
        if body.limit:
            job_cfg = replace(job_cfg, limit=body.limit)
        if body.cookies is not None:
            job_cfg = replace(job_cfg, cookies=body.cookies)
        only = body.playlists or None
        ok, msg = runner.start(
            'download',
            lambda ev, stop: download_all(job_cfg, tracks, only=only, on_event=ev,
                                          stop_event=stop))
        return {'ok': ok, 'msg': msg}

    @app.post('/api/download/stop')
    def api_stop():
        return {'ok': runner.stop()}

    @app.post('/api/retry')
    def api_retry():
        tracks = load_tracks()
        if not tracks:
            return JSONResponse({'ok': False, 'error': 'tracks_all.json пуст'}, status_code=400)

        def _retry_job(ev, stop):
            res = retry_missing(cfg, tracks, ev, stop)
            # m3u после добивки: retry не пересобирает их внутри (в отличие
            # от download_all) — иначе новые плейлисты остаются без m3u,
            # пока однажды не пройдёт полный download
            rebuild_m3u_all(load_tracks(), cfg.music_dir)
            return res

        ok, msg = runner.start('retry', _retry_job)
        return {'ok': ok, 'msg': msg}

    @app.post('/api/sync')
    def api_sync(body: SyncBody):
        """Δ-копия music/ на целевое расположение (fs-путь или MTP shell-путь).
        Цель запоминается в config.json (sync_target)."""
        target = (body.target or cfg.sync_target).strip()
        if not target:
            return JSONResponse({'ok': False, 'error': 'не задан целевой путь'},
                                status_code=400)
        tracks = load_tracks()
        if not tracks:
            return JSONResponse({'ok': False, 'error': 'tracks_all.json пуст'},
                                status_code=400)

        def _sync_job(ev, stop):
            res = sync_library(cfg, target, on_event=ev, stop_event=stop)
            return res

        ok, msg = runner.start('sync', _sync_job)
        if ok:
            _save_sync_target(target)
        return {'ok': ok, 'msg': msg}

    @app.post('/api/sync/show-m3u')
    def api_sync_show_m3u():
        """Открыть проводник в целевой папке с фильтром *.m3u — пользователь
        сам удаляет старые плейлисты (Ctrl+A → Delete, одно подтверждение),
        после чего sync копирует m3u как новые файлы, без вопросов замены."""
        import time as _t
        import win32com.client
        from .sync_lib import _is_fs_like, _walk_mtp
        target = (cfg.sync_target or '').strip()
        if not target:
            return JSONResponse({'ok': False, 'error': 'sync_target не задан'},
                                status_code=400)
        shell = win32com.client.Dispatch('Shell.Application')
        if _is_fs_like(target):
            from pathlib import Path
            folder = shell.NameSpace(str(Path(target)))
        else:
            parts = [p.strip() for p in target.replace('/', '\\').split('\\') if p.strip()]
            folder = _walk_mtp(shell, parts)
        if folder is None:
            return JSONResponse({'ok': False, 'error': f'папка не найдена: {target}'},
                                status_code=400)
        title = folder.Title
        shell.Explore(folder)
        _t.sleep(1.5)
        for i in range(shell.Windows().Count):
            w = shell.Windows().Item(i)
            try:
                if w.Document.Folder.Title == title:
                    w.Document.FilterView('*.m3u')
                    break
            except Exception:
                pass
        return {'ok': True, 'target': target}

    # ---------- trackFix ----------

    @app.get('/trackFix')
    def trackfix_page():
        return FileResponse(web_dir / 'trackfix.html')

    @app.get('/music/{name}')
    def music_file(name: str):
        """mp3 для плеера trackFix; Range поддерживает Starlette'ом."""
        safe = Path(name).name                 # guard от ../ и каталогов
        p = cfg.music_dir / safe
        if not p.exists() or p.suffix.lower() != '.mp3':
            return JSONResponse({'error': 'not found'}, status_code=404)
        return FileResponse(p, media_type='audio/mpeg')

    @app.get('/api/tracks')
    def api_tracks():
        """Уникальные треки: файл, present, dur_file, dur_spotify, ⚠-флаг.
        Длительности — из m3u (быстро) + mutagen-фолбэк."""
        from mutagen.mp3 import MP3
        tracks = load_tracks()
        stems = canonical_stems(tracks)
        durs = {}
        for m3u in cfg.music_dir.glob('*.m3u'):
            try:
                for line in m3u.read_text(encoding='utf-8-sig').splitlines():
                    if line.startswith('#EXTINF:'):
                        head, _, stem = line[8:].partition(',')
                        try:
                            durs[stem.strip()] = int(head.strip())
                        except ValueError:
                            pass
            except Exception:
                pass

        def dur_of(stem):
            if stem in durs:
                return durs[stem]
            p = cfg.music_dir / (stem + '.mp3')
            if p.exists():
                try:
                    return int(MP3(str(p)).info.length)
                except Exception:
                    return None
            return None

        seen = {}
        for pl, rows in tracks.items():
            for row in rows:
                k = track_key(row)
                if k in seen:
                    if pl not in seen[k]['playlists']:
                        seen[k]['playlists'].append(pl)
                    continue
                stem = stems[k]
                dur_file = dur_of(stem)
                dur_sp = row.get('duration')
                dur_sp_sec = dur_sp / 1000 if dur_sp else None
                flag = (dur_file is not None and dur_sp_sec is not None
                        and abs(dur_file - dur_sp_sec) > 45)
                seen[k] = {
                    'key': k, 'query': row['query'], 'title': row['title'],
                    'artists': row['artists'], 'playlists': [pl],
                    'file': stem + '.mp3',
                    'present': is_present(cfg.music_dir / (stem + '.mp3')),
                    'dur_file': dur_file, 'dur_spotify': dur_sp_sec,
                    'flag': flag,
                }
        out = sorted(seen.values(), key=lambda x: x['query'].lower())
        return {'ok': True, 'total': len(out),
                'flagged': sum(1 for x in out if x['flag']), 'tracks': out}

    def _find_row(tracks, key):
        kl = list(key)
        for pl, rows in tracks.items():
            for row in rows:
                if list(track_key(row)) == kl:
                    return pl, row
        return None, None

    @app.post('/api/tracks/search')
    def api_tracks_search(body: TrackSearchBody):
        """Живой поиск кандидатов для одного трека (variants, songs+videos)."""
        from ytmusicapi import YTMusic
        from .retriever import variants
        tracks = load_tracks()
        _, row = _find_row(tracks, body.key)
        if row is None:
            return JSONResponse({'ok': False, 'error': 'трек не найден'},
                                status_code=404)
        yt = YTMusic()
        cands, seen_vid = [], set()
        for q, f in variants(row):
            try:
                res = yt.search(q, filter=f, limit=8)
            except Exception:
                continue
            for r in res:
                vid = r.get('videoId')
                if not vid or vid in seen_vid:
                    continue
                seen_vid.add(vid)
                cands.append({'videoId': vid, 'title': r.get('title'),
                              'artists': [a.get('name')
                                          for a in (r.get('artists') or [])
                                          if a.get('name')],
                              'duration': r.get('duration_seconds')})
            if len(cands) >= 24:
                break
        return {'ok': True, 'candidates': cands}

    @app.post('/api/tracks/fix')
    def api_tracks_fix(body: TrackFixBody):
        """Перекачать один трек выбранным videoId: _dl (перезапись) +
        fixes.json (force-copy на телефон, т.к. MTP-дельта по имени) +
        rebuild m3u (длительность изменилась)."""
        from .retriever import _dl
        tracks = load_tracks()
        pl, row = _find_row(tracks, body.key)
        if row is None:
            return JSONResponse({'ok': False, 'error': 'трек не найден'},
                                status_code=404)
        stem = canonical_stems(tracks)[track_key(row)]
        dest = cfg.music_dir / (stem + '.mp3')
        outcome = _dl(cfg, body.videoId, row, dest)
        if outcome != 'ok':
            return {'ok': False, 'outcome': outcome, 'stem': stem}
        ff = base_dir / 'fixes.json'
        fixes = []
        if ff.exists():
            try:
                fixes = json.loads(ff.read_text(encoding='utf-8')).get('fixes', [])
            except Exception:
                fixes = []
        if stem not in fixes:
            fixes.append(stem)
        ff.write_text(json.dumps({'fixes': fixes}, ensure_ascii=False, indent=1),
                      encoding='utf-8')
        rebuild_m3u_all(tracks, cfg.music_dir)
        return {'ok': True, 'outcome': 'ok', 'stem': stem, 'playlist': pl}

    @app.post('/api/library/rebuild-m3u')
    def api_rebuild():
        tracks = load_tracks()
        if not tracks:
            return JSONResponse({'ok': False, 'error': 'tracks_all.json пуст'}, status_code=400)
        counts = rebuild_m3u_all(tracks, cfg.music_dir)
        return {'ok': True, 'm3u': counts}

    @app.post('/api/cookies')
    def api_cookies(body: CookiesBody):
        """Загрузка cookies.txt из браузера (drag&drop): сохранить рядом с
        config и прописать путь в настройки."""
        if not body.content.strip():
            return JSONResponse({'ok': False, 'error': 'пустой файл'}, status_code=400)
        p = base_dir / 'cookies.txt'
        p.write_text(body.content, encoding='utf-8')
        f = base_dir / 'config.json'
        data = {}
        if f.exists():
            try:
                data = json.loads(f.read_text(encoding='utf-8'))
            except Exception:
                data = {}
        data['cookies'] = str(p)
        f.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
        reload_cfg()
        return {'ok': True, 'path': str(p), 'bytes': p.stat().st_size}

    # ---------- events (SSE) ----------

    @app.get('/api/events')
    async def api_events(request: Request, last: int = 0):
        # при авто-reconnect браузера EventSource шлёт Last-Event-ID —
        # без него сервер пересылал бы весь буфер с нуля (reconnect storm)
        hdr = request.headers.get('last-event-id')
        if hdr:
            try:
                last = int(hdr)
            except ValueError:
                pass

        async def gen():
            sent = last
            while True:
                if await request.is_disconnected():
                    break
                new = runner.events_since(sent)
                for e in new:
                    sent = e['seq']
                    yield f"id: {e['seq']}\ndata: {json.dumps(e, ensure_ascii=False)}\n\n"
                job = runner.state()
                if new and job and job.get('status') != 'running' \
                        and not runner.events_since(sent):
                    yield (f"event: end\n"
                           f"data: {json.dumps({'status': job['status']})}\n\n")
                    break
                if not new:
                    await asyncio.sleep(0.4)

        return StreamingResponse(gen(), media_type='text/event-stream',
                                 headers={'Cache-Control': 'no-cache',
                                          'X-Accel-Buffering': 'no'})

    # ---------- logs / settings ----------

    @app.get('/api/logs')
    def api_logs(tail: int = 200):
        f = cfg.errors_log
        if not f.exists():
            return {'lines': [], 'total': 0}
        lines = f.read_text(encoding='utf-8', errors='replace').splitlines()
        return {'lines': lines[-tail:], 'total': len(lines)}

    @app.get('/api/settings')
    def api_settings_get():
        return {'music_dir': str(cfg.music_dir), 'workers': cfg.workers,
                'limit': cfg.limit, 'cookies': cfg.cookies,
                'ffmpeg': cfg.ffmpeg, 'deno': cfg.deno}

    @app.put('/api/settings')
    def api_settings_put(body: SettingsBody):
        f = base_dir / 'config.json'
        data = {}
        if f.exists():
            try:
                data = json.loads(f.read_text(encoding='utf-8'))
            except Exception:
                data = {}
        for k in ('music_dir', 'workers', 'limit', 'cookies', 'ffmpeg', 'deno'):
            v = getattr(body, k)
            if v is not None:
                data[k] = v
        f.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
        reload_cfg()
        return {'ok': True,
                'settings': {'music_dir': str(cfg.music_dir), 'workers': cfg.workers,
                             'limit': cfg.limit, 'cookies': cfg.cookies,
                             'ffmpeg': cfg.ffmpeg, 'deno': cfg.deno}}

    # ---------- probes ----------

    @app.post('/api/probe/spotify')
    def api_probe_spotify():
        out = {'reachable': False, 'appserverconfig': False, 'status': None,
               'error': None, 'ip': None}
        try:
            r = requests.get('https://open.spotify.com', timeout=20, headers=UA)
            out['status'] = r.status_code
            out['reachable'] = r.status_code == 200
            out['appserverconfig'] = 'appServerConfig' in r.text
        except Exception as e:
            out['error'] = str(e)
        try:
            out['ip'] = requests.get('http://ip-api.com/json/?fields=countryCode,country',
                                     timeout=8).json()
        except Exception:
            pass
        out['ok'] = out['reachable'] and out['appserverconfig']
        return out

    @app.post('/api/probe/youtube')
    def api_probe_youtube():
        out = {'search_ok': False, 'video': None, 'bot_check': None, 'error': None}
        try:
            from ytmusicapi import YTMusic
            yt = YTMusic()
            res = yt.search('Darude - Sandstorm', filter='songs', limit=1)
            if res and res[0].get('videoId'):
                out['search_ok'] = True
                out['video'] = {'id': res[0]['videoId'], 'title': res[0].get('title')}
                cp = subprocess.run(
                    [sys.executable, '-m', 'yt_dlp', '-J', '--no-playlist',
                     '--js-runtimes', cfg.deno,
                     f"https://music.youtube.com/watch?v={res[0]['videoId']}"],
                    capture_output=True, text=True, encoding='utf-8',
                    errors='replace', timeout=90)
                if cp.returncode == 0 and cp.stdout.strip().startswith('{'):
                    j = json.loads(cp.stdout)
                    out['bot_check'] = 'ok'
                    out['video']['duration'] = j.get('duration')
                    out['video']['title'] = j.get('title')
                else:
                    out['bot_check'] = 'blocked'
                    out['error'] = (cp.stderr or cp.stdout)[-400:]
        except Exception as e:
            out['error'] = str(e)
        return out

    return app


app = create_app()