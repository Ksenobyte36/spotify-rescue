"""Конфиг и детект внешних инструментов (ffmpeg, deno, yt-dlp).

config.json (опционально): music_dir, workers, cookies, limit,
ffmpeg/deno — пути для ручного переопределения (иначе find_exe).
"""
import glob
import json
import os
import shutil
from dataclasses import dataclass
from pathlib import Path


def find_exe(name, *extra):
    """which + запасные glob-пути winget (PATH может не обновиться)."""
    p = shutil.which(name)
    if p:
        return p
    for d in extra:
        hits = sorted(glob.glob(str(d), recursive=True))
        if hits:
            return hits[0]
    return name


def _detect_ffmpeg():
    return find_exe('ffmpeg',
                    os.path.expandvars(r'%LOCALAPPDATA%\Microsoft\WinGet\Links\ffmpeg.exe'),
                    os.path.expandvars(r'%LOCALAPPDATA%\Microsoft\WinGet\Packages\*FFmpeg*\**\bin\ffmpeg.exe'))


def _detect_deno():
    return find_exe('deno',
                    os.path.expandvars(r'%LOCALAPPDATA%\Microsoft\WinGet\Links\deno.exe'),
                    os.path.expandvars(r'%LOCALAPPDATA%\Microsoft\WinGet\Packages\*Deno*\deno.exe'))


@dataclass
class Config:
    base_dir: Path
    music_dir: Path
    workers: int = 4
    cookies: str = ''
    limit: int = 0
    ffmpeg: str = 'ffmpeg'
    deno: str = 'deno'
    sync_target: str = ''

    @property
    def deno_dir(self):
        return str(Path(self.deno).parent)

    @property
    def errors_log(self):
        return self.base_dir / 'errors_all.log'

    @property
    def tracks_file(self):
        return self.base_dir / 'tracks_all.json'


def load_config(base_dir=None, **overrides):
    """Читает config.json + overrides (не-None), детектит ffmpeg/deno,
    кладёт их каталоги в PATH (ловушка «ffmpeg not found» в подпроцессе)."""
    base_dir = Path(base_dir or Path.cwd())
    data = {}
    cfg_file = base_dir / 'config.json'
    if cfg_file.exists():
        data = json.loads(cfg_file.read_text(encoding='utf-8'))
    data.update({k: v for k, v in overrides.items() if v is not None})

    ffmpeg = data.get('ffmpeg') or _detect_ffmpeg()
    deno = data.get('deno') or _detect_deno()

    music = Path(data.get('music_dir', 'music'))
    if not music.is_absolute():
        music = base_dir / music

    cfg = Config(
        base_dir=base_dir,
        music_dir=music,
        workers=int(data.get('workers', 4)),
        cookies=data.get('cookies', ''),
        limit=int(data.get('limit', 0)),
        ffmpeg=ffmpeg,
        deno=deno,
        sync_target=data.get('sync_target', ''),
    )
    os.environ['PATH'] = os.pathsep.join(
        [cfg.deno_dir, str(Path(cfg.ffmpeg).parent), os.environ['PATH']])
    return cfg