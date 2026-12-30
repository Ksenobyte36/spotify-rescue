"""Общие утилиты: нормализация имён, канонические stem'ы, статусы файлов."""
import re

# файл меньше — считаем не скачанным (обрезки/битые выгрузки)
MISSING_BYTES = 100_000


def emit(cb, ev):
    """Доставить событие колбэку (CLI печатает, сервер шлёт в SSE)."""
    if cb:
        cb(ev)


def norm(s):
    """Ключ дедупа/совпадения: feat/ft-приписки и скобки убираются, остаются
    unicode-буквы и цифры. Именно \\w, а не [a-zа-я0-9]: CJK-названия
    («化け猫», «聖者の行進») под старым regex схлопывались в пустой ключ."""
    s = re.sub(r'\((?:feat|ft)\.?[^)]*\)|\[[^\]]*\]', '', (s or '').lower())
    return re.sub(r'[^\w]+', '', s)


def sanitize(s):
    """Имя файла/папки: запрещённые NTFS-символы, обрезка 180."""
    return re.sub(r'[<>:"/\\|?*\x00-\x1f]', '_', s).strip()[:180]


def track_key(row):
    """(norm артист, norm название) — ключ дедупа. Spotify id не используется:
    одна и та же песня может иметь разные id (разные альбомы/мастера), а при
    поиске в YouTube источник истины — «артист + название»."""
    artist = row['artists'][0] if row['artists'] else '?'
    return (norm(artist), norm(row['title']))


def track_stem(row):
    """Красивое имя файла: «Артист - Трек», sanitized."""
    artist = row['artists'][0] if row['artists'] else '?'
    return sanitize(f"{artist} - {row['title']}")


def canonical_stems(tracks):
    """{track_key: stem} — каноническое имя на ключ (первое вхождение побеждает,
    плейлисты в порядке dict). Иначе варианты «Dancin (feat. Luvli) - Krono
    Remix» и «Dancin - Krono Remix» — один трек, два имени — плодили бы дубли."""
    out = {}
    for rows in tracks.values():
        for row in rows:
            out.setdefault(track_key(row), track_stem(row))
    return out


def is_present(path):
    """Файл существует и достаточно большой."""
    try:
        return path.exists() and path.stat().st_size > MISSING_BYTES
    except OSError:
        return False


BROWSERS = {'firefox', 'chrome', 'chromium', 'edge', 'brave', 'opera', 'vivaldi', 'safari'}


def cookie_args(cookies):
    """cookies: путь к cookies.txt → --cookies; имя браузера → --cookies-from-browser.
    Firefox не app-bound-шифрует куки на Windows — самый надёжный авто-путь;
    chrome/edge — best-effort (app-bound encryption, иногда UAC)."""
    if not cookies:
        return []
    if cookies.lower() in BROWSERS:
        return ['--cookies-from-browser', cookies.lower()]
    return ['--cookies', cookies]