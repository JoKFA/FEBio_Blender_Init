"""T-45 acceptance 3: the source-to-ID table, rename, independent identity and the recorded source directory.

Expected IDs-by-key come from the interface draft, section 3.

T-55 (ADR-63): the v1 scene is gone, so the two cases whose subject was the migration of a v1 scene (S1 and its
reordered variant) are deleted, and with them S1_KEYS and S1_TISSUE_REFERENCE. The history-event case keeps
`import-bundle` only; the driver source-key case now runs on a v2 revision made by tests/t47_session.make_v2.
"""

import json
from pathlib import Path

import c02_support as c
import t45_bundle as t
import t47_session as ts

MINIMAL_KEYS = {"object/zGeoSkin", "object/zGeoBone", "surface/zGeoSkin", "surface/zGeoBone", "material/zMat",
                "attachment/zAttach1"}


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


def test_the_importer_records_its_source_directory_in_the_history_event(tmp_path):
    source = t.Bundle.minimal(tmp_path / "b").root
    store = tmp_path / "store"
    out = c.imported(c.cli("import-bundle", source, "--store", store))
    assert c.events(store)[out["event_id"]]["source_hint"] == str(Path(source).resolve())


def test_driver_source_keys_are_checked_like_the_other_tables(tmp_path):
    store = tmp_path / "store"
    revision = ts.make_v2(tmp_path / "cube", store)["revision"]  # drivers `head`, `plate_drive`, `corner_drive`

    def swap(m):
        ids = m["source_to_id"]
        ids["driver/drivers/head"], ids["driver/drivers/plate_drive"] = ids["driver/drivers/plate_drive"], ids["driver/drivers/head"]
    err = c.error(t.inspect(store, t.hand_edit(store, revision, swap)))
    assert err["code"] == "invalid" and err["at"] in ("scene.json#/source_to_id/driver~1drivers~1head",
                                                      "scene.json#/source_to_id/driver~1drivers~1plate_drive"), err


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
