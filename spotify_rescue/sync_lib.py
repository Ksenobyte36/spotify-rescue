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
        emit(on_event, {'type': 'track', 'playlist': 'sync', 'query': f.name,
                        'state': 'ok'})
        if i % 5 == 0 or i == total:
            emit(on_event, {'type': 'progress', 'n': i, 'total': total,
                            'ok': copied, 'skip': skipped, 'err': 0,
                            'stopped': 0, 'bytes': nbytes})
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


def _mtp_delete(folder, name):
    """Удалить элемент на MTP через Verbs: FolderItem.Delete не резолвится
    через dynamic dispatch, а «&Удалить»-verb работает. Нужно чтобы
    перезапись m3u не вызывала диалог «заменить файл?» — FOF_NOCONFIRMATION
    на MTP-цели его не гасит (окошки полезли при живом прогоне)."""
    it = folder.ParseName(name)
    if it is None:
        return False
    for v in it.Verbs():
        try:
            n = v.Name
        except Exception:
            continue
        if 'далить' in n or 'elete' in n:
            v.DoIt()
            for _ in range(20):
                time.sleep(0.25)
                if folder.ParseName(name) is None:
                    return True
            return folder.ParseName(name) is None
    return False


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
    """Копирование на MTP-устройство через Shell COM.

    Критично: shell copy-движок на MTP message-driven — без
    PumpWaitingMessages CopyHere висит вечно (проверено: 0 arrivals за 30 сек,
    с pump'ом — файл приезжает)."""
    import pythoncom
    import win32com.client  # noqa: опциональная зависимость (MTP-режим)

    def _pump(seconds):
        end = time.time() + seconds
        while time.time() < end:
            pythoncom.PumpWaitingMessages()
            time.sleep(0.05)

    parts = [p for p in shell_path.replace('/', '\\').split('\\') if p]
    if _norm_part(parts[0]) in _DESKTOP_PARTS:
        parts = parts[1:]
    if not parts:
        raise RuntimeError('MTP: пустой путь')

    shell = win32com.client.Dispatch('Shell.Application')
    dest = _walk_mtp(shell, parts)

    existing = set()
    items = dest.Items()
    for it in items:
        existing.add(it.Name)
    base_count = items.Count
    todo, skipped = _plan_mtp(src_dir, existing)
    total = len(todo)
    queued = nbytes = 0
    t0 = time.time()

    # CopyHere — FolderItem'ом (ParseName в namespace источника), как в
    # Explorer: строковый путь молча не срабатывает на MTP-цели.
    src_ns = shell.NameSpace(str(Path(src_dir).resolve()))

    # Фаза 1: неглубокая очередь — ждём arrivals каждого файла перед
    # следующим CopyHere. Rapid-fire ломает FOF_SILENT: при занятой очереди
    # shell'а на каждую операцию вылезает progress-окно (проверено:
    # 30 rapid → 30 окон; 1 в тишине → 0). Очередь глубиной 1 → окон нет,
    # плюс прогресс становится честным per-file.
    for f in todo:
        if stop_event is not None and stop_event.is_set():
            break
        src_item = src_ns.ParseName(f.name)
        if src_item is None:
            continue
        if f.suffix == '.m3u':
            # Перезапись без диалога «заменить файл?»: сначала удаляем целевой
            # (FOF_NOCONFIRMATION на MTP не гасит вопрос), копия = новый файл.
            _mtp_delete(dest, f.name)
            dest.CopyHere(src_item, 0x14)
            t_end = time.time() + 10
            while time.time() < t_end:
                _pump(0.2)
                if dest.ParseName(f.name) is not None:
                    break
        else:
            dest.CopyHere(src_item, 0x14)
            # ждём arrivals файла (Count +1), cap 15 сек
            prev = dest.Items().Count
            t_end = time.time() + 15
            while time.time() < t_end:
                _pump(0.2)
                if dest.Items().Count > prev:
                    break
        queued += 1
        nbytes += f.stat().st_size
        emit(on_event, {'type': 'track', 'playlist': 'sync', 'query': f.name,
                        'state': 'ok'})
        emit(on_event, {'type': 'progress', 'n': queued, 'total': total,
                        'ok': queued, 'skip': skipped, 'err': 0,
                        'stopped': 0, 'bytes': nbytes})

    # Верификация по именам (страховка на случай 15-сек таймаутов).
    names_now = {it.Name for it in dest.Items()}
    missing = [f.name for f in todo if f.name not in names_now]
    arrived = len(todo) - len(missing)
    emit(on_event, {'type': 'progress', 'n': arrived, 'total': total,
                    'ok': arrived, 'skip': skipped, 'err': 0,
                    'stopped': 0, 'bytes': nbytes})
    return {'mode': 'mtp', 'target': shell_path, 'total': total,
            'copied': queued, 'arrived': arrived, 'skipped': skipped,
            'bytes': nbytes, 'missing': missing[:20],
            'seconds': round(time.time() - t0, 1)}


def sync_library(cfg, target, on_event=None, stop_event=None):
    """Точка входа: fs или mtp по виду пути."""
    if not target:
        raise ValueError('не задан целевой путь')
    if _is_fs_like(target):
        return sync_fs(cfg.music_dir, target, on_event, stop_event)
    return sync_mtp(cfg.music_dir, target, on_event, stop_event)