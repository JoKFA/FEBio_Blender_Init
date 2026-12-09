"""T-47 slice 3, outcome 11: substeps, rhoi and the interpolation leave the scene (card dated change (7), G-17).

Written before the code. Sources: docs/architecture/store-and-results-interface.md 2.3 (scene edit), 2.4 (the settings
table, "这三项不在场景里", the `--settings` file and its refusals, the old placement), 2.9 `session create` and 3.2 (the
settings digest); docs/tasks/T-47.md change (7), which cancels the part of change (5) that made a changed substeps
declaration a new revision; ADR-47 section 3; GAP_RULINGS G-17. Expected values are what each scene or file declares,
written by hand; the source pointers are the page's own strings.

Readings I chose (named where used):
- the page calls a non-canonical settings file `invalid`, but its own example is not in key order; every file a
  positive test gives here is canonical (c.canonical), and the refusal cases use files that are not strict JSON (a
  duplicate key, NaN, a cut-off file), which are wrong under any reading;
- a strict-JSON fault has no key to point at, so its `at` is the file name (as slice 2 does for a segment file);
- `<文件>` in a pointer is the file's name as given on the command line (slice 2's reading for `<segment>`);
- `scene edit` has no operation for `session_defaults` (2.3 lists rename, set_material, set_mass_damping): an operation
  aimed at it is refused `invalid` and no revision appears; an allowed edit carries `session_defaults` over unchanged;
- to reach the candidate run's own refusal of the old placement (the build refuses such a revision first), the build
  record of a clean revision is re-pointed at the old-placement revision and its build_id recomputed; the members are
  the same files because the two revisions differ only in `solver`.
"""

import copy
import json
import shutil
from pathlib import Path

import c02_support as c
import pytest
import t45_bundle as b
import t46_scene as t
import t47_session as ts

MOVED = ("substeps_per_frame", "numerical_damping_rhoi", "motion_between_frames")
SOLVER_KEEPS = {"analysis", "fps", "damping", "gravity_mm_per_s2"}


class World:
    pass


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    w = World()
    w.tmp = tmp_path_factory.mktemp("t47s3_settings")
    w.v1 = ts.make_v1(w.tmp / "v1", holds="hanging")  # declares substeps 2 and rhoi .25 (tests/t47_session.py)
    w.store = w.tmp / "store"
    w.revision = ts.migrate(w.v1["folder"], w.store)
    w.profile = ts.write_profile(w.tmp)
    w.env = ts.standin(w.tmp / "standin")
    w.counter = 0
    return w


def fresh(w, tag: str) -> Path:
    w.counter += 1
    return w.tmp / "s" / f"{w.counter:03d}"  # short: 2.9 refuses an --out longer than 100 characters


def manifest(store: Path, revision: str) -> dict:
    return json.loads((Path(store) / "scenes" / revision / "scene.json").read_bytes())


def canonical_settings(folder: Path, name: str = "my_settings.json", **keys) -> Path:
    return ts.settings_file(folder, name, raw=c.canonical({"format": "asrp-session-settings/1", **keys}))


def locked(session: Path) -> dict:
    return json.loads((Path(session) / "session.json").read_bytes())["solver_settings"]


def scene_source(key: str) -> dict:
    return {"from": "scene", "pointer": f"scene.json#/session_defaults/{key}"}


def settings_source(key: str) -> dict:
    return {"from": "settings", "pointer": f"settings.json#/{key}"}


def check_other_sources(sources: dict) -> None:
    """The four fixed settings are defaults (2.4 table); analysis comes from the scene, which declares `dynamic`."""
    for key in ("max_retries", "opt_iter", "dtmin_fraction", "qn_method"):
        assert sources[key] == {"from": "default"}, (key, sources[key])
    assert sources["analysis"]["from"] == "scene", sources["analysis"]


# --- where import and migration put the three ------------------------------------------------------------------------


@pytest.mark.parametrize("declared", [
    {"substeps_per_frame": 2, "numerical_damping_rhoi": 0.25},
    {"substeps_per_frame": 3, "numerical_damping_rhoi": -2.0, "motion_between_frames": "smooth"},
])
def test_migration_writes_the_declared_session_settings_into_session_defaults_and_none_into_solver(tmp_path, declared):
    v1 = ts.make_v1(tmp_path / "v1", solver=declared)
    store = tmp_path / "store"
    m = manifest(store, ts.migrate(v1["folder"], store))
    assert set(m["solver"]) <= SOLVER_KEEPS and not set(MOVED) & set(m["solver"]), sorted(m["solver"])
    defaults = m["session_defaults"]
    assert {k: v["value"] for k, v in defaults.items()} == declared
    fps = m["solver"]["fps"]
    for key in declared:
        assert set(defaults[key]) == set(fps), (key, defaults[key])  # "和其他参数同一形状"
        assert defaults[key]["source"] == [{**fps["source"][0], "pointer": f"/solver/{key}/value"}], defaults[key]


def test_migration_of_a_scene_that_declares_only_its_substeps_writes_only_that(tmp_path):
    """tests/cube_scene.py declares one substep and no rhoi, no interpolation: nothing is made up."""
    t.make_v1(tmp_path / "v1")
    store = tmp_path / "store"
    m = manifest(store, t.migrate(tmp_path / "v1", store)["revision"])
    assert {k: v["value"] for k, v in m["session_defaults"].items()} == {"substeps_per_frame": 1}
    assert not set(MOVED) & set(m["solver"])


def test_bundle_import_writes_the_ziva_solvers_substeps_into_session_defaults(tmp_path):
    bundle = b.Bundle(tmp_path / "bundle", plug="Go")
    bundle.geo("zGeoSkin", "cloth", "zCloth1", mat="zMat", z=0)
    bundle.geo("zGeoBone", "bone", "zBone1", z=1)
    bundle.attach("zAttach1", "zGeoSkin", "zGeoBone", dict(b.MAP))
    bundle.node("zSolver1", "zSolver", {"framesPerSecond": 30, "substeps": 3, "massDamping": 0.0})
    bundle.write()
    store = tmp_path / "store"
    m = manifest(store, b.bundle_import(bundle, store)["revision"])
    assert "substeps_per_frame" not in m["solver"] and m["solver"]["fps"]["value"] == 30
    (entry,) = m["session_defaults"].values()
    assert list(m["session_defaults"]) == ["substeps_per_frame"] and entry["value"] == 3
    assert entry["source"] == [{"path": "ziva_attributes.json", "pointer": "/zSolver1/attributes/substeps"}], entry


@pytest.mark.parametrize("op", [
    {"op": "set_session_default", "field": "substeps_per_frame", "value": 4},
    {"op": "set_substeps", "value": 4},
    {"op": "set_mass_damping", "field": "substeps_per_frame", "value": 4},
])
def test_scene_edit_cannot_change_session_defaults_and_an_allowed_edit_carries_them_over(world, tmp_path, op):
    w = world
    store = shutil.copytree(w.store, tmp_path / "store")
    before = sorted(p.name for p in (store / "scenes").iterdir())

    def edit(ops):
        path = tmp_path / f"patch_{len(list(tmp_path.glob('patch_*')))}.json"
        path.write_bytes(json.dumps({"format": "asrp-scene-patch/1", "ops": ops}).encode())
        return c.cli("scene", "edit", w.revision, "--store", store, "--patch", path)

    err = c.error(edit([op]))
    assert err["code"] == "invalid", err
    assert sorted(p.name for p in (store / "scenes").iterdir()) == before
    child = c.ok(edit([{"op": "set_mass_damping", "value": 0.5}]))["revision"]  # the control
    assert manifest(store, child)["session_defaults"] == manifest(store, w.revision)["session_defaults"]


# --- the resolver: --settings file, then session_defaults, then the default ----------------------------------------


RESOLVE = {
    # label: (keys of the --settings file or None for no file, substeps and its source, rhoi and its source)
    "no_file": (None, (2, "scene"), (0.25, "scene")),
    "substeps_only": ({"substeps_per_frame": 4}, (4, "settings"), (0.25, "scene")),
    "rhoi_only": ({"numerical_damping_rhoi": -2.0}, (2, "scene"), (-2.0, "settings")),
    "both": ({"substeps_per_frame": 1, "numerical_damping_rhoi": 1.0}, (1, "settings"), (1.0, "settings")),
    "rhoi_zero_bound": ({"numerical_damping_rhoi": 0.0}, (2, "scene"), (0.0, "settings")),
}


@pytest.mark.parametrize("label", sorted(RESOLVE))
def test_session_create_takes_each_setting_from_the_file_then_the_scene_and_copies_the_file(world, tmp_path, label):
    w = world
    keys, (substeps, s_from), (rhoi, r_from) = RESOLVE[label]
    out = fresh(w, label)
    more = ()
    if keys is not None:
        path = canonical_settings(tmp_path, **keys)
        more = ("--settings", path)
    c.ok(ts.create(w.revision, w.store, out, w.env, profile=w.profile, more=more))
    settings = locked(out)
    assert settings["values"] == {**ts.LOCKED, "substeps_per_frame": substeps, "numerical_damping_rhoi": rhoi}
    for key, origin in (("substeps_per_frame", s_from), ("numerical_damping_rhoi", r_from)):
        want = settings_source(key) if origin == "settings" else scene_source(key)
        assert settings["sources"][key] == want, (key, settings["sources"][key])
    check_other_sources(settings["sources"])
    if keys is None:
        assert not (out / "settings.json").exists()
    else:
        assert (out / "settings.json").read_bytes() == path.read_bytes()  # the copy the pointers name


def test_a_hand_written_settings_file_in_any_key_order_and_spacing_is_accepted_and_copied_as_written(world, tmp_path):
    """2.4 (as of 68e4629): the file is written by hand, key order and white space are free; strict JSON is required."""
    w = world
    raw = b'{\n  "format": "asrp-session-settings/1",\n  "substeps_per_frame": 3\n}\n'
    path = ts.settings_file(tmp_path, "hand.json", raw=raw)
    out = fresh(w, "hand_written")
    c.ok(ts.create(w.revision, w.store, out, w.env, profile=w.profile, more=("--settings", path)))
    assert locked(out)["values"]["substeps_per_frame"] == 3
    assert locked(out)["sources"]["substeps_per_frame"] == settings_source("substeps_per_frame")
    assert (out / "settings.json").read_bytes() == raw


def test_a_scene_without_rhoi_gets_the_default_and_says_so(world, tmp_path):
    t.make_v1(tmp_path / "v1")
    store = tmp_path / "store"
    revision = t.migrate(tmp_path / "v1", store)["revision"]
    out = tmp_path / "s"  # short: 2.9 refuses an --out longer than 100 characters
    c.ok(c.cli("session", "create", revision, "--store", store, "--profile", "legacy-v1", "--out", out, "--threads", "1",
               extra_env=world.env))
    settings = locked(out)
    assert settings["values"]["substeps_per_frame"] == 1 and settings["values"]["numerical_damping_rhoi"] == 0.0
    assert settings["sources"]["substeps_per_frame"] == scene_source("substeps_per_frame")
    assert settings["sources"]["numerical_damping_rhoi"] == {"from": "default"}


def test_substeps_declared_nowhere_is_refused_at_settings_and_a_file_that_gives_them_is_enough(world, tmp_path):
    w = world
    store = shutil.copytree(w.store, tmp_path / "store")
    revision = b.hand_edit(store, w.revision, lambda m: m["session_defaults"].pop("substeps_per_frame"))
    before = c.snapshot(store)
    out = tmp_path / "s1"
    err = c.error(ts.create(revision, store, out, w.env, profile=w.profile))
    assert err["code"] == "invalid" and err["at"] == "--settings", err
    assert not out.exists() and c.snapshot(store) == before
    rhoi_only = canonical_settings(tmp_path, "rhoi.json", numerical_damping_rhoi=0.5)
    err = c.error(ts.create(revision, store, out, w.env, profile=w.profile, more=("--settings", rhoi_only)))
    assert err["code"] == "invalid" and err["at"] == "--settings", err
    assert not out.exists()
    path = canonical_settings(tmp_path, substeps_per_frame=5)
    c.ok(ts.create(revision, store, out, w.env, profile=w.profile, more=("--settings", path)))
    settings = locked(out)
    assert settings["values"]["substeps_per_frame"] == 5
    assert settings["sources"]["substeps_per_frame"] == settings_source("substeps_per_frame")
    assert settings["sources"]["numerical_damping_rhoi"] == scene_source("numerical_damping_rhoi")


def test_other_substeps_on_the_same_revision_is_the_same_build_and_other_settings_in_the_state_identity(world, tmp_path):
    """Change (7): changing substeps is not a new revision and not a new build, only another session setting, which
    enters every state's settings_sha256 (3.2)."""
    w = world
    sag = ts.expected_sag_mm(w.v1) * ts.K
    root = ts.write_segment(tmp_path, "root.json", ts.segment(0, 3, initialization={"kind": "gravity",
                                                                                     "settle_until_frame": 3}))
    ids = {}
    for substeps in (2, 3):
        out = tmp_path / f"s{substeps}"
        path = canonical_settings(tmp_path, f"sub{substeps}.json", substeps_per_frame=substeps)
        created = c.ok(ts.create(w.revision, w.store, out, w.env, profile=w.profile, more=("--settings", path)))
        env = ts.spec_env(w.env, tmp_path / "specs", {"sag": sag}, f"spec{substeps}")
        state = c.ok(ts.advance(out, "root", root, env))["state_id"]
        identity = json.loads((ts.state_dir(out, state) / "state.json").read_bytes())["identity"]
        want = ts.sha(c.canonical({"solver_settings": locked(out), "segment_settings": {
            "interpolation": "linear", "smooth_samples_per_substep": 4}}))
        assert identity["settings_sha256"] == want and identity["build_id"] == created["build_id"]
        ids[substeps] = (created["build_id"], (out / "build" / "build.json").read_bytes(), identity["settings_sha256"],
                         locked(out)["values"]["substeps_per_frame"])
    assert ids[2][0] == ids[3][0] and ids[2][1] == ids[3][1], "another substeps value changed the build"
    assert ids[2][2] != ids[3][2] and (ids[2][3], ids[3][3]) == (2, 3)


# --- the --settings refusals ------------------------------------------------------------------------------------------


SETTINGS_REFUSALS = {
    # label: (file bytes or None for a file that does not exist, code, pointer after the file name or None for any)
    "missing_file": (None, "missing", None),
    "other_format": (c.canonical({"format": "asrp-session-settings/2", "substeps_per_frame": 2}), "unsupported_format",
                     "#/format"),
    "no_format": (c.canonical({"substeps_per_frame": 2}), "unsupported_format", "#/format"),
    "unknown_key": (c.canonical({"format": "asrp-session-settings/1", "substeps": 2}), "invalid", "#/substeps"),
    "substeps_zero": (c.canonical({"format": "asrp-session-settings/1", "substeps_per_frame": 0}), "invalid",
                      "#/substeps_per_frame"),
    "substeps_negative": (c.canonical({"format": "asrp-session-settings/1", "substeps_per_frame": -2}), "invalid",
                          "#/substeps_per_frame"),
    "substeps_fraction": (c.canonical({"format": "asrp-session-settings/1", "substeps_per_frame": 2.5}), "invalid",
                          "#/substeps_per_frame"),
    "substeps_bool": (c.canonical({"format": "asrp-session-settings/1", "substeps_per_frame": True}), "invalid",
                      "#/substeps_per_frame"),
    "substeps_text": (c.canonical({"format": "asrp-session-settings/1", "substeps_per_frame": "2"}), "invalid",
                      "#/substeps_per_frame"),
    "rhoi_above_one": (c.canonical({"format": "asrp-session-settings/1", "numerical_damping_rhoi": 1.5}), "invalid",
                       "#/numerical_damping_rhoi"),
    "rhoi_minus_one": (c.canonical({"format": "asrp-session-settings/1", "numerical_damping_rhoi": -1.0}), "invalid",
                       "#/numerical_damping_rhoi"),
    "rhoi_between": (c.canonical({"format": "asrp-session-settings/1", "numerical_damping_rhoi": -0.5}), "invalid",
                     "#/numerical_damping_rhoi"),
    "rhoi_bool": (c.canonical({"format": "asrp-session-settings/1", "numerical_damping_rhoi": True}), "invalid",
                  "#/numerical_damping_rhoi"),
    "interpolation_for_a_session": (c.canonical({"format": "asrp-session-settings/1", "motion_between_frames": "linear"}),
                                    "invalid", "#/motion_between_frames"),
    "duplicate_key": (b'{"format":"asrp-session-settings/1","substeps_per_frame":2,"substeps_per_frame":2}', "invalid",
                      ""),
    "nan": (b'{"format":"asrp-session-settings/1","numerical_damping_rhoi":NaN}', "invalid", ""),
    "cut_off": (b'{"format":"asrp-session-settings/1","substeps_per', "invalid", ""),
}


@pytest.mark.parametrize("label", sorted(SETTINGS_REFUSALS))
def test_a_bad_settings_file_is_refused_by_session_create_before_anything_is_written(world, tmp_path, label):
    w = world
    raw, code, pointer = SETTINGS_REFUSALS[label]
    name = f"set_{label}.json"
    path = tmp_path / name
    if raw is not None:
        path.write_bytes(raw)
    out = tmp_path / "s"  # short: 2.9 refuses an --out longer than 100 characters
    before = c.snapshot(w.store)
    err = c.error(ts.create(w.revision, w.store, out, w.env, profile=w.profile, more=("--settings", path)))
    assert err["code"] == code, (label, err)
    if pointer is not None:
        assert err["at"] == name + pointer, (label, err)
    assert not out.exists(), f"{label}: the refusal left the session folder"
    assert c.snapshot(w.store) == before


def test_the_settings_refusal_cases_are_wrong_only_where_they_say(world, tmp_path):
    """The control for the table above: the same shapes with legal values are accepted (rhoi -2, 0 and 1; one substep)."""
    w = world
    for i, keys in enumerate(({"numerical_damping_rhoi": -2.0}, {"numerical_damping_rhoi": 1.0},
                              {"substeps_per_frame": 1, "numerical_damping_rhoi": 0.0})):
        path = canonical_settings(tmp_path, f"ok{i}.json", **keys)
        c.ok(ts.create(w.revision, w.store, tmp_path / f"s{i}", w.env, profile=w.profile, more=("--settings", path)))
        assert {k: locked(tmp_path / f"s{i}")["values"][k] for k in keys} == keys


# --- a revision that still has the three under `solver` -------------------------------------------------------------


def old_placement(store: Path, revision: str, key: str) -> str:
    """The revision with `key` under `solver` again (the shape of the fps entry, its own value), as a revision made
    before slice 3 would have it; for the substeps, also without the session_defaults entry, as such a revision was."""
    value = {"substeps_per_frame": 2, "numerical_damping_rhoi": 0.25, "motion_between_frames": "smooth"}[key]

    def change(m):
        entry = copy.deepcopy(m["solver"]["fps"])
        entry["value"] = value
        entry["source"][0]["pointer"] = f"/solver/{key}/value"
        m["solver"][key] = entry
        if key == "substeps_per_frame":
            m["session_defaults"].pop(key)

    return b.hand_edit(store, revision, change)


@pytest.fixture(scope="module")
def cube(tmp_path_factory):
    """The tests/t46_scene.py cube, migrated and built, with a motion, for the build and candidate-run commands."""
    tmp = tmp_path_factory.mktemp("t47s3_old")
    t.make_v1(tmp / "v1")
    motion = t.make_motion(tmp / "v1")
    store = tmp / "store"
    revision = t.migrate(tmp / "v1", store)["revision"]
    t.build(revision, store, tmp / "build")
    return dict(tmp=tmp, store=store, revision=revision, build=tmp / "build", motion=motion)


def repointed_build(cube: dict, revision: str, dest: Path) -> Path:
    shutil.copytree(cube["build"], dest)
    record = json.loads((dest / "build.json").read_bytes())
    record.pop("build_id")
    record["scene"]["revision"] = revision
    record["result_seed"]["scene"]["revision"] = revision  # build.load checks the seed against the scene too
    record["build_id"] = ts.sha(c.canonical(record))
    (dest / "build.json").write_bytes(c.canonical(record))
    return dest


@pytest.mark.parametrize("key", MOVED)
def test_a_revision_with_a_session_setting_still_under_solver_is_refused_by_build_candidate_run_and_session_create(
        cube, tmp_path, key):
    store = shutil.copytree(cube["store"], tmp_path / "store")
    bad = old_placement(store, cube["revision"], key)
    at = f"scene.json#/solver/{key}"
    before = c.snapshot(store)
    marker = tmp_path / "ran"
    env = t.standin(tmp_path, {"ran_marker": str(marker)})

    err = c.error(c.cli("build", bad, "--store", store, "--profile", "legacy-v1", "--out", tmp_path / "build"))
    assert (err["code"], err["at"]) == ("invalid", at), err
    assert not (tmp_path / "build").exists()

    err = c.error(c.cli("session", "create", bad, "--store", store, "--profile", "legacy-v1", "--out",
                        tmp_path / "session", "--threads", "1", extra_env=env))
    assert (err["code"], err["at"]) == ("invalid", at), err
    assert not (tmp_path / "session").exists()

    build = repointed_build(cube, bad, tmp_path / "build_repointed")
    err = c.error(t.candidate_run(build, cube["motion"], tmp_path / "runs", env, store=store, name="old"))
    assert (err["code"], err["at"]) == ("invalid", at), err
    assert not (tmp_path / "runs").exists() or not any((tmp_path / "runs").iterdir())
    assert not marker.exists() and c.snapshot(store) == before


def test_the_repointed_build_harness_runs_when_the_revision_is_clean(cube, tmp_path):
    """The control for the candidate-run leg above: re-pointing a build at a clean revision that differs only in what
    the build does not read (another R: its session_defaults say two substeps) runs, with those two substeps."""
    store = shutil.copytree(cube["store"], tmp_path / "store")
    clean = b.hand_edit(store, cube["revision"], lambda m: m["session_defaults"]["substeps_per_frame"].update(value=2))
    assert clean != cube["revision"]
    build = repointed_build(cube, clean, tmp_path / "build")
    proc = t.candidate_run(build, cube["motion"], tmp_path / "runs", t.standin(tmp_path), store=store, name="ok")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    record = json.loads((t.run_folder(proc) / "candidate-run.json").read_bytes())
    assert record["solver_settings"]["values"]["substeps_per_frame"] == 2
