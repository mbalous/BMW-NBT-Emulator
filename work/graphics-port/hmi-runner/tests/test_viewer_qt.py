import os
from pathlib import Path
import sys
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PySide6 import QtCore, QtGui, QtWidgets
except ImportError:
    try:
        from PyQt6 import QtCore, QtGui, QtWidgets
    except ImportError:
        QtCore = QtGui = QtWidgets = None

RUNNER = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(RUNNER), str(RUNNER.parent / "native-controls")]


@unittest.skipIf(QtCore is None, "Qt 6 Python bindings are not installed")
class ViewerQtTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(["test"])

    def test_ppm_decode_and_blank_frame_sampling(self):
        import viewer_qt
        payload = b"P6\n2 2\n255\n" + bytes([255, 0, 0, 0, 255, 0, 0, 0, 255, 255, 255, 255])
        image, width, height = viewer_qt.LiveViewer._image_from_ppm(payload)
        self.assertEqual((width, height), (2, 2))
        self.assertEqual(image.pixelColor(0, 0).getRgb()[:3], (255, 0, 0))
        self.assertEqual(image.pixelColor(1, 1).getRgb()[:3], (255, 255, 255))
        header_end = payload.index(b"255\n") + 4
        self.assertFalse(viewer_qt.LiveViewer._frame_has_content(payload, header_end))

    def test_keyboard_actions_are_mapped(self):
        import viewer_qt

        class Dummy:
            def __init__(self):
                self.seen = []

            def _controlled_action(self, *args):
                self.seen.append(args)
                return "break"

        cases = [
            (QtCore.Qt.Key.Key_Up, QtCore.Qt.KeyboardModifier.NoModifier, "up"),
            (QtCore.Qt.Key.Key_Up, QtCore.Qt.KeyboardModifier.ShiftModifier, "tilt_up"),
            (QtCore.Qt.Key.Key_Down, QtCore.Qt.KeyboardModifier.ShiftModifier, "tilt_down"),
            (QtCore.Qt.Key.Key_Return, QtCore.Qt.KeyboardModifier.NoModifier, "select"),
            (QtCore.Qt.Key.Key_Escape, QtCore.Qt.KeyboardModifier.NoModifier, "back"),
            (QtCore.Qt.Key.Key_M, QtCore.Qt.KeyboardModifier.NoModifier, "menu"),
            (QtCore.Qt.Key.Key_O, QtCore.Qt.KeyboardModifier.NoModifier, "option"),
            (QtCore.Qt.Key.Key_Left, QtCore.Qt.KeyboardModifier.NoModifier, "tilt_left"),
            (QtCore.Qt.Key.Key_F2, QtCore.Qt.KeyboardModifier.NoModifier, "radio"),
        ]
        for key, modifiers, expected in cases:
            dummy = Dummy()
            event = QtGui.QKeyEvent(QtCore.QEvent.Type.KeyPress, key, modifiers)
            self.assertTrue(viewer_qt.LiveViewer._handle_key(dummy, event, True))
            self.assertEqual(dummy.seen[-1][0], expected)
            self.assertTrue(dummy.seen[-1][1])
            self.assertEqual(dummy.seen[-1][2], "keyboard")


if __name__ == "__main__":
    unittest.main()
