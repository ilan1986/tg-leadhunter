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


RESOLVE_FLOOD_PATH = DATA_DIR / "resolve_flood.json"


def resolve_blocked() -> bool:
    data = load_json(RESOLVE_FLOOD_PATH, {}) or {}
    until = data.get("until") if isinstance(data, dict) else None
    return bool(until and datetime.now(timezone.utc) < datetime.fromisoformat(until))


def remember_flood(fw: Any, resolving: bool = False) -> bool:
    request = getattr(fw, "request", None)
    name = type(request).__name__ if request is not None else ""
    if name == "ResolveUsernameRequest" or (resolving and not name):
        until = datetime.now(timezone.utc) + timedelta(seconds=int(fw.seconds) + 60)
        save_json(RESOLVE_FLOOD_PATH, {"until": until.isoformat()})
        return True
    return False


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

    session_copy = getattr(args, "session_copy", None)
    if session_copy:
        client, mode = build_client(quick_desktop=args.quick_desktop, session_prefix=Path(session_copy))
    else:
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

        raw_chats = [] if getattr(args, "channels_only", False) else cfg.get("chats", [])
        # Сначала чаты с известным chat_id, новые в конце; новых поисков по @username не больше 3 за запуск
        def _known(rc):
            try:
                k = normalize_chat_ref(rc)["key"]
            except ValueError:
                return False
            r = conn.execute("SELECT chat_id FROM chats WHERE chat_key = ?", (k,)).fetchone()
            return bool(r and r["chat_id"])
        raw_chats = sorted(raw_chats, key=lambda rc: 0 if _known(rc) else 1)
        chat_new_resolves = 0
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

            resolving_chat = not (row and row["chat_id"])
            if resolving_chat:
                if resolve_blocked():
                    chat_stats.append({"chat": raw_chat, "status": "deferred_resolve_flood"})
                    continue
                if chat_new_resolves >= 3:
                    chat_stats.append({"chat": raw_chat, "status": "deferred_resolve_limit"})
                    continue
                chat_new_resolves += 1
            try:
                target = row["chat_id"] if (row and row["chat_id"]) else ref["value"]
                entity = await client.get_entity(target)
                resolving_chat = False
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
                if remember_flood(fw, resolving_chat):
                    continue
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

        for c in candidates:
            c.setdefault("source", "chat")

        try:
            ch_candidates, channel_stats, ch_checked = await scan_vacancy_channels(client, cfg, args)
        except Exception as exc:
            # Ошибка в каналах не должна ломать проверку чатов.
            ch_candidates, ch_checked = [], 0
            channel_stats = [{"status": "error", "error_type": type(exc).__name__, "message": str(exc)[:300]}]
        candidates.extend(ch_candidates)

        output = {
            "status": "ok",
            "mode": mode,
            "checked_at_utc": utc_now_iso(),
            "checked_messages": total_checked,
            "candidates_count": len(candidates),
            "chat_stats": chat_stats,
            "channel_checked_messages": ch_checked,
            "channel_candidates_count": len(ch_candidates),
            "channel_stats": channel_stats,
            "candidates": candidates,
        }
        return output
    finally:
        await client.disconnect()
        conn.close()



# ---------------------------------------------------------------------------
# Каналы с вакансиями и заказами (отдельный раздел config.json["vacancy_channels"]).
# Состояние этих каналов хранится в отдельном файле data/channel_state.json,
# таблица chats в state.db для них не используется, чтобы не мешать учёту вступлений.
# ---------------------------------------------------------------------------

CHANNEL_STATE_PATH = DATA_DIR / "channel_state.json"

CONTACT_USERNAME_RE = re.compile(r"(?<![\w/])@([A-Za-z][A-Za-z0-9_]{3,31})\b")
CONTACT_TME_RE = re.compile(r"(?:https?://)?(?:t\.me|telegram\.me)/(?!\+)([A-Za-z][A-Za-z0-9_]{3,31})(?:/\d+)?", re.IGNORECASE)
CONTACT_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
CONTACT_SITE_RE = re.compile(
    r"(?:https?://)?(?:www\.)?(?!t\.me|telegram\.me)(?:[A-Za-z0-9\-]+\.)+(?:ru|com|рф|io|ai|net|org|pro|online|site|biz|info|me|app|dev|tech|su|by|kz|store|shop|club|agency)(?:/[^\s,;)]*)?",
    re.IGNORECASE,
)


def extract_contacts(text: str, own_username: str | None = None) -> dict[str, list[str]]:
    """Достаёт из текста поста контакты: @username, ссылки t.me, email и сайты."""
    text = text or ""
    own = (own_username or "").lower()
    emails = []
    for e in CONTACT_EMAIL_RE.findall(text):
        if e not in emails:
            emails.append(e)
    text_wo_email = CONTACT_EMAIL_RE.sub(" ", text)

    usernames: list[str] = []
    for u in CONTACT_USERNAME_RE.findall(text_wo_email):
        if u.lower() != own and u.lower() not in [x.lower() for x in usernames]:
            usernames.append(u)
    tme: list[str] = []
    for u in CONTACT_TME_RE.findall(text_wo_email):
        link = f"https://t.me/{u}"
        if u.lower() != own and link.lower() not in [x.lower() for x in tme]:
            tme.append(link)
        if u.lower() != own and u.lower() not in [x.lower() for x in usernames]:
            usernames.append(u)
    sites: list[str] = []
    for s in CONTACT_SITE_RE.findall(text_wo_email):
        s = s.rstrip(".")
        if "@" in s:
            continue
        if s.lower() not in [x.lower() for x in sites]:
            sites.append(s)
    return {"usernames": usernames, "tme_links": tme, "emails": emails, "sites": sites}


def load_channel_state(path: Path) -> dict[str, Any]:
    data = load_json(path, {}) or {}
    if not isinstance(data, dict):
        data = {}
    data.setdefault("channels", {})
    return data


async def scan_vacancy_channels(
    client: Any,
    cfg: dict[str, Any],
    args: argparse.Namespace,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], int]:
    from telethon import errors

    vc = cfg.get("vacancy_channels") or {}
    raw_channels = vc.get("chats", []) if isinstance(vc, dict) else []
    if not raw_channels or getattr(args, "skip_channels", False):
        return [], [], 0

    flt = LeadFilter(
        keywords=vc.get("keywords", []),
        intent_phrases=vc.get("intent_phrases", []),
        minus_words=vc.get("minus_words", []),
        require_intent=bool(vc.get("require_intent", False)),
        min_text_len=int(vc.get("min_text_len", cfg.get("min_text_len", 12))),
    )
    max_per_channel = int(vc.get("max_messages_per_channel", 200))
    lookback_hours = getattr(args, "channels_lookback_hours", None)
    if lookback_hours is None:
        lookback_hours = float(vc.get("lookback_hours_on_first_run", 24))
    cutoff_dt = datetime.now(timezone.utc) - timedelta(hours=float(lookback_hours))
    ignore_last = bool(getattr(args, "channels_lookback_hours", None))

    state_path = Path(getattr(args, "channel_state", None) or CHANNEL_STATE_PATH)
    state = load_channel_state(state_path)
    save_state = not args.no_save_state

    candidates: list[dict[str, Any]] = []
    stats: list[dict[str, Any]] = []
    total_checked = 0

    new_resolves = 0
    MAX_NEW_RESOLVES = 5  # не больше 5 новых поисков по @username за запуск (иначе FloodWait)
    for raw_channel in raw_channels:
        try:
            ref = normalize_chat_ref(raw_channel)
        except ValueError as exc:
            stats.append({"channel": raw_channel, "status": "invalid_ref", "error": str(exc)})
            continue
        key = ref["key"]
        row = state["channels"].get(key) or {}
        try:
            resolving_channel = not row.get("channel_id")
            if not row.get("channel_id"):
                if resolve_blocked():
                    stats.append({"channel": key, "status": "deferred_resolve_flood"})
                    continue
                if new_resolves >= MAX_NEW_RESOLVES:
                    stats.append({"channel": key, "status": "deferred_resolve_limit"})
                    continue
                new_resolves += 1
                entity = await client.get_entity(ref["value"])
            else:
                try:
                    entity = await client.get_entity(row["channel_id"])
                except errors.FloodWaitError:
                    raise
                except Exception:
                    if resolve_blocked():
                        stats.append({"channel": key, "status": "deferred_resolve_flood"})
                        continue
                    if new_resolves >= MAX_NEW_RESOLVES:
                        stats.append({"channel": key, "status": "deferred_resolve_limit"})
                        continue
                    resolving_channel = True
                    new_resolves += 1
                    entity = await client.get_entity(ref["value"])
            resolving_channel = False
            channel_id = entity.id
            title = getattr(entity, "title", "") or str(raw_channel)
            username = getattr(entity, "username", None)
            is_broadcast = bool(getattr(entity, "broadcast", False))
            last_id = 0 if ignore_last else int(row.get("last_message_id") or 0)
            newest_id = last_id
            checked_here = 0
            matched_here = 0

            iter_kwargs: dict[str, Any] = {"limit": max_per_channel}
            if last_id > 0:
                iter_kwargs["min_id"] = last_id

            async for msg in client.iter_messages(entity, **iter_kwargs):
                if msg.id > newest_id:
                    newest_id = msg.id
                if last_id == 0 and msg.date and msg.date < cutoff_dt:
                    break
                text = msg.message or ""
                if not text.strip():
                    continue
                checked_here += 1
                total_checked += 1

                hit = flt.evaluate(text)
                if not hit:
                    continue
                matched_here += 1

                sender_id = None
                sender_name = title
                sender_username = None
                sender_link = ""
                if not is_broadcast:
                    # В группах с вакансиями у сообщения есть автор-человек.
                    try:
                        sender = await msg.get_sender()
                    except Exception:
                        sender = None
                    if sender is not None and getattr(sender, "bot", False):
                        matched_here -= 1
                        continue
                    sender_id = getattr(sender, "id", None)
                    first_name = getattr(sender, "first_name", "") or ""
                    last_name = getattr(sender, "last_name", "") or ""
                    sender_name = (f"{first_name} {last_name}").strip() or getattr(sender, "title", "") or "Без имени"
                    sender_username = getattr(sender, "username", None)
                    sender_link = build_sender_link(sender_username, sender_id)

                contacts = extract_contacts(text, username)
                if sender_username and sender_username.lower() not in [x.lower() for x in contacts["usernames"]]:
                    contacts["usernames"].insert(0, sender_username)

                candidates.append(
                    {
                        "source": "vacancy_channel",
                        "chat_id": channel_id,
                        "chat_title": title,
                        "chat_username": username,
                        "channel_kind": "channel" if is_broadcast else "group",
                        "message_id": msg.id,
                        "date_utc": msg.date.astimezone(timezone.utc).isoformat() if msg.date else utc_now_iso(),
                        "sender_id": sender_id,
                        "sender_name": sender_name,
                        "sender_username": sender_username,
                        "sender_link": sender_link,
                        "message_link": f"https://t.me/{username}/{msg.id}" if username else build_message_link(username, channel_id, msg.id),
                        "contacts": contacts,
                        "text": text.strip(),
                        **hit,
                    }
                )

            if save_state:
                state["channels"][key] = {
                    "channel_id": channel_id,
                    "title": title,
                    "username": username,
                    "kind": "channel" if is_broadcast else "group",
                    "last_message_id": max(int(row.get("last_message_id") or 0), newest_id),
                    "updated_at": utc_now_iso(),
                }
                save_json(state_path, state)

            stats.append(
                {
                    "channel": title,
                    "channel_key": key,
                    "kind": "channel" if is_broadcast else "group",
                    "status": "ok",
                    "checked": checked_here,
                    "matched": matched_here,
                    "last_message_id": newest_id,
                }
            )
            await asyncio.sleep(random.uniform(1.0, 2.5))
        except errors.FloodWaitError as fw:
            stats.append({"channel": raw_channel, "status": "flood_wait", "retry_after_sec": fw.seconds})
            if remember_flood(fw, locals().get("resolving_channel", False)):
                continue
            break
        except Exception as exc:
            stats.append(
                {
                    "channel": raw_channel,
                    "status": "error",
                    "error_type": type(exc).__name__,
                    "message": str(exc)[:300],
                }
            )
    return candidates, stats, total_checked


def run_channel_subscription(args: argparse.Namespace) -> dict[str, Any] | None:
    """Плановая подписка: до 3 каналов за запуск, не больше 10 в час. Отдельный процесс со своим lock."""
    import subprocess

    if args.no_save_state or getattr(args, "no_subscribe", False) or getattr(args, "session_copy", None):
        return None
    script = Path(__file__).resolve().parent.parent / "routine_tools" / "subscribe_channels.py"
    if not script.exists():
        return None
    try:
        proc = subprocess.run(
            [sys.executable, str(script), "--subscribe"],
            capture_output=True,
            text=True,
            timeout=420,
        )
        lines = [l for l in (proc.stdout or "").strip().splitlines() if l.strip()]
        return json.loads(lines[-1]) if lines else {"status": "no_output", "code": proc.returncode}
    except Exception as exc:
        return {"status": "error", "error": type(exc).__name__}

def main() -> int:
    p = argparse.ArgumentParser(description="Сбор и фильтрация лидов из Telegram-чатов")
    p.add_argument("--config", default=str(CONFIG_PATH), help="Путь к config.json")
    p.add_argument("--db", default=str(STATE_DB_PATH), help="Путь к state.db")
    p.add_argument("--out", default=str(DATA_DIR / "last_candidates.json"), help="Куда сохранить JSON кандидатов")
    p.add_argument("--quick-desktop", action="store_true", help="Режим публичных параметров Telegram Desktop")
    p.add_argument("--test-file", help="Путь к JSON с тестовыми сообщениями для офлайн-проверки")
    p.add_argument("--no-save-state", action="store_true", help="Не обновлять state.db")
    p.add_argument("--session-copy", help="Путь к копии сессии без .session, например /tmp/vac_ro (для тестов)")
    p.add_argument("--channels-only", action="store_true", help="Проверять только каналы вакансий")
    p.add_argument("--skip-channels", action="store_true", help="Не проверять каналы вакансий")
    p.add_argument("--channels-lookback-hours", type=float, help="Для каналов: читать посты за N часов, игнорируя last_message_id")
    p.add_argument("--channel-state", help="Файл состояния каналов (по умолчанию data/channel_state.json)")
    p.add_argument("--no-subscribe", action="store_true", help="Не запускать плановую подписку на каналы")
    args = p.parse_args()

    cfg = load_json(Path(args.config), None)
    if not cfg:
        print(json.dumps({"status": "error", "message": f"Конфиг не найден: {args.config}"}, ensure_ascii=False))
        return 1

    if args.test_file:
        return run_offline_test(args, cfg)
    result = asyncio.run(run_live_monitor(args, cfg))
    if isinstance(result, int):
        return result
    output = result
    # Подписка идёт отдельным процессом уже после отключения клиента, чтобы не делить файл сессии.
    sub = run_channel_subscription(args)
    if sub is not None:
        output["channel_subscription"] = sub
    if isinstance(output, dict):
        try:
            from tg_dedup import mark_duplicate_candidates
            mark_duplicate_candidates(output, persist=not (args.no_save_state or getattr(args, "session_copy", None)))
            if isinstance(output.get("candidates"), list):
                duplicates = [c for c in output["candidates"] if isinstance(c, dict) and c.get("duplicate_of")]
                if duplicates:
                    output["duplicate_candidates"] = duplicates
                    output["candidates"] = [c for c in output["candidates"] if not (isinstance(c, dict) and c.get("duplicate_of"))]
        except Exception as exc:
            output["dedup_error"] = type(exc).__name__
    if args.out:
        save_json(Path(args.out), output)
    print(json.dumps(output, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
