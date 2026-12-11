"""M-1 and M-1b through the explicit session CLI, with a synthetic solver and a directly authored v2 box.

The stand-ins move tissue by the plate's translation read from the .feb curves. The hand expectations are
physics = rest + d_f and final = physics + W @ T_f. Historical candidate and prototype judges remain until retirement.

- the build record and the candidate run turn a v2 revision into the same model the prototype generator writes (only
  the documented skull change: absent head driver -> six zero curves, load controllers renumbered);
- the planned motion reaches the solver (the plate curves carry it), the output text is read back in order, both
  layers are the right arrays (physics = rest + d_f; final = physics + W @ T_f), the PC2 is the float32 cast;
- a material edit makes a new revision and build whose model differs from the first in the tissue E line alone.

The real-solver counterparts, against the sealed baselines, are in tests/test_t46_real.py (heavy).
Expected values: hand calculation (tests/t46_scene.py), the unchanged v1 generator (`asrp_core.generate`) and the v1
`asrp run` of the same scene through the same stand-in. Never the new code's own output.
"""

import hashlib
import json
from pathlib import Path

import c02_support as c
import numpy as np
import pytest
import t46_scene as t
import t47_session as ts

TOL = 1e-9  # mm; the hand values are exact in binary, the rest is float64 rounding of a barycentric sum


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def tree_digest(folder: Path) -> dict:
    return {p.relative_to(folder).as_posix(): sha(p) for p in sorted(folder.rglob("*")) if p.is_file()}


@pytest.fixture(scope="module")
def v1_inputs(tmp_path_factory):
    """Inputs shared by the legacy reference and the candidate milestones."""
    tmp = tmp_path_factory.mktemp("t46_milestone")
    v1 = t.make_v1(tmp / "v1")
    motion = t.make_motion(tmp / "v1")
    return {"tmp": tmp, "v1": v1, "motion": motion, "env": t.standin(tmp)}


@pytest.fixture(scope="module")
def v1_reference(v1_inputs):
    base, motion = v1_inputs["tmp"], v1_inputs["motion"]
    ref = c.cli("run", base / "v1" / "scene.json", motion, "--runs-dir", base / "v1runs",
                "--name", "ref", "--threads", "1", extra_env=v1_inputs["env"])
    assert ref.returncode == 0, ref.stdout + ref.stderr
    return t.run_folder(ref)


@pytest.fixture(scope="module")
def world(v1_inputs):
    tmp = v1_inputs["tmp"]
    store = tmp / "store"
    box = t.make_v2(tmp / "cube", store)
    rev1 = box["revision"]
    return {**v1_inputs, "box": box, "store": store, "rev1": rev1, "object_id": t.tissue_id(rev1, store)}


def pipeline(world, revision: str, tag: str) -> dict:
    tmp, store = world["tmp"], world["store"]
    built = t.build(revision, store, tmp / f"build_{tag}")
    before = tree_digest(tmp / f"build_{tag}")
    proc = t.candidate_run(tmp / f"build_{tag}", world["motion"], tmp / f"runs_{tag}", world["env"], store=store,
                           name=tag)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    run = t.run_folder(proc)
    inspected = c.cli("results", "inspect", run)
    return {"built": built, "build_dir": tmp / f"build_{tag}", "before": before, "proc": proc, "run": run,
            "manifest": c.ok(inspected), "manifest_stdout": inspected.stdout}


@pytest.fixture(scope="module")
def m1(world):
    return pipeline(world, world["rev1"], "m1")


@pytest.fixture(scope="module")
def m1b_edit(world):
    tmp, store, object_id = world["tmp"], world["store"], world["object_id"]
    patch = tmp / "edit.json"
    patch.write_text(json.dumps({"format": "asrp-scene-patch/1", "ops": [
        {"op": "set_material", "id": object_id, "field": "E_mpa", "value": v1_E_edit()}]}), encoding="utf-8", newline="\n")
    return c.ok(c.cli("scene", "edit", world["rev1"], "--store", store, "--patch", patch))


@pytest.fixture(scope="module")
def m1b(world, m1b_edit):
    tmp = world["tmp"]
    # the same scene as the prototype would have it, authored with the new E: the independent reference
    ref = t.make_v1(tmp / "v1_edit", E=t.E_EDIT)
    t.make_motion(tmp / "v1_edit")
    return {**pipeline(world, m1b_edit["revision"], "m1b"), "edit": m1b_edit, "ref_folder": tmp / "v1_edit",
            "object_id": world["object_id"], "ref": ref}


@pytest.fixture(scope="module")
def session_roots(world, m1b_edit):
    tmp = world["tmp"]
    env = ts.standin(tmp / "session_solver")
    tracks = dict(zip(t.LM, t.landmark_translations().transpose(1, 0, 2).tolist(), strict=True))
    segment = ts.write_segment(tmp, "root.json", ts.segment(0, t.FRAMES - 1, fps=t.FPS,
        initialization={"kind": "non_neutral"}, drivers={"plate_drive": [ts.translation(*d) for d in t.plate_offsets()]},
        landmarks=tracks))
    out = {}
    for tag, revision in (("m1", world["rev1"]), ("m1b", m1b_edit["revision"])):
        session = tmp / tag
        created = c.ok(ts.create(revision, world["store"], session, env, profile="legacy-v1"))
        advanced = c.ok(ts.advance(session, "root", segment, env))
        path = session / advanced["results"]
        manifest = c.ok(c.cli("results", "inspect", path))
        assert manifest["subject"]["state_id"] == advanced["state_id"]
        assert manifest["subject"]["build_id"] == created["build_id"] and manifest["scene"]["revision"] == revision
        out[tag] = dict(run=path.parent, manifest=manifest, object_id=world["object_id"])
    return out


def v1_E_edit() -> float:
    return t.E_EDIT


# --- M-1 ------------------------------------------------------------------------------------------------------------


def test_the_build_record_is_written_with_its_identity_and_the_run_never_changes_it(world, m1):
    built = m1["built"]
    assert set(built) == {"build_id", "manifest", "revision", "store_id", "warnings"}
    assert built["manifest"] == "build.json" and built["revision"] == world["rev1"] and built["warnings"] == []
    record = json.loads((m1["build_dir"] / "build.json").read_text(encoding="utf-8"))
    assert record["format"] == "asrp-build/2" and record["build_id"] == built["build_id"]
    assert record["scene"]["revision"] == world["rev1"] and record["scene"]["store_id"] == built["store_id"]
    # build_id = SHA-256 of the canonical bytes of the record without its build_id (draft section 2)
    rest = {k: v for k, v in record.items() if k != "build_id"}
    assert hashlib.sha256(c.canonical(rest)).hexdigest() == built["build_id"]
    assert tree_digest(m1["build_dir"]) == m1["before"], "the run changed the build folder"


def test_the_cli_run_prints_the_run_folder_first_and_the_completion_line_last(m1):
    lines = m1["proc"].stdout.splitlines()
    assert lines[0].startswith("run folder ") and Path(lines[0][len("run folder "):]) == m1["run"]
    assert lines[-1] == "run COMPLETE: 10 frames", lines[-3:]
    assert any(ln.startswith("report ") for ln in lines)
    assert not (m1["run"] / "results-required.json").exists() or (m1["run"] / "results.json").exists()


def test_the_manifest_says_candidate_cold_start_with_the_builds_identity(world, m1):
    mf = m1["manifest"]
    assert mf["format"] == "asrp-results/1" and set(mf) == {"format", "subject", "scene", "coordinates", "producer",
                                                              "evidence", "status", "timeline", "surfaces", "streams",
                                                              "rigid_tracks"}
    s = mf["subject"]
    assert s["kind"] == "candidate_cold_start" and s["id"].startswith("cold-start.")
    assert s["build_id"] == m1["built"]["build_id"] and s["continuable"] is False
    assert s["session_id"] is None and s["state_id"] is None and s["parent_state_id"] is None
    assert s["recorded_run_id"] == m1["run"].name
    assert mf["scene"]["revision"] == world["rev1"] and mf["scene"]["verification"] == "sealed_build"
    assert mf["status"]["execution"] == "complete" and mf["status"]["verification_scope"] == "sealed_build"
    assert mf["status"]["warnings"] == [] and mf["status"]["plausibility_passed"] is True
    assert mf["timeline"]["absolute_frames"] == list(range(t.FRAMES)) and mf["timeline"]["fps"] == t.FPS
    assert np.allclose(mf["timeline"]["seconds"], [f / t.FPS for f in range(t.FRAMES)], rtol=0, atol=1e-9)


def test_the_published_model_is_the_prototype_generators_model_after_only_the_documented_change(world, m1):
    ref = t.v1_text(world["tmp"] / "v1", world["motion"])
    mine = (m1["run"] / "model.feb").read_text(encoding="iso-8859-1")
    assert t.first_difference(mine, t.normalise(ref)) is None
    # the normaliser itself is shown against the generator: head given an explicit identity track gives the same text
    assert t.first_difference(t.normalise(ref), t.v1_feb_with_zero_head(world["tmp"] / "v1")) is None
    # and the change is real: the unnormalised prototype text has a fixed skull and 6 curves fewer
    assert "skull_fixed" in ref and "skull_fixed" not in mine and mine.count("<load_controller") == ref.count("<load_controller") + 6


def test_the_evidence_holds_the_exact_motion_and_model_bytes(world, m1):
    evidence = {e["sha256"]: e for e in m1["manifest"]["evidence"]}
    assert sha(world["motion"]) in evidence
    assert sha(m1["run"] / "model.feb") in evidence
    for e in m1["manifest"]["evidence"]:
        assert sha(m1["run"] / e["path"]) == e["sha256"] and (m1["run"] / e["path"]).stat().st_size == e["bytes"]


def test_the_physics_layer_is_rest_plus_the_plates_translation_and_matches_the_prototype_run(world, session_roots, v1_reference):
    m1 = session_roots["m1"]
    display = world["box"]["display"]
    mf = m1["manifest"]
    obj = world["object_id"]
    arr = t.load_array(m1["run"], t.stream(mf, obj, "physics")["array"])
    assert arr.dtype == np.float64 and arr.shape == (t.FRAMES, len(display), 3)
    want = t.expected_physics(display)
    assert np.abs(arr - want).max() <= TOL, np.abs(arr - want).max()
    assert np.abs(arr[1:] - arr[:1]).max() > 0.4, "the lips did not move: the test would pass on a still run"
    # the unchanged prototype, same scene, same stand-in: its own display array
    ref_arr = np.load(v1_reference / "physics" / "display.npy")
    assert np.abs(arr - ref_arr).max() <= TOL, np.abs(arr - ref_arr).max()


def test_the_final_layer_adds_the_landmark_layer_to_the_physics(world, session_roots):
    m1 = session_roots["m1"]
    display, w = world["box"]["display"], world["box"]["W"]
    obj = world["object_id"]
    final = t.load_array(m1["run"], t.stream(m1["manifest"], obj, "final")["array"])
    physics = t.load_array(m1["run"], t.stream(m1["manifest"], obj, "physics")["array"])
    assert np.abs(final - t.expected_final(display, w)).max() <= TOL
    layer = np.abs(final - physics).max(axis=(1, 2))
    assert layer[:2].max() == 0.0 and layer[2:].min() > 0.2, layer  # the layer is zero before frame 2 and real after


def test_every_stream_declares_its_header_shape_and_reference(world, m1):
    for s in m1["manifest"]["streams"]:
        if s["available"]:
            assert s["dtype"] == "float64" and s["first_row"] == 0 and s["shape"][0] == t.FRAMES
            header = json.loads((m1["run"] / s["header"]["path"]).read_text(encoding="utf-8"))
            assert header["build_id"] == m1["built"]["build_id"] and header["layer"] == s["layer"]
            assert header["object_id"] == s["object_id"] and header["surface_id"] == s["surface_id"]
        else:
            assert s["array"] is None and s["header"] is None and isinstance(s["reason"], str)
    bones = [s for s in m1["manifest"]["streams"] if s["layer"] == "final" and not s["available"]]
    assert bones and all(s["reason"] == "no_display_processing" for s in bones), bones


def test_the_rigid_tracks_carry_the_plates_motion_and_the_skulls_rest(m1):
    tracks = m1["manifest"]["rigid_tracks"]
    assert len(tracks) == 2
    moved = []
    for tr in tracks:
        m = np.array(tr["transforms"]).reshape(t.FRAMES, 4, 4)
        if np.abs(m[:, :3, 3]).max() > 0:
            moved.append(m)
        else:
            assert np.allclose(m, np.eye(4), atol=0, rtol=0)
    assert len(moved) == 1
    assert np.abs(moved[0][:, :3, 3] - t.plate_offsets()).max() <= TOL


def test_the_playback_export_of_each_layer_is_the_float32_cast_of_that_layer(world, m1, tmp_path):
    obj = world["object_id"]
    for layer in ("physics", "final"):
        s = t.stream(m1["manifest"], obj, layer)
        out = c.ok(c.cli("results", "export-playback", m1["run"], "--object", obj, "--surface", s["surface_id"],
                         "--layer", layer, "--out", tmp_path / layer))
        assert set(out) == {"manifest", "receipt_sha256", "results_sha256"} and out["manifest"] == "playback.json"
        receipt = json.loads((tmp_path / layer / "playback.json").read_text(encoding="utf-8"))
        assert receipt["format"] == "asrp-playback/2" and receipt["layer"] == layer
        assert receipt["subject_kind"] == "candidate_cold_start" and receipt["shape"] == s["shape"]
        pc2 = t.read_pc2(tmp_path / layer / "playback.pc2")
        source = t.load_array(m1["run"], s["array"])
        assert pc2.shape == source.shape and pc2.tobytes() == source.astype("<f4").tobytes()  # bit for bit, sign bits too
    again = c.error(c.cli_in_process("results", "export-playback", m1["run"], "--object", obj, "--surface",
                                     "no-such-surface", "--layer", "physics", "--out", tmp_path / "x"))
    assert again["code"] == "selection_mismatch"


def test_a_bone_has_no_final_layer_and_the_reader_says_why(m1, tmp_path):
    bone = next(s for s in m1["manifest"]["streams"] if s["layer"] == "final" and not s["available"])
    err = c.error(c.cli_in_process("results", "export-playback", m1["run"], "--object", bone["object_id"], "--surface",
                                   bone["surface_id"], "--layer", "final", "--out", tmp_path / "bone"))
    assert err["code"] == "layer_unavailable" and err["at"] == "streams" and err["actual"] == bone["reason"]


def test_inspect_reads_the_folder_the_file_and_the_pinned_digest_alike(m1):
    path = m1["run"] / "results.json"
    by_file = c.cli("results", "inspect", path, "--expect-sha256", sha(path))
    assert c.ok(by_file) == m1["manifest"]
    assert by_file.stdout == m1["manifest_stdout"]
    bad = c.error(c.cli_in_process("results", "inspect", m1["run"], "--expect-sha256", "0" * 64))
    assert bad["code"] == "digest_mismatch"


# --- M-1b -----------------------------------------------------------------------------------------------------------


def test_the_edit_makes_a_new_revision_and_a_new_build_and_the_old_ones_stay_valid(world, m1, m1b):
    assert set(m1b["edit"]) == {"event_id", "parent_revision", "revision", "store_id", "warnings"}
    assert m1b["edit"]["parent_revision"] == world["rev1"] and m1b["edit"]["revision"] != world["rev1"]
    assert m1b["built"]["build_id"] != m1["built"]["build_id"] and m1b["built"]["revision"] == m1b["edit"]["revision"]
    again = t.build(world["rev1"], world["store"], world["tmp"] / "build_again")
    assert again["build_id"] == m1["built"]["build_id"]  # the old revision still builds, to the same identity
    assert (world["tmp"] / "build_again" / "build.json").read_bytes() == (m1["build_dir"] / "build.json").read_bytes()
    assert tree_digest(m1["build_dir"]) == m1["before"]


def test_the_new_model_differs_from_the_old_in_the_tissue_E_line_alone(session_roots):
    m1, m1b = session_roots["m1"], session_roots["m1b"]
    old = (m1["run"] / "model.feb").read_text(encoding="iso-8859-1").splitlines()
    new = (m1b["run"] / "model.feb").read_text(encoding="iso-8859-1").splitlines()
    assert len(old) == len(new)
    diff = [(a, b) for a, b in zip(old, new, strict=True) if a != b]
    assert diff == [(f"      <E>{t.E_BASE!r}</E>", f"      <E>{t.E_EDIT!r}</E>")], diff


def test_the_edited_model_is_what_the_prototype_writes_for_the_same_scene_with_the_new_E(m1b):
    ref = t.v1_text(m1b["ref_folder"], m1b["ref_folder"] / "motion.json")
    assert t.first_difference((m1b["run"] / "model.feb").read_text(encoding="iso-8859-1"), t.normalise(ref)) is None


def test_the_stored_spring_stiffness_is_untouched_by_the_material_edit(world, m1, m1b):
    def springs(run):
        text = (run / "model.feb").read_text(encoding="iso-8859-1")
        return [ln for ln in text.splitlines() if "<E>" in ln][1:], text.count('type="linear spring"')
    # the prototype groups springs by stiffness within 2 %, so the count comes from the unchanged generator
    prototype = t.v1_text(world["tmp"] / "v1", world["motion"]).count('type="linear spring"')
    assert prototype > 0 and springs(m1["run"]) == springs(m1b["run"]) and springs(m1["run"])[1] == prototype


def test_the_edited_run_publishes_the_same_kind_of_manifest_with_the_new_identity(world, m1b):
    mf = m1b["manifest"]
    assert mf["subject"]["kind"] == "candidate_cold_start" and mf["subject"]["build_id"] == m1b["built"]["build_id"]
    assert mf["scene"]["revision"] == m1b["edit"]["revision"]
    display = world["v1"]["display"]
    arr = t.load_array(m1b["run"], t.stream(mf, m1b["object_id"], "physics")["array"])
    assert np.abs(arr - t.expected_physics(display)).max() <= TOL  # the stand-in ignores E: the geometry cannot change


# --- the judges, shown to pass on the prototype and to fail on bad cases (they run without the new commands) ---------


def test_the_hand_values_and_the_normaliser_are_confirmed_by_the_unchanged_prototype(v1_inputs, v1_reference):
    info = v1_inputs["v1"]
    assert t.worst(np.load(v1_reference / "physics" / "display.npy"), t.expected_physics(info["display"]))[0] <= TOL
    assert t.worst(np.load(v1_reference / "final" / "display.npy"), t.expected_final(info["display"], info["W"]))[0] <= TOL
    folder = v1_inputs["tmp"] / "v1"
    text = t.v1_text(folder, v1_inputs["motion"])
    assert t.first_difference(t.normalise(text), t.v1_feb_with_zero_head(folder)) is None


def test_the_array_judge_fails_a_two_nanometre_nudge_a_row_swap_and_a_missing_frame(tmp_path):
    info = t.make_v1(tmp_path / "v1")
    want = t.expected_physics(info["display"])
    assert t.worst(want.copy(), want)[0] == 0.0
    nudged = want.copy()
    nudged[7, 40, 1] += 2e-9
    assert t.worst(nudged, want) == (pytest.approx(2e-9, rel=1e-3), (7, 40, 1)) and t.worst(nudged, want)[0] > TOL
    swapped = want.copy()
    swapped[9, [3, 60]] = swapped[9, [60, 3]]
    assert not np.array_equal(want[9, 3], want[9, 60]) and t.worst(swapped, want)[0] > TOL
    assert t.worst(want[:-1], want)[0] == float("inf")


def test_the_model_judge_names_a_changed_spring_a_changed_E_and_a_missing_zero_curve(tmp_path):
    t.make_v1(tmp_path / "v1")
    motion = t.make_motion(tmp_path / "v1")
    good = t.normalise(t.v1_text(tmp_path / "v1", motion))
    assert t.first_difference(good, good) is None
    spring = good.replace("<E>1.5</E>", "<E>1.6</E>")
    assert spring != good and "<E>1.6</E>" in t.first_difference(good, spring)
    softer = good.replace("<E>0.012</E>", "<E>0.0121</E>")
    assert "<E>0.0121</E>" in t.first_difference(good, softer)
    unnormalised = t.v1_text(tmp_path / "v1", motion)
    assert t.first_difference(good, unnormalised) is not None
