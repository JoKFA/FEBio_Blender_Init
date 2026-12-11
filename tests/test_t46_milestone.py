"""M-1 and M-1b through the explicit session CLI, with a synthetic solver and a directly authored v2 box.

The stand-ins move tissue by the plate's translation read from the .feb curves. The hand expectations are
physics = rest + d_f and final = physics + W @ T_f.

- the build record names its revision and its identity;
- the planned motion reaches the solver (the plate curves carry it), the output text is read back in order, both
  layers are the right arrays (physics = rest + d_f; final = physics + W @ T_f);
- a material edit makes a new revision and build whose model differs from the first in the tissue E line alone.

The real-solver counterparts, against the sealed baselines, are in tests/test_t46_real.py (heavy).
Expected values: hand calculation (tests/t46_scene.py). Never the new code's own output.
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
def world(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("t46_milestone")
    store = tmp / "store"
    box = t.make_v2(tmp / "cube", store)
    rev1 = box["revision"]
    return {"tmp": tmp, "box": box, "store": store, "rev1": rev1, "object_id": t.tissue_id(rev1, store)}


def built(world, revision: str, tag: str) -> dict:
    out = world["tmp"] / f"build_{tag}"
    return {"built": t.build(revision, world["store"], out), "build_dir": out, "before": tree_digest(out)}


@pytest.fixture(scope="module")
def m1(world):
    return built(world, world["rev1"], "m1")


@pytest.fixture(scope="module")
def m1b_edit(world):
    tmp, store, object_id = world["tmp"], world["store"], world["object_id"]
    patch = tmp / "edit.json"
    patch.write_text(json.dumps({"format": "asrp-scene-patch/1", "ops": [
        {"op": "set_material", "id": object_id, "field": "E_mpa", "value": t.E_EDIT}]}), encoding="utf-8", newline="\n")
    return c.ok(c.cli("scene", "edit", world["rev1"], "--store", store, "--patch", patch))


@pytest.fixture(scope="module")
def m1b(world, m1b_edit):
    return {**built(world, m1b_edit["revision"], "m1b"), "edit": m1b_edit}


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


# --- M-1 ------------------------------------------------------------------------------------------------------------


def test_the_build_record_is_written_with_its_identity(world, m1):
    built = m1["built"]
    assert set(built) == {"build_id", "manifest", "revision", "store_id", "warnings"}
    assert built["manifest"] == "build.json" and built["revision"] == world["rev1"] and built["warnings"] == []
    record = json.loads((m1["build_dir"] / "build.json").read_text(encoding="utf-8"))
    assert record["format"] == "asrp-build/2" and record["build_id"] == built["build_id"]
    assert record["scene"]["revision"] == world["rev1"] and record["scene"]["store_id"] == built["store_id"]
    # build_id = SHA-256 of the canonical bytes of the record without its build_id (draft section 2)
    rest = {k: v for k, v in record.items() if k != "build_id"}
    assert hashlib.sha256(c.canonical(rest)).hexdigest() == built["build_id"]


def test_the_physics_layer_is_rest_plus_the_plates_translation(world, session_roots):
    m1 = session_roots["m1"]
    display = world["box"]["display"]
    mf = m1["manifest"]
    obj = world["object_id"]
    arr = t.load_array(m1["run"], t.stream(mf, obj, "physics")["array"])
    assert arr.dtype == np.float64 and arr.shape == (t.FRAMES, len(display), 3)
    want = t.expected_physics(display)
    assert np.abs(arr - want).max() <= TOL, np.abs(arr - want).max()
    assert np.abs(arr[1:] - arr[:1]).max() > 0.4, "the lips did not move: the test would pass on a still run"


def test_the_final_layer_adds_the_landmark_layer_to_the_physics(world, session_roots):
    m1 = session_roots["m1"]
    display, w = world["box"]["display"], world["box"]["W"]
    obj = world["object_id"]
    final = t.load_array(m1["run"], t.stream(m1["manifest"], obj, "final")["array"])
    physics = t.load_array(m1["run"], t.stream(m1["manifest"], obj, "physics")["array"])
    assert np.abs(final - t.expected_final(display, w)).max() <= TOL
    layer = np.abs(final - physics).max(axis=(1, 2))
    assert layer[:2].max() == 0.0 and layer[2:].min() > 0.2, layer  # the layer is zero before frame 2 and real after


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


def test_the_stored_spring_stiffness_is_untouched_by_the_material_edit(session_roots):
    def springs(run):
        text = (run / "model.feb").read_text(encoding="iso-8859-1")
        return [ln for ln in text.splitlines() if "<E>" in ln][1:], text.count('type="linear spring"')
    m1, m1b = session_roots["m1"]["run"], session_roots["m1b"]["run"]
    assert springs(m1)[1] > 0 and springs(m1) == springs(m1b)


# --- the judge, shown to fail on bad cases ----------------------------------------------------------------------------


def test_the_array_judge_fails_a_two_nanometre_nudge_a_row_swap_and_a_missing_frame(tmp_path):
    info = t.make_v2(tmp_path / "cube", tmp_path / "store")
    want = t.expected_physics(info["display"])
    assert t.worst(want.copy(), want)[0] == 0.0
    nudged = want.copy()
    nudged[7, 40, 1] += 2e-9
    assert t.worst(nudged, want) == (pytest.approx(2e-9, rel=1e-3), (7, 40, 1)) and t.worst(nudged, want)[0] > TOL
    swapped = want.copy()
    swapped[9, [3, 60]] = swapped[9, [60, 3]]
    assert not np.array_equal(want[9, 3], want[9, 60]) and t.worst(swapped, want)[0] > TOL
    assert t.worst(want[:-1], want)[0] == float("inf")
