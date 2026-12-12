"""T-57: a session made under policy `asrp-session-checks/1` must keep reading, exporting and auditing the same after
the policy table gains /2 (card T-57 起步约束, sessions-and-results 第 1 节“格式升级”, DESIGN 8 P1-16).

The fixture `tests/fixtures/t57/session_v1/` was made BEFORE any T-57 code or dependency change, by the program of
`main` at 946fc93 (synthetic 4x4x4 cube scene of tests/t47_session.py, the stand-in solver, one `session advance` of the
root segment with a pushed free node, so the run carries a real `volume_ratio_out_of_range` warning with ratios above
2.0). The expected outputs are the files that program printed then; they are not recomputed from the code under test.
`session.zip` holds the session folder (a zip because `.gitignore` ignores a folder called `build/`).

Heavy-free: no solver is started; every command reads the files. Deep audit pins NumPy (`attempt.json`).
"""

import hashlib
import json
import zipfile
from pathlib import Path

import c02_support as c
import numpy as np
import pytest

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "t57" / "session_v1"
EXPECTED = FIXTURE / "expected"


@pytest.fixture(scope="module")
def state(tmp_path_factory) -> Path:
    root = tmp_path_factory.mktemp("session_v1") / "session"
    with zipfile.ZipFile(FIXTURE / "session.zip") as z:
        z.extractall(root)
    (only,) = (root / "states").iterdir()
    return only


def expected(name: str) -> str:
    return (EXPECTED / name).read_text(encoding="utf-8")


def same_json(proc, name: str):
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    assert json.loads(proc.stdout) == json.loads(expected(name))
    assert proc.stdout.strip() == expected(name).strip()  # and the same bytes of the one JSON line


def test_the_fixture_is_a_v1_session_with_a_real_volume_warning(state):
    """Guards the fixture itself: if it were rebuilt under another policy or without the warning, every test below
    would prove nothing."""
    session = json.loads((state.parent.parent / "session.json").read_bytes())
    identity = json.loads((state / "state.json").read_bytes())["identity"]
    assert session["policy"] == identity["policy"] == "asrp-session-checks/1"
    results = json.loads((state / "results.json").read_bytes())
    assert {"path": "checks.json", "format": "asrp-session-checks/1"}.items() <= next(
        e for e in results["evidence"] if e["path"] == "checks.json").items()
    checks = json.loads((state / "checks.json").read_bytes())
    (warning,) = [w for w in checks["warnings"] if w["code"] == "volume_ratio_out_of_range"]
    assert warning["count"] >= 1 and max(e["ratio"] for e in warning["examples"]) > 2.0
    assert "volume_ratio_out_of_range" in [w["code"] for w in results["status"]["warnings"]]


def test_results_inspect_prints_what_the_v1_program_printed(state):
    same_json(c.cli("results", "inspect", state), "results_inspect.json")


def test_the_numpy_pin_of_the_deep_audit_still_matches_the_fixture(state):
    """DESIGN 8 P1-16: deep audit refuses a session made under another NumPy. `uv add libigl scipy` must not move
    NumPy; if it does this test goes red on purpose: report it, do not edit the fixture."""
    recorded = json.loads((state / "attempt.json").read_bytes())["numpy_version"]
    assert recorded == np.__version__ == "2.5.4"


def test_deep_audit_replays_the_v1_session_and_prints_what_the_v1_program_printed(state):
    proc = c.cli("results", "inspect", "--deep", state)
    if json.loads((state / "attempt.json").read_bytes())["numpy_version"] != np.__version__:
        err = c.error(proc)  # the pin works as designed; the test above says it is a change to report
        assert err["code"] == "unsupported" and err["at"] == "attempt.json#/numpy_version", err
        return
    same_json(proc, "results_inspect_deep.json")


def test_export_state_writes_the_files_the_v1_program_wrote(state, tmp_path):
    out = tmp_path / "export"
    same_json(c.cli("results", "export-state", state, "--out", out), "export_state.json")
    tree = {p.relative_to(out).as_posix(): [p.stat().st_size, hashlib.sha256(p.read_bytes()).hexdigest()]
            for p in sorted(out.rglob("*")) if p.is_file()}
    want = json.loads(expected("export_tree.json"))
    assert len(want) == 20 and tree == want


def test_a_tampered_fixture_state_is_refused(state, tmp_path):
    """The comparison above can fail: one flipped byte in checks.json must not inspect cleanly."""
    import shutil

    copy = tmp_path / "state"
    shutil.copytree(state, copy)
    data = bytearray((copy / "checks.json").read_bytes())
    data[len(data) // 2] ^= 0x01
    (copy / "checks.json").write_bytes(bytes(data))
    proc = c.cli("results", "inspect", copy)
    assert proc.returncode != 0 and json.loads(proc.stderr.strip().splitlines()[-1])["code"] in (
        "digest_mismatch", "invalid")
