"""T-42 item 6 (U5): the core imports under a real Python 3.9, the lab's Maya 2023 interpreter.

`import asrp_core` alone imports nothing but the package's __init__ and passes even before the fix; the failure the
card names is in tetmesh.py (`float | None` in a dataclass, evaluated when the class is made: TypeError on 3.9). So
the check imports asrp_core AND asrp_core.tetmesh, from this checkout's src/, in a throwaway 3.9 environment that
has only numpy (`uv run --no-project --python 3.9 --with numpy<2.1`; numpy 2.0 is the last line for 3.9).

When no 3.9 interpreter can be had on this machine, or uv cannot set up the environment, the test skips with
NOT VERIFIED; a 3.9 that starts and then fails to import is a failure.
"""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
CODE = ("import sys\n"
        "print('PYTHON', '.'.join(map(str, sys.version_info[:3])), flush=True)\n"
        "import asrp_core\n"
        "import asrp_core.tetmesh\n"
        "print('IMPORTED', asrp_core.tetmesh.__file__)\n")


def run_39(offline: bool) -> subprocess.CompletedProcess:
    uv = shutil.which("uv")
    env = {k: v for k, v in os.environ.items() if k not in ("VIRTUAL_ENV", "PYTHONHOME", "UV_PROJECT_ENVIRONMENT")}
    env["PYTHONPATH"] = str(REPO / "src")
    cmd = [uv, "run", "--no-project", "--python", "3.9", "--with", "numpy<2.1", *(["--offline"] if offline else []),
           "python", "-c", CODE]
    return subprocess.run(cmd, cwd=REPO, env=env, capture_output=True, text=True, encoding="utf-8", timeout=600)


def test_asrp_core_and_tetmesh_import_under_python_3_9():
    if shutil.which("uv") is None:
        pytest.skip("NOT VERIFIED: uv is not on PATH, so no Python 3.9 environment can be made")
    found = subprocess.run([shutil.which("uv"), "python", "find", "3.9"], capture_output=True, text=True,
                           encoding="utf-8")
    if found.returncode != 0:
        pytest.skip("NOT VERIFIED: no Python 3.9 on this machine (`uv python find 3.9`; `uv python install 3.9` adds one)")
    done = run_39(offline=True)
    if "PYTHON 3.9" not in done.stdout:  # numpy for 3.9 not in uv's cache yet: let uv fetch it
        done = run_39(offline=False)
    if "PYTHON 3.9" not in done.stdout:
        pytest.skip(f"NOT VERIFIED: uv could not set up a Python 3.9 environment with numpy: {done.stderr[-600:]}")
    assert done.returncode == 0 and "IMPORTED" in done.stdout, done.stdout + done.stderr[-2000:]
    assert str(REPO / "src") in done.stdout  # this checkout's code, not an installed copy
