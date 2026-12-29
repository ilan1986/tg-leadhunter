# Grok бот-лидоруб для Telegram

Grok бот ищет потенциальных клиентов в Telegram-чатах по ключевым словам и присылает карточки лидов с готовым первым сообщением.

Автор: Илья Егоров, контакт: https://t.me/egorovsdigital

## Что делает бот

1. Входит в ваш Telegram-аккаунт.
2. Вступает в указанные чаты с паузами.
3. Читает новые сообщения и отбирает запросы по ключевым словам.
4. Готовит карточку лида: чат, автор, текст, ссылка и черновик первого сообщения.

Бот работает в режиме чтения. Он не пишет потенциальным клиентам сам.

## Установка одной командой

```bash
curl -fsSL https://raw.githubusercontent.com/ilan1986/tg-leadhunter/main/install.sh | bash
```

Скрипт скачивает репозиторий в `/workspace/tg_leadhunter_bot/` (через `git clone` или архив, git не обязателен), копирует `scripts/`, `requirements.txt` и `config.example.json`, сохраняет уже существующую папку `data/` и запускает `scripts/setup_env.sh`.

Другую папку можно задать так:

```bash
TG_LEADHUNTER_DIR=/path/to/bot curl -fsSL https://raw.githubusercontent.com/ilan1986/tg-leadhunter/main/install.sh | bash
```

После установки скопируйте пример конфига и отредактируйте его: ниша, оффер, список чатов, ключевые слова, фразы намерения и минус-слова.

```bash
cd /workspace/tg_leadhunter_bot
cp config.example.json data/config.json
```

## Вход в Telegram

Все команды ниже запускайте из папки установки. Для быстрого старта без ключей добавьте `--quick-desktop`.

### QR-код без ключей (`--quick-desktop`)

Режим использует публичные параметры Telegram Desktop. Свой `api_id` не нужен.

```bash
cd /workspace/tg_leadhunter_bot
./venv/bin/python scripts/tg_auth.py --quick-desktop qr-login
```

Откройте Telegram на телефоне: Настройки, Устройства, Подключить устройство. Отсканируйте QR-код из `data/tg_login_qr.png`.

### Свой api_id с my.telegram.org

Этот способ надёжнее для постоянной работы.

1. Откройте https://my.telegram.org и войдите по номеру.
2. Создайте приложение в разделе API development tools.
3. Сохраните `api_id` и `api_hash` в `data/tg_creds.env`:

```bash
TG_API_ID=123456
TG_API_HASH=your_api_hash
```

Либо задайте те же значения в переменных окружения `TG_API_ID` и `TG_API_HASH`.

Затем войдите по QR-коду без флага `--quick-desktop`:

```bash
./venv/bin/python scripts/tg_auth.py qr-login
```

### Вход по номеру и коду

Номер, код и пароль передаются только через переменные окружения.

```bash
export TG_PHONE="+79001234567"
./venv/bin/python scripts/tg_auth.py phone-send-code

export TG_CODE="12345"
./venv/bin/python scripts/tg_auth.py phone-verify
```

С `--quick-desktop` ключи my.telegram.org не нужны. Со своим `api_id` запускайте те же команды без этого флага.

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

## Команды скриптов

Рабочая папка: `/workspace/tg_leadhunter_bot`. Интерпретатор: `./venv/bin/python`.

Проверить статус сессии:

```bash
./venv/bin/python scripts/tg_auth.py status
```

Вступить в чаты из конфига (не больше 5 новых вступлений за запуск, пауза 25-55 секунд):

```bash
./venv/bin/python scripts/tg_join_chats.py
./venv/bin/python scripts/tg_join_chats.py --dry-run
```

Найти лидов в чатах:

```bash
./venv/bin/python scripts/tg_monitor.py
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

- `--quick-desktop`: вход без своего `api_id`
- `--config`: путь к `config.json`
- `--max-joins`: лимит вступлений за запуск (по умолчанию 5)
- `--dry-run`: проверка без реальных действий в Telegram

## Безопасность

- Файл сессии хранится только локально в `data/` и в репозиторий не попадает.
- За один запуск бот вступает не больше чем в 5 чатов.
- Между вступлениями выдерживаются паузы, чтобы снизить риск ограничений Telegram.
- Мониторинг работает в режиме только чтения: бот собирает карточки и не пишет лидам.
- Для работы лучше выделить отдельный рабочий аккаунт.
- Не публикуйте `data/`, `*.session` и файлы `*.env`.

## Лицензия

MIT, Илья Егоров, 2026.
