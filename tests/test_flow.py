import asyncio
import io
import socket
import time
import unittest

import aiohttp
from aiohttp import web
from PIL import Image

from visavis.capture import Grab
from visavis.controller import Controller
from visavis.inject import Injector
from visavis.link import Denied, ViewerSession
from visavis.server import create_app


def tiny_jpeg(color=(223, 242, 90)):
    image = Image.new("RGB", (32, 18), color)
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", quality=70)
    return buffer.getvalue()


class FakeCapture:
    def __init__(self, jpeg):
        self.jpeg = jpeg
        self.calls = 0

    def grab(self):
        self.calls += 1
        return Grab(self.jpeg, 10, 20, 800, 600)

    def close(self):
        return None


class FakeMouse:
    def __init__(self):
        self.position = (0, 0)
        self.events = []

    def press(self, button):
        self.events.append(("press", button))

    def release(self, button):
        self.events.append(("release", button))

    def scroll(self, dx, dy):
        self.events.append(("scroll", dx, dy))


class FakeKeyboard:
    def __init__(self):
        self.events = []

    def press(self, key):
        self.events.append(("press", key))

    def release(self, key):
        self.events.append(("release", key))


def free_port():
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


async def start_site(controller):
    app = create_app(controller)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    controller.ui_port = port
    return runner, port


async def wait_until(predicate, timeout=3):
    end = time.monotonic() + timeout
    last = None
    while time.monotonic() < end:
        last = await predicate()
        if last:
            return last
        await asyncio.sleep(0.02)
    raise AssertionError(last)


class FlowTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.jpeg = tiny_jpeg()
        self.mouse = FakeMouse()
        self.keyboard = FakeKeyboard()
        self.injector = Injector(
            mouse=self.mouse,
            keyboard=self.keyboard,
            char_token=lambda char: ("char", char),
        )
        self.capture = FakeCapture(self.jpeg)
        self.controller = Controller(
            capture_factory=lambda _profile: self.capture,
            inject_factory=lambda: self.injector,
        )
        self.runner, self.port = await start_site(self.controller)
        self.http = aiohttp.ClientSession(headers={"X-Visavis": "1"})

    async def asyncTearDown(self):
        await self.http.close()
        await self.runner.cleanup()

    def url(self, path):
        return f"http://127.0.0.1:{self.port}{path}"

    async def post(self, path, body, headers=None):
        async with self.http.post(self.url(path), json=body, headers=headers) as response:
            data = await response.json()
            return response.status, data

    async def state(self):
        async with self.http.get(self.url("/api/state")) as response:
            data = await response.json()
            return data["state"]

    async def test_page_is_local_and_not_frameable(self):
        async with self.http.get(self.url("/")) as response:
            text = await response.text()
            self.assertEqual(response.status, 200)
            self.assertIn("Partager ce PC", text)
            self.assertEqual(response.headers["X-Frame-Options"], "DENY")
            self.assertIn("frame-ancestors 'none'", response.headers["Content-Security-Policy"])
        status, payload = await self.post("/api/host/stop", {}, headers={"X-Visavis": "", "Origin": "http://evil.test"})
        self.assertEqual(status, 403)
        self.assertIn("error", payload)
        status, _payload = await self.post("/api/host/stop", {}, headers={"X-Visavis": ""})
        self.assertEqual(status, 403)
        status, _payload = await self.post("/api/host/answer", {"accept": True})
        self.assertEqual(status, 400)

    async def test_bad_code_does_not_open_a_session(self):
        port = free_port()
        status, payload = await self.post("/api/host/start", {"port": port, "profile": "fluide", "control": True})
        self.assertEqual(status, 200, payload)
        code = payload["state"]["host"]["code"]
        session = ViewerSession(on_frame=lambda _frame: None, on_latency=lambda _ms: None, on_status=lambda _status: None)
        with self.assertRaises(Denied) as caught:
            await session.connect("127.0.0.1", port, "ZZZZZZ", "intrus")
        self.assertEqual(caught.exception.reason, "code")
        current = await self.state()
        self.assertEqual(current["host"]["status"], "listening")
        self.assertIsNone(current["host"]["pending"])
        self.assertTrue(codes_visible(code))

    async def test_refuse_and_busy(self):
        port = free_port()
        _status, payload = await self.post("/api/host/start", {"port": port, "profile": "fluide", "control": True})
        code = payload["state"]["host"]["code"]

        async def attempt():
            session = ViewerSession(lambda _f: None, lambda _ms: None, lambda _s: None)
            await session.connect("127.0.0.1", port, code, "poste-b")

        first = asyncio.create_task(attempt())
        await wait_until(lambda: self._status_is("pending"))
        second = ViewerSession(lambda _f: None, lambda _ms: None, lambda _s: None)
        with self.assertRaises(Denied) as caught:
            await second.connect("127.0.0.1", port, code, "poste-c")
        self.assertEqual(caught.exception.reason, "busy")
        status, _payload = await self.post("/api/host/answer", {"accept": False})
        self.assertEqual(status, 200)
        with self.assertRaises(Denied) as caught:
            await first
        self.assertEqual(caught.exception.reason, "refused")

    async def test_stream_and_input_then_stop(self):
        host_port = free_port()
        viewer = Controller(
            capture_factory=lambda _profile: FakeCapture(self.jpeg),
            inject_factory=lambda: Injector(mouse=FakeMouse(), keyboard=FakeKeyboard(), char_token=lambda char: ("char", char)),
        )
        viewer_runner, viewer_ui = await start_site(viewer)
        try:
            status, payload = await self.post("/api/host/start", {"port": host_port, "profile": "fluide", "control": True})
            self.assertEqual(status, 200, payload)
            code = payload["state"]["host"]["code"]
            messy = f"{code[:3].lower()} {code[3:]}"
            async with aiohttp.ClientSession(headers={"X-Visavis": "1"}) as http:
                async with http.post(
                    f"http://127.0.0.1:{viewer_ui}/api/viewer/connect",
                    json={"host": "127.0.0.1", "port": host_port, "code": messy, "control": True},
                ) as response:
                    self.assertEqual(response.status, 200)
                await wait_until(lambda: self._status_is("pending"))
                self.assertIn("127.0.0.1", (await self.state())["host"]["pending"]["ip"])
                async with http.post(self.url("/api/host/answer"), json={"accept": True}) as response:
                    self.assertEqual(response.status, 200)

                async def viewer_live():
                    async with http.get(f"http://127.0.0.1:{viewer_ui}/api/state") as response:
                        data = await response.json()
                    return data["state"] if data["state"]["viewer"]["status"] == "live" else None

                live = await wait_until(viewer_live)
                self.assertTrue(live["viewer"]["remote_control"])
                async with http.ws_connect(f"http://127.0.0.1:{viewer_ui}/ws") as socket:
                    frame = await first_binary(socket, 2)
                    self.assertTrue(frame[1:].startswith(self.jpeg[:2]))
                    await socket.send_json({"kind": "input", "event": {"t": "move", "x": 1, "y": 1}})

                    async def mouse_moved():
                        return self.mouse.position == (809, 619)

                    await wait_until(mouse_moved)
                async with http.get(f"http://127.0.0.1:{viewer_ui}/api/state") as response:
                    data = await response.json()
                deadline = time.monotonic() + 4
                while data["state"]["viewer"]["latency_ms"] is None and time.monotonic() < deadline:
                    await asyncio.sleep(0.1)
                    async with http.get(f"http://127.0.0.1:{viewer_ui}/api/state") as response:
                        data = await response.json()
                self.assertIsNotNone(data["state"]["viewer"]["latency_ms"])
                async with http.post(f"http://127.0.0.1:{viewer_ui}/api/viewer/disconnect", json={}) as response:
                    self.assertEqual(response.status, 200)
        finally:
            await viewer_runner.cleanup()
        await wait_until(lambda: self._status_is("listening"))

    async def test_readonly_host_drops_pointer(self):
        port = free_port()
        await self.post("/api/host/start", {"port": port, "profile": "fluide", "control": False})
        code = (await self.state())["host"]["code"]
        seen = asyncio.Event()

        def on_status(status):
            if status == "pending":
                seen.set()

        session = ViewerSession(lambda _frame: None, lambda _ms: None, on_status)
        task = asyncio.create_task(session.connect("127.0.0.1", port, code, "lecture"))
        await asyncio.wait_for(seen.wait(), timeout=3)
        await self.post("/api/host/answer", {"accept": True})
        await asyncio.wait_for(task, timeout=3)
        session.send_input({"t": "move", "x": 1, "y": 1})
        await asyncio.sleep(0.3)
        self.assertEqual(self.mouse.position, (0, 0))
        await session.close()

    async def _status_is(self, status):
        current = await self.state()
        return current if current["host"]["status"] == status else None


def codes_visible(code):
    return isinstance(code, str) and len(code) == 6


async def first_binary(socket, kind):
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        msg = await asyncio.wait_for(socket.receive(), timeout=3)
        if msg.type == aiohttp.WSMsgType.BINARY and msg.data[:1] == bytes((kind,)) and msg.data[1:3] == b"\xff\xd8":
            return msg.data
    raise AssertionError("aucune image")


if __name__ == "__main__":
    unittest.main()
