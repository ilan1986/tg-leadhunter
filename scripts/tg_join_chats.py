#!/usr/bin/env python3
"""Безопасное вступление в Telegram-чаты из конфига с паузами против флуд-бана."""

from __future__ import annotations

import argparse
import asyncio
import json
import random
import sys
from pathlib import Path

from tg_common import (
    CONFIG_PATH,
    STATE_DB_PATH,
    build_client,
    init_db,
    load_json,
    normalize_chat_ref,
    utc_now_iso,
)


def emit(payload: dict) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2), flush=True)


async def run_join(args: argparse.Namespace) -> int:
    cfg = load_json(Path(args.config), None)
    if not cfg:
        emit({"status": "error", "message": f"Конфиг не найден: {args.config}"})
        return 1

    raw_chats = cfg.get("chats", [])
    if not raw_chats:
        emit({"status": "ok", "message": "Список чатов пуст.", "results": []})
        return 0

    parsed = []
    parse_errors = []
    for item in raw_chats:
        try:
            parsed.append(normalize_chat_ref(item))
        except ValueError as exc:
            parse_errors.append({"raw": item, "error": str(exc)})

    if args.dry_run:
        emit(
            {
                "status": "dry_run_ok",
                "total": len(raw_chats),
                "parsed": parsed,
                "errors": parse_errors,
            }
        )
        return 0

    from telethon import errors
    from telethon.tl.functions.channels import JoinChannelRequest
    from telethon.tl.functions.messages import CheckChatInviteRequest, ImportChatInviteRequest

    conn = init_db(Path(args.db))
    client, mode = build_client(quick_desktop=args.quick_desktop)
    results = []
    joined_count = 0

    try:
        await client.connect()
        if not await client.is_user_authorized():
            emit({"status": "error", "message": "Аккаунт не авторизован. Сначала выполните tg_auth.py."})
            return 1

        for idx, ref in enumerate(parsed):
            row = conn.execute(
                "SELECT chat_id, join_status FROM chats WHERE chat_key = ?",
                (ref["key"],),
            ).fetchone()
            if row and row["join_status"] == "joined" and not args.recheck:
                results.append({"chat": ref["raw"], "status": "already_recorded", "chat_id": row["chat_id"]})
                continue

            if joined_count >= args.max_joins:
                results.append({"chat": ref["raw"], "status": "deferred_batch_limit"})
                continue

            try:
                chat_id = None
                title = ""
                username = None
                status = "joined"

                if ref["kind"] == "public":
                    entity = await client.get_entity(ref["value"])
                    try:
                        await client(JoinChannelRequest(entity))
                    except errors.UserAlreadyParticipantError:
                        status = "already_member"
                    chat_id = entity.id
                    title = getattr(entity, "title", "") or ""
                    username = getattr(entity, "username", None)
                elif ref["kind"] == "invite":
                    try:
                        updates = await client(ImportChatInviteRequest(ref["value"]))
                        chats = getattr(updates, "chats", [])
                        if chats:
                            entity = chats[0]
                            chat_id = entity.id
                            title = getattr(entity, "title", "") or ""
                            username = getattr(entity, "username", None)
                    except errors.UserAlreadyParticipantError:
                        status = "already_member"
                        info = await client(CheckChatInviteRequest(ref["value"]))
                        entity = getattr(info, "chat", None)
                        if entity:
                            chat_id = entity.id
                            title = getattr(entity, "title", "") or ""
                            username = getattr(entity, "username", None)
                    except errors.InviteRequestSentError:
                        status = "pending_approval"
                elif ref["kind"] == "id":
                    entity = await client.get_entity(ref["value"])
                    chat_id = entity.id
                    title = getattr(entity, "title", "") or ""
                    username = getattr(entity, "username", None)
                    status = "already_member"

                conn.execute(
                    """
                    INSERT INTO chats (chat_key, chat_id, title, username, join_status, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    ON CONFLICT(chat_key) DO UPDATE SET
                        chat_id = COALESCE(excluded.chat_id, chats.chat_id),
                        title = COALESCE(NULLIF(excluded.title, ''), chats.title),
                        username = COALESCE(excluded.username, chats.username),
                        join_status = excluded.join_status,
                        updated_at = excluded.updated_at
                    """,
                    (
                        ref["key"],
                        chat_id,
                        title,
                        username,
                        "joined" if status in ("joined", "already_member") else status,
                        utc_now_iso(),
                    ),
                )
                conn.commit()
                results.append(
                    {
                        "chat": ref["raw"],
                        "status": status,
                        "chat_id": chat_id,
                        "title": title,
                        "username": username,
                    }
                )
                if status == "joined":
                    joined_count += 1
                    if idx < len(parsed) - 1 and joined_count < args.max_joins:
                        delay = random.uniform(args.min_delay, args.max_delay)
                        await asyncio.sleep(delay)

            except errors.FloodWaitError as fw:
                results.append(
                    {
                        "chat": ref["raw"],
                        "status": "flood_wait",
                        "retry_after_sec": fw.seconds,
                    }
                )
                break
            except Exception as exc:
                results.append(
                    {
                        "chat": ref["raw"],
                        "status": "error",
                        "error_type": type(exc).__name__,
                        "message": str(exc),
                    }
                )

        emit(
            {
                "status": "ok",
                "mode": mode,
                "joined_this_run": joined_count,
                "parse_errors": parse_errors,
                "results": results,
            }
        )
        return 0
    finally:
        await client.disconnect()
        conn.close()


def main() -> int:
    p = argparse.ArgumentParser(description="Вступление в Telegram-чаты с паузами")
    p.add_argument("--config", default=str(CONFIG_PATH), help="Путь к config.json")
    p.add_argument("--db", default=str(STATE_DB_PATH), help="Путь к state.db")
    p.add_argument("--max-joins", type=int, default=5, help="Максимум новых вступлений за один запуск")
    p.add_argument("--min-delay", type=float, default=25.0, help="Минимальная пауза между вступлениями (сек)")
    p.add_argument("--max-delay", type=float, default=55.0, help="Максимальная пауза между вступлениями (сек)")
    p.add_argument("--recheck", action="store_true", help="Перепроверить уже записанные чаты")
    p.add_argument("--quick-desktop", action="store_true", help="Режим публичных параметров Telegram Desktop")
    p.add_argument("--dry-run", action="store_true", help="Только проверить разбор ссылок без подключения")
    args = p.parse_args()
    return asyncio.run(run_join(args))


if __name__ == "__main__":
    sys.exit(main())
