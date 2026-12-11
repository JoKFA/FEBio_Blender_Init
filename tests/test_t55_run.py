"""T-55 plain run (ADR-66 point 1; store-and-results-interface.md 2.4): `asrp run REVISION SEGMENT --store STORE
--profile PROFILE` is `session create`, `session advance --parent root`, `results export-state` in one command.
Synthetic scene and stand-in solver of tests/t47_session.py. Waits for: the run synopsis (today `run` takes SCENE
TRAJECTORY and has no --profile)."""

import json
import re
import uuid
from pathlib import Path

import c02_support as c
import pytest
import t47_session as ts
import test_t55_support as sup

LEAF = re.compile(r"s[0-9a-f]{5}")
KEYS = {"session", "session_id", "state_id", "results", "results_sha256", "export", "export_sha256", "warnings"}


def plain_run(w, runs: Path, *more, segment=None, revision=None, store=None, profile=None, env=None):
    args = ["run", revision or w.revision, segment or w.seg["root"], "--store", store or w.store,
            "--profile", profile or w.profile, "--runs-dir", runs, "--threads", "1", *more]
    return c.cli(*args, extra_env=env or w.env)


def where(value, session: Path) -> Path:
    """A path the JSON gives: absolute, or relative to the session folder (the page says only 'path')."""
    p = Path(value)
    return p if p.is_absolute() else session / p


@pytest.fixture(scope="module")
def w(tmp_path_factory):
    return sup.world(tmp_path_factory)


@pytest.fixture(scope="module")
def runs(w):
    runs = sup.short(w, "r")
    manual = ts.session(w, "manual", chain=("root",))
    exported = sup.short(w, "x")
    exp = c.ok(c.cli("results", "export-state", sup.results_path(manual, "root"), "--out", exported))
    proc = plain_run(w, runs)
    out = c.ok(proc)
    return w, runs, proc, out, manual, exported, exp


def test_the_synopsis_gives_one_json_with_the_listed_keys_and_a_session_leaf_of_s_and_five_hex(runs):
    w, root, proc, out, *_ = runs
    assert set(out) == KEYS and out["warnings"] == []  # a wrong implementation printing only the state fails here
    session = Path(out["session"])
    session = session if session.is_absolute() else c.REPO / session
    assert session.parent.resolve() == root.resolve() and LEAF.fullmatch(session.name), session
    assert len(str(session.resolve())) <= 100
    assert str(uuid.UUID(out["session_id"])) == out["session_id"]
    assert json.loads((session / "session.json").read_bytes())["session_id"] == out["session_id"]  # leaf != id
    results, export = where(out["results"], session), where(out["export"], session)
    assert results.is_file() and results.parent.name == out["state_id"] and results.parent.parent.name == "states"
    assert export.is_file() and export.parent.parent == session and export.parent.name == "export"
    # the digests are those `results inspect` accepts as --expect-sha256, for the live state and for the package
    assert c.ok(c.cli("results", "inspect", results, "--expect-sha256", out["results_sha256"]))["subject"][
        "state_id"] == out["state_id"]
    assert c.ok(c.cli("results", "inspect", export, "--expect-sha256", out["export_sha256"]))["subject"][
        "kind"] == "session_state_export"
    assert (session / "current.json").is_file() and json.loads(proc.stdout) == out  # stdout is exactly that one object


def test_plain_run_equals_create_advance_export_by_hand(runs):
    """What plain run must equal: same effective input, same arrays and checks, same exported package, same identity
    except the session. A run that forgot the profile's start id, the default substeps or the export step differs."""
    w, root, proc, out, manual, exported, exp = runs
    session = where(out["session"], c.REPO)
    live, hand = session / "states" / out["state_id"], ts.sd(manual, "root")
    def names(d):
        return sorted(p.relative_to(d).as_posix() for p in d.rglob("*") if p.is_file() and "cache" not in p.parts)

    assert names(live) == names(hand) and any(n.endswith(".npy") for n in names(live))
    for n in names(live):
        if n.endswith((".npy", "input.json", "segment.json", "samples.json", "output_plan.json", "model.feb", "checks.json", "positions.txt")):
            assert (live / n).read_bytes() == (hand / n).read_bytes(), n
    a, b = (json.loads((d / "state.json").read_bytes())["identity"] for d in (live, hand))
    assert a.pop("session_id") == out["session_id"] and b.pop("session_id") == manual.id and a == b
    package = where(out["export"], session).parent
    assert sorted(p.relative_to(package).as_posix() for p in package.rglob("*.npy")) == sorted(
        p.relative_to(exported).as_posix() for p in exported.rglob("*.npy"))
    for p in exported.rglob("*.npy"):
        assert (package / p.relative_to(exported)).read_bytes() == p.read_bytes()
    assert exp["state_id"] != out["state_id"]  # two sessions, two identities: the equality above is not identity


def test_two_runs_into_one_folder_make_two_sessions(runs):
    w, root, _, out, *_ = runs
    again = c.ok(plain_run(w, root))
    assert again["session"] != out["session"] and again["session_id"] != out["session_id"]
    assert sorted(p.name for p in root.iterdir() if p.is_dir()) == sorted(
        [Path(out["session"]).name, Path(again["session"]).name])
    assert all(LEAF.fullmatch(p.name) for p in root.iterdir())


BAD = {"wrong_store_id": "store_mismatch", "no_store": "missing", "no_segment": "missing",  # case: documented code
       "no_profile_file": "missing", "segment_format": "unsupported_format", "child_as_root": "invalid",
       "bad_revision": "invalid", "runs_in_store": "invalid", "runs_non_ascii": "invalid", "runs_too_long": "invalid"}


@pytest.mark.parametrize("case", sorted([*BAD, "no_profile"]))
def test_refusals_leave_no_result_and_name_the_documented_code(w, case):
    runs_dir, more, kw = sup.short(w, "q"), [], {}
    if case == "no_profile":
        proc = c.cli("run", w.revision, w.seg["root"], "--store", w.store, "--runs-dir", runs_dir, extra_env=w.env)
        sup.refusal(proc, "usage", 2)
        return
    if case == "wrong_store_id":
        more = ["--expect-store-id", str(uuid.uuid4())]
    elif case == "no_store":
        kw["store"] = w.tmp / "nowhere"
    elif case == "no_segment":
        kw["segment"] = w.tmp / "nowhere.json"
    elif case == "no_profile_file":
        kw["profile"] = w.tmp / "nowhere.json"
    elif case == "segment_format":
        kw["segment"] = ts.seg(w, "fmt", {**ts.root_doc(), "format": "asrp-segment/9"})
    elif case == "child_as_root":
        kw["segment"] = w.seg["a"]
    elif case == "bad_revision":
        kw["revision"] = "ABC"
    elif case == "runs_in_store":
        runs_dir = w.store / "runs"
    elif case == "runs_non_ascii":
        runs_dir = runs_dir / "唇"
    elif case == "runs_too_long":
        runs_dir = runs_dir / ("x" * 90)
    proc = plain_run(w, runs_dir, *more, **kw)
    sup.refusal(proc, BAD[case])
    assert not list(runs_dir.rglob("export")) and not list(runs_dir.rglob("results.json"))
