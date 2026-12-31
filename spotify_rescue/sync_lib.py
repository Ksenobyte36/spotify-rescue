"""Δ-копия библиотеки music/ на целевое расположение (телефон/диск/шара).

Два режима:
  fs   — обычный путь (D:\\…, \\\\server\\share\\…): shutil.copy2;
  mtp  — shell-путь MTP («Этот компьютер\\OnePlus 13R\\Внутренняя память\\…»)
         через Shell COM (pywin32, опциональный импорт).

Δ-логика: mp3 пропускаются, если на цели уже есть файл с тем же именем
и размером; m3u перезаписываются всегда (меняются при каждом прогоне).
Прогресс — стандартные progress-события (n/total, ok=copied, skip).
"""
import re
import shutil
import time
from pathlib import Path

from .common import emit


def _is_fs_like(target):
    """Обычный путь (существует или выглядит как диск/UNC) vs shell/MTP."""
    p = Path(target)
    if p.exists():
        return True
    return bool(re.match(r'^[A-Za-z]:[\\/]', target)) or target.startswith('\\\\')


def _plan(src_dir, existing):
    """(todo, skipped): todo = файлы на копию, skipped = уже на месте."""
    todo, skipped = [], 0
    for f in sorted(src_dir.iterdir()):
        if not f.is_file():
            continue
        size = f.stat().st_size
        if f.name not in existing:
            todo.append(f)
        elif f.suffix == '.m3u':
            todo.append(f)          # m3u всегда перезаписываем
        elif existing[f.name] == size:
            skipped += 1            # тот же размер — уже скопирован
        else:
            todo.append(f)          # размер не сошёлся — перезаписываем
    return todo, skipped


def sync_fs(src_dir, target, on_event=None, stop_event=None):
    """Копирование на обычный путь. Возвращает статистику."""
    target = Path(target)
    target.mkdir(parents=True, exist_ok=True)
    existing = {}
    for p in target.iterdir():
        if p.is_file():
            try:
                existing[p.name] = p.stat().st_size
            except OSError:
                pass
    todo, skipped = _plan(src_dir, existing)
    total = len(todo)
    copied = nbytes = 0
    t0 = time.time()
    for i, f in enumerate(todo, 1):
        if stop_event is not None and stop_event.is_set():
            break
        shutil.copy2(f, target / f.name)
        copied += 1
        nbytes += f.stat().st_size
        if i % 5 == 0 or i == total:
            emit(on_event, {'type': 'progress', 'n': i, 'total': total,
                            'ok': copied, 'skip': skipped, 'err': 0,
                            'stopped': 0})
    return {'mode': 'fs', 'target': str(target), 'total': total,
            'copied': copied, 'skipped': skipped, 'bytes': nbytes,
            'seconds': round(time.time() - t0, 1)}


# ---------- MTP (Shell COM) ----------

_DESKTOP_PARTS = {'этоткомпьютер', 'thispc', 'компьютер'}


def _norm_part(s):
    return re.sub(r'[\s/\\]', '', s).lower()


def _plan_mtp(src_dir, existing_names):
    """MTP не отдаёт размеры (Size=0) — дельта только по имени.
    Есть на цели → skip; m3u → всегда перезапись."""
    todo, skipped = [], 0
    for f in sorted(src_dir.iterdir()):
        if not f.is_file():
            continue
        if f.suffix == '.m3u' or f.name not in existing_names:
            todo.append(f)
        else:
            skipped += 1
    return todo, skipped


def _walk_mtp(shell, parts):
    """Этот компьютер → устройство → … → целевая папка (Folder COM).
    Префикс «Этот компьютер» срезается здесь — это контейнер, а не элемент."""
    parts = [p for p in parts if p]
    if not parts:
        raise RuntimeError('MTP: пустой путь')
    if _norm_part(parts[0]) in _DESKTOP_PARTS:
        parts = parts[1:]
    folder = shell.NameSpace(0x11)  # drivedesktop
    for part in parts:
        found = None
        for it in folder.Items():
            if it.Name == part:
                found = it
                break
        if found is None:
            have = ', '.join(it.Name for it in folder.Items())
            raise RuntimeError(
                f'MTP: не найден «{part}» (есть: {have[:120]})')
        folder = found.GetFolder
    return folder


def sync_mtp(src_dir, shell_path, on_event=None, stop_event=None):
    """Копирование на MTP-устройство через Shell COM."""
    import win32com.client  # noqa: опциональная зависимость (MTP-режим)

    parts = [p for p in shell_path.replace('/', '\\').split('\\') if p]
    if _norm_part(parts[0]) in _DESKTOP_PARTS:
        parts = parts[1:]
    if not parts:
        raise RuntimeError('MTP: пустой путь')

    shell = win32com.client.Dispatch('Shell.Application')
    dest = _walk_mtp(shell, parts)

    existing = set()
    for it in dest.Items():
        existing.add(it.Name)
    todo, skipped = _plan_mtp(src_dir, existing)
    total = len(todo)
    copied = nbytes = 0
    t0 = time.time()
    for i, f in enumerate(todo, 1):
        if stop_event is not None and stop_event.is_set():
            break
        # 0x14 = без диалога прогресса (4) + подтверждение перезаписи (16)
        dest.CopyHere(str(f), 0x14)
        # ждём появления на цели (CopyHere асинхронный)
        deadline = time.time() + 60
        while time.time() < deadline:
            names = {it.Name for it in dest.Items()}
            if f.name in names:
                break
            time.sleep(0.25)
        copied += 1
        nbytes += f.stat().st_size
        if i % 5 == 0 or i == total:
            emit(on_event, {'type': 'progress', 'n': i, 'total': total,
                            'ok': copied, 'skip': skipped, 'err': 0,
                            'stopped': 0})
    return {'mode': 'mtp', 'target': shell_path, 'total': total,
            'copied': copied, 'skipped': skipped, 'bytes': nbytes,
            'seconds': round(time.time() - t0, 1)}


def sync_library(cfg, target, on_event=None, stop_event=None):
    """Точка входа: fs или mtp по виду пути."""
    if not target:
        raise ValueError('не задан целевой путь')
    if _is_fs_like(target):
        return sync_fs(cfg.music_dir, target, on_event, stop_event)
    return sync_mtp(cfg.music_dir, target, on_event, stop_event)