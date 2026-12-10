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
import t45_bundle as b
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


@pytest.fixture
def copied_store(world, tmp_path):
    return shutil.copytree(world["store"], tmp_path / "store")


def fresh_build(world, name: str) -> Path:
    out = world["tmp"] / name
    shutil.copytree(world["build"], out)
    return out


def run(world, build: Path, spec: dict | None, name: str, *more, motion: Path | None = None):
    env = t.standin(world["tmp"] / name, spec) if spec is not None else world["env"]
    return t.candidate_run(build, motion or world["motion"], world["tmp"] / f"runs_{name}", env, *more,
                           store=world["store"], name=name)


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
def test_build_refuses_a_bad_or_unknown_revision(copied_store, tmp_path, revision, code, at):
    out = tmp_path / "b_bad"
    err = c.error(c.cli_in_process("build", revision, "--store", copied_store, "--profile", "legacy-v1", "--out", out))
    assert err["code"] == code and (at is None or err["at"] == at) and not out.exists()


def test_build_refuses_the_wrong_store_id_and_a_missing_profile_file(world, copied_store, tmp_path):
    err = c.error(c.cli_in_process("build", world["rev"], "--store", copied_store, "--profile", "legacy-v1", "--out",
                                   tmp_path / "b_id", "--expect-store-id", "11111111-1111-4111-8111-111111111111"))
    assert err["code"] == "store_mismatch" and err["at"] == "store.json#/store_id"
    err = c.error(c.cli_in_process("build", world["rev"], "--store", copied_store, "--profile", tmp_path / "no_such.json",
                                   "--out", tmp_path / "b_prof"))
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


@pytest.mark.parametrize("option, value", [("--feb", "x.feb"), ("--job", "j")])
def test_the_candidate_run_names_a_conflicting_option(world, option, value):
    # --store is required with --candidate-build and --expect-store-id is allowed (interface page 2.4); the options
    # that still exclude the mode are --feb and --job. The store is given, so the refusal is the conflict alone.
    proc = c.cli("run", world["build"], world["motion"], "--candidate-build", "--store", world["store"], option, value,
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
    proc = c.cli("run", world["build"], world["motion"], "--candidate-build", "--store", world["store"], "--runs-dir",
                 world["build"] / "runs", extra_env=world["env"])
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
def test_a_bad_numeric_edit_is_refused_where_it_is_wrong_and_changes_nothing(world, copied_store, tmp_path, op, at):
    store = copied_store
    before = c.snapshot(store)
    op = {k: (world["tissue"] if v == "TISSUE" else v) for k, v in op.items()}
    err = c.error(c.cli_in_process("scene", "edit", world["rev"], "--store", store, "--patch",
                                   write_patch(tmp_path / "p.json", [op])))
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


# --- review follow-up (REVIEW_VERDICTS.md items 1 to 4; item 6 asks for these tests) -------------------------------------


def top_face_node() -> int:
    """1-based id of a tissue node on the top face (z = 10): held hard by the plate, so it must move exactly with it."""
    nodes, _ = t.cs.box((10.0, 10.0, 10.0), (4, 4, 4))
    (node,) = [i + 1 for i, p in enumerate(nodes) if p[2] > 10 - 1e-9 and abs(p[0] - 5.0) < 1e-9 and abs(p[1] - 5.0) < 1e-9]
    return node


def test_a_hard_held_node_that_drifts_publishes_nothing_even_when_every_volume_is_positive(world):
    """Item 6, first bullet: check (b) fails (a node the plate holds moves 0.8 mm geometric against the plate) while
    every element volume is positive, finite and inside [0.5, 2.0]. No results.json; the marker is there. (Checks b2 and
    c cannot be made to fail by this stand-in: it moves no anchor and the fixture has no settled frame, c is None.)"""
    moves = [{"node": top_face_node(), "from_step": 2, "vec": [0.4, 0.0, 0.0]}]
    assert t.volume_truth(moves) == [], "the fixture must keep every volume ratio inside [0.5, 2.0] and positive"
    proc = run(world, world["build"], {"move": moves}, "drift")
    err = assert_no_publication(world, "drift", proc, {"invalid"})
    assert err["at"] == "checks.json#/checks/b", err


@pytest.fixture(scope="module")
def published(world):
    """A clean candidate run and a ratio-2.2 candidate run, both published and inspectable (never modified: the tests
    copy them)."""
    vec, _ = t.corner_move(1.0, 2.2)
    clean = run(world, world["build"], None, "pub_clean")
    ratio = run(world, world["build"], {"move": [{"node": 1, "from_step": 3, "vec": vec}]}, "pub_ratio")
    assert clean.returncode == 0 and ratio.returncode == 0, clean.stderr + ratio.stderr
    return {"clean": t.run_folder(clean), "ratio": t.run_folder(ratio)}


def test_a_sealed_build_and_its_result_read_without_the_numbering_algorithm(world, published, monkeypatch):
    from asrp_core import build, legacy_v1, results

    def unavailable(*args, **kwargs):
        raise AssertionError("Reading published evidence must not allocate FEBio IDs")

    monkeypatch.setattr(legacy_v1, "numbering", unavailable)
    snapshot = build.load(world["build"])
    assert snapshot.record["build_id"] == world["built"]["build_id"]
    manifest = results.inspect(published["clean"]).manifest
    assert manifest["subject"]["build_id"] == world["built"]["build_id"]


def test_the_numbering_reader_refuses_an_anchor_id_listed_twice_in_one_body(world, monkeypatch):
    """A follow-up review (2026-12-06) found that the reader turned each body's anchor list into a set before checking
    it, so [9, 10, 11, 9, 10, 11] passed while the writer would put both copies into the NodeSet. The genuine table
    and a table pointing at a missing ID are the controls."""
    import copy

    from asrp_core import build, build_numbering
    from asrp_core.revision_store import RevisionError

    calls = []
    original = build_numbering.read
    monkeypatch.setattr(build_numbering, "read", lambda *a: calls.append(a) or original(*a))
    build.load(world["build"])
    (args,) = calls
    numbering = args[0]
    (row,) = [r for r in numbering["body_rows"] if r["anchors"]][:1]
    original(*args)  # the sealed table passes

    def with_anchors(ids):
        doctored = copy.deepcopy(numbering)
        (target,) = [r for r in doctored["body_rows"] if r["object_id"] == row["object_id"]]
        target["anchors"] = ids
        target["nodesets"][f"anchors_{target['name']}"] = ids
        return doctored

    first = row["anchors"][:3]
    missing = [*first[:2], numbering["node_count"] + 1]
    for bad in (row["anchors"] + first, missing):
        with pytest.raises(RevisionError):
            original(with_anchors(bad), *args[1:])


def doctored(world, published, kind: str, mutate, name: str) -> Path:
    copy = world["tmp"] / f"doctored_{name}" / published[kind].name
    shutil.copytree(published[kind], copy)
    t.reseal_checks(copy, mutate)
    return copy


def test_the_resealing_helper_alone_changes_nothing_a_reader_can_see(world, published):
    """The positive control of the refusals below: the same re-sealing with nothing changed still inspects, for a
    clean run and for the genuine volume-warning run. So the refusals come from the doctored value, not the helper."""
    for kind in ("clean", "ratio"):
        folder = doctored(world, published, kind, lambda checks: None, f"control_{kind}")
        mf = c.ok(c.cli_in_process("results", "inspect", folder))
        assert mf["status"]["execution"] == "complete"
    assert c.ok(c.cli_in_process("results", "inspect", published["ratio"]))["status"]["plausibility_passed"] is False


@pytest.mark.parametrize("item", ["b", "b2", "c"])
def test_results_inspect_refuses_a_published_result_whose_checks_say_a_bone_or_sag_item_failed(world, published, item):
    def fail(checks):
        checks["checks"][item]["passed"] = False

    folder = doctored(world, published, "clean", fail, f"item_{item}")
    err = c.error(c.cli_in_process("results", "inspect", folder))
    assert err["code"] == "invalid" and err["at"].startswith("checks.json"), err


def test_results_inspect_refuses_a_failed_volume_item_whose_manifest_has_no_warning(world, published):
    def strip(checks):
        checks["warnings"] = []
        checks["plausibility_passed"] = True

    folder = doctored(world, published, "ratio", strip, "d_no_warning")
    assert json.loads((folder / "checks.json").read_bytes())["checks"]["d"]["passed"] is False
    err = c.error(c.cli_in_process("results", "inspect", folder))
    assert err["code"] == "invalid" and err["at"].startswith("checks.json"), err


def test_results_inspect_refuses_a_failed_volume_item_whose_only_warning_is_another_code(world, published):
    def swap(checks):
        checks["warnings"] = [{"code": "something_else", "object_id": world["tissue"], "element": 0, "frame": 3,
                               "actual": 2.2, "expected": [0.5, 2.0]}]

    folder = doctored(world, published, "ratio", swap, "d_other_warning")
    err = c.error(c.cli_in_process("results", "inspect", folder))
    assert err["code"] == "invalid" and err["at"].startswith("checks.json"), err


@pytest.fixture(scope="module")
def warning_summary(world):
    moves = t.growing_edges()
    proc = run(world, world["build"], {"move": moves}, "summary")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    return t.run_folder(proc), t.volume_truth(moves)


def test_the_volume_warning_in_results_is_a_summary_not_one_entry_per_element_and_frame(world, warning_summary):
    folder, truth = warning_summary  # by hand: (frame, element, ratio), ordered by frame then element
    assert len(truth) > 200 and all(r > 2.0 for _, _, r in truth), "the fixture is meant to be far above 100 pairs"
    mf = c.ok(c.cli("results", "inspect", folder))
    (warning,) = [w for w in mf["status"]["warnings"] if w["code"] == "volume_ratio_out_of_range"]
    assert warning["count"] == len(truth)
    top = max(r for _, _, r in truth)
    last_frame = max(f for f, _, r in truth if r == top)
    worst = warning["worst"]
    assert set(worst) == {"object_id", "element", "frame", "ratio"}
    assert worst["object_id"] == world["tissue"] and worst["frame"] == last_frame
    assert worst["ratio"] == pytest.approx(top, rel=1e-6)
    assert worst["element"] in {e for f, e, r in truth if f == last_frame and r == top}
    examples = warning["examples"]
    assert 1 <= len(examples) <= 100
    assert all(set(e) == {"object_id", "element", "frame", "ratio"} and e["object_id"] == world["tissue"] for e in examples)
    keys = [(e["frame"], e["element"]) for e in examples]
    assert keys == sorted(keys) and len(set(keys)) == len(keys), "examples ordered by frame then element, no repeats"
    by_pair = {(f, e): r for f, e, r in truth}
    for e in examples:
        assert by_pair[(e["frame"], e["element"])] == pytest.approx(e["ratio"], rel=1e-6), e
    assert len(json.dumps(mf["status"]["warnings"])) < 40_000, "the manifest no longer grows with the element-frames"


JUNK = ["Thumbs.db", "desktop.ini", ".DS_Store", "mesh/THUMBS.DB", "mesh/Desktop.INI", "deep/er/.ds_store"]


def test_files_a_file_browser_leaves_in_the_build_folder_do_not_stop_a_run(world):
    build = fresh_build(world, "b_junk")
    for name in JUNK:
        (build / name).parent.mkdir(parents=True, exist_ok=True)
        (build / name).write_bytes(b"not part of the build")
    proc = run(world, build, None, "junk")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert c.ok(c.cli("results", "inspect", t.run_folder(proc)))["status"]["execution"] == "complete"
    assert all((build / name).read_bytes() == b"not part of the build" for name in JUNK), "the build was changed"


def test_any_other_extra_file_in_the_build_folder_still_refuses_and_names_only_that_file(world):
    build = fresh_build(world, "b_extra")
    for name in ("Thumbs.db", "desktop.ini", "notes.txt"):
        (build / name).write_bytes(b"x")
    err = c.error(run(world, build, None, "extra"))
    assert err["code"] == "invalid" and err["at"] == "build.json#/files", err
    assert err["actual"] == ["notes.txt"], err
    assert runs_made(world, "extra") == []


def test_an_unexpected_exception_after_the_run_folder_exists_still_ends_with_the_no_results_line(world, tmp_path):
    env = t.raising_env(tmp_path / "raiser", world["env"], "KeyError", "boom-t46")
    proc = t.candidate_run(world["build"], world["motion"], world["tmp"] / "runs_boom", env, store=world["store"],
                           name="boom")
    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert proc.stdout.splitlines()[-1] == "run FAILED: no results written", proc.stdout
    last = proc.stderr.strip().splitlines()[-1]
    err = json.loads(last)  # the last word is the error object, not a traceback
    assert set(err) == DRAFT_ERR and isinstance(err["code"], str) and err["code"], err
    (folder,) = runs_made(world, "boom")
    assert not (folder / "results.json").exists()
    assert (folder / "results-required.json").is_file()
    assert c.error(c.cli("results", "inspect", folder))["code"] == "missing"
    diagnostics = proc.stderr + "".join(p.read_text(encoding="utf-8", errors="replace")
                                        for p in folder.iterdir() if p.is_file() and p.suffix in (".json", ".txt"))
    assert "KeyError" in diagnostics and "boom-t46" in diagnostics, "the exception's type and message are recorded"


# --- second review (REVIEW2_VERDICTS.md items 1, 2, 5a, 6, 8, 9) -----------------------------------------------------------


@pytest.mark.parametrize("what", ["exit_code", "b_none", "b2_none"])
def test_results_inspect_refuses_a_result_whose_solver_failed_or_whose_hard_and_spring_checks_were_not_run(
        world, published, what):
    """The fixture scene has a hard attachment and spring groups, so b and b2 must be True (None means 'not applicable',
    which is only true for a build without them), and the solver must have exited 0."""

    def doctor(checks):
        if what == "exit_code":
            checks["solver"]["exit_code"] = 1
        else:
            checks["checks"][what.split("_")[0]]["passed"] = None

    folder = doctored(world, published, "clean", doctor, f"r2_{what}")
    err = c.error(c.cli_in_process("results", "inspect", folder))
    assert err["code"] == "invalid" and err["at"].startswith("checks.json"), err


def test_samples_json_labels_translations_with_febio_length_and_records_the_length_scale(world, published):
    samples = json.loads((published["clean"] / "samples.json").read_bytes())
    assert samples["physics_length_scale"] == t.K, "k = 0.5, the fixture scene's physics_length_scale"
    by = {(c_["body"], c_["dof"]): c_ for c_ in samples["curves"]}
    for dof in "xyz":
        assert by[("plate", dof)]["unit"] == "febio_length", by[("plate", dof)]["unit"]
    for dof in ("Ru", "Rv", "Rw"):
        assert by[("plate", dof)]["unit"] == "rad"
    assert by[("plate", "x")]["frame_values"][-1] == pytest.approx(t.OFFSET[0] * t.K, abs=1e-12)  # 2.0 mm x 0.5, by hand


def test_a_non_zero_default_in_an_attachment_weight_map_is_refused_by_build_as_unsupported(world, tmp_path):
    def raise_default(manifest):
        manifest["attachments"][0]["source_weights"]["default"] = 0.5

    store = tmp_path / "store"
    shutil.copytree(world["store"], store)
    revision = b.hand_edit(store, world["rev"], raise_default)
    err = c.error(c.cli("build", revision, "--store", store, "--profile", "legacy-v1", "--out", tmp_path / "wd"))
    assert err["code"] == "unsupported" and "source_weights" in err["at"], err
    assert not (tmp_path / "wd").exists()


@pytest.mark.parametrize("what", ["duplicate_names", "overflowing_translation"])
def test_a_bad_landmark_block_in_the_motion_is_refused_before_the_solver_starts(world, tmp_path, what):
    """The motion names two of the scene's three landmarks (the rest stay put). Either it names one twice, or one
    translation is the text 1e999, which a JSON reader turns into infinity without a word."""
    doc = json.loads(world["motion"].read_text(encoding="utf-8"))
    two = [t.LM[0], t.LM[1]]
    translations = np.array(doc["landmarks"]["translations_mm"])[:, :2, :].tolist()
    if what == "duplicate_names":
        two = [t.LM[0], t.LM[0]]
    else:
        translations[3][1][0] = "__INF__"
    doc["landmarks"] = {"names": two, "translations_mm": translations}
    motion = tmp_path / f"m_lm_{what}.json"
    motion.write_text(json.dumps(doc).replace('"__INF__"', "1e999"), encoding="utf-8")
    marker = tmp_path / "solver_ran.txt"
    proc = run(world, world["build"], {"ran_marker": str(marker)}, f"lm_{what}", motion=motion)
    err = c.error(proc)
    assert err["code"] == "invalid" and (str(motion) in err["at"] or "landmarks" in err["at"]), err
    assert not marker.exists(), "the solver was started although the motion is bad"


def test_the_same_two_landmarks_named_once_each_and_finite_run_fine(world, tmp_path):
    """Control of the test above: the motion it damages is good when undamaged."""
    doc = json.loads(world["motion"].read_text(encoding="utf-8"))
    doc["landmarks"] = {"names": [t.LM[0], t.LM[1]],
                        "translations_mm": np.array(doc["landmarks"]["translations_mm"])[:, :2, :].tolist()}
    motion = tmp_path / "m_lm_ok.json"
    motion.write_text(json.dumps(doc), encoding="utf-8")
    assert run(world, world["build"], None, "lm_ok", motion=motion).returncode == 0


def test_the_stand_in_marker_proves_a_good_run_does_start_the_solver(world, tmp_path):
    """Positive control of the test above: the same marker is written by a good run."""
    marker = tmp_path / "solver_ran.txt"
    assert run(world, world["build"], {"ran_marker": str(marker)}, "marker_ok").returncode == 0
    assert marker.read_text(encoding="utf-8") == "ran"


def test_a_mass_damping_edit_reaches_the_tissue_in_model_feb(world, published, tmp_path):
    damping = 0.375  # exact in binary; the value of the patch sent below
    store = tmp_path / "store"
    shutil.copytree(world["store"], store)
    out = c.ok(c.cli("scene", "edit", world["rev"], "--store", store, "--patch",
                     patch(world, [{"op": "set_mass_damping", "value": damping}], "p_damp.json")))
    built = t.build(out["revision"], store, tmp_path / "build")
    assert built["build_id"] != world["built"]["build_id"]
    proc = t.candidate_run(tmp_path / "build", world["motion"], tmp_path / "runs", world["env"], store=store,
                           name="damp")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    text = (t.run_folder(proc) / "model.feb").read_text(encoding="iso-8859-1")
    found = re.findall(r'<body_load name="damping" type="mass damping">\s*<C>([^<]+)</C>', text)
    assert [float(x) for x in found] == [damping], found
    assert "mass damping" not in (published["clean"] / "model.feb").read_text(encoding="iso-8859-1"), "control"


def test_an_edit_that_repeats_the_stored_value_keeps_the_revision(world, tmp_path):
    store = tmp_path / "store"
    shutil.copytree(world["store"], store)
    out = c.ok(c.cli("scene", "edit", world["rev"], "--store", store, "--patch",
                     patch(world, [{"op": "set_material", "id": world["tissue"], "field": "E_mpa", "value": t.E_BASE}],
                           "p_same.json")))
    assert out["revision"] == world["rev"] and out["parent_revision"] == world["rev"]


def test_checks_json_keeps_the_same_bounded_warning_summary_as_results_json(warning_summary):
    folder, truth = warning_summary
    in_checks = json.loads((folder / "checks.json").read_bytes())["warnings"]
    in_results = json.loads((folder / "results.json").read_bytes())["status"]["warnings"]
    assert in_checks == in_results
    (warning,) = [w for w in in_checks if w["code"] == "volume_ratio_out_of_range"]
    assert warning["count"] == len(truth) and len(warning["examples"]) <= 100


# --- ADR-63 point 1: every v2 driver carries its motion channel key ------------------------------------------------------
# The promises (ADR-63 point 1; store-and-results-interface 2.8; scene-and-data section 1): each driver row of an
# asrp-scene/2 revision has `channel`, the key a motion file uses for it (ASCII, unique in the scene, non-empty);
# `scene migrate-v1` takes the v1 driver name; `rename` changes `display_name` only; the build and the candidate run
# match motion drivers by `channel`; a revision whose driver lacks it is refused on read as a structure error at that
# driver; the FEBio names legacy-v1 writes stay the v1 names, so model.feb does not change. Expected values come from
# the fixture's v1 scene.json read directly and from the v1 generator's own text (normalised by the ruling, as in the
# milestone test), never from the product's output.


def v1_declaration(world) -> dict:
    return json.loads((world["tmp"] / "v1" / "scene.json").read_text(encoding="utf-8"))


def driver_index(manifest: dict, display_name: str) -> int:
    (i,) = [i for i, d in enumerate(manifest["drivers"]) if d["display_name"] == display_name]
    return i


def reference_feb(world) -> str:
    """The v1 generator's model.feb for the fixture scene and motion, after the one documented change."""
    return t.normalise(t.v1_text(world["tmp"] / "v1", world["motion"]))


def rekeyed_motion(world, path: Path, old: str, new: str) -> Path:
    """The fixture motion with driver key `old` renamed to `new` (same frames, same order of the other keys)."""
    doc = json.loads(world["motion"].read_text(encoding="utf-8"))
    assert old in doc["drivers"], doc["drivers"].keys()
    doc["drivers"] = {(new if key == old else key): value for key, value in doc["drivers"].items()}
    path.write_text(json.dumps(doc), encoding="utf-8")
    return path


def write_patch(path: Path, ops: list) -> Path:
    path.write_text(json.dumps({"format": "asrp-scene-patch/1", "ops": ops}), encoding="utf-8", newline="\n")
    return path


def test_adr63_a_migrated_driver_carries_its_v1_name_as_channel_and_the_view_lists_it(world):
    v1 = v1_declaration(world)
    names = [d["name"] for d in v1["drivers"]]
    assert names == ["head", "plate_drive"], names  # the fixture's drivers (t46_scene.make_v1), in v1 order
    m = b.manifest(world["store"], world["rev"])
    assert [(d["display_name"], d.get("channel")) for d in m["drivers"]] == [(n, n) for n in names], m["drivers"]
    view = b.view(world["store"], world["rev"])
    assert [(d["id"], d["display_name"], d.get("channel")) for d in view["drivers"]] == [
        (d["id"], d["display_name"], d.get("channel")) for d in m["drivers"]], view["drivers"]
    # each rigid object still follows the driver whose channel is the v1 driver it named
    declared = {row["name"]: row["driver"] for group in ("bones", "anchors") for row in v1.get(group) or []
                if row.get("driver")}
    assert declared == {"skull": "head", "plate": "plate_drive"}, declared
    channel = {d["id"]: d.get("channel") for d in m["drivers"]}
    assert {o["display_name"]: channel[o["driver_id"]] for o in m["objects"] if o["driver_id"]} == declared


@pytest.fixture(scope="module")
def renamed(world, tmp_path_factory):
    """The migrated revision after one real `scene edit` rename batch, then built: driver `head` is shown as
    "plate_drive" and driver `plate_drive` as "plate_renamed". The new display names collide with the other driver's
    channel, so a build that matched motion drivers by display name would move the skull instead of the plate.
    Asserts nothing about `channel` (the tests do)."""
    tmp = tmp_path_factory.mktemp("adr63_renamed")
    store = tmp / "store"
    shutil.copytree(world["store"], store)
    ids = {d["display_name"]: d["id"] for d in b.view(store, world["rev"])["drivers"]}
    ops = [{"op": "rename", "id": ids["head"], "display_name": "plate_drive"},
           {"op": "rename", "id": ids["plate_drive"], "display_name": "plate_renamed"}]
    out = c.ok(c.cli("scene", "edit", world["rev"], "--store", store, "--patch", write_patch(tmp / "rename.json", ops)))
    assert out["revision"] != world["rev"]
    t.build(out["revision"], store, tmp / "build")
    return dict(tmp=tmp, store=store, rev=out["revision"], ids=ids, build=tmp / "build")


def test_adr63_rename_changes_the_display_name_only_and_the_channel_keyed_motion_runs_the_same_model(world, renamed):
    ids = renamed["ids"]
    m = b.manifest(renamed["store"], renamed["rev"])
    got = {d["id"]: (d["display_name"], d.get("channel")) for d in m["drivers"]}
    assert got == {ids["head"]: ("plate_drive", "head"), ids["plate_drive"]: ("plate_renamed", "plate_drive")}, got
    view = b.view(renamed["store"], renamed["rev"])
    assert {d["id"]: d.get("channel") for d in view["drivers"]} == {ids["head"]: "head",
                                                                    ids["plate_drive"]: "plate_drive"}, view["drivers"]
    # `channel` is written only by import and migration: a rename that tries to carry one is refused, nothing written
    before = c.snapshot(renamed["store"])
    err = c.error(c.cli("scene", "edit", renamed["rev"], "--store", renamed["store"], "--patch", write_patch(
        renamed["tmp"] / "p_channel.json",
        [{"op": "rename", "id": ids["plate_drive"], "display_name": "plate_x", "channel": "plate_x"}])))
    assert err["code"] == "invalid" and err["at"].startswith("patch.ops[0]"), err
    assert c.snapshot(renamed["store"]) == before
    # the motion keyed by the channel (the unchanged fixture motion) runs, and the model is the v1 generator's
    proc = t.candidate_run(renamed["build"], world["motion"], renamed["tmp"] / "runs_channel", world["env"],
                           store=renamed["store"], name="channel")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    mine = (t.run_folder(proc) / "model.feb").read_text(encoding="iso-8859-1")
    assert t.first_difference(mine, reference_feb(world)) is None


def test_adr63_after_a_rename_a_motion_keyed_by_the_new_display_name_is_refused_before_the_solver_starts(
        world, renamed, tmp_path):
    m = b.manifest(renamed["store"], renamed["rev"])
    (plate,) = [d for d in m["drivers"] if d["id"] == renamed["ids"]["plate_drive"]]
    assert (plate["display_name"], plate.get("channel")) == ("plate_renamed", "plate_drive"), plate
    motion = rekeyed_motion(world, tmp_path / "m_display.json", "plate_drive", "plate_renamed")
    marker = tmp_path / "solver_ran.txt"
    env = t.standin(tmp_path, {"ran_marker": str(marker)})
    err = c.error(t.candidate_run(renamed["build"], motion, tmp_path / "runs", env, store=renamed["store"],
                                  name="display"))
    assert err["code"] == "invalid" and "plate_renamed" in err["at"], err
    assert not marker.exists(), "the solver was started for a motion whose driver key is a display name"
    assert not (tmp_path / "runs").exists() or not any((tmp_path / "runs").iterdir())


def test_adr63_build_and_candidate_run_match_motion_drivers_by_channel_not_by_the_v1_name(world, tmp_path):
    """A revision whose `plate_drive` driver carries the channel "plate_channel" (written by hand, as the T-45 schema
    tests publish a changed manifest; through the commands only import and migration write a channel). The channel
    is the only key the motion may use: keyed by it the run starts and the model is still the v1 generator's (the FEBio
    names belong to legacy-v1 and stay the v1 names); keyed by the v1 name it is refused before the solver starts."""
    store = tmp_path / "store"
    shutil.copytree(world["store"], store)

    def rechannel(m):
        m["drivers"][driver_index(m, "plate_drive")]["channel"] = "plate_channel"

    rev = b.hand_edit(store, world["rev"], rechannel)
    view = b.view(store, rev)
    assert [(d["display_name"], d.get("channel")) for d in view["drivers"]] == [
        ("head", "head"), ("plate_drive", "plate_channel")], view["drivers"]
    t.build(rev, store, tmp_path / "build")
    motion = rekeyed_motion(world, tmp_path / "m_channel.json", "plate_drive", "plate_channel")
    proc = t.candidate_run(tmp_path / "build", motion, tmp_path / "runs_channel", world["env"], store=store,
                           name="channel")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    mine = (t.run_folder(proc) / "model.feb").read_text(encoding="iso-8859-1")
    assert t.first_difference(mine, reference_feb(world)) is None
    marker = tmp_path / "solver_ran.txt"
    env = t.standin(tmp_path, {"ran_marker": str(marker)})
    err = c.error(t.candidate_run(tmp_path / "build", world["motion"], tmp_path / "runs_v1", env, store=store,
                                  name="v1name"))
    assert err["code"] == "invalid" and "plate_drive" in err["at"], err
    assert not marker.exists(), "the solver was started for a motion keyed by the v1 name instead of the channel"


def _drop(row):
    row.pop("channel", None)


def _set(value):
    def change(row):
        row["channel"] = value
    return change


BAD_CHANNELS = {
    "missing": _drop,                   # an asrp-scene/2 revision written before ADR-63
    "empty": _set(""),
    "non_ascii": _set("platé_drive"),
    "not_text": _set(7),
    "shared": _set("head"),             # the other driver's channel (its v1 name)
}


@pytest.mark.parametrize("case", sorted(BAD_CHANNELS))
def test_adr63_a_v2_revision_with_a_missing_or_bad_driver_channel_is_refused_on_read_at_that_field(
        world, copied_store, tmp_path, case):
    """Read time, not only write time: ADR-63 says a v2 revision without `channel` is refused when read, as a structure
    error at that driver. Empty, non-ASCII, non-text and shared channels break the same key the motion is matched by,
    so they are structure too (ADR-56 keeps only parameter value ranges out of the read), and every reader refuses them
    at the field: `scene inspect`, `build` (before it writes anything) and `scene edit` (before it publishes)."""
    store = copied_store

    def good(m):  # positive control: the same hand edit with a valid channel reads fine
        m["drivers"][driver_index(m, "plate_drive")]["channel"] = "plate_ok"

    control = b.hand_edit(store, world["rev"], good)
    view = c.ok(c.cli_in_process("scene", "inspect", control, "--store", store))
    assert [d.get("channel") for d in view["drivers"]] == ["head", "plate_ok"]

    index = driver_index(b.manifest(store, world["rev"]), "plate_drive")
    bad = b.hand_edit(store, world["rev"], lambda m: BAD_CHANNELS[case](m["drivers"][index]))
    wanted = {f"scene.json#/drivers/{index}/channel"}
    if case == "shared":
        wanted.add(f"scene.json#/drivers/{driver_index(b.manifest(store, world['rev']), 'head')}/channel")
    err = c.error(c.cli_in_process("scene", "inspect", bad, "--store", store))
    assert err["code"] == "invalid" and err["at"] in wanted, err
    err = c.error(c.cli_in_process("build", bad, "--store", store, "--profile", "legacy-v1", "--out", tmp_path / "b"))
    assert err["code"] == "invalid" and err["at"] in wanted, err
    assert not (tmp_path / "b").exists()
    head = next(d["id"] for d in b.manifest(store, world["rev"])["drivers"] if d["display_name"] == "head")
    before = c.snapshot(store)
    err = c.error(c.cli_in_process("scene", "edit", bad, "--store", store, "--patch", write_patch(
        tmp_path / "p.json", [{"op": "rename", "id": head, "display_name": "head_shown"}])))
    assert err["code"] == "invalid" and err["at"] in wanted, err
    assert c.snapshot(store) == before, "a refused edit left a new version or event behind"
