import os
import unittest

from visavis.capture import PROFILES, RealCapture


class CaptureTest(unittest.TestCase):
    def test_primary_screen_is_a_jpeg(self):
        if not os.environ.get("DISPLAY") and not os.environ.get("WAYLAND_DISPLAY"):
            self.skipTest("pas de session graphique")
        capture = RealCapture(PROFILES["fluide"])
        try:
            grab = capture.grab()
        finally:
            capture.close()
        self.assertTrue(grab.jpeg.startswith(b"\xff\xd8"))
        self.assertGreater(grab.width, 0)
        self.assertGreater(grab.height, 0)


if __name__ == "__main__":
    unittest.main()
