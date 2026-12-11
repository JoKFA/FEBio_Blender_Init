"""T-47 slices 1 and 3: the session solver settings (everyday level, synthetic stand-in solver).

Promises, from docs/architecture/store-and-results-interface.md 2.3, 2.4, 2.9, 3.2, build-and-attachments.md "五层设置归属",
ADR-47 section 3 and the card's dated changes (5) and (7):
- `build.json` is `asrp-build/2`; `physical` holds gravity, damping and fps with their sources, and no session or
  segment setting.
- bundle import writes substeps, rhoi and interpolation to `session_defaults`, never to `solver`; a scene
  edit leaves them alone; `session create` takes and copies the file.
Expected values are worked out by hand from what each scene declares (frames from tests/t46_scene.py): step size
1 / (fps x substeps), time steps (frames - 1) x substeps, minimal step 1/256 of that, the plate's curve
K x OFFSET[0] x min(1, f / RAMP). The page does not fix the names inside `sources` and `environment`: the helpers look
for the thread counts and the executable by meaning; the values they must find are fixed.
"""

import copy
import hashlib
import json
import shutil
import xml.etree.ElementTree as ET
from pathlib import Path

import c02_support as c
import pytest
import t45_bundle as b
import t46_scene as t
import t47_session as ts

K = t.K

# What each scene declares (tests/cube_scene.py: fps 30, one substep, damping 0, gravity -9810 along z).
DEFAULT = dict(fps=30, substeps=1, rhoi=0.0, damping=0.0, gravity=[0.0, 0.0, -9810.0], interpolation="linear")
A_SOLVER = dict(fps=24, substeps_per_frame=3, damping=0.375, gravity_mm_per_s2=[0.0, 0.0, -4905.0],
                numerical_damping_rhoi=0.25, motion_between_frames="smooth")
A = dict(fps=24, substeps=3, rhoi=0.25, damping=0.375, gravity=[0.0, 0.0, -4905.0], interpolation="smooth")
R1 = dict(DEFAULT, substeps=4)  # the hand-edited revision of the two-revision store
SETTINGS_SPEC = dict(DEFAULT, substeps=3, rhoi=-2.0, interpolation="smooth")

SESSION_WORDS = ("substeps", "rhoi", "numerical_damping", "max_retries", "opt_iter", "dtmin", "qn_method",
                 "motion_between_frames", "interpolation", "smooth_samples", "analysis")
PHYSICAL = {"gravity_mm_per_s2", "damping", "fps"}
MOVED = ("substeps_per_frame", "numerical_damping_rhoi", "motion_between_frames")
SOLVER_KEEPS = {"analysis", "fps", "damping", "gravity_mm_per_s2"}
HEAD = {"format": "asrp-session-settings/1"}


# --- reading what a run wrote --------------------------------------------------------------------------------------


def entries(value):
    """Every (key, value) pair of a JSON value, at any depth."""
    if isinstance(value, dict):
        for key, item in value.items():
            yield key, item
            yield from entries(item)
    elif isinstance(value, list):
        for item in value:
            yield from entries(item)


def build_text(folder: Path) -> str:
    return "\n".join(p.read_bytes().decode("utf-8") for p in sorted(Path(folder).rglob("*.json")))


def physical_values(record: dict) -> dict:
    """{name: value} of the three physical settings, whether `physical` keeps them directly or under `values`."""
    part = record["physical"]
    flat = part["values"] if isinstance(part.get("values"), dict) else {k: v for k, v in part.items() if k != "sources"}
    return {key: (item["value"] if isinstance(item, dict) and "value" in item else item) for key, item in flat.items()}


def tree(folder: Path) -> dict[str, bytes]:
    return {p.relative_to(folder).as_posix(): p.read_bytes() for p in sorted(Path(folder).rglob("*")) if p.is_file()}


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()




# --- hand expectations on model.feb ----------------------------------------------------------------------------------


def flat(points) -> list[float]:
    """The numbers of a list of points, one after the other; pytest.approx does not take nested tuples."""
    return [float(v) for p in points for v in p]


def points(controller: ET.Element) -> list[tuple[float, float]]:
    return [tuple(float(v) for v in p.text.split(",")) for p in controller.iter("pt")]










# --- hand expectations on what is recorded ---------------------------------------------------------------------------










# --- inputs ----------------------------------------------------------------------------------------------------------


def make_case(tmp: Path, tag: str, solver: dict | None) -> dict:
    store = tmp / f"store_{tag}"
    v1 = t.make_v2(tmp / f"cube_{tag}", store, solver=solver)
    rev = v1["revision"]
    out = tmp / f"build_{tag}"
    built = t.build(rev, store, out)
    return dict(tmp=tmp, tag=tag, v1=v1, store=store, rev=rev, build=out, built=built,
                record=json.loads((out / "build.json").read_bytes()), store_id=built["store_id"])




@pytest.fixture(scope="module")
def tmp(tmp_path_factory):
    return tmp_path_factory.mktemp("t47_settings")


@pytest.fixture(scope="module")
def env(tmp):
    return t.standin(tmp)


@pytest.fixture(scope="module")
def exe(env):
    return Path(env["ASRP_FEBIO"])


@pytest.fixture(scope="module")
def base(tmp):
    return make_case(tmp, "base", None)


@pytest.fixture(scope="module")
def declared(tmp):
    """Scene A: fps 24, three substeps, rhoi .25, damping .375, other gravity, smooth motion."""
    return make_case(tmp, "a", A_SOLVER)






@pytest.fixture(scope="module")
def two(base, tmp):
    """One store, two revisions: the base one (one substep) and a hand-edited one (four substeps)."""
    store = shutil.copytree(base["store"], tmp / "store_two")
    rev1 = b.hand_edit(store, base["rev"], lambda m: m["session_defaults"]["substeps_per_frame"].update(value=4))
    out = tmp / "build_r1"
    built = t.build(rev1, store, out)
    return dict(store=store, rev1=rev1, built1=built, build1=out)


# --- the build record keeps only what enters the physics -------------------------------------------------------------


@pytest.mark.parametrize("which, spec", [("declared", A)])
def test_the_build_is_format_2_with_gravity_damping_and_fps_and_no_session_or_segment_setting(request, which, spec):
    """Scene A declares other values than the defaults, so a build that kept a session setting (under any name that holds
    one of the words) would show it."""
    case = request.getfixturevalue(which)
    record = case["record"]
    assert record["format"] == "asrp-build/2" and "solver_defaults" not in record
    assert physical_values(record) == {"gravity_mm_per_s2": spec["gravity"], "damping": spec["damping"],
                                       "fps": spec["fps"]}
    text = json.dumps(record["physical"])
    for field in PHYSICAL:
        assert f"/solver/{field}" in text or f"solver.{field}" in text, f"`physical` does not say where {field} came from"
    assert set(record["physical"]) - {"values", "sources"} in (set(), PHYSICAL)
    assert [w for w in SESSION_WORDS if w in build_text(case["build"]).lower()] == []


# --- the run takes the settings from the scene revision in the store -------------------------------------------------








def test_the_build_names_its_own_revision_and_another_revision_is_the_same_build_but_for_it(base, two):
    """The store holds the base revision and a later hand-edited one: the build of the later one gets the later
    settings; the record seals the revision, so the two builds differ in nothing else, member for member."""
    assert two["built1"]["build_id"] != base["built"]["build_id"] and two["built1"]["revision"] == two["rev1"]

    def without_revision(build, revision):
        record = json.loads((build / "build.json").read_bytes())
        record.pop("build_id")
        return json.loads(c.canonical(record).decode("utf-8").replace(revision, "REVISION"))

    assert without_revision(base["build"], base["rev"]) == without_revision(two["build1"], two["rev1"])
    members = lambda folder: {k: v for k, v in tree(folder).items() if k != "build.json"}  # noqa: E731
    assert members(base["build"]) == members(two["build1"])


# --- the store, the file and the build: what is refused, and before what -------------------------------------------------
















# --- session defaults: where migration and import put them, and what `session create` does with them ---------------


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("t47s3_settings")
    store = tmp / "store"
    v1 = ts.make_v2(tmp / "cube", store, holds="hanging")  # declares substeps 2 and rhoi .25 (tests/t47_session.py)
    revision = v1["revision"]
    return dict(tmp=tmp, v1=v1, store=store, revision=revision, profile=ts.write_profile(tmp),
                env=ts.standin(tmp / "standin"), counter=[0])


def fresh(w) -> Path:
    w["counter"][0] += 1
    return w["tmp"] / "s" / f"{w['counter'][0]:03d}"  # short: 2.9 refuses an --out longer than 100 characters


def manifest(store: Path, revision: str) -> dict:
    return json.loads((Path(store) / "scenes" / revision / "scene.json").read_bytes())


def canonical_settings(folder: Path, name: str = "my_settings.json", **keys) -> Path:
    return ts.settings_file(folder, name, raw=c.canonical({**HEAD, **keys}))


def locked(session: Path) -> dict:
    return json.loads((Path(session) / "session.json").read_bytes())["solver_settings"]


def scene_source(key: str) -> dict:
    return {"from": "scene", "pointer": f"scene.json#/session_defaults/{key}"}


def settings_source(key: str) -> dict:
    return {"from": "settings", "pointer": f"settings.json#/{key}"}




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


def test_scene_edit_cannot_change_session_defaults_and_an_allowed_edit_carries_them_over(world, tmp_path):
    w = world
    store = shutil.copytree(w["store"], tmp_path / "store")
    before = sorted(p.name for p in (store / "scenes").iterdir())

    def edit(ops):
        path = tmp_path / f"patch_{len(list(tmp_path.glob('patch_*')))}.json"
        path.write_bytes(json.dumps({"format": "asrp-scene-patch/1", "ops": ops}).encode())
        return c.cli("scene", "edit", w["revision"], "--store", store, "--patch", path)

    err = c.error(edit([{"op": "set_session_default", "field": "substeps_per_frame", "value": 4}]))
    assert err["code"] == "invalid", err
    assert sorted(p.name for p in (store / "scenes").iterdir()) == before
    child = c.ok(edit([{"op": "set_mass_damping", "value": 0.5}]))["revision"]  # the control
    assert manifest(store, child)["session_defaults"] == manifest(store, w["revision"])["session_defaults"]


RESOLVE = {
    # label: (bytes of the --settings file or None, substeps and its source, rhoi and its source)
    "no_file": (None, (2, "scene"), (0.25, "scene")),
    "substeps_by_hand": (b'{\n  "format": "asrp-session-settings/1",\n  "substeps_per_frame": 4\n}\n',  # any key order
                         (4, "settings"), (0.25, "scene")),
    "rhoi_zero": (c.canonical({**HEAD, "numerical_damping_rhoi": 0.0}), (2, "scene"), (0.0, "settings")),
}


@pytest.mark.parametrize("label", sorted(RESOLVE))
def test_session_create_takes_each_setting_from_the_file_then_the_scene_and_copies_the_file(world, tmp_path, label):
    w = world
    raw, (substeps, s_from), (rhoi, r_from) = RESOLVE[label]
    out = fresh(w)
    more = ()
    if raw is not None:
        path = ts.settings_file(tmp_path, raw=raw)
        more = ("--settings", path)
    c.ok(ts.create(w["revision"], w["store"], out, w["env"], profile=w["profile"], more=more))
    settings = locked(out)
    assert settings["values"] == {**ts.LOCKED, "substeps_per_frame": substeps, "numerical_damping_rhoi": rhoi}
    for key, origin in (("substeps_per_frame", s_from), ("numerical_damping_rhoi", r_from)):
        want = settings_source(key) if origin == "settings" else scene_source(key)
        assert settings["sources"][key] == want, (key, settings["sources"][key])
    for key in ("max_retries", "opt_iter", "dtmin_fraction", "qn_method"):
        assert settings["sources"][key] == {"from": "default"}, key
    assert settings["sources"]["analysis"]["from"] == "scene"
    if raw is None:
        assert not (out / "settings.json").exists()
    else:
        assert (out / "settings.json").read_bytes() == raw  # the copy the pointers name, as written


def test_substeps_declared_nowhere_is_refused_at_settings_and_a_file_that_gives_them_is_enough(world, tmp_path):
    """Neither substeps nor rhoi in the scene: a file with only rhoi still lacks the substeps; a file with the substeps
    is enough, and the rhoi nobody gives is the default and says so."""
    w = world
    store = shutil.copytree(w["store"], tmp_path / "store")

    def strip(m):
        m["session_defaults"].pop("substeps_per_frame")
        m["session_defaults"].pop("numerical_damping_rhoi")

    revision = b.hand_edit(store, w["revision"], strip)
    before = c.snapshot(store)
    out = tmp_path / "s1"
    for more in ((), ("--settings", canonical_settings(tmp_path, "rhoi.json", numerical_damping_rhoi=0.5))):
        err = c.error(ts.create(revision, store, out, w["env"], profile=w["profile"], more=more))
        assert err["code"] == "invalid" and err["at"] == "--settings", err
        assert not out.exists() and c.snapshot(store) == before
    path = canonical_settings(tmp_path, substeps_per_frame=5)
    c.ok(ts.create(revision, store, out, w["env"], profile=w["profile"], more=("--settings", path)))
    settings = locked(out)
    assert settings["values"]["substeps_per_frame"] == 5 and settings["values"]["numerical_damping_rhoi"] == 0.0
    assert settings["sources"]["substeps_per_frame"] == settings_source("substeps_per_frame")
    assert settings["sources"]["numerical_damping_rhoi"] == {"from": "default"}


def test_a_scene_default_of_2_0_is_refused_by_session_create_even_when_the_settings_file_gives_an_integer(world, tmp_path):
    """G-42 (2.4): `scene.json#/session_defaults/substeps_per_frame: 2.0` is an invalid declaration, refused at that
    pointer whether or not `--settings` supplies its own (integer) value; the refusal leaves no session and does not
    touch the store."""
    w = world
    store = shutil.copytree(w["store"], tmp_path / "store")
    revision = b.hand_edit(store, w["revision"],
                           lambda m: m["session_defaults"]["substeps_per_frame"].update(value=2.0))
    before = c.snapshot(store)
    three = canonical_settings(tmp_path, "three.json", substeps_per_frame=3)
    for k, more in enumerate(((), ("--settings", three))):
        out = tmp_path / f"s{k}"
        err = c.error(ts.create(revision, store, out, w["env"], profile=w["profile"], more=more))
        assert (err["code"], err["at"]) == ("invalid", "scene.json#/session_defaults/substeps_per_frame"), (k, err)
        assert not out.exists() and c.snapshot(store) == before


def bad(**keys):
    return c.canonical({**HEAD, **keys})


SETTINGS_REFUSALS = {
    # label: (file bytes or None for a file that does not exist, code, pointer after the file name or None for any)
    "missing_file": (None, "missing", None),
    "other_format": (c.canonical({"format": "asrp-session-settings/2", "substeps_per_frame": 2}), "unsupported_format",
                     "#/format"),
    "unknown_key": (bad(substeps=2), "invalid", "#/substeps"),
    "substeps_zero": (bad(substeps_per_frame=0), "invalid", "#/substeps_per_frame"),
    "rhoi_above_one": (bad(numerical_damping_rhoi=1.5), "invalid", "#/numerical_damping_rhoi"),
    "rhoi_between": (bad(numerical_damping_rhoi=-0.5), "invalid", "#/numerical_damping_rhoi"),
    "interpolation_for_a_session": (bad(motion_between_frames="linear"), "invalid", "#/motion_between_frames"),
    "duplicate_key": (b'{"format":"asrp-session-settings/1","substeps_per_frame":2,"substeps_per_frame":2}', "invalid",
                      ""),
}


@pytest.mark.parametrize("label", sorted(SETTINGS_REFUSALS))
def test_a_bad_settings_file_is_refused_by_session_create_before_anything_is_written(world, tmp_path, label):
    w = world
    raw, code, pointer = SETTINGS_REFUSALS[label]
    name = f"set_{label}.json"
    path = tmp_path / name
    if raw is not None:
        path.write_bytes(raw)
    out = tmp_path / "s"
    before = c.snapshot(w["store"])
    err = c.error(ts.create(w["revision"], w["store"], out, w["env"], profile=w["profile"], more=("--settings", path)))
    assert err["code"] == code, (label, err)
    if pointer is not None:
        assert err["at"] == name + pointer, (label, err)
    assert not out.exists(), f"{label}: the refusal left the session folder"
    assert c.snapshot(w["store"]) == before


# --- a revision that still has a session setting under `solver` --------------------------------------------------------


def old_placement(store: Path, revision: str, key: str) -> str:
    """The revision with `key` under `solver` again (the shape of the fps entry), as a revision made before slice 3
    would have it; for the substeps, also without the session_defaults entry."""
    value = {"substeps_per_frame": 2, "numerical_damping_rhoi": 0.25, "motion_between_frames": "smooth"}[key]

    def change(m):
        entry = copy.deepcopy(m["solver"]["fps"])
        entry["value"] = value
        entry["source"][0]["pointer"] = f"/solver/{key}/value"
        m["solver"][key] = entry
        if key == "substeps_per_frame":
            m["session_defaults"].pop(key)

    return b.hand_edit(store, revision, change)




def test_a_revision_with_a_session_setting_still_under_solver_is_refused_by_build_and_session_create(
        base, tmp_path):
    store = shutil.copytree(base["store"], tmp_path / "store")
    marker = tmp_path / "ran"
    env = t.standin(tmp_path, {"ran_marker": str(marker)})
    revs = {key: old_placement(store, base["rev"], key) for key in MOVED}
    for key, bad_rev in revs.items():  # every moved key is named by the build's refusal
        err = c.error(c.cli("build", bad_rev, "--store", store, "--profile", "legacy-v1", "--out", tmp_path / "build"))
        assert (err["code"], err["at"]) == ("invalid", f"scene.json#/solver/{key}"), err
        assert not (tmp_path / "build").exists()
    bad_rev = revs[MOVED[0]]
    at = f"scene.json#/solver/{MOVED[0]}"
    before = c.snapshot(store)

    err = c.error(c.cli("session", "create", bad_rev, "--store", store, "--profile", "legacy-v1", "--out",
                        tmp_path / "session", "--threads", "1", extra_env=env))
    assert (err["code"], err["at"]) == ("invalid", at), err
    assert not (tmp_path / "session").exists()

    assert not marker.exists() and c.snapshot(store) == before
