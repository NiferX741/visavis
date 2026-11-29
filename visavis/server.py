"""Interface locale. Le partage, lui, n'écoute que sur demande."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
import shutil
import signal
import subprocess
import sys
import webbrowser
from pathlib import Path

from aiohttp import web

from visavis.controller import ApiError, Controller

log = logging.getLogger("visavis")
WEB = Path(__file__).resolve().parent / "web"
CONTROLLER_KEY: web.AppKey = web.AppKey("controller", Controller)
LOOPBACK = {"127.0.0.1", "::1"}
HOST_RE = re.compile(r"[A-Za-z0-9._:\-\[\]]+")
CSP = (
    "default-src 'self'; "
    "img-src 'self' blob: data:; "
    "style-src 'self'; "
    "script-src 'self'; "
    "connect-src 'self'; "
    "frame-ancestors 'none'; "
    "base-uri 'none'; "
    "form-action 'self'"
)


def create_app(controller: Controller) -> web.Application:
    app = web.Application(client_max_size=65536)
    app[CONTROLLER_KEY] = controller
    app.on_response_prepare.append(_shield_headers)
    app.on_startup.append(_on_startup)
    app.on_cleanup.append(_on_cleanup)
    app.router.add_get("/", _page)
    app.router.add_get("/app.css", _css)
    app.router.add_get("/app.js", _js)
    app.router.add_get("/favicon.svg", _favicon)
    app.router.add_get("/api/state", _state)
    app.router.add_post("/api/host/start", _host_start)
    app.router.add_post("/api/host/stop", _host_stop)
    app.router.add_post("/api/host/answer", _host_answer)
    app.router.add_post("/api/viewer/connect", _viewer_connect)
    app.router.add_post("/api/viewer/disconnect", _viewer_disconnect)
    app.router.add_post("/api/viewer/control", _viewer_control)
    app.router.add_get("/ws", _ws)
    return app


async def _on_startup(app: web.Application) -> None:
    app[CONTROLLER_KEY].start_background()


async def _on_cleanup(app: web.Application) -> None:
    await app[CONTROLLER_KEY].shutdown()


async def _shield_headers(_request: web.Request, response: web.StreamResponse) -> None:
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Content-Security-Policy"] = CSP
    response.headers["Cache-Control"] = "no-store"
    response.headers["Cross-Origin-Opener-Policy"] = "same-origin"
    response.headers["Cross-Origin-Resource-Policy"] = "same-origin"


def _origin_ok(request: web.Request) -> bool:
    origin = request.headers.get("Origin")
    if origin is None:
        return True
    host = request.host
    port = request.url.port
    allowed = {f"http://{host}"}
    if port:
        allowed.add(f"http://127.0.0.1:{port}")
        allowed.add(f"http://localhost:{port}")
    return origin in allowed


def _guard(request: web.Request, *, mutating: bool) -> None:
    if request.remote not in LOOPBACK:
        raise ApiError("Interface locale uniquement.", 403)
    if not _origin_ok(request):
        raise ApiError("Origine refusée.", 403)
    if mutating and request.headers.get("X-Visavis") != "1":
        raise ApiError("Requête refusée.", 403)


async def _read_json(request: web.Request) -> dict:
    if "application/json" not in request.content_type:
        raise ApiError("Requête refusée.", 415)
    try:
        data = await request.json()
    except json.JSONDecodeError as exc:
        raise ApiError("Message illisible.") from exc
    if not isinstance(data, dict):
        raise ApiError("Message illisible.")
    return data


def _parse_port(value: object, default: int = 47520) -> int:
    if value is None or value == "":
        return default
    try:
        port = int(value)
    except (TypeError, ValueError) as exc:
        raise ApiError("Le port doit être un nombre.") from exc
    if not 1 <= port <= 65535:
        raise ApiError("Le port doit être entre 1 et 65535.")
    return port


def _parse_host(value: object) -> str:
    if not isinstance(value, str):
        raise ApiError("Indiquez l'adresse du PC.")
    host = value.strip()
    if not host or len(host) > 255 or not HOST_RE.fullmatch(host):
        raise ApiError("Adresse invalide.")
    return host


def _json_error(exc: ApiError) -> web.Response:
    return web.json_response({"error": exc.message}, status=exc.status)


async def _page(_request: web.Request) -> web.FileResponse:
    return web.FileResponse(WEB / "index.html")


async def _css(_request: web.Request) -> web.FileResponse:
    return web.FileResponse(WEB / "app.css")


async def _js(_request: web.Request) -> web.FileResponse:
    return web.FileResponse(WEB / "app.js")


async def _favicon(_request: web.Request) -> web.FileResponse:
    return web.FileResponse(WEB / "favicon.svg")


async def _state(request: web.Request) -> web.Response:
    try:
        _guard(request, mutating=False)
    except ApiError as exc:
        return _json_error(exc)
    return web.json_response({"state": request.app[CONTROLLER_KEY].snapshot()})


async def _host_start(request: web.Request) -> web.Response:
    controller: Controller = request.app[CONTROLLER_KEY]
    try:
        _guard(request, mutating=True)
        data = await _read_json(request)
        await controller.start_host(
            port=_parse_port(data.get("port"), 47520),
            profile=str(data.get("profile") or "net"),
            control=bool(data.get("control", True)),
        )
    except ApiError as exc:
        return _json_error(exc)
    return web.json_response({"state": controller.snapshot()})


async def _host_stop(request: web.Request) -> web.Response:
    controller: Controller = request.app[CONTROLLER_KEY]
    try:
        _guard(request, mutating=True)
        await _read_json(request)
        await controller.stop_host(clear_error=True)
    except ApiError as exc:
        return _json_error(exc)
    return web.json_response({"state": controller.snapshot()})


async def _host_answer(request: web.Request) -> web.Response:
    controller: Controller = request.app[CONTROLLER_KEY]
    try:
        _guard(request, mutating=True)
        data = await _read_json(request)
        controller.answer(bool(data.get("accept")))
    except ApiError as exc:
        return _json_error(exc)
    return web.json_response({"state": controller.snapshot()})


async def _viewer_connect(request: web.Request) -> web.Response:
    controller: Controller = request.app[CONTROLLER_KEY]
    try:
        _guard(request, mutating=True)
        data = await _read_json(request)
        await controller.connect_viewer(
            host=_parse_host(data.get("host")),
            port=_parse_port(data.get("port"), 47520),
            code=str(data.get("code") or ""),
            control=bool(data.get("control", False)),
        )
    except ApiError as exc:
        return _json_error(exc)
    return web.json_response({"state": controller.snapshot()})


async def _viewer_disconnect(request: web.Request) -> web.Response:
    controller: Controller = request.app[CONTROLLER_KEY]
    try:
        _guard(request, mutating=True)
        await _read_json(request)
        await controller.disconnect_viewer()
    except ApiError as exc:
        return _json_error(exc)
    return web.json_response({"state": controller.snapshot()})


async def _viewer_control(request: web.Request) -> web.Response:
    controller: Controller = request.app[CONTROLLER_KEY]
    try:
        _guard(request, mutating=True)
        data = await _read_json(request)
        await controller.set_control(bool(data.get("on")))
    except ApiError as exc:
        return _json_error(exc)
    return web.json_response({"state": controller.snapshot()})


async def _ws(request: web.Request) -> web.StreamResponse:
    try:
        _guard(request, mutating=False)
    except ApiError:
        raise web.HTTPForbidden(text="Interface locale uniquement.")
    ws = web.WebSocketResponse(heartbeat=20)
    await ws.prepare(request)
    controller: Controller = request.app[CONTROLLER_KEY]
    await controller.register(ws)
    try:
        async for msg in ws:
            if msg.type == web.WSMsgType.TEXT:
                try:
                    data = json.loads(msg.data)
                except json.JSONDecodeError:
                    continue
                await controller.on_ui_message(data)
            elif msg.type == web.WSMsgType.ERROR:
                break
    finally:
        await controller.unregister(ws)
    return ws


def open_app(url: str) -> None:
    if sys.platform == "darwin":
        with contextlib.suppress(OSError):
            subprocess.Popen(["open", url])
        return
    for name in (
        "google-chrome",
        "google-chrome-stable",
        "chromium",
        "chromium-browser",
        "msedge",
        "microsoft-edge",
    ):
        path = shutil.which(name)
        if not path:
            continue
        try:
            subprocess.Popen(
                [path, f"--app={url}", "--new-window"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return
        except OSError:
            continue
    webbrowser.open(url)


async def _serve(port: int, *, open_browser: bool) -> None:
    controller = Controller()
    app = create_app(controller)
    runner = web.AppRunner(app)
    await runner.setup()
    bound = None
    last_error: Exception | None = None
    for candidate in range(port, min(port + 20, 65536)):
        site = web.TCPSite(runner, "127.0.0.1", candidate)
        try:
            await site.start()
        except OSError as exc:
            last_error = exc
            continue
        bound = candidate
        break
    if bound is None:
        raise SystemExit(f"Impossible d'ouvrir l'interface ({last_error}).")
    controller.ui_port = bound
    url = f"http://127.0.0.1:{bound}"
    print(
        "Visavis est prêt.\n"
        f"Interface : {url}\n"
        "Le partage d'écran ne démarre que lorsque vous le lancez.",
        flush=True,
    )
    if open_browser:
        open_app(url)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(sig, stop.set)
    try:
        await stop.wait()
    finally:
        await controller.shutdown()
        await runner.cleanup()


def serve(port: int, *, open_browser: bool) -> None:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    try:
        asyncio.run(_serve(port, open_browser=open_browser))
    except KeyboardInterrupt:
        pass
