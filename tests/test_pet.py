"""Her desktop pet window: pet.py's plain helpers (address, geometry, zoom), launch.py --pet (the pre-flight line, the
pet window row, who stops it) and what ships with it.

Offline; imports pet.py and launch.py without running them, and never opens a window (pywebview is not needed).
"""
import importlib.util
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


pet = _load("openamika_pet", ROOT / "pet.py")
launch = _load("openamika_launch_for_pet", ROOT / "launch.py")


class AddressTests(unittest.TestCase):
    def test_chat_url_from_settings(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "settings.json"
            path.write_text("﻿" + json.dumps({"chat_port": 53010}), "utf-8")      # a BOM, as Notepad saves it
            self.assertEqual(pet.chat_url(path), "http://localhost:53010")
            path.write_text("{not json", "utf-8")
            self.assertEqual(pet.chat_url(path), "http://localhost:53000")
            self.assertEqual(pet.chat_url(Path(tmp) / "missing.json"), "http://localhost:53000")

    def test_pet_url(self):
        self.assertEqual(pet.pet_url("http://localhost:53000/"), "http://localhost:53000/use?pet=1")

    def test_the_microphone_goes_to_her_own_page_only(self):
        base = "http://localhost:53000"
        self.assertTrue(pet.same_origin("http://localhost:53000/use?pet=1", base))
        self.assertFalse(pet.same_origin("http://localhost:53001/use", base))
        self.assertFalse(pet.same_origin("https://localhost:53000/use", base))
        self.assertFalse(pet.same_origin("http://127.0.0.1:53000/use", base))
        self.assertFalse(pet.same_origin("http://evil.example/use", base))
        self.assertFalse(pet.same_origin("not a url", base))


class ServerCheckTests(unittest.TestCase):
    """Is her page up? "localhost" costs a Python client two seconds per request on Windows when she listens on IPv4
    only (it tries ::1 first), so the window asks the number first."""

    def ask(self, base, up):
        asked = []

        class Answer:
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *_):
                return False

        def urlopen(url, timeout=None):
            asked.append(url)
            if url not in up:
                raise OSError("refused")
            return Answer()

        with mock.patch.object(pet, "urlopen", urlopen):
            return pet.reachable(base), asked

    def test_localhost_is_asked_by_number_first(self):
        self.assertEqual(self.ask("http://localhost:53000", {"http://127.0.0.1:53000/health"}),
                         (True, ["http://127.0.0.1:53000/health"]))
        self.assertEqual(self.ask("http://localhost/", {"http://127.0.0.1/health"}), (True, ["http://127.0.0.1/health"]))

    def test_the_name_is_still_asked_when_the_number_does_not_answer(self):
        self.assertEqual(self.ask("http://localhost:53000", {"http://localhost:53000/health"}),
                         (True, ["http://127.0.0.1:53000/health", "http://localhost:53000/health"]))

    def test_another_address_is_asked_as_given(self):
        self.assertEqual(self.ask("http://127.0.0.1:53010/", {"http://127.0.0.1:53010/health"}),
                         (True, ["http://127.0.0.1:53010/health"]))
        self.assertEqual(self.ask("http://my-pc.tail1234.ts.net", set()), (False, ["http://my-pc.tail1234.ts.net/health"]))

    def test_nobody_answers(self):
        self.assertEqual(self.ask("http://localhost:53000", set()),
                         (False, ["http://127.0.0.1:53000/health", "http://localhost:53000/health"]))
        self.assertFalse(pet.reachable("http://[half"))


class GeometryTests(unittest.TestCase):
    def test_round_trip_and_rejects(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "pet-window" / "window.json"
            self.assertIsNone(pet.load_geometry(path))
            pet.save_geometry(path, {"x": -1200, "y": 40, "width": 320, "height": 560})
            self.assertEqual(pet.load_geometry(path), {"x": -1200, "y": 40, "width": 320, "height": 560})
            for bad in ({"x": 1, "y": 2, "width": 20, "height": 560}, {"x": 1, "y": 2, "width": 320},
                        {"x": "a", "y": 2, "width": 320, "height": 560}):
                path.write_text(json.dumps(bad), "utf-8")
                self.assertIsNone(pet.load_geometry(path), bad)

    def test_saver_writes_after_moves_and_on_flush(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "window.json"
            saver = pet.GeometrySaver(path, {"x": None, "y": None, "width": 320, "height": 560}, delay=60)
            saver.resized(330, 570)
            saver.flush()
            self.assertFalse(path.exists())              # no position yet (the window was centred by pywebview)
            saver.moved(100, 200)
            saver.flush()
            saver.timer.cancel()
            self.assertEqual(json.loads(path.read_text("utf-8")), {"x": 100, "y": 200, "width": 330, "height": 570})

    def test_zoom_keeps_her_feet_where_they_are(self):
        left, top, width, height = pet.zoomed((1000, 400, 320, 560), 1.25, (160, 240), 1400)
        self.assertEqual((width, height), (400, 700))
        self.assertEqual(top + height, 400 + 560)                    # same bottom edge
        self.assertEqual(left + width // 2, 1000 + 320 // 2)         # same centre line

    def test_zoom_limits(self):
        self.assertEqual(pet.zoomed((0, 0, 320, 560), 10, (160, 240), 1120)[3], 1120)    # the screen's height
        small = pet.zoomed((0, 0, 320, 560), 0.01, (160, 240), 1120)
        self.assertEqual(small[2:], (160, 280))                    # the narrower limit wins, the aspect stays


class LaunchPetTests(unittest.TestCase):
    def test_pet_check_names_the_install_command(self):
        with mock.patch.object(launch.importlib.util, "find_spec", return_value=None), \
                mock.patch.object(launch, "os", SimpleNamespace(name="nt")):
            level, detail = launch.pet_check()
        self.assertEqual(level, "err")
        self.assertIn("-m pip install -r " + os.path.join("brain", "requirements-pet.txt"), detail)
        self.assertIn("browser", detail)
        with mock.patch.object(launch.importlib.util, "find_spec", return_value=object()), \
                mock.patch.object(launch, "os", SimpleNamespace(name="nt")):
            self.assertEqual(launch.pet_check()[0], "ok")

    def test_pet_check_on_linux_checks_display_and_qt_webengine(self):
        linux_os = lambda env: SimpleNamespace(name="posix", environ=env)

        # Headless Linux (no DISPLAY or WAYLAND_DISPLAY)
        with mock.patch.object(launch, "os", linux_os({})), \
                mock.patch.object(launch, "sys", SimpleNamespace(platform="linux", executable=sys.executable)):
            level, detail = launch.pet_check()
        self.assertEqual(level, "err")
        self.assertIn("DISPLAY", detail)
        self.assertIn("WAYLAND_DISPLAY", detail)
        self.assertIn("browser", detail)

        # Missing pywebview or Qt6 WebEngine
        for available in (
            set(),
            {"webview"},
            {"webview", "qtpy"},
            {"webview", "qtpy", "PyQt6"},
            {"qtpy", "PyQt6", "PyQt6.QtWebEngineWidgets"},
        ):
            with mock.patch.object(launch, "os", linux_os({"DISPLAY": ":0"})), \
                    mock.patch.object(launch, "sys", SimpleNamespace(platform="linux", executable=sys.executable)), \
                    mock.patch.object(launch.importlib.util, "find_spec",
                                      side_effect=lambda name, a=available: object() if name in a else None):
                level, detail = launch.pet_check()
            self.assertEqual(level, "err", available)
            self.assertIn("-m pip install -r " + os.path.join("brain", "requirements-pet.txt"), detail)
            self.assertIn("browser", detail)

        # Installed on Wayland (PyQt6) and X11 (PySide6)
        for env, available in (
            ({"WAYLAND_DISPLAY": "wayland-1"}, {"webview", "qtpy", "PyQt6", "PyQt6.QtWebEngineWidgets"}),
            ({"DISPLAY": ":0"}, {"webview", "qtpy", "PySide6", "PySide6.QtWebEngineWidgets"}),
        ):
            with mock.patch.object(launch, "os", linux_os(env)), \
                    mock.patch.object(launch, "sys", SimpleNamespace(platform="linux", executable=sys.executable)), \
                    mock.patch.object(launch.importlib.util, "find_spec",
                                      side_effect=lambda name, a=available: object() if name in a else None):
                level, detail = launch.pet_check()
            self.assertEqual(level, "ok", (env, available))
            self.assertIn("Qt6 WebEngine", detail)

        # Unsupported platform (e.g., macOS)
        with mock.patch.object(launch, "os", linux_os({"DISPLAY": ":0"})), \
                mock.patch.object(launch, "sys", SimpleNamespace(platform="darwin", executable=sys.executable)):
            level, detail = launch.pet_check()
        self.assertEqual(level, "err")
        self.assertIn("Windows and Linux only", detail)

    def test_the_row_follows_the_window(self):
        window = launch.PetWindow("http://localhost:53000")
        self.assertEqual(window.cmd[-3:], [str(ROOT / "pet.py"), "--url", "http://localhost:53000"])
        self.assertEqual(window.cmd[0], sys.executable)
        self.assertEqual(window.light(0)[1], "off")                 # before speech is up: waiting, not a failure
        window.proc, window.state, window.started_by_me = SimpleNamespace(poll=lambda: None), "starting", True
        window.poll()
        self.assertEqual(window.state, "up")
        window.proc = SimpleNamespace(poll=lambda: 0, returncode=0)        # closed with its button
        window.poll()
        self.assertEqual(window.state, "off")
        self.assertIn("pet.py", window.detail)
        window.proc, window.state = SimpleNamespace(poll=lambda: 3, returncode=3), "up"
        window.poll()
        self.assertEqual(window.state, "failed")

    def test_page_opener_opens_the_pet_instead_of_the_browser(self):
        opened = []
        page = launch.PageOpener("http://localhost:53000", SimpleNamespace(state="up"), opener=opened.append)
        self.assertTrue(page.check())
        self.assertEqual(opened, ["http://localhost:53000"])

    def test_stopped_with_the_rest(self):
        self.assertIn("pet.py", launch.CORE_SCRIPTS)                # grace cleanup of an earlier instance
        stop = (ROOT / "Stop_OpenAmika.ps1").read_text("utf-8-sig")
        self.assertIn("(Join-Path $root 'pet.py')", stop)


class LinuxQtBehaviorTests(unittest.TestCase):
    """Linux Qt6 WebEngine helpers (PetApi.zoom, placed_linux, prepare_linux) with fake qtpy modules."""

    @staticmethod
    def _fake_qt(screens, primary=None):
        class FakeRect:
            def __init__(self, x, y, w, h):
                self._r = (x, y, w, h)

            def x(self):
                return self._r[0]

            def y(self):
                return self._r[1]

            def width(self):
                return self._r[2]

            def height(self):
                return self._r[3]

            def contains(self, px, py):
                x, y, w, h = self._r
                return x <= px < x + w and y <= py < y + h

        class FakeScreen:
            def __init__(self, geom, avail=None):
                self._geom = FakeRect(*geom)
                self._avail = FakeRect(*(avail or geom))

            def geometry(self):
                return self._geom

            def availableGeometry(self):
                return self._avail

        built_screens = [FakeScreen(*s) for s in screens]
        built_primary = built_screens[primary] if primary is not None else None

        class FakeSignalInstance:
            def __init__(self):
                self.connections = []

            def connect(self, slot, conn_type=None):
                self.connections.append((slot, conn_type))

            def disconnect(self, slot):
                self.connections = [c for c in self.connections if c[0] is not slot]

            def emit(self, *args):
                for slot, _ in list(self.connections):
                    slot(*args)

        class FakeSignalDescriptor:
            def __init__(self, *_types):
                self._attr = None

            def __set_name__(self, _owner, name):
                self._attr = f"_sig_{name}"

            def __get__(self, obj, _owner=None):
                if obj is None:
                    return self
                sig = obj.__dict__.get(self._attr)
                if sig is None:
                    sig = FakeSignalInstance()
                    obj.__dict__[self._attr] = sig
                return sig

        class FakeQObject:
            def __init__(self, parent=None):
                self.parent = parent

        class FakeQApplication:
            @staticmethod
            def instance():
                return SimpleNamespace(screens=lambda: built_screens, primaryScreen=lambda: built_primary) \
                    if built_screens or built_primary is not None else None

            @staticmethod
            def primaryScreen():
                return built_primary

        class FakeQWidget:
            @staticmethod
            def screen(widget):
                return getattr(widget, "_qt_screen", None)

        qt_core = SimpleNamespace(
            QObject=FakeQObject,
            Signal=FakeSignalDescriptor,
            QUrl=lambda value: SimpleNamespace(toString=lambda: value, raw=value),
            Qt=SimpleNamespace(
                WindowType=SimpleNamespace(FramelessWindowHint=0x1, WindowStaysOnTopHint=0x2),
                WidgetAttribute=SimpleNamespace(WA_TranslucentBackground=10, WA_OpaquePaintEvent=11),
                ConnectionType=SimpleNamespace(QueuedConnection="queued"),
            ),
        )
        qt_gui = SimpleNamespace(QColor=lambda r, g, b, a=255: (r, g, b, a))
        qt_webengine_widgets = SimpleNamespace(
            QWebEnginePage=SimpleNamespace(
                Feature=SimpleNamespace(MediaAudioCapture="audio", MediaVideoCapture="video"),
                PermissionPolicy=SimpleNamespace(PermissionGrantedByUser="grant", PermissionDeniedByUser="deny"),
            )
        )
        qt_webengine_core = SimpleNamespace(
            QWebEnginePermission=SimpleNamespace(PermissionType=SimpleNamespace(MediaAudioCapture="perm_audio"))
        )
        qt_widgets = SimpleNamespace(QApplication=FakeQApplication, QWidget=FakeQWidget)
        qtpy_pkg = SimpleNamespace(
            QtCore=qt_core,
            QtGui=qt_gui,
            QtWebEngineWidgets=qt_webengine_widgets,
            QtWebEngineCore=qt_webengine_core,
            QtWidgets=qt_widgets,
        )
        modules = {
            "qtpy": qtpy_pkg,
            "qtpy.QtCore": qt_core,
            "qtpy.QtGui": qt_gui,
            "qtpy.QtWebEngineWidgets": qt_webengine_widgets,
            "qtpy.QtWebEngineCore": qt_webengine_core,
            "qtpy.QtWidgets": qt_widgets,
        }
        return modules, built_screens, FakeSignalInstance

    def test_pet_api_zoom_dispatches_to_qt_callback_and_validates_factor(self):
        seen = []
        api = pet.PetApi("http://localhost:53000")
        api._zoom_qt = seen.append
        api._hwnd = 12345
        with mock.patch.object(pet, "_user32", side_effect=AssertionError("Win32 zoom must not run on Qt")):
            api.zoom(1.25)
            api.zoom("0.85")
            api.zoom("not-a-number")
            api.zoom(None)
        self.assertEqual(seen, [1.25, 0.85])

        # Without _zoom_qt or _hwnd, zoom is a quiet no-op
        idle = pet.PetApi("http://localhost:53000")
        with mock.patch.object(pet, "_user32", side_effect=AssertionError("should not touch Win32 without hwnd")):
            idle.zoom(1.1)

    def test_placed_linux_keeps_on_screen_geometry_and_falls_back_to_primary(self):
        modules, _, _ = self._fake_qt(
            screens=[((0, 0, 1920, 1080), (0, 30, 1920, 1050)), ((1920, 0, 1280, 720),)],
            primary=0,
        )
        with mock.patch.dict(sys.modules, modules):
            saved = {"x": 2100, "y": 100, "width": 320, "height": 560}
            self.assertEqual(pet.placed_linux(saved), saved)
            off_screen = {"x": 5000, "y": 5000, "width": 320, "height": 560}
            expected_default = {
                "x": 0 + 1920 - pet.DEFAULT_SIZE[0] - pet.MARGIN,
                "y": 30 + 1050 - pet.DEFAULT_SIZE[1] - pet.MARGIN,
                "width": pet.DEFAULT_SIZE[0],
                "height": pet.DEFAULT_SIZE[1],
            }
            self.assertEqual(pet.placed_linux(off_screen), expected_default)
            self.assertEqual(pet.placed_linux(None), expected_default)

        empty_modules, _, _ = self._fake_qt(screens=[], primary=None)
        with mock.patch.dict(sys.modules, empty_modules):
            self.assertEqual(pet.placed_linux(None), {"x": None, "y": None, "width": 320, "height": 560})

    def test_prepare_linux_transparency_permissions_and_queued_zoom(self):
        modules, screens, FakeSignalInstance = self._fake_qt(
            screens=[((0, 0, 1920, 1080), (0, 40, 1920, 1000))],
            primary=0,
        )
        decisions = []
        granted_perms = []

        class FakePerm:
            def __init__(self, url, ptype):
                self.url, self.ptype = url, ptype

            def isValid(self):
                return True

            def grant(self):
                granted_perms.append((self.url.toString(), self.ptype))

        class FakePage:
            def __init__(self):
                self.bg = None
                self.featurePermissionRequested = FakeSignalInstance()
                self.onFeaturePermissionRequested = mock.Mock()
                self.featurePermissionRequested.connect(self.onFeaturePermissionRequested)

            def setBackgroundColor(self, color):
                self.bg = color

            def setFeaturePermission(self, origin, feature, policy):
                decisions.append((origin.toString(), feature, policy))

            def profile(self):
                return SimpleNamespace(queryPermission=lambda url, ptype: FakePerm(url, ptype))

        class FakeView:
            def __init__(self):
                self.attrs = {}
                self.stylesheet = None
                self._page = FakePage()

            def setAttribute(self, attr, value):
                self.attrs[attr] = value

            def setStyleSheet(self, css):
                self.stylesheet = css

            def page(self):
                return self._page

        class FakeForm:
            def __init__(self):
                self._flags = 0
                self.attrs = {}
                self.geom = [0, 0, 320, 560]
                self.webview = FakeView()
                self._qt_screen = screens[0]
                self.screen = "shadowed-qrect-attribute"   # mirrors pywebview BrowserView.screen shadow

            def windowFlags(self):
                return self._flags

            def setWindowFlags(self, flags):
                self._flags = flags

            def setAttribute(self, attr, value):
                self.attrs[attr] = value

            def resize(self, w, h):
                self.geom[2], self.geom[3] = w, h

            def move(self, x, y):
                self.geom[0], self.geom[1] = x, y

            def setGeometry(self, x, y, w, h):
                self.geom = [x, y, w, h]

            def x(self):
                return self.geom[0]

            def y(self):
                return self.geom[1]

            def width(self):
                return self.geom[2]

            def height(self):
                return self.geom[3]

        base = "http://localhost:53000"
        form = FakeForm()
        window = SimpleNamespace(native=form)
        api = pet.PetApi(base, audio={"mic": "USB Mic", "speaker": ""})
        with tempfile.TemporaryDirectory() as tmp:
            saver = pet.GeometrySaver(Path(tmp) / "window.json", {"x": None, "y": None, "width": 320, "height": 560})
            with mock.patch.dict(sys.modules, modules):
                pet.prepare_linux(window, api, base, None, saver)
                # Window flags, transparency attributes, and page background
                self.assertEqual(form._flags, 0x1 | 0x2)
                self.assertTrue(form.attrs[10])
                self.assertTrue(form.webview.attrs[10])
                self.assertFalse(form.webview.attrs[11])
                self.assertEqual(form.webview.stylesheet, "background: transparent;")
                self.assertEqual(form.webview.page().bg, (0, 0, 0, 0))

                # Default pywebview handler was disconnected; strict same-origin mic only remains
                page = form.webview.page()
                handlers = [slot for slot, _ in page.featurePermissionRequested.connections]
                self.assertNotIn(page.onFeaturePermissionRequested, handlers)
                self.assertEqual(handlers, [form._pet_on_permission])

                url = modules["qtpy.QtCore"].QUrl
                page.featurePermissionRequested.emit(url("http://localhost:53000/use?pet=1"), "audio")
                page.featurePermissionRequested.emit(url("http://localhost:53000/use?pet=1"), "video")
                page.featurePermissionRequested.emit(url("http://localhost:53001/use?pet=1"), "audio")
                page.featurePermissionRequested.emit(url("https://localhost:53000/use?pet=1"), "audio")
                page.featurePermissionRequested.emit(url("http://127.0.0.1:53000/use?pet=1"), "audio")
                page.featurePermissionRequested.emit(url("http://evil.example/use?pet=1"), "audio")
                self.assertEqual(decisions, [
                    ("http://localhost:53000/use?pet=1", "audio", "grant"),
                    ("http://localhost:53000/use?pet=1", "video", "deny"),
                    ("http://localhost:53001/use?pet=1", "audio", "deny"),
                    ("https://localhost:53000/use?pet=1", "audio", "deny"),
                    ("http://127.0.0.1:53000/use?pet=1", "audio", "deny"),
                    ("http://evil.example/use?pet=1", "audio", "deny"),
                ])
                page.onFeaturePermissionRequested.assert_not_called()

                # Audio handover pre-granted same-origin MediaAudioCapture
                self.assertEqual(granted_perms, [(base, "perm_audio")])

                # QueuedConnection zoomer uses QWidget.screen(form) and updates geometry around bottom centre
                self.assertEqual(api._zoomer.trigger.connections[0][1], "queued")
                before = tuple(form.geom)
                api.zoom(1.25)
                expected = list(pet.zoomed(before, 1.25, pet.MIN_SIZE, 1000))
                self.assertEqual(form.geom, expected)


class ShippedTests(unittest.TestCase):
    def test_requirements_are_optional_and_platform_scoped(self):
        lines = [ln for ln in (ROOT / "brain" / "requirements-pet.txt").read_text("utf-8").splitlines()
                 if ln and not ln.startswith("#")]
        win_lines = [ln for ln in lines if 'sys_platform == "win32"' in ln]
        linux_lines = [ln for ln in lines if 'sys_platform == "linux"' in ln]
        self.assertEqual(len(win_lines) + len(linux_lines), len(lines))
        self.assertEqual(len(win_lines), 1)
        self.assertTrue(win_lines[0].startswith("pywebview"))
        linux_pkgs = {ln.split(";")[0].split(">=")[0].strip() for ln in linux_lines}
        self.assertTrue({"pywebview", "PyQt6", "PyQt6-WebEngine", "qtpy"} <= linux_pkgs)
        base_reqs = (ROOT / "brain" / "requirements.txt").read_text("utf-8")
        self.assertNotIn("pywebview", base_reqs)
        self.assertNotIn("PyQt6-WebEngine", base_reqs)

    def test_start_script_passes_pet(self):
        bat = (ROOT / "Start_OpenAmika_Pet.bat").read_text("utf-8")
        self.assertIn('call "%~dp0Start_OpenAmika.bat" --pet', bat)
        sh = (ROOT / "start_openamika_pet.sh").read_text("utf-8")
        self.assertIn('start_openamika.sh" --pet "$@"', sh)

    def test_the_page_turns_into_the_pet_before_its_first_paint(self):
        html = (ROOT / "ui" / "use.html").read_text("utf-8")
        head = html[:html.index("</head>")]
        self.assertIn('classList.add("pet")', head)
        use = (ROOT / "ui" / "use.js").read_text("utf-8")
        for needle in ('const PET = document.documentElement.classList.contains("pet")', "fixed: PET",
                       "if (!PET) firstRun()", 'host("zoom"', "pywebview-drag-region"):
            self.assertIn(needle, use)
        js = pet.PetApi("http://localhost:53000")
        for name in ("zoom", "full_page", "close", "handover"):      # what use.js calls on window.pywebview.api
            self.assertTrue(callable(getattr(js, name)))
        self.assertFalse([n for n in vars(js) if not n.startswith("_")])   # nothing else is exposed to the page


if __name__ == "__main__":
    unittest.main()
