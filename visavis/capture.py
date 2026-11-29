"""Capture de l'écran principal, compressée en JPEG."""

from __future__ import annotations

import io
import sys
from dataclasses import dataclass

from PIL import Image, ImageGrab


class CaptureFailed(Exception):
    """L'écran n'est pas lisible."""


@dataclass(frozen=True)
class Profile:
    fps: int
    quality: int
    max_width: int


PROFILES: dict[str, Profile] = {
    "fluide": Profile(fps=8, quality=42, max_width=1280),
    "net": Profile(fps=14, quality=58, max_width=1600),
    "fin": Profile(fps=20, quality=72, max_width=1920),
}


@dataclass(frozen=True)
class Grab:
    jpeg: bytes
    left: int
    top: int
    width: int
    height: int


class RealCapture:
    """Capture de l'écran principal. Une instance reste dans un seul fil."""

    def __init__(self, profile: Profile) -> None:
        self.profile = profile
        self._mss = None
        self._monitor: dict | None = None
        self._use_pillow = False
        self._dead = False
        self._opened = False

    def grab(self) -> Grab:
        if self._dead:
            raise CaptureFailed("capture fermée")
        if not self._opened:
            self._open()
        if self._use_pillow:
            image = ImageGrab.grab()
            left, top = 0, 0
        else:
            assert self._mss is not None and self._monitor is not None
            raw = self._mss.grab(self._monitor)
            image = Image.frombytes("RGB", (raw.width, raw.height), raw.rgb)
            left = int(self._monitor["left"])
            top = int(self._monitor["top"])
        width, height = image.size
        if width > self.profile.max_width:
            scaled_h = max(1, round(height * (self.profile.max_width / width)))
            image = image.resize((self.profile.max_width, scaled_h), Image.Resampling.BILINEAR)
        buffer = io.BytesIO()
        image.save(buffer, format="JPEG", quality=self.profile.quality, optimize=False)
        return Grab(jpeg=buffer.getvalue(), left=left, top=top, width=width, height=height)

    def _open(self) -> None:
        mss_error: Exception | None = None
        try:
            import mss
        except ImportError as exc:
            mss_error = exc
            mss = None
        if mss is not None:
            backends: list[str | None]
            if sys.platform.startswith("linux"):
                # XShm échoue sur certains serveurs X ; Xlib reste utilisable.
                backends = ["xshmgetimage", "xgetimage", "xlib"]
            else:
                backends = [None]
            for backend in backends:
                handle = None
                try:
                    handle = mss.MSS() if backend is None else mss.MSS(backend=backend)
                    monitors = handle.monitors
                    if len(monitors) > 1:
                        monitor = monitors[1]
                    elif monitors:
                        monitor = monitors[0]
                    else:
                        raise CaptureFailed("aucun écran")
                    handle.grab(monitor)
                except Exception as exc:
                    mss_error = exc
                    if handle is not None:
                        try:
                            handle.close()
                        except Exception:
                            pass
                    continue
                self._mss = handle
                self._monitor = dict(monitor)
                self._opened = True
                return
        try:
            ImageGrab.grab()
        except Exception as exc:
            detail = mss_error or exc
            raise CaptureFailed("aucun écran") from detail
        self._use_pillow = True
        self._opened = True

    def close(self) -> None:
        self._dead = True
        handle = self._mss
        self._mss = None
        if handle is not None:
            try:
                handle.close()
            except Exception:
                pass
