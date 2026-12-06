"""Exercise the Linux launcher with disposable processes and loopback sockets."""
import importlib.util
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import time
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location('openamika_launch_linux', ROOT / 'launch.py')
launch = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(launch)

linux_only = pytest.mark.skipif(sys.platform != 'linux', reason='requires Linux procfs and signals')


@pytest.fixture
def checkout(tmp_path, monkeypatch):
    root = tmp_path / 'Amika 空 folder'
    root.mkdir()
    monkeypatch.setattr(launch, 'ROOT', root)
    monkeypatch.setattr(launch, 'LOGS', root / 'logs')
    monkeypatch.setattr(launch, 'INSTANCE', root / 'logs' / 'instance.json')
    return root


def _setup_launcher_checkout(checkout):
    shutil.copyfile(ROOT / 'launch.py', checkout / 'launch.py')
    brain = checkout / 'brain'
    brain.mkdir()
    (brain / 'webui.py').write_text(
        'import signal, sys, time\n'
        'from pathlib import Path\n'
        'signal.signal(signal.SIGTERM, lambda *_: (Path("stopped").touch(), sys.exit(0)))\n'
        'Path("ready").touch()\n'
        'time.sleep(30)\n', 'utf-8')
    with ExitStack() as stack:
        sockets = [stack.enter_context(socket.socket()) for _ in range(4)]
        for sock in sockets:
            sock.bind(('127.0.0.1', 0))
        hane, web, messages, tts = [sock.getsockname()[1] for sock in sockets]
    (checkout / 'settings.json').write_text(json.dumps({
        'brain_python': sys.executable, 'speech_python': sys.executable,
        'brain_port': hane, 'chat_port': web, 'messengers_port': messages, 'speech_device': 'cpu',
        'local_model_url': 'http://127.0.0.1:11434', 'tts_url': f'http://127.0.0.1:{tts}', 'tts_character': 'test',
    }), 'utf-8')
    return brain


@linux_only
def test_grace_identifies_the_checkout_of_a_relative_launcher(checkout):
    with ExitStack() as stack:
        processes = []
        for root in (checkout, checkout.with_name(checkout.name + ' 2')):
            root.mkdir(exist_ok=True)
            (root / 'launch.py').write_text('import time\ntime.sleep(30)\n', 'utf-8')
            proc = stack.enter_context(subprocess.Popen([sys.executable, '-B', './launch.py'], cwd=root))
            stack.callback(proc.kill)
            processes.append(proc)
        ours, other = processes
        procs = launch.list_processes()
        assert launch.own_pids(procs) == {ours.pid}
        assert set(launch.grace_cleanup(procs)) == {ours.pid}
        assert ours.wait(timeout=5) == -signal.SIGTERM
        assert other.poll() is None


@linux_only
def test_listener_reports_the_socket_owner():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        sock.listen()
        assert launch.listeners()[sock.getsockname()[1]] == os.getpid()


@linux_only
def test_listener_ignores_a_different_interface():
    with socket.socket() as sock:
        sock.bind(('127.0.0.2', 0))
        sock.listen()
        port = sock.getsockname()[1]
        assert port not in launch.listeners()
        assert launch.bind_state(port) == ''


@linux_only
def test_instance_record_rejects_a_reused_pid(checkout):
    svc = launch.Service('helper', [sys.executable, '-c', 'import time; time.sleep(30)'])
    svc.start()
    try:
        launch.write_instance([svc])
        assert svc.proc.pid in launch.own_pids(launch.list_processes())
        record = json.loads(launch.INSTANCE.read_text('utf-8'))
        record['processes'][0]['start'] -= 1
        launch.INSTANCE.write_text(json.dumps(record), 'utf-8')
        procs = launch.list_processes()
        assert svc.proc.pid not in launch.own_pids(procs)
        assert launch.grace_cleanup(procs) == {}
        assert svc.proc.poll() is None
    finally:
        svc.stop()
        svc.proc.wait(timeout=5)


@linux_only
def test_service_stop_signals_its_descendants(checkout):
    stopped = checkout / 'child-stopped'
    child = (
        'import signal, sys, time; from pathlib import Path; '
        'signal.signal(signal.SIGTERM, lambda *_: (Path(sys.argv[1]).touch(), sys.exit(0))); '
        'Path(sys.argv[1] + "-ready").write_text(str(__import__("os").getpid())); time.sleep(30)'
    )
    parent = 'import subprocess, sys; subprocess.Popen([sys.executable, "-c", *sys.argv[1:]]).wait()'
    svc = launch.Service('helper', [sys.executable, '-c', parent, child, str(stopped)], kind='core')
    ready = stopped.with_name('child-stopped-ready')
    svc.start()
    try:
        deadline = time.monotonic() + 5
        while (not ready.exists() or not ready.stat().st_size) and time.monotonic() < deadline:
            time.sleep(0.01)
        assert ready.is_file()
        svc.stop()
        assert stopped.is_file()
    finally:
        svc.stop()
        if ready.is_file() and not stopped.exists():
            try:
                os.kill(int(ready.read_text()), signal.SIGKILL)
            except ProcessLookupError:
                pass


@linux_only
def test_autostart_uses_posix_quoting():
    spec = launch.autostart_spec(r"hermes gateway --label 'two words' --config some\ path.toml")
    assert spec['args'] == ['gateway', '--label', 'two words', '--config', 'some path.toml']


@linux_only
@pytest.mark.parametrize('signal_number', [signal.SIGTERM, getattr(signal, 'SIGHUP', signal.SIGTERM)])
def test_signal_stops_a_launcher_during_startup(signal_number, checkout):
    brain = _setup_launcher_checkout(checkout)
    with subprocess.Popen([sys.executable, '-B', str(checkout / 'launch.py'), '--no-browser'],
                          cwd=checkout, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True) as proc:
        try:
            deadline = time.monotonic() + 10
            while not (brain / 'ready').exists() and proc.poll() is None and time.monotonic() < deadline:
                time.sleep(0.01)
            assert (brain / 'ready').is_file()
            proc.send_signal(signal_number)
            output, _ = proc.communicate(timeout=10)
            assert proc.returncode == 0, output
            assert (brain / 'stopped').is_file()
            assert not launch.INSTANCE.exists()
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.communicate(timeout=5)


def test_browser_failure_keeps_the_launcher_running(monkeypatch, checkout):
    called = []

    def missing_browser(url):
        called.append(url)
        raise launch.webbrowser.Error('no browser found')

    monkeypatch.setenv('DISPLAY', ':0')
    monkeypatch.setattr(launch.webbrowser, 'open', missing_browser)
    page = launch.PageOpener('http://localhost:53000', SimpleNamespace(state='up'))
    assert not page.check()
    assert page.done
    assert called == ['http://localhost:53000']


@linux_only
def test_headless_linux_skips_webbrowser_open(monkeypatch, checkout):
    called = []
    for key in ('DISPLAY', 'WAYLAND_DISPLAY', 'BROWSER'):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(launch.webbrowser, 'open', lambda url: called.append(url) or True)
    page = launch.PageOpener('http://localhost:53000', SimpleNamespace(state='up'))
    assert not page.check()
    assert page.done
    assert called == []
    assert 'http://localhost:53000' in (checkout / 'logs' / 'launcher.log').read_text('utf-8')
    # Explicit opener callbacks (like PetWindow.open or test hooks) still run.
    custom = []
    assert launch.PageOpener('http://localhost:53000', SimpleNamespace(state='up'), opener=custom.append).check()
    assert custom == ['http://localhost:53000']


def test_model_services_find_the_xdg_cache(monkeypatch, tmp_path):
    from brain.embed_server import cached_snapshot
    from vision.vlm_service import SmallVLM

    for key in ('HF_HOME', 'HF_HUB_CACHE', 'HUGGINGFACE_HUB_CACHE'):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv('XDG_CACHE_HOME', str(tmp_path))
    snapshot = tmp_path / 'huggingface' / 'hub' / 'models--fake--model' / 'snapshots' / 'revision'
    snapshot.mkdir(parents=True)
    (snapshot / 'config.json').write_text('{}', 'utf-8')
    assert cached_snapshot('fake/model')
    assert SmallVLM._cached_snapshot('fake/model')


def test_core_service_stop_passes_ten_second_timeout(monkeypatch):
    seen = []

    def fake_kill(pid, **kwargs):
        seen.append((pid, kwargs))

    monkeypatch.setattr(launch, 'kill_tree', fake_kill)
    core = launch.Service('brain', [sys.executable, '-c', 'pass'], kind='core')
    helper = launch.Service('tts', [sys.executable, '-c', 'pass'], kind='service')
    for svc, pid in ((core, 11111), (helper, 22222)):
        svc.process_group = pid
        svc.process_start = 42
        svc.proc = SimpleNamespace(pid=pid, wait=lambda timeout=None: 0)
        svc.stop()
        assert svc.process_group is None
        assert svc.process_start is None
    assert seen == [
        (11111, {'group': True, 'start': 42, 'proc': core.proc, 'timeout': 10.0}),
        (22222, {'group': True, 'start': 42, 'proc': helper.proc, 'timeout': 2.0}),
    ]


@linux_only
def test_poll_clears_process_group_on_early_exit(checkout):
    svc = launch.Service('short', [sys.executable, '-c', 'import sys; sys.exit(3)'])
    svc.start()
    assert svc.process_group == svc.proc.pid
    svc.proc.wait(timeout=5)
    svc.poll()
    assert svc.state == 'failed'
    assert svc.process_group is None
    assert svc.process_start is None


@linux_only
def test_ignored_sighup_is_preserved_by_launcher(checkout):
    brain = _setup_launcher_checkout(checkout)
    trampoline = (
        'import os, signal, sys; '
        'signal.signal(signal.SIGHUP, signal.SIG_IGN); '
        'os.execv(sys.executable, [sys.executable, "-B", sys.argv[1], "--no-browser"])'
    )
    with subprocess.Popen([sys.executable, '-c', trampoline, str(checkout / 'launch.py')],
                          cwd=checkout, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True) as proc:
        try:
            deadline = time.monotonic() + 10
            while not (brain / 'ready').exists() and proc.poll() is None and time.monotonic() < deadline:
                time.sleep(0.01)
            assert (brain / 'ready').is_file()
            proc.send_signal(signal.SIGHUP)
            time.sleep(0.3)
            assert proc.poll() is None
            proc.send_signal(signal.SIGTERM)
            output, _ = proc.communicate(timeout=10)
            assert proc.returncode == 0, output
            assert (brain / 'stopped').is_file()
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.communicate(timeout=5)


@linux_only
def test_instance_record_rejects_boolean_pid(checkout):
    launch.LOGS.mkdir(exist_ok=True)
    launch.INSTANCE.write_text(json.dumps({
        'app': 'OpenAmika',
        'boot_id': launch.linux_boot_id(),
        'processes': [
            {'name': 'init-trick', 'pid': True, 'start': 123},
            {'name': 'start-trick', 'pid': 4242, 'start': True},
        ],
    }), 'utf-8')
    procs = [
        {'pid': 1, 'ppid': 0, 'start': 123, 'exe': '/sbin/init', 'argv': ['/sbin/init'], 'cwd': '/'},
        {'pid': 4242, 'ppid': 1, 'start': 1, 'exe': '/bin/sleep', 'argv': ['sleep', '1'], 'cwd': '/'},
    ]
    assert launch.linux_owned(procs) == {}


@linux_only
def test_stop_and_is_running_stop_launcher_and_isolate_other_checkout(checkout):
    brain = _setup_launcher_checkout(checkout)
    other = checkout.with_name(checkout.name + ' other')
    other.mkdir()
    (other / 'launch.py').write_text('import time\ntime.sleep(30)\n', 'utf-8')

    idle_check = subprocess.run([sys.executable, '-B', str(checkout / 'launch.py'), '--is-running'],
                                cwd=checkout, capture_output=True, text=True, timeout=15)
    assert idle_check.returncode == 0 and idle_check.stdout == ''
    idle_stop = subprocess.run([sys.executable, '-B', str(checkout / 'launch.py'), '--stop'],
                               cwd=checkout, capture_output=True, text=True, timeout=15)
    assert idle_stop.returncode == 0 and 'not running' in idle_stop.stdout

    with ExitStack() as stack:
        ours = stack.enter_context(subprocess.Popen(
            [sys.executable, '-B', str(checkout / 'launch.py'), '--no-browser'],
            cwd=checkout, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True))
        stack.callback(lambda: ours.poll() is None and ours.kill())
        foreign = stack.enter_context(subprocess.Popen([sys.executable, '-B', './launch.py'], cwd=other))
        stack.callback(foreign.kill)

        deadline = time.monotonic() + 10
        while not (brain / 'ready').exists() and ours.poll() is None and time.monotonic() < deadline:
            time.sleep(0.01)
        assert (brain / 'ready').is_file()

        running = subprocess.run([sys.executable, '-B', str(checkout / 'launch.py'), '--is-running'],
                                 cwd=checkout, capture_output=True, text=True, timeout=15)
        assert running.returncode == 1
        assert str(ours.pid) in running.stdout
        assert str(foreign.pid) not in running.stdout

        stopped = subprocess.run([sys.executable, '-B', str(checkout / 'launch.py'), '--stop'],
                                 cwd=checkout, capture_output=True, text=True, timeout=20)
        assert stopped.returncode == 0, stopped.stderr
        assert 'stopped' in stopped.stdout
        assert ours.wait(timeout=5) == 0
        assert (brain / 'stopped').is_file()
        assert not launch.INSTANCE.exists()
        assert foreign.poll() is None

        after = subprocess.run([sys.executable, '-B', str(checkout / 'launch.py'), '--is-running'],
                               cwd=checkout, capture_output=True, text=True, timeout=15)
        assert after.returncode == 0


@linux_only
def test_stop_signals_session_leader_group_and_excludes_one_shot_runs(checkout):
    for flag in ('--stop', '--is-running', '--wipe-memory', '--check', '--diagnose', '-h', '--help'):
        proc = {'exe': sys.executable, 'argv': [sys.executable, str(checkout / 'launch.py'), flag], 'cwd': str(checkout)}
        assert launch.linux_core_script(proc) == ''
    for flag in ('--no-browser', '--pet'):
        proc = {'exe': sys.executable, 'argv': [sys.executable, str(checkout / 'launch.py'), flag], 'cwd': str(checkout)}
        assert launch.linux_core_script(proc) == str((checkout / 'launch.py').resolve())

    stopped = checkout / 'child-stopped'
    ready = checkout / 'child-stopped-ready'
    child = (
        'import os, signal, sys, time; from pathlib import Path; '
        'signal.signal(signal.SIGTERM, lambda *_: (Path(sys.argv[1]).touch(), sys.exit(0))); '
        'Path(sys.argv[2]).write_text(str(os.getpid())); time.sleep(30)'
    )
    parent = 'import subprocess, sys; subprocess.Popen([sys.executable, "-c", *sys.argv[1:]]).wait()'
    svc = launch.Service('hermes', [sys.executable, '-c', parent, child, str(stopped), str(ready)], kind='agent')
    svc.start()
    try:
        deadline = time.monotonic() + 5
        while (not ready.exists() or not ready.stat().st_size) and time.monotonic() < deadline:
            time.sleep(0.01)
        assert ready.is_file()
        launch.write_instance([svc])
        lines = []
        assert launch.is_running(out=lines.append) == 1
        assert str(svc.proc.pid) in lines[-1]
        lines.clear()
        assert launch.stop_stack(out=lines.append) == 0
        assert svc.proc.wait(timeout=5) is not None
        assert stopped.is_file()
        assert not launch.INSTANCE.exists()
        assert launch.is_running(out=lines.append) == 0
    finally:
        svc.stop()
        if ready.is_file() and not stopped.exists():
            try:
                os.kill(int(ready.read_text()), signal.SIGKILL)
            except ProcessLookupError:
                pass


@linux_only
def test_stop_wrapper_delegates_to_launcher(checkout):
    shutil.copyfile(ROOT / 'launch.py', checkout / 'launch.py')
    shutil.copy2(ROOT / 'stop_openamika.sh', checkout / 'stop_openamika.sh')
    brain = checkout / 'brain'
    brain.mkdir()
    (brain / 'webui.py').write_text('import time\ntime.sleep(30)\n', 'utf-8')

    assert subprocess.run([str(checkout / 'stop_openamika.sh'), '--check'], cwd=checkout,
                          capture_output=True, text=True, timeout=15).returncode == 0
    assert subprocess.run([str(checkout / 'stop_openamika.sh'), '--invalid'], cwd=checkout,
                          capture_output=True, text=True, timeout=15).returncode == 2
    with subprocess.Popen([sys.executable, '-B', str(brain / 'webui.py')], cwd=checkout) as proc:
        try:
            checked = subprocess.run([str(checkout / 'stop_openamika.sh'), '--check'], cwd=checkout,
                                     capture_output=True, text=True, timeout=15)
            assert checked.returncode == 1 and str(proc.pid) in checked.stdout
            stopped = subprocess.run([str(checkout / 'stop_openamika.sh')], cwd=checkout,
                                     capture_output=True, text=True, timeout=15)
            assert stopped.returncode == 0, stopped.stderr
            assert proc.wait(timeout=5) == -signal.SIGTERM
            assert subprocess.run([str(checkout / 'stop_openamika.sh'), '--check'], cwd=checkout,
                                  capture_output=True, text=True, timeout=15).returncode == 0
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)


@linux_only
def test_grace_skips_stale_snapshot_entries_stopped_by_launcher(checkout):
    brain = _setup_launcher_checkout(checkout)
    with subprocess.Popen([sys.executable, '-B', str(checkout / 'launch.py'), '--no-browser'],
                          cwd=checkout, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True) as proc:
        try:
            deadline = time.monotonic() + 10
            while not (brain / 'ready').exists() and proc.poll() is None and time.monotonic() < deadline:
                time.sleep(0.01)
            assert (brain / 'ready').is_file()
            procs = launch.list_processes()
            owned = launch.linux_owned(procs)
            assert len(owned) >= 2 and owned[proc.pid] == 'launcher'
            victims = launch.grace_cleanup(procs)
            assert victims == {proc.pid: 'launcher'}
            assert proc.wait(timeout=5) == 0
            assert (brain / 'stopped').is_file()
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.communicate(timeout=5)
