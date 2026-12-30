"""Библиотека: скан статусов, missing, m3u, dedup-отчёт (шаг 3 сводки)."""
from pathlib import Path

from mutagen.mp3 import MP3

from .common import canonical_stems, emit, is_present, sanitize, track_key


def missing_rows(cfg, tracks):
    """[(plname, row, dest)] — строки, чей канонический файл отсутствует/мал."""
    stems = canonical_stems(tracks)
    out = []
    for pl, rows in tracks.items():
        for row in rows:
            dest = cfg.music_dir / (stems[track_key(row)] + '.mp3')
            if not is_present(dest):
                out.append((pl, row, dest))
    return out


def write_m3u(plname, rows, music_dir, stems):
    """music/<плейлист>.m3u — utf-8-sig, EXTINF с длительностью, относительные
    пути (голые имена: m3u лежит рядом с mp3). Дедуп по track_key внутри
    плейлиста. stems — глобальная canonical-карта (из всех плейлистов)."""
    seen, lines = set(), ['#EXTM3U']
    for row in rows:
        key = track_key(row)
        if key in seen:
            continue
        seen.add(key)
        stem = stems[key]
        p = music_dir / (stem + '.mp3')
        if not p.exists():
            continue
        try:
            dur = int(MP3(str(p)).info.length)
        except Exception:
            dur = -1
        lines.append(f'#EXTINF:{dur},{stem}')
        lines.append(stem + '.mp3')
    out = music_dir / (sanitize(plname) + '.m3u')
    out.write_text('\n'.join(lines) + '\n', encoding='utf-8-sig')
    return (len(lines) - 1) // 2


def rebuild_m3u_all(tracks, music_dir):
    """{плейлист: число записей} — пересборка всех m3u (конец прогона)."""
    stems = canonical_stems(tracks)
    return {pl: write_m3u(pl, rows, music_dir, stems) for pl, rows in tracks.items()}


def dedup_report(tracks):
    """{'rows', 'unique', 'dupes'} — для сводки: сколько строк, уникальных
    треков и сколько дублей схлопнул дедуп."""
    keys = set()
    rows = 0
    for rows_ in tracks.values():
        for row in rows_:
            rows += 1
            keys.add(track_key(row))
    return {'rows': rows, 'unique': len(keys), 'dupes': rows - len(keys)}


def library_summary(cfg, tracks):
    """Сводка для шага 3: файлы на диске,missing, m3u, дедуп."""
    stems = canonical_stems(tracks)
    present = sum(1 for s in stems.values() if is_present(cfg.music_dir / (s + '.mp3')))
    rep = dedup_report(tracks)
    m3us = sorted(p.stem for p in cfg.music_dir.glob('*.m3u'))
    total_bytes = sum(p.stat().st_size for p in cfg.music_dir.glob('*.mp3'))
    return {
        'playlists': len(tracks),
        'rows': rep['rows'],
        'unique': rep['unique'],
        'dupes': rep['dupes'],
        'present': present,
        'missing': rep['unique'] - present,
        'm3u': m3us,
        'gb': round(total_bytes / 1024 ** 3, 1),
    }