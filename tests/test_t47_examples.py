"""T-47 slice 5: the session examples in docs/architecture/examples/t47 (captured from the real CLI and FEBio 4.13) agree
with each other and with the page (store-and-results-interface.md 2.9, 2.10, 3.1, 3.2). Expected relations come from the
page: state_id is the SHA-256 of the canonical identity, a child names its parent, the seam refusal names the parent's
end value, export-state repeats the source digest, every output shown on the page is the captured one. The judge is
shown to fail on a copy with one thing changed. Also pinned: `results export-state` accepts a relative `--out`.
"""

import copy
import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path

import c02_support as c
import pytest

EXAMPLES = Path(__file__).resolve().parents[1] / "docs" / "architecture" / "examples" / "t47"
PAGE = Path(__file__).resolve().parents[1] / "docs" / "architecture" / "store-and-results-interface.md"
FILES = ("root_gravity.json", "child_move.json", "child_bad.json", "session.json", "state.json", "results.json",
         "session-create.stdout.json", "advance-root.stdout.json", "advance-child.stdout.json",
         "advance-refusal.stderr.json", "clear-archive.stdout.json", "export-state.stdout.json")
IDENTITY = {"version", "scene", "session_id", "parent_state_id", "build_id", "input_sha256", "settings_sha256",
            "output_plan_sha256", "policy"}  # G-39: the identity names its scene


def sha_canonical(value) -> str:
    return hashlib.sha256(c.canonical(value)).hexdigest()


def load(folder: Path) -> dict:
    return {name: json.loads((folder / name).read_bytes()) for name in FILES}


def agree(x: dict, page: str, raw_segments: dict[str, bytes]) -> None:
    root, child, bad = x["root_gravity.json"], x["child_move.json"], x["child_bad.json"]
    session, state, results = x["session.json"], x["state.json"], x["results.json"]
    create, a, b = x["session-create.stdout.json"], x["advance-root.stdout.json"], x["advance-child.stdout.json"]
    refusal, clear, export = x["advance-refusal.stderr.json"], x["clear-archive.stdout.json"], x["export-state.stdout.json"]
    # 3.1: the segments chain on absolute frames; the root settles under gravity
    for doc in (root, child, bad):
        assert doc["format"] == "asrp-segment/1" and doc["fps"] == root["fps"]
    assert root["start_frame"] == 0 and root["initialization"]["kind"] == "gravity"
    assert child["start_frame"] == root["end_frame"] and bad["start_frame"] == child["end_frame"]
    assert "initialization" not in child and "initialization" not in bad
    # session create and session.json (2.9, 3.2)
    assert session["format"] == "asrp-session/1" and session["build"] == "build/build.json"
    assert (create["session_id"], create["build_id"]) == (session["session_id"], session["build_id"])
    assert (create["revision"], create["store_id"]) == (session["scene"]["revision"], session["scene"]["store_id"])
    # the two published states (3.2: state_id = sha256 of the canonical nine-field identity, scene included, G-39)
    assert a["parent_state_id"] is None and a["session_id"] == b["session_id"] == session["session_id"]
    assert b["parent_state_id"] == a["state_id"] != b["state_id"]
    assert set(state["identity"]) == IDENTITY and state["format"] == "asrp-session-state/1"
    assert sha_canonical(state["identity"]) == b["state_id"]
    ident = state["identity"]
    assert (ident["parent_state_id"], ident["session_id"], ident["build_id"]) == (a["state_id"], session["session_id"],
                                                                                   session["build_id"])
    assert ident["policy"] == session["policy"] == "asrp-session-checks/1" and ident["version"] == 1
    assert ident["scene"] == session["scene"] == {"format": "asrp-scene/2", "store_id": create["store_id"],
                                                   "revision": create["revision"]}  # G-39
    for out in (a, b):
        assert out["results"] == f"states/{out['state_id']}/results.json" and out["reused"] is False
    # the child's results manifest (3.2: 11 top keys, 9 subject keys; the digest is of the canonical bytes)
    assert sha_canonical(results) == b["results_sha256"]
    assert len(results) == 11 and len(results["subject"]) == 9, (sorted(results), sorted(results["subject"]))
    sub = results["subject"]
    assert (sub["kind"], sub["continuable"], sub["absent_reason"]) == ("session_state", True, None)
    assert (sub["state_id"], sub["session_id"], sub["parent_state_id"], sub["build_id"]) == (
        b["state_id"], session["session_id"], a["state_id"], session["build_id"])
    assert sub["id"] == f"session-state.{b['state_id']}"
    evidence = {e["path"]: e for e in results["evidence"]}
    assert evidence["state.json"]["sha256"] == sha_canonical(state)
    assert evidence["segment.json"]["sha256"] == hashlib.sha256(raw_segments["child_move.json"]).hexdigest()
    # the seam refusal names the parent's end value (3.1) and the row of the refused file
    assert (refusal["code"], refusal["at"]) == ("invalid", "child_bad.json#/landmarks/lm_a/0")
    assert refusal["expected"] == child["landmarks"]["lm_a"][-1] and refusal["actual"] == bad["landmarks"]["lm_a"][0]
    assert refusal["expected"] != refusal["actual"]
    # clear-archive of the root, export-state of the child (2.9, 2.10)
    assert clear == {"removed": True, "session_id": session["session_id"], "state_id": a["state_id"]}
    assert export["source_results_sha256"] == b["results_sha256"] and export["state_id"] == b["state_id"]
    assert export["manifest"] == "results.json" and export["results_sha256"] != b["results_sha256"]
    # what the page shows is what was captured
    for out in (create, a, b, refusal, clear, export):
        assert c.canonical(out).decode("utf-8") in page, out
    for name in ("root_gravity.json", "child_move.json", "child_bad.json"):
        assert f"--segment {name}" in page, name


def test_the_session_examples_are_real_and_agree_with_each_other_and_the_page():
    raw = {n: (EXAMPLES / n).read_bytes() for n in ("root_gravity.json", "child_move.json", "child_bad.json")}
    agree(load(EXAMPLES), PAGE.read_text(encoding="utf-8"), raw)


@pytest.mark.parametrize("change", ["state_parent", "page_output"])
def test_the_example_judge_fails_on_a_copy_with_one_thing_changed(change):
    x = copy.deepcopy(load(EXAMPLES))
    page = PAGE.read_text(encoding="utf-8")
    raw = {n: (EXAMPLES / n).read_bytes() for n in ("root_gravity.json", "child_move.json", "child_bad.json")}
    if change == "state_parent":
        x["state.json"]["identity"]["parent_state_id"] = "0" * 64
    else:
        page = page.replace(c.canonical(x["clear-archive.stdout.json"]).decode("utf-8"), "")
    with pytest.raises(AssertionError):
        agree(x, page, raw)


def test_export_state_accepts_a_relative_out_folder(tmp_path):
    """2.10: a relative `--out` is taken from the working folder (it was refused as "File resolves outside the scene
    root" while the absolute folder worked)."""
    import t47_session as ts

    v1 = ts.make_v1(tmp_path / "v1", holds="hanging")
    store = tmp_path / "store"
    revision = ts.migrate(v1["folder"], store)
    env = ts.standin(tmp_path / "standin")
    session = tmp_path / "s"
    c.ok(ts.create(revision, store, session, env, profile=ts.write_profile(tmp_path)))
    root = ts.segment(0, 3, initialization={"kind": "gravity", "settle_until_frame": 3})
    spec = ts.spec_env(env, tmp_path / "specs", {"sag": ts.expected_sag_mm(v1) * ts.K})
    out = c.ok(ts.advance(session, "root", ts.write_segment(tmp_path, "root.json", root), spec))
    target = ts.state_dir(session, out["state_id"]) / "results.json"
    absolute = c.ok(c.cli("results", "export-state", target, "--out", tmp_path / "abs"))  # the control
    assert absolute["source_results_sha256"] == out["results_sha256"]
    work = tmp_path / "work"
    work.mkdir()
    proc = subprocess.run([sys.executable, "-m", "asrp_core.cli", "results", "export-state", str(target), "--out",
                           "rel"], cwd=work, capture_output=True, text=True, encoding="utf-8")
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout) == absolute
    assert (work / "rel" / "results.json").read_bytes() == (tmp_path / "abs" / "results.json").read_bytes()
    shutil.rmtree(work / "rel")
