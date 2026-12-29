#!/usr/bin/env python3
"""Авторизация Telegram-аккаунта для бота-лидоруба (QR-код, телефон+код, 2FA)."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from pathlib import Path

import qrcode

from tg_common import (
    DATA_DIR,
    PENDING_PHONE_PATH,
    SESSION_PREFIX,
    build_client,
    chmod_600,
    ensure_data_dir,
    load_json,
    save_json,
)


def emit(payload: dict) -> None:
    print(json.dumps(payload, ensure_ascii=False), flush=True)


def render_qr_png(url: str, out_path: Path) -> Path:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    qr = qrcode.QRCode(
        version=None,
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=10,
        border=4,
    )
    qr.add_data(url)
    qr.make(fit=True)
    img = qr.make_image(fill_color="black", back_color="white")
    img.save(str(out_path))
    return out_path


def secure_session_files() -> None:
    for p in DATA_DIR.glob("account.session*"):
        chmod_600(p)


def safe_user_dict(me) -> dict:
    return {
        "id": getattr(me, "id", None),
        "first_name": getattr(me, "first_name", "") or "",
        "last_name": getattr(me, "last_name", "") or "",
        "username": getattr(me, "username", None),
    }


async def cmd_status(args: argparse.Namespace) -> int:
    session_file = Path(f"{SESSION_PREFIX}.session")
    if not session_file.exists():
        emit({"authorized": False, "reason": "session_not_found"})
        return 0
    client, mode = build_client(quick_desktop=args.quick_desktop)
    try:
        await client.connect()
        ok = await client.is_user_authorized()
        if not ok:
            emit({"authorized": False, "mode": mode, "reason": "not_authorized"})
            return 0
        me = await client.get_me()
        secure_session_files()
        emit({"authorized": True, "mode": mode, "user": safe_user_dict(me)})
        return 0
    finally:
        await client.disconnect()


async def cmd_qr_login(args: argparse.Namespace) -> int:
    out_path = Path(args.out)
    if args.dry_run_qr:
        render_qr_png("tg://login?token=TEST_DRY_RUN_TOKEN_FOR_VERIFICATION", out_path)
        emit(
            {
                "status": "dry_run_ok",
                "qr_path": str(out_path),
                "size_bytes": out_path.stat().st_size,
            }
        )
        return 0

    from telethon import errors

    client, mode = build_client(quick_desktop=args.quick_desktop)
    try:
        await client.connect()
        if await client.is_user_authorized():
            me = await client.get_me()
            secure_session_files()
            emit({"status": "already_authorized", "mode": mode, "user": safe_user_dict(me)})
            return 0

        qr_login = await client.qr_login()
        deadline = time.monotonic() + max(15, int(args.timeout))

        while True:
            render_qr_png(qr_login.url, out_path)
            emit(
                {
                    "event": "qr_ready",
                    "mode": mode,
                    "qr_path": str(out_path),
                    "hint": "Откройте Telegram на телефоне: Настройки -> Устройства -> Подключить устройство и отсканируйте QR-код.",
                }
            )
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                emit({"status": "timeout", "message": "Время ожидания сканирования QR-кода истекло."})
                return 2

            wait_step = min(28.0, remaining)
            try:
                await qr_login.wait(timeout=wait_step)
                me = await client.get_me()
                secure_session_files()
                emit({"status": "authorized", "mode": mode, "user": safe_user_dict(me)})
                return 0
            except asyncio.TimeoutError:
                if time.monotonic() >= deadline:
                    emit({"status": "timeout", "message": "Время ожидания сканирования QR-кода истекло."})
                    return 2
                await qr_login.recreate()
            except errors.SessionPasswordNeededError:
                secure_session_files()
                emit(
                    {
                        "status": "needs_2fa",
                        "mode": mode,
                        "message": "На аккаунте включён облачный пароль (2FA). Запросите его через защищённую форму и выполните finish-2fa.",
                    }
                )
                return 0
    finally:
        await client.disconnect()


async def cmd_phone_send_code(args: argparse.Namespace) -> int:
    phone = os.environ.get("TG_PHONE", "").strip()
    if not phone:
        emit({"status": "error", "message": "Переменная окружения TG_PHONE не задана."})
        return 1

    client, mode = build_client(quick_desktop=args.quick_desktop)
    try:
        await client.connect()
        if await client.is_user_authorized():
            me = await client.get_me()
            secure_session_files()
            emit({"status": "already_authorized", "mode": mode, "user": safe_user_dict(me)})
            return 0
        sent = await client.send_code_request(phone)
        save_json(
            PENDING_PHONE_PATH,
            {"phone_code_hash": sent.phone_code_hash, "mode": mode},
            private=True,
        )
        secure_session_files()
        emit(
            {
                "status": "code_sent",
                "mode": mode,
                "message": "Код входа отправлен в Telegram (или по SMS). Запросите код через форму и выполните phone-verify.",
            }
        )
        return 0
    finally:
        await client.disconnect()


async def cmd_phone_verify(args: argparse.Namespace) -> int:
    from telethon import errors

    phone = os.environ.get("TG_PHONE", "").strip()
    code = os.environ.get("TG_CODE", "").strip()
    password = os.environ.get("TG_2FA_PASSWORD", "").strip()

    if not phone or not code:
        emit({"status": "error", "message": "Нужны переменные окружения TG_PHONE и TG_CODE."})
        return 1

    pending = load_json(PENDING_PHONE_PATH, {}) or {}
    phone_code_hash = pending.get("phone_code_hash")
    if not phone_code_hash:
        emit({"status": "error", "message": "Сначала выполните phone-send-code."})
        return 1

    client, mode = build_client(quick_desktop=args.quick_desktop)
    try:
        await client.connect()
        try:
            await client.sign_in(phone=phone, code=code, phone_code_hash=phone_code_hash)
        except errors.SessionPasswordNeededError:
            if not password:
                secure_session_files()
                emit(
                    {
                        "status": "needs_2fa",
                        "mode": mode,
                        "message": "Нужен облачный пароль (2FA). Задайте TG_2FA_PASSWORD и выполните finish-2fa.",
                    }
                )
                return 0
            await client.sign_in(password=password)

        if PENDING_PHONE_PATH.exists():
            PENDING_PHONE_PATH.unlink()
        me = await client.get_me()
        secure_session_files()
        emit({"status": "authorized", "mode": mode, "user": safe_user_dict(me)})
        return 0
    finally:
        await client.disconnect()


async def cmd_finish_2fa(args: argparse.Namespace) -> int:
    password = os.environ.get("TG_2FA_PASSWORD", "").strip()
    if not password:
        emit({"status": "error", "message": "Переменная окружения TG_2FA_PASSWORD не задана."})
        return 1

    client, mode = build_client(quick_desktop=args.quick_desktop)
    try:
        await client.connect()
        if await client.is_user_authorized():
            me = await client.get_me()
            secure_session_files()
            emit({"status": "already_authorized", "mode": mode, "user": safe_user_dict(me)})
            return 0
        await client.sign_in(password=password)
        if PENDING_PHONE_PATH.exists():
            PENDING_PHONE_PATH.unlink()
        me = await client.get_me()
        secure_session_files()
        emit({"status": "authorized", "mode": mode, "user": safe_user_dict(me)})
        return 0
    finally:
        await client.disconnect()


async def cmd_logout(args: argparse.Namespace) -> int:
    session_file = Path(f"{SESSION_PREFIX}.session")
    if session_file.exists():
        try:
            client, _ = build_client(quick_desktop=args.quick_desktop)
            await client.connect()
            if await client.is_user_authorized():
                await client.log_out()
            await client.disconnect()
        except Exception:
            pass
    for p in DATA_DIR.glob("account.session*"):
        p.unlink(missing_ok=True)
    PENDING_PHONE_PATH.unlink(missing_ok=True)
    emit({"status": "logged_out"})
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Авторизация Telegram для бота-лидоруба")
    p.add_argument(
        "--quick-desktop",
        action="store_true",
        help="Использовать публичные параметры Telegram Desktop (без my.telegram.org)",
    )
    sub = p.add_subparsers(dest="command", required=True)

    sub.add_parser("status", help="Проверить статус сессии")

    p_qr = sub.add_parser("qr-login", help="Войти по QR-коду")
    p_qr.add_argument("--timeout", type=int, default=90, help="Ожидание сканирования в секундах")
    p_qr.add_argument("--out", default=str(DATA_DIR / "tg_login_qr.png"), help="Путь для PNG с QR-кодом")
    p_qr.add_argument("--dry-run-qr", action="store_true", help="Сгенерировать тестовый QR без подключения к Telegram")

    sub.add_parser("phone-send-code", help="Отправить код на номер из TG_PHONE")
    sub.add_parser("phone-verify", help="Завершить вход по TG_PHONE и TG_CODE")
    sub.add_parser("finish-2fa", help="Завершить вход с облачным паролем из TG_2FA_PASSWORD")
    sub.add_parser("logout", help="Выйти из аккаунта и удалить сессию")
    return p


def main() -> int:
    ensure_data_dir()
    parser = build_parser()
    args = parser.parse_args()
    handlers = {
        "status": cmd_status,
        "qr-login": cmd_qr_login,
        "phone-send-code": cmd_phone_send_code,
        "phone-verify": cmd_phone_verify,
        "finish-2fa": cmd_finish_2fa,
        "logout": cmd_logout,
    }
    try:
        return asyncio.run(handlers[args.command](args))
    except Exception as exc:
        emit({"status": "error", "error_type": type(exc).__name__, "message": str(exc)})
        return 1


if __name__ == "__main__":
    sys.exit(main())
