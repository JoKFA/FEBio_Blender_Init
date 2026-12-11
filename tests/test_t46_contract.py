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
    store = tmp / "store"
    v1 = t.make_v2(tmp / "cube", store)
    rev = v1["revision"]
    return World(tmp=tmp, v1=v1, store=store, rev=rev, env=t.standin(tmp), tissue=t.tissue_id(rev, store))


@pytest.fixture
def copied_store(world, tmp_path):
    return shutil.copytree(world["store"], tmp_path / "store")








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
    store = tmp_path / "store"
    rev = t.make_v2(tmp_path / "cube", store, landmarks=False)["revision"]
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
    def fractional(path):
        doc = json.loads(path.read_text(encoding="utf-8"))
        doc["tets"][0][0] += 0.25  # the content digest is taken after the cast to int, so it still matches
        path.write_text(json.dumps(doc), encoding="utf-8")

    rev = t.make_v2(tmp_path / "cube", tmp_path / "store", landmarks=False, tet_edit=fractional)["revision"]
    err = c.error(c.cli("build", rev, "--store", tmp_path / "store", "--profile", "legacy-v1", "--out", tmp_path / "b"))
    assert err["code"] == "invalid" and re.fullmatch(r"scene\.json#/objects/\d+/preferred_tet/tets", err["at"]), err


def seam_case(tmp_path, weld, profile):
    store = tmp_path / "store"
    rev = t.make_ring(tmp_path / "ring", store, weld)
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




















# --- the candidate run: bad solver output publishes nothing --------------------------------------------------------------

LOG_FAULTS = {"no_contact": "solver_failed", "exit3": "solver_failed", "error_termination": "solver_failed",
              "no_termination": "solver_failed"}
RECORD_FAULTS = ["truncate", "missing_row", "duplicate_row", "wrong_order", "nan", "inf", "extra_record",
                 "missing_record", "bad_time", "repeated_time"]


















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
















JUNK = ["Thumbs.db", "desktop.ini", ".DS_Store", "mesh/THUMBS.DB", "mesh/Desktop.INI", "deep/er/.ds_store"]








# --- second review (REVIEW2_VERDICTS.md items 1, 2, 5a, 6, 8, 9) -----------------------------------------------------------






def test_a_non_zero_default_in_an_attachment_weight_map_is_refused_by_build_as_unsupported(world, tmp_path):
    def raise_default(manifest):
        manifest["attachments"][0]["source_weights"]["default"] = 0.5

    store = tmp_path / "store"
    shutil.copytree(world["store"], store)
    revision = b.hand_edit(store, world["rev"], raise_default)
    err = c.error(c.cli("build", revision, "--store", store, "--profile", "legacy-v1", "--out", tmp_path / "wd"))
    assert err["code"] == "unsupported" and "source_weights" in err["at"], err
    assert not (tmp_path / "wd").exists()










def test_an_edit_that_repeats_the_stored_value_keeps_the_revision(world, tmp_path):
    store = tmp_path / "store"
    shutil.copytree(world["store"], store)
    out = c.ok(c.cli("scene", "edit", world["rev"], "--store", store, "--patch",
                     patch(world, [{"op": "set_material", "id": world["tissue"], "field": "E_mpa", "value": t.E_BASE}],
                           "p_same.json")))
    assert out["revision"] == world["rev"] and out["parent_revision"] == world["rev"]




# --- ADR-63 point 1: every v2 driver carries its motion channel key ------------------------------------------------------
# The promises (ADR-63 point 1; store-and-results-interface 2.8; scene-and-data section 1): each driver row of an
# asrp-scene/2 revision has `channel`, the key a motion file uses for it (ASCII, unique in the scene, non-empty);
# `scene migrate-v1` takes the v1 driver name; `rename` changes `display_name` only; the build and the candidate run
# match motion drivers by `channel`; a revision whose driver lacks it is refused on read as a structure error at that
# driver; the FEBio names legacy-v1 writes stay the v1 names, so model.feb does not change. Expected values come from
# the fixture's v1 scene.json read directly and from the v1 generator's own text (normalised by the ruling, as in the
# milestone test), never from the product's output.




def driver_index(manifest: dict, display_name: str) -> int:
    (i,) = [i for i, d in enumerate(manifest["drivers"]) if d["display_name"] == display_name]
    return i






def write_patch(path: Path, ops: list) -> Path:
    path.write_text(json.dumps({"format": "asrp-scene-patch/1", "ops": ops}), encoding="utf-8", newline="\n")
    return path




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
