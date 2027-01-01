# Spotify Rescue

Spotify-плейлисты → **MP3 320 kbps** через YouTube Music. Одно приложение,
localhost, браузерный UI: **извлечение → загрузка → сводка**. Дедуп треков
между плейлистами, плоская библиотека + `.m3u` на каждый плейлист.

> 📖 **[Инструкция для не-айтишников](INSTRUCTIONS.md)** — passo shagovo:
> установка Python и ffmpeg, запуск, три шага в браузере, копирование на
> телефон, «если что-то не работает». Для остальных ниже — техническая часть.

```
Spotify (только этап 1)              YouTube Music (этап 2)
ссылка на плейлист ──► spotapi       поиск «Артист - Трек» ──► yt-dlp
web-player credentials       ──►     ffmpeg ──► MP3 320k + теги
(tracks_all.json)                    music/ плоско + .m3u на плейлист
```

Spotify нужен **только для извлечения** — дальше работают YouTube и локальная
библиотека. 2700 треков ≈ 17 GB за один прогон.

## Требования

- **Python 3.10+** (проверено на 3.13)
- **ffmpeg** и **deno** в PATH:

  ```bat
  winget install Gyan.FFmpeg
  winget install DenoLand.Deno
  ```

  deno нужен yt-dlp для расшифровки signatures (без него часть видео отваливается).
  Пути детектятся автоматически (winget-glob'ы), переопределяются в `config.json`.
- `pip install -r requirements.txt`

## Установка и запуск

```bat
git clone <repo> && cd revenge2Spotify
pip install -r requirements.txt
copy config.example.json config.json    &rem опционально; без него дефолты + автодетект тулзов
py app.py
```

→ **http://127.0.0.1:8765**

- порт: `py app.py 9000`
- LAN (другой телефон/ПК в сети): `py app.py --host 0.0.0.0`
- стоп: Ctrl+C. Прогресс джобы лежит в `jobs.json` — после рестарта показывается
  как `interrupted`.

## Три шага

### 1 — Извлечение (Spotify)

- **VPN: не-RU** (любая страна): spotapi добывает web-player credentials с
  open.spotify.com; на RU-странице маркер `appServerConfig` не рендерится →
  извлечение падает. Дальше Spotify не нужен.
- **«Проверить доступность Spotify»** — ✅/⛔ до долгого прогона.
- Вставить ссылки (по одной в строке; предзаполняются из `playlists.txt`) →
  **«Извлечь»**.
- **Merge-режим**: тот же плейлист → обновление на месте (`01 Вал` остаётся `01`),
  новый → следующий свободный индекс. Ничего не затирается.

### 2 — Загрузка (YouTube Music)

- **VPN: residential или WARP** (не датацентровый): US-датацентровый IP →
  «Sign in to confirm you're not a bot».
- **или cookies**: в поле — имя браузера (`firefox` рекомендуется: залогинен в YT
  и не app-bound-шифрует куки, в отличие от Chrome/Edge) или путь к cookies.txt,
  или **drag&drop** файла → сохранится рядом с config и пропишется в настройки.
- **Карточки плейлистов**: чекбоксы выбора + `X/Y на диске` + бар. Новые
  плейлисты выбираются по умолчанию, снятые — уважаются. Растут вживую по
  ok-событиям.
- `workers` — параллельных загрузок (дефолт 4; 6–8 если IP не рвёт соединение).
- `limit` — потолок треков за прогон (0 = все; для теста cookies/VPN поставь 5).
- **«Проверить YouTube»** — поиск + yt-dlp -J до часового прогона.
- **Стоп** = после текущих треков (не kill).
- Прогресс: полоса в хедере (`n/total`, ok/skip/err, текущий трек, ⏱ elapsed).
- Лог: по умолчанию только прогресс и статусы; галочка «треки» — каждый трек.

### 3 — Сводка

- Пер-плейлист present/unique, m3u-чипсы, missing-список.
- **«Добрать недостающее»** — retry по вариантам запросов (без пунктуации,
  `videos` вместо `songs` — topic-версия того же трека).
- **«Пересобрать m3u»** — перезаписать все `.m3u` из библиотеки.

## TrackFix — исправление несовпадений

Fallback `find_video` брал первый результат ≤ 900 сек — для нишевых артистов
это иногда **чужой трек или микс**. Страница `/trackFix` для проверки и
перекачки:

- **`GET /trackFix`** — список треков, ▶-плеер (`/music/<файл>`, Range 206),
  фильтры: плейлист / имя / «только ⚠».
- **⚠-флаг** — `|dur_file − dur_spotify| > 45 сек`. Spotify duration
  мапится из `trackDuration.totalMilliseconds` при извлечении (нужна
  ре-экстракция под VPN — старые строки без duration не флажатся).
- **«Исправить»** — живой поиск кандидатов (`variants`, songs+videos,
  кап 24): **YT-ссылка** (новая вкладка) + **«Скачать»** → `_dl`-перезапись
  + rebuild m3u.
- **`fixes.json`** — stem'ы исправленных; sync форсирует их копию
  (MTP-дельта по имени бы пропустила: то же имя, другое содержимое).

```
http://127.0.0.1:8765/trackFix
```

## Cookies

- **Браузер**: `firefox` / `chrome` / `edge` → `--cookies-from-browser`.
  Firefox самый надёжный: Chrome/Edge шифруют куки app-bound.
- **cookies.txt**: расширение «Get cookies.txt LOCALLY» или «Cookie-Editor»
  на music.youtube.com → drag&drop в поле cookies.
- ⚠ Это **полная сессия аккаунта** — не коммитить, не пересылать.

## CLI (для отладки)

```bat
py extract.py          &rem извлечение из playlists.txt
py download_all.py     &rem полный download (skip-if-exists) + m3u
py retry_missing.py    &rem добивка missing
```

Кириллица/CJK в консоли Windows — запускать с `PYTHONUTF8=1`.

## Библиотека

```
music/
  Artist - Title.mp3        &rem плоско, 320 kbps, теги title/artist (БЕЗ album)
  01 Плейлист.m3u           &rem utf-8-sig, относительные пути, #EXTINF:<sec>,Артист - Трек
tracks_all.json             &rem результат извлечения: плейлист → строки треков
```

- **Дедуп** — `norm(артист + название)`, **не** Spotify id: id артефакт альбомов/
  мастеров (одно имя имеет 2–3 разных id). Каноническое имя файла = первое
  вхождение ключа. Трек из 4 плейлистов = 1 файл + 4 m3u.
- **m3u** — относительные пути (голые имена): работают и на ПК, и на телефоне.

## Грабли (проверено в бою)

- **RU IP** → extract падает `IndexError` (appServerConfig не рендерится).
- **US datacenter IP** → бот-чек при загрузке; residential/WARP или cookies.
- **CJK** → `norm()` режет `[^\w]` (unicode), а не `[a-zа-я0-9]`: «化け猫» и
  «聖者の行进» не схлопываются в один пустой ключ.
- **feat-варианты** → canonical stem (первое вхождение побеждает), иначе
  «(feat. X) - …» и «… - …» = два файла + рассинхрон m3u.
- **Тег album** → не пишем: мешает плееру искать обложку по title+artist.
- **WinError 123** → `?` в именах папок (sanitize при создании каталогов).
- **SSE** → EventSource авто-reconnect'ится; сервер читает `Last-Event-ID`;
  ring buffer чистится при старте новой джобы (иначе replayPrevious-джобы).
- **extract с одной ссылкой** → merge, не перезапись tracks_all.json.

## Структура репозитория

```
app.py                  &rem launcher: py app.py [порт] [--host HOST]
extract.py / download_all.py / retry_missing.py   &rem CLI-обёртки
spotify_rescue/         &rem пакет: common, config, library, extractor,
                        downloader, retriever, server (FastAPI + JobRunner + SSE)
web/index.html          &rem UI: хедер + 3 шага, vanilla JS + EventSource
config.example.json     &rem шаблон конфига (→ config.json)
playlists.example.txt   &rem шаблон списка ссылок (→ playlists.txt)
plan.md                 &rem внутренний план и решения (фазы 0–3)
```

Не в гите (генерится/машинно-зависимо): `music/`, `tracks_all.json`,
`jobs.json`, `queries_*.txt`, `errors_all.log`, `cookies.txt`, `config.json`,
`playlists.txt`, `friend-kit/`, `*.zip`, `__pycache__/`.

## Другу / второй машине

1. `git clone` (или zip репозитория) → `pip install -r requirements.txt`
2. ffmpeg + deno (winget)
3. `py app.py` → браузер
4. VPN под каждый этап: не-RU для извлечения, residential/WARP (или cookies)
   для загрузки.
5. Целевая папка sync — **отдельная** (`Music\Spotify Rescue`), не вперемешку
   с личной музыкой: «удалить все m3u» перед копированием снесёт и ручные
   плейлисты.
6. Готовую библиотеку (`music/`) можно просто скопировать — m3u с относительными
   путями работают на любой машине.