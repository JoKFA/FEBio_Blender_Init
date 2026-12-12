"""T-57 S4, everyday level: check (d) under session policy /2 (tip set, per element) and what the policy version does to
old sessions. Names, report keys and refusal places are pinned in E:\\audit\\asrp_t57\\s4\\API_S4.md.

The rule (DESIGN 11, P0-8, P1-15): on the full per-frame ratio arrays, non-finite, inverted, zero and `< 0.5` fail on every
mesh; `> 2.0` fails on a marked (generated) mesh outside its tip set, and is only reported inside it
(`volume_ratio_at_tip`) and on an unmarked mesh (`volume_ratio_unmarked_mesh`); `0.5` and `2.0` exactly pass.

Expected values come from the arithmetic of the helper meshes below (a tet's ratio is set by the height of its apex, so it
is the number written in the table; rest volumes are `scale**3 / 6`), never from the code under test. Policy /1 is
judged against the sealed fixture of tests/fixtures/t57/session_v1 (made by the program before T-57) and its expected
outputs. The real entry on a split generated mesh with the stand-in solver is tests/test_t57_checks_d_session.py (heavy).
"""

import copy
import hashlib
import json
import shutil
import zipfile
from pathlib import Path
from types import SimpleNamespace

import c02_support as c
import numpy as np
import pytest

from asrp_core import session_checks, tetmesh
from asrp_core.revision_store import RevisionError

P1, P2 = "asrp-session-checks/1", "asrp-session-checks/2"
OID_A, OID_B = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa", "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
ELEMENT0 = 1001  # the FEBio element id of tet 0, as on the T-47 scenes
TIP, AT, UN = "volume_ratio_at_tip", "volume_ratio_at_tip", "volume_ratio_unmarked_mesh"
OLD = "volume_ratio_out_of_range"
CODES = {AT, UN, OLD}
SECOND = (1, 2)  # a frame number is not a row number: the tests below give frames that differ from their row


# --- hand-made meshes: N disjoint tets, tet i has scale s_i (a power of two, so ratios are exact) ---------------------


def tissue(oid, ratios, *, tips, scales=None, kind=None, element0=ELEMENT0):
    """One tissue: `ratios` (F, N), `tips` a list (marked mesh, [] = welded) or None (unmarked). Tet i is the unit tet
    scaled by scales[i]; its apex stands at s*ratio, so deformed volume = s**3 * ratio / 6 and rest volume = s**3 / 6."""
    ratios = np.asarray(ratios, dtype=float)
    f, n = ratios.shape
    scales = np.ones(n) if scales is None else np.asarray(scales, dtype=float)
    unit = np.array([[0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]])
    rest = np.concatenate([unit * scales[i] + [100.0 * i, 0.0, 0.0] for i in range(n)])
    frames = np.repeat(rest[None], f, axis=0)
    for i in range(n):
        frames[:, 4 * i + 3, 2] = scales[i] * ratios[:, i]
    tets = np.arange(4 * n).reshape(n, 4)
    row = {"object_id": oid, "kind": "generated" if tips is not None else (kind or "fine"), "lattice": None}
    if tips is not None:
        row["tip_tets"] = list(tips)
    return SimpleNamespace(oid=oid, mesh=tetmesh.TetMesh(rest, tets), frames=frames, row=row, n=n, element0=element0,
                           scales=scales)


def snapshot(*tissues):
    record = dict(physics_length_scale=0.5, numbering=dict(tissues=[dict(object_id=t.oid, elements=[t.element0, t.element0 + t.n - 1])
                                          for t in tissues]),
                  meshes=[t.row for t in tissues],
                  profile=dict(effective=dict(meshes={t.oid: {k: t.row[k] for k in ("kind", "lattice")}
                                                      for t in tissues})))
    return SimpleNamespace(record=record, meshes={t.oid: t.mesh for t in tissues}, attachments_by_id={},
                           embeddings={t.oid: {} for t in tissues}, anchor_positions_febio={}, skins={}, rests={})


def evaluate(policy, *tissues, frames=None):
    """(`ok`, report) or (`fail`, error details) of `session_checks.evaluate` on stub tissues."""
    count = len(tissues[0].frames)
    frames = list(range(count)) if frames is None else list(frames)
    try:
        report = session_checks.evaluate(
            snapshot(*tissues), dict(initialization=None, landmarks={}), frames, {}, np.zeros((count, 0, 3)),
            {t.oid: t.frames for t in tissues}, {}, {}, policy=policy)
    except RevisionError as exc:
        return "fail", exc.details
    return "ok", report


def ones(frames, n, **cells):
    """(frames, n) ratios of 1.0 except {(frame, tet): ratio}; keys are written `f<frame>t<tet>`."""
    r = np.ones((frames, n))
    for key, value in cells.items():
        f, t = key[1:].split("t")
        r[int(f), int(t)] = value
    return r


def volume_entries(report):
    return {w["code"]: w for w in report["warnings"] if w["code"] in CODES}


def failed_at(details, oid=OID_A):
    return details["code"] == "invalid" and details["at"] == f"checks.json#/objects/{oid}/checks/d"


MESHES = {"marked": [1], "welded": [], "unmarked": None}  # three tets: 0 and 2 are not tips, 1 is the tip (when marked)


def three(kind, **cells):
    return tissue(OID_A, ones(3, 3, **cells), tips=MESHES[kind])


# --- the helper makes the ratios it says (a broken helper must not make a test pass) -----------------------------------


# --- 1. the /2 rule per element ----------------------------------------------------------------------------------------

JUST_ABOVE, JUST_BELOW = 2.000001, 0.499999


@pytest.mark.parametrize("kind", MESHES)
def test_ratios_exactly_on_both_ends_pass_on_every_mesh_without_any_volume_warning(kind):
    """0.5 and 2.0 exactly pass, on a tip and on a non-tip tet, on a marked, a welded and an unmarked mesh."""
    status, report = evaluate(P2, three(kind, f1t0=0.5, f1t1=2.0, f2t2=2.0, f2t1=0.5))
    assert status == "ok", report
    assert volume_entries(report) == {} and report["objects"][OID_A]["checks"]["d"]["passed"] is True


@pytest.mark.parametrize("kind, tet, outcome", [
    ("marked", 0, "fail"), ("marked", 2, "fail"), ("marked", 1, AT),  # tet 1 is the tip
    ("welded", 0, "fail"), ("welded", 1, "fail"),  # a welded mesh has an empty tip set: every exceedance fails
    ("unmarked", 0, UN), ("unmarked", 1, UN),  # no tip set to tell a tip from a bad element: reported
])
def test_above_two_fails_outside_the_tip_set_and_is_reported_inside_it_and_on_an_unmarked_mesh(kind, tet, outcome):
    status, got = evaluate(P2, three(kind, **{f"f1t{tet}": JUST_ABOVE}))
    if outcome == "fail":
        assert status == "fail" and failed_at(got), got
        assert (got["actual"]["tet"], got["actual"]["element"], got["actual"]["frame"]) == (tet, ELEMENT0 + tet, 1)
        assert got["actual"]["ratio"] == pytest.approx(JUST_ABOVE, rel=1e-12)
        return
    assert status == "ok", got
    assert set(volume_entries(got)) == {outcome}, got["warnings"]  # one code, and never the /1 code
    entry = volume_entries(got)[outcome]
    assert (entry["count"], entry["tets"], entry["worst"]["tet"], entry["worst"]["frame"]) == (1, 1, tet, 1)


@pytest.mark.parametrize("kind", MESHES)
@pytest.mark.parametrize("tet", [0, 1, 2])
def test_below_half_fails_on_every_mesh_tip_or_not(kind, tet):
    status, got = evaluate(P2, three(kind, **{f"f2t{tet}": JUST_BELOW}))
    assert status == "fail" and failed_at(got), got
    assert (got["actual"]["tet"], got["actual"]["element"], got["actual"]["frame"]) == (tet, ELEMENT0 + tet, 2)
    assert got["actual"]["ratio"] == pytest.approx(JUST_BELOW, rel=1e-12)


@pytest.mark.parametrize("kind", MESHES)
@pytest.mark.parametrize("tet", [0, 1])
@pytest.mark.parametrize("bad", [-0.1, 0.0, float("nan"), float("inf")], ids=["inverted", "zero", "nan", "inf"])
def test_inverted_zero_and_non_finite_fail_on_every_mesh(kind, tet, bad):
    status, got = evaluate(P2, three(kind, **{f"f1t{tet}": bad}))
    assert status == "fail" and failed_at(got), got


def test_mixed_tip_and_non_tip_exceedances_in_one_frame_fail_on_the_non_tip_one_not_the_larger_tip_one():
    """The tip tet (1) goes to 3.5, a non-tip tet (2) to 2.5 in the same frame: the failure names the non-tip tet."""
    status, got = evaluate(P2, three("marked", f1t1=3.5, f1t2=2.5))
    assert status == "fail" and failed_at(got), got
    assert (got["actual"]["tet"], got["actual"]["frame"]) == (2, 1)
    assert got["actual"]["ratio"] == pytest.approx(2.5, rel=1e-12)
    _, same = evaluate(P2, three("unmarked", f1t1=3.5, f1t2=2.5))  # nothing to tell tips: both are only reported
    entry = volume_entries(same)[UN]
    assert (entry["count"], entry["tets"], entry["worst"]["tet"]) == (2, 2, 1) and set(volume_entries(same)) == {UN}


def test_the_tip_report_has_the_counts_the_arithmetic_gives_in_absolute_frames_and_numbering_ids():
    """Tips 1 and 3 (scales 1 and 4): tet 1 is above 2.0 at frames 11 (2.5) and 12 (3.0), tet 3 at frame 12 (2.25).
    Pairs 3, distinct tets 2, worst = tet 1 at frame 12 ratio 3.0; over-limit REST volume = 1/6 + 64/6 mm^3."""
    t = tissue(OID_A, ones(4, 4, f1t1=2.5, f2t1=3.0, f2t3=2.25), tips=[1, 3], scales=[1, 1, 2, 4])
    status, report = evaluate(P2, t, frames=[10, 11, 12, 13])
    assert status == "ok", report
    assert set(volume_entries(report)) == {AT}
    e = volume_entries(report)[AT]
    assert (e["object_id"], e["count"], e["tets"], e["volume_basis"], e["expected"]) == (OID_A, 3, 2, "rest", [0.5, 2.0])
    assert e["worst"]["tet"] == 1 and e["worst"]["element"] == ELEMENT0 + 1 and e["worst"]["frame"] == 12
    assert e["worst"]["ratio"] == pytest.approx(3.0, rel=1e-12) and e["worst"]["object_id"] == OID_A
    assert e["over_limit_rest_volume_mm3"] == pytest.approx(65 / 6, rel=1e-12)
    assert sorted((x["frame"], x["tet"]) for x in e["examples"]) == [(11, 1), (12, 1), (12, 3)]
    assert all(x["element"] == ELEMENT0 + x["tet"] and x["object_id"] == OID_A for x in e["examples"])


def test_a_sub_segments_failure_names_the_absolute_frame_not_the_row_and_not_a_shifted_one():
    """A child segment's frames are 40..43: the offender is in the third row (index 2), which is frame 42."""
    status, got = evaluate(P2, three("marked", f2t0=2.4), frames=[40, 41, 42])
    assert status == "fail" and got["actual"]["frame"] == 42 and got["actual"]["tet"] == 0, got
    status, report = evaluate(P2, three("marked", f2t1=2.4), frames=[40, 41, 42])
    assert status == "ok" and volume_entries(report)[AT]["worst"]["frame"] == 42


def test_more_than_100_over_limit_tets_are_classified_on_the_full_arrays_not_on_the_capped_examples():
    """150 tip tets exceed 2.0 at frame 1, filling any 100-example summary; ONE non-tip tet (299) exceeds only at
    frame 2. The failure must name it. Without it the 150 tips are reported with 100 examples and the exact counts."""
    n, tips = 300, list(range(150))
    cells = {f"f1t{i}": 2.5 for i in tips}
    status, got = evaluate(P2, tissue(OID_A, ones(3, n, f2t299=2.2, **cells), tips=tips))
    assert status == "fail" and failed_at(got), got
    assert (got["actual"]["tet"], got["actual"]["element"], got["actual"]["frame"]) == (299, ELEMENT0 + 299, 2)
    status, report = evaluate(P2, tissue(OID_A, ones(3, n, **cells, **{f"f2t{i}": 2.5 for i in tips}), tips=tips))
    assert status == "ok", report
    e = volume_entries(report)[AT]
    assert (e["count"], e["tets"]) == (300, 150) and e["over_limit_rest_volume_mm3"] == pytest.approx(150 / 6, rel=1e-12)
    assert len(e["examples"]) == 100 and e["examples"] == sorted(e["examples"], key=lambda x: (x["frame"], x["tet"]))
    assert {x["frame"] for x in e["examples"]} == {1}


def test_two_tissues_are_judged_each_by_its_own_tip_set_and_mark():
    marked = tissue(OID_A, ones(3, 3, f1t1=2.5), tips=[1])
    unmarked = tissue(OID_B, ones(3, 3, f1t0=2.5, f2t2=2.5), tips=None, element0=5001)
    status, report = evaluate(P2, marked, unmarked)
    assert status == "ok", report
    by_object = {(w["object_id"], w["code"]): w for w in report["warnings"] if w["code"] in CODES}
    assert set(by_object) == {(OID_A, AT), (OID_B, UN)}
    assert (by_object[OID_A, AT]["count"], by_object[OID_B, UN]["count"]) == (1, 2)
    assert by_object[OID_B, UN]["worst"]["element"] in (5001, 5003)  # the second tissue's own numbering
    broken = tissue(OID_A, ones(3, 3, f1t0=2.5), tips=[1])  # a non-tip exceedance in the first tissue
    status, got = evaluate(P2, broken, tissue(OID_B, ones(3, 3, f1t0=2.5), tips=None, element0=5001))
    assert status == "fail" and failed_at(got, OID_A), got


# --- policy /1 is today's rule, kept for old sessions ---------------------------------------------------------------------


@pytest.mark.parametrize("kind", MESHES)
def test_policy_one_only_warns_outside_the_band_whatever_the_mesh_carries(kind):
    """The same arrays that fail or report under /2: under /1 they warn with the /1 code and publish."""
    status, report = evaluate(P1, three(kind, f1t0=2.5, f1t1=3.0, f2t2=0.4))
    assert status == "ok", report
    assert {w["code"] for w in report["warnings"] if w["code"] in CODES} == {OLD}
    (w,) = [w for w in report["warnings"] if w["code"] == OLD]
    assert w["count"] == 3 and w["worst"]["ratio"] == pytest.approx(3.0, rel=1e-12)
    assert w["worst"]["frame"] == 1 and w["expected"] == [0.5, 2.0]


@pytest.mark.parametrize("bad", [-0.1, 0.0, float("nan")])
def test_policy_one_still_fails_inverted_zero_and_non_finite_volumes(bad):
    status, got = evaluate(P1, three("unmarked", f1t0=bad))
    assert status == "fail" and failed_at(got), got


# --- 3. policy versions on the sealed /1 fixture -----------------------------------------------------------------------

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "t57" / "session_v1"
SEALED = ("build_id", "output_plan", "policy", "solver_settings")


@pytest.fixture(scope="module")
def v1_session(tmp_path_factory) -> Path:
    root = tmp_path_factory.mktemp("s4v1") / "session"
    with zipfile.ZipFile(FIXTURE / "session.zip") as z:
        z.extractall(root)
    return root


@pytest.fixture
def v1_copy(v1_session, tmp_path) -> Path:
    shutil.copytree(v1_session, tmp_path / "s")
    return tmp_path / "s"


def only_state(session: Path) -> Path:
    (state,) = (session / "states").iterdir()
    return state


def reseal(session: Path, **changes):
    """Edit session.json and recompute the seal, so the edit under test is the only difference."""
    path = session / "session.json"
    doc = json.loads(path.read_bytes())
    doc.update(changes)
    doc["seal"] = c.sha(c.canonical({k: doc[k] for k in SEALED}))
    path.write_bytes(c.canonical(doc))


def advance_v1(session: Path, tmp_path):
    seg = tmp_path / "segment.json"
    seg.write_text(json.dumps({"format": "asrp-segment/1", "fps": 30, "start_frame": 0, "end_frame": 3, "drivers": {},
                               "landmarks": {}, "initialization": {"kind": "gravity", "settle_until_frame": 3}}),
                   encoding="utf-8")
    return c.cli_in_process("session", "advance", session, "--parent", "root", "--segment", seg)


def test_advance_on_a_policy_one_session_is_refused_as_unsupported_and_writes_nothing(v1_copy, tmp_path):
    before = {p.relative_to(v1_copy).as_posix(): p.read_bytes() for p in sorted(v1_copy.rglob("*")) if p.is_file()}
    err = c.error(advance_v1(v1_copy, tmp_path))
    assert (err["code"], err["at"], err["actual"]) == ("unsupported", "session.json#/policy", P1), err
    assert "re-create" in err["message"].lower(), err
    after = {p.relative_to(v1_copy).as_posix(): p.read_bytes() for p in sorted(v1_copy.rglob("*")) if p.is_file()}
    assert after == before, "a refused advance must not touch the session"


def test_an_unknown_policy_is_refused_by_advance_clear_archive_and_deep_audit(v1_copy, tmp_path):
    reseal(v1_copy, policy="asrp-session-checks/9")
    state = only_state(v1_copy)
    runs = {"advance": advance_v1(v1_copy, tmp_path),
            "clear-archive": c.cli_in_process("session", "clear-archive", v1_copy, "--state", state.name),
            "deep": c.cli_in_process("results", "inspect", "--deep", state)}
    for name, proc in runs.items():
        err = c.error(proc)
        assert (err["code"], err["at"]) == ("unsupported", "session.json#/policy"), (name, err)
    assert (state / "cache").is_dir() and any((state / "cache").iterdir()), "an unknown policy removed nothing"


def test_clear_archive_still_works_on_a_policy_one_session(v1_copy):
    state = only_state(v1_copy)
    cache = sorted(p.name for p in (state / "cache").iterdir())
    assert cache, "the fixture state has a restart cache"
    out = c.ok(c.cli_in_process("session", "clear-archive", v1_copy, "--state", state.name))
    assert out["removed"] is True and out["state_id"] == state.name
    assert not any((state / "cache").iterdir()) if (state / "cache").exists() else True
    c.ok(c.cli_in_process("results", "inspect", state))  # the cleared state still reads (its results never named the cache)


def test_a_live_state_whose_session_names_another_policy_than_its_identity_is_refused(v1_copy):
    """The live reader checks session.json#/policy against state.json#/identity/policy (P1-16): both are known policies
    here, so only the mismatch can be what refuses it."""
    state = only_state(v1_copy)
    c.ok(c.cli_in_process("results", "inspect", state))  # the unedited session reads
    reseal(v1_copy, policy=P2)
    err = c.error(c.cli_in_process("results", "inspect", state))
    assert (err["code"], err["at"]) == ("invalid", "state.json#/identity/policy"), err


def test_an_export_bundle_is_judged_by_its_own_identity_not_by_the_current_policy(v1_copy, tmp_path):
    """A /1 state exports as a /1 package that lists checks.json as /1 and reads on; the same package with that one
    listing changed to the current policy is refused. (An implementation that lists by `POLICY`, or that accepts any
    known policy, fails one of the two.)"""
    state = only_state(v1_copy)
    out = tmp_path / "pack"
    c.ok(c.cli_in_process("results", "export-state", state, "--out", out))
    manifest = json.loads((out / "results.json").read_bytes())
    listed = next(e for e in manifest["evidence"] if e["path"] == "checks.json")
    assert listed["format"] == P1
    assert json.loads((out / "state.json").read_bytes())["identity"]["policy"] == P1
    c.ok(c.cli_in_process("results", "inspect", out))
    forged = copy.deepcopy(manifest)
    next(e for e in forged["evidence"] if e["path"] == "checks.json")["format"] = P2
    shutil.copytree(out, tmp_path / "forged")
    (tmp_path / "forged" / "results.json").write_bytes(c.canonical(forged))
    err = c.error(c.cli_in_process("results", "inspect", tmp_path / "forged"))
    assert err["code"] == "invalid" and err["at"].startswith("results.json"), err


# --- a /1 session keeps reading, replaying and exporting what the program before T-57 printed -------------------------------
# The fixture was made BEFORE any T-57 code by the program of `main` at 946fc93 (synthetic 4x4x4 cube scene, the stand-in solver,
# one `session advance` with a pushed free node, so the run carries a real `volume_ratio_out_of_range` warning). The expected
# outputs are the files that program printed then, not recomputed from the code under test.

EXPECTED = FIXTURE / "expected"


@pytest.fixture(scope="module")
def state(v1_session) -> Path:
    return only_state(v1_session)


def expected(name: str) -> str:
    return (EXPECTED / name).read_text(encoding="utf-8")


def same_json(proc, name: str):
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    assert json.loads(proc.stdout) == json.loads(expected(name))
    assert proc.stdout.strip() == expected(name).strip()  # and the same bytes of the one JSON line


def test_results_inspect_prints_what_the_v1_program_printed(state):
    same_json(c.cli("results", "inspect", state), "results_inspect.json")


def test_deep_audit_replays_the_v1_session_and_prints_what_the_v1_program_printed(state):
    proc = c.cli("results", "inspect", "--deep", state)
    if json.loads((state / "attempt.json").read_bytes())["numpy_version"] != np.__version__:
        err = c.error(proc)  # the deep audit pins NumPy: another NumPy is refused by design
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
