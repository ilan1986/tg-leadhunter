# Grok бот-лидоруб для Telegram

Grok бот ищет потенциальных клиентов в Telegram-чатах по ключевым словам, а также заказы и вакансии в каналах. Он присылает карточки лидов с готовым первым сообщением.

Автор: Илья Егоров, контакт: https://t.me/egorovsdigital

## Что делает бот

1. Входит в ваш Telegram-аккаунт.
2. Вступает в указанные чаты и подписывается на каналы с паузами.
3. Читает новые сообщения, отбирает запросы по ключевым словам и убирает повторы.
4. Готовит карточку лида: чат, автор, текст, ссылка и черновик первого сообщения.

Бот работает в режиме чтения. Он не пишет потенциальным клиентам сам.

## Установка одной командой

```bash
curl -fsSL https://raw.githubusercontent.com/ilan1986/tg-leadhunter/main/install.sh | bash
```

Скрипт скачивает репозиторий в `/workspace/tg_leadhunter_bot/` (через `git clone` или архив, git не обязателен), копирует `scripts/`, `routine_tools/`, `requirements.txt` и `config.example.json`, сохраняет уже существующую папку `data/` и запускает `scripts/setup_env.sh`.

Другую папку можно задать так:

```bash
TG_LEADHUNTER_DIR=/path/to/bot curl -fsSL https://raw.githubusercontent.com/ilan1986/tg-leadhunter/main/install.sh | bash
```

При первом запуске скопируйте пример конфига и отредактируйте его: ниша, оффер, список чатов, ключевые слова, фразы намерения и минус-слова. Если конфиг уже есть, не перезаписывайте его.

```bash
cd /workspace/tg_leadhunter_bot
cp -n config.example.json data/config.json
```

В раздел `vacancy_channels` добавьте каналы с заказами и вакансиями в список `chats`, например `"@jobs_example"`, и укажите свои ключевые слова. У этого раздела отдельный фильтр, поэтому для вакансий можно не отсеивать слова, которые исключены в обычных чатах. Если список каналов пуст, бот проверяет только чаты.

## Вход в Telegram

Все команды ниже запускайте из папки установки. Рекомендуется режим `own_api`, он указан по умолчанию в `config.example.json`.

### Свой api_id с my.telegram.org (рекомендуется)

1. Откройте https://my.telegram.org и войдите по номеру.
2. Создайте приложение в разделе API development tools.
3. Сохраните `api_id` и `api_hash` в `data/tg_creds.env`:

```bash
TG_API_ID=123456
TG_API_HASH=your_api_hash
```

Либо задайте те же значения в переменных окружения `TG_API_ID` и `TG_API_HASH`.

Проверьте, что в `data/config.json` указано `"auth_mode": "own_api"`, и войдите по QR-коду:

```bash
cd /workspace/tg_leadhunter_bot
./venv/bin/python scripts/tg_auth.py qr-login
```

Откройте Telegram на телефоне: Настройки, Устройства, Подключить устройство. Отсканируйте QR-код из `data/tg_login_qr.png`.

### Вход по номеру и коду

Номер, код и пароль передаются только через переменные окружения.

```bash
export TG_PHONE="+79001234567"
./venv/bin/python scripts/tg_auth.py phone-send-code

export TG_CODE="12345"
./venv/bin/python scripts/tg_auth.py phone-verify
```

### Вход без своих ключей (`quick_desktop`, не рекомендуется)

Флаг `--quick-desktop` позволяет войти с публичными параметрами Telegram Desktop, но на практике Telegram отзывает такие сессии через несколько минут.

```bash
./venv/bin/python scripts/tg_auth.py --quick-desktop qr-login
```

### Облачный пароль (2FA)

Если на аккаунте включён облачный пароль, скрипт вернёт статус `needs_2fa`.

```bash
export TG_2FA_PASSWORD="your_cloud_password"
./venv/bin/python scripts/tg_auth.py finish-2fa
```

Проверка сессии и выход:

```bash
./venv/bin/python scripts/tg_auth.py status
./venv/bin/python scripts/tg_auth.py logout
```

## Что делает каждый скрипт

Рабочая папка: `/workspace/tg_leadhunter_bot`. Интерпретатор: `./venv/bin/python`.

| Файл | Назначение |
| --- | --- |
| `scripts/setup_env.sh` | Создаёт `venv/` и устанавливает зависимости из `requirements.txt` |
| `scripts/tg_common.py` | Общие функции: конфиг, база данных, подключение к Telegram |
| `scripts/tg_auth.py` | Вход в Telegram по QR-коду или номеру, проверка сессии и выход |
| `scripts/tg_monitor.py` | Читает чаты из `chats` и каналы из `vacancy_channels`, отбирает сообщения, извлекает контакты из объявлений и сохраняет результат в `data/last_candidates.json` |
| `scripts/tg_dedup.py` | Находит одинаковые и похожие объявления, в том числе опубликованные в разных каналах |
| `scripts/tg_forward.py` | Пересылает готовую карточку лида себе или заказчику |
| `routine_tools/real_join.py` | Рекомендуемый способ вступления в публичные чаты: проверяет реальное членство и вступает не чаще одного чата в час |
| `routine_tools/subscribe_channels.py` | Постепенно подписывает аккаунт на каналы из `vacancy_channels` |
| `routine_tools/peek_ctx.py` | Показывает сообщения перед найденным сообщением, чтобы понять контекст |
| `scripts/tg_join_chats.py` | Ручное вступление в чаты, в том числе по закрытым пригласительным ссылкам |

## Команды скриптов

Проверить, в каких чатах состоит аккаунт, и вступить в следующий чат:

```bash
./venv/bin/python routine_tools/real_join.py
./venv/bin/python routine_tools/real_join.py --join
```

Чтобы пропустить отдельные чаты, передайте первым аргументом JSON-список:

```bash
./venv/bin/python routine_tools/real_join.py '["@chat_example"]' --join
```

Вступить в закрытые чаты по пригласительным ссылкам:

```bash
./venv/bin/python scripts/tg_join_chats.py --dry-run
./venv/bin/python scripts/tg_join_chats.py --max-joins 1
```

Найти лидов в чатах и каналах. После проверки скрипт также постепенно подписывает аккаунт на каналы:

```bash
./venv/bin/python scripts/tg_monitor.py
./venv/bin/python scripts/tg_monitor.py --no-subscribe
```

Посмотреть статус подписок на каналы или запустить подписку вручную:

```bash
./venv/bin/python routine_tools/subscribe_channels.py
./venv/bin/python routine_tools/subscribe_channels.py --subscribe
```

Посмотреть контекст сообщения (`chat_id` и `message_id` из карточки лида):

```bash
./venv/bin/python routine_tools/peek_ctx.py 1234567890 100
```

Офлайн-проверка фильтра на тестовых сообщениях:

```bash
./venv/bin/python scripts/tg_monitor.py --test-file data/test_messages.json --no-save-state
```

Переслать готовую карточку лида себе или заказчику:

```bash
./venv/bin/python scripts/tg_forward.py --text-file data/lead_card.txt --target me
./venv/bin/python scripts/tg_forward.py --text-file data/lead_card.txt --via-bot-api --dry-run
```

Для отправки через Bot API задайте `TG_NOTIFY_BOT_TOKEN` и `TG_NOTIFY_CHAT_ID`.

Полезные флаги:

- `--config`: путь к `config.json`
- `--channels-only` и `--skip-channels`: проверить только каналы или только чаты
- `--no-subscribe`: проверить сообщения без подписки на каналы
- `--max-joins`: лимит вступлений за запуск для `scripts/tg_join_chats.py`
- `--dry-run`: проверка без реальных действий в Telegram
- `--quick-desktop`: вход без своего `api_id` (не рекомендуется)

Рекомендуемый интервал проверки задаётся полем `check_interval_minutes` (по умолчанию 30 минут). Сами скрипты запускаются один раз, поэтому для регулярной работы добавьте запуск в расписание.

## Подключение к Telegram

На компьютере Grok бота Telegram доступен только через веб-трафик. Там бот автоматически использует защищённое WebSocket-подключение Telegram Web. В обычной сети используется прямое TCP-подключение.

- `TG_TRANSPORT=ws`: принудительно использовать WebSocket
- `TG_TRANSPORT=tcp`: принудительно использовать TCP

## Безопасность и ограничения

- `routine_tools/real_join.py --join` вступает не больше чем в один публичный чат в час. Скрипт пропускает чаты, если известно, что в них меньше 1000 участников. История хранится в `data/join_attempts.json`. Скрипт не вступает повторно в чат, из которого аккаунт удалили или исключили, и не повторяет заявку, ожидающую одобрения админов.
- `scripts/tg_join_chats.py` по умолчанию вступает не больше чем в 5 чатов за запуск с паузами 25-55 секунд и не ведёт общий часовой журнал. Используйте его только вручную, с `--max-joins 1`, и соблюдайте общий лимит в один чат в час.
- Подписка на каналы: не больше 3 каналов за запуск и 10 в час, между подписками пауза 20-40 секунд. Бот подписывается только на каналы-вещания, идентификатор которых монитор уже сохранил. К группам в этом режиме бот не присоединяется.
- За один запуск монитор ищет по `@username` не больше 3 новых чатов и 5 новых каналов. Остальные проверяются при следующих запусках.
- Если Telegram вернул FloodWait, бот останавливает соответствующее действие. Для поиска по `@username` пауза сохраняется в `data/resolve_flood.json`, для вступлений и подписок в их журналах. Дождитесь окончания паузы и не запускайте массовые проверки.
- Файл сессии хранится только локально в `data/` и в репозиторий не попадает. Повторная установка не изменяет существующие файлы в `data/`.
- Бот собирает карточки и сам не пишет лидам.
- Для работы лучше выделить отдельный рабочий аккаунт.
- Не публикуйте `data/`, `*.session` и файлы `*.env`.

## Лицензия

MIT, Илья Егоров, 2026.
