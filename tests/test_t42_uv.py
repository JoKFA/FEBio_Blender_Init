"""T-42 item 7 (U4): `asrp doctor` checks for uv, and the panel's `uv run` carries `--no-sync`.

Doctor: run as a command with an environment in which uv cannot be found: PATH holds only the Windows system folder,
no UV* variables (uv sets UV when it starts a process), and the user folders a lookup might try point at an empty
folder. Then doctor must fail (exit code 1) with a check about uv in error. With the normal environment of this
test run (started by uv, so uv exists) that check must be ok.

Panel: the add-on's command builder (blender_addon/asrp_blender/session.py, plain Python without bpy, so it is
loaded here from its file) must put `--no-sync` on `uv run` before the `asrp` command, so a first Run on a new
machine does not try to sync (go online). Every core call of the panel (Run, Open asset, Check backend) goes
through this builder.
"""

import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]


def doctor(env: dict) -> tuple[int, list[dict], str]:
    done = subprocess.run([sys.executable, "-B", "-m", "asrp_core.cli", "doctor", "--json"], cwd=REPO, env=env,
                          capture_output=True, text=True, encoding="utf-8", timeout=120)
    try:
        checks = json.loads(done.stdout)
    except ValueError:
        checks = []
    return done.returncode, checks, done.stdout + done.stderr


def uv_checks(checks: list[dict]) -> list[dict]:
    """The checks whose name has the word uv (any wording around it)."""
    return [c for c in checks if "uv" in re.findall(r"[a-z0-9]+", str(c.get("name", "")).lower())]


def no_uv_env(tmp_path: Path) -> dict:
    empty = tmp_path / "home"
    empty.mkdir()
    system = os.environ.get("SystemRoot", r"C:\Windows")
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(("UV", "ASRP_"))}
    env.update(PATH=str(Path(system) / "System32"), USERPROFILE=str(empty), HOME=str(empty),
               LOCALAPPDATA=str(empty), APPDATA=str(empty), XDG_BIN_HOME=str(empty), CARGO_HOME=str(empty))
    env["PYTHONPATH"] = str(REPO / "src") + os.pathsep + str(REPO / "tools")
    return env


def test_the_stripped_environment_really_has_no_uv(tmp_path):
    """The helper: in that environment a PATH lookup finds no uv."""
    env = no_uv_env(tmp_path)
    found = subprocess.run([sys.executable, "-c", "import shutil; print(shutil.which('uv'))"], env=env,
                           capture_output=True, text=True, encoding="utf-8")
    assert found.stdout.strip() == "None", found.stdout + found.stderr
    assert shutil.which("uv") is not None  # control: this test run itself has uv


def test_doctor_fails_without_uv(tmp_path):
    code, checks, text = doctor(no_uv_env(tmp_path))
    assert checks, f"doctor printed no JSON: {text}"
    found = uv_checks(checks)
    assert found, f"doctor has no check about uv: {[c.get('name') for c in checks]}"
    assert all(c["status"] == "error" for c in found), found
    assert code == 1, text


def test_doctor_finds_uv_when_it_is_there():  # guard for the check itself
    env = {k: v for k, v in os.environ.items() if not k.startswith("ASRP_")}
    _, checks, text = doctor(env)
    found = uv_checks(checks)
    assert found and all(c["status"] == "ok" for c in found), text


def load_session():
    path = REPO / "blender_addon" / "asrp_blender" / "session.py"
    spec = importlib.util.spec_from_file_location("t42_asrp_session", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_panels_uv_run_has_no_sync(monkeypatch):
    if shutil.which("uv") is None:
        pytest.skip("NOT VERIFIED: uv is not on PATH; the panel's command cannot be built")
    monkeypatch.setenv("ASRP_PROJECT", str(REPO))
    session = load_session()
    for args in (("run", "scene.json", "trajectory.json", "--runs-dir", "runs"), ("doctor", "--json"),
                 ("import-asset", "a", "b")):
        cmd = session.core_command(*args)
        assert Path(cmd[0]).stem.lower() == "uv" and cmd[1] == "run", cmd
        assert "--no-sync" in cmd, cmd
        assert cmd.index("--no-sync") < cmd.index("asrp"), cmd  # an option of uv run, not of asrp
        assert cmd[cmd.index("asrp") + 1:] == list(args), cmd
    assert session.RunSession().launcher is session.core_command  # the Run button uses this builder
