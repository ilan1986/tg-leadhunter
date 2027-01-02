#!/usr/bin/env python3
"""Подписка на каналы с вакансиями из config.json["vacancy_channels"]["chats"].

За один запуск подписывает максимум на 3 канала с паузами 20-40 секунд,
не больше 10 подписок в час. Журнал: data/channel_subscriptions.json.
Без --subscribe только показывает статус.
"""
import asyncio
import fcntl
import json
import random
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.dont_write_bytecode = True
BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE / "scripts"))
from tg_common import build_client, normalize_chat_ref, load_json  # noqa: E402
from telethon import errors  # noqa: E402
from telethon.tl.functions.channels import JoinChannelRequest  # noqa: E402

LOG = BASE / "data" / "channel_subscriptions.json"
MAX_PER_RUN = 3
MAX_PER_HOUR = 10
DO_SUB = "--subscribe" in sys.argv
SESSION_COPY = None
if "--session-copy" in sys.argv:
    SESSION_COPY = Path(sys.argv[sys.argv.index("--session-copy") + 1])


def now_utc():
    return datetime.now(timezone.utc)


def load_log():
    if LOG.exists():
        try:
            return json.loads(LOG.read_text())
        except Exception:
            pass
    return {"attempts": [], "flood_until": None}


def save_log(log):
    tmp = LOG.with_suffix(".tmp")
    tmp.write_text(json.dumps(log, ensure_ascii=False, indent=2))
    tmp.replace(LOG)


async def main():
    cfg = load_json(BASE / "data" / "config.json", {})
    vc = cfg.get("vacancy_channels") or {}
    refs = []
    for c in vc.get("chats", []):
        try:
            refs.append(normalize_chat_ref(c))
        except ValueError:
            pass
    log = load_log()
    done_status = {"subscribed", "already_member", "pending_approval", "unavailable"}
    done = {a["channel"] for a in log["attempts"] if a.get("status") in done_status}

    client, mode = build_client(session_prefix=SESSION_COPY) if SESSION_COPY else build_client()
    await client.connect()
    if not await client.is_user_authorized():
        print(json.dumps({"status": "unauthorized"}, ensure_ascii=False))
        return

    member_users = set()
    async for d in client.iter_dialogs():
        e = d.entity
        if getattr(e, "left", False):
            continue
        if getattr(e, "username", None):
            member_users.add(e.username.lower())
        for u in getattr(e, "usernames", None) or []:
            member_users.add(u.username.lower())

    # Каналы, где аккаунт уже состоит, отмечаем без подписки.
    for r in refs:
        if r["kind"] == "public" and r["value"].lower() in member_users and r["key"] not in done:
            log["attempts"].append({"channel": r["key"], "at": now_utc().isoformat(), "status": "already_member"})
            done.add(r["key"])
    save_log(log)

    todo = [r for r in refs if r["key"] not in done and r["kind"] == "public"]
    out = {
        "status": "ok",
        "total": len(refs),
        "subscribed_or_member": len([r for r in refs if r["key"] in done]),
        "remaining": len(todo),
        "this_run": [],
    }
    if not DO_SUB:
        out["mode"] = "status_only"
        await client.disconnect()
        print(json.dumps(out, ensure_ascii=False))
        return

    now = now_utc()
    flood = datetime.fromisoformat(log["flood_until"]) if log.get("flood_until") else None
    if flood and now < flood:
        out["skipped"] = "flood_wait"
        out["flood_until"] = log["flood_until"]
        await client.disconnect()
        print(json.dumps(out, ensure_ascii=False))
        return

    subs_last_hour = [
        a for a in log["attempts"]
        if a.get("status") in {"subscribed", "pending_approval"}
        and now - datetime.fromisoformat(a["at"]) < timedelta(hours=1)
    ]
    budget = min(MAX_PER_RUN, MAX_PER_HOUR - len(subs_last_hour))
    if budget <= 0:
        out["skipped"] = "hourly_limit"
        await client.disconnect()
        print(json.dumps(out, ensure_ascii=False))
        return

    # Подписываемся только на каналы, id которых монитор уже нашёл: без лишних поисков по @username
    try:
        _cs = json.loads((BASE / "data" / "channel_state.json").read_text()).get("channels", {})
    except Exception:
        _cs = {}
    todo = [r for r in todo if (_cs.get(r["key"]) or {}).get("channel_id") and (_cs.get(r["key"]) or {}).get("kind") == "channel"]
    count = 0
    for i, r in enumerate(todo):
        if count >= budget:
            break
        if i > 0:
            await asyncio.sleep(random.uniform(20, 40))
        a = {"channel": r["key"], "at": now_utc().isoformat(), "status": "started"}
        try:
            ent = await client.get_entity(_cs[r["key"]]["channel_id"])
            if not getattr(ent, "broadcast", False):
                # Группы не присоединяем в быстром режиме, предназначенном только для каналов.
                continue
            if getattr(ent, "join_request", False):
                try:
                    await client(JoinChannelRequest(ent))
                except errors.InviteRequestSentError:
                    pass
                a["status"] = "pending_approval"
            else:
                await client(JoinChannelRequest(ent))
                a["status"] = "subscribed"
            a["title"] = getattr(ent, "title", "")
            count += 1
        except errors.FloodWaitError as e:
            log["flood_until"] = (now_utc() + timedelta(seconds=int(e.seconds) + 5)).isoformat()
            out["flood_wait_seconds"] = e.seconds
            out["flood_channel"] = r["key"]
            save_log(log)
            break
        except errors.InviteRequestSentError:
            a["status"] = "pending_approval"
            count += 1
        except errors.ChannelsTooMuchError:
            a["status"] = "error"
            a["error"] = "ChannelsTooMuchError"
            log["attempts"].append(a)
            save_log(log)
            out["error"] = "ChannelsTooMuchError"
            break
        except (errors.UsernameNotOccupiedError, errors.UsernameInvalidError, errors.ChannelPrivateError) as e:
            a["status"] = "unavailable"
            a["error"] = type(e).__name__
        except Exception as e:
            a["status"] = "error"
            a["error"] = type(e).__name__ + ": " + str(e)[:150]
        log["attempts"].append(a)
        save_log(log)
        out["this_run"].append({"channel": r["key"], "status": a["status"]})

    done = {a["channel"] for a in log["attempts"] if a.get("status") in done_status}
    out["subscribed_or_member"] = len([r for r in refs if r["key"] in done])
    out["remaining"] = len([r for r in refs if r["key"] not in done])
    await client.disconnect()
    print(json.dumps(out, ensure_ascii=False))


if __name__ == "__main__":
    with open(BASE / "data" / "join.lock", "a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print(json.dumps({"status": "skipped", "reason": "join.lock занят"}, ensure_ascii=False))
            sys.exit(0)
        asyncio.run(main())
