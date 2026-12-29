#!/usr/bin/env python3
"""Опциональная пересылка найденного лида заказчику в Telegram."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import urllib.request
from pathlib import Path

from tg_common import build_client


def send_via_bot_api(token: str, chat_id: str, text: str) -> dict:
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    payload = json.dumps(
        {"chat_id": chat_id, "text": text, "disable_web_page_preview": True}
    ).encode("utf-8")
    req = urllib.request.Request(
        url, data=payload, headers={"Content-Type": "application/json"}, method="POST"
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.loads(resp.read().decode("utf-8"))


async def send_via_telethon(target: str, text: str, quick_desktop: bool) -> dict:
    client, _ = build_client(quick_desktop=quick_desktop)
    try:
        await client.connect()
        if not await client.is_user_authorized():
            raise RuntimeError("Аккаунт не авторизован.")
        msg = await client.send_message(target, text, link_preview=False)
        return {"ok": True, "message_id": msg.id}
    finally:
        await client.disconnect()


def main() -> int:
    p = argparse.ArgumentParser(description="Пересылка карточки лида заказчику в Telegram")
    p.add_argument("--text-file", required=True, help="Файл с готовым текстом сообщения")
    p.add_argument("--target", help="@username, числовой chat_id или 'me' (Избранное)")
    p.add_argument("--via-bot-api", action="store_true", help="Отправить через TG_NOTIFY_BOT_TOKEN (безопаснее для аккаунта)")
    p.add_argument("--quick-desktop", action="store_true", help="Режим публичных параметров Telegram Desktop")
    p.add_argument("--dry-run", action="store_true", help="Показать параметры без реальной отправки")
    args = p.parse_args()

    text = Path(args.text_file).read_text(encoding="utf-8").strip()
    if not text:
        print(json.dumps({"status": "error", "message": "Пустой текст для отправки"}, ensure_ascii=False))
        return 1

    if args.dry_run:
        print(
            json.dumps(
                {
                    "status": "dry_run_ok",
                    "via": "bot_api" if args.via_bot_api else "telethon",
                    "target": args.target or os.environ.get("TG_NOTIFY_CHAT_ID", ""),
                    "text_length": len(text),
                },
                ensure_ascii=False,
            )
        )
        return 0

    if args.via_bot_api:
        token = os.environ.get("TG_NOTIFY_BOT_TOKEN", "").strip()
        chat_id = (args.target or os.environ.get("TG_NOTIFY_CHAT_ID", "")).strip()
        if not token or not chat_id:
            print(json.dumps({"status": "error", "message": "Нужны TG_NOTIFY_BOT_TOKEN и chat_id"}, ensure_ascii=False))
            return 1
        res = send_via_bot_api(token, chat_id, text)
        print(json.dumps({"status": "sent", "via": "bot_api", "ok": bool(res.get("ok"))}, ensure_ascii=False))
        return 0

    if not args.target:
        print(json.dumps({"status": "error", "message": "Укажите --target"}, ensure_ascii=False))
        return 1
    res = asyncio.run(send_via_telethon(args.target, text, args.quick_desktop))
    print(json.dumps({"status": "sent", "via": "telethon", **res}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
