"""T-45 acceptance 4 and 5: what must be refused instead of computed wrong, and the store's lock, kill and digest checks.

Refusal fields (code, at, and `actual` where the draft says so) come from the interface draft's refusal table and
examples (summarised in docs/architecture/store-and-results-interface.md), not from the product. A faulty capture is made from the
draft's fixture by `Bundle.edit`, which refreshes the seal so that the fault, not the seal, is what gets refused. A
faulty v2 manifest is published by hand under its own R (the draft: "give the modified bytes their own R").
"""

import json
import os
import shutil
from pathlib import Path

import c02_support as c
import pytest
import t45_bundle as t

MAPS = "ziva_maps.json"
TABLE_AT = "ziva_maps.json#/zAttach1/weight_maps/0/"


def put(*path):
    """A change that sets the last element of `path` at the nested keys before it."""
    *keys, value = path

    def change(doc):
        for key in keys[:-1]:
            doc = doc[key]
        doc[keys[-1]] = value
    return change


# name: (file, change or raw replacement, at (a trailing * means "starts with"), actual)
CAPTURE_FAULTS = {
    "index outside the source surface": (MAPS, put("zAttach1", "weight_maps", "0", "indices", 0, 3), TABLE_AT + "indices/0", 3),
    "weight above one": (MAPS, put("zAttach1", "weight_maps", "0", "values", 0, 1.5), TABLE_AT + "values/0", 1.5),
    "unequal lengths": (MAPS, put("zAttach1", "weight_maps", "0", "values", [0.5]), TABLE_AT + "values", None),
    "duplicate index": (MAPS, put("zAttach1", "weight_maps", "0", "indices", [2, 2]), TABLE_AT + "indices*", None),
    "NaN": (MAPS, (b'"default":1.0', b'"default":NaN'), MAPS + "*", None),
    "duplicate key": (MAPS, (b'"default":1.0', b'"default":1.0,"default":1.0'), MAPS + "*", None),
    "overflowing number": (MAPS, (b'"default":1.0', b'"default":1e400'), MAPS + "*", None),
    "a mesh file outside its folder": ("ziva_meshes.json", put("geos", "zGeoSkin", "file", "../zGeoSkin.obj"),
                                       "ziva_meshes.json#/geos/zGeoSkin/file", None),
}


def refused_without_a_trace(tmp_path, edit, code="invalid"):
    """Import the draft's fixture, then a faulty copy of it into the same store: the second is refused, stdout is empty
    and the store is byte for byte what it was."""
    store = tmp_path / "store"
    t.bundle_import(t.Bundle.minimal(tmp_path / "good"), store)
    before = c.snapshot(store)
    bad = t.Bundle.minimal(tmp_path / "bad")
    edit(bad)
    err = c.error(c.cli("import-bundle", bad.root, "--store", store))
    assert err["code"] == code, err
    assert c.snapshot(store) == before
    return err


@pytest.mark.parametrize("fault", sorted(CAPTURE_FAULTS))
def test_a_faulty_capture_is_refused_at_the_field(tmp_path, fault):
    name, change, at, actual = CAPTURE_FAULTS[fault]
    err = refused_without_a_trace(tmp_path, lambda b: b.edit(name, raw=change) if isinstance(change, tuple) else b.edit(name, change))
    assert err["at"].startswith(at[:-1]) if at.endswith("*") else err["at"] == at, err
    assert actual is None or err["actual"] == actual, err


def test_a_changed_obj_under_its_old_seal_is_a_digest_mismatch_naming_it(tmp_path):
    def swap(b):  # same size, one coordinate changed, the seal left as it was
        b.edit("ziva_meshes/zGeoSkin.obj", raw=(b"v 1 0 0", b"v 2 0 0"), seal=False)
    err = refused_without_a_trace(tmp_path, swap, "digest_mismatch")
    assert "zGeoSkin.obj" in err["at"]


def v2_store(tmp_path):
    b = t.Bundle.minimal(tmp_path / "b")
    store = tmp_path / "store"
    return store, t.bundle_import(b, store)["revision"]


PARAM = {"value": 1, "source": [{"rule": "x"}], "handling": ["copied"]}


def other_surface(m):
    return next(s for s in m["surfaces"] if s["id"] != m["attachments"][0]["source_surface_id"])


# name: (change to the manifest, at, whether `actual`/`expected` must be null)
MANIFEST_FAULTS = {
    "unknown key on an attachment": (lambda m: m["attachments"][0].update(surprise=1), "scene.json#/attachments/0/surprise", True),
    "unknown attachment field": (lambda m: m["attachments"][0]["fields"].update(zz=PARAM), "scene.json#/attachments/0/fields/zz", True),
    "unknown object field": (lambda m: m["objects"][0]["fields"].update(zz=PARAM), "scene.json#/objects/0/fields/zz", True),
    "weight bound to another surface (same vertex count)":
        (lambda m: m["attachments"][0]["source_weights"].update(surface_id=other_surface(m)["id"]),
         "scene.json#/attachments/0/source_weights/surface_id", False),
    "weight bound to another surface's fingerprint":
        (lambda m: m["attachments"][0]["source_weights"].update(reference_sha256=other_surface(m)["reference_sha256"]),
         "scene.json#/attachments/0/source_weights/reference_sha256", False),
    "target surface owned by another object":
        (lambda m: m["attachments"][0].update(target_surface_id=m["attachments"][0]["source_surface_id"]),
         "scene.json#/attachments/0/target_surface_id", False),
}


@pytest.mark.parametrize("fault", sorted(MANIFEST_FAULTS))
def test_a_faulty_manifest_is_refused_at_the_exact_field(tmp_path, fault):
    change, at, bare = MANIFEST_FAULTS[fault]
    store, revision = v2_store(tmp_path)
    err = c.error(t.inspect(store, t.hand_edit(store, revision, change)))
    assert (err["code"], err["at"]) == ("invalid", at)
    assert not bare or (err["actual"], err["expected"]) == (None, None)
    assert t.view(store, revision)["revision"] == revision, "the valid revision still reads"


@pytest.mark.parametrize("field, value", [("nu", 0.6), ("E_mpa", -1.0)])
def test_reading_a_revision_checks_integrity_only_and_the_value_check_waits_for_an_edit(tmp_path, field, value):
    """ADR-56: a published v2 revision is read on integrity; an import-time value check fails only when an edit builds on it."""
    store, revision = v2_store(tmp_path)
    bad = t.hand_edit(store, revision, lambda m: m["materials"][0]["fields"][field].update(value=value))
    v = t.view(store, revision)
    assert t.view(store, bad)["revision"] == bad
    c.ok(t.inspect(store, bad, "--edge", t.edge_id(v, "zAttach1"), "--bundle", tmp_path / "b"))
    patch = tmp_path / "rename.json"
    patch.write_text(json.dumps({"format": "asrp-scene-patch/1", "ops": [
        {"op": "rename", "id": v["objects"][0]["id"], "display_name": "X"}]}), encoding="utf-8")
    err = c.error(c.cli("scene", "edit", bad, "--store", store, "--patch", patch))
    assert (err["code"], err["at"]) == ("invalid", f"scene.json#/materials/0/fields/{field}/value"), err


def tilde_s1(dst: Path) -> Path:
    c.copy_s1(dst)
    shutil.move(dst / "jaw.obj", dst / "lips_v1~2.obj")
    c.replace_once(dst / "scene.json", b'"jaw.obj"', b'"lips_v1~2.obj"', count=2)
    return dst


def test_a_v1_dependency_named_with_a_tilde_and_a_digit_is_accepted(tmp_path):
    src, store = tilde_s1(tmp_path / "src"), tmp_path / "store"
    c.imported(c.import_v1(src, store))
    out = c.imported(c.cli("scene", "migrate-v1", src, "--store", store))
    assert (store / "blobs" / c.sha((src / "lips_v1~2.obj").read_bytes())).read_bytes() == (src / "lips_v1~2.obj").read_bytes()
    assert t.view(store, out["revision"])["counts"]["bone"] == 2


def test_a_v1_reference_that_leaves_the_scene_root_is_refused(tmp_path):
    src = c.copy_s1(tmp_path / "sub" / "src")
    shutil.copy(src / "jaw.obj", tmp_path / "sub" / "jaw.obj")  # the file exists, only the path is the fault
    c.replace_once(src / "scene.json", b'"path": "skull.obj"', b'"path": "../jaw.obj"')
    err = c.error(c.cli("scene", "migrate-v1", src, "--store", tmp_path / "store"))
    assert err["code"] == "invalid" and "jaw.obj" in json.dumps(err), err


def test_a_second_writer_gets_store_busy_while_the_first_holds_the_lock(tmp_path):
    bundle = t.Bundle.minimal(tmp_path / "b")
    store = tmp_path / "store"
    revision = t.bundle_import(bundle, store)["revision"]
    patch = tmp_path / "rename.json"
    first = t.view(store, revision)["objects"][0]["id"]
    patch.write_text(json.dumps({"format": "asrp-scene-patch/1", "ops": [{"op": "rename", "id": first, "display_name": "X"}]}), encoding="utf-8")
    writers = [("import-bundle", bundle.root, "--store", store), ("scene", "import-v1", c.S1, "--store", store),
               ("scene", "migrate-v1", c.S1, "--store", store), ("scene", "edit", revision, "--store", store, "--patch", patch)]
    with t.held_writer(tmp_path, "import-bundle", bundle.root, "--store", store):
        for args in writers:
            err = c.error(c.cli(*args))
            assert err["code"] == "store_busy" and Path(err["at"]) == store / ".writer.lock", (args, err)
        assert t.view(store, revision)["revision"] == revision, "readers take no lock"
        assert os.listdir(store / "scenes") == [revision], "nothing of the held write is visible"


def test_a_killed_writer_leaves_the_store_usable(tmp_path):
    bundle = t.Bundle.minimal(tmp_path / "b")
    store = tmp_path / "store"
    first = t.bundle_import(bundle, store)["revision"]
    with t.held_writer(tmp_path, "import-bundle", bundle.root, "--store", store) as child:
        child.kill()
        child.wait()
    assert (store / ".writer.lock").is_file(), "the lock file stays; only the OS lock goes with the process"
    assert os.listdir(store / "scenes") == [first], "no partial revision is visible"
    second = t.bundle_import(bundle, store)["revision"]  # an unmodified writer, same root, residue still there
    assert second != first
    assert t.view(store, second)["revision"] == second and t.view(store, first)["revision"] == first


@pytest.mark.parametrize("which", ["a surface mesh", "the adopted weights"])
def test_one_changed_byte_in_a_referenced_blob_is_a_digest_mismatch_at_inspect(tmp_path, which):
    store, revision = v2_store(tmp_path)
    m = t.manifest(store, revision)
    digest = (m["surfaces"][0]["mesh"] if which == "a surface mesh" else m["attachments"][0]["source_weights"]["blob"])["sha256"]
    blob = store / "blobs" / digest
    data = blob.read_bytes()
    blob.write_bytes(data[:-1] + bytes([data[-1] ^ 1]))  # same length: only a hash can see it
    err = c.error(t.inspect(store, revision))
    assert err["code"] == "digest_mismatch" and digest in err["at"].replace("\\", "/"), err


def binding_s1(dst: Path, case: str) -> Path:
    """S1 with a landmark skin binding over its sole tissue; `case` breaks one thing (review findings 1 and 3)."""
    c.copy_s1(dst)
    doc = t.load(dst / "scene.json")
    doc["soft_tissues"][0]["source_obj"]["file"] = "mesh_lips.obj"
    rows = sum(line.startswith("v ") for line in (dst / "tissue.obj").read_text(encoding="utf-8").splitlines())
    eye = [int(i == j) for i in range(4) for j in range(4)]
    data = dict(format="asrp-skin/1", mesh="jaw" if case == "wrong_owner" else "lips", units="mm",
                axes=doc["units"]["axes_from_source"], convention="column vectors, row by row", names=["tip"],
                rest_world=[eye], bind_pre=[eye], geom=eye, weights=[[[0, 1.0]] for _ in range(rows)])
    if case == "wrong_sum":
        data["weights"][0][0][1] = 0.25
    if case == "missing_matrix":
        del data["bind_pre"]
    t.save(dst / "binding.json", data)
    doc["landmarks"] = dict(names=["tip"], rest_positions_mm=[[0, 0, 0]],
                            weights=dict(path="binding.json", sha256=c.sha((dst / "binding.json").read_bytes())))
    t.save(dst / "scene.json", doc)
    return dst


def test_a_valid_binding_migrates_and_one_of_another_tissue_is_refused(tmp_path):  # F1
    c.imported(c.cli("scene", "migrate-v1", binding_s1(tmp_path / "ok", "valid"), "--store", tmp_path / "s1"))
    err = c.error(c.cli("scene", "migrate-v1", binding_s1(tmp_path / "bad", "wrong_owner"), "--store", tmp_path / "s2"))
    assert (err["code"], err["at"]) == ("invalid", "binding.json#/mesh")


@pytest.mark.parametrize("case", ["wrong_sum", "missing_matrix"])
def test_an_unusable_skin_binding_is_refused_at_a_binding_field(tmp_path, case):  # F3
    err = c.error(c.cli("scene", "migrate-v1", binding_s1(tmp_path / case, case), "--store", tmp_path / "s"))
    assert err["code"] == "invalid" and err["at"].startswith("binding.json#/"), err


def two_edges(tmp_path):
    b = t.Bundle.minimal(tmp_path / "b")
    b.geo("otherGeo", "cloth", "otherCloth", z=2)
    b.attach("zAttach2", "otherGeo", "zGeoBone", {"default": 0.0, "indices": [0, 2], "values": [0.25, 1.0]})
    store = tmp_path / "store"
    revision = t.bundle_import(b.write(), store)["revision"]
    return b, store, revision, t.edge_id(t.view(store, revision), "zAttach1")


def swap(m):  # two edges trade source keys, still one-to-one
    ids = m["source_to_id"]
    ids["attachment/zAttach1"], ids["attachment/zAttach2"] = ids["attachment/zAttach2"], ids["attachment/zAttach1"]


def test_source_keys_that_disagree_with_the_edges_own_source_are_refused(tmp_path):  # F4
    b, store, revision, eid = two_edges(tmp_path)
    err = c.error(t.inspect(store, t.hand_edit(store, revision, swap), "--edge", eid, "--bundle", b.root))
    assert err["code"] == "invalid" and err["at"] in ("scene.json#/source_to_id/attachment~1zAttach1",
                                                      "scene.json#/source_to_id/attachment~1zAttach2"), err


def test_a_weights_blob_of_another_surface_is_refused(tmp_path):  # F5: same vertex count, other coordinates
    b, store, revision, eid = two_edges(tmp_path)
    one_two = t.hand_edit(store, revision, lambda m: m["attachments"][0]["source_weights"].update(
        blob=m["attachments"][1]["source_weights"]["blob"]))
    err = c.error(t.inspect(store, one_two, "--edge", eid, "--bundle", b.root))
    assert (err["code"], err["at"]) == ("invalid", "scene.json#/attachments/0/source_weights/blob")


@pytest.mark.parametrize("case", ["sliding", "layers"])
def test_a_blocking_value_without_its_handling_reason_is_refused(tmp_path, case):  # F6
    b = t.Bundle.minimal(tmp_path / "b")
    if case == "sliding":
        b.edit("ziva_attributes.json", lambda a: a["zAttach1"]["attributes"].update(attachmentMode__label="sliding"))
    else:
        b.stack_material("zMat2", after="zMat")
        b.write()
    store = tmp_path / "store"
    revision = t.bundle_import(b, store)["revision"]

    def drop(m):
        code = "unsupported_sliding" if case == "sliding" else "unsupported_material_layers"
        for row in (m["attachments"][0]["handling"], m["attachments"][0]["fields"]["mode"]["handling"]) if case == "sliding" else (
                next(o for o in m["objects"] if o["display_name"] == "zCloth1")["handling"],):
            row.remove(code)
    err = c.error(t.inspect(store, t.hand_edit(store, revision, drop)))
    assert err["code"] == "invalid" and err["at"].startswith("scene.json#/") and "handling" in err["at"], err


def refused_unchanged(store, *args, code, at):
    before = c.snapshot(store)
    err = c.error(c.cli(*args))
    assert (err["code"], err["at"]) == (code, at), err
    assert c.snapshot(store) == before, "no new revision, no history event"


def test_run_refuses_a_v2_revision(tmp_path):
    store, revision = v2_store(tmp_path)
    refused_unchanged(store, "run", revision, c.S1 / "trajectory.json", "--store", store, "--runs-dir", tmp_path / "runs",
                      code="unsupported_format", at="scene.json#/format_version")


def test_a_numeric_edit_of_a_v2_revision_is_refused(tmp_path):
    store, revision = v2_store(tmp_path)
    patch = tmp_path / "patch.json"
    patch.write_text(json.dumps({"format": "asrp-scene-patch/1", "ops": [
        {"op": "set_material", "id": t.view(store, revision)["objects"][0]["id"], "field": "E_mpa", "value": 0.03}]}),
        encoding="utf-8")
    refused_unchanged(store, "scene", "edit", revision, "--store", store, "--patch", patch,
                      code="invalid", at="patch.ops[0].op")


def test_an_edge_query_on_a_v1_revision_is_refused(tmp_path):
    store = tmp_path / "store"
    revision = c.imported(c.import_v1(c.S1, store))["revision"]
    bundle = t.Bundle.minimal(tmp_path / "b")
    refused_unchanged(store, "scene", "inspect", revision, "--store", store, "--edge", "any", "--bundle", bundle.root,
                      code="unsupported_format", at="scene.json#/format")


def test_a_store_inside_its_source_is_refused_by_both_importers(tmp_path):
    bundle, src = t.Bundle.minimal(tmp_path / "b"), c.copy_s1(tmp_path / "s1")
    for args, store in [(("import-bundle", bundle.root), bundle.root / "store"),
                        (("scene", "migrate-v1", src), src / "store")]:
        err = c.error(c.cli(*args, "--store", store))
        assert (err["code"], err["at"]) == ("invalid", "--store"), err
        assert not (store / "scenes").exists(), "nothing is published"
