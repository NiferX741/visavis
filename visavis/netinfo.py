"""Adresses IPv4 locales, sans dépendre d'une bibliothèque réseau."""

from __future__ import annotations

import socket
import subprocess
import time

_cached: list[str] = []
_cached_at = 0.0


def local_ipv4s() -> list[str]:
    global _cached, _cached_at
    now = time.monotonic()
    if _cached and now - _cached_at < 3:
        return list(_cached)
    found: list[str] = []

    def add(ip: str) -> None:
        if ip and not ip.startswith("127.") and ip not in found:
            found.append(ip)

    try:
        out = subprocess.check_output(["ip", "-4", "-o", "addr", "show"], text=True, timeout=2)
    except (OSError, subprocess.SubprocessError):
        out = ""
    for line in out.splitlines():
        parts = line.split()
        if "inet" in parts:
            try:
                add(parts[parts.index("inet") + 1].split("/")[0])
            except (IndexError, ValueError):
                continue
    try:
        infos = socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET, socket.SOCK_STREAM)
    except OSError:
        infos = []
    for info in infos:
        add(info[4][0])
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("192.0.2.1", 9))
        add(sock.getsockname()[0])
    except OSError:
        pass
    finally:
        sock.close()
    _cached = found
    _cached_at = now
    return list(found)
