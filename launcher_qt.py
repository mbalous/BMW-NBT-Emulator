"""Wayland-native Qt 6 desktop launcher for BMW NBT and its local tools."""
import argparse
import json
import os
from pathlib import Path
import queue
import socket
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser

try:
    from PySide6 import QtCore, QtGui, QtWidgets
    from PySide6.QtCore import Qt
except ImportError:  # pragma: no cover - PyQt6 is an alternative on Linux
    from PyQt6 import QtCore, QtGui, QtWidgets
    from PyQt6.QtCore import Qt

ROOT = Path(__file__).resolve().parent
RUNNER = ROOT / 'work/graphics-port/hmi-runner'
sys.path.insert(0, str(RUNNER))
import webui
host = webui.host

REQUIREMENTS = ROOT / 'requirements.txt'
MISSING_SCRIPT = (
    'import importlib.util, json, sys\n'
    'missing = [spec for spec, module in json.loads(sys.argv[1]) if importlib.util.find_spec(module) is None]\n'
    'print(json.dumps({"missing": missing, "venv": sys.prefix != sys.base_prefix}))\n')


def runtime_requirements():
    pairs = []
    for line in REQUIREMENTS.read_text(encoding='utf-8').splitlines():
        spec, _, comment = line.partition('#')
        spec, comment = spec.strip(), comment.strip()
        if spec and comment.startswith('import '):
            pairs.append((spec, comment.split()[1]))
    return pairs


def install_missing_requirements(python, report):
    hidden = host.NO_WINDOW
    pairs = runtime_requirements()
    check = subprocess.run([str(python), '-c', MISSING_SCRIPT, json.dumps(pairs)],
                           capture_output=True, text=True, timeout=60, creationflags=hidden)
    state = json.loads(check.stdout)
    if not state['missing']:
        return True
    if not host.WINDOWS:
        report('Missing Python packages: ' + ', '.join(state['missing']) +
               '. In your virtual environment run: python -m pip install -r requirements.txt')
        return False
    report('Installing missing Python packages: ' + ', '.join(state['missing']) + ' …')
    command = [str(python), '-m', 'pip', 'install', '--disable-pip-version-check', '--quiet']
    if not state['venv']:
        command.append('--user')
    result = subprocess.run(command + state['missing'], capture_output=True, text=True,
                            timeout=600, creationflags=hidden)
    if result.returncode:
        detail = (result.stderr or result.stdout).strip().splitlines()
        report('Package installation failed (the emulator still runs, with slower drawing): '
               + (detail[-1] if detail else 'pip exit %d' % result.returncode))
        return False
    report('Python packages installed.')
    return True


class _TextValue:
    def __init__(self, label):
        self.label = label

    def set(self, text):
        self.label.setText(text)


class LauncherWindow(QtWidgets.QMainWindow):
    def __init__(self, accelerator='auto'):
        super().__init__()
        self.events = queue.Queue()
        self.python = webui.viewer_python()
        self.simulator = None
        self.starting = 0
        self.viewer_process = None
        self.logs = ROOT / 'outputs/NBT_launcher'
        self.logs.mkdir(parents=True, exist_ok=True)
        self.setWindowTitle('BMW NBT Launcher')
        self.resize(850, 680)
        self.setMinimumSize(760, 620)
        self.setStyleSheet("""
            QMainWindow, QWidget#root { background-color: #0b1017; }
            QLabel { color: #eef4ff; }
            QFrame#card { background-color: #142131; border-radius: 6px; }
            QPushButton { background-color: #1c2d42; color: #eef4ff; border: none;
                          border-radius: 4px; padding: 13px; font-size: 11pt; }
            QPushButton:hover { background-color: #315474; }
            QPushButton:disabled { background-color: #172332; color: #718399; }
            QComboBox { background-color: #1c2d42; color: #eef4ff; padding: 6px; border: none; }
            QComboBox QAbstractItemView { background-color: #1c2d42; color: #eef4ff; }
            QCheckBox { color: #eef4ff; spacing: 8px; }
            QPlainTextEdit { background-color: #080d13; color: #bbcddd; border: none;
                             padding: 12px; font-family: "Consolas", monospace; font-size: 9pt; }
        """)
        central = QtWidgets.QWidget()
        central.setObjectName('root')
        self.setCentralWidget(central)
        layout = QtWidgets.QVBoxLayout(central)
        layout.setContentsMargins(28, 25, 28, 18)
        layout.setSpacing(8)

        title = QtWidgets.QLabel('BMW NBT')
        title.setStyleSheet('color: #eef4ff; font-size: 27pt;')
        layout.addWidget(title)
        subtitle = QtWidgets.QLabel('ORIGINAL FIRMWARE  /  LOCAL CONTROL CENTER')
        subtitle.setStyleSheet('color: #7f9fbe; font-size: 9pt;')
        layout.addWidget(subtitle)

        self.state_label = QtWidgets.QLabel('')
        self.state_label.setStyleSheet('color: #eef4ff; font-size: 17pt;')
        self.state = _TextValue(self.state_label)
        self.state.set('Checking emulator…')
        self.detail_label = QtWidgets.QLabel('')
        self.detail_label.setStyleSheet('color: #9eb2c9; font-size: 10pt;')
        self.detail = _TextValue(self.detail_label)
        self.detail.set('')
        card = QtWidgets.QFrame()
        card.setObjectName('card')
        card_layout = QtWidgets.QVBoxLayout(card)
        card_layout.setContentsMargins(20, 16, 20, 16)
        card_layout.setSpacing(8)
        card_layout.addWidget(self.state_label)
        card_layout.addWidget(self.detail_label)
        self.native_profile = QtWidgets.QCheckBox(
            'Enable integrated phone, sport and navigation features' if host.WINDOWS
            else 'Enable integrated sport and navigation features')
        self.native_profile.setChecked(
            (ROOT / 'work/bridge-v2/ifs/walthread_keyboard_dma_v2_native.ifs').exists())
        card_layout.addWidget(self.native_profile)
        self.accelerator = QtWidgets.QComboBox()
        self.accelerator.addItems(('auto', 'tcg', 'whpx' if host.WINDOWS else 'kvm'))
        self.accelerator.setCurrentText(accelerator)
        self.accelerator.setMaximumWidth(180)
        card_layout.addWidget(self.accelerator)
        layout.addWidget(card)

        buttons = QtWidgets.QGridLayout()
        buttons.setHorizontalSpacing(14)
        buttons.setVerticalSpacing(9)
        self.start_button = self._button(buttons, 'Start BMW emulator', self.start_emulator, 0, 0)
        self.stop_button = self._button(buttons, 'Stop emulator', self.stop_emulator, 0, 1)
        self._button(buttons, 'Open web interface', self.open_web, 1, 0)
        self.diagnostic_button = self._button(buttons, 'Check hypervisor', self.diagnostic, 1, 1)
        self.sim_button = self._button(buttons, 'Run vehicle simulator', self.simulate, 2, 0)
        self._button(buttons, 'Open logs folder', self.open_logs, 2, 1)
        layout.addLayout(buttons)

        activity = QtWidgets.QLabel('ACTIVITY')
        activity.setStyleSheet('color: #8096ae; font-size: 9pt;')
        layout.addWidget(activity)
        self.output = QtWidgets.QPlainTextEdit()
        self.output.setReadOnly(True)
        self.output.setMaximumBlockCount(2000)
        layout.addWidget(self.output, 1)
        note = QtWidgets.QLabel(
            ('Phone connections require compatible hardware. ' if host.WINDOWS else
             'Phone integration is not supported on Linux. ') +
            'Maps use OpenStreetMap and a simulated GPS position.')
        note.setStyleSheet('color: #8ea2b8; font-size: 9pt;')
        layout.addWidget(note)
        closing = QtWidgets.QLabel('Closing the launcher leaves the emulator running.')
        closing.setStyleSheet('color: #687f96; font-size: 9pt;')
        layout.addWidget(closing)

        self.append('Ready. Software CPU startup usually takes about 25 seconds.')
        self.requirements_busy = True
        threading.Thread(target=self.check_requirements, daemon=True).start()
        self.timer = QtCore.QTimer(self)
        self.timer.timeout.connect(self.poll)
        self.timer.start(200)

    def _button(self, parent, text, command, row, column):
        button = QtWidgets.QPushButton(text)
        button.setSizePolicy(QtWidgets.QSizePolicy.Policy.Expanding,
                             QtWidgets.QSizePolicy.Policy.Fixed)
        button.clicked.connect(command)
        parent.addWidget(button, row, column)
        return button

    def check_requirements(self):
        try:
            install_missing_requirements(self.python, lambda text: self.events.put(('text', text)))
        except (OSError, ValueError, subprocess.TimeoutExpired) as error:
            self.events.put(('text', 'Package check skipped: ' + str(error)))
        finally:
            self.events.put(('requirements', None))

    def append(self, text):
        self.output.appendPlainText(text.rstrip())

    def background(self, script, arguments=()):
        with (self.logs / (script.stem + '-startup.log')).open('a', encoding='utf-8') as output:
            return subprocess.Popen([str(host.gui_python(self.python)), str(script), *arguments],
                                     cwd=ROOT, stdout=output, stderr=output,
                                     creationflags=host.NO_WINDOW)

    def open_logs(self):
        folder = RUNNER / 'viewer-runs'
        folder.mkdir(exist_ok=True)
        try:
            host.open_folder(folder)
        except OSError as error:
            self.append('Cannot open logs folder: ' + str(error))

    def start_emulator(self):
        try:
            if webui.current()[0]:
                self.append('Emulator already running. Open the web interface to control it.')
                return
            arguments = ['--native'] if self.native_profile.isChecked() else ['--original']
            arguments += ['--accelerator', self.accelerator.currentText()]
            self.viewer_process = self.background(RUNNER / 'viewer.py', arguments)
            self.starting = time.monotonic()
            self.start_button.setEnabled(False)
            self.append('Starting original BMW firmware…')
        except OSError as error:
            self.append('Startup failed: ' + str(error))

    def stop_emulator(self):
        try:
            webui.action('stop')
            self.append('Emulator stop requested.')
        except (ValueError, OSError) as error:
            self.append(str(error))

    def open_web(self):
        def work():
            url = 'http://127.0.0.1:8877'
            for attempt in range(30):
                try:
                    with urllib.request.urlopen(url + '/api/status', timeout=.5):
                        pass
                    webbrowser.open(url)
                    self.events.put(('text', 'Web interface: ' + url))
                    return
                except OSError:
                    if attempt == 0:
                        try:
                            self.background(RUNNER / 'webui.py')
                        except OSError as error:
                            self.events.put(('text', str(error)))
                            return
                    time.sleep(.2)
            self.events.put(('text', 'Web server startup failed. See outputs/NBT_launcher.'))
        threading.Thread(target=work, daemon=True).start()

    def stream(self, arguments, kind):
        def work():
            try:
                process = subprocess.Popen([str(self.python), '-u', *map(str, arguments)], cwd=ROOT,
                                           stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                           stderr=subprocess.STDOUT, text=True, encoding='utf-8', errors='replace',
                                           creationflags=host.NO_WINDOW)
                self.events.put(('started', (kind, process)))
                for line in process.stdout:
                    if kind == 'simulator':
                        try:
                            state = json.loads(line)
                            line = (f"Vehicle: {state['speed_kph']:.0f} km/h | {state['rpm']:.0f} RPM | "
                                    f"gear {state['gear']} | {state['power_kw']:.0f} kW")
                        except (ValueError, KeyError, TypeError):
                            pass
                    self.events.put(('text', line.rstrip()))
                code = process.wait()
                process.stdout.close()
                self.events.put(('text', f'{kind.capitalize()} finished (exit {code}).'))
            except OSError as error:
                self.events.put(('text', str(error)))
            finally:
                self.events.put(('done', kind))
        threading.Thread(target=work, daemon=True).start()

    def diagnostic(self):
        self.diagnostic_button.setEnabled(False)
        self.append('Checking native QEMU acceleration…')
        self.stream([ROOT / 'tools/check_runtime.py'], 'diagnostic')

    def simulate(self):
        if self.simulator and self.simulator.poll() is None:
            self.simulator.terminate()
            return
        self.sim_button.setEnabled(False)
        self.append('Starting a 60-second host vehicle-data demo.')
        self.stream([RUNNER / 'vehicle_sim_cli.py', '--demo', '--seconds', '60', '--hz', '1',
                     '--output', RUNNER / 'vehicle-state.json'], 'simulator')

    def poll(self):
        while True:
            try:
                kind, data = self.events.get_nowait()
            except queue.Empty:
                break
            if kind == 'text':
                self.append(data)
            elif kind == 'requirements':
                self.requirements_busy = False
            elif kind == 'started' and data[0] == 'simulator':
                self.simulator = data[1]
                self.sim_button.setText('Stop vehicle simulator')
                self.sim_button.setEnabled(True)
            elif kind == 'done':
                if data == 'diagnostic':
                    self.diagnostic_button.setEnabled(True)
                else:
                    self.simulator = None
                    self.sim_button.setText('Run vehicle simulator')
                    self.sim_button.setEnabled(True)
        try:
            state = webui.status()
            if (self.starting and not state['running'] and self.viewer_process is not None
                    and self.viewer_process.poll() is not None):
                self.append('Viewer exited before the VM started. See outputs/NBT_launcher/viewer-startup.log.')
                self.starting = 0
                self.viewer_process = None
            pending = time.monotonic() - self.starting < 45
            if state['running']:
                self.starting = 0
                self.state.set('Emulator running' if state['frame'] else 'Booting BMW firmware…')
                mode = {'tcg': 'TCG software CPU', 'kvm': 'KVM hardware acceleration',
                        'whpx': 'WHPX hardware acceleration'}.get(state['accelerator'], 'Initializing')
                self.detail.set(mode + '  ·  ' + ('Controls connected' if state['ready'] else 'Controls initializing'))
            else:
                self.state.set('Starting emulator…' if pending else 'Emulator stopped')
                self.detail.set('Waiting for the VM process' if pending else 'Choose Start BMW emulator to boot')
            if self.requirements_busy and not state['running']:
                self.detail.set('Checking Python packages…')
            self.start_button.setEnabled(not (state['running'] or pending or self.requirements_busy))
            self.stop_button.setEnabled(bool(state['running']))
        except OSError as error:
            self.detail.set(str(error))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--check', action='store_true')
    parser.add_argument('--accelerator', choices=('auto', 'tcg', 'kvm', 'whpx'), default='auto')
    args = parser.parse_args()
    for path in (RUNNER / 'viewer.py', RUNNER / 'webui.py', RUNNER / 'vehicle_sim_cli.py',
                 ROOT / 'tools/check_runtime.py'):
        if not path.is_file():
            raise SystemExit('Missing launcher component: ' + str(path))
    if args.check:
        print('Desktop launcher components verified.')
        return 0
    instance = socket.socket()
    try:
        instance.bind(('127.0.0.1', 8879))
    except OSError:
        instance.close()
        return 0
    try:
        try:
            app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([sys.argv[0]])
        except Exception as error:
            raise SystemExit(f"Cannot open the desktop display: {error}. "
                             "Start a Wayland (or X11) desktop session first.") from error
        app.setApplicationName('BMW NBT Launcher')
        window = LauncherWindow(args.accelerator)
        window.show()
        return app.exec()
    finally:
        instance.close()


if __name__ == '__main__':
    raise SystemExit(main())
