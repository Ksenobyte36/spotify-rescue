# Spotify Rescue — план приложения

Пайплайн «плейлисты Spotify → MP3 через YouTube Music» из набора скриптов +
SKILL.md для LLM превращается в готовое приложение с браузерным UI на localhost.

Дата: 30.12.2026. Эталонные данные проекта (для сверки/тестов): 8 плейлистов,
2705 треков → 2430 mp3 + 8 m3u, 17 GB, 320 kbps.

---

## Ключевые решения

1. **Всё исполнение — на ПК.** Телефон — только плеер: скопированная папка
   `music/` + любой m3u-плеер (Musicolet, VLC, PowerAmp). Относительные пути в
   m3u = голые имена, m3u лежит в корне рядом с mp3 → импортируется как есть.
   LAN-пульт (телефон как remote к PC) и Termux — опционально, вне scope v1.
2. **UI — три шага**, разделённые по местам, где человек выходит из UI наружу.
   Во всём пайплайне таких мест ровно два: переключить VPN на не-RU (Spotify)
   и переключить VPN под YouTube. Шагов три, «дыр» в физическом процессе две —
   они ровно на границах шагов.
3. **Стек**: FastAPI + uvicorn; фронт — один `index.html` (vanilla JS +
   EventSource/SSE), без сборки и npm.
4. **Логику не переписывать, а параметризовать**: скрипты → пакет
   `spotify_rescue/` (`BASE`/music_dir из конфига, `print()` → колбэки-события,
   dict-результат). Тонкие CLI-обёртки остаются (отладка, друг с LLM, страховка).

## Состояние проекта (уже решено, зафиксировано в коде)

- Раскладка: **плоский `music/` + `.m3u` на плейлист** (вместо папки на
  плейлист). Дедуп по **norm(артист + название)**, НЕ по Spotify id: id —
  артефакт альбомов/мастеров (26 имён имеют по 2–3 разных id).
- **`canonical_stem`**: каноническое имя файла на norm-ключ (первое вхождение
  побеждает) — иначе варианты «Dancin (feat. Luvli) - Krono Remix» / «Dancin -
  Krono Remix» плодят дубли.
- **`norm()` чистит `[^\w]`**, а не `[a-zа-я0-9]` — иначе CJK-названия
  («化け猫», «聖者の行進») схлопываются в пустой ключ.
- **Тег album не пишем** (мешает плееру искать обложку); существующая
  библиотека уже зачищена (`strip_album.py`).
- Resume: skip-if-exists (>100KB). Ошибки → `errors_all.log`.
- m3u: utf-8-sig, `#EXTINF:<сек>,Артист - Трек`, относительные пути = голые
  имена; `download_all.py` пересобирает их в конце каждого прогона.

## Spotify-credentials при извлечении (проверено по коду)

Своего developer-ключа **нет и не нужно**. extract.py чистый, spotapi 1.2.8
ничего не хардкодит (grep по hex-ключам — пусто; solvers/ = опциональные
capmonster/capsolver для recaptcha) — всё добывается в рантайме у самого
Spotify (`spotapi/client.py`):

1. `get_session()`: GET open.spotify.com → парсится
   `<script id="appServerConfig" type="text/plain">` (base64-JSON в HTML) →
   clientVersion, recaptcha-ключ; device_id = cookie `sp_t` из ответа.
2. `_get_auth_vars()`: GET `open.spotify.com/api/token?productType=web-player`
   (+ TOTP-параметры) → в ответе **accessToken и clientId веб-плеера самого
   Spotify** — публичные сессионные, те же, что у браузерного плеера.
3. `get_client_token()`: POST clienttoken.spotify.com с client_version /
   client_id / device_id.

Хардкод — только URL-ы и маркер appServerConfig.

Откуда в памяти «ключ из developer.spotify.com»: ранняя попытка через
**официальный Web API** (свой client_id/secret) → «Active premium subscription
required for the owner of the app» (с 2024/25 Spotify требует премиум у
владельца developer-приложения). Тупик, записан в диагностике SKILL.md.
Рабочий путь — web-player-токены spotapi: ни аккаунта, ни developer-приложения,
только не-RU IP.

Следствие для UI: шаг 1 не требует spotify-ключей в настройках — только не-RU IP.
Probe шага 1 точный: «GET open.spotify.com → маркер appServerConfig есть?»
(именно его отсутствие на RU-странице блока роняло spotapi с IndexError).

---

## Архитектура

```
revenge2Spotify/
├── spotify_rescue/
│   ├── __init__.py
│   ├── common.py       # norm, sanitize, canonical_stem, track_stem
│   ├── config.py       # find_exe (ffmpeg/deno/yt-dlp), config.json
│   ├── extractor.py    # spotapi: URL → tracks_all.json (колбэки прогресса)
│   ├── downloader.py   # ytmusicapi + yt-dlp + ffmpeg, пул потоков, события
│   ├── retriever.py    # retry_missing (варианты запросов)
│   ├── library.py      # scan-статусы файлов, write_m3u, dedup-отчёт, missing
│   └── server.py       # FastAPI + SSE + отдача web/index.html
├── web/index.html      # single-file UI: 3 шага + хедер, vanilla JS
├── app.py              # launcher: uvicorn server:app
├── extract.py / download_all.py / retry_missing.py   # тонкие CLI (обратно совместимые)
├── config.json         # music_dir, workers, cookies, limit
├── tracks_all.json     # состояние извлечения
├── jobs.json           # состояние текущей/последней job (crash-view)
└── music/              # плоская библиотека + m3u
```

Зависимости: `fastapi`, `uvicorn`, `spotapi`, `ytmusicapi`, `yt-dlp`, `mutagen`,
внешне: `ffmpeg`, `deno`.

## API

| Endpoint | Что делает |
|---|---|
| `GET /` | index.html |
| `GET /api/state` | {config, env-check, extraction: {done, playlists[], ts}, download: {job?, files}, summary: {missing[], errors[]}} |
| `POST /api/extract` | {urls[]} → SSE-прогресс по плейлистам → tracks_all.json |
| `GET /api/events` | SSE: статусы треков, счётчики ok/skip/err, текущий трек |
| `POST /api/download` | {playlists[], workers, limit, cookies} → фоновая job |
| `POST /api/download/stop` | стоп после текущих треков |
| `POST /api/retry` | добить missing (возврат в шаг 2 с пропавшими) |
| `POST /api/library/rebuild-m3u` | пересобрать m3u |
| `GET /api/logs?tail=200` | хвост errors_all.log |
| `GET/PUT /api/settings` | конфиг |
| `POST /api/probe/spotify` | проверка доступности spotapi (+ IP-echo, опционально) |
| `POST /api/probe/youtube` | probe YouTube: поиск известного трека + info видео (~10 сек) |

Прогресс внутри трека (v2): парсинг строк `--progress` yt-dlp или переход на
python-API `yt_dlp.YoutubeDL` с `progress_hooks`. v1 — статусы по трекам.

---

## UI: три шага + хедер

### Хедер (постоянный)
`config ✓ · tracks_all.json ✓ (8 плейлистов, 30.12) · music: 2430 файлов ·
job: idle/running`. app.py стартует → `GET /api/state` → открывается шаг,
вытекающий из состояния; прошлые шаги кликабельны. **Stepper от состояния, не
линейный wizard** — иначе «качал час, комп уснул, открыл заново» ломает поток.

### Шаг 1 — Настройка и извлечение
- Целевая папка (текстовое поле, дефолт `./music`; browser file-picker на
  localhost глючит — путь текстом надёжнее)
- Ссылки на плейлисты: textarea, по одной в строке (формат playlists.txt)
- **Чек-лист окружения**: ffmpeg / deno / yt-dlp / spotapi — find_exe,
  зелёный/красный
- **Probe spotapi**: GET open.spotify.com → есть ли маркер `appServerConfig`
  (от него зависит работа spotapi) → «✅ доступен / ⛔ RU-блок»; опционально
  IP-echo («твой IP: 🇳🇱»)
- Варнинг-карточка: «на этом этапе нужен не-RU IP» → «Проверить» → «Извлечь»
- Прогресс: по плейлистам (name, totalCount, страниц, треков), SSE
- Завершение: tracks_all.json записан

### Шаг 2 — Загрузка
- Карточки плейлистов: название, треков, «на диске уже: X/Y» (скан music/)
- Варнинг-карточка: «переключи VPN под YouTube» — **другое направление**, чем
  шаг 1: residential или WARP, не датацентровый VPN (бот-чек). Тексты
  предупреждений шагов должны это различать
- **Probe YouTube** перед часовым прогоном (~10 сек): «YouTube: ✅ / ⛔
  bot-check» — ловит проблему cookies до часа провалов, а не после
- Cookies (см. раздел ниже): «auto (firefox) / путь к cookies.txt / загрузка»
- Управление: выбор плейлистов (чекбоксы, по умолчанию все), workers, DL_LIMIT,
  **Start/Stop** (стоп после текущих треков), живой счётчик ok/skip/err,
  текущий трек, хвост ошибок
- Переживает перезагрузку страницы: состояние job с сервера (jobs.json)

### Шаг 3 — Сводка
- Итоги: плейлистов, треков в json, уникальных файлов (сколько дублей схлопнул
  дедуп), на диске, GB, m3u
- **Missing-список + «Добрать»** — ретрай возвращается в шаг 2 только с
  пропавшими (не отдельный шаг)
- «Пересобрать m3u»
- Подсказка про телефон: «скопируй music/ на телефон, импортируй m3u»
- Шаг 3 = он же VIEW библиотеки, пересчитывается в любой момент

---

## Cookies для YouTube

Проблема: «Sign in to confirm you're not a bot» на VPN-IP. Куки YouTube-сессии
— один из рычагов наряду с IP (residential/WARP) и PO-token.

**Почему сам браузерный UI не может их просто взять**: страница на localhost
видит `document.cookie` только своего origin'а — cookies youtube.com для неё
невидимы (per-origin), а ключевые (`LOGIN_INFO`) ещё и HttpOnly. Cross-origin
трюк не работает. Но есть три рабочих пути:

1. **`--cookies-from-browser firefox`** — yt-dlp читает cookies.sqlite Firefox
   напрямую. Firefox не app-bound-шифрует (в отличие от Chrome/Edge на Windows)
   → самый надёжный авто-путь. На этой машине Firefox есть. Ноль UI-работ:
   настройка «cookies source: firefox».
2. **cookies.txt через расширение** — «Cookie-Editor» / «Get cookies.txt
   LOCALLY» на youtube.com → экспорт Netscape-формата. UI принимает путь или
   drag&drop-загрузку → сохраняет cookies.txt. Работает в любом браузере, без
   зависимостей, самый робастный. Куки живут недели-месяцы — экспорт один раз.
3. **`--cookies-from-browser chrome|edge`** — best-effort: на Windows с
   Chrome 127+ app-bound encryption, yt-dlp обходит через elevation-helper,
   иногда требуется UAC, может отваливаться. Держать как опцию.
4. **(v2) Playwright-окно логина**: кнопка «Войти в YouTube из приложения» →
   открывается браузер, юзер логируется, куки собираются через CDP
   (видит и HttpOnly) → cookies.txt. Самый «app-native», но тяжёлая зависимость
   (~50 MB или channel=chrome).

Где в UI: карточка cookies в шаге 2 + в настройках. Валидация cookies.txt:
Netscape-формат, счётчик кук, наличие LOGIN_INFO/SAPISID — предупреждать, если
важных нет. Хranить рядом с config, не коммитить (это полная сессия аккаунта).

Плюс: в kit-версии download_all.py уже есть `COOKIES` env → `--cookies` —
проводка уже есть, остаётся только прокинуть источник из UI.

**Важная оговорка**: куки не панацея — бот-чек с 2024/25 stricter (PO-token),
иногда рычаг только IP. Поэтому probe YouTube в шаге 2 и стоит перед прогоном:
он говорит, какой рычаг нужен.

---

## Грабли

1. **Одна job за раз** — UI блокирует Start, jobs.json для crash-view.
2. **Юникод везде**: utf-8-sig m3u, PYTHONUTF8, cp1251-консоль.
3. **spotapi требует не-RU IP** только на этапе 1 — варнинг-баннер в шаге 1.
4. ytmusicapi синхронный → живёт в worker-потоках пула (как сейчас).
5. Повторный extract перезаписывает tracks_all.json — не запускать во время
   активной job; шаг 2 показывает новые плейлисты как «0/N на диске».
6. CLI-обёртки не убирать — страховка и путь для друга с LLM.
7. NTFS регистронезависимость — скан-статусы через те же норм-ключи.

---

## Фазы

| Фаза | Что | Объём |
|---|---|---|
| **0. Рефактор** | скрипты → пакет spotify_rescue/, конфиг, CLI-обёртки, тест «CLI работает как раньше» | ~полдня |
| **1. API** | FastAPI, job-runner, SSE, endpoints, probe'ы, cookies-проводка | ~полдня |
| **2. UI** | index.html: хедер + 3 шага, статусы, прогресс, логи, настройки | 1–1.5 дня |
| **3. Упаковка** | run.bat/venv-launcher для друга, README, (опц. LAN-bind) | ~полдня |

Итого — выходные.

---

## Статус

- **Фаза 0 ✅** — пакет `spotify_rescue/` (common, config, library, extractor,
  downloader, retriever) + тонкие CLI-обёртки + config.json. Тесты «CLI работает
  как раньше»: skip=2705, m3u 8/8 байт-в-байт, missing=0, extract-защита от
  перезаписи (md5 tracks_all.json), юнит CJK/feat/sanitize.
- **Фаза 1 ✅** — `server.py` (FastAPI + JobRunner + SSE ring buffer +
  jobs.json crash-view), `app.py`, probes (spotify: appServerConfig-маркер;
  youtube: поиск + yt-dlp -J), settings GET/PUT, stop (стоп после текущих,
  stopped-статистика). curl-тесты: state/logs/settings/probes/download/retry/
  rebuild-m3u/extract(RU-fail+защита)/stop (детерминированный: stopped=2705).
  Исправлено по ходу: SettingsBody без ffmpeg/deno (500 на PUT), UnboundLocalError
  в SSE-генераторе (sent должен быть локален в gen).
- **Фаза 1.5 ✅** — баги из живого UI + восстановление:
  - SSE reconnect storm: EventSource авто-reconnect на `?last=0` + сервер
    игнорировал `Last-Event-ID` → бесконечный replay буфера. Фикс: сервер
    читает заголовок, клиент закрывает ES на `end`.
  - done-кейс UI был заточен под download (extract шлёт total/playlists/
    errors → `ok=undefined`); добавлен кейс pl_start.
  - **extractor merge-режим**: тот же плейлист → обновление на месте, новый →
    следующий свободный индекс. Раньше одиночный extract из UI затирал
    tracks_all.json одним плейлистом (случилось вживую: 8 плейлистов → 1
    RoboQuest; восстановлено ре-экстрактом 9 ссылок).
  - **Cookies**: `cookie_args()` — путь → `--cookies`, имя браузера →
    `--cookies-from-browser`. Config `cookies=firefox`: Firefox залогинен в YT
    и не app-bound-шифрует куки — bot-check проходит и с US VPN IP (проверено:
    29 треков RoboQuest скачались через куки).
- **Фаза 2 ✅** (2026-06-30) — полировка UI:
  - прогресс-события на skip-пути (`report()` в downloader): all-skip прогон
    теперь даёт 273 progress-события вместо нуля (2734/10);
  - `/api/state`: пер-плейлист `{name, tracks, unique, present}` + missing_preview 300;
  - `POST /api/cookies` — загрузка cookies.txt из браузера (JSON → cookies.txt
    рядом с config + прописать путь в настройки);
  - `index.html` v2: карточки плейлистов с чекбоксами и present/unique-барами,
    кнопки все/ничего, прогресс-полоса в хедере (n/total, ok/skip/err, текущий
    трек, ⏱ elapsed), фильтр логов (треки — off по умолчанию), cookies
    drag&drop + «файл…» + «firefox», missing-список (scroll), m3u-чипсы,
    статус-бейджи шагов, scroll-nav по шапкам.
  - Проверено curl'ом: state-статистика плейлистов (02: 838→832→832 и т.д.),
    cookies-upload (73 байта → config), 273 progress на all-skip, выбор
    плейлиста (`["09 RoboQuest"]` → skip=29).
- **Фаза 3 ✅** (2026-06-30) — подготовка к публикации:
  - `README.md`: как работает (диаграмма), требования (Python, ffmpeg+deno
    winget), установка/запуск, три шага с VPN-гайдами, cookies (браузер vs
    cookies.txt), CLI-обёртки, структура библиотеки, дедуп, грабли (боевые),
    структура репозитория, флоу для друга/второй машины;
  - `.gitignore`: music/, tracks_all.json, jobs.json, queries_*.txt,
    errors_all.log, cookies.txt, config.json, playlists.txt, friend-kit/,
    *.zip, restructure/strip_album, __pycache__, логи/бэкапы/ОС;
  - `requirements.txt` (>=пины), `config.example.json`, `playlists.example.txt`;
  - `git init -b main` → коммит `6b910c6` (19 файлов, 2225 insertions);
    проверки: music/tracks_all/config/playlists/queries не в индексе.
  - `friend-kit/` и zip остаются на диске (портативный кит) но не едут в репо —
    clone + README их заменяют. run.bat/venv не сделаны намеренно: `py app.py`
    + requirements покрывают оба сценария.
- **Фаза 4 ✅** (2026-06-30) — Δ-копия библиотеки (sync на телефон/диск/шару):
  - `spotify_rescue/sync_lib.py`: fs-режим (диск/шара, shutil, дельта по
    имени+размеру) и MTP-режим (Shell COM через pywin32; **MTP не отдаёт
    размеры** — дельта по имени); m3u всегда перезаписываются;
  - `_walk_mtp`: «Этот компьютер» — контейнер (срезается), дальше устройство
    → папки. Два бага пойманы на живом телефоне: опечатка в `_DESKTOP_PARTS`
    («этомткомпьютер» вместо «этоткомпьютер») и strip жил в `sync_mtp`
    вместо `_walk_mtp`;
  - `POST /api/sync {target}` (job kind `sync`), цель запоминается в
    `config.sync_target`, прогресс — стандартные progress-события (добавлен
    `total` в stats джобы); стоп — общая кнопка;
  - UI: секция «Копировать библиотеку» в шаге 3, prefill цели из config,
    заметка последнего результата (mode/copied/skipped/GB/сек);
  - Тесты: юнит delta (skip/re-copy/m3u-перезапись), `_is_fs_like` ×5,
    MTP error path через API, живой dry-walk: OnePlus 13R подключён,
    2438 файлов на телефоне, delta = 393 файла / 3.5 GB (догнать 09–16).
  - **MTP-бои (живой телефон, 2807 mp3 + 16 m3u ≈ 3.5 GB)**:
    - shell copy-движок **message-driven** → без `PumpWaitingMessages`
      CopyHere висит вечно (0 arrivals за 30 сек; с pump'ом файл приезжает);
    - CopyHere **строковым путём молча не срабатывает** на MTP-цели →
      FolderItem через ParseName в namespace источника;
    - **rapid-fire CopyHere ломает FOF_SILENT**: 30 rapid → 30 progress-окон,
      осиротевших («закройся» = сообщение в apartment'е вызывающего
      потока; 263 окна висели на сервере). Фикс — **неглубокая очередь**:
      wait arrivals каждого файла (cap 15 сек), m3u-перезаписи без ожидания;
    - Count-based arrivals врут при перезаписи (m3u уже на месте → Count
      не растёт → вечное ожидание) → **верификация по ИМЕНАМ** + missing
      в result; прогресс теперь честный per-file;
    - `py-spy dump` — диагностика «дедлок vs жив»: поток idle в _pump →
      не дедлок; git-bash `kill` капризничает → `taskkill /F` по pid из
      `Get-NetTCPConnection -LocalPort 8765`;
    - итог: sync на уже синхронный телефон = 1 сек, 0 окон, missing [].