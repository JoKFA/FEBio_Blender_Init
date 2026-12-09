"""T-47 slice 3 judge tests: the transaction side of a session (fast tier, synthetic scene, stand-in solver).

Written before the code by someone who does not write it. Slice 2 (tests/test_t47_session.py) judged that `session
create` and `session advance` compute and publish the right numbers; this file judges that they do it safely: one writer,
reuse of an identical request, forks, kill and failure safety, the two publication steps, clear-archive, reading a state
back and carrying it away (`results export-state`), strict readers without the modules a later card deletes, the locked
environment, and the refusals of `session create`.

Sources of every expected value: docs/architecture/store-and-results-interface.md 2.5, 2.6, 2.9, 2.10, 3.2 and 4;
docs/architecture/sessions-and-results.md 1 to 3; ADR-49, ADR-50, ADR-52; docs/tasks/T-47.md acceptance 2 to 4 and the
dated changes (6); RULINGS A-2, A-5, A-7, A-9, A-12, R-9 to R-11 and the list after A-14; GAP_RULINGS G-1 to G-17. Hand
arithmetic (the playback frames, the hand table of tests/test_t47_session.py) for numbers; never the code's output.

The scene is tests/t47_session.py's hanging cube with the slice 3 extra: an unattached prescribed `lid` driven by
`lid_drive`, which the build gives no solver body, so moving it changes no curve sent to FEBio (the "rigid surface that
has no solver curve" of 3.2). The solver is tests/t47_standin.py, which can hang until killed (mid-run, or after a
continuation's first archive write). Killing is `taskkill /T /F` on the real `asrp` process tree.

Readings I chose where the pages leave a detail open (each named where it is used):
- the second writer's request may be new or identical to a published one: both are writers (2.9: an identical request
  moves current.json, which only a writer does), so both are refused with `session_busy`;
- "a state published while the pointer still names the old one" is made two ways: by holding current.json open in this
  process (Windows refuses to replace a file that another handle holds without delete sharing), which the page's `io`
  row describes; and by putting current.json's old bytes back after a success, the exact end state of a kill between the
  two steps;
- a damaged published state with the same identity is refused as `digest_mismatch` (2.9 table: "已存在的同身份状态 ...
  与已封存成员摘要不符"); I damage a stream array, which the manifest names by digest;
- an exported package keeps the five evidence files and every array byte for byte (2.10 "字节不变" for arrays; the
  evidence files are copied, so I hold them to the same);
- the playback receipt's `first_row` (2.6, G-12) is checked when the receipt has it; the stream's own `first_row` in
  the manifest must be 0 in every case.
"""

import json
import re
import shutil
import time
from pathlib import Path

import c02_support as c
import numpy as np
import pytest
import t47_session as ts
import t47_standin as sti
import test_t46_without_v1 as nov1
import test_t47_session as s2

ROOT_END, A_END, B_END = s2.ROOT_END, s2.A_END, s2.B_END
HEX64 = re.compile(r"[0-9a-f]{64}")


class World:
    pass


class Session:
    def __init__(self, path: Path, created: dict):
        self.path, self.created, self.states = Path(path), created, {}

    @property
    def id(self) -> str:
        return self.created["session_id"]


# --- helpers ------------------------------------------------------------------------------------------------------------


def journal_env(w, tag: str, base: dict | None = None, **spec):
    w.counter += 1
    name = f"{w.counter:03d}_{tag}"
    folder = w.tmp / "journals" / name
    env = ts.spec_env(base or w.env, w.tmp / "specs", {"journal": str(folder), "sag": w.sag, **spec}, name)
    return env, folder


def calls(folder: Path) -> list[dict]:
    return s2.calls(folder)


def seg(w, tag: str, doc) -> Path:
    w.counter += 1
    return ts.write_segment(w.tmp / "segments", f"{w.counter:03d}_{tag}.json", doc)


def advance(w, s: Session, parent: str, segment: Path, tag: str, *more, base=None, timeout=600, **spec):
    env, folder = journal_env(w, tag, base=base, **spec)
    return ts.advance(s.path, parent, segment, env, *more, timeout=timeout), folder


def advance_ok(w, s: Session, parent: str, segment: Path, tag: str, *more, **kw):
    proc, folder = advance(w, s, parent, segment, tag, *more, **kw)
    assert proc.returncode == 0, (tag, proc.stdout, proc.stderr)
    assert proc.stderr == ""
    return c.ok(proc), folder


def session(w, tag: str, chain=("root", "a"), *, store: Path | None = None, env: dict | None = None,
            threads: int = 1, more=()) -> Session:
    w.counter += 1
    path = w.tmp / "s" / f"{w.counter:03d}"  # short: 2.9 refuses an --out longer than 100 characters
    created = c.ok(ts.create(w.revision, store or w.store, path, env or w.env, profile=w.profile, threads=threads,
                             more=more))
    s = Session(path, created)
    parent = "root"
    for name in chain:
        out, _ = advance_ok(w, s, parent, w.seg[name], f"{tag}_{name}")
        s.states[name] = out["state_id"]
        parent = out["state_id"]
    return s


def sd(s: Session, state: str) -> Path:
    return ts.state_dir(s.path, s.states.get(state, state))


def names(s: Session) -> list[str]:
    root = s.path / "states"
    return sorted(p.name for p in root.iterdir()) if root.is_dir() else []


def pointer(s: Session) -> bytes:
    return (s.path / "current.json").read_bytes()


def manifest(folder: Path) -> dict:
    return json.loads((Path(folder) / "results.json").read_bytes())


def files_under(folder: Path) -> list[Path]:
    return [p for p in Path(folder).rglob("*") if p.is_file()] if Path(folder).is_dir() else []


def tree_without_cache(folder: Path) -> dict[str, bytes]:
    return {k: v for k, v in ts.tree(folder).items() if not k.startswith("cache/")}


def clear(s: Session, state: str, env: dict | None = None):
    return c.cli("session", "clear-archive", s.path, "--state", s.states.get(state, state), extra_env=env)


def tissue_stream(m: dict, w, layer: str) -> dict:
    (found,) = [x for x in m["streams"] if x["object_id"] == w.ids[ts.TISSUE] and x["layer"] == layer and x["available"]]
    return found


def export_playback(results: Path, stream: dict, out: Path, *more, env=None):
    return c.cli("results", "export-playback", results, "--object", stream["object_id"], "--surface",
                 stream["surface_id"], "--layer", stream["layer"], "--out", out, *more, extra_env=env)


def settings_sha(session_path: Path, interpolation: str) -> str:
    """3.2 / G-8: sha256(canonical({"solver_settings": session.json#/solver_settings, "segment_settings": ...}))."""
    solver = json.loads((Path(session_path) / "session.json").read_bytes())["solver_settings"]
    return ts.sha(c.canonical({"solver_settings": solver,
                               "segment_settings": {"interpolation": interpolation, "smooth_samples_per_substep": 4}}))


def identity(s: Session, state: str) -> dict:
    return json.loads((sd(s, state) / "state.json").read_bytes())["identity"]


def reverse_keys(value):
    """The same JSON value with every object's keys in reverse order (a reformatted file, same content)."""
    if isinstance(value, dict):
        return {k: reverse_keys(value[k]) for k in sorted(value, reverse=True)}
    if isinstance(value, list):
        return [reverse_keys(v) for v in value]
    return value


def unchanged(s: Session, snaps: dict, ptr: bytes, listing: list[str]) -> None:
    """The parent's (and every other published state's) files, current.json and the set of entries in states/ are
    byte for byte what they were (2.9, 4: a failed or killed advance publishes nothing and changes nothing)."""
    assert names(s) == listing, ("a state (or a half-published folder) appeared", sorted(set(names(s)) ^ set(listing)))
    assert pointer(s) == ptr, "current.json changed"
    for name, snap in snaps.items():
        assert ts.tree(sd(s, name)) == snap, f"the files of published state {name} changed"


def snapshot(s: Session) -> tuple[dict, bytes, list[str]]:
    return {name: ts.tree(sd(s, name)) for name in s.states}, pointer(s), names(s)


# --- the world ----------------------------------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    w = World()
    w.tmp = tmp_path_factory.mktemp("t47s3")
    w.counter = 0
    w.v1 = ts.make_v1(w.tmp / "v1", holds="hanging", extra_bone=True)
    w.store = w.tmp / "store"
    w.revision = ts.migrate(w.v1["folder"], w.store)
    w.profile = ts.write_profile(w.tmp)
    w.env = ts.standin(w.tmp / "standin")
    w.sag_mm = ts.expected_sag_mm(w.v1)
    w.sag = w.sag_mm * ts.K
    w.ids = ts.objects(w.revision, w.store)
    w.docs = {"root": s2.root_doc(), "a": s2.child_a_doc(), "b": s2.child_b_doc()}
    w.seg = {name: ts.write_segment(w.tmp / "segments", f"{name}.json", doc) for name, doc in w.docs.items()}
    w.main = session(w, "main", ("root", "a", "b"))
    w.effective = ts.effective(s2.CHAIN)
    w.landmarks = ts.landmark_tracks(s2.CHAIN)
    w.root_input = ts.Input(sd(w.main, "root") / "model.feb")
    return w


# --- outcome 1: one writer ---------------------------------------------------------------------------------------------


def test_a_second_writer_is_refused_at_once_readers_go_on_and_a_killed_writers_lock_blocks_nothing(world, tmp_path):
    """2.9 and 4: one writer at a time (`advance` or `clear-archive`); another writer gets `session_busy` at
    `.writer.lock` at once; inspect and export are not blocked; the OS frees the lock of a killed process and the lock
    file left behind does not block the next writer."""
    w = world
    s = session(w, "lock")
    root, a = s.states["root"], s.states["a"]
    snaps, ptr, listing = snapshot(s)
    ready = tmp_path / "ready.json"
    held = seg(w, "lock_held", s2.probe_doc(4))
    env, _ = journal_env(w, "lock_held", hang="restart", ready=str(ready))
    proc = ts.popen_cli("session", "advance", s.path, "--parent", root, "--segment", held, extra_env=env)
    try:
        standin = ts.wait_ready(ready, proc)
        assert ts.alive(standin)
        for label, segment in (("new request", seg(w, "lock_other", s2.probe_doc(5))), ("published request", w.seg["a"])):
            started = time.monotonic()
            other, journal = advance(w, s, root, segment, "lock_other", timeout=120)
            err = c.error(other)
            assert err["code"] == "session_busy" and err["at"] == ".writer.lock", (label, err)
            assert time.monotonic() - started < 60, f"{label}: the second writer waited for the lock"
            assert calls(journal) == [], f"{label}: the second writer started the solver"
        err = c.error(c.cli("session", "clear-archive", s.path, "--state", a, timeout=120))
        assert err["code"] == "session_busy" and err["at"] == ".writer.lock", err
        # readers are not blocked by the writer lock
        live = sd(s, "a") / "results.json"
        m = c.ok(c.cli("results", "inspect", live, timeout=120))
        assert m["subject"]["state_id"] == a
        c.ok(c.cli("results", "export-state", live, "--out", tmp_path / "package", timeout=120))
        c.ok(export_playback(live, tissue_stream(m, w, "physics"), tmp_path / "playback"))
        assert proc.poll() is None, "the first writer ended while the others ran: the lock was not held throughout"
    finally:
        ts.kill_tree(proc.pid)
        proc.communicate(timeout=60)
    assert ts.gone(standin), "killing the command's process tree left the solver running"
    assert (s.path / ".writer.lock").is_file(), "the killed writer's lock file is gone: this run does not test a stale one"
    unchanged(s, snaps, ptr, listing)
    assert files_under(s.path / "work"), "the killed attempt left no diagnostics in work/"
    out, journal = advance_ok(w, s, root, held, "lock_after")
    assert out["reused"] is False and len(calls(journal)) == 1 and out["state_id"] in names(s)
    assert ts.current(s.path) == out["state_id"]


# --- outcome 2: reuse ---------------------------------------------------------------------------------------------------


def test_the_same_parent_and_input_is_reused_without_the_solver_and_moves_the_pointer(world):
    w, s = world, world.main
    root, a = s.states["root"], s.states["a"]
    fork, _ = advance_ok(w, s, root, seg(w, "fork3", s2.probe_doc(3)), "fork3")
    assert ts.current(s.path) == fork["state_id"] != a
    before, listing = ts.tree(sd(s, "a")), names(s)
    out, journal = advance_ok(w, s, root, w.seg["a"], "again_a")
    assert out == {"parent_state_id": root, "results": f"states/{a}/results.json",
                   "results_sha256": ts.sha((sd(s, "a") / "results.json").read_bytes()), "reused": True,
                   "session_id": s.id, "state_id": a, "warnings": []}
    assert calls(journal) == [], "a reused state started the solver"
    assert ts.current(s.path) == a, "reuse did not move current.json"
    assert ts.tree(sd(s, "a")) == before and names(s) == listing


def test_a_finished_request_is_reused_after_the_parents_cache_was_cleared(world):
    w = world
    s = session(w, "reuse_cleared", ("root", "a", "b"))
    root, a = s.states["root"], s.states["a"]
    assert c.ok(clear(s, "root"))["removed"] is True
    assert ts.current(s.path) == s.states["b"]
    out, journal = advance_ok(w, s, root, w.seg["a"], "reuse_cleared_again")
    assert out["reused"] is True and out["state_id"] == a and calls(journal) == []
    assert ts.current(s.path) == a


def test_a_damaged_published_state_with_the_same_identity_is_refused_never_recomputed_over(world):
    w = world
    s = session(w, "damaged")
    root = s.states["root"]
    arrays = [x["array"]["path"] for x in manifest(sd(s, "a"))["streams"] if x["available"]]
    target = sd(s, "a") / arrays[0]
    data = bytearray(target.read_bytes())
    data[-1] ^= 0x01
    target.write_bytes(bytes(data))
    damaged, ptr, listing = ts.tree(sd(s, "a")), pointer(s), names(s)
    proc, journal = advance(w, s, root, w.seg["a"], "damaged_again")
    err = c.error(proc)
    assert err["code"] == "digest_mismatch", err
    assert calls(journal) == [], "the damaged state was recomputed"
    assert ts.tree(sd(s, "a")) == damaged and pointer(s) == ptr and names(s) == listing


# --- outcome 3: identity ------------------------------------------------------------------------------------------------


def explicit_hold_of_b() -> dict:
    """Child B of the chain names no channel; this names every declared channel, held at the parent's (A's) end value
    exactly as A sealed it (the floats A's file gave, or the root's for channels A left out), and says `linear`."""
    n = B_END - A_END
    a, root = s2.child_a_doc(), s2.root_doc()
    return ts.segment(A_END, B_END, interpolation="linear",
                      drivers={"plate_drive": [a["drivers"]["plate_drive"][-1]] * (n + 1),
                               "head": [root["drivers"]["head"][-1]] * (n + 1),
                               "lid_drive": [ts.EYE] * (n + 1)},
                      landmarks={"lm_a": [a["landmarks"]["lm_a"][-1]] * (n + 1),
                                 "lm_b": [a["landmarks"]["lm_b"][-1]] * (n + 1),
                                 "lm_c": [s2.LM_C_REST] * (n + 1)})


def a_with_unknown_identity_channels() -> dict:
    n = A_END - ROOT_END
    doc = s2.child_a_doc()
    return {**doc, "drivers": {**doc["drivers"], "ghost": [ts.EYE] * (n + 1)},
            "landmarks": {**doc["landmarks"], "lm_ghost": [[0.0, 0.0, 0.0]] * (n + 1)}}


def a_with_seam_inside_tolerance() -> dict:
    doc = s2.child_a_doc()
    plate = [list(r) for r in doc["drivers"]["plate_drive"]]
    plate[0][3] += 4e-10  # within the 1e-9 mm seam tolerance (3.1): replaced by the parent's sealed value
    return {**doc, "drivers": {**doc["drivers"], "plate_drive": plate}}


SAME_STATE = {
    # label: (parent name, document or raw bytes, the published state it must be)
    "reformatted_file": ("root", lambda: json.dumps(reverse_keys(s2.child_a_doc()), separators=(",", ":")).encode(), "a"),
    "explicit_hold_against_omitted": ("a", explicit_hold_of_b, "b"),
    "all_identity_unknown_channels": ("root", a_with_unknown_identity_channels, "a"),
    "row_0_inside_the_seam_tolerance": ("root", a_with_seam_inside_tolerance, "a"),
}


@pytest.mark.parametrize("label", sorted(SAME_STATE))
def test_what_must_not_change_a_state_id(world, label):
    """3.2: the raw file is evidence only; white space and key order, an explicit hold against an omitted channel,
    all-identity / all-zero unknown channels, and a row 0 inside the seam tolerance give the same effective input,
    so the same state, which is reused (no solver) and becomes current."""
    w, s = world, world.main
    parent, make, want = SAME_STATE[label]
    doc = make()
    assert doc != w.docs[want]  # a file that really differs from the one that made the state
    proc, journal = advance(w, s, s.states[parent], seg(w, label, doc), label)
    assert proc.returncode == 0, (label, proc.stdout, proc.stderr)
    out = json.loads(proc.stdout)
    assert out["state_id"] == s.states[want] and out["reused"] is True, (label, out)
    assert calls(journal) == [], f"{label}: the solver was started for a state that exists"
    assert ts.current(s.path) == s.states[want]


def root_with_settle(n: int) -> dict:
    return {**s2.root_doc(), "initialization": {"kind": "gravity", "settle_until_frame": n}}


def test_a_different_settle_window_is_another_state(world):
    """3.2: input.json holds the whole initialization object, so settle 2 against settle 3 (same rows) differs only
    in input_sha256; nothing else of the identity moves."""
    w, s = world, world.main
    out, _ = advance_ok(w, s, "root", seg(w, "settle2", root_with_settle(2)), "settle2")
    assert out["reused"] is False and out["state_id"] != s.states["root"]
    assert json.loads((sd(s, out["state_id"]) / "input.json").read_bytes())["initialization"] == \
        {"kind": "gravity", "settle_until_frame": 2}
    mine, theirs = identity(s, out["state_id"]), identity(s, "root")
    assert mine["input_sha256"] != theirs["input_sha256"]
    assert {k: v for k, v in mine.items() if k != "input_sha256"} == {k: v for k, v in theirs.items() if k != "input_sha256"}


def test_moving_a_rigid_surface_without_a_solver_curve_is_another_state(world):
    """3.2 / A-5: the effective input holds every rigid transform per frame, whether or not it makes a solver curve."""
    w, s = world, world.main
    n = A_END - ROOT_END
    doc = {**s2.child_a_doc()}
    doc["drivers"] = {**doc["drivers"], "lid_drive": ts.ramp(ts.EYE, ts.translation(0.0, 0.0, 0.3), n)}
    out, _ = advance_ok(w, s, s.states["root"], seg(w, "lid", doc), "lid")
    assert out["reused"] is False and out["state_id"] != s.states["a"]
    assert ts.Input(sd(s, out["state_id"]) / "model.feb").curves == ts.Input(sd(s, "a") / "model.feb").curves
    assert identity(s, out["state_id"])["input_sha256"] != identity(s, "a")["input_sha256"]


def test_another_interpolation_is_another_state_and_its_settings_digest_says_so(world):
    w, s = world, world.main
    out, _ = advance_ok(w, s, s.states["root"], seg(w, "smooth", {**s2.child_a_doc(), "interpolation": "smooth"}),
                        "smooth")
    assert out["state_id"] != s.states["a"]
    mine = identity(s, out["state_id"])
    assert mine["settings_sha256"] == settings_sha(s.path, "smooth") != identity(s, "a")["settings_sha256"]


def test_the_same_file_on_two_parents_with_equal_end_values_gives_two_states_differing_only_by_the_parent(world):
    """Two roots that differ only in their settle window end with the same values, so a child that names no channel
    has the same effective input on both; only `parent_state_id` tells the two states apart (A-13)."""
    w, s = world, world.main
    other = json.loads(advance(w, s, "root", seg(w, "settle2b", root_with_settle(2)), "settle2b")[0].stdout)["state_id"]
    hold = seg(w, "hold", ts.segment(ROOT_END, ROOT_END + 2))
    x, _ = advance_ok(w, s, s.states["root"], hold, "hold_x")
    y, _ = advance_ok(w, s, other, hold, "hold_y")
    assert x["state_id"] != y["state_id"] and not x["reused"] and not y["reused"]
    ix, iy = identity(s, x["state_id"]), identity(s, y["state_id"])
    assert ix["input_sha256"] == iy["input_sha256"] and ix["parent_state_id"] != iy["parent_state_id"]


def test_the_same_root_in_another_session_is_another_state_with_the_same_arrays(world):
    w = world
    other = session(w, "second", ("root",))
    mine, theirs = identity(other, "root"), identity(w.main, "root")
    assert other.states["root"] != w.main.states["root"] and mine["session_id"] != theirs["session_id"]
    assert {k: v for k, v in mine.items() if k != "session_id"} == {k: v for k, v in theirs.items() if k != "session_id"}
    arrays = {x["array"]["path"]: x["array"]["sha256"] for x in manifest(sd(w.main, "root"))["streams"] if x["available"]}
    assert arrays and arrays == {x["array"]["path"]: x["array"]["sha256"]
                                 for x in manifest(sd(other, "root"))["streams"] if x["available"]}


@pytest.mark.parametrize("name", ["root", "a", "b"])
def test_a_reader_recomputes_the_settings_digest_and_the_id_from_the_files(world, name):
    """3.2 (as of 68e4629): the state folder alone recomputes the id; attempt.json#/settings keeps the whole
    {solver_settings, segment_settings} object and settings_sha256 is its canonical digest; its solver_settings is
    session.json's, whole; state.json holds no digest of results.json (results.json#/evidence names state.json)."""
    s = world.main
    ident = identity(s, name)
    d = sd(s, name)
    kept = json.loads((d / "attempt.json").read_bytes())["settings"]
    assert kept == {"solver_settings": json.loads((s.path / "session.json").read_bytes())["solver_settings"],
                    "segment_settings": {"interpolation": "linear", "smooth_samples_per_substep": 4}}
    assert ident["settings_sha256"] == ts.sha(c.canonical(kept)) == settings_sha(s.path, "linear")
    results_digest = ts.sha((d / "results.json").read_bytes())
    assert results_digest.encode() not in (d / "state.json").read_bytes(), "state.json names the results digest"
    (listed,) = [e for e in manifest(d)["evidence"] if e["path"] == "state.json"]
    assert listed["sha256"] == ts.sha((d / "state.json").read_bytes())
    assert ident["input_sha256"] == ts.sha((d / "input.json").read_bytes())
    assert ident["output_plan_sha256"] == ts.sha((d / "output_plan.json").read_bytes()) == \
        identity(s, "root")["output_plan_sha256"]  # the output plan is the lineage's, fixed by the root
    assert ts.sha(c.canonical(ident)) == s.states[name]


# --- outcome 4: fork ----------------------------------------------------------------------------------------------------


def test_two_inputs_on_one_parent_give_two_children_that_touch_neither_each_other_nor_the_parent(world):
    w = world
    s = session(w, "fork")
    root, a = s.states["root"], s.states["a"]
    snaps = {name: ts.tree(sd(s, name)) for name in ("root", "a")}
    out, _ = advance_ok(w, s, root, seg(w, "fork8", s2.probe_doc(8)), "fork8")
    f = out["state_id"]
    assert f != a and out["parent_state_id"] == root and identity(s, f)["parent_state_id"] == root
    for name, snap in snaps.items():
        assert ts.tree(sd(s, name)) == snap, name
    assert sorted(names(s)) == sorted([root, a, f]) and ts.current(s.path) == f
    for state in (a, f):
        c.ok(c.cli("results", "inspect", ts.state_dir(s.path, state)))


# --- outcome 5: failure and kill ----------------------------------------------------------------------------------------


def killed(w, s: Session, tmp_path: Path, tag: str, **spec) -> tuple[str, int]:
    """Start a child of the root that hangs as `spec` says, kill the command's process tree once the stand-in hangs."""
    ready = tmp_path / f"{tag}_ready.json"
    segment = seg(w, tag, s2.probe_doc(6))
    env, _ = journal_env(w, tag, ready=str(ready), **spec)
    proc = ts.popen_cli("session", "advance", s.path, "--parent", s.states["root"], "--segment", segment, extra_env=env)
    try:
        standin = ts.wait_ready(ready, proc)
    finally:
        ts.kill_tree(proc.pid)
        proc.communicate(timeout=60)
    assert ts.gone(standin), "killing the command's process tree left the solver running"
    return segment, standin


@pytest.mark.parametrize("how", ["mid_run", "after_first_archive_write"])
def test_a_killed_advance_publishes_nothing_changes_nothing_and_the_next_write_succeeds(world, tmp_path, how):
    """2.9, 4, card acceptance 4, A-1: kill before publication, mid-run or right after a continuation wrote its first
    archive (to the name the parent's archive remembers): no state, the parent (with its cache) and current.json byte
    for byte, diagnostics in work/, the stale lock blocks nothing, and the same request then runs and is accepted."""
    w = world
    s = session(w, f"kill_{how}")
    snaps, ptr, listing = snapshot(s)
    spec = {"hang": "restart"} if how == "mid_run" else {"hang_after_first_dump": True}
    segment, _ = killed(w, s, tmp_path, f"kill_{how}", **spec)
    unchanged(s, snaps, ptr, listing)
    work = files_under(s.path / "work")
    assert work, "the killed attempt left no diagnostics in work/"
    if how == "after_first_archive_write":
        firsts = [p for p in work if (sti.read_archive(p) or {}).get("time") == pytest.approx(ts.frame_time(ROOT_END))]
        assert firsts, "the stand-in's first archive write is not in the attempt folder: the kill came too early"
    out, journal = advance_ok(w, s, s.states["root"], segment, f"kill_{how}_again")
    assert out["reused"] is False and len(calls(journal)) == 1 and ts.current(s.path) == out["state_id"]
    archive = sti.read_archive(ts.state_dir(s.path, out["state_id"]) / "cache" / "state.dmp")
    assert archive["time"] == pytest.approx(ts.frame_time(A_END), abs=1e-12)
    assert manifest(ts.state_dir(s.path, out["state_id"]))["timeline"]["absolute_frames"] == \
        list(range(ROOT_END + 1, A_END + 1))


def active(s: Session) -> dict | None:
    path = s.path / "work" / "active.json"
    return json.loads(path.read_bytes()) if path.is_file() else None


def test_a_time_out_is_solver_failed_kills_the_solver_and_changes_nothing(world, tmp_path):
    w = world
    s = session(w, "timeout")
    snaps, ptr, listing = snapshot(s)
    ready = tmp_path / "ready.json"
    segment = seg(w, "timeout", s2.probe_doc(6))
    started = time.monotonic()
    proc, _ = advance(w, s, s.states["root"], segment, "timeout", "--timeout", "3", timeout=300, hang="restart",
                      ready=str(ready))
    err = c.error(proc)
    assert err["code"] == "solver_failed" and err["at"] == "--timeout", err
    assert time.monotonic() - started < 240
    assert ready.is_file(), "the solver never started: this is not a time-out"
    assert ts.gone(json.loads(ready.read_text(encoding="utf-8"))["pid"]), "the timed-out solver is still running"
    unchanged(s, snaps, ptr, listing)
    assert files_under(s.path / "work") and (active(s) or {}).get("phase") == "failed", active(s)  # G-9
    out, _ = advance_ok(w, s, s.states["root"], segment, "timeout_again")
    assert out["reused"] is False and active(s) is None  # G-9: removed after a successful publication


def test_a_failed_must_do_check_publishes_nothing_and_changes_nothing(world):
    w = world
    s = session(w, "failed_check")
    snaps, ptr, listing = snapshot(s)
    segment = seg(w, "check_b", s2.probe_doc(6))
    proc, _ = advance(w, s, s.states["root"], segment, "check_b", push=s2.push_spec(s2._top_hard_node(w), [0.01, 0, 0]))
    err = c.error(proc)
    assert err["code"] == "invalid" and err["at"] == f"checks.json#/objects/{w.ids[ts.TISSUE]}/checks/b", err
    unchanged(s, snaps, ptr, listing)
    assert files_under(s.path / "work") and (active(s) or {}).get("phase") == "failed", active(s)
    out, _ = advance_ok(w, s, s.states["root"], segment, "check_b_again")
    assert out["reused"] is False and ts.current(s.path) == out["state_id"]


def test_a_state_published_while_the_pointer_could_not_move_is_complete_and_the_same_request_moves_it(world):
    """2.9 `io` row and 4: the state folder is published, replacing current.json fails (here: this process holds it
    open), so the command says `io` at `current.json` with the published state id in `actual`; that state is complete
    and readable, current.json still names the old one, and the same request again reuses it and moves the pointer."""
    w = world
    s = session(w, "pointer_held")
    ptr, listing = pointer(s), names(s)
    segment = seg(w, "pointer_held", s2.probe_doc(7))
    with open(s.path / "current.json", "rb"):
        proc, journal = advance(w, s, s.states["root"], segment, "pointer_held")
    err = c.error(proc)
    assert err["code"] == "io" and err["at"] == "current.json", err
    new = err["actual"]
    assert isinstance(new, str) and HEX64.fullmatch(new) and len(calls(journal)) == 1
    assert sorted(names(s)) == sorted(listing + [new]) and pointer(s) == ptr
    m = c.ok(c.cli("results", "inspect", ts.state_dir(s.path, new)))
    assert m["subject"]["state_id"] == new and ts.sha(c.canonical(identity(s, new))) == new
    out, journal = advance_ok(w, s, s.states["root"], segment, "pointer_held_again")
    assert out["reused"] is True and out["state_id"] == new and calls(journal) == []
    assert ts.current(s.path) == new


def test_the_end_state_of_a_kill_between_the_two_publication_steps_is_reused_and_the_pointer_moved(world):
    """Card change (6), 4: after a kill between the folder rename and the pointer update the new state is complete
    and current.json names the old one; that end state is made here exactly (the old pointer bytes put back)."""
    w = world
    s = session(w, "between_steps")
    old = pointer(s)
    segment = seg(w, "between", s2.probe_doc(7))
    out, _ = advance_ok(w, s, s.states["root"], segment, "between")
    (s.path / "current.json").write_bytes(old)
    assert ts.current(s.path) == s.states["a"]
    again, journal = advance_ok(w, s, s.states["root"], segment, "between_again")
    assert again["reused"] is True and again["state_id"] == out["state_id"] and calls(journal) == []
    assert ts.current(s.path) == out["state_id"]


# --- outcome 6: clearing the cache --------------------------------------------------------------------------------------


def test_clear_archive_keeps_the_results_and_the_id_refuses_continuing_and_can_run_twice(world, tmp_path):
    """2.9 clear-archive, 3.2, G-1, G-10, card acceptance 4."""
    w = world
    s = session(w, "clear")
    a = s.states["a"]
    d = sd(s, "a")
    live = d / "results.json"
    m = manifest(d)
    stream = tissue_stream(m, w, "final")
    inspected = c.ok(c.cli("results", "inspect", live))
    c.ok(export_playback(live, stream, tmp_path / "before"))
    keep = {f: (d / f).read_bytes() for f in ("results.json", "state.json")}
    ptr = pointer(s)
    assert (d / "cache" / "state.dmp").is_file() and (d / "cache" / "state.xplt").is_file()
    out = c.ok(clear(s, "a"))
    assert out == {"removed": True, "session_id": s.id, "state_id": a}
    assert not files_under(d / "cache"), "the cache is not gone"
    assert {f: (d / f).read_bytes() for f in keep} == keep and pointer(s) == ptr
    assert ts.sha(c.canonical(identity(s, "a"))) == a
    assert c.ok(c.cli("results", "inspect", live)) == inspected
    c.ok(export_playback(live, stream, tmp_path / "after"))
    assert ts.tree(tmp_path / "after") == ts.tree(tmp_path / "before")
    c.ok(c.cli("results", "export-state", live, "--out", tmp_path / "package"))
    proc, journal = advance(w, s, a, w.seg["b"], "continue_cleared")
    err = c.error(proc)
    assert err["code"] == "recompute_required" and err["at"] in ("state.json#/cache/archive", "state.json#/cache/plot")
    assert calls(journal) == [] and names(s) == sorted([s.states["root"], a])
    assert c.ok(clear(s, "a")) == {"removed": False, "session_id": s.id, "state_id": a}


CACHE_FAULTS = {
    # label: (what to do to the pair, code, pointer)
    "plot_missing": (lambda d: (d / "cache" / "state.xplt").unlink(), "recompute_required", "state.json#/cache/plot"),
    "archive_missing": (lambda d: (d / "cache" / "state.dmp").unlink(), "recompute_required", "state.json#/cache/archive"),
    "archive_same_size_other_bytes": (lambda d: _flip(d / "cache" / "state.dmp"), "digest_mismatch",
                                      "state.json#/cache/archive"),
    "plot_longer": (lambda d: (d / "cache" / "state.xplt").write_bytes((d / "cache" / "state.xplt").read_bytes() + b"\0"),
                    "digest_mismatch", "state.json#/cache/plot"),
}


def _flip(path: Path) -> None:
    data = bytearray(path.read_bytes())
    data[len(data) // 2] ^= 0x01
    path.write_bytes(bytes(data))


def test_a_cache_with_a_file_missing_and_one_with_other_bytes_are_told_apart_and_a_damaged_cache_can_be_cleared(world):
    """3.2 / G-1: one file of the pair missing is `recompute_required`, a file there with other bytes is
    `digest_mismatch`, each at its own pointer, before the solver starts; the good pair continues (the control); a
    damaged cache is cleared without checking digests (clearing is the remedy) and the state stays readable."""
    w = world
    s = session(w, "cache_faults")
    a = s.states["a"]
    d = sd(s, "a")
    backup = {name: (d / "cache" / name).read_bytes() for name in ("state.dmp", "state.xplt")}

    def restore():
        for name, data in backup.items():
            (d / "cache" / name).write_bytes(data)

    listing = names(s)
    for label, (fault, code, at) in CACHE_FAULTS.items():
        restore()
        fault(d)
        proc, journal = advance(w, s, a, w.seg["b"], f"cache_{label}")
        err = c.error(proc)
        assert (err["code"], err["at"]) == (code, at), (label, err)
        assert calls(journal) == [] and names(s) == listing, label
    restore()
    out, journal = advance_ok(w, s, a, w.seg["b"], "cache_control")
    assert out["reused"] is False and len(calls(journal)) == 1
    _flip(d / "cache" / "state.dmp")
    assert c.ok(clear(s, "a"))["removed"] is True and not files_under(d / "cache")
    c.ok(c.cli("results", "inspect", d / "results.json"))


# --- outcome 7: reading back and carrying away --------------------------------------------------------------------------


@pytest.fixture(scope="module")
def carried(world, tmp_path_factory):
    """A session made from a COPY of the store, with root, A and a second child P of the root; then the store copy is
    deleted, so nothing below can use it."""
    w = world
    tmp = tmp_path_factory.mktemp("t47s3_carry")
    store = shutil.copytree(w.store, tmp / "store_copy")
    s = session(w, "carry", store=store)
    out, _ = advance_ok(w, s, s.states["root"], seg(w, "carry_p", s2.probe_doc(2)), "carry_p")
    s.states["p"] = out["state_id"]
    shutil.rmtree(store)
    return {"s": s, "tmp": tmp}


def check_child_playback(w, folder: Path, layer: str) -> None:
    """2.6, A-9, G-12: header start 0.0 and step 1.0 with the child's own frames; the receipt's absolute frames start
    at parent_end + 1; the first and the last child frame equal the hand table (tests/test_t47_session.py)."""
    frames = list(range(ROOT_END + 1, A_END + 1))
    head = ts.pc2_header(folder / "playback.pc2")
    assert head["magic"] == b"POINTCACHE2\0" and head["version"] == 1
    assert head["start"] == 0.0 and head["rate"] == 1.0 and head["samples"] == len(frames), head
    receipt = json.loads((folder / "playback.json").read_bytes())
    assert receipt["absolute_frames"] == frames and receipt["seconds"] == [f / ts.FPS for f in frames]
    assert receipt.get("first_row", 0) == 0
    data = np.frombuffer((folder / "playback.pc2").read_bytes()[32:], dtype="<f4").reshape(len(frames), -1, 3)
    for row, f in ((0, frames[0]), (len(frames) - 1, frames[-1])):
        want = s2.expected_physics(w, f)
        if layer == "final":
            want = want + w.v1["W"] @ np.stack([w.landmarks[lm][f] for lm in ts.LM])
        assert np.abs(data[row] - want).max() <= 1e-5, (layer, f, np.abs(data[row] - want).max())


def test_a_live_child_state_reads_and_exports_without_the_store_its_parent_or_any_cache(world, carried, tmp_path):
    w, s = world, carried["s"]
    d = sd(s, "a")
    live = d / "results.json"
    before = tree_without_cache(d)
    m = manifest(d)
    assert all(x["first_row"] == 0 for x in m["streams"] if x["available"])
    first = c.ok(c.cli("results", "inspect", live))
    for layer in ("physics", "final"):
        c.ok(export_playback(live, tissue_stream(m, w, layer), tmp_path / f"live_{layer}"))
        check_child_playback(w, tmp_path / f"live_{layer}", layer)
    # no parent folder, no cache anywhere: the live state still reads and exports the same
    shutil.rmtree(sd(s, "root"))
    for name in ("a", "p"):
        shutil.rmtree(sd(s, name) / "cache", ignore_errors=True)
    assert c.ok(c.cli("results", "inspect", live)) == first
    c.ok(export_playback(live, tissue_stream(m, w, "physics"), tmp_path / "live_again"))
    assert ts.tree(tmp_path / "live_again") == ts.tree(tmp_path / "live_physics")
    assert tree_without_cache(d) == before, "reading or exporting wrote into the state (a derived cache?)"
    assert not list(d.rglob("*.pc2"))


@pytest.fixture(scope="module")
def package(world, carried):
    s = carried["s"]
    out = carried["tmp"] / "package"
    live = sd(s, "a") / "results.json"
    proc = c.cli("results", "export-state", live, "--out", out, "--expect-sha256", ts.sha(live.read_bytes()))
    return {"proc": proc, "out": out, "live": sd(s, "a"), "s": s}


def test_export_state_prints_the_packages_own_digest_and_the_live_one(world, package):
    printed = c.ok(package["proc"])
    s, out, live = package["s"], package["out"], package["live"]
    assert set(printed) == {"manifest", "results_sha256", "source_results_sha256", "state_id"}
    assert printed["manifest"] == "results.json" and printed["state_id"] == s.states["a"]
    assert printed["source_results_sha256"] == ts.sha((live / "results.json").read_bytes())
    assert printed["results_sha256"] == ts.sha(c.canonical(manifest(out))) == ts.sha((out / "results.json").read_bytes())
    c.ok(c.cli("results", "inspect", out, "--expect-sha256", printed["results_sha256"]))


def test_the_package_holds_what_2_10_lists_and_nothing_it_excludes(world, package):
    c.ok(package["proc"])
    out, live = package["out"], package["live"]
    pm, lm = manifest(out), manifest(live)
    sub = pm["subject"]
    assert sub["kind"] == "session_state_export" and sub["continuable"] is False
    assert sub["absent_reason"] == "exported_state" and sub["recorded_run_id"] is None
    for key in ("session_id", "state_id", "parent_state_id", "build_id"):
        assert sub[key] == lm["subject"][key], key
    assert sub["id"] == f"session-state.{lm['subject']['state_id']}"
    for f in ("segment.json", "samples.json", "checks.json", "attempt.json", "state.json"):
        assert (out / f).read_bytes() == (live / f).read_bytes(), f
    live_arrays = {(x["object_id"], x["surface_id"], x["layer"]): x for x in lm["streams"] if x["available"]}
    pkg_arrays = {(x["object_id"], x["surface_id"], x["layer"]): x for x in pm["streams"] if x["available"]}
    assert set(pkg_arrays) == set(live_arrays) and pkg_arrays
    for key, x in pkg_arrays.items():
        data = (out / x["array"]["path"]).read_bytes()
        assert ts.sha(data) == x["array"]["sha256"] == live_arrays[key]["array"]["sha256"], key  # bytes unchanged
        assert ts.sha((out / x["header"]["path"]).read_bytes()) == x["header"]["sha256"], key
    for surface in pm["surfaces"]:
        rest = surface["rest"]
        assert "base" not in rest and ".." not in rest["path"] and not Path(rest["path"]).is_absolute()
        assert ts.sha((out / rest["path"]).read_bytes()) == rest["sha256"]
    files = set(ts.tree(out))
    assert not {f for f in files if f.startswith(("cache/", "build/")) or f.endswith(".pc2")}, sorted(files)
    assert not files & {"source-results.json", "state-identity.json", ".writer.lock", "current.json", "session.json"}
    ident = json.loads((out / "state.json").read_bytes())["identity"]
    assert ts.sha(c.canonical(ident)) == sub["state_id"]
    # 3.2: the package alone recomputes the settings digest from attempt.json#/settings
    assert ts.sha(c.canonical(json.loads((out / "attempt.json").read_bytes())["settings"])) == ident["settings_sha256"]


def test_the_package_works_after_it_was_moved_and_exporting_again_and_exporting_an_export_behave_as_2_10_says(
        world, package, tmp_path):
    w = world
    printed = c.ok(package["proc"])
    moved = tmp_path / "elsewhere" / "pkg"
    moved.parent.mkdir()
    shutil.copytree(package["out"], moved)
    shutil.rmtree(package["out"])
    m = c.ok(c.cli("results", "inspect", moved, "--expect-sha256", printed["results_sha256"]))
    for layer in ("physics", "final"):
        c.ok(export_playback(moved, tissue_stream(m, w, layer), tmp_path / f"pkg_{layer}"))
        check_child_playback(w, tmp_path / f"pkg_{layer}", layer)
    # the same state exported again onto the existing package: idempotent
    live = package["live"] / "results.json"
    before = ts.tree(moved)
    assert c.ok(c.cli("results", "export-state", live, "--out", moved)) == printed
    assert ts.tree(moved) == before
    # an export of the export: the same package digest, the original source digest, the same files
    again = c.ok(c.cli("results", "export-state", moved, "--out", tmp_path / "pkg2"))
    assert again == printed and ts.tree(tmp_path / "pkg2") == before
    # another state onto this package: conflict, and the package is untouched
    other = sd(package["s"], "p") / "results.json"
    err = c.error(c.cli("results", "export-state", other, "--out", moved))
    assert err["code"] == "conflict", err
    assert ts.tree(moved) == before


# --- outcome 8: strict readers, and the whole sequence without the modules a later card deletes ---------------------


def test_the_session_sequence_runs_with_the_eight_v1_modules_unimportable_and_readers_are_strict(world, tmp_path):
    """The list after A-14: create, root, child, a damaged read, clear, inspect (live and exported) and both exports,
    each in a fresh process in which generate, simulate, scene, v1_revision, legacy_results, scene_migration,
    run_revision and jobs cannot be imported (tests/test_t46_without_v1.py's blocker). Reading a session state or a
    package never even tries to import one of them (no fall-back to the old run reader, 2.5); a state or package whose
    manifest is missing or damaged is refused with the page's codes."""
    w = world
    tmp_path = w.tmp / "o8"  # a short folder: 2.9 refuses a session --out longer than 100 characters
    tmp_path.mkdir()
    tag = iter(range(1000))

    def run(*args, env=None, ok=True, strict=False):
        e, reports = nov1.blocker_env(tmp_path, f"b{next(tag):03d}", env if env is not None else w.env)
        proc = c.cli(*args, extra_env=e)
        if ok:
            nov1.blocked_ok(proc, reports)
        else:
            nov1.assert_really_blocked(proc, reports)
        if strict:
            refused = sorted({n for r in nov1.reports_of(reports) for n in r["refused"]})
            assert refused == [], f"reading a session state tried to import {refused}"
        return proc

    path = tmp_path / "session"
    c.ok(run("session", "create", w.revision, "--store", w.store, "--profile", w.profile, "--out", path, "--threads", "1"))
    env_root, _ = journal_env(w, "blocked_root")
    root = c.ok(run("session", "advance", path, "--parent", "root", "--segment", w.seg["root"], env=env_root))["state_id"]
    env_a, _ = journal_env(w, "blocked_a")
    a = c.ok(run("session", "advance", path, "--parent", root, "--segment", w.seg["a"], env=env_a))["state_id"]
    live = ts.state_dir(path, a) / "results.json"
    m = c.ok(run("results", "inspect", live, strict=True))
    package = tmp_path / "package"
    printed = c.ok(run("results", "export-state", live, "--out", package, strict=True))
    c.ok(run("results", "inspect", package, "--expect-sha256", printed["results_sha256"], strict=True))
    stream = tissue_stream(m, w, "final")
    for source, out in ((live, tmp_path / "pb_live"), (package, tmp_path / "pb_pkg")):
        c.ok(run("results", "export-playback", source, "--object", stream["object_id"], "--surface",
                 stream["surface_id"], "--layer", "final", "--out", out, strict=True))
    assert c.ok(run("session", "clear-archive", path, "--state", root))["removed"] is True
    c.ok(run("results", "inspect", ts.state_dir(path, root), strict=True))
    # damaged and missing manifests, live and exported
    cases = []
    broken_live = tmp_path / "broken_live"
    shutil.copytree(path, broken_live)
    raw = (ts.state_dir(broken_live, a) / "results.json").read_bytes()
    (ts.state_dir(broken_live, a) / "results.json").write_bytes(raw[: len(raw) // 2])
    cases.append((ts.state_dir(broken_live, a), {"invalid", "digest_mismatch"}))
    gone_live = tmp_path / "gone_live"
    shutil.copytree(path, gone_live)
    (ts.state_dir(gone_live, a) / "results.json").unlink()
    cases.append((ts.state_dir(gone_live, a), {"missing"}))
    broken_pkg = shutil.copytree(package, tmp_path / "broken_pkg")
    (broken_pkg / "results.json").write_bytes((package / "results.json").read_bytes()[:-7])
    cases.append((broken_pkg, {"invalid"}))
    gone_pkg = shutil.copytree(package, tmp_path / "gone_pkg")
    (gone_pkg / "results.json").unlink()
    cases.append((gone_pkg, {"missing"}))
    for folder, codes in cases:
        err = c.error(run("results", "inspect", folder, ok=False, strict=True))
        assert err["code"] in codes, (folder.name, err)
        err = c.error(run("results", "export-state", folder, "--out", tmp_path / f"x_{folder.name}", ok=False,
                          strict=True))
        assert err["code"] in codes | {"unsupported_format"} and not (tmp_path / f"x_{folder.name}").exists(), err


# --- outcome 9: the locked environment ----------------------------------------------------------------------------------


def other_wrapper(w, folder: Path, *, rename: bool) -> dict:
    """Another solver program: the stand-in's wrapper with one more line (same name, another SHA-256), or the same
    bytes under another name."""
    original = Path(w.env["ASRP_FEBIO"])
    folder.mkdir(parents=True)
    if rename:
        target = folder / "febio_other_name.cmd"
        target.write_bytes(original.read_bytes())
    else:
        target = folder / original.name
        target.write_bytes(b"@rem another program\r\n" + original.read_bytes())
    return {**w.env, "ASRP_FEBIO": str(target)}


@pytest.mark.parametrize("rename", [False, True])
def test_another_solver_program_is_refused_with_environment_mismatch(world, tmp_path, rename):
    w = world
    s = session(w, f"env_program_{rename}", ("root",))
    listing = names(s)
    proc, journal = advance(w, s, s.states["root"], w.seg["a"], "env_program", base=other_wrapper(
        w, tmp_path / "other", rename=rename))
    err = c.error(proc)
    assert err["code"] == "environment_mismatch", err
    assert err["at"].startswith("session.json#/solver_settings/environment/"), err
    assert calls(journal) == [] and names(s) == listing


def test_another_effective_thread_count_is_refused_and_the_locked_one_runs(world):
    """G-13: effective thread count and thread variables are locked. Python 3.13's PYTHON_CPU_COUNT sets what
    os.cpu_count() says (proved in tests/test_t47_harness.py): created at 2 CPUs with --threads 2 (effective 2), the
    same session on "1 CPU" would run FEBio with 1 thread and OMP_NUM_THREADS=1."""
    w = world
    s = session(w, "env_threads", (), env={**w.env, "PYTHON_CPU_COUNT": "2"}, threads=2)
    locked = json.loads((s.path / "session.json").read_bytes())["solver_settings"]["environment"]
    assert locked["threads_requested"] == 2 and locked["threads_effective"] == 2, locked
    proc, journal = advance(w, s, "root", w.seg["root"], "env_threads_1", base={**w.env, "PYTHON_CPU_COUNT": "1"})
    err = c.error(proc)
    assert err["code"] == "environment_mismatch" and err["at"].startswith(
        "session.json#/solver_settings/environment/"), err
    assert calls(journal) == [] and names(s) == []
    out, journal = advance_ok(w, s, "root", w.seg["root"], "env_threads_2", base={**w.env, "PYTHON_CPU_COUNT": "2"})
    (call,) = calls(journal)
    assert call["env_threads"] == "2"


def test_a_session_folder_moved_to_another_path_continues(world):
    """4 and A-2: every name given to FEBio is relative in a fresh attempt folder, so a moved session continues."""
    w = world
    s = session(w, "to_move", ("root",))
    target = w.tmp / "moved_here" / "session"
    target.parent.mkdir()
    shutil.move(str(s.path), str(target))
    assert not s.path.exists()
    s.path = target
    out, journal = advance_ok(w, s, s.states["root"], w.seg["a"], "after_move")
    (call,) = calls(journal)
    assert "-r" in call["argv"] and Path(call["cwd"]).resolve().is_relative_to(target.resolve()), call
    c.ok(c.cli("results", "inspect", ts.state_dir(target, out["state_id"])))
    c.ok(c.cli("results", "inspect", ts.state_dir(target, s.states["root"])))


# --- outcome 10: session create ------------------------------------------------------------------------------------------


def _import_v1_revision(w) -> tuple[Path, str]:
    store = w.tmp / "store_v1_format"
    if not store.exists():
        src = c.copy_s1(w.tmp / "s1_copy")
        w.v1_format_revision = c.imported(c.import_v1(src, store))["revision"]
    return store, w.v1_format_revision


def _altered_store(w) -> Path:
    store = w.tmp / "store_altered"
    if not store.exists():
        shutil.copytree(w.store, store)
        path = store / "scenes" / w.revision / "scene.json"
        m = json.loads(path.read_bytes())
        m["solver"]["damping"]["value"] = 0.125  # still canonical JSON, no longer the bytes of its revision
        path.write_bytes(c.canonical(m))
    return store


def _bad_profile(w) -> Path:
    path = w.tmp / "bad_profile.json"
    path.write_bytes(c.canonical({**ts.PROFILE, "bogus": 1}))
    return path


CREATE_REFUSALS = {
    # label: (args after "session create" given (world, out), extra env, code, at or None, exit code)
    "no_profile": (lambda w, out: [w.revision, "--store", w.store, "--out", out], None, "usage", None, 2),
    "no_store_folder": (lambda w, out: [w.revision, "--store", w.tmp / "no_store", "--profile", w.profile, "--out", out],
                        None, "missing", None, 1),
    "revision_not_in_store": (lambda w, out: ["ab" * 32, "--store", w.store, "--profile", w.profile, "--out", out],
                              None, "missing", None, 1),
    "profile_file_missing": (lambda w, out: [w.revision, "--store", w.store, "--profile", w.tmp / "nope.json", "--out",
                                             out], None, "missing", None, 1),
    "febio_missing": (lambda w, out: [w.revision, "--store", w.store, "--profile", w.profile, "--out", out],
                      lambda w: {"ASRP_FEBIO": str(w.tmp / "no_febio.exe")}, "missing", None, 1),
    "store_id_mismatch": (lambda w, out: [w.revision, "--store", w.store, "--profile", w.profile, "--out", out,
                                          "--expect-store-id", "11111111-1111-4111-8111-111111111111"],
                          None, "store_mismatch", "store.json#/store_id", 1),
    "v1_format_revision": (lambda w, out: [_import_v1_revision(w)[1], "--store", _import_v1_revision(w)[0], "--profile",
                                           w.profile, "--out", out], None, "unsupported_format",
                           "scene.json#/format_version", 1),
    "altered_revision": (lambda w, out: [w.revision, "--store", _altered_store(w), "--profile", w.profile, "--out", out],
                         None, "digest_mismatch", None, 1),
    "revision_not_hex": (lambda w, out: ["XYZ", "--store", w.store, "--profile", w.profile, "--out", out],
                         None, "invalid", None, 1),
    "threads_zero": (lambda w, out: [w.revision, "--store", w.store, "--profile", w.profile, "--out", out, "--threads",
                                     "0"], None, "invalid", None, 1),
    "threads_not_a_number": (lambda w, out: [w.revision, "--store", w.store, "--profile", w.profile, "--out", out,
                                             "--threads", "abc"], None, "invalid", None, 1),
    "out_inside_store": (lambda w, out: [w.revision, "--store", w.store, "--profile", w.profile, "--out",
                                         w.store / "sessions_here"], None, "invalid", None, 1),
    "out_not_ascii": (lambda w, out: [w.revision, "--store", w.store, "--profile", w.profile, "--out",
                                      out.parent / "会话"], None, "invalid", None, 1),
    "profile_field": (lambda w, out: [w.revision, "--store", w.store, "--profile", _bad_profile(w), "--out", out],
                      None, "invalid", None, 1),
    # 2.9 (ruling in 84a8051): the full path of --out may hold at most 100 characters
    "out_too_long": (lambda w, out: [w.revision, "--store", w.store, "--profile", w.profile, "--out",
                                     _path_of_length(out.parent, 101)], None, "invalid", "--out", 1),
}


def _path_of_length(parent: Path, n: int) -> Path:
    """An absolute path of exactly n characters under `parent` (one ASCII folder name)."""
    parent = Path(parent).resolve()
    path = parent / ("p" * (n - len(str(parent)) - 1))
    assert len(str(path)) == n and path.is_absolute(), (len(str(path)), path)
    return path


@pytest.mark.parametrize("label", sorted(CREATE_REFUSALS))
def test_session_create_refuses_as_2_9_says_and_writes_nothing(world, label):
    w = world
    make, extra, code, at, exit_code = CREATE_REFUSALS[label]
    out = w.tmp / "cr" / f"{sorted(CREATE_REFUSALS).index(label):02d}" / "session"  # short: 2.9's 100 characters
    out.parent.mkdir(parents=True)
    args = make(w, out)
    store_before = c.snapshot(w.store)
    env = {**w.env, **(extra(w) if extra else {})}
    err = c.error(c.cli("session", "create", *args, extra_env=env), exit_code)
    assert err["code"] == code, (label, err)
    if at is not None:
        assert err["at"] == at, (label, err)
    for target in (out, out.parent / "会话", w.store / "sessions_here", _path_of_length(out.parent, 101)):
        assert not target.exists(), f"{label}: the refusal left {target}"
    assert c.snapshot(w.store) == store_before, f"{label}: the refusal changed the store"


def test_session_create_onto_an_existing_folder_is_a_conflict_and_leaves_it_as_it_was(world):
    w = world
    out = w.tmp / "taken"
    out.mkdir()
    (out / "mine.txt").write_bytes(b"keep")
    err = c.error(ts.create(w.revision, w.store, out, w.env, profile=w.profile))
    assert err["code"] == "conflict", err
    assert ts.tree(out) == {"mine.txt": b"keep"}


def test_two_creates_of_one_folder_at_the_same_time_give_one_session_and_one_conflict(world):
    w = world
    out = w.tmp / "raced"
    args = ("session", "create", w.revision, "--store", w.store, "--profile", w.profile, "--out", out, "--threads", "1")
    procs = [ts.popen_cli(*args, extra_env=w.env) for _ in range(2)]
    results = [p.communicate(timeout=600) + (p.returncode,) for p in procs]
    codes = sorted(r[2] for r in results)
    assert codes == [0, 1], results
    (failed,) = [r for r in results if r[2] == 1]
    assert json.loads(failed[1])["code"] == "conflict", failed
    (good,) = [r for r in results if r[2] == 0]
    assert json.loads((out / "session.json").read_bytes())["session_id"] == json.loads(good[0])["session_id"]


def test_two_sessions_from_one_revision_with_other_thread_counts_share_the_build_and_lock_other_settings(world):
    """A-7 / card change (5): the build record holds no session setting, so one revision gives one build identity;
    the locked settings differ in the environment only (PYTHON_CPU_COUNT=4 makes both counts effective)."""
    w = world
    tmp_path = w.tmp / "threads"  # short: 2.9's 100 characters
    env = {**w.env, "PYTHON_CPU_COUNT": "4"}
    one = c.ok(ts.create(w.revision, w.store, tmp_path / "t1", env, profile=w.profile, threads=1))
    two = c.ok(ts.create(w.revision, w.store, tmp_path / "t2", env, profile=w.profile, threads=2))
    assert one["build_id"] == two["build_id"] and one["session_id"] != two["session_id"]
    assert (tmp_path / "t1" / "build" / "build.json").read_bytes() == (tmp_path / "t2" / "build" / "build.json").read_bytes()
    first, second = (json.loads((tmp_path / t / "session.json").read_bytes())["solver_settings"] for t in ("t1", "t2"))
    assert first["values"] == second["values"] == ts.LOCKED and first["sources"] == second["sources"]
    for settings, n in ((first, 1), (second, 2)):
        e = settings["environment"]
        assert e["threads_requested"] == n and e["threads_effective"] == n, e
        assert e["thread_env"]["OMP_NUM_THREADS"] == str(n), e


# --- G-15: the comparison lineage (stand-in; the numbers against one go are judged on real FEBio in
# tests/test_t47_continuation_real.py) ---------------------------------------------------------------------------------
#
# 3.2: "对照谱系由 `session create --comparison` 建的会话产生：根段起写全部节点的位置与速度和全部单元的应力，这个选择锁在
# `session.json#/output_plan`（`ordinary` 或 `comparison`），所以两种谱系永不共享状态"; G-15: "A comparison session is
# otherwise an ordinary session". The page (84a8051) names the files: "对照谱系的状态另有 `velocities.txt` 和
# `stresses.txt`：根段输入用这三个名字请求输出，续算段继承"; "all nodes" is every Mesh/Nodes id of the root input; "all
# elements" is every deformable and spring element in FEBio's numbering, without the rigid-stub elements
# (tests/t47_session.comparison_element_ids). Reading: the node requests may list the ids or leave the list out; the
# stress request must list them, because an element_data with no list means every element FEBio numbers, stubs
# included (measured), and a restart that inherits that crashes.

STRESS = {"sx", "sy", "sz", "sxy", "syz", "sxz"}
FILES = {"position": "positions.txt", "velocity": "velocities.txt", "stress": "stresses.txt"}


@pytest.fixture(scope="module")
def comparison(world):
    return session(world, "comparison", ("root", "a", "b"), more=("--comparison",))


def plan_items(s: Session) -> dict:
    doc = ts.Input(sd(s, "root") / "model.feb")
    items = ts.output_items(doc)
    position = [i for i in items if i["tag"] == "node_data" and i["data"] == "x;y;z"]
    velocity = [i for i in items if i["tag"] == "node_data" and i["data"] == "vx;vy;vz"]
    stress = [i for i in items if i["tag"] == "element_data" and set((i["data"] or "").split(";")) == STRESS]
    return {"doc": doc, "items": items, "position": position, "velocity": velocity, "stress": stress}


def test_a_comparison_session_locks_its_plan_and_its_root_asks_for_all_nodes_and_all_elements(world, comparison):
    assert json.loads((comparison.path / "session.json").read_bytes())["output_plan"] == "comparison"
    assert json.loads((world.main.path / "session.json").read_bytes())["output_plan"] == "ordinary"
    p = plan_items(comparison)
    nodes, elements = p["doc"].node_ids(), ts.comparison_element_ids(p["doc"])
    assert len(elements) < len(ts.febio_element_ids(p["doc"])), "the fixture has no rigid-stub element to leave out"
    assert len(p["position"]) == len(p["velocity"]) == len(p["stress"]) == 1 and len(p["items"]) == 3, p["items"]
    for item in p["position"] + p["velocity"]:
        assert item["ids"] is None or item["ids"] == nodes, item
    assert p["stress"][0]["ids"] == elements, "the stress request is not every deformable and spring element"
    assert {k: p[k][0]["file"] for k in FILES} == FILES
    ordinary = plan_items(world.main)
    assert ordinary["velocity"] == [] and ordinary["stress"] == [], "the ordinary root asks for velocity or stress"
    for name in ("a", "b"):  # 3.2: the output plan comes from the root; a restart input carries no <Output>
        assert ts.Input(sd(comparison, name) / "model.feb").root.find("Output") is None, name


@pytest.mark.parametrize("name, frames", [("root", range(1, ROOT_END + 1)), ("a", range(ROOT_END + 1, A_END + 1)),
                                          ("b", range(A_END + 1, B_END + 1))])
def test_each_comparison_state_keeps_position_velocity_and_stress_of_everything_at_its_own_frames(
        comparison, name, frames):
    p = plan_items(comparison)
    ids = {"position": p["doc"].node_ids(), "velocity": p["doc"].node_ids(),
           "stress": ts.comparison_element_ids(p["doc"])}
    width = {"position": 3, "velocity": 3, "stress": 6}
    want = [f / ts.FPS for f in frames]
    for key, file in FILES.items():
        path = sd(comparison, name) / file
        assert path.is_file(), f"{name}: the state does not keep {file}"
        recs = ts.records(path)
        assert [t for t, _ in recs] == pytest.approx(want, abs=1e-8), (name, file)
        for t, rows in recs:
            assert [r[0] for r in rows] == ids[key], (name, file, t)
            assert all(len(r) == 1 + width[key] for r in rows)


def test_the_two_lineages_never_share_a_state_and_differ_only_in_the_plan(world, comparison):
    """Same revision, same root segment, same locked settings: the comparison root differs from the ordinary root in
    output_plan_sha256 (and session_id) only; every comparison state carries its root's plan; the published arrays
    are the same (an otherwise ordinary session); and a state of one lineage is no parent in the other."""
    w, mine, theirs = world, comparison, world.main
    a, b = identity(mine, "root"), identity(theirs, "root")
    assert mine.states["root"] != theirs.states["root"]
    assert a["output_plan_sha256"] != b["output_plan_sha256"] and a["session_id"] != b["session_id"]
    same = ("input_sha256", "settings_sha256", "build_id", "parent_state_id", "policy", "version")
    assert {k: a[k] for k in same} == {k: b[k] for k in same}
    assert (sd(mine, "root") / "output_plan.json").read_bytes() != (sd(theirs, "root") / "output_plan.json").read_bytes()
    for name in ("a", "b"):
        assert identity(mine, name)["output_plan_sha256"] == a["output_plan_sha256"], name
        assert (sd(mine, name) / "output_plan.json").read_bytes() == (sd(mine, "root") / "output_plan.json").read_bytes()
    for name in ("root", "a", "b"):
        pm, om = manifest(sd(mine, name)), manifest(sd(theirs, name))
        c.ok(c.cli("results", "inspect", sd(mine, name)))
        for layer in ("physics", "final"):
            assert tissue_stream(pm, w, layer)["array"]["sha256"] == tissue_stream(om, w, layer)["array"]["sha256"]
    proc, journal = advance(w, theirs, mine.states["a"], w.seg["b"], "cross_lineage")
    err = c.error(proc)
    assert err["code"] == "missing" and err["at"] == "--parent", err
    assert calls(journal) == []


@pytest.mark.parametrize("defect, field", [("truncated_row", "rows"), ("wrong_time", "time")])
def test_a_bad_record_in_a_comparison_childs_stress_file_is_refused_at_that_file_and_publishes_nothing(
        world, defect, field):
    """2.9 `invalid` row (84a8051): record faults point at "`<文件>#/records/<i>/time` 或 `<文件>#/records/<i>/rows`",
    the file being the one at fault. The stand-in spoils record N_A // 2 of the child's stresses.txt only (a row cut
    to three components, or its time half a frame off); positions.txt and velocities.txt stay right. The solver ran,
    nothing is published, and the same request without the fault then succeeds."""
    w = world
    s = session(w, f"cmp_{defect}", ("root",), more=("--comparison",))
    snaps, ptr, listing = snapshot(s)
    proc, journal = advance(w, s, s.states["root"], w.seg["a"], f"cmp_{defect}", stress_defect=defect,
                            fail_on="restart")
    err = c.error(proc)
    assert err["code"] == "invalid" and err["at"] == f"stresses.txt#/records/{N_A // 2}/{field}", err
    assert len(calls(journal)) == 1, "the stand-in did not run: the refusal is not about its records"
    unchanged(s, snaps, ptr, listing)
    out, _ = advance_ok(w, s, s.states["root"], w.seg["a"], f"cmp_{defect}_again")
    assert out["reused"] is False and ts.current(s.path) == out["state_id"]


N_A = A_END - ROOT_END  # records a child A writes (frames ROOT_END + 1 .. A_END)


def test_a_session_folder_of_exactly_100_characters_runs_a_root_and_a_child(world):
    """2.9 (84a8051): `--out`'s full path may hold up to 100 characters, so 100 must work through root and child, and
    the deepest file the session then holds stays within Windows' 259 characters (the page's reason)."""
    w = world
    base = w.tmp.resolve() / "l"
    if len(str(base)) > 90:
        pytest.skip(f"NOT VERIFIED: the test folder {base} leaves no room for a 100-character session path")
    base.mkdir()
    path = _path_of_length(base, 100)
    created = c.ok(ts.create(w.revision, w.store, path, w.env, profile=w.profile, threads=1))
    s = Session(path, created)
    root, _ = advance_ok(w, s, "root", w.seg["root"], "len100_root")
    child, _ = advance_ok(w, s, root["state_id"], w.seg["a"], "len100_a")
    assert ts.current(path) == child["state_id"] and child["reused"] is False
    s.states.update(root=root["state_id"], a=child["state_id"])
    assert (sd(s, "a") / "results.json").is_file()
    c.ok(c.cli("results", "inspect", sd(s, "a")))
    deepest = max(len(str(p)) for p in path.rglob("*"))
    assert deepest <= 259, deepest


# --- closing the slice-3 mutation survivors 5b and 9 --------------------------------------------------------------------


@pytest.mark.parametrize("spec", [{"defect": "error_termination"}, {"log_ends_early": True}],
                         ids=["error_termination", "last_convergence_short_of_the_end"])
def test_a_run_whose_log_fails_while_its_restart_files_are_complete_is_solver_failed_and_publishes_nothing(world, spec):
    """2.9 `solver_failed` (`model.log`): "日志出现错误终止" and "最后收敛时刻未达计划末时". The stand-in leaves the
    records and the final archive of a good run (tests/test_t47_harness.py proves it), so only the log tells: the
    command must say solver_failed at model.log, publish nothing, keep the pointer, and the same request without the
    fault must then run (the control)."""
    w = world
    s = session(w, "log_fails", ("root",))
    snaps, ptr, listing = snapshot(s)
    segment = seg(w, "log_fails", s2.probe_doc(8))
    proc, journal = advance(w, s, s.states["root"], segment, "log_fails", fail_on="restart", **spec)
    err = c.error(proc)
    assert err["code"] == "solver_failed" and err["at"] == "model.log", err
    assert len(calls(journal)) == 1, "the stand-in did not run"
    unchanged(s, snaps, ptr, listing)
    out, _ = advance_ok(w, s, s.states["root"], segment, "log_fails_again")
    assert out["reused"] is False and ts.current(s.path) == out["state_id"]


def test_a_package_whose_stream_array_has_other_bytes_is_refused_by_inspect_at_that_array(world, tmp_path):
    """2.10 / 2.9: an exported package is read as strictly as a live state; one stream array with the same size and one
    bit flipped is refused as digest_mismatch at that member's path, while an untouched copy of the same package
    inspects. The live state it came from is untouched."""
    w = world
    live = sd(w.main, "a") / "results.json"
    good, bad = tmp_path / "good", tmp_path / "bad"
    c.ok(c.cli("results", "export-state", live, "--out", good))
    shutil.copytree(good, bad)
    m = manifest(bad)
    arrays = [x["array"]["path"] for x in m["streams"] if x["available"]]
    assert arrays, "the package has no available stream to damage"
    target = arrays[len(arrays) // 2]
    size = (bad / target).stat().st_size
    _flip(bad / target)
    assert (bad / target).stat().st_size == size
    c.ok(c.cli("results", "inspect", good / "results.json"))
    err = c.error(c.cli("results", "inspect", bad / "results.json"))
    assert err["code"] == "digest_mismatch" and err["at"] == target, err
    c.ok(c.cli("results", "inspect", live))
