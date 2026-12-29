#!/usr/bin/env python3
"""Мониторинг новых сообщений в Telegram-чатах и быстрый фильтр кандидатов в лиды."""

from __future__ import annotations

import argparse
import asyncio
import json
import random
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from tg_common import (
    CONFIG_PATH,
    DATA_DIR,
    STATE_DB_PATH,
    build_client,
    build_message_link,
    build_sender_link,
    init_db,
    load_json,
    normalize_chat_ref,
    save_json,
    utc_now_iso,
)


def normalize_text(text: str) -> str:
    lowered = text.lower().replace("ё", "е")
    return re.sub(r"\s+", " ", lowered).strip()


def compile_term_pattern(term: str) -> re.Pattern[str]:
    norm = normalize_text(term)
    escaped = re.escape(norm)
    return re.compile(rf"(?<!\w){escaped}", re.IGNORECASE)


class LeadFilter:
    def __init__(
        self,
        keywords: list[str],
        intent_phrases: list[str],
        minus_words: list[str],
        require_intent: bool = False,
        min_text_len: int = 12,
    ) -> None:
        self.keywords = [(k, compile_term_pattern(k)) for k in keywords if str(k).strip()]
        self.intents = [(p, compile_term_pattern(p)) for p in intent_phrases if str(p).strip()]
        self.minus = [(m, compile_term_pattern(m)) for m in minus_words if str(m).strip()]
        self.require_intent = require_intent
        self.min_text_len = min_text_len

    def evaluate(self, text: str) -> dict[str, Any] | None:
        norm = normalize_text(text)
        if len(norm) < self.min_text_len:
            return None

        for m_raw, m_pat in self.minus:
            if m_pat.search(norm):
                return None

        matched_kw = [k_raw for k_raw, k_pat in self.keywords if k_pat.search(norm)]
        if not matched_kw:
            return None

        matched_intents = [p_raw for p_raw, p_pat in self.intents if p_pat.search(norm)]
        if self.require_intent and not matched_intents:
            return None

        priority = "high" if matched_intents else "medium"
        return {
            "matched_keywords": matched_kw,
            "matched_intents": matched_intents,
            "priority_hint": priority,
        }


def run_offline_test(args: argparse.Namespace, cfg: dict[str, Any]) -> int:
    test_messages = load_json(Path(args.test_file), [])
    if not isinstance(test_messages, list):
        print(json.dumps({"status": "error", "message": "test-file должен содержать JSON-массив сообщений"}, ensure_ascii=False))
        return 1

    conn = init_db(Path(args.db))
    flt = LeadFilter(
        keywords=cfg.get("keywords", []),
        intent_phrases=cfg.get("intent_phrases", []),
        minus_words=cfg.get("minus_words", []),
        require_intent=bool(cfg.get("require_intent", False)),
        min_text_len=int(cfg.get("min_text_len", 12)),
    )

    candidates = []
    skipped_dupes = 0
    total_checked = 0

    for msg in test_messages:
        total_checked += 1
        chat_id = int(msg.get("chat_id", 100001))
        msg_id = int(msg.get("message_id", total_checked))
        if msg.get("is_bot") or msg.get("is_self"):
            continue

        seen = conn.execute(
            "SELECT 1 FROM seen_messages WHERE chat_id = ? AND message_id = ?",
            (chat_id, msg_id),
        ).fetchone()
        if seen:
            skipped_dupes += 1
            continue

        text = str(msg.get("text", ""))
        hit = flt.evaluate(text)
        if not args.no_save_state:
            conn.execute(
                "INSERT OR IGNORE INTO seen_messages (chat_id, message_id, seen_at) VALUES (?, ?, ?)",
                (chat_id, msg_id, utc_now_iso()),
            )
        if hit:
            chat_username = msg.get("chat_username")
            sender_username = msg.get("sender_username")
            sender_id = msg.get("sender_id")
            candidates.append(
                {
                    "chat_id": chat_id,
                    "chat_title": msg.get("chat_title", "Тестовый чат"),
                    "chat_username": chat_username,
                    "message_id": msg_id,
                    "date_utc": msg.get("date_utc", utc_now_iso()),
                    "sender_id": sender_id,
                    "sender_name": msg.get("sender_name", "Без имени"),
                    "sender_username": sender_username,
                    "sender_link": build_sender_link(sender_username, sender_id),
                    "message_link": build_message_link(chat_username, chat_id, msg_id),
                    "text": text,
                    **hit,
                }
            )

    if not args.no_save_state:
        conn.commit()
    conn.close()

    output = {
        "status": "ok",
        "mode": "offline_test",
        "checked_messages": total_checked,
        "skipped_duplicates": skipped_dupes,
        "candidates_count": len(candidates),
        "candidates": candidates,
    }
    if args.out:
        save_json(Path(args.out), output)
    print(json.dumps(output, ensure_ascii=False, indent=2))
    return 0


async def run_live_monitor(args: argparse.Namespace, cfg: dict[str, Any]) -> int:
    from telethon import errors

    conn = init_db(Path(args.db))
    flt = LeadFilter(
        keywords=cfg.get("keywords", []),
        intent_phrases=cfg.get("intent_phrases", []),
        minus_words=cfg.get("minus_words", []),
        require_intent=bool(cfg.get("require_intent", False)),
        min_text_len=int(cfg.get("min_text_len", 12)),
    )

    max_per_chat = int(cfg.get("max_messages_per_chat", 150))
    first_run_hours = float(cfg.get("lookback_hours_on_first_run", 24))
    cutoff_dt = datetime.now(timezone.utc) - timedelta(hours=first_run_hours)

    client, mode = build_client(quick_desktop=args.quick_desktop)
    candidates: list[dict[str, Any]] = []
    chat_stats: list[dict[str, Any]] = []
    total_checked = 0

    try:
        await client.connect()
        if not await client.is_user_authorized():
            print(json.dumps({"status": "error", "message": "Аккаунт не авторизован."}, ensure_ascii=False))
            return 1

        me = await client.get_me()
        my_id = getattr(me, "id", None)

        raw_chats = cfg.get("chats", [])
        for raw_chat in raw_chats:
            try:
                ref = normalize_chat_ref(raw_chat)
            except ValueError as exc:
                chat_stats.append({"chat": raw_chat, "status": "invalid_ref", "error": str(exc)})
                continue

            row = conn.execute(
                "SELECT chat_id, title, username, last_message_id FROM chats WHERE chat_key = ?",
                (ref["key"],),
            ).fetchone()

            try:
                target = row["chat_id"] if (row and row["chat_id"]) else ref["value"]
                entity = await client.get_entity(target)
                chat_id = entity.id
                chat_title = getattr(entity, "title", "") or str(raw_chat)
                chat_username = getattr(entity, "username", None)
                last_id = int(row["last_message_id"]) if (row and row["last_message_id"]) else 0

                newest_id = last_id
                checked_here = 0
                matched_here = 0

                iter_kwargs: dict[str, Any] = {"limit": max_per_chat}
                if last_id > 0:
                    iter_kwargs["min_id"] = last_id

                async for msg in client.iter_messages(entity, **iter_kwargs):
                    if msg.id > newest_id:
                        newest_id = msg.id
                    if last_id == 0 and msg.date and msg.date < cutoff_dt:
                        break
                    if not msg.message:
                        continue

                    checked_here += 1
                    total_checked += 1

                    seen = conn.execute(
                        "SELECT 1 FROM seen_messages WHERE chat_id = ? AND message_id = ?",
                        (chat_id, msg.id),
                    ).fetchone()
                    if seen:
                        continue

                    sender = await msg.get_sender()
                    sender_id = getattr(sender, "id", None)
                    if sender_id and my_id and sender_id == my_id:
                        continue
                    if getattr(sender, "bot", False):
                        continue

                    if not args.no_save_state:
                        conn.execute(
                            "INSERT OR IGNORE INTO seen_messages (chat_id, message_id, seen_at) VALUES (?, ?, ?)",
                            (chat_id, msg.id, utc_now_iso()),
                        )

                    hit = flt.evaluate(msg.message)
                    if hit:
                        matched_here += 1
                        first_name = getattr(sender, "first_name", "") or ""
                        last_name = getattr(sender, "last_name", "") or ""
                        sender_name = (f"{first_name} {last_name}").strip() or getattr(sender, "title", "") or "Без имени"
                        sender_username = getattr(sender, "username", None)

                        candidates.append(
                            {
                                "chat_id": chat_id,
                                "chat_title": chat_title,
                                "chat_username": chat_username,
                                "message_id": msg.id,
                                "date_utc": msg.date.astimezone(timezone.utc).isoformat() if msg.date else utc_now_iso(),
                                "sender_id": sender_id,
                                "sender_name": sender_name,
                                "sender_username": sender_username,
                                "sender_link": build_sender_link(sender_username, sender_id),
                                "message_link": build_message_link(chat_username, chat_id, msg.id),
                                "text": msg.message.strip(),
                                **hit,
                            }
                        )

                if not args.no_save_state:
                    conn.execute(
                        """
                        INSERT INTO chats (chat_key, chat_id, title, username, join_status, last_message_id, updated_at)
                        VALUES (?, ?, ?, ?, 'joined', ?, ?)
                        ON CONFLICT(chat_key) DO UPDATE SET
                            chat_id = excluded.chat_id,
                            title = excluded.title,
                            username = excluded.username,
                            last_message_id = MAX(chats.last_message_id, excluded.last_message_id),
                            updated_at = excluded.updated_at
                        """,
                        (ref["key"], chat_id, chat_title, chat_username, newest_id, utc_now_iso()),
                    )
                    conn.commit()

                chat_stats.append(
                    {
                        "chat": chat_title,
                        "chat_key": ref["key"],
                        "status": "ok",
                        "checked": checked_here,
                        "matched": matched_here,
                        "last_message_id": newest_id,
                    }
                )
                await asyncio.sleep(random.uniform(1.0, 2.5))

            except errors.FloodWaitError as fw:
                chat_stats.append({"chat": raw_chat, "status": "flood_wait", "retry_after_sec": fw.seconds})
                break
            except Exception as exc:
                chat_stats.append(
                    {
                        "chat": raw_chat,
                        "status": "error",
                        "error_type": type(exc).__name__,
                        "message": str(exc),
                    }
                )

        output = {
            "status": "ok",
            "mode": mode,
            "checked_at_utc": utc_now_iso(),
            "checked_messages": total_checked,
            "candidates_count": len(candidates),
            "chat_stats": chat_stats,
            "candidates": candidates,
        }
        if args.out:
            save_json(Path(args.out), output)
        print(json.dumps(output, ensure_ascii=False, indent=2))
        return 0
    finally:
        await client.disconnect()
        conn.close()


def main() -> int:
    p = argparse.ArgumentParser(description="Сбор и фильтрация лидов из Telegram-чатов")
    p.add_argument("--config", default=str(CONFIG_PATH), help="Путь к config.json")
    p.add_argument("--db", default=str(STATE_DB_PATH), help="Путь к state.db")
    p.add_argument("--out", default=str(DATA_DIR / "last_candidates.json"), help="Куда сохранить JSON кандидатов")
    p.add_argument("--quick-desktop", action="store_true", help="Режим публичных параметров Telegram Desktop")
    p.add_argument("--test-file", help="Путь к JSON с тестовыми сообщениями для офлайн-проверки")
    p.add_argument("--no-save-state", action="store_true", help="Не обновлять state.db")
    args = p.parse_args()

    cfg = load_json(Path(args.config), None)
    if not cfg:
        print(json.dumps({"status": "error", "message": f"Конфиг не найден: {args.config}"}, ensure_ascii=False))
        return 1

    if args.test_file:
        return run_offline_test(args, cfg)
    return asyncio.run(run_live_monitor(args, cfg))


if __name__ == "__main__":
    sys.exit(main())
