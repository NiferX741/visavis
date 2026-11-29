"""Framing binaire et règles de la poignée de main Visavis."""

from __future__ import annotations

import asyncio
import hmac
import json
import secrets

MAGIC = b"VISAVIS 1"
MAX_FRAME = 6_000_000
CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
FRAME = 1
INPUT = 2
PING = 3
PONG = 4
BYE = 5


class ProtocolError(Exception):
    """Message distant illisible ou trop grand."""


def generate_code(length: int = 6) -> str:
    return "".join(secrets.choice(CODE_ALPHABET) for _ in range(length))


def normalize_code(value: str) -> str:
    chars: list[str] = []
    for ch in value.upper():
        if "A" <= ch <= "Z" or "0" <= ch <= "9":
            chars.append(ch)
    return "".join(chars)


def codes_match(given: str, expected: str) -> bool:
    left = normalize_code(given).encode("ascii", "ignore")
    right = normalize_code(expected).encode("ascii", "ignore")
    if len(left) != len(right) or not right:
        return False
    return hmac.compare_digest(left, right)


def clean_name(value: str) -> str:
    cleaned = "".join(ch for ch in value if ch.isprintable() and ch not in "\r\n\t")
    cleaned = cleaned.strip()[:40]
    return cleaned or "PC"


def pretty_ip(ip: str) -> str:
    if ip.startswith("::ffff:"):
        return ip[7:]
    return ip


async def write_json_line(writer: asyncio.StreamWriter, payload: dict) -> None:
    data = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    writer.write(data + b"\n")
    await writer.drain()


async def read_line(reader: asyncio.StreamReader, limit: int = 8192, timeout: float = 15) -> bytes:
    line = await asyncio.wait_for(reader.readline(), timeout)
    if len(line) > limit:
        raise ProtocolError("ligne trop longue")
    return line


async def write_msg(
    writer: asyncio.StreamWriter,
    kind: int,
    payload: bytes,
    lock: asyncio.Lock,
) -> None:
    if len(payload) > MAX_FRAME:
        raise ProtocolError("message trop grand")
    packet = bytes((kind,)) + len(payload).to_bytes(4, "big") + payload
    async with lock:
        writer.write(packet)
        await writer.drain()


async def read_msg(reader: asyncio.StreamReader, timeout: float = 30) -> tuple[int, bytes]:
    header = await asyncio.wait_for(reader.readexactly(5), timeout)
    kind = header[0]
    size = int.from_bytes(header[1:5], "big")
    if size > MAX_FRAME:
        raise ProtocolError("message trop grand")
    if size == 0:
        return kind, b""
    payload = await asyncio.wait_for(reader.readexactly(size), timeout)
    return kind, payload
