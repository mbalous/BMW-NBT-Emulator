# © 2026 davisod & JEtsKi
"""Show actual original-NBT renderer frames in a Wayland-native Qt window.

Qt 6 is used on Linux so the desktop window talks to the Wayland compositor
directly (and still works on X11 where Qt selects xcb). Windows keeps the Tk
viewer. The menu is rendered by the original HMI; keyboard navigation posts
original controller events to its native queue and waits for the adapter
readiness reply.
"""
import argparse
import hashlib
import json
import math
import os
import queue
import re
import signal
import socket
import sys
import threading
import time
import traceback
from datetime import datetime, timezone
from pathlib import Path

try:
    from PIL import Image
except ImportError:
    Image = None

try:
    from PySide6 import QtCore, QtGui, QtWidgets
    from PySide6.QtCore import Qt
except ImportError:  # pragma: no cover - PyQt6 is an alternative on Linux
    from PyQt6 import QtCore, QtGui, QtWidgets
    from PyQt6.QtCore import Qt

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
WORKSPACE = HERE.parents[2]
sys.path.insert(0, str(HERE.parent / "qemu"))
import runtime_platform as host

DEFAULT_IFS = WORKSPACE / "work/bridge-v2/ifs/walthread_keyboard_dma_v2_prio.ifs"
NATIVE_IFS = WORKSPACE / "work/bridge-v2/ifs/walthread_keyboard_dma_v2_native.ifs"
DEFAULT_RENDERER = host.renderer_path()
LEGACY_IFS = WORKSPACE / "work/graphics-port/guest/walthread_keyboard_dma_navigation_hmi_probe_app12_trace_quiet.ifs"
PREVIOUS_IFS = WORKSPACE / "work/graphics-port/guest/walthread_keyboard_batched_spin_navigation_hmi_probe_app12_trace_quiet.ifs"
SOFTWARE_IFS = WORKSPACE / "work/graphics-port/guest/walthread_keyboard_ready_navigation_hmi_probe.ifs"
NATIVE_CONTROLS = WORKSPACE / "work/graphics-port/native-controls"
FAST_RENDERER = WORKSPACE / "work/graphics-port/host/nbt-glhost-dma-fast.exe"
DEFAULT_PROFILE_FILES = (
    DEFAULT_IFS,
    WORKSPACE / "outputs/NBT_emulation_research/btld_00001275/Intel/fs/sda2/appimage.ifs",
    WORKSPACE / "work/graphics-port/host/shader-cache",
    DEFAULT_RENDERER,
    *([host.ANGLE / "libEGL.dll", host.ANGLE / "libGLESv2.dll"] if host.WINDOWS else []),
)
STARTUP_SCREEN = WORKSPACE / "work/startup-analysis"
TOOLS = WORKSPACE / "tools"
STARTUP_FRAME_MS = 40
VIEWER_ACTIONS = ("up", "down", "select", "back", "menu", "option", "tilt_left", "tilt_right",
                  "tilt_up", "tilt_down", "radio", "media", "nav", "tel")

KEY_ACTIONS = {
    Qt.Key.Key_Up: "up", Qt.Key.Key_Down: "down",
    Qt.Key.Key_Return: "select", Qt.Key.Key_Enter: "select",
    Qt.Key.Key_Escape: "back", Qt.Key.Key_Backspace: "back",
    Qt.Key.Key_M: "menu", Qt.Key.Key_O: "option",
    Qt.Key.Key_Left: "tilt_left", Qt.Key.Key_Right: "tilt_right",
    Qt.Key.Key_F1: "menu", Qt.Key.Key_F2: "radio", Qt.Key.Key_F3: "media",
    Qt.Key.Key_F4: "nav", Qt.Key.Key_F5: "tel",
}


def utc_now():
    return datetime.now(timezone.utc).isoformat()


class _TextValue:
    """Small StringVar-compatible label setter."""
    def __init__(self, label):
        self.label = label
        self.value = ""

    def set(self, text):
        self.value = text
        self.label.setText(text)

    def get(self):
        return self.value


class ImageView(QtWidgets.QLabel):
    def __init__(self, on_click):
        super().__init__()
        self._on_click = on_click
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setWordWrap(True)
        self.setStyleSheet("background-color: black; color: #b8b8b8;")
        self.setSizePolicy(QtWidgets.QSizePolicy.Policy.Expanding,
                           QtWidgets.QSizePolicy.Policy.Expanding)
        self.setMinimumSize(320, 180)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            point = event.position()
            self._on_click(point.x(), point.y())
        super().mousePressEvent(event)


class ViewerWindow(QtWidgets.QMainWindow):
    def __init__(self, live):
        super().__init__()
        self.live = live
        self._closing = False
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

    def keyPressEvent(self, event):
        if self.live._handle_key(event, True):
            return
        super().keyPressEvent(event)

    def keyReleaseEvent(self, event):
        if self.live._handle_key(event, False):
            return
        super().keyReleaseEvent(event)

    def eventFilter(self, watched, event):
        if event.type() == QtCore.QEvent.Type.Wheel and self.live is not None:
            if watched is self or self.isAncestorOf(watched):
                self.live._handle_wheel(event)
                return True
        return super().eventFilter(watched, event)

    def closeEvent(self, event):
        if self.live._closed:
            event.accept()
            return
        self.live.request_close("window_close")
        event.ignore()

    def focusOutEvent(self, event):
        if self.live is not None:
            self.live._controlled_focus_lost()
        super().focusOutEvent(event)


class LiveViewer:
    is_qt = True

    def __init__(self, smoke_seconds=None, software=False, previous=False, fast=False, legacy=False, native=False,
                 accelerator="auto"):
        self.root = None
        self.window = None
        self._closed = False
        self._start_hidden = False
        self.smoke_seconds = smoke_seconds
        self.software = software
        self.native_extensions = native
        self.active_extension = None
        self.extension_surface = None
        self.extension_photo = None
        self.extension_frame = None
        self.extension_loading = False
        self.extension_last_poll = 0
        import run_hmi
        self.accelerator, self.accelerator_reason = host.select_accelerator("tcg" if software else accelerator)
        print(self.accelerator_reason, flush=True)
        self.accelerator_requested = accelerator
        self.dma_transport = not software and not previous
        self.poll_ms = 16 if self.dma_transport else 33
        if native:
            self.source_ifs, self.renderer_path = NATIVE_IFS, DEFAULT_RENDERER
        elif software or previous:
            self.source_ifs, self.renderer_path = (SOFTWARE_IFS if software else PREVIOUS_IFS), None
        elif fast:
            self.source_ifs, self.renderer_path = LEGACY_IFS, FAST_RENDERER
        elif legacy:
            self.source_ifs, self.renderer_path = LEGACY_IFS, None
        else:
            self.source_ifs, self.renderer_path = DEFAULT_IFS, DEFAULT_RENDERER
        self.messages = queue.Queue()
        self.stop_event = threading.Event()
        self.worker = None
        self.worker_finished = False
        self.worker_result = None
        self.worker_error = None
        self.controller = None
        self.controller_configured = False
        self.controller_cleanup_completed = False
        self.control_buttons = []
        self.run_directory = None
        self.close_requested = False
        self.close_reason = None
        self.first_frame_time = None
        self.last_frame_stamp = None
        self.presentations_seen = False
        self.full_photo = None
        self.display_photo = None
        self.fast_photo = None
        self.last_payload = None
        self.frame_loads = 0
        self.started = time.monotonic()
        self.proof_directory = HERE / "viewer-runs" / f"viewer-{time.time_ns()}"
        self.proof_directory.mkdir(parents=True)
        self.proof = {
            "test": "ACTUAL_ORIGINAL_NBT_LIVE_VIEWER",
            "started_utc": utc_now(), "source_ifs": str(self.source_ifs),
            "accelerator": self.accelerator,
            "accelerator_reason": self.accelerator_reason,
            "frame_publication": "legacy_pixel_writes" if software else "cached_rgb_block",
            "renderer_transport": "bounded_guest_dma" if self.dma_transport else "legacy",
            "renderer": str(self.renderer_path) if self.renderer_path else "default",
            "frame_poll_ms": self.poll_ms,
            "button_hold_seconds": .020 if self.dma_transport else .075,
            "smoke_seconds_after_first_display": smoke_seconds,
            "native_input_enabled": True,
            "controller_configured_event_seen": False,
            "controller_event_counts": {},
            "actual_frame_displayed": False,
            "cleanup_completed": False,
            "events": [],
            "viewer_toolkit": "qt6",
        }
        self._build_window()
        self._start_startup_screen()
        self._event("window_created")
        self.worker = threading.Thread(target=self._run_vm, name="original-nbt-vm", daemon=False)
        self.worker.start()
        self._timer = QtCore.QTimer(self.window)
        self._timer.timeout.connect(self._poll)
        self._timer.start(self.poll_ms)
        app = QtWidgets.QApplication.instance()
        if app is not None:
            app.installEventFilter(self.window)

    def hide_window(self):
        self._start_hidden = True
        if self.window is not None:
            self.window.hide()

    def _build_window(self):
        app = QtWidgets.QApplication.instance()
        self.proof["display_platform"] = QtGui.QGuiApplication.platformName()
        screen = QtGui.QGuiApplication.primaryScreen()
        geometry = screen.size()
        screen_width, screen_height = geometry.width(), geometry.height()
        self.max_frame_width = max(320, min(1280, screen_width - 96))
        self.max_frame_height = max(180, min(480, screen_height - 220))
        self.proof["screen_dimensions"] = [screen_width, screen_height]
        self.window = ViewerWindow(self)
        self.window.setWindowTitle("BMW NBT — Live viewer")
        self.window.setStyleSheet("""
            QMainWindow, QWidget#central { background-color: #101010; }
            QLabel { color: #d0d0d0; }
            QPushButton { background-color: #242424; color: #e6e6e6; border: 1px solid #3a3a3a;
                          border-radius: 4px; padding: 4px 10px; }
            QPushButton:hover { background-color: #303030; }
            QPushButton:pressed { background-color: #444444; }
            QPushButton:disabled { color: #707070; background-color: #1a1a1a; }
        """)
        central = QtWidgets.QWidget(self.window)
        central.setObjectName("central")
        layout = QtWidgets.QVBoxLayout(central)
        layout.setContentsMargins(14, 10, 14, 10)
        layout.setSpacing(6)

        top = QtWidgets.QHBoxLayout()
        title = QtWidgets.QLabel("BMW NBT · Live original firmware display")
        title.setStyleSheet("color: #f0f0f0; font-size: 12pt;")
        top.addWidget(title)
        self.coding_note = QtWidgets.QLabel("")
        self.coding_note.setStyleSheet("color: #ffb020; font-size: 10pt; font-weight: bold;")
        top.addWidget(self.coding_note)
        top.addStretch(1)
        self.stop_button = QtWidgets.QPushButton("Stop")
        self.stop_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.stop_button.clicked.connect(self.request_stop)
        top.addWidget(self.stop_button)
        layout.addLayout(top)

        self.image_label = ImageView(self._image_clicked)
        self.image_label.setText("Starting QNX and the original interface…")
        self.image_label.setStyleSheet("background-color: black; color: #b8b8b8; font-size: 11pt;")
        layout.addWidget(self.image_label, 1)

        controls = QtWidgets.QHBoxLayout()
        for label, action in (("↑", "up"), ("↓", "down"), ("OK", "select"),
                              ("Back", "back"), ("Menu", "menu")):
            controls.addWidget(self._control_button(label, action, 74))
        self.controller_label = QtWidgets.QLabel("")
        self.controller_label.setStyleSheet("color: #b8b8b8; font-size: 9pt;")
        self.controller_note = _TextValue(self.controller_label)
        self.controller_note.set("Waiting for the keyboard adapter…")
        controls.addWidget(self.controller_label)
        controls.addStretch(1)
        layout.addLayout(controls)

        extra = QtWidgets.QHBoxLayout()
        for label, action in (("◀", "tilt_left"), ("▶", "tilt_right"), ("▲", "tilt_up"),
                              ("▼", "tilt_down"), ("OPTION", "option"), ("RADIO", "radio"),
                              ("MEDIA", "media"), ("NAV", "nav"), ("TEL", "tel")):
            extra.addWidget(self._control_button(label, action, 60))
        extra.addStretch(1)
        layout.addLayout(extra)

        self.status_label = QtWidgets.QLabel("")
        self.status_label.setStyleSheet("color: #d0d0d0; font-size: 9pt;")
        self.status = _TextValue(self.status_label)
        self.status.set("Starting… Waiting for the first rendered frame.")
        layout.addWidget(self.status_label)
        help_label = QtWidgets.QLabel(
            "↑ / ↓ or mouse wheel · Enter = OK · Esc/Backspace = Back · M = Menu · "
            "← / → = tilt (Shift+↑/↓ up/down) · O = Option · "
            "F1 Menu · F2 Radio · F3 Media · F4 Nav · F5 Tel")
        help_label.setStyleSheet("color: #999999; font-size: 9pt;")
        help_label.setWordWrap(True)
        layout.addWidget(help_label)

        self.window.setCentralWidget(central)
        self.window.resize(self.max_frame_width + 28, self.max_frame_height + 172)
        self.window.setMinimumSize(min(640, screen_width - 40), min(320, screen_height - 60))
        self.root = self.window
        self.window.setFocus()

    def _control_button(self, label, action, width):
        button = QtWidgets.QPushButton(label)
        button.action_name = action
        button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        button.setMinimumWidth(width)
        button.setEnabled(False)
        button.pressed.connect(lambda a=action: self._controlled_action(a, True, "button"))
        button.released.connect(lambda a=action: self._controlled_action(a, False, "button"))
        self.control_buttons.append(button)
        return button

    def _controlled_action(self, name, pressed, source, repeat=False):
        if pressed and not repeat:
            return self._send_action(name, source)
        return None

    def _controlled_focus_lost(self):
        pass

    def _handle_key(self, event, pressed):
        key = event.key()
        modifiers = event.modifiers()
        name = KEY_ACTIONS.get(key)
        if key in (Qt.Key.Key_Up, Qt.Key.Key_Down) and (modifiers & Qt.KeyboardModifier.ShiftModifier):
            name = "tilt_up" if key == Qt.Key.Key_Up else "tilt_down"
        if not name:
            return False
        self._controlled_action(name, pressed, "keyboard", event.isAutoRepeat())
        return True

    def _handle_wheel(self, event):
        delta = event.angleDelta().y()
        if delta:
            self._send_action("up" if delta > 0 else "down", "mouse_wheel")
        event.accept()

    def _event(self, name, **details):
        self.proof["events"].append({"event": name, "elapsed_seconds": time.monotonic() - self.started,
                                    **details})

    def _run_vm(self):
        result = None
        error_message = None
        attempt_stop = None
        try:
            if self.stop_event.is_set():
                result = {"stop_reason": "cancelled_before_launch"}
                return
            import run_hmi
            sys.path.insert(0, str(NATIVE_CONTROLS))
            from session import NativeInputSession
            def ready(info):
                self.messages.put(("ready", info))
                if not self.stop_event.is_set():
                    self.controller = NativeInputSession(
                        info, attempt_stop,
                        shutdown_event=self.stop_event,
                        on_event=lambda event: self.messages.put(("controller", event)),
                        rotary_version=1,
                        native_extension=self.native_extensions,
                        button_hold_seconds=.020 if self.dma_transport else .075,
                        button_release_gap_seconds=0 if self.dma_transport else .075)
                    self.controller.start()
            source_ifs = self._coded_ifs()
            if self.stop_event.is_set():
                result = {"stop_reason": "cancelled_before_launch"}
                return
            for attempt in range(2):
                attempt_stop = threading.Event()
                try:
                    result = run_hmi.run(
                        source_ifs, seconds=3600, transport="virtio", input_port=0,
                        virtio_port=1, input_virtio=True, keyboard_hal=True,
                        synchronize_clock=False, instruction_counting=False,
                        stop_event=self.stop_event,
                        on_ready=ready, idle_sleep=True,
                        capture_protocol=False, retain_boot_image=False,
                        accelerator=self.accelerator,
                        direct_renderer=not self.software,
                        block_publication=not self.software,
                        dma_transport=self.dma_transport,
                        renderer_path=self.renderer_path,
                        startup_timeout=120 if self.accelerator != "tcg" else None)
                finally:
                    attempt_stop.set()
                    if self.controller is not None:
                        self.controller.join(timeout=5)
                if attempt == 0 and host.retry_with_tcg(
                        self.accelerator_requested, self.accelerator, result, self.stop_event.is_set()):
                    if self.controller is not None and self.controller.thread.is_alive():
                        raise RuntimeError("Cannot retry while the previous input session is still running")
                    reason = (result.get('collector_error') or result['stop_reason'])
                    self.messages.put(("accelerator_fallback", f"{self.accelerator} startup failed: {reason}; retrying with TCG"))
                    self.accelerator = "tcg"
                    self.controller = None
                    continue
                break
        except BaseException as error:
            detail = traceback.format_exc()
            (self.proof_directory / "worker-error.txt").write_text(detail, encoding="utf-8")
            error_message = {"error": repr(error), "traceback": detail}
        finally:
            self.stop_event.set()
            if attempt_stop is not None:
                attempt_stop.set()
            try:
                if self.controller is not None:
                    self.controller.join(timeout=5)
                    self.controller_cleanup_completed = not self.controller.thread.is_alive()
                else:
                    self.controller_cleanup_completed = True
            except Exception as cleanup_error:
                self.controller_cleanup_completed = False
                if error_message is None:
                    error_message = {"error": "Controller cleanup: " + repr(cleanup_error)}
            if error_message:
                self.messages.put(("error", error_message))
            elif result is not None:
                self.messages.put(("done", result))

    def _coded_ifs(self):
        try:
            sys.path.insert(0, str(TOOLS))
            from apply_coding import coded_ifs
            image, status = coded_ifs(self.source_ifs,
                                      on_rebuild=lambda: self.messages.put(("coding", "rebuilding")))
        except Exception as error:
            (self.proof_directory / "coding-error.txt").write_text(traceback.format_exc(), encoding="utf-8")
            self.messages.put(("coding_error", f"{type(error).__name__}: {error}"))
            return self.source_ifs
        self.proof["coded_ifs"] = str(image)
        self.messages.put(("coding", status))
        return image

    def _set_coding(self, color, text):
        self.coding_note.setStyleSheet(f"color: {color}; font-size: 10pt; font-weight: bold;")
        self.coding_note.setText(text)

    def _clear_coding(self):
        if self.window is not None and not self._closed:
            self.coding_note.setText("")

    def _show_coding(self, status):
        self.proof["coding_status"] = status
        self._event("coding_" + status)
        if status == "rebuilding":
            self._set_coding("#ffb020", "⚠ CAFD changed – rebuilding the firmware image with the new coding. "
                                         "This start takes longer.")
            self.status.set("CAFD changed: applying the new coding to the firmware image…")
        elif status == "rebuilt":
            self._set_coding("#7fd07f", "CAFD changed – new coding applied.")
            QtCore.QTimer.singleShot(15000, self._clear_coding)
        elif status == "cached":
            self._set_coding("#7fd07f", "Modified CAFD coding active.")
            QtCore.QTimer.singleShot(8000, self._clear_coding)

    def _set_image(self, pixmap=None, text=""):
        if pixmap is None or pixmap.isNull():
            self.image_label.clear()
        else:
            self.image_label.setPixmap(pixmap)
        self.image_label.setText(text)

    def _start_startup_screen(self):
        self.startup_active = False
        self.startup_frames = []
        self.startup_splash = None
        try:
            sys.path.insert(0, str(STARTUP_SCREEN))
            from startup_screen import startup_screen, prepare_frames
            choice = startup_screen(1280, 480)
        except Exception as error:
            choice = {"error": repr(error)}
        self.proof["startup_screen"] = {k: v for k, v in choice.items() if k != "frames"}
        self.proof["startup_screen"]["animation_frames"] = len(choice.get("frames", []))
        if choice.get("error") and not choice.get("type"):
            return
        self.startup_active = True
        if choice["type"] == "black":
            self._set_image(None, "")
            return
        if choice["type"] == "animation":
            self.startup_frames = choice.get("frames", [])
            if not self.startup_frames and choice.get("animation_source"):
                threading.Thread(target=prepare_frames, args=(choice,), name="eva-frames",
                                 daemon=True).start()
                self._event("startup_animation_decoding_started", source=choice["animation_source"])
        try:
            self.startup_splash = self._startup_photo(choice["splash"]) if choice.get("splash") else None
        except Exception as error:
            self.proof["startup_screen"]["load_error"] = str(error)
            return
        self._event("startup_screen_shown", type=choice["type"], emblem=choice.get("emblem"),
                    animation_frames=len(self.startup_frames))
        self._play_startup_frame(0)

    def _startup_photo(self, path):
        photo = QtGui.QPixmap(str(path))
        if photo.isNull():
            raise OSError("Cannot load startup image: %s" % path)
        if photo.width() < 1280 and photo.height() * 1280 == 480 * photo.width():
            photo = photo.scaled(1280, 480, Qt.AspectRatioMode.IgnoreAspectRatio,
                                 Qt.TransformationMode.FastTransformation)
        divisor = max(1, math.ceil(photo.width() / self.max_frame_width),
                      math.ceil(photo.height() / self.max_frame_height))
        if divisor > 1:
            photo = photo.scaled(max(1, photo.width() // divisor), max(1, photo.height() // divisor),
                                 Qt.AspectRatioMode.IgnoreAspectRatio,
                                 Qt.TransformationMode.FastTransformation)
        return photo

    def _play_startup_frame(self, index):
        if not self.startup_active or self._closed:
            return
        if index < len(self.startup_frames):
            started = time.monotonic()
            try:
                self.startup_photo = self._startup_photo(self.startup_frames[index])
            except Exception:
                self.startup_frames = []
                return self._play_startup_frame(0)
            self._set_image(self.startup_photo, "")
            spent = int((time.monotonic() - started) * 1000)
            QtCore.QTimer.singleShot(max(1, STARTUP_FRAME_MS - spent),
                                     lambda i=index + 1: self._play_startup_frame(i))
        elif self.startup_splash is not None:
            self._set_image(self.startup_splash, "")
            self._event("startup_animation_finished", frames=len(self.startup_frames))

    @staticmethod
    def _frame_has_content(payload, offset):
        sample = payload[offset::4099]
        return bool(sample) and max(sample) - min(sample) > 24

    def _set_controls_enabled(self, enabled):
        enabled = bool(enabled and not self.stop_event.is_set() and not self.worker_finished)
        for button in self.control_buttons:
            button.setEnabled(enabled)

    def _send_action(self, name, source="keyboard"):
        if self.active_extension:
            if name in ('back', 'menu'):
                self._close_extension()
                if name == 'back':
                    return 'break'
            elif name == 'option' and self.active_extension == 'navigation':
                self._navigation_destination()
                return 'break'
            elif self.extension_surface:
                surface = self.extension_surface
                kind = self.active_extension
                def dispatch():
                    try:
                        if kind == 'carplay':
                            surface.action('carplay', name)
                        else:
                            surface.action(name)
                    except Exception as error:
                        self.messages.put(('extension_error', str(error)))
                threading.Thread(target=dispatch, daemon=True).start()
                return 'break'
        if (name not in VIEWER_ACTIONS or
                not self.controller_configured or self.stop_event.is_set() or self.worker_finished or
                self.controller is None or not self.controller.ready):
            return "break"
        self.controller.action(name)
        self._event("native_action_requested", action=name, source=source)
        return "break"

    def _image_clicked(self, x, y):
        surface, photo = self.extension_surface, self.extension_photo
        if self.active_extension not in ('android_auto', 'carplay') or not surface or photo is None:
            return
        left = max(0, (self.image_label.width() - photo.width()) // 2)
        top = max(0, (self.image_label.height() - photo.height()) // 2)
        px = int(x) - left
        py = int(y) - top
        if not (0 <= px < photo.width() and 0 <= py < photo.height()):
            return
        scale = getattr(self, 'extension_scale', 1)
        def dispatch():
            try:
                surface.tap(px * scale, py * scale)
            except Exception as error:
                self.messages.put(('extension_error', str(error)))
        threading.Thread(target=dispatch, daemon=True).start()

    def _handle_controller_event(self, event):
        kind = event.get("kind", "unknown")
        counts = self.proof["controller_event_counts"]
        counts[kind] = counts.get(kind, 0) + 1
        if kind == 'native_device_selected':
            self._activate_extension(event['source'])
            return
        if kind == 'extension_action':
            self._send_action(event['action'], 'native_controller')
            return
        if kind == "controller_configured":
            self.controller_configured = True
            self.proof["controller_configured_event_seen"] = True
            self.proof["native_controller_handle"] = event.get("handle")
            self.proof["native_input_backend"] = event.get("backend")
            self._set_controls_enabled(True)
            self.controller_note.set("Keyboard connected · arrows, Enter, Esc, M")
            self._event("native_controller_configured", handle=event.get("handle"),
                        backend=event.get("backend"))
            self._write_verification()
        elif kind in ("controller_disconnected", "transport_closed", "input_session_closed"):
            self.controller_configured = False
            self._set_controls_enabled(False)
            self.controller_note.set("Keyboard stopped" if self.stop_event.is_set() else "Keyboard connection closed.")
            self._event(kind, error=event.get("error"))

    def _poll_messages(self):
        while True:
            try:
                kind, data = self.messages.get_nowait()
            except queue.Empty:
                return
            if kind == "ready":
                self.run_directory = Path(data["run_directory"])
                self.proof["run_directory"] = str(self.run_directory)
                self.proof["input_port"] = data.get("input_port")
                self._event("run_ready", run_directory=str(self.run_directory))
                if not self.stop_event.is_set():
                    self.status.set("QNX is starting… Waiting for the first frame.")
            elif kind == "controller":
                self._handle_controller_event(data)
            elif kind == "coding":
                self._show_coding(data)
            elif kind == "accelerator_fallback":
                self.status.set(data)
                self.controller_note.set(data)
                self.controller_configured = False
                self._set_controls_enabled(False)
                self.first_frame_time = None
                self.last_frame_stamp = None
                self.proof['accelerator'] = 'tcg'
                self.proof['accelerator_reason'] = data
                self._event('accelerator_fallback', reason=data)
                print(data, flush=True)
            elif kind == "coding_error":
                self.proof["coding_error"] = data
                self._event("coding_error", error=data)
                self._set_coding("#ff6060", "⚠ CAFD coding not applied (built-in coding used): " + data)
            elif kind == "done":
                self.worker_result = data
                self.worker_finished = True
                self.proof["cleanup_completed"] = True
                self._event("vm_finished", stop_reason=data.get("stop_reason"))
                self.stop_button.setEnabled(False)
                self._set_controls_enabled(False)
                hmi = data.get("hmi", {})
                if hmi.get("crash_signal"):
                    self.status.set(f"HMI stopped: {hmi['crash_signal']} at {hmi.get('crash_ip')}. Logs have been saved.")
                elif data.get("infrastructure_fault"):
                    self.status.set("Emulator failed: " + str(data.get("collector_error") or data.get("stop_reason")))
                elif not self.close_requested:
                    self.status.set("Emulator stopped. The last frame remains displayed.")
                self._write_verification()
            elif kind == "error":
                self.worker_error = data["error"]
                self.worker_finished = True
                self.proof["cleanup_completed"] = True
                self.stop_button.setEnabled(False)
                self._set_controls_enabled(False)
                self.status.set("Startup failed. Details: " + str(self.proof_directory / "worker-error.txt"))
                self._event("worker_error", error=data["error"])
                self._write_verification()
            elif kind == 'extension_ready':
                if self.active_extension == data[0]:
                    self.extension_surface = data[1]
                    self.status.set(data[0].replace('_', ' ').title() + ' · Back returns to iDrive')
                else:
                    threading.Thread(target=data[1].close, daemon=True).start()
            elif kind == 'extension_error':
                self.status.set(str(data))
                self._event('extension_error', detail=str(data))
            elif kind == 'extension_exit':
                if self.active_extension == data[0] and self.extension_surface is data[1]:
                    self._close_extension()
                    self._event('native_extension_exited_from_phone', source=data[0])
            elif kind == 'extension_status':
                if self.active_extension == data[0] and not self.extension_surface:
                    self._set_image(None, data[1])
                    self.status.set(data[1])

    def _activate_extension(self, kind):
        if kind not in ('android_auto', 'carplay', 'navigation', 'bluetooth'):
            return
        if not host.WINDOWS and kind != 'navigation':
            self.status.set(kind.replace('_', ' ').title() + ' is not supported on Linux.')
            self._event('unsupported_extension', source=kind)
            return
        self._close_extension()
        self.active_extension = kind
        self._publish_extension_state(False)
        self._set_image(None, 'Starting ' + kind.replace('_', ' ').title() + '…')
        self._event('native_extension_selected', source=kind)
        def start():
            try:
                if kind == 'carplay':
                    from carplay_receiver import CarPlayReceiver
                    surface = CarPlayReceiver(report=lambda text: self.messages.put(('extension_status', (kind, text))))
                    try:
                        surface.start()
                    except BaseException:
                        surface.close()
                        raise
                elif kind == 'navigation':
                    from navigation_surface import NavigationSurface
                    surface = NavigationSurface()
                elif kind == 'bluetooth':
                    from bluetooth_surface import BluetoothSurface
                    surface = BluetoothSurface()
                else:
                    from android_surface import AndroidSurface
                    surface = AndroidSurface()
                    surface.start()
                self.messages.put(('extension_ready', (kind, surface)))
            except Exception as error:
                self.messages.put(('extension_error', str(error)))
        threading.Thread(target=start, daemon=True).start()

    def _close_extension(self):
        surface = self.extension_surface
        self.active_extension = None
        self._publish_extension_state(False)
        self.extension_surface = None
        self.extension_frame = None
        self.extension_photo = None
        self.display_photo = None
        self.last_frame_stamp = None
        self._extension_digest = None
        if surface:
            threading.Thread(target=surface.close, daemon=True).start()

    def _publish_extension_state(self, ready):
        if self.run_directory:
            try:
                path = self.run_directory / 'extension-state.json'
                temporary = path.with_suffix('.tmp')
                temporary.write_text(json.dumps({'active': self.active_extension, 'ready': ready}), encoding='utf-8')
                temporary.replace(path)
            except OSError:
                pass

    def _navigation_destination(self):
        value, ok = QtWidgets.QInputDialog.getText(
            self.window, 'Navigation destination',
            'Destination latitude, longitude (example: 44.4377, 26.0974)')
        if ok and value and self.extension_surface:
            try:
                latitude, longitude = map(float, value.split(','))
                self.extension_surface.configure(destination=(latitude, longitude))
            except ValueError as error:
                self.status.set('Invalid destination: ' + str(error))

    @staticmethod
    def _image_from_ppm(payload):
        header = re.match(rb"P6\s+(\d+)\s+(\d+)\s+255[ \t]*\r?\n", payload[:128])
        if not header:
            return None, None, None
        width, height = map(int, header.groups())
        if len(payload) != header.end() + width * height * 3:
            return None, None, None
        data = payload[header.end():]
        image = QtGui.QImage(data, width, height, width * 3,
                             QtGui.QImage.Format.Format_RGB888).copy()
        if image.isNull():
            return None, None, None
        return image, width, height

    def _load_extension_frame(self):
        if not self.active_extension or not self.extension_surface:
            return
        frame = self.extension_frame
        if frame and frame[0] == self.active_extension:
            digest = hashlib.sha256(frame[1]).hexdigest()
            if digest != getattr(self, '_extension_digest', None):
                self._extension_digest = digest
                image, width, height = self._image_from_ppm(frame[1])
                if image is not None:
                    divisor = max(1, math.ceil(width / self.max_frame_width),
                                  math.ceil(height / self.max_frame_height))
                    photo = QtGui.QPixmap.fromImage(image)
                    if divisor > 1:
                        photo = photo.scaled(max(1, width // divisor), max(1, height // divisor),
                                             Qt.AspectRatioMode.IgnoreAspectRatio,
                                             Qt.TransformationMode.FastTransformation)
                    self.extension_photo = photo
                    self.extension_scale = divisor
                    self._set_image(photo, '')
                    if self.run_directory:
                        try:
                            frame_path = self.run_directory / 'extension-frame.ppm'
                            temporary = frame_path.with_suffix('.tmp')
                            temporary.write_bytes(frame[1])
                            temporary.replace(frame_path)
                            self._publish_extension_state(True)
                        except OSError:
                            pass
                    self.proof['native_extension_displayed'] = self.active_extension
                    if self.proof.get('native_extension_first_frame') != self.active_extension:
                        (self.proof_directory / (self.active_extension + '-first-frame.ppm')).write_bytes(frame[1])
                        self.proof['native_extension_first_frame'] = self.active_extension
                        self._event('native_extension_frame_displayed', source=self.active_extension)
                        self._write_verification()
        if self.extension_loading or time.monotonic() - self.extension_last_poll < .07:
            return
        self.extension_loading = True
        self.extension_last_poll = time.monotonic()
        kind, surface = self.active_extension, self.extension_surface
        def fetch():
            try:
                if kind == 'carplay':
                    encoded = surface.frame('carplay')
                    if Image is not None:
                        import io
                        output = io.BytesIO()
                        with Image.open(io.BytesIO(encoded)) as image:
                            image.convert('RGB').save(output, format='PPM')
                        payload = output.getvalue()
                    else:
                        payload = encoded
                else:
                    if kind == 'navigation':
                        now = time.monotonic()
                        elapsed = min(1, now - getattr(self, '_navigation_tick', now))
                        self._navigation_tick = now
                        try:
                            telemetry_path = HERE / 'vehicle-state.json'
                            telemetry = json.loads(telemetry_path.read_text(encoding='utf-8'))
                            speed = telemetry.get('speed_kph', 0) if time.time() - telemetry_path.stat().st_mtime < 3 else 0
                            surface.advance(elapsed, float(speed))
                        except (OSError, ValueError, TypeError):
                            pass
                    payload = surface.frame()
                if payload and self.active_extension == kind and self.extension_surface is surface:
                    self.extension_frame = kind, payload
                if getattr(surface, 'exited', lambda: False)():
                    self.messages.put(('extension_exit', (kind, surface)))
            except Exception as error:
                self.messages.put(('extension_error', str(error)))
            finally:
                self.extension_loading = False
        threading.Thread(target=fetch, daemon=True).start()

    def _load_actual_frame(self):
        if self.active_extension:
            return
        if self.run_directory is None:
            return
        if not self.presentations_seen:
            log = self.run_directory / "relay/renderer-stderr.log"
            try:
                text = log.read_text(encoding="utf-8", errors="replace")
            except OSError:
                return
            if not re.search(r"glhost:\s+[1-9]\d*\s+frames swapped", text):
                return
            self.presentations_seen = True
            self.proof["renderer_presentation_seen_before_first_display"] = True
            self._event("renderer_presentation_observed")
        path = self.run_directory / "frame.ppm"
        try:
            info = path.stat()
            stamp = (info.st_mtime_ns, info.st_size)
            if stamp == self.last_frame_stamp:
                return
            payload = path.read_bytes()
            header = re.match(rb"P6\s+(\d+)\s+(\d+)\s+255[ \t]*\r?\n", payload[:128])
            if not header:
                return
            width, height = map(int, header.groups())
            if len(payload) != header.end() + width * height * 3:
                return
            if self.startup_active:
                if not self._frame_has_content(payload, header.end()):
                    self.last_frame_stamp = stamp
                    return
                self.startup_active = False
                self._event("startup_screen_replaced_by_hmi")
            divisor = max(1, math.ceil(width / self.max_frame_width),
                          math.ceil(height / self.max_frame_height))
            image, _, _ = self._image_from_ppm(payload)
            if image is None:
                return
            photo = QtGui.QPixmap.fromImage(image)
            if divisor > 1:
                photo = photo.scaled(max(1, width // divisor), max(1, height // divisor),
                                     Qt.AspectRatioMode.IgnoreAspectRatio,
                                     Qt.TransformationMode.FastTransformation)
            self.full_photo = photo
            self.display_photo = photo
            self._set_image(photo, "")
            self.image_label.repaint()
            self.last_frame_stamp = stamp
            self.frame_loads += 1
            self.last_payload = payload
            self.proof["last_frame_dimensions"] = [width, height]
            self.proof["last_display_dimensions"] = [photo.width(), photo.height()]
            self.proof["last_subsample_divisor"] = divisor
            self.proof["last_display_widget_mapped"] = bool(self.image_label.isVisible())
            if self.first_frame_time is None:
                self.first_frame_time = time.monotonic()
                first_path = self.proof_directory / "first-displayed-frame.ppm"
                first_path.write_bytes(payload)
                self.proof.update(actual_frame_displayed=True,
                                  first_frame_path=str(first_path),
                                  first_frame_source_sha256=hashlib.sha256(payload).hexdigest(),
                                  first_frame_dimensions=[width, height])
                self._event("actual_frame_displayed", dimensions=[width, height],
                            display_dimensions=[photo.width(), photo.height()])
                self._write_verification()
            if not self.stop_event.is_set() and not self.worker_finished:
                self.status.set(f"Live · original frame {width} × {height} · Stop or close the window to stop.")
        except (OSError, ValueError, RuntimeError):
            return

    def request_stop(self):
        if self.stop_event.is_set():
            return
        self.stop_event.set()
        self._close_extension()
        self.stop_button.setEnabled(False)
        self._set_controls_enabled(False)
        self.controller_note.set("Closing the keyboard connection…")
        self.status.set("Stopping the emulator and its processes…")
        self._event("stop_requested")

    def request_close(self, reason):
        if self.close_requested:
            return
        self.close_requested = True
        self.close_reason = reason
        self._event("close_requested", reason=reason)
        self.request_stop()

    def _write_verification(self):
        if self.last_payload is not None:
            self.proof["last_display_source_sha256"] = hashlib.sha256(self.last_payload).hexdigest()
        self.proof.update(updated_utc=utc_now(), frame_loads=self.frame_loads,
                          worker_finished=self.worker_finished,
                          worker_error=self.worker_error,
                          controller_cleanup_completed=self.controller_cleanup_completed,
                          stop_requested=self.stop_event.is_set(),
                          close_requested=self.close_requested,
                          close_reason=self.close_reason)
        if self.worker_result is not None:
            self.proof["hmi"] = self.worker_result.get("hmi")
            self.proof["runner_stop_reason"] = self.worker_result.get("stop_reason")
            self.proof["renderer_presentations"] = self.worker_result.get("graphics", {}).get("host_reported_presentations")
            self.proof["source_ifs_sha256"] = self.worker_result.get("image", {}).get("source_sha256")
            self.proof["runner_result"] = str(self.run_directory / "result.json") if self.run_directory else None
        hmi_crash = bool((self.worker_result or {}).get("hmi", {}).get("crash_signal"))
        if self.smoke_seconds is not None and self.worker_finished:
            self.proof["smoke_passed"] = bool(
                self.proof["actual_frame_displayed"] and
                self.proof.get("renderer_presentation_seen_before_first_display") and
                self.proof.get("last_display_widget_mapped") and
                self.proof["cleanup_completed"] and not self.worker_error and
                self.controller_cleanup_completed and
                not hmi_crash and self.close_reason == "smoke_after_frame")
        (self.proof_directory / "verification.json").write_text(
            json.dumps(self.proof, ensure_ascii=False, indent=2), encoding="utf-8")

    def _finish_close(self):
        if self._closed:
            return
        self._closed = True
        self._timer.stop()
        app = QtWidgets.QApplication.instance()
        if app is not None:
            app.removeEventFilter(self.window)
        self.window.close()
        if app is not None:
            app.quit()

    def _poll(self):
        self._poll_messages()
        self._load_extension_frame()
        self._load_actual_frame()
        if self.worker_finished and not self.worker.is_alive():
            instance = getattr(self, '_instance_socket', None)
            if instance is not None:
                instance.close()
                self._instance_socket = None
        if self.smoke_seconds is not None:
            if (self.first_frame_time is not None and not self.close_requested and
                    time.monotonic() - self.first_frame_time >= self.smoke_seconds):
                self.request_close("smoke_after_frame")
            elif self.first_frame_time is None and time.monotonic() - self.started >= 180:
                self.request_close("smoke_no_frame_timeout")
            elif self.worker_finished and not self.close_requested:
                self.request_close("smoke_worker_finished_before_close")
        if self.close_requested and self.worker_finished and not self.worker.is_alive():
            self._write_verification()
            self._finish_close()
            return


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--smoke-test", type=float, metavar="SECONDS",
                        help="Close cleanly this many seconds after displaying an actual renderer frame")
    parser.add_argument('--software', action='store_true', help='Use the previous TCG compatibility profile')
    parser.add_argument('--previous', action='store_true', help='Use the previous WHPX socket profile')
    parser.add_argument('--fast', action='store_true',
                        help='Previous default DMA image with the faster legacy renderer (nbt-glhost-dma-fast.exe)')
    parser.add_argument('--legacy', action='store_true',
                        help='Previous default DMA profile (qemu-mhi2-derived bridge, nbt-glhost-dma.exe)')
    parser.add_argument('--native', action='store_true', help='Use the experimental native menu and sport-gauge profile')
    parser.add_argument('--original', action='store_true', help='Use the original profile without integrated features')
    parser.add_argument('--accelerator', choices=('auto', 'tcg', 'kvm', 'whpx'), default='auto',
                        help='CPU acceleration, independent of the selected firmware profile')
    args = parser.parse_args()
    if not any((args.original, args.software, args.previous, args.fast, args.legacy, args.native)):
        args.native = NATIVE_IFS.exists()
    instance = None
    if args.smoke_test is None:
        from webui import current
        if current()[0]:
            return
        instance = socket.socket()
        try:
            instance.bind(('127.0.0.1', 8878))
        except OSError:
            instance.close()
            return
    if args.smoke_test is not None and not 0 < args.smoke_test <= 300:
        parser.error("--smoke-test requires a duration above 0 and at most 300 seconds")
    if sum(map(bool, (args.original, args.software, args.previous, args.fast, args.legacy, args.native))) > 1:
        parser.error("choose at most one of --software, --previous, --fast, --legacy")
    if not host.WINDOWS and any((args.software, args.previous, args.fast, args.legacy)):
        parser.error('Legacy profiles are Windows-only. Use --accelerator tcg with the current profile.')
    host.qemu_path()
    if not any((args.software, args.previous, args.fast, args.legacy)):
        dependencies = [NATIVE_IFS if args.native and p == DEFAULT_IFS else p for p in DEFAULT_PROFILE_FILES]
        missing = host.dependency_errors([*dependencies, host.qemu_path()])
        if missing:
            text = ("Required default profile files are missing (firmware or tools):\n\n" +
                    "\n".join(missing) +
                    "\n\nSee the Firmware section in README.md.")
            print(text, file=sys.stderr)
            if args.smoke_test is None:
                try:
                    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([sys.argv[0]])
                    QtWidgets.QMessageBox.critical(None, "NBT emulator", text)
                except Exception:
                    pass
            raise SystemExit(2)
    try:
        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([sys.argv[0]])
    except Exception as error:
        raise SystemExit(f"Cannot open the desktop display: {error}. "
                         "Start a Wayland session (or an X11 session) first.") from error
    app.setApplicationName("BMW NBT Live viewer")
    live = LiveViewer(args.smoke_test, args.software, args.previous, args.fast, args.legacy, args.native,
                      args.accelerator)
    live._instance_socket = instance
    if not host.WINDOWS:
        signal.signal(signal.SIGTERM, lambda *_: live.request_close("signal_sigterm"))
    try:
        if not live._start_hidden:
            live.window.show()
            live.window.setFocus()
        app.exec()
    except KeyboardInterrupt:
        live.request_close("keyboard_interrupt")
        app.exec()
    finally:
        if instance is not None:
            instance.close()
        live.stop_event.set()
        if live.worker and live.worker.is_alive():
            live.worker.join(20)
        live.proof["cleanup_completed"] = bool(live.worker_finished and not live.worker.is_alive())
        live._write_verification()
    if args.smoke_test is not None:
        print("Viewer smoke passed: " + str(live.proof.get("smoke_passed", False)), flush=True)
        print("Verification: " + str(live.proof_directory / "verification.json"), flush=True)
        if not live.proof.get("smoke_passed"):
            raise SystemExit(2)


if __name__ == "__main__":
    main()
