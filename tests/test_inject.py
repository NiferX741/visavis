import unittest

from pynput.keyboard import Key
from pynput.mouse import Button

from visavis.inject import Injector, sanitize_input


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


def injector():
    mouse = FakeMouse()
    keyboard = FakeKeyboard()
    tool = Injector(mouse=mouse, keyboard=keyboard, char_token=lambda char: ("char", char))
    tool.set_geometry(10, 20, 800, 600)
    return tool, mouse, keyboard


class InjectTest(unittest.TestCase):
    def test_sanitize_rejects_garbage(self):
        self.assertIsNone(sanitize_input({"t": "move", "x": "nope", "y": 0}))
        self.assertIsNone(sanitize_input({"t": "key", "a": "down", "key": "a\n", "code": "KeyA"}))
        self.assertEqual(sanitize_input({"t": "release"}), {"t": "release"})
        clean = sanitize_input({"t": "wheel", "x": 2, "y": -1, "dx": 9, "dy": "no"})
        self.assertEqual(clean["x"], 1)
        self.assertEqual(clean["y"], 0)
        self.assertEqual(clean["dx"], 3)
        self.assertEqual(clean["dy"], 0)

    def test_pointer_uses_full_monitor(self):
        tool, mouse, _keyboard = injector()
        tool.handle({"t": "move", "x": 1, "y": 1})
        self.assertEqual(mouse.position, (809, 619))
        tool.handle({"t": "down", "b": "left", "x": 0, "y": 0})
        tool.handle({"t": "down", "b": "left", "x": 0, "y": 0})
        self.assertEqual(mouse.events, [("press", Button.left)])
        tool.handle({"t": "up", "b": "left", "x": 0, "y": 0})
        self.assertEqual(mouse.events[-1], ("release", Button.left))

    def test_letter_suspends_shift(self):
        tool, _mouse, keyboard = injector()
        tool.handle({"t": "key", "a": "down", "key": "Shift", "code": "ShiftLeft", "ctrl": False, "alt": False, "meta": False, "shift": True})
        tool.handle({"t": "key", "a": "down", "key": "A", "code": "KeyA", "ctrl": False, "alt": False, "meta": False, "shift": True})
        self.assertEqual(
            keyboard.events,
            [
                ("press", Key.shift),
                ("release", Key.shift),
                ("press", ("char", "A")),
                ("release", ("char", "A")),
                ("press", Key.shift),
            ],
        )

    def test_shortcut_uses_character_not_physical_key(self):
        tool, _mouse, keyboard = injector()
        tool.handle({"t": "key", "a": "down", "key": "Control", "code": "ControlLeft", "ctrl": True, "alt": False, "meta": False, "shift": False})
        tool.handle({"t": "key", "a": "down", "key": "a", "code": "KeyQ", "ctrl": True, "alt": False, "meta": False, "shift": False})
        tool.handle({"t": "key", "a": "up", "key": "a", "code": "KeyQ", "ctrl": True, "alt": False, "meta": False, "shift": False})
        self.assertIn(("press", ("char", "a")), keyboard.events)
        self.assertIn(("release", ("char", "a")), keyboard.events)

    def test_release_all_drops_held_keys(self):
        tool, mouse, keyboard = injector()
        tool.handle({"t": "down", "b": "right", "x": 0.2, "y": 0.2})
        tool.handle({"t": "key", "a": "down", "key": "Shift", "code": "ShiftLeft", "ctrl": False, "alt": False, "meta": False, "shift": True})
        tool.release_all()
        self.assertIn(("release", Button.right), mouse.events)
        self.assertIn(("release", Key.shift), keyboard.events)
        tool.release_all()


if __name__ == "__main__":
    unittest.main()
