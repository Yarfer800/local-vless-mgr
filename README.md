# vless-mgr

Парсер бесплатных VLESS-конфигов → проверка живости → публикация подписок
(Marzban / sing-box / plain text) с авто-балансировщиком.

```
TXT-источники (URL) → parse vless:// → probe (TCP + TLS) → GeoIP → подписки + backend
```

---

## Что это

Раз в час (по умолчанию) сервис:

1. Скачивает TXT-файлы со ссылками `vless://`
2. Парсит их (uuid, адрес, порт, TLS / Reality / WS / gRPC / HTTP, flow)
3. Проверяет серверы: DNS → TCP connect → TLS handshake (для `security=tls`)
4. Отбрасывает мёртвые и медленные (по умолчанию >1000 мс)
5. Определяет страны через ip-api.com (батчами по 100 адресов)
6. Пишет `configs.txt`, `best.txt`, `sub.json`
7. Публикует результат в выбранный backend

Ранее проверенные живые серверы **всегда** перепроверяются первыми, поэтому
выдача не «мигает» от цикла к циклу.

---

## Быстрый старт (Docker)

```bash
git clone <repo> && cd vless-mgr
cp .env.example .env      # при желании поправьте BACKEND / SOURCES
mkdir -p data
docker compose up -d --build
```

Создать админа в Marzban (один раз, пароль по умолчанию `admin`):

```bash
docker compose exec marzban sh -c 'printf "\n\n" | python /code/marzban-cli.py admin create -u admin --sudo'
```

---

## Эндпоинты подписок

Отдаёт контейнер `sub-server` (по умолчанию порт `8080`):

| Ссылка | Формат | Для кого |
|---|---|---|
| `http://localhost:8080/sub` | **Sing-box JSON** | sing-box / Hiddify: все серверы + `urltest` balancer «🇺🇳 Best» |
| `http://localhost:8080/sub.json` | то же | для клиентов, которым нужен явный `.json` |
| `http://localhost:8080/sub.txt` | Plain text | v2rayNG, Nekobox, V2Box, Streisand и любые другие |
| `http://localhost:8080/best` | Plain text | только топ-10 самых быстрых |
| `http://localhost:8000` | Web UI | панель Marzban |

Пока первый цикл не завершился, файлов нет — сервер отвечает `503` с
`Retry-After: 60` (а не пустым ответом). Файлы пишутся атомарно
(`tmp` + `rename`), поэтому клиент никогда не получит обрезанную подписку.

### Как работает балансировка

**`/sub` (sing-box).** Генерируется полноценный конфиг:

```json
{
  "inbounds": [{ "type": "mixed", "tag": "mixed-in", "listen": "127.0.0.1", "listen_port": 2080 }],
  "outbounds": [
    { "type": "vless", "tag": "V01", "...": "..." },
    { "type": "urltest", "tag": "🇺🇳 Best", "outbounds": ["V01", "V02"], "interval": "1m" },
    { "type": "direct", "tag": "direct" }
  ],
  "route": { "final": "🇺🇳 Best" }
}
```

Reality-серверы получают `tls.reality` (`public_key` + `short_id`) и `utls`,
TLS-серверы — `tls` c `server_name` и fingerprint. Серверы на транспортах
`kcp`/`quic` (их нет в актуальном sing-box) и Reality без `pbk` в этот файл
не попадают — они остаются в `configs.txt`/`best.txt`.

**Marzban.** Живые серверы **не** становятся пользователями с чужими uuid —
они добавляются в Xray как `outbounds`, а рядом создаётся:

* inbound `vless-auto` на свободном порту из `MARZBAN_INBOUND_PORT_RANGE`;
* `balancers: [{ tag: "vls-mgr", selector: ["vls-mgr-"], strategy: { type: "leastPing" } }]`;
* правило роутинга `inboundTag: ["vless-auto"] → balancerTag: "vls-mgr"`;
* `observatory` для измерения задержек.

Пользователи Marzban — это клиенты **нашего** inbound, их трафик реально уходит
через выбранный живой сервер. Конфиг ядра обновляется и перезапускается только
при изменениях; пользователи создаются/обновляются идемпотентно (uuid детерминирован),
а исчезнувшие серверы удаляются из Marzban автоматически.

> Порт inbound-а должен быть доступен снаружи: в compose опубликован диапазон
> `MARZBAN_INBOUND_PORT_RANGE` (по умолчанию `20000-20100`).

---

## Конфигурация

Все параметры читаются из `.env` / переменных окружения (см. `.env.example`).

| Переменная | По умолчанию | Описание |
|---|---|---|
| `SOURCES` | встроенный фид | TXT-URL со ссылками, через запятую или JSON-массив |
| `BACKEND` | `json` | `json` \| `marzban` \| `xray` \| `all` |
| `PROBE_TIMEOUT` | `5` | таймаут DNS/TCP/TLS на сервер, сек |
| `PROBE_CONCURRENCY` | `20` | параллельных проверок |
| `PROBE_SAMPLE` | `300` | `0` — проверять всё; `N` — ранее живые + случайное добор до N |
| `MAX_LATENCY_MS` | `1000` | медленнее — не публикуем |
| `GEOIP_ENABLED` | `true` | определять страны (флаги в названиях) |
| `GEOIP_URL` | `http://ip-api.com/batch` | бесплатный тариф ip-api работает только по HTTP |
| `DATA_DIR` | `data` | куда писать подписки и состояние |
| `SUB_PORT` | `8080` | порт `sub-server` |
| `SUB_INBOUND_PORT` | `2080` | локальный mixed-inbound внутри sing-box конфига |
| `SUB_INSECURE` | `true` | разрешать невалидные сертификаты в sing-box фиде |
| `BEST_COUNT` | `10` | сколько серверов в `best.txt` |
| `MARZBAN_URL` | — | обязателен для `BACKEND=marzban` |
| `MARZBAN_USERNAME` / `MARZBAN_PASSWORD` | — | доступ к API панели |
| `MARZBAN_TIMEOUT` | `20` | таймаут HTTP-запросов к Marzban |
| `MARZBAN_INBOUND_PORT` | `0` | `0` — взять первый свободный из диапазона |
| `MARZBAN_INBOUND_PORT_RANGE` | `20000-20100` | диапазон для авто-выбора порта |
| `INBOUND_REMARK_PREFIX` | `[VLS-MGR]` | префикс имён создаваемых пользователей |
| `INTERVAL` | `3600` | период цикла в режиме `--daemon` |
| `STATE_FILE` | `data/state.json` | состояние между циклами |
| `LOG_LEVEL` | `INFO` | уровень логов |

---

## Локальная разработка

```bash
uv sync                    # venv + зависимости (включая dev-группу)
uv run local-vless-mgr --once
uv run pytest              # 96 тестов
uv run ruff check .
```

`python main.py` тоже работает из корня репозитория (тонкий шим над пакетом).
Версия Python — 3.13 (см. `.python-version`, `pyproject.toml`, `Dockerfile`).

### Структура

```
src/local_vless_mgr/
├── cli.py            # аргументы, баннер, логирование
├── config.py         # pydantic-settings
├── collector.py      # один цикл: fetch → probe → geoip → подписки → backend
├── monitor.py        # run_once / run_daemon
├── models.py         # VLESS-модели, to_uri (percent-encoding), sing-box конвертеры
├── parser.py         # vless:// → VlessConfig (IPv6, flow, reality, дедупликация)
├── fetcher.py        # параллельная загрузка TXT-источников
├── prober.py         # DNS + TCP + TLS handshake, bounded worker pool
├── geoip.py          # ip-api.com батчами по 100
├── subscription.py   # configs.txt / best.txt / sub.json
├── state.py          # стабильный сэмплинг и состояние между циклами
├── subserver.py      # aiohttp-сервер подписок
├── utils.py          # атомарная запись файлов
└── backends/
    ├── json_file.py
    ├── xray_outbound.py
    └── marzban.py
```

---

## Ограничения

* **Reality** проверяется только на уровне TCP: корректный handshake требует
  reality-ключа клиента, а не обычного TLS.
* **TLS-проверка** выполняет реальный handshake без проверки сертификата.
* Транспорты `kcp`/`quic` не попадают в sing-box-фид (удалены из sing-box),
  но остаются в текстовых подписках.
* Бесплатный ip-api: ≤100 IP за запрос и ~15 запросов/мин — больше 1500 живых
  серверов за цикл страна может остаться неопределённой (флаг не ставится).
* `SUB_INSECURE=true` отключает проверку сертификатов в sing-box-подписке:
  у большинства бесплатных серверов они самоподписанные.
