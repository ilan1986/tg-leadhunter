#!/usr/bin/env python3
"""Общие утилиты для Grok бота-лидоруба Telegram."""

from __future__ import annotations

import json
import os
import re
import sqlite3
import stat
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
CONFIG_PATH = DATA_DIR / "config.json"
STATE_DB_PATH = DATA_DIR / "state.db"
SESSION_PREFIX = DATA_DIR / "account"
CREDS_ENV_PATH = DATA_DIR / "tg_creds.env"
PENDING_PHONE_PATH = DATA_DIR / ".pending_phone.json"

# Публичные параметры официального Telegram Desktop для опции быстрого старта.
# Для долгой и безопасной работы рекомендуется использовать свой api_id/api_hash с my.telegram.org.
DESKTOP_API_ID = 2040
DESKTOP_API_HASH = "b18441a1ff607e10a989891a5462e627"
DESKTOP_CLIENT_PARAMS = {
    "device_model": "Desktop",
    "system_version": "Windows 10",
    "app_version": "5.9.0 x64",
    "lang_code": "ru",
    "system_lang_code": "ru-RU",
}


def ensure_data_dir() -> Path:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    return DATA_DIR


def chmod_600(path: Path) -> None:
    if path.exists():
        os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def load_json(path: Path, default: Any = None) -> Any:
    if not path.exists():
        return default
    with path.open("r", encoding="utf-8") as f:
        return json.load(f)


def save_json(path: Path, data: Any, private: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    if private:
        chmod_600(path)


def _read_env_file(path: Path) -> dict[str, str]:
    result: dict[str, str] = {}
    if not path.exists():
        return result
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        result[k.strip()] = v.strip().strip('"').strip("'")
    return result


def load_credentials(quick_desktop: bool = False) -> tuple[int, str, str]:
    """Возвращает (api_id, api_hash, mode). Никогда не печатает секреты."""
    cfg = load_json(CONFIG_PATH, {}) or {}
    cfg_mode = cfg.get("auth_mode", "")

    api_id_raw = os.environ.get("TG_API_ID", "").strip()
    api_hash = os.environ.get("TG_API_HASH", "").strip()

    if not (api_id_raw and api_hash):
        env_vals = _read_env_file(CREDS_ENV_PATH)
        api_id_raw = api_id_raw or env_vals.get("TG_API_ID", "").strip()
        api_hash = api_hash or env_vals.get("TG_API_HASH", "").strip()

    if api_id_raw and api_hash:
        try:
            return int(api_id_raw), api_hash, "own_api"
        except ValueError as exc:
            raise RuntimeError("TG_API_ID должен быть целым числом") from exc

    if quick_desktop or cfg_mode == "quick_desktop":
        return DESKTOP_API_ID, DESKTOP_API_HASH, "quick_desktop"

    raise RuntimeError(
        "Не найдены TG_API_ID и TG_API_HASH. Задайте их через переменные окружения "
        "или запустите с флагом --quick-desktop."
    )


def _build_ws_connection():
    """Строит подкласс Telethon ObfuscatedConnection поверх WebSocket (Telegram Web /apiws)."""
    import asyncio
    import struct
    import websockets
    from telethon.crypto import AESModeCTR
    from telethon.network.connection.connection import ObfuscatedConnection
    from telethon.network.connection.tcpintermediate import IntermediatePacketCodec
    from telethon.network.connection.tcpobfuscated import ObfuscatedIO

    dc_domains = {
        1: "pluto",
        2: "venus",
        3: "aurora",
        4: "vesta",
        5: "flora",
    }

    class WsReader:
        def __init__(self, ws):
            self._ws = ws
            self._buf = bytearray()

        async def readexactly(self, n: int) -> bytes:
            while len(self._buf) < n:
                try:
                    chunk = await self._ws.recv()
                except websockets.exceptions.ConnectionClosed as exc:
                    raise asyncio.IncompleteReadError(bytes(self._buf), n) from exc
                if isinstance(chunk, str):
                    chunk = chunk.encode("latin1")
                if not chunk:
                    raise asyncio.IncompleteReadError(bytes(self._buf), n)
                self._buf.extend(chunk)
            out = bytes(self._buf[:n])
            del self._buf[:n]
            return out

    class WsWriter:
        def __init__(self, ws):
            self._ws = ws
            self._buf = bytearray()
            self._close_task = None

        def write(self, data: bytes) -> None:
            self._buf.extend(data)

        async def drain(self) -> None:
            if not self._buf:
                return
            payload = bytes(self._buf)
            self._buf.clear()
            try:
                await self._ws.send(payload)
            except websockets.exceptions.ConnectionClosed as exc:
                raise ConnectionError("WebSocket closed during send") from exc

        def close(self) -> None:
            if self._close_task is None:
                try:
                    self._close_task = asyncio.create_task(self._ws.close())
                except RuntimeError:
                    pass

        async def wait_closed(self) -> None:
            if self._close_task is not None:
                try:
                    await self._close_task
                except Exception:
                    pass
            try:
                await self._ws.wait_closed()
            except Exception:
                pass

    class WsObfuscatedIO(ObfuscatedIO):
        def __init__(self, connection):
            self._reader = connection._reader
            self._writer = connection._writer
            (self.header, self._encrypt, self._decrypt) = self._init_header_dc(
                connection.packet_codec, connection._dc_id
            )

        @staticmethod
        def _init_header_dc(packet_codec, dc_id: int | None):
            keywords = (b"PVrG", b"GET ", b"POST", b"\xee\xee\xee\xee")
            while True:
                rnd = os.urandom(64)
                if (
                    rnd[0] != 0xEF
                    and rnd[:4] not in keywords
                    and rnd[4:8] != b"\x00\x00\x00\x00"
                ):
                    break
            buf = bytearray(rnd)
            rev = buf[55:7:-1]
            encryptor = AESModeCTR(bytes(buf[8:40]), bytes(buf[40:56]))
            decryptor = AESModeCTR(bytes(rev[:32]), bytes(rev[32:48]))
            buf[56:60] = packet_codec.obfuscate_tag
            if dc_id:
                buf[60:62] = struct.pack("<h", dc_id)
            buf[56:64] = encryptor.encrypt(bytes(buf))[56:64]
            return bytes(buf), encryptor, decryptor

    class ConnectionWebSocket(ObfuscatedConnection):
        obfuscated_io = WsObfuscatedIO
        packet_codec = IntermediatePacketCodec

        def _ws_url(self) -> str:
            dc_raw = self._dc_id or 2
            dc = abs(dc_raw)
            name = dc_domains.get(dc, "venus")
            path = "apiws_test" if dc_raw < 0 else "apiws"
            return f"wss://{name}.web.telegram.org/{path}"

        async def _connect(self, timeout=None, ssl=None):
            url = self._ws_url()
            eff_timeout = timeout or 15
            # ping_interval=None обязателен: nginx/apiws Telegram рвёт соединение на WS ping.
            self._ws = await asyncio.wait_for(
                websockets.connect(
                    url,
                    subprotocols=["binary"],
                    origin="https://web.telegram.org",
                    max_size=None,
                    open_timeout=eff_timeout,
                    ping_interval=None,
                    ping_timeout=None,
                ),
                timeout=eff_timeout,
            )
            self._reader = WsReader(self._ws)
            self._writer = WsWriter(self._ws)
            self._codec = self.packet_codec(self)
            self._init_conn()
            await self._writer.drain()

        def __str__(self) -> str:
            return f"{self._ws_url()}/WebSocket"

    return ConnectionWebSocket


def _proxy_kwargs() -> dict:
    """На компьютере бота сырой TCP к Telegram режется шлюзом, а HTTPS/WSS проходит.
    По умолчанию при наличии SAND_EGRESS_TUNNEL_PROXY_ADDR используем MTProto поверх WebSocket.
    TG_TRANSPORT=tcp возвращает обычный TCP-режим."""
    mode = (
        os.environ.get("TG_TRANSPORT")
        or ("ws" if os.environ.get("SAND_EGRESS_TUNNEL_PROXY_ADDR") else "tcp")
    ).strip().lower()
    if mode == "tcp":
        return {}
    if mode == "ws":
        return {"connection": _build_ws_connection()}
    return {}


def build_client(quick_desktop: bool = False, session_prefix: Path | None = None):
    from telethon import TelegramClient

    ensure_data_dir()
    api_id, api_hash, mode = load_credentials(quick_desktop=quick_desktop)
    prefix = str(session_prefix or SESSION_PREFIX)
    if mode == "quick_desktop":
        client = TelegramClient(prefix, api_id, api_hash, **DESKTOP_CLIENT_PARAMS, **_proxy_kwargs())
    else:
        client = TelegramClient(
            prefix,
            api_id,
            api_hash,
            device_model="LeadHunter",
            system_version="Linux",
            app_version="1.0",
            lang_code="ru",
            system_lang_code="ru-RU",
            **_proxy_kwargs(),
        )
    return client, mode


def normalize_chat_ref(raw: str) -> dict[str, Any]:
    """Разбирает ссылку или @username чата Telegram."""
    text = str(raw).strip()
    if not text:
        raise ValueError("Пустая ссылка на чат")

    if re.fullmatch(r"-?\d+", text):
        return {"raw": text, "kind": "id", "value": int(text), "key": f"id:{text}"}

    m_invite = re.search(
        r"(?:https?://)?(?:t\.me|telegram\.me)/(?:\+|joinchat/)([A-Za-z0-9_-]+)",
        text,
        re.IGNORECASE,
    )
    if m_invite:
        invite_hash = m_invite.group(1)
        return {
            "raw": text,
            "kind": "invite",
            "value": invite_hash,
            "key": f"invite:{invite_hash}",
        }

    m_pub = re.search(
        r"(?:https?://)?(?:t\.me|telegram\.me)/([A-Za-z][A-Za-z0-9_]{3,})",
        text,
        re.IGNORECASE,
    )
    if m_pub:
        uname = m_pub.group(1).lower()
        return {"raw": text, "kind": "public", "value": uname, "key": f"@{uname}"}

    uname_clean = text.lstrip("@").strip()
    if re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{3,}", uname_clean):
        uname = uname_clean.lower()
        return {"raw": text, "kind": "public", "value": uname, "key": f"@{uname}"}

    raise ValueError(f"Не удалось распознать ссылку на чат: {text}")


def init_db(db_path: Path | None = None) -> sqlite3.Connection:
    ensure_data_dir()
    target = db_path or STATE_DB_PATH
    conn = sqlite3.connect(str(target))
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS chats (
            chat_key TEXT PRIMARY KEY,
            chat_id INTEGER,
            title TEXT,
            username TEXT,
            join_status TEXT DEFAULT 'pending',
            last_message_id INTEGER DEFAULT 0,
            updated_at TEXT
        );

        CREATE TABLE IF NOT EXISTS seen_messages (
            chat_id INTEGER NOT NULL,
            message_id INTEGER NOT NULL,
            seen_at TEXT NOT NULL,
            PRIMARY KEY (chat_id, message_id)
        );

        CREATE TABLE IF NOT EXISTS leads_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            chat_id INTEGER,
            message_id INTEGER,
            sender_id INTEGER,
            sender_link TEXT,
            created_at TEXT,
            forwarded INTEGER DEFAULT 0
        );
        """
    )
    conn.commit()
    return conn


def build_message_link(chat_username: str | None, chat_id: int | None, message_id: int) -> str:
    if chat_username:
        return f"https://t.me/{chat_username}/{message_id}"
    if chat_id is not None:
        s = str(chat_id)
        if s.startswith("-100"):
            internal_id = s[4:]
        else:
            internal_id = s.lstrip("-")
        return f"https://t.me/c/{internal_id}/{message_id}"
    return ""


def build_sender_link(username: str | None, sender_id: int | None) -> str:
    if username:
        return f"https://t.me/{username}"
    if sender_id is not None:
        return f"tg://user?id={sender_id}"
    return ""
