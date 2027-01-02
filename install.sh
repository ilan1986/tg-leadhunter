#!/usr/bin/env bash
# Однострочная установка Grok бота-лидоруба Telegram.
# curl -fsSL https://raw.githubusercontent.com/ilan1986/tg-leadhunter/main/install.sh | bash
set -euo pipefail

TARGET_DIR="${TG_LEADHUNTER_DIR:-/workspace/tg_leadhunter_bot}"
REPO_GIT_URL="${TG_LEADHUNTER_GIT_URL:-https://github.com/ilan1986/tg-leadhunter.git}"
REPO_ARCHIVE_URL="${TG_LEADHUNTER_ARCHIVE_URL:-https://github.com/ilan1986/tg-leadhunter/archive/refs/heads/main.tar.gz}"

TMP_DIR="$(mktemp -d)"
cleanup() {
  rm -rf "$TMP_DIR"
}
trap cleanup EXIT

download_repo() {
  local dest="$1"
  if command -v git >/dev/null 2>&1; then
    if git clone --depth 1 "$REPO_GIT_URL" "$dest"; then
      return 0
    fi
    echo "git clone не удался, скачиваю архив..."
    rm -rf "$dest"
  fi

  if ! command -v curl >/dev/null 2>&1; then
    echo "Нужен git или curl, чтобы скачать репозиторий." >&2
    return 1
  fi
  if ! command -v tar >/dev/null 2>&1; then
    echo "Нужен tar, чтобы распаковать архив репозитория." >&2
    return 1
  fi

  mkdir -p "$TMP_DIR/archive"
  curl -fsSL "$REPO_ARCHIVE_URL" | tar -xz -C "$TMP_DIR/archive"
  local extracted=""
  local candidate
  for candidate in "$TMP_DIR/archive"/*; do
    if [ -d "$candidate" ]; then
      extracted="$candidate"
      break
    fi
  done
  if [ -z "$extracted" ]; then
    echo "Не удалось распаковать архив репозитория." >&2
    return 1
  fi
  mv "$extracted" "$dest"
}

echo "Установка в $TARGET_DIR"
download_repo "$TMP_DIR/src"

for required in scripts/setup_env.sh scripts/tg_common.py scripts/tg_dedup.py scripts/tg_monitor.py routine_tools/real_join.py routine_tools/subscribe_channels.py routine_tools/peek_ctx.py requirements.txt config.example.json; do
  if [ ! -e "$TMP_DIR/src/$required" ]; then
    echo "В скачанном репозитории нет файла: $required" >&2
    exit 1
  fi
done

mkdir -p "$TARGET_DIR"

# Обновляем код, папку data/ не трогаем.
rm -rf "$TARGET_DIR/scripts"
cp -a "$TMP_DIR/src/scripts" "$TARGET_DIR/scripts"
rm -rf "$TARGET_DIR/routine_tools"
cp -a "$TMP_DIR/src/routine_tools" "$TARGET_DIR/routine_tools"
cp "$TMP_DIR/src/requirements.txt" "$TARGET_DIR/requirements.txt"
cp "$TMP_DIR/src/config.example.json" "$TARGET_DIR/config.example.json"

chmod +x "$TARGET_DIR/scripts/setup_env.sh" "$TARGET_DIR/scripts/"*.py "$TARGET_DIR/routine_tools/"*.py

bash "$TARGET_DIR/scripts/setup_env.sh"

echo "OK: бот установлен в $TARGET_DIR"
echo "Дальше: скопируйте и отредактируйте конфиг, затем войдите в Telegram."
echo "  Конфиг: $TARGET_DIR/data/config.json"
echo "  При первом запуске скопируйте $TARGET_DIR/config.example.json в data/config.json,"
echo "  заполните его и сохраните свои ключи в $TARGET_DIR/data/tg_creds.env."
echo "  Вход: $TARGET_DIR/venv/bin/python $TARGET_DIR/scripts/tg_auth.py qr-login"
