"""Этап 1: ссылки на плейлисты → tracks_all.json через spotapi.

Нужен не-RU IP всего на пару минут: spotapi добывает web-player credentials
(accessToken/clientId) с open.spotify.com — на RU-странице-блока нет маркера
appServerConfig, и всё падает с IndexError. Своего developer-ключа не нужно.

merge=True (дефолт): результат объединяется с существующим tracks_all.json —
плейлист с тем же именем обновляется на месте (ключ сохраняется), новый
добавляется со следующим свободным индексом. merge=False — полная перезапись.
"""
import json
import re
from pathlib import Path

from .common import emit


def _load_existing(base_dir):
    tf = Path(base_dir) / 'tracks_all.json'
    if tf.exists():
        try:
            return json.loads(tf.read_text(encoding='utf-8'))
        except Exception:
            return {}
    return {}


def extract_playlists(urls, base_dir, on_event=None, stop_event=None, merge=True):
    """urls — список ссылок open.spotify.com/playlist/<id>. Пишет tracks_all.json
    и queries_NN.txt. Возвращает {'tracks', 'total', 'errors', 'ok'}.

    Защита от перезаписи: если не удался ни один плейлист и existing пуст —
    tracks_all.json не трогается (иначе RU-блок стёр бы всё пустым)."""
    from spotapi.public import PublicPlaylist

    base_dir = Path(base_dir)
    existing = _load_existing(base_dir) if merge else {}

    # sidecar key → url: merge-режим не терял бы ссылки на плейлисты,
    # которых нет в текущем batchе (playlists.txt может быть короче)
    urls_f = base_dir / 'playlist_urls.json'
    urls_map = {}
    if urls_f.exists():
        try:
            urls_map = json.loads(urls_f.read_text(encoding='utf-8'))
        except Exception:
            urls_map = {}

    # имя плейлиста (без префикса «NN ») → ключ; занятые индексы
    by_name = {}
    used = set()
    for k in existing:
        m = re.match(r'^(\d{2}) (.+)$', k)
        if m:
            by_name[m.group(2)] = k
            used.add(int(m.group(1)))
    nxt = [1]

    def next_key(name):
        while nxt[0] in used:
            nxt[0] += 1
        used.add(nxt[0])
        key = f'{nxt[0]:02d} {name}'
        by_name[name] = key
        return key

    all_tracks = dict(existing)
    errors = []
    n_ok = 0

    for i, url in enumerate(urls, 1):
        if stop_event is not None and stop_event.is_set():
            break
        pid = url.rstrip('/').split('/')[-1].split('?')[0]
        emit(on_event, {'type': 'pl_start', 'i': i, 'url': url})
        try:
            p = PublicPlaylist(pid)
            info = p.get_playlist_info()
            pl = info['data']['playlistV2']
            name = pl.get('name', f'playlist{i}')
            rows = []
            for page in p.paginate_playlist():
                items = page.get('items', []) if isinstance(page, dict) else []
                for it in items:
                    tv2 = it.get('itemV2', {})
                    t = tv2.get('data') if tv2.get('__typename') == 'TrackResponseWrapper' else None
                    if t is None:
                        tv3 = it.get('itemV3', {})
                        t = tv3.get('data') if isinstance(tv3, dict) else None
                    if not isinstance(t, dict) or t.get('__typename') != 'Track':
                        continue
                    title = t.get('name', '')
                    artists = [a['profile']['name']
                               for a in t.get('artists', {}).get('items', [])
                               if a.get('profile', {}).get('name')]
                    tid = t.get('id') or (t.get('uri') or '').split(':')[-1]
                    q = f"{artists[0] if artists else '?'} - {title}"
                    td = t.get('trackDuration') or {}
                    dur = td.get('totalMilliseconds') if isinstance(td, dict) else None
                    rows.append({'title': title, 'artists': artists, 'id': tid,
                                 'query': q, 'duration': dur})
            # дедуп внутри плейлиста по Spotify id, порядок сохраняется
            seen = set()
            uniq = []
            for r in rows:
                if r['id'] not in seen:
                    seen.add(r['id'])
                    uniq.append(r)
            # то же имя → ключ на месте; новое → следующий свободный индекс
            key = by_name.get(name) or next_key(name)
            all_tracks[key] = uniq
            urls_map[key] = url
            (base_dir / f'queries_{key[:2]}.txt').write_text(
                '\n'.join(r['query'] for r in uniq), encoding='utf-8')
            n_ok += 1
            emit(on_event, {'type': 'pl_done', 'i': i, 'name': name, 'key': key,
                            'rows': len(rows), 'uniq': len(uniq)})
        except Exception as e:
            errors.append({'i': i, 'url': url, 'error': str(e)})
            emit(on_event, {'type': 'pl_fail', 'i': i, 'url': url, 'error': str(e)})

    if all_tracks:
        (base_dir / 'tracks_all.json').write_text(
            json.dumps(all_tracks, ensure_ascii=False, indent=1), encoding='utf-8')
        urls_f.write_text(json.dumps(urls_map, ensure_ascii=False, indent=1),
                          encoding='utf-8')
    total = sum(len(v) for v in all_tracks.values())
    emit(on_event, {'type': 'done', 'total': total,
                    'playlists': len(all_tracks), 'errors': errors})
    return {'tracks': all_tracks, 'total': total, 'errors': errors, 'ok': n_ok}