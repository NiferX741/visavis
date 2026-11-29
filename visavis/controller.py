"""État de l'application : partage, viewer, et fenêtres locales."""

from __future__ import annotations

import asyncio
import contextlib
import errno
import json
import logging
import platform
import time

from aiohttp import web

from visavis import __version__
from visavis.capture import PROFILES, CaptureFailed, RealCapture
from visavis.inject import Injector, sanitize_input
from visavis.link import Denied, HostSession, LinkError, ViewerSession
from visavis.netinfo import local_ipv4s
from visavis.protocol import clean_name, normalize_code

log = logging.getLogger("visavis")

UI_GRACE_SECONDS = 6

DENY_TEXT = {
    "code": "Ce code ne correspond pas. Vérifiez les 6 caractères.",
    "refused": "La personne devant l'autre PC a refusé.",
    "timeout": "Pas de réponse. La demande a expiré.",
    "busy": "Ce PC a déjà une session en cours.",
    "protocol": "Ce programme n'a pas reconnu la demande. Les deux PC ont-ils la même version ?",
}
LINK_TEXT = {
    "timeout": "Le PC ne répond pas. Vérifiez l'adresse, le port et le pare-feu.",
    "refused": "Connexion refusée. Le partage est-il démarré sur l'autre PC ?",
    "network": "Impossible de joindre ce PC. Vérifiez l'adresse et le réseau.",
    "closed": "L'autre PC a fermé la connexion.",
    "protocol": "Réponse inattendue. Les deux PC ont-ils la même version ?",
}


class ApiError(Exception):
    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.message = message
        self.status = status


class Client:
    def __init__(self, ws: web.WebSocketResponse) -> None:
        self.ws = ws
        self.lock = asyncio.Lock()
        self.task: asyncio.Task | None = None

    async def send_text(self, data: str) -> None:
        async with self.lock:
            await self.ws.send_str(data)

    async def send_bytes(self, data: bytes) -> None:
        async with self.lock:
            await self.ws.send_bytes(data)


def machine_name() -> str:
    return clean_name(platform.node() or "cet-ordinateur")


def real_capture(profile):
    return RealCapture(profile)


def real_injector():
    return Injector()


class Controller:
    def __init__(self, capture_factory=real_capture, inject_factory=real_injector) -> None:
        self.capture_factory = capture_factory
        self.inject_factory = inject_factory
        self.hostname = machine_name()
        self.ui_port: int | None = None
        self.clients: dict[web.WebSocketResponse, Client] = {}
        self._op_lock = asyncio.Lock()
        self._dirty = asyncio.Event()
        self._shutdown = False
        self._shutdown_done = False
        self._background_started = False
        self._broadcaster_task: asyncio.Task | None = None
        self._watchdog_task: asyncio.Task | None = None
        self.saw_ws = False
        self.last_ui = time.monotonic()

        self.host_session: HostSession | None = None
        self.host_running = False
        self.host_error = ""
        self.host_code = ""
        self.host_port = 47520
        self.host_profile = "net"
        self.host_control = True
        self.host_jpeg: bytes | None = None
        self.host_seq = 0

        self.viewer_session: ViewerSession | None = None
        self._viewer_task: asyncio.Task | None = None
        self.viewer_status = "idle"
        self.viewer_error = ""
        self.viewer_peer = ""
        self.viewer_host = ""
        self.viewer_port = 47520
        self.viewer_fps = 0.0
        self.viewer_latency: int | None = None
        self.viewer_remote_control = True
        self.viewer_wants_control = False
        self.viewer_jpeg: bytes | None = None
        self.viewer_seq = 0
        self._vframes = 0
        self._vf_t = time.monotonic()

    def start_background(self) -> None:
        if self._background_started:
            return
        self._background_started = True
        self._broadcaster_task = asyncio.create_task(self._broadcaster(), name="visavis-state")
        self._watchdog_task = asyncio.create_task(self._watchdog(), name="visavis-watch")

    def touch(self) -> None:
        self._dirty.set()

    def mark_ws(self) -> None:
        self.saw_ws = True
        self.last_ui = time.monotonic()

    async def shutdown(self) -> None:
        async with self._op_lock:
            if self._shutdown_done:
                return
            self._shutdown_done = True
            self._shutdown = True
            self._dirty.set()
        await self.stop_host(clear_error=True)
        await self.disconnect_viewer()
        tasks = [task for task in (self._broadcaster_task, self._watchdog_task) if task]
        for task in tasks:
            task.cancel()
        for task in tasks:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task

    def snapshot(self) -> dict:
        session = self.host_session
        pending = None
        peer = ""
        if self.host_running and session is not None:
            if session.live:
                status = "live"
                peer = session.peer
            elif session.pending_name and session.decision is not None and not session.decision.done():
                status = "pending"
                peer = session.pending_name
                pending = {
                    "name": session.pending_name,
                    "ip": session.pending_ip,
                    "deadline": session.deadline,
                }
            else:
                status = "listening"
            fps = round(session.fps, 1)
            kbps = round(session.kbps, 1)
            screen = session.screen
            port = self.host_port
            code = self.host_code
        else:
            status = "error" if self.host_error else "idle"
            fps = 0
            kbps = 0
            screen = ""
            port = self.host_port
            code = ""
        return {
            "version": __version__,
            "hostname": self.hostname,
            "ips": local_ipv4s(),
            "host": {
                "running": self.host_running and session is not None,
                "status": status,
                "error": self.host_error,
                "port": port,
                "code": code,
                "profile": self.host_profile,
                "control": self.host_control,
                "peer": peer,
                "pending": pending,
                "fps": fps,
                "kbps": kbps,
                "screen": screen,
            },
            "viewer": {
                "status": self.viewer_status,
                "error": self.viewer_error,
                "peer": self.viewer_peer,
                "host": self.viewer_host,
                "port": self.viewer_port,
                "fps": round(self.viewer_fps, 1),
                "latency_ms": self.viewer_latency,
                "remote_control": self.viewer_remote_control,
                "wants_control": self.viewer_wants_control,
            },
        }

    async def start_host(self, *, port: int, profile: str, control: bool) -> None:
        if profile not in PROFILES:
            raise ApiError("Choisissez un débit : fluide, net ou fin.")
        if port == self.ui_port:
            raise ApiError("Ce port sert à l'interface. Choisissez-en un autre.")
        async with self._op_lock:
            if self.host_session is not None or self.host_running:
                raise ApiError("Un partage est déjà en cours.")
            code = self._new_code()
            try:
                capture = self.capture_factory(PROFILES[profile])
                injector = self.inject_factory()
            except Exception as exc:
                log.warning("préparation du partage impossible : %s", type(exc).__name__)
                raise ApiError(
                    "Impossible de préparer la capture ou le clavier. "
                    "Sur Linux, ouvrez une session X11."
                ) from exc
            session = HostSession(
                code=code,
                name=self.hostname,
                capture=capture,
                injector=injector,
                profile=PROFILES[profile],
                allow_control=control,
                emit=self._on_host_event,
            )
            self.host_session = session
            self.host_code = code
            self.host_profile = profile
            self.host_control = control
            self.host_error = ""
            self.host_port = port
            try:
                actual = await session.start(port)
            except CaptureFailed as exc:
                self.host_session = None
                self.host_running = False
                self.host_code = ""
                self.host_error = "Aucun écran capturable. Sur Linux, Visavis a besoin d'une session X11."
                await session.stop()
                raise ApiError(self.host_error) from exc
            except OSError as exc:
                self.host_session = None
                self.host_running = False
                self.host_code = ""
                await session.stop()
                if exc.errno == errno.EADDRINUSE:
                    self.host_error = f"Le port {port} est déjà pris sur cet ordinateur."
                else:
                    self.host_error = "Impossible d'ouvrir le port de partage."
                raise ApiError(self.host_error) from exc
            except Exception as exc:
                self.host_session = None
                self.host_running = False
                self.host_code = ""
                await session.stop()
                log.exception("démarrage du partage")
                self.host_error = "Le partage n'a pas pu démarrer."
                raise ApiError(self.host_error) from exc
            if self.host_session is not session:
                return
            self.host_port = actual
            self.host_running = True
        self.touch()

    def _new_code(self) -> str:
        from visavis.protocol import generate_code

        return generate_code()

    async def stop_host(self, *, clear_error: bool = True) -> None:
        async with self._op_lock:
            session = self.host_session
            self.host_session = None
            self.host_running = False
            self.host_code = ""
            if clear_error:
                self.host_error = ""
        if session is not None:
            await session.stop()
        self.touch()

    def answer(self, accept: bool) -> None:
        session = self.host_session
        future = session.decision if session is not None else None
        if future is None or future.done():
            raise ApiError("Aucune demande en attente.")
        future.set_result(bool(accept))

    async def connect_viewer(self, *, host: str, port: int, code: str, control: bool) -> None:
        normalized = normalize_code(code)
        if len(normalized) != 6:
            raise ApiError("Le code doit contenir 6 caractères.")
        async with self._op_lock:
            if self._viewer_task is not None and not self._viewer_task.done():
                raise ApiError("Une connexion est déjà en cours.")
            self.viewer_status = "connecting"
            self.viewer_error = ""
            self.viewer_peer = ""
            self.viewer_latency = None
            self.viewer_fps = 0.0
            self.viewer_jpeg = None
            self.viewer_seq = 0
            self._vframes = 0
            self._vf_t = time.monotonic()
            self.viewer_wants_control = bool(control)
            self.viewer_remote_control = True
            self.viewer_host = host
            self.viewer_port = port
            self._viewer_task = asyncio.create_task(self._run_viewer(host, port, normalized), name="visavis-viewer")
        self.touch()

    async def disconnect_viewer(self) -> None:
        async with self._op_lock:
            session = self.viewer_session
            task = self._viewer_task
            self.viewer_status = "idle"
            self.viewer_error = ""
            self.viewer_peer = ""
        if session is not None:
            await session.close()
        if task is not None and not task.done():
            try:
                await asyncio.wait_for(task, timeout=2)
            except asyncio.TimeoutError:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
            except asyncio.CancelledError:
                raise
            except Exception:
                log.debug("arrêt viewer", exc_info=True)
        self.touch()

    async def set_control(self, on: bool) -> None:
        self.viewer_wants_control = bool(on)
        session = self.viewer_session
        if not on and session is not None:
            session.send_input({"t": "release"})
        self.touch()

    def forward_input(self, event: object) -> None:
        session = self.viewer_session
        if session is None or not session.alive:
            return
        clean = sanitize_input(event)
        if clean is None:
            return
        if clean["t"] != "release" and not self.viewer_wants_control:
            return
        if clean["t"] != "release" and not session.remote_control:
            return
        session.send_input(clean)

    async def register(self, ws: web.WebSocketResponse) -> Client:
        client = Client(ws)
        self.clients[ws] = client
        self.mark_ws()
        client.task = asyncio.create_task(self._pump(client), name="visavis-pump")
        await client.send_text(json.dumps({"kind": "state", "state": self.snapshot()}, ensure_ascii=False))
        return client

    async def unregister(self, ws: web.WebSocketResponse) -> None:
        client = self.clients.pop(ws, None)
        if client is None:
            return
        if client.task is not None:
            client.task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await client.task
        self.last_ui = time.monotonic()

    async def on_ui_message(self, data: object) -> None:
        self.last_ui = time.monotonic()
        if not isinstance(data, dict):
            return
        kind = data.get("kind")
        if kind == "input":
            self.forward_input(data.get("event"))
        elif kind == "control":
            await self.set_control(bool(data.get("on")))

    def _on_host_event(self, event: dict) -> None:
        session = self.host_session
        if session is None:
            return
        kind = event.get("kind")
        if kind == "preview":
            jpeg = event.get("jpeg")
            if isinstance(jpeg, (bytes, bytearray)) and jpeg:
                self.host_jpeg = bytes(jpeg)
                self.host_seq += 1
            return
        if kind == "error":
            self.host_error = str(event.get("error") or "Le partage s'est arrêté.")
            asyncio.get_running_loop().create_task(self.stop_host(clear_error=False))
            self.touch()
            return
        if kind in {"refresh", "stats"}:
            self.touch()

    async def _run_viewer(self, host: str, port: int, code: str) -> None:
        def on_frame(jpeg: bytes) -> None:
            if self.viewer_session is not session:
                return
            self.viewer_jpeg = jpeg
            self.viewer_seq += 1
            self._vframes += 1

        def on_latency(ms: int) -> None:
            if self.viewer_session is not session:
                return
            self.viewer_latency = ms
            self.touch()

        def on_status(status: str) -> None:
            if self.viewer_session is not session:
                return
            self.viewer_status = status
            self.touch()

        session = ViewerSession(on_frame, on_latency, on_status)
        self.viewer_session = session
        try:
            await session.connect(host, port, code, self.hostname)
            self.viewer_status = "live"
            self.viewer_peer = session.peer
            self.viewer_remote_control = session.remote_control
            self.viewer_error = ""
            self._vf_t = time.monotonic()
            self.touch()
            await session.closed.wait()
        except Denied as exc:
            self.viewer_status = "denied"
            self.viewer_error = DENY_TEXT.get(exc.reason, "Connexion refusée.")
        except LinkError as exc:
            self.viewer_status = "error"
            self.viewer_error = LINK_TEXT.get(exc.reason, "Connexion impossible.")
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("viewer")
            self.viewer_status = "error"
            self.viewer_error = "La connexion s'est interrompue."
        finally:
            await session.close()
            if self.viewer_session is session:
                self.viewer_session = None
            if self.viewer_status == "live":
                self.viewer_status = "closed"
                self.viewer_error = "La session a été coupée."
            self.touch()

    def _roll_viewer_fps(self) -> bool:
        if self.viewer_status != "live":
            return False
        now = time.monotonic()
        elapsed = now - self._vf_t
        if elapsed < 0.5:
            return False
        self.viewer_fps = self._vframes / elapsed
        self._vframes = 0
        self._vf_t = now
        return True

    async def _broadcaster(self) -> None:
        while not self._shutdown:
            try:
                await asyncio.wait_for(self._dirty.wait(), timeout=0.5)
                dirty = True
            except asyncio.TimeoutError:
                dirty = False
            self._dirty.clear()
            rolled = self._roll_viewer_fps()
            if dirty or rolled:
                await self._broadcast()

    async def _broadcast(self) -> None:
        if not self.clients:
            return
        payload = json.dumps({"kind": "state", "state": self.snapshot()}, ensure_ascii=False)
        dead: list[web.WebSocketResponse] = []
        for ws, client in list(self.clients.items()):
            try:
                await client.send_text(payload)
            except Exception:
                dead.append(ws)
        for ws in dead:
            await self.unregister(ws)

    async def _pump(self, client: Client) -> None:
        last_host = -1
        last_viewer = -1
        try:
            while not client.ws.closed and not self._shutdown:
                sent = False
                if self.host_jpeg is not None and self.host_seq != last_host:
                    data = self.host_jpeg
                    seq = self.host_seq
                    await client.send_bytes(b"\x01" + data)
                    last_host = seq
                    sent = True
                if self.viewer_jpeg is not None and self.viewer_seq != last_viewer:
                    data = self.viewer_jpeg
                    seq = self.viewer_seq
                    await client.send_bytes(b"\x02" + data)
                    last_viewer = seq
                    sent = True
                await asyncio.sleep(0.02 if sent else 0.05)
        except asyncio.CancelledError:
            return
        except Exception:
            return

    async def _watchdog(self) -> None:
        while not self._shutdown:
            await asyncio.sleep(2)
            active = self.host_running or (self._viewer_task is not None and not self._viewer_task.done())
            if self.saw_ws and not self.clients and active and time.monotonic() - self.last_ui > UI_GRACE_SECONDS:
                log.info("fenêtre fermée, session coupée")
                await self.stop_host(clear_error=True)
                await self.disconnect_viewer()
