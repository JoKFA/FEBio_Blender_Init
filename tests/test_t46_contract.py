"""T-46 command contracts: `asrp build`, `asrp run BUILD MOTION --candidate-build`, the candidate results manifest
refusals, and the v2 numeric `scene edit`. Everyday level (synthetic stand-in solver, no FEBio, no data/).

The contract is the card's design draft as amended by the coordinator's rulings: success shapes, error objects
{actual, at, code, expected, message}, the codes and `at` paths the draft's section 1 table gives. Where the draft is
silent the test asserts only what is certain and the gap is a change request ruled by the coordinator (CR-T1 ...).
"""

import json
import re
import shutil
from pathlib import Path

import c02_support as c
import numpy as np
import pytest
import t46_scene as t

DRAFT_ERR = c.ERROR_KEYS


class World(dict):
    """The shared input. The build is made on first use, so a failing `asrp build` shows its own error in each test
    that needs it and does not hide the tests that do not (edit, the old run)."""

    def __missing__(self, key):
        if key not in ("build", "built"):
            raise KeyError(key)
        self["built"] = t.build(self["rev"], self["store"], self["tmp"] / "build")
        self["build"] = self["tmp"] / "build"
        return self[key]


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("t46_contract")
    v1 = t.make_v1(tmp / "v1")
    motion = t.make_motion(tmp / "v1")
    store = tmp / "store"
    rev = t.migrate(tmp / "v1", store)["revision"]
    return World(tmp=tmp, v1=v1, motion=motion, store=store, rev=rev, env=t.standin(tmp), tissue=t.tissue_id(rev, store))


def fresh_build(world, name: str) -> Path:
    out = world["tmp"] / name
    shutil.copytree(world["build"], out)
    return out


def run(world, build: Path, spec: dict | None, name: str, *more, motion: Path | None = None):
    env = t.standin(world["tmp"] / name, spec) if spec is not None else world["env"]
    return t.candidate_run(build, motion or world["motion"], world["tmp"] / f"runs_{name}", env, *more, name=name)


def runs_made(world, name: str) -> list[Path]:
    root = world["tmp"] / f"runs_{name}"
    return sorted(root.iterdir()) if root.exists() else []


# --- asrp build -------------------------------------------------------------------------------------------------------


def test_build_success_shape_is_one_json_line_with_exactly_the_five_keys(world):
    proc = c.cli("build", world["rev"], "--store", world["store"], "--profile", "legacy-v1", "--out",
                 world["tmp"] / "b_shape")
    out = c.ok(proc)
    assert proc.stderr == "" and proc.stdout.count("\n") == 1
    assert set(out) == {"build_id", "manifest", "revision", "store_id", "warnings"} and out["manifest"] == "build.json"
    assert c.HEX64.fullmatch(out["build_id"]) and out["revision"] == world["rev"] and c.is_uuid4(out["store_id"])
    assert out["warnings"] == []
    assert (world["tmp"] / "b_shape" / "build.json").is_file()


def test_the_same_revision_built_twice_into_two_places_has_one_identity_and_one_set_of_bytes(world):
    again = t.build(world["rev"], world["store"], world["tmp"] / "b_twice")
    assert again["build_id"] == world["built"]["build_id"]
    first = {p.relative_to(world["build"]).as_posix(): p.read_bytes() for p in sorted(world["build"].rglob("*")) if p.is_file()}
    second = {p.relative_to(world["tmp"] / "b_twice").as_posix(): p.read_bytes()
              for p in sorted((world["tmp"] / "b_twice").rglob("*")) if p.is_file()}
    assert first == second and "build.json" in first


def test_build_refuses_an_existing_out_and_never_touches_it(world):
    before = {p: p.read_bytes() for p in world["build"].rglob("*") if p.is_file()}
    err = c.error(c.cli("build", world["rev"], "--store", world["store"], "--profile", "legacy-v1", "--out", world["build"]))
    assert err["code"] == "conflict" and err["at"] == "--out"
    assert {p: p.read_bytes() for p in world["build"].rglob("*") if p.is_file()} == before


def test_build_refuses_an_out_inside_the_store(world):
    err = c.error(c.cli("build", world["rev"], "--store", world["store"], "--profile", "legacy-v1", "--out",
                        world["store"] / "inside"))
    assert err["code"] == "invalid" and err["at"] == "--out"


@pytest.mark.parametrize("revision, code, at", [
    ("not-a-revision", "invalid", "revision"),
    ("0" * 64, "missing", None),
])
def test_build_refuses_a_bad_or_unknown_revision(world, revision, code, at):
    err = c.error(c.cli("build", revision, "--store", world["store"], "--profile", "legacy-v1", "--out", world["tmp"] / "b_bad"))
    assert err["code"] == code and (at is None or err["at"] == at) and not (world["tmp"] / "b_bad").exists()


def test_build_refuses_the_wrong_store_id_and_a_missing_profile_file(world):
    err = c.error(c.cli("build", world["rev"], "--store", world["store"], "--profile", "legacy-v1", "--out",
                        world["tmp"] / "b_id", "--expect-store-id", "11111111-1111-4111-8111-111111111111"))
    assert err["code"] == "store_mismatch" and err["at"] == "store.json#/store_id"
    err = c.error(c.cli("build", world["rev"], "--store", world["store"], "--profile", world["tmp"] / "no_such.json",
                        "--out", world["tmp"] / "b_prof"))
    assert err["code"] == "missing" and err["at"] == "--profile"


def test_build_usage_errors_exit_two_with_the_same_error_object(world):
    err = c.error(c.cli("build", world["rev"], "--store", world["store"]), exit_code=2)
    assert err["code"] == "usage" and err["at"] is None


def test_build_accepts_only_a_v2_revision(world, tmp_path):
    imported = c.imported(c.import_v1(c.copy_s1(tmp_path / "s1"), tmp_path / "v1store"))
    err = c.error(c.cli("build", imported["revision"], "--store", tmp_path / "v1store", "--profile", "legacy-v1",
                        "--out", tmp_path / "b_v1"))
    assert err["code"] == "unsupported_format" and err["at"] == "scene.json#/format_version"


def find_blob(store: Path, sha: str) -> Path:
    (found,) = [p for p in store.rglob("*") if p.is_file() and sha in p.name]
    return found


def corrupt_store(world, tmp_path, how: str) -> Path:
    t.make_v1(tmp_path / "v1", landmarks=False)
    store = tmp_path / "store"
    rev = t.migrate(tmp_path / "v1", store)["revision"]
    view = c.ok(c.cli("scene", "inspect", rev, "--store", store))
    (obj,) = [o for o in view["objects"] if o["role"] == "tissue"]
    blob = find_blob(store, obj["preferred_tet"]["blob"]["sha256"])
    if how == "missing":
        blob.unlink()
    else:
        data = bytearray(blob.read_bytes())
        data[len(data) // 2] ^= 1
        blob.write_bytes(bytes(data))
    return store, rev


@pytest.mark.parametrize("how, code", [("missing", "missing"), ("flipped", "digest_mismatch")])
def test_build_names_the_scenes_tet_blob_when_it_is_missing_or_altered(world, tmp_path, how, code):
    store, rev = corrupt_store(world, tmp_path, how)
    err = c.error(c.cli("build", rev, "--store", store, "--profile", "legacy-v1", "--out", tmp_path / "b"))
    assert err["code"] == code and re.fullmatch(r"scene\.json#/objects/\d+/preferred_tet/blob", err["at"]), err
    assert not (tmp_path / "b").exists()


def test_build_refuses_a_fractional_tet_index_that_the_old_loader_swallows(tmp_path):
    t.make_v1(tmp_path / "v1", landmarks=False)
    path = tmp_path / "v1" / "tissue_tet.json"
    doc = json.loads(path.read_text(encoding="utf-8"))
    doc["tets"][0][0] += 0.25  # the content digest is taken after the cast to int, so it still matches
    path.write_text(json.dumps(doc), encoding="utf-8")
    rev = t.migrate(tmp_path / "v1", tmp_path / "store")["revision"]
    err = c.error(c.cli("build", rev, "--store", tmp_path / "store", "--profile", "legacy-v1", "--out", tmp_path / "b"))
    assert err["code"] == "invalid" and re.fullmatch(r"scene\.json#/objects/\d+/preferred_tet/tets", err["at"]), err


def seam_case(tmp_path, weld, profile):
    t.make_ring(tmp_path / "ring", weld)
    store = tmp_path / "store"
    rev = t.migrate(tmp_path / "ring", store)["revision"]
    prof = tmp_path / "profile.json"
    prof.write_text(json.dumps(profile), encoding="utf-8")
    return c.cli("build", rev, "--store", store, "--profile", prof, "--out", tmp_path / "b")


def test_a_lip_seam_welded_shut_is_refused_and_an_open_one_passes(tmp_path):
    err = c.error(seam_case(tmp_path / "welded", {7}, t.SEAM_PROFILE))
    assert err["code"] == "invalid" and re.fullmatch(r"scene\.json#/objects/\d+/preferred_tet/(separation|quality)", err["at"]), err
    out = c.ok(seam_case(tmp_path / "open", (), t.SEAM_PROFILE))
    assert out["warnings"] == [] and (tmp_path / "open" / "b" / "build.json").is_file()


def test_the_same_welded_ring_passes_when_the_profile_asks_for_no_seam(tmp_path):
    free = {**t.SEAM_PROFILE, "mesh": {"default": {"source": "scene_preferred", "seam": "none"}, "overrides": {}}}
    c.ok(seam_case(tmp_path, {7}, free))


def test_a_profile_that_asks_for_a_lattice_and_a_seam_at_once_is_refused_at_the_seam(tmp_path):
    both = {**t.SEAM_PROFILE, "mesh": {"default": {"source": "lattice", "cell_mm": 2.5, "shift_mm": [0, 0, 0],
                                                    "seam": "required"}, "overrides": {}}}
    err = c.error(seam_case(tmp_path, (), both))
    assert err["code"] == "invalid" and err["at"].startswith("profile.json#/mesh") and err["at"].endswith("/seam"), err


def test_a_box_tissue_with_no_lip_seam_builds_under_the_shipped_profile(world):
    assert world["built"]["warnings"] == []  # the fixture of every other test: nothing rejects a seam-free tissue


# --- the candidate run: refusals before it starts ---------------------------------------------------------------------


def test_the_candidate_run_prints_the_documented_lines_and_makes_one_run_folder(world):
    proc = run(world, world["build"], None, "ok")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    lines = proc.stdout.splitlines()
    assert lines[0].startswith("run folder ") and lines[-1] == "run COMPLETE: 10 frames"
    assert any(re.fullmatch(r"progress +frame \d+ / \d+", ln) for ln in lines) or not any(ln.startswith("progress") for ln in lines)
    assert len(runs_made(world, "ok")) == 1


@pytest.mark.parametrize("option, value", [("--feb", "x.feb"), ("--store", "s"), ("--expect-store-id", "u"), ("--job", "j")])
def test_the_candidate_run_names_a_conflicting_option(world, option, value):
    proc = c.cli("run", world["build"], world["motion"], "--candidate-build", option, value,
                 "--runs-dir", world["tmp"] / "runs_conf")
    assert proc.returncode in (1, 2) and proc.stdout == ""
    err = json.loads(proc.stderr)
    assert set(err) == DRAFT_ERR and err["at"] == option, err
    assert not (world["tmp"] / "runs_conf").exists()


def test_the_candidate_run_needs_both_positionals(world):
    err = c.error(c.cli("run", world["build"], "--candidate-build"), exit_code=2)
    assert err["code"] == "usage"


def test_a_missing_or_corrupt_build_starts_no_run(world):
    gone = fresh_build(world, "b_gone")
    (gone / "build.json").unlink()
    proc = run(world, gone, None, "gone")
    err = c.error(proc)
    assert err["code"] == "missing" and err["at"] in ("BUILD/build.json", "build.json") or err["at"].endswith("build.json")
    flipped = fresh_build(world, "b_flip")
    record = json.loads((flipped / "build.json").read_text(encoding="utf-8"))
    text = (flipped / "build.json").read_text(encoding="utf-8").replace(record["build_id"], "0" * 64)
    (flipped / "build.json").write_text(text, encoding="utf-8")
    err = c.error(run(world, flipped, None, "flip"))
    assert err["code"] == "digest_mismatch" and err["at"] == "build.json#/build_id"
    assert runs_made(world, "gone") == [] and runs_made(world, "flip") == []


def test_an_altered_member_of_the_build_starts_no_run(world):
    broken = fresh_build(world, "b_member")
    members = [p for p in (broken / "mesh").rglob("*") if p.is_file()] if (broken / "mesh").is_dir() else []
    assert members, "the build folder holds its mesh under mesh/ (draft section 2)"
    data = bytearray(members[0].read_bytes())
    data[-1] ^= 1
    members[0].write_bytes(bytes(data))
    err = c.error(run(world, broken, None, "member"))
    assert err["code"] == "digest_mismatch" and runs_made(world, "member") == []


def test_a_build_with_an_unknown_format_is_refused_as_unsupported(world):
    odd = fresh_build(world, "b_odd")
    doc = json.loads((odd / "build.json").read_text(encoding="utf-8"))
    doc["format"] = "asrp-build/9"
    (odd / "build.json").write_text(json.dumps(doc), encoding="utf-8")
    err = c.error(run(world, odd, None, "odd"))
    assert err["code"] == "unsupported_format" and err["at"] == "build.json#/format"


def edited_motion(world, name, edit):
    doc = json.loads(world["motion"].read_text(encoding="utf-8"))
    edit(doc)
    path = world["tmp"] / name
    path.write_text(json.dumps(doc), encoding="utf-8")
    return path


def test_a_motion_with_an_unknown_driver_a_bad_format_or_a_bad_first_frame_is_refused_before_a_run(world):
    unknown = edited_motion(world, "m_unknown.json", lambda d: d["drivers"].update({"nosuch": d["drivers"]["plate_drive"]}))
    err = c.error(run(world, world["build"], None, "m1", motion=unknown))
    assert err["code"] == "invalid" and "nosuch" in err["at"], err
    fmt = edited_motion(world, "m_fmt.json", lambda d: d.update({"format_version": "asrp-trajectory/9"}))
    err = c.error(run(world, world["build"], None, "m2", motion=fmt))
    assert err["code"] == "unsupported_format" and err["at"].endswith("#/format_version"), err
    first = edited_motion(world, "m_first.json", lambda d: d["drivers"]["plate_drive"][0].__setitem__(3, 1.0))
    err = c.error(run(world, world["build"], None, "m3", motion=first))
    assert err["code"] == "invalid" and "plate_drive" in err["at"] + err["message"], err
    gone = c.error(run(world, world["build"], None, "m4", motion=world["tmp"] / "nope.json"))
    assert gone["code"] == "missing"
    assert all(runs_made(world, n) == [] for n in ("m1", "m2", "m3", "m4"))


def test_a_runs_dir_inside_the_build_is_refused_and_the_build_stays_clean(world):
    before = sorted(p.name for p in world["build"].rglob("*"))
    proc = c.cli("run", world["build"], world["motion"], "--candidate-build", "--runs-dir", world["build"] / "runs",
                 extra_env=world["env"])
    err = c.error(proc)
    assert err["code"] == "invalid" and err["at"] == "--runs-dir"
    assert sorted(p.name for p in world["build"].rglob("*")) == before


# --- the candidate run: bad solver output publishes nothing --------------------------------------------------------------

LOG_FAULTS = {"no_contact": "solver_failed", "exit3": "solver_failed", "error_termination": "solver_failed",
              "no_termination": "solver_failed"}
RECORD_FAULTS = ["truncate", "missing_row", "duplicate_row", "wrong_order", "nan", "inf", "extra_record",
                 "missing_record", "bad_time", "repeated_time"]


def assert_no_publication(world, name, proc, codes):
    err = json.loads(proc.stderr.strip().splitlines()[-1]) if proc.stderr.strip() else None
    assert proc.returncode == 1 and err is not None and set(err) == DRAFT_ERR, proc.stdout + proc.stderr
    assert err["code"] in codes, err
    assert proc.stdout.splitlines()[-1] == "run FAILED: no results written"
    (folder,) = runs_made(world, name)
    assert not (folder / "results.json").exists(), "a bad run published a manifest"
    assert (folder / "results-required.json").is_file(), "the marker that says a manifest is required is missing"
    gone = c.error(c.cli("results", "inspect", folder))
    assert gone["code"] == "missing" and gone["at"] == "results-required.json"
    return err


@pytest.mark.parametrize("defect, code", sorted(LOG_FAULTS.items()))
def test_a_solver_that_fails_its_log_publishes_no_results(world, defect, code):
    proc = run(world, world["build"], {"defect": defect}, f"log_{defect}")
    err = assert_no_publication(world, f"log_{defect}", proc, {code})
    assert err["at"].endswith(".log") or err["at"] == "--timeout", err


@pytest.mark.parametrize("defect", RECORD_FAULTS)
def test_bad_position_records_publish_no_results_and_say_which_record(world, defect):
    proc = run(world, world["build"], {"defect": defect}, f"rec_{defect}")
    err = assert_no_publication(world, f"rec_{defect}", proc, {"invalid"})
    assert err["at"].startswith("positions.txt#/records") or err["at"].startswith("positions.txt"), err


def test_a_good_log_with_a_short_stand_in_run_still_needs_all_its_frames(world):
    proc = run(world, world["build"], {"defect": "short_log"}, "short_log")
    assert_no_publication(world, "short_log", proc, {"solver_failed", "invalid"})


def test_an_inverted_element_publishes_no_results_and_names_object_element_and_frame(world):
    vec, worst = t.corner_move(-1.0, -0.5)
    assert worst < 0
    proc = run(world, world["build"], {"move": [{"node": 1, "from_step": 3, "vec": vec}]}, "inverted")
    err = assert_no_publication(world, "inverted", proc, {"invalid"})
    assert re.fullmatch(r"checks\.json#/objects/[^/]+/elements/\d+", err["at"]), err
    assert err["actual"]["frame"] >= 3 and err["actual"]["ratio"] < 0 if isinstance(err["actual"], dict) else True


def test_a_volume_ratio_above_two_with_every_volume_positive_publishes_with_the_structured_warning(world):
    vec, worst = t.corner_move(1.0, 2.2)
    assert 2.1 < worst < 2.3
    proc = run(world, world["build"], {"move": [{"node": 1, "from_step": 3, "vec": vec}]}, "ratio")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert any(ln.startswith("WARNING") for ln in proc.stdout.splitlines()), proc.stdout
    folder = t.run_folder(proc)
    mf = c.ok(c.cli("results", "inspect", folder))
    assert mf["status"]["execution"] == "complete" and mf["status"]["plausibility_passed"] is False
    warnings = [w for w in mf["status"]["warnings"] if w["code"] == "volume_ratio_out_of_range"]
    assert warnings, mf["status"]
    nodes, tets = t.cs.box((10.0, 10.0, 10.0), (4, 4, 4))
    corner = {i for i, tet in enumerate(tets) if 0 in tet}
    for w in warnings:
        assert w["object_id"] == world["tissue"] and w["element"] in corner and w["frame"] >= 3
        assert w["expected"] == [0.5, 2.0] and w["actual"] > 2.0
    assert max(w["actual"] for w in warnings) == pytest.approx(worst, abs=1e-6)
    arr = t.load_array(folder, t.stream(mf, world["tissue"], "physics")["array"])
    assert arr.shape[0] == 10 and np.isfinite(arr).all()


def test_the_old_run_command_still_runs_a_feb_as_is(world, tmp_path):
    t.make_v1(tmp_path / "v1", landmarks=False)
    motion = t.make_motion(tmp_path / "v1", landmarks=False)
    feb = tmp_path / "model.feb"
    feb.write_text(t.v1_text(tmp_path / "v1", motion), encoding="iso-8859-1")
    proc = c.cli("run", "--feb", feb, "--runs-dir", tmp_path / "runs", "--name", "old", "--threads", "1",
                 extra_env=world["env"])
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert proc.stdout.splitlines()[-1].startswith("run COMPLETE")


def test_keep_xplt_keeps_the_plot_file_only_when_asked(world):
    kept = run(world, world["build"], None, "keep", "--keep-xplt")
    assert kept.returncode == 0, kept.stdout + kept.stderr
    assert (t.run_folder(kept) / "model.xplt").is_file()
    plain = run(world, world["build"], None, "nokeep")
    assert plain.returncode == 0 and not (t.run_folder(plain) / "model.xplt").exists()
    assert c.ok(c.cli("results", "inspect", t.run_folder(kept)))["status"]["execution"] == "complete"


# --- v2 numeric scene edit ----------------------------------------------------------------------------------------------


def patch(world, ops, name="p.json"):
    path = world["tmp"] / name
    path.write_text(json.dumps({"format": "asrp-scene-patch/1", "ops": ops}), encoding="utf-8")
    return path


def edit(world, ops, *more):
    return c.cli("scene", "edit", world["rev"], "--store", world["store"], "--patch", patch(world, ops), *more)


def test_a_numeric_edit_succeeds_with_the_five_keys_and_a_new_revision(world, tmp_path):
    store = tmp_path / "store"
    shutil.copytree(world["store"], store)
    proc = c.cli("scene", "edit", world["rev"], "--store", store, "--patch",
                 patch(world, [{"op": "set_material", "id": world["tissue"], "field": "E_mpa", "value": 0.018},
                               {"op": "set_mass_damping", "value": 0.5}]))
    out = c.ok(proc)
    assert set(out) == {"event_id", "parent_revision", "revision", "store_id", "warnings"} and proc.stderr == ""
    assert out["parent_revision"] == world["rev"] and out["revision"] != world["rev"] and c.HEX64.fullmatch(out["revision"])
    view = c.ok(c.cli("scene", "inspect", out["revision"], "--store", store))
    assert view["revision"] == out["revision"]


@pytest.mark.parametrize("op, at", [
    ({"op": "set_material", "id": "TISSUE", "field": "E_mpa", "value": 0.0}, "patch.ops[0].value"),
    ({"op": "set_material", "id": "TISSUE", "field": "E_mpa", "value": -1}, "patch.ops[0].value"),
    ({"op": "set_material", "id": "TISSUE", "field": "E_mpa", "value": True}, "patch.ops[0].value"),
    ({"op": "set_material", "id": "TISSUE", "field": "E_mpa", "value": "0.02"}, "patch.ops[0].value"),
    ({"op": "set_material", "id": "TISSUE", "field": "E_mpa", "value": None}, "patch.ops[0].value"),
    ({"op": "set_material", "id": "TISSUE", "field": "nu", "value": 0.5}, "patch.ops[0].value"),
    ({"op": "set_material", "id": "TISSUE", "field": "density_t_per_mm3", "value": 0}, "patch.ops[0].value"),
    ({"op": "set_material", "id": "TISSUE", "field": "shear_modulus", "value": 1.0}, "patch.ops[0].field"),
    ({"op": "set_material", "id": "no-such-object", "field": "E_mpa", "value": 0.02}, "patch.ops[0].id"),
    ({"op": "set_mass_damping", "value": -0.1}, "patch.ops[0].value"),
    ({"op": "set_mass_damping", "value": "0"}, "patch.ops[0].value"),
    ({"op": "set_spring", "id": "x", "value": 1.0}, "patch.ops[0].op"),
    ({"op": "set_fps", "value": 60}, "patch.ops[0].op"),
])
def test_a_bad_numeric_edit_is_refused_where_it_is_wrong_and_changes_nothing(world, tmp_path, op, at):
    store = tmp_path / "store"
    shutil.copytree(world["store"], store)
    before = c.snapshot(store)
    op = {k: (world["tissue"] if v == "TISSUE" else v) for k, v in op.items()}
    err = c.error(c.cli("scene", "edit", world["rev"], "--store", store, "--patch", patch(world, [op])))
    assert err["code"] == "invalid" and err["at"] == at, err
    assert c.snapshot(store) == before, "a refused batch left a new version or event behind"


def test_one_bad_op_in_a_batch_rejects_the_whole_batch(world, tmp_path):
    store = tmp_path / "store"
    shutil.copytree(world["store"], store)
    before = c.snapshot(store)
    ops = [{"op": "set_material", "id": world["tissue"], "field": "E_mpa", "value": 0.018},
           {"op": "set_mass_damping", "value": -1.0}]
    err = c.error(c.cli("scene", "edit", world["rev"], "--store", store, "--patch", patch(world, ops)))
    assert err["at"] == "patch.ops[1].value" and c.snapshot(store) == before


def test_a_numeric_edit_that_repeats_the_stored_value_is_still_an_event(world, tmp_path):
    store = tmp_path / "store"
    shutil.copytree(world["store"], store)
    events = len(c.events(store))
    out = c.ok(c.cli("scene", "edit", world["rev"], "--store", store, "--patch",
                     patch(world, [{"op": "set_material", "id": world["tissue"], "field": "E_mpa", "value": t.E_BASE}])))
    assert len(c.events(store)) == events + 1 and out["parent_revision"] == world["rev"]
