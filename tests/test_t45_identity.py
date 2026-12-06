"""T-45 acceptance 3: the source-to-ID table, rename, independent identity, and the lips-style migration of a v1 scene.

The migration is checked on tests/fixtures/s1 (a synthetic v1 scene) against its own scene.json read with `json`;
`t45_bundle.check_migration` does the comparison and the heavy test (tests/test_t45_real.py) reuses it on the lab's
two lips folders. Expected IDs-by-key come from the interface draft, section 3.
"""

import json
from pathlib import Path

import c02_support as c
import pytest
import t45_bundle as t

MINIMAL_KEYS = {"object/zGeoSkin", "object/zGeoBone", "surface/zGeoSkin", "surface/zGeoBone", "material/zMat",
                "attachment/zAttach1"}
S1_KEYS = {f"{kind}/{group}/{name}" for kind in ("object", "surface") for group, name in
           (("soft_tissues", "tissue"), ("bones", "skull"), ("bones", "jaw"))} | {
    "material/soft_tissues/tissue", "attachment/attachments/tissue_on_jaw", "attachment/attachments/tissue_on_skull",
    "driver/drivers/jaw_hinge"}
S1_TISSUE_REFERENCE = "b2a2dfd932a121cd1f3c0a3a4c65e2ae16dfe9f97e63db58b0f8b5b2ab96e680"  # as in test_c02_scene_view


def entity_ids(m: dict) -> list[str]:
    return [row["id"] for table in ("objects", "surfaces", "materials", "attachments", "fibers", "drivers") for row in m[table]]


def test_the_source_to_id_table_is_saved_with_the_scene(tmp_path):
    b = t.Bundle.minimal(tmp_path / "b")
    store = tmp_path / "store"
    m = t.manifest(store, t.bundle_import(b, store)["revision"])
    ids = m["source_to_id"]
    assert set(ids) == MINIMAL_KEYS
    assert all(c.is_uuid4(i) for i in ids.values())
    assert sorted(ids.values()) == sorted(entity_ids(m)), "one ID per source key, one source key per entity"
    assert len(set(entity_ids(m))) == len(entity_ids(m)) == 6, "unique across kinds"


def test_a_rename_keeps_every_id_and_changes_r(tmp_path):
    b = t.Bundle.minimal(tmp_path / "b")
    store = tmp_path / "store"
    revision = t.bundle_import(b, store)["revision"]
    before = t.manifest(store, revision)
    skin = next(o["id"] for o in before["objects"] if o["display_name"] == "zCloth1")
    patch = tmp_path / "rename.json"
    patch.write_text(json.dumps({"format": "asrp-scene-patch/1",
                                 "ops": [{"op": "rename", "id": skin, "display_name": "Skin"}]}), encoding="utf-8")
    out = c.ok(c.cli("scene", "edit", revision, "--store", store, "--patch", patch))
    assert set(out) == {"event_id", "parent_revision", "revision", "store_id", "warnings"}
    assert out["parent_revision"] == revision and out["revision"] != revision
    after = t.manifest(store, out["revision"])
    assert after["source_to_id"] == before["source_to_id"] and entity_ids(after) == entity_ids(before)
    assert [o["display_name"] for o in after["objects"]] == ["zBone1", "Skin"]
    assert [o["display_name"] for o in before["objects"]] == ["zBone1", "zCloth1"]
    assert {o["id"]: o["display_name"] for o in t.view(store, out["revision"])["objects"]}[skin] == "Skin"
    assert t.view(store, revision)["revision"] == revision, "the earlier revision stays readable"


def test_independent_imports_of_identical_bytes_get_different_ids(tmp_path):
    b = t.Bundle.minimal(tmp_path / "b")
    store = tmp_path / "store"
    first, second = (t.bundle_import(b, store)["revision"] for _ in range(2))
    m1, m2 = t.manifest(store, first), t.manifest(store, second)
    assert first != second
    assert not set(entity_ids(m1)) & set(entity_ids(m2)) and set(m1["source_to_id"]) == set(m2["source_to_id"])
    assert [s["mesh"] for s in m1["surfaces"]] == [s["mesh"] for s in m2["surfaces"]], "the geometry blobs are shared"


def test_two_geos_of_identical_shape_under_different_names_keep_two_identities(tmp_path):
    b = t.Bundle(tmp_path / "b", plug="Geo")
    b.geo("zGeoA", "cloth", "zClothA", mat="zMatA")
    b.geo("zGeoB", "cloth", "zClothB", mat="zMatB", like="zGeoA")
    b.geo("zGeoBone", "bone", "zBone1", z=1)
    b.attach("zAttach1", "zGeoA", "zGeoBone")
    store = tmp_path / "store"
    revision = t.bundle_import(b.write(), store)["revision"]
    v, ids = t.view(store, revision), t.manifest(store, revision)["source_to_id"]
    assert v["counts"]["skin"] == 2 and len(v["objects"]) == 3
    a, other = (next(s for s in v["surfaces"] if s["id"] == ids[f"surface/{g}"]) for g in ("zGeoA", "zGeoB"))
    assert a["id"] != other["id"] and a["object_id"] != other["object_id"]
    assert a["reference_sha256"] == other["reference_sha256"] == t.reference_sha256(*b.shapes["zGeoA"])


def reordered_s1(dst):
    """S1 with the jaw attachment's pairs reversed and the skull attachment a spring with partial, unordered pairs."""
    c.copy_s1(dst)
    scene = t.load(dst / "scene.json")
    jaw, skull = scene["attachments"]
    jaw["weights"].reverse()
    skull.update(kind="spring", stiffness={"value": 2.5, "source": "ours"}, weights=[[57, 1.0], [49, 0.5], [50, 0.0], [53, 0.25]])
    (dst / "scene.json").write_text(json.dumps(scene, indent=2), encoding="utf-8")
    return dst


@pytest.mark.parametrize("variant", ["s1", "reordered"])
def test_a_v1_scene_migrates_with_its_order_tet_and_attachments(tmp_path, variant):
    folder = c.S1 if variant == "s1" else reordered_s1(tmp_path / "src")
    store = tmp_path / "store"
    out = c.imported(c.cli("scene", "migrate-v1", folder, "--store", store))
    m = t.manifest(store, out["revision"])
    assert (m["format_version"], m["origin"]["kind"]) == ("asrp-scene/2", "scene_v1")
    assert set(m["source_to_id"]) == S1_KEYS and sorted(m["source_to_id"].values()) == sorted(entity_ids(m))
    t.check_migration(folder, store, out["revision"])
    tet = m["objects"][0]["preferred_tet"]["blob"]["sha256"]
    assert (store / "blobs" / tet).read_bytes() == (folder / "tissue_tet.json").read_bytes(), "the original tet bytes"
    tissue = next(s for s in t.view(store, out["revision"])["surfaces"] if s["id"] == m["source_to_id"]["surface/soft_tissues/tissue"])
    assert tissue["reference_sha256"] == S1_TISSUE_REFERENCE, "v1 geometry is already mm, Z up: nothing is converted"
    if variant == "s1":  # the v1 archive command keeps its contract next to the migration
        assert c.imported(c.cli("scene", "import-v1", folder, "--store", store))["revision"] == c.S1_REVISION
    else:
        assert [a["fields"]["kind"]["value"] for a in m["attachments"]] == ["hard", "spring"]


@pytest.mark.parametrize("command", ["import-bundle", "migrate-v1"])
def test_both_importers_record_their_source_directory_in_the_history_event(tmp_path, command):
    source = t.Bundle.minimal(tmp_path / "b").root if command == "import-bundle" else c.copy_s1(tmp_path / "s1")
    store = tmp_path / "store"
    args = ("import-bundle",) if command == "import-bundle" else ("scene", "migrate-v1")
    out = c.imported(c.cli(*args, source, "--store", store))
    assert c.events(store)[out["event_id"]]["source_hint"] == str(Path(source).resolve())


def test_driver_source_keys_are_checked_like_the_other_tables(tmp_path):
    src, store = c.copy_s1(tmp_path / "src"), tmp_path / "store"
    scene = t.load(src / "scene.json")
    scene["drivers"].append({"name": "second", "hinge": None})
    (src / "scene.json").write_text(json.dumps(scene, indent=2), encoding="utf-8")
    revision = c.imported(c.cli("scene", "migrate-v1", src, "--store", store))["revision"]

    def swap(m):
        ids = m["source_to_id"]
        ids["driver/drivers/jaw_hinge"], ids["driver/drivers/second"] = ids["driver/drivers/second"], ids["driver/drivers/jaw_hinge"]
    err = c.error(t.inspect(store, t.hand_edit(store, revision, swap)))
    assert err["code"] == "invalid" and err["at"] in ("scene.json#/source_to_id/driver~1drivers~1jaw_hinge",
                                                      "scene.json#/source_to_id/driver~1drivers~1second"), err


EXAMPLES = Path(__file__).resolve().parents[1] / "docs" / "architecture" / "examples" / "t45"


def blob_digests(node):
    """Every `blob` or `mesh` descriptor's sha256 anywhere in a JSON value."""
    if isinstance(node, dict):
        for key, value in node.items():
            if key in ("blob", "mesh") and isinstance(value, dict):
                yield value["sha256"]
            else:
                yield from blob_digests(value)
    elif isinstance(node, list):
        for value in node:
            yield from blob_digests(value)


def test_the_caller_facing_examples_are_valid_and_agree():
    from asrp_core import scene_v2
    from asrp_core.revision_store import canonical
    scene = json.loads((EXAMPLES / "scene-v2.json").read_text(encoding="utf-8"))
    scene_v2.validate(scene)  # raises on a manifest the code would refuse
    edge = json.loads((EXAMPLES / "edge-provenance.json").read_text(encoding="utf-8"))
    cited = set(blob_digests(edge["edge"]))
    assert cited and cited <= set(blob_digests(scene)), "the edge cites only blobs the manifest references"
    assert edge["revision"] == c.sha(canonical(scene)), "R is the sha256 of the canonical manifest bytes"
    shown = json.loads((EXAMPLES / "scene-view-2.json").read_text(encoding="utf-8"))  # absent before the fix
    assert (shown["revision"], shown["store_id"]) == (edge["revision"], edge["store_id"])
    for table in ("objects", "surfaces", "attachments", "materials"):
        assert {r["id"] for r in shown[table]} <= {r["id"] for r in scene[table]}, table
    assert shown["materials"] == [{"id": r["id"], "model": r["fields"]["model"]["value"]} for r in scene["materials"]]
    roles = [o["role"] for o in scene["objects"]]
    assert shown["counts"] == {**{role: roles.count(role) for role in ("anchor", "bone", "skin", "tissue")},
                               "attachments": len(scene["attachments"]), "fibers": len(scene["fibers"]),
                               "gradient_attachments": sum(a["gradient"] for a in scene["attachments"]),
                               "reference_only": roles.count("reference_only")}
