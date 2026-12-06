"""Linux entry points in temporary folders with stub scripts and processes."""
import json
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ("scripts/setup_linux.sh", "start_openamika.sh", "start_openamika_pet.sh", "stop_openamika.sh",
           "update_openamika.sh")
pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Linux shell and /proc")


def copy_scripts(root):
    for name in SCRIPTS:
        dest = root / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / name, dest)


@pytest.fixture
def checkout(tmp_path):
    root = tmp_path / "OpenAmika with spaces"
    copy_scripts(root)
    (root / "launch.py").touch()
    return root


def run(root, script, *args, cwd=None, env=None):
    return subprocess.run([str(root / script), *args], cwd=cwd or root, env=env, stdin=subprocess.DEVNULL,
                          capture_output=True, text=True, timeout=30)


def write_executable(path, source):
    path.write_text("#!/bin/bash\n" + source, encoding="utf-8")
    path.chmod(0o755)


@pytest.fixture
def search_path(tmp_path):
    folder = tmp_path / "path"
    folder.mkdir()
    for name in ("bash", "dirname", "git"):
        (folder / name).symlink_to(shutil.which(name))
    return folder


def fake_python(path, minor, has_venv=True):
    at_least_39 = tuple(int(part) for part in minor.split(".")) >= (3, 9)
    write_executable(path, f"""
if [[ $1 == -I && ( $2 == -c || $2 == -m ) ]]; then
    case "$3" in
        *"(3, 9)"*) exit {0 if at_least_39 else 1} ;;
        *sys.exit*) [[ ${{4:-}} == {minor} ]] ;;
        *print*) printf '%s\\n' {minor} ;;
        *) exit {0 if has_venv else 1} ;;
    esac
    exit $?
fi
OPENAMIKA_FAKE_PYTHON="$0" exec "{sys.executable}" "$@"
""")


@pytest.mark.parametrize("manager", ["uv", "pyenv", "mise"])
def test_setup_prefers_managed_python_311_and_forwards_options(checkout, search_path, tmp_path, manager):
    prefix = tmp_path / "managed python"
    (prefix / "bin").mkdir(parents=True)
    python = prefix / "bin/python3.11"
    fake_python(python, "3.11")
    # If setup chooses 3.12 instead, its synthetic runner fails.
    write_executable(search_path / "python3.12",
                     'if [[ $1 == -I ]]; then [[ $4 == 3.12 ]]; else exit 42; fi\n')
    if manager == "uv":
        tool = f"""[[ "$*" == "python find --managed-python --no-python-downloads --no-project 3.11" ]] &&
printf '%s\\n' "{python}"
"""
    elif manager == "pyenv":
        tool = f"""case "$*" in
    "latest 3.11") printf '%s\\n' 3.11.9 ;;
    "prefix 3.11.9") printf '%s\\n' "{prefix}" ;;
    *) exit 1 ;;
esac
"""
    else:
        tool = f"""[[ "$*" == "where python@3.11" ]] && printf '%s\\n' "{prefix}"\n"""
    write_executable(search_path / manager, tool)
    (checkout / "scripts/setup_core.py").write_text(
        "import json, os, sys\n"
        "print(json.dumps([os.getcwd(), os.environ['OPENAMIKA_CALLER_DIR'], "
        "os.environ['OPENAMIKA_CALLER_SHELL'], sys.argv[1:]]))\n", encoding="utf-8")
    args = ("--check", "--vision", "off", "--python", "/another path/python", "--cpu")
    result = run(checkout, SCRIPTS[0], *args, cwd=tmp_path, env={**os.environ, "PATH": str(search_path)})
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == [str(checkout), str(tmp_path), "bash", list(args)]


def test_setup_reports_missing_venv_and_check_can_still_run(checkout, search_path):
    fake_python(search_path / "python3.12", "3.12", has_venv=False)
    (checkout / "scripts/setup_core.py").write_text("print('checked')\n", encoding="utf-8")
    env = {**os.environ, "PATH": str(search_path)}
    unavailable = run(checkout, SCRIPTS[0], env=env)
    assert unavailable.returncode == 1
    assert "python3.12-venv" in unavailable.stderr and "Arch" in unavailable.stderr
    checked = run(checkout, SCRIPTS[0], "--check", env=env)
    assert checked.returncode == 0 and checked.stdout.strip() == "checked"


def test_setup_reports_missing_python_and_git(checkout, search_path):
    (checkout / "scripts/setup_core.py").touch()
    env = {**os.environ, "PATH": str(search_path)}
    missing_python = run(checkout, SCRIPTS[0], env=env)
    assert missing_python.returncode == 1
    assert "Python 3.11 (preferred) or 3.12 was not found" in missing_python.stderr
    assert "apt install" in missing_python.stderr and "uv python install 3.11" in missing_python.stderr
    (search_path / "git").unlink()
    missing_git = run(checkout, SCRIPTS[0], env=env)
    assert missing_git.returncode == 1 and "Git is required" in missing_git.stderr


def test_setup_read_only_and_python_override_flags_work_without_ambient_311_or_312(checkout, search_path):
    fake_python(search_path / "python3", "3.13", has_venv=False)
    (checkout / "scripts/setup_core.py").write_text(
        "import json, os, sys\nprint(json.dumps([os.environ['OPENAMIKA_FAKE_PYTHON'], sys.argv[1:]]))\n",
        encoding="utf-8")
    env = {**os.environ, "PATH": str(search_path)}
    default_run = run(checkout, SCRIPTS[0], env=env)
    assert default_run.returncode == 1
    assert "Python 3.11 (preferred) or 3.12 was not found" in default_run.stderr

    for args in (("--help",), ("-h",), ("--check",), ("--python", "/custom/python3.11"), ("--python=/custom/python3.11",)):
        result = run(checkout, SCRIPTS[0], *args, env=env)
        assert result.returncode == 0, (args, result.stderr)
        assert json.loads(result.stdout) == [str(search_path / "python3"), list(args)]

    # Without any system python on PATH, read-only flags still fall back to envs/brain/bin/python.
    (search_path / "python3").unlink()
    brain_python = checkout / "envs/brain/bin/python"
    brain_python.parent.mkdir(parents=True)
    fake_python(brain_python, "3.11", has_venv=False)
    fallback = run(checkout, SCRIPTS[0], "--check", env=env)
    assert fallback.returncode == 0, fallback.stderr
    assert json.loads(fallback.stdout) == [str(brain_python), ["--check"]]


@pytest.mark.parametrize("fallback", ["python3.12", "uv"])
def test_setup_skips_venvless_python311_for_working_candidate(checkout, search_path, tmp_path, fallback):
    fake_python(search_path / "python3.11", "3.11", has_venv=False)
    fake_python(search_path / "python3.12", "3.12", has_venv=True)
    expected = search_path / "python3.12"
    if fallback == "uv":
        managed = tmp_path / "uv python/bin/python3.11"
        managed.parent.mkdir(parents=True)
        fake_python(managed, "3.11", has_venv=True)
        write_executable(search_path / "uv", f"""
[[ "$*" == "python find --managed-python --no-python-downloads --no-project 3.11" ]] && printf '%s\\n' "{managed}"
""")
        expected = managed
    (checkout / "scripts/setup_core.py").write_text(
        "import os\nprint(os.environ['OPENAMIKA_FAKE_PYTHON'])\n", encoding="utf-8")
    result = run(checkout, SCRIPTS[0], env={**os.environ, "PATH": str(search_path)})
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == str(expected)


@pytest.mark.parametrize("setting", [None, "relative", "absolute"])
def test_start_runs_the_brain_interpreter_in_this_folder(checkout, tmp_path, setting):
    (checkout / "launch.py").write_text(
        "import json, os, sys\n"
        "print(json.dumps([sys.executable, os.getcwd(), os.environ['OPENAMIKA_PAUSE_ON_ERROR'], sys.argv[1:]]))\n",
        encoding="utf-8")
    default = checkout / "envs/brain/bin/python"
    custom = checkout / "custom interpreter/bin/python"
    for path in (default, custom):
        path.parent.mkdir(parents=True)
        path.symlink_to(sys.executable)
    configured = {"relative": str(custom.relative_to(checkout)), "absolute": str(custom)}
    settings = {} if setting is None else {"brain_python": configured[setting]}
    (checkout / "settings.json").write_text(json.dumps(settings), encoding="utf-8-sig")
    result = run(checkout, "start_openamika.sh", "--no-browser", cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == [str(default if setting is None else custom), str(checkout), "0", ["--no-browser"]]


def test_start_pet_script_is_executable_lf_and_valid_bash():
    script = ROOT / "start_openamika_pet.sh"
    raw = script.read_bytes()
    assert b"\r" not in raw, "start_openamika_pet.sh must use LF line endings"
    assert os.access(script, os.X_OK), "start_openamika_pet.sh must be executable"
    syntax = subprocess.run(["bash", "-n", str(script)], stdin=subprocess.DEVNULL, capture_output=True, text=True,
                            timeout=15)
    assert syntax.returncode == 0, syntax.stderr


@pytest.mark.parametrize("extra_args", [(), ("--check",), ("--no-browser", "--extra", "arg with spaces")])
def test_start_pet_forwards_pet_flag_and_extra_args(checkout, tmp_path, extra_args):
    (checkout / "launch.py").write_text(
        "import json, os, sys\nprint(json.dumps([os.getcwd(), sys.argv[1:]]))\n", encoding="utf-8")
    (checkout / "settings.json").write_text("{}", encoding="utf-8")
    default = checkout / "envs/brain/bin/python"
    default.parent.mkdir(parents=True)
    default.symlink_to(sys.executable)
    result = run(checkout, "start_openamika_pet.sh", *extra_args, cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == [str(checkout), ["--pet", *extra_args]]


SLEEPER = """import signal, sys, time
from pathlib import Path
signal.signal(signal.SIGTERM, signal.SIG_IGN if sys.argv[-1] == "stubborn" else lambda *_: sys.exit(0))
Path(sys.argv[-2] if sys.argv[-1] == "stubborn" else sys.argv[-1]).touch()
while True:
    time.sleep(0.1)
"""


@pytest.fixture
def process(tmp_path):
    children = []

    def start(args, cwd, stubborn=False):
        ready = tmp_path / f"ready-{len(children)}"
        argv = [sys.executable, *args, str(ready), *(["stubborn"] if stubborn else [])]
        child = subprocess.Popen(argv, cwd=cwd)
        children.append(child)
        until = time.monotonic() + 5
        while not ready.exists() and child.poll() is None and time.monotonic() < until:
            time.sleep(0.01)
        assert ready.exists(), argv
        return child, argv

    yield start
    for child in children:
        if child.poll() is None:
            child.kill()
        child.wait(timeout=5)


def proc_start(pid):
    _, _, fields = Path(f"/proc/{pid}/stat").read_bytes().rpartition(b") ")
    return int(fields.split()[19])


def boot_id():
    return Path("/proc/sys/kernel/random/boot_id").read_text(encoding="ascii").strip()


def write_instance(root, entries, current_boot=None):
    record = root / "logs/instance.json"
    record.parent.mkdir(exist_ok=True)
    payload = {
        "app": "OpenAmika",
        "boot_id": boot_id() if current_boot is None else current_boot,
        "processes": entries,
    }
    record.write_text(json.dumps(payload), encoding="utf-8")
    return record


def test_stop_selects_only_own_scripts_and_verified_service_records(checkout, process, tmp_path):
    shutil.copyfile(ROOT / "launch.py", checkout / "launch.py")
    (checkout / "brain").mkdir()
    (checkout / "brain/webui.py").write_text(SLEEPER, encoding="utf-8")
    other = tmp_path / "other checkout"
    (other / "brain").mkdir(parents=True)
    (other / "brain/webui.py").write_text(SLEEPER, encoding="utf-8")
    helper = tmp_path / "helper.py"
    helper.write_text(SLEEPER, encoding="utf-8")
    own, _ = process(["-X", "utf8", "brain/webui.py"], checkout)
    foreign, _ = process(["brain/webui.py"], other)
    unrelated, _ = process(["-c", SLEEPER, str(checkout / "brain/webui.py")], other)
    service, _ = process([str(helper)], other, stubborn=True)
    write_instance(checkout, [
        {"name": "tts", "pid": service.pid, "start": proc_start(service.pid)},
        {"name": "stale", "pid": unrelated.pid, "start": proc_start(unrelated.pid) - 1},
    ])
    checked = run(checkout, "stop_openamika.sh", "--check")
    assert checked.returncode == 1
    assert str(own.pid) in checked.stdout and str(service.pid) in checked.stdout
    assert str(foreign.pid) not in checked.stdout and str(unrelated.pid) not in checked.stdout
    assert own.poll() is None and service.poll() is None
    stopped = run(checkout, "stop_openamika.sh")
    assert stopped.returncode == 0, stopped.stderr
    assert own.wait(timeout=5) == 0
    assert service.wait(timeout=5) == -signal.SIGKILL
    assert foreign.poll() is None and unrelated.poll() is None
    assert not (checkout / "logs/instance.json").exists()
    assert run(checkout, "stop_openamika.sh", "--check").returncode == 0


def test_stop_ignores_a_stale_record_even_if_the_command_matches(checkout, process, tmp_path):
    shutil.copyfile(ROOT / "launch.py", checkout / "launch.py")
    helper = tmp_path / "generic-helper.py"
    helper.write_text(SLEEPER, encoding="utf-8")
    foreign, _ = process([str(helper)], tmp_path)
    write_instance(checkout, [{"name": "tts", "pid": foreign.pid, "start": proc_start(foreign.pid)}],
                   current_boot="00000000-0000-0000-0000-000000000000")
    stopped_boot = run(checkout, "stop_openamika.sh")
    assert stopped_boot.returncode == 0, stopped_boot.stderr
    assert "OpenAmika is not running." in stopped_boot.stdout
    assert foreign.poll() is None

    write_instance(checkout, [{"name": "tts", "pid": foreign.pid, "start": proc_start(foreign.pid) - 1}])
    stopped_start = run(checkout, "stop_openamika.sh")
    assert stopped_start.returncode == 0, stopped_start.stderr
    assert "OpenAmika is not running." in stopped_start.stdout
    assert not (checkout / "logs/instance.json").exists()
    assert foreign.poll() is None


def test_update_refuses_before_backing_up_or_running_git(checkout, process):
    shutil.copyfile(ROOT / "launch.py", checkout / "launch.py")
    (checkout / "brain").mkdir()
    (checkout / "brain/webui.py").write_text(SLEEPER, encoding="utf-8")
    child, _ = process(["brain/webui.py"], checkout)
    result = run(checkout, "update_openamika.sh")
    assert result.returncode == 1
    assert "Stop OpenAmika first" in result.stderr
    assert not (checkout / "backups").exists()
    assert child.poll() is None


def _git(cwd, *args):
    proc = subprocess.run(["git", "-c", "user.name=test", "-c", "user.email=test@example.invalid", *args],
                          cwd=cwd, capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    return proc.stdout


def _make_git_clone(tmp_path):
    origin, her = tmp_path / "origin", tmp_path / "her checkout"
    copy_scripts(origin)
    shutil.copyfile(ROOT / "launch.py", origin / "launch.py")
    (origin / "brain").mkdir()
    (origin / "brain/requirements.txt").write_text("first\n", encoding="utf-8")
    (origin / "scripts/MekaHime_Amika.manifest.json").write_text("{}\n", encoding="utf-8")
    (origin / "scripts/setup_core.py").write_text("print('core checked')\n", encoding="utf-8")
    (origin / "scripts/setup_tts.py").write_text("print('voice checked')\n", encoding="utf-8")
    (origin / ".gitignore").write_text("memory_f/\nsettings.json\nbackups/\n", encoding="utf-8")
    (origin / "tracked.txt").write_text("v1\n", encoding="utf-8")
    _git(tmp_path, "init", "-q", "-b", "main", "origin")
    _git(origin, "add", "-A")
    _git(origin, "commit", "-q", "-m", "initial")
    _git(tmp_path, "clone", "-q", "origin", her.name)
    (origin / "upstream.txt").write_text("new\n", encoding="utf-8")
    _git(origin, "add", "upstream.txt")
    _git(origin, "commit", "-q", "-m", "upstream change")
    (her / "memory_f").mkdir()
    (her / "memory_f/ledger.json").write_text('{"turns": 1}', encoding="utf-8")
    return origin, her


def test_update_reports_backup_when_settings_json_is_malformed(tmp_path):
    origin, her = _make_git_clone(tmp_path)
    (her / "settings.json").write_text("{not valid json", encoding="utf-8")
    result = run(her, "update_openamika.sh")
    assert result.returncode == 1, result.stdout + result.stderr
    backup, = (her / "backups").glob("update-*.zip")
    assert f"Backed up her memory and your settings: {backup}" in result.stdout
    assert "Could not read settings.json" in result.stderr
    assert f"Git updated, but setup needs attention. Her memory backup: {backup}" in result.stderr
    assert _git(her, "rev-parse", "HEAD") == _git(origin, "rev-parse", "HEAD")


@pytest.mark.parametrize("has_previous_stash", [False, True])
def test_update_stops_before_pulling_when_git_stash_saves_nothing(tmp_path, has_previous_stash):
    origin, her = _make_git_clone(tmp_path)
    (her / "settings.json").write_text(json.dumps({"brain_python": sys.executable}), encoding="utf-8")
    existing_stash = ""
    if has_previous_stash:
        (her / "tracked.txt").write_text("prior stash\n", encoding="utf-8")
        _git(her, "stash", "push", "-m", "existing user stash")
        existing_stash = _git(her, "rev-parse", "refs/stash").strip()
    (her / "tracked.txt").write_text("local edit\n", encoding="utf-8")
    before = _git(her, "rev-parse", "HEAD")

    shim_dir = tmp_path / "git-shim"
    shim_dir.mkdir()
    real_git = shutil.which("git")
    write_executable(shim_dir / "git", f"""
if [[ ${{1:-}} == stash && ${{2:-}} == push ]]; then
    printf '%s\\n' 'No local changes to save'
    exit 0
fi
exec "{real_git}" "$@"
""")
    env = {**os.environ, "PATH": f"{shim_dir}{os.pathsep}{os.environ.get('PATH', '')}"}
    result = run(her, "update_openamika.sh", env=env)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "Git did not save a new stash. The update stopped before pulling." in result.stderr
    assert _git(her, "rev-parse", "HEAD") == before
    assert len(list((her / "backups").glob("update-*.zip"))) == 1
    if has_previous_stash:
        assert _git(her, "rev-parse", "refs/stash").strip() == existing_stash
    else:
        assert _git(her, "stash", "list") == ""
