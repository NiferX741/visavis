"""Session directe entre le PC qui partage et celui qui regarde."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
from concurrent.futures import ThreadPoolExecutor

from visavis.capture import CaptureFailed, Grab
from visavis.inject import sanitize_input
from visavis.protocol import (
    BYE,
    FRAME,
    INPUT,
    MAGIC,
    PING,
    PONG,
    ProtocolError,
    clean_name,
    codes_match,
    pretty_ip,
    read_line,
    read_msg,
    write_json_line,
    write_msg,
)

log = logging.getLogger("visavis")


class Denied(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class LinkError(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class HostSession:
    def __init__(
        self,
        *,
        code: str,
        name: str,
        capture,
        injector,
        profile,
        allow_control: bool,
        emit,
        decision_timeout: float = 30,
        deny_delay: float = 0.6,
    ) -> None:
        self.code = code
        self.name = name
        self.capture = capture
        self.injector = injector
        self.profile = profile
        self.allow_control = allow_control
        self._emit = emit
        self.decision_timeout = decision_timeout
        self.deny_delay = deny_delay
        self.server: asyncio.AbstractServer | None = None
        self.running = False
        self.live = False
        self.client_active = False
        self.writer: asyncio.StreamWriter | None = None
        self.write_lock = asyncio.Lock()
        self.decision: asyncio.Future | None = None
        self.peer = ""
        self.pending_name = ""
        self.pending_ip = ""
        self.deadline = 0.0
        self.screen = ""
        self.fps = 0.0
        self.kbps = 0.0
        self._emit_enabled = True
        self._stopped = False
        self._stop_lock = asyncio.Lock()
        self._no_client = asyncio.Event()
        self._no_client.set()
        self.capture_task: asyncio.Task | None = None
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="visavis-capture")
        self.inject_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="visavis-input")
        self._stat_t = time.monotonic()
        self._stat_frames = 0
        self._stat_bytes = 0
        self._last_preview = 0.0
        self._in_window = 0.0
        self._in_count = 0

    def emit(self, event: dict) -> None:
        if not self._emit_enabled:
            return
        try:
            self._emit(event)
        except Exception:
            log.exception("notification interne")

    async def start(self, port: int) -> int:
        loop = asyncio.get_running_loop()
        try:
            grab = await loop.run_in_executor(self.pool, self.capture.grab)
        except CaptureFailed:
            raise
        except Exception as exc:
            raise CaptureFailed("écran") from exc
        self._apply_grab(grab, preview=True)
        self.server = await asyncio.start_server(self._on_client, "0.0.0.0", port, reuse_address=True)
        self.running = True
        self.capture_task = asyncio.create_task(self._capture_loop(), name="visavis-capture")
        bound = self.server.sockets[0].getsockname()[1]
        log.info("partage en écoute sur le port %s", bound)
        self.emit({"kind": "refresh"})
        return bound

    async def stop(self) -> None:
        async with self._stop_lock:
            if self._stopped:
                return
            self._stopped = True
            self._emit_enabled = False
            self.running = False
            self.live = False
            future = self.decision
            if future is not None and not future.done():
                future.set_result(False)
            writer = self.writer
            if writer is not None:
                with contextlib.suppress(Exception):
                    await write_msg(writer, BYE, b"", self.write_lock)
                with contextlib.suppress(Exception):
                    writer.close()
                    await writer.wait_closed()
            if self.server is not None:
                self.server.close()
                await self.server.wait_closed()
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self._no_client.wait(), timeout=2)
            task = self.capture_task
            if task is not None:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
            loop = asyncio.get_running_loop()
            with contextlib.suppress(Exception):
                await loop.run_in_executor(None, lambda: self.pool.shutdown(wait=True, cancel_futures=True))
            with contextlib.suppress(Exception):
                await loop.run_in_executor(self.inject_pool, self.injector.release_all)
            with contextlib.suppress(Exception):
                await loop.run_in_executor(None, lambda: self.inject_pool.shutdown(wait=False, cancel_futures=True))
            close = getattr(self.capture, "close", None)
            if close:
                with contextlib.suppress(Exception):
                    close()
            log.info("partage arrêté")

    def _apply_grab(self, grab: Grab, *, preview: bool) -> None:
        self.screen = f"{grab.width}×{grab.height}"
        self.injector.set_geometry(grab.left, grab.top, grab.width, grab.height)
        if preview and grab.jpeg:
            self.emit({"kind": "preview", "jpeg": grab.jpeg})

    async def _capture_loop(self) -> None:
        loop = asyncio.get_running_loop()
        try:
            while self.running:
                started = loop.time()
                try:
                    grab = await loop.run_in_executor(self.pool, self.capture.grab)
                except asyncio.CancelledError:
                    raise
                except Exception:
                    log.exception("capture de l'écran impossible")
                    self.running = False
                    self.emit(
                        {
                            "kind": "error",
                            "error": "Impossible de capturer l'écran. Sur Linux, ouvrez une session X11.",
                        }
                    )
                    return
                now = loop.time()
                preview = now - self._last_preview >= 0.25
                if preview:
                    self._last_preview = now
                self._apply_grab(grab, preview=preview)
                writer = self.writer
                if self.live and writer is not None and grab.jpeg:
                    try:
                        await write_msg(writer, FRAME, grab.jpeg, self.write_lock)
                    except (ConnectionError, RuntimeError, OSError):
                        self.live = False
                    else:
                        self._stat_frames += 1
                        self._stat_bytes += len(grab.jpeg)
                        if now - self._stat_t >= 0.5:
                            elapsed = max(now - self._stat_t, 0.001)
                            self.fps = self._stat_frames / elapsed
                            self.kbps = (self._stat_bytes * 8 / 1000) / elapsed
                            self._stat_frames = 0
                            self._stat_bytes = 0
                            self._stat_t = now
                            self.emit({"kind": "stats"})
                target = self.profile.fps if self.live else 4
                delay = max(0.0, (1 / max(1, target)) - (loop.time() - started))
                await asyncio.sleep(delay)
        except asyncio.CancelledError:
            return

    async def _on_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        peer = writer.get_extra_info("peername")
        ip = pretty_ip(peer[0]) if peer else ""
        if self.client_active or not self.running:
            log.info("session refusée (busy) depuis %s", ip or "inconnu")
            await self._deny(writer, "busy")
            await _close_writer(writer)
            return
        self.client_active = True
        self._no_client.clear()
        try:
            await self._session(reader, writer, ip)
        except Exception:
            log.exception("session hôte interrompue")
        finally:
            self.client_active = False
            self.live = False
            self.writer = None
            self.fps = 0.0
            self.kbps = 0.0
            self.pending_name = ""
            self.pending_ip = ""
            future = self.decision
            self.decision = None
            if future is not None and not future.done():
                future.cancel()
            with contextlib.suppress(Exception):
                await asyncio.get_running_loop().run_in_executor(self.inject_pool, self.injector.release_all)
            await _close_writer(writer)
            self._no_client.set()
            if self.running:
                self.emit({"kind": "refresh"})

    async def _session(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, ip: str) -> None:
        try:
            magic = await read_line(reader)
        except (TimeoutError, ConnectionError, ProtocolError):
            return
        if magic.strip() != MAGIC:
            await self._deny(writer, "protocol")
            return
        try:
            raw = await read_line(reader)
            hello = json.loads(raw.decode("utf-8"))
        except (TimeoutError, ConnectionError, ProtocolError, UnicodeDecodeError, json.JSONDecodeError):
            await self._deny(writer, "protocol")
            return
        if not isinstance(hello, dict) or not codes_match(str(hello.get("code", "")), self.code):
            log.info("session refusée (code) depuis %s", ip or "inconnu")
            await self._deny(writer, "code", delay=self.deny_delay)
            return
        peer_name = clean_name(str(hello.get("name", "")))
        loop = asyncio.get_running_loop()
        self.decision = loop.create_future()
        self.pending_name = peer_name
        self.pending_ip = ip
        self.deadline = time.time() + self.decision_timeout
        self.emit({"kind": "refresh"})
        try:
            await write_json_line(writer, {"type": "pending"})
        except (ConnectionError, OSError):
            return
        watch = self._arm_disconnect_watch(writer)
        try:
            done, _pending = await asyncio.wait(
                {self.decision, watch},
                timeout=self.decision_timeout,
                return_when=asyncio.FIRST_COMPLETED,
            )
        finally:
            if not watch.done():
                watch.cancel()
        if (
            watch.done()
            and not watch.cancelled()
            and watch.exception() is None
            and watch.result() == b""
            and self.decision is not None
            and not self.decision.done()
        ):
            self.decision.set_result(False)
        if self.decision not in done and (self.decision is None or not self.decision.done()):
            if self.decision is not None and not self.decision.done():
                self.decision.cancel()
            log.info("session refusée (timeout) depuis %s", ip or "inconnu")
            self.pending_name = ""
            self.emit({"kind": "refresh"})
            await self._deny(writer, "timeout")
            return
        try:
            accepted = bool(self.decision.result())
        except (asyncio.CancelledError, asyncio.InvalidStateError):
            accepted = False
        self.pending_name = ""
        if not accepted or not self.running:
            log.info("session refusée (refused) depuis %s", ip or "inconnu")
            self.emit({"kind": "refresh"})
            await self._deny(writer, "refused")
            return
        try:
            await write_json_line(
                writer,
                {"type": "accept", "name": self.name, "control": self.allow_control},
            )
        except (ConnectionError, OSError):
            return
        self.writer = writer
        self.peer = peer_name
        self.live = True
        self._stat_t = time.monotonic()
        log.info("session acceptée depuis %s (%s)", peer_name, ip or "inconnu")
        self.emit({"kind": "refresh"})
        await self._read_inputs(reader)

    def _arm_disconnect_watch(self, writer: asyncio.StreamWriter) -> asyncio.Future:
        loop = asyncio.get_running_loop()
        future: asyncio.Future = loop.create_future()
        protocol = writer.transport.get_protocol()
        original = protocol.connection_lost

        def connection_lost(exc):
            if not future.done():
                future.set_result(b"")
            with contextlib.suppress(Exception):
                original(exc)

        protocol.connection_lost = connection_lost
        return future

    async def _read_inputs(self, reader: asyncio.StreamReader) -> None:
        while self.running and self.live:
            try:
                kind, payload = await read_msg(reader, timeout=20)
            except (TimeoutError, asyncio.IncompleteReadError, ConnectionError, ProtocolError, OSError):
                return
            if kind == PING:
                with contextlib.suppress(ConnectionError, OSError, ProtocolError):
                    await write_msg(self.writer, PONG, payload[:64], self.write_lock)
            elif kind == BYE:
                return
            elif kind == INPUT:
                self._queue_input(payload)

    def _queue_input(self, payload: bytes) -> None:
        if len(payload) > 2048:
            return
        try:
            event = json.loads(payload.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return
        clean = sanitize_input(event)
        if clean is None:
            return
        if clean["t"] != "release" and not self.allow_control:
            return
        now = time.monotonic()
        if now - self._in_window > 1:
            self._in_window = now
            self._in_count = 0
        self._in_count += 1
        if self._in_count > 250 and clean["t"] == "move":
            return
        with contextlib.suppress(RuntimeError):
            self.inject_pool.submit(self.injector.handle, clean)

    async def _deny(self, writer: asyncio.StreamWriter, reason: str, delay: float = 0) -> None:
        with contextlib.suppress(ConnectionError, OSError):
            await write_json_line(writer, {"type": "deny", "reason": reason})
            if delay:
                await asyncio.sleep(delay)


async def _close_writer(writer: asyncio.StreamWriter) -> None:
    with contextlib.suppress(Exception):
        writer.close()
        await writer.wait_closed()


class ViewerSession:
    def __init__(self, on_frame, on_latency, on_status) -> None:
        self.on_frame = on_frame
        self.on_latency = on_latency
        self.on_status = on_status
        self.reader: asyncio.StreamReader | None = None
        self.writer: asyncio.StreamWriter | None = None
        self.write_lock = asyncio.Lock()
        self.peer = ""
        self.remote_control = True
        self.alive = False
        self.closed = asyncio.Event()
        self._closed_once = False
        self._urgent: list[dict] = []
        self._move: dict | None = None
        self._flush_task: asyncio.Task | None = None
        self._read_task: asyncio.Task | None = None
        self._ping_task: asyncio.Task | None = None

    async def connect(self, host: str, port: int, code: str, name: str) -> None:
        try:
            self.reader, self.writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout=8)
        except TimeoutError as exc:
            raise LinkError("timeout") from exc
        except ConnectionRefusedError as exc:
            raise LinkError("refused") from exc
        except OSError as exc:
            raise LinkError("network") from exc
        assert self.writer is not None
        self.writer.write(MAGIC + b"\n")
        hello = json.dumps({"code": code, "name": name}, ensure_ascii=False, separators=(",", ":")).encode()
        self.writer.write(hello + b"\n")
        try:
            await self.writer.drain()
        except (ConnectionError, OSError) as exc:
            await self.close()
            raise LinkError("network") from exc
        deadline = time.monotonic() + 40
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                await self.close()
                raise Denied("timeout")
            try:
                line = await read_line(self.reader, timeout=remaining)
            except TimeoutError as exc:
                await self.close()
                raise Denied("timeout") from exc
            except (ConnectionError, ProtocolError, OSError) as exc:
                await self.close()
                raise LinkError("network") from exc
            if not line:
                await self.close()
                raise LinkError("closed")
            try:
                msg = json.loads(line.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                await self.close()
                raise LinkError("protocol") from exc
            kind = msg.get("type") if isinstance(msg, dict) else None
            if kind == "pending":
                self.on_status("pending")
                continue
            if kind == "deny":
                await self.close()
                raise Denied(str(msg.get("reason") or "refused"))
            if kind == "accept":
                self.peer = clean_name(str(msg.get("name") or ""))
                self.remote_control = bool(msg.get("control", True))
                break
        self.alive = True
        self._read_task = asyncio.create_task(self._read(), name="visavis-view-read")
        self._ping_task = asyncio.create_task(self._ping(), name="visavis-view-ping")

    def send_input(self, event: dict) -> None:
        if not self.alive:
            return
        if event.get("t") == "move":
            self._move = event
        elif len(self._urgent) < 40 or event.get("t") == "release":
            self._urgent.append(event)
        if self._flush_task is None or self._flush_task.done():
            self._flush_task = asyncio.create_task(self._flush(), name="visavis-view-input")

    async def _flush(self) -> None:
        while self.alive and self.writer is not None:
            if self._urgent:
                event = self._urgent.pop(0)
            elif self._move is not None:
                event = self._move
                self._move = None
            else:
                return
            payload = json.dumps(event, ensure_ascii=False, separators=(",", ":")).encode()
            try:
                await write_msg(self.writer, INPUT, payload, self.write_lock)
            except (ConnectionError, OSError, ProtocolError):
                self.alive = False
                self.closed.set()
                return

    async def _read(self) -> None:
        assert self.reader is not None
        try:
            while self.alive:
                kind, payload = await read_msg(self.reader, timeout=30)
                if kind == FRAME:
                    self.on_frame(payload)
                elif kind == PONG and len(payload) >= 8:
                    sent = int.from_bytes(payload[:8], "big")
                    self.on_latency(max(0, int(time.time() * 1000) - sent))
                elif kind == BYE:
                    break
        except asyncio.CancelledError:
            raise
        except (TimeoutError, asyncio.IncompleteReadError, ConnectionError, ProtocolError, OSError):
            pass
        finally:
            self.alive = False
            self.closed.set()

    async def _ping(self) -> None:
        try:
            while self.alive and self.writer is not None:
                await asyncio.sleep(2)
                if not self.alive or self.writer is None:
                    return
                payload = int(time.time() * 1000).to_bytes(8, "big")
                try:
                    await write_msg(self.writer, PING, payload, self.write_lock)
                except (ConnectionError, OSError, ProtocolError):
                    return
        except asyncio.CancelledError:
            return

    async def close(self) -> None:
        if self._closed_once:
            return
        self._closed_once = True
        self.alive = False
        writer = self.writer
        if writer is not None:
            with contextlib.suppress(Exception):
                await write_msg(writer, BYE, b"", self.write_lock)
            with contextlib.suppress(Exception):
                writer.close()
                await writer.wait_closed()
            self.writer = None
        tasks = [task for task in (self._read_task, self._ping_task, self._flush_task) if task and not task.done()]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self.closed.set()
