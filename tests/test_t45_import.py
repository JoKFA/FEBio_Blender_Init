"""T-45 acceptance 1 and 2: `asrp import-bundle` and `asrp scene inspect` (summary and edge query) on synthetic captures.

Expected values come from the interface draft (the implementer's draft with the coordinator's rulings, summarised in docs/architecture/store-and-results-interface.md), from the
bundle these tests write (tests/t45_bundle.py, whose fixture is pinned to the draft's own digests), or from the raw
files read directly. Never from the product's output. Everything goes through the real command line.
"""

import shutil
import uuid

import c02_support as c
import pytest
import t45_bundle as t

V = 40
NT = len(t.closed_box()[0])  # a tissue is a closed solid since T-57 (it is meshed on import): its own vertex count
# (edge, source geo, target geo, raw slot-0 table): one gradient reordered, one gradient with default 0, one plain
# 0/1, one empty table, one fully listed, one with no slot 0.
EDGES = [
    ("zAttachGradA", "zGeoS1", "zGeoB1", {"default": 1.0, "indices": [5, 3], "values": [0.25, 0.0]}),
    ("zAttachGradB", "zGeoS2", "zGeoT1", {"default": 0.0, "indices": [1, 0], "values": [0.5, 1.0]}),
    ("zAttachPlain", "zGeoT1", "zGeoB1", {"default": 0.0, "indices": [0, 1, 2], "values": [1.0, 1.0, 1.0]}),
    ("zAttachEmpty", "zGeoT2", "zGeoT1", {"default": 1.0, "indices": [], "values": [], "implicit_default": True}),
    ("zAttachFull", "zGeoT3", "zGeoB2", {"default": 0.0, "indices": list(range(NT)), "values": [1.0] * NT}),
    ("zAttachNone", "zGeoS1", "zGeoB4", None),
]
FIBERS = [("zFiber1", "zTissue1"), ("zFiber2", "zTissue1"), ("zFiber3", "zTissue2"), ("zFiber4", "zTissue3")]
ROLE = {"tissue": "tissue", "cloth": "skin", "bone": "bone"}


def rich_bundle(root) -> t.Bundle:
    """3 tissues, 2 skins, 4 bones, one bodyless geo, 4 fibres, 6 attachments of which 2 are gradients."""
    b = t.Bundle(root, plug="Geo", verts=V)
    z = 0
    for mode, prefix, body, n in [("tissue", "zGeoT", "zTissue", 3), ("cloth", "zGeoS", "zCloth", 2), ("bone", "zGeoB", "zBone", 4)]:
        for k in range(1, n + 1):
            z += 1
            b.geo(f"{prefix}{k}", mode, f"{body}{k}", z=z)
    b.geo("zGeoRef", "tissue", None, z=99)
    for name, body in FIBERS:
        b.fiber(name, body)
    for name, source, target, table in EDGES:
        b.attach(name, source, target, table)
    return b.write()


@pytest.fixture(scope="module")
def rich(tmp_path_factory):
    root = tmp_path_factory.mktemp("rich")
    b = rich_bundle(root / "bundle")
    store = root / "store"
    return b, store, t.bundle_import(b, store)["revision"]


def lists(node):
    """Every list anywhere in a JSON value."""
    if isinstance(node, list):
        yield node
        children = node
    else:
        children = node.values() if isinstance(node, dict) else ()
    for child in children:
        yield from lists(child)


def test_the_helper_writes_the_drafts_fixture_and_the_draft_adoption_rules(tmp_path):
    """Guard on the tests' own helper: it passes on any product, and fails when the writer drifts from the draft."""
    b = t.Bundle.minimal(tmp_path / "b")
    assert t.origin_digest(b.root) == t.MINIMAL_ORIGIN
    assert {g: t.reference_sha256(*b.shapes[g]) for g in b.shapes} == t.MINIMAL_REFERENCE
    got = t.adopt(t.MAP, 3)
    assert (got["dense"], got["participants"], got["gradient"]) == ([1.0, 0.0, 0.5], [[0, 1.0], [2, 0.5]], True)
    assert (got["listed"], got["defaulted"], got["positive"], got["handling"]) == (2, 1, 2, ["filled_default"])
    empty = t.adopt({"default": 0.5, "indices": [], "values": []}, 3)  # unlisted vertices take the default (exporter)
    assert (empty["status"], empty["handling"], empty["dense"], empty["listed"], empty["defaulted"]) == (
        "empty_sparse", ["filled_default", "empty_sparse"], [0.5, 0.5, 0.5], 0, 3)
    assert (empty["positive"], empty["gradient"], empty["participants"]) == (3, True, [[0, 0.5], [1, 0.5], [2, 0.5]])
    assert t.adopt({"default": 0.0, "indices": [], "values": []}, 3)["positive"] == 0
    b.edit("ziva_maps.json", raw=(b'"indices":[2,1]', b'"indices":[2,0]'))
    assert t.origin_digest(b.root) != t.MINIMAL_ORIGIN


def test_a_capture_imports_and_inspects_with_exact_counts(rich):
    b, store, revision = rich
    proc = t.inspect(store, revision)
    v = c.ok(proc)
    assert set(v) == {"format", "source_format", "store_id", "revision", "coordinates", "counts", "objects", "surfaces",
                      "attachments", "fibers", "drivers", "materials", "warnings"}
    assert (v["format"], v["source_format"], v["revision"]) == ("asrp-scene-view/2", "asrp-scene/2", revision)
    assert v["coordinates"] == {"length_unit": "mm", "space": "world", "up": "Z", "vertex_order": "source_rows_0_based"}
    assert v["counts"] == {"anchor": 0, "attachments": 6, "bone": 4, "fibers": 4, "gradient_attachments": 2,
                           "reference_only": 1, "skin": 2, "tissue": 3}
    assert (len(v["objects"]), len(v["surfaces"]), len(v["fibers"]), v["drivers"], v["warnings"]) == (10, 10, 4, [], [])
    ids = t.manifest(store, revision)["source_to_id"]
    assert [o["id"] for o in v["objects"]] == [ids[f"object/{g}"] for g in sorted(b.geos)], "ordered by source key"
    objects, surfaces = {o["id"]: o for o in v["objects"]}, {s["id"]: s for s in v["surfaces"]}
    for g, row in b.geos.items():
        o, s = objects[ids[f"object/{g}"]], surfaces[ids[f"surface/{g}"]]
        assert o["role"] == (ROLE[b.attrs[g]["attributes"]["mode__label"]] if row["body"] else "reference_only")
        assert (o["surface_id"], s["object_id"], s["vertex_count"], s["face_count"]) == (s["id"], o["id"], len(b.shapes[g][0]), len(b.shapes[g][1]))
        assert s["reference_sha256"] == t.reference_sha256(*b.shapes[g]), "coordinates are mm, Z up, scaled by 0.962"
        assert row["body"] is None or o["display_name"] == row["body"]
    models = {mid: b.attrs[o["display_name"]]["attributes"]["material__label"] for o in v["objects"] for mid in o["material_ids"]}
    assert len(models) == 5 and set(models.values()) == {"StVK", "BaraffWitkinZiva"}, "the raw material__label of each body"
    assert v["materials"] == [{"id": m["id"], "model": models[m["id"]]} for m in t.manifest(store, revision)["materials"]]
    ref = objects[ids["object/zGeoRef"]]
    assert "missing_body" in ref["handling"] and ref["surface_id"] == ids["surface/zGeoRef"]
    owner = {row["body"]: ids[f"object/{g}"] for g, row in b.geos.items()}
    assert sorted((f["display_name"], f["object_id"]) for f in v["fibers"]) == sorted((n, owner[body]) for n, body in FIBERS)
    assert all({"source_only", "missing_fiber_direction"} <= set(f["handling"]) for f in v["fibers"])
    want = {name: t.adopt(table, len(b.shapes[source][0]))["gradient"] for name, source, _, table in EDGES}
    assert {a["display_name"]: a["gradient"] for a in v["attachments"]} == want and sum(want.values()) == 2
    for a, (name, source, target, _) in zip(sorted(v["attachments"], key=lambda a: a["display_name"]), sorted(EDGES)):
        assert (a["display_name"], a["source_surface_id"], a["target_object_id"], a["target_surface_id"]) == (
            name, ids[f"surface/{source}"], ids[f"object/{target}"], ids[f"surface/{target}"])
    assert not any(x.startswith("unsupported") for h in t.handling_lists(v) for x in h), "a plain capture blocks nothing"
    assert "vertices_mm" not in proc.stdout and max(len(x) for x in lists(v)) < V, "no per-vertex array in the summary"


def test_adopted_weights_and_every_handling_follow_the_drafts_rules(rich):
    b, store, revision = rich
    m = t.manifest(store, revision)
    assert t.assert_fixed_handling(m) > 40 and t.assert_fixed_handling(c.ok(t.inspect(store, revision))) > 20
    by = {a["display_name"]: a for a in m["attachments"]}
    for name, source, _, table in EDGES:
        want, sw = t.adopt(table, len(b.shapes[source][0])), by[name]["source_weights"]
        assert (sw["status"], sw["handling"]) == (want["status"], want["handling"]), name
        assert (sw["listed_count"], sw["defaulted_count"], sw["positive_count"]) == (
            want["listed"], want["defaulted"], want["positive"]), name
        assert sw["default"] == (table["default"] if table else None), "an empty table keeps its raw default"
        if want["dense"] is None:
            assert sw["blob"] is None, name
        else:
            assert (sw["status"] == "empty_sparse") == (name == "zAttachEmpty"), name
            data = (store / "blobs" / sw["blob"]["sha256"]).read_bytes()
            assert (c.sha(data), len(data)) == (sw["blob"]["sha256"], sw["blob"]["bytes"])
            assert t.load(store / "blobs" / sw["blob"]["sha256"]) == {"weights": want["dense"], "legacy_order": None,
                                                                       "reference_sha256": sw["reference_sha256"]}
        for other in ("target_weights", "envelope_weights"):
            assert (by[name][other]["status"], by[name][other]["blob"]) == ("not_exported", None)


@pytest.mark.parametrize("name", ["zAttachGradA", "zAttachEmpty", "zAttachNone", "zAttachFull"])
def test_the_edge_query_traces_raw_and_adopted_values(rich, name):
    b, store, revision = rich
    v = t.view(store, revision)
    got = t.edge_query(store, revision, t.edge_id(v, name), b)
    source = next(e[1] for e in EDGES if e[0] == name)
    table, want = b.table(name), t.adopt(b.table(name), len(b.shapes[source][0]))
    assert set(got) == {"adopted", "edge", "format", "raw", "revision", "store_id"}
    assert (got["format"], got["revision"], got["store_id"]) == ("asrp-edge-provenance/1", revision, v["store_id"])
    assert (got["edge"]["id"], got["edge"]["display_name"]) == (t.edge_id(v, name), name)
    assert got["raw"]["attributes"] == b.attrs[name]["attributes"]
    assert got["raw"]["connections_in"] == b.maps[name]["connections"]["in"]
    assert got["raw"]["source_weights"] == table, "the raw array is the bundle's own, not a copy of the adoption"
    assert (got["raw"]["target_weights"], got["raw"]["envelope_weights"], got["raw"]["map_error"]) == (None, None, None)
    assert got["adopted"] == {"source_weights": want["dense"], "target_weights": None, "envelope_weights": None,
                              "participants": want["participants"]}
    assert t.assert_fixed_handling(got["edge"]) > 0


def test_a_bundle_that_moved_still_answers_and_the_old_path_does_not(tmp_path):
    b = t.Bundle.minimal(tmp_path / "old" / "static")
    store = tmp_path / "store"
    revision = t.bundle_import(b, store)["revision"]
    eid = t.edge_id(t.view(store, revision), "zAttach1")
    before = t.edge_query(store, revision, eid, b)
    assert before["raw"]["source_weights"] == t.MAP and before["adopted"]["source_weights"] == [1.0, 0.0, 0.5]
    assert before["adopted"]["participants"] == [[0, 1.0], [2, 0.5]]
    (tmp_path / "new").mkdir()
    shutil.move(b.root, tmp_path / "new" / "renamed")
    assert t.edge_query(store, revision, eid, tmp_path / "new" / "renamed") == before
    assert c.error(t.inspect(store, revision, "--edge", eid, "--bundle", b.root))["code"] == "missing"


@pytest.mark.parametrize("resealed", [True, False])
def test_a_same_name_bundle_with_another_digest_is_refused(tmp_path, resealed):
    b = t.Bundle.minimal(tmp_path / "a" / "static")
    store = tmp_path / "store"
    revision = t.bundle_import(b, store)["revision"]
    assert t.manifest(store, revision)["origin"] == {"kind": "ziva_static", "sha256": t.MINIMAL_ORIGIN}
    eid = t.edge_id(t.view(store, revision), "zAttach1")
    other = t.Bundle.minimal(tmp_path / "b" / "static")  # same directory name, one weight changed
    other.edit("ziva_maps.json", raw=(b'"values":[0.5,0.0]', b'"values":[0.5,0.25]'), seal=resealed)
    err = c.error(t.inspect(store, revision, "--edge", eid, "--bundle", other.root))
    assert err["code"] == "digest_mismatch"
    if resealed:  # a valid capture of another digest: the origin digest and the candidate's, at the seal
        assert (err["at"], err["expected"], err["actual"]) == ("seal.json#/files", t.MINIMAL_ORIGIN, t.origin_digest(other.root))
    else:  # the candidate fails its own seal: the file is named
        assert "ziva_maps.json" in err["at"]


def test_an_unknown_edge_is_missing_and_half_a_query_is_a_usage_error(tmp_path):
    b = t.Bundle.minimal(tmp_path / "b")
    store = tmp_path / "store"
    revision = t.bundle_import(b, store)["revision"]
    ghost = str(uuid.uuid4())
    err = c.error(t.inspect(store, revision, "--edge", ghost, "--bundle", b.root))
    assert (err["code"], err["at"], err["actual"]) == ("missing", "scene.json#/attachments", ghost)
    for half in (("--edge", ghost), ("--bundle", b.root)):
        err = c.error(t.inspect(store, revision, *half), 2)
        assert (err["code"], err["at"]) == ("usage", None)


UNSUPPORTED = {
    "sliding": ({"attachmentMode__label": "sliding"}, "mode", "unsupported_sliding"),
    "vertexID": ({"correspondence__label": "vertexID"}, "correspondence", "unsupported_vertex_id"),
    "no_offset": ({"maintainOffset": False}, "maintain_offset", "unsupported_no_offset"),
}


@pytest.mark.parametrize("case", sorted(UNSUPPORTED))
def test_a_recognised_but_unsupported_value_imports_and_names_its_reason(tmp_path, case):
    attributes, parameter, code = UNSUPPORTED[case]
    b = t.Bundle.minimal(tmp_path / "b").edit("ziva_attributes.json", lambda a: a["zAttach1"]["attributes"].update(attributes))
    store = tmp_path / "store"
    revision = t.bundle_import(b, store)["revision"]
    v = t.view(store, revision)
    assert code in v["attachments"][0]["handling"] and v["counts"]["attachments"] == 1
    edge = t.edge_query(store, revision, v["attachments"][0]["id"], b)["edge"]
    assert code in edge["handling"] and code in edge["fields"][parameter]["handling"]
    assert t.assert_fixed_handling(edge) > 0


def test_two_material_layers_import_and_are_flagged(tmp_path):
    b = t.Bundle.minimal(tmp_path / "b")
    b.stack_material("zMat2", after="zMat")
    store = tmp_path / "store"
    revision = t.bundle_import(b.write(), store)["revision"]
    ids = t.manifest(store, revision)["source_to_id"]
    skin = next(o for o in t.view(store, revision)["objects"] if o["display_name"] == "zCloth1")
    assert skin["material_ids"] == [ids["material/zMat"], ids["material/zMat2"]], "upstream order"
    assert "unsupported_material_layers" in skin["handling"]


def test_converted_units_are_exact_and_stay_with_their_own_object(tmp_path):
    """Raw mantissa, exponent and unit give the adopted value (draft section 4): K = m*10^e/1e9 N/mm3, E = m*10^e/1e6 MPa,
    density = d/1e12 t/mm3. Two bodies carry different values, so a wrong divisor or a swapped owner fails."""
    b = t.Bundle(tmp_path / "b", plug="Geo")
    for geo, body, mat, young, density in (("zGeoA", "zClothA", "zMatA", (12.0, 3, 0.4), 1060.0),
                                           ("zGeoB", "zClothB", "zMatB", (5.5, 4, 0.3), 2000.0)):
        b.geo(geo, "cloth", body, z=len(b.geos), mat=mat)
        b.attrs[mat]["attributes"].update(youngsModulus=young[0], youngsModulusExp=young[1], poissonsRatio=young[2],
                                          massDensity=density)
    b.geo("zGeoBone", "bone", "zBone1", z=5)
    b.attach("zAttachA", "zGeoA", "zGeoBone", stiffness=2.5, stiffnessExp=7)
    b.attach("zAttachB", "zGeoB", "zGeoBone", stiffness=4.0, stiffnessExp=9)
    store = tmp_path / "store"
    m = t.manifest(store, t.bundle_import(b.write(), store)["revision"])
    material = {x["id"]: x["fields"] for x in m["materials"]}
    for body, e, nu, rho in (("zClothA", 12.0 * 1e3 / 1e6, 0.4, 1060.0 / 1e12), ("zClothB", 5.5 * 1e4 / 1e6, 0.3, 2000.0 / 1e12)):
        (mid,) = next(o for o in m["objects"] if o["display_name"] == body)["material_ids"]
        got = material[mid]
        assert (got["E_mpa"]["value"], got["nu"]["value"], got["density_t_per_mm3"]["value"]) == pytest.approx((e, nu, rho), rel=1e-9)
    k = {a["display_name"]: a["fields"]["K_n_per_mm3"]["value"] for a in m["attachments"]}
    assert k == pytest.approx({"zAttachA": 2.5e7 / 1e9, "zAttachB": 4.0e9 / 1e9}, rel=1e-9)


def test_the_capture_must_say_its_length_unit_is_cm(tmp_path):
    """ADR-31's 0.962 mm per scene unit is defined for centimetres only; any other or missing unit is refused."""
    for unit, code, actual in [("m", "unsupported_format", "m"), (None, "invalid", None)]:
        b = t.Bundle.minimal(tmp_path / f"b_{unit}")
        b.edit("session_report.json", lambda r, unit=unit: r.pop("linear_unit") if unit is None else r.update(linear_unit=unit))
        store = tmp_path / f"store_{unit}"
        err = c.error(c.cli("import-bundle", b.root, "--store", store))
        assert (err["code"], err["at"], err["actual"]) == (code, "session_report.json#/linear_unit", actual), err
        assert code == "invalid" or err["expected"] == "cm", err
        assert not (store / "scenes").exists() or not list((store / "scenes").iterdir()), "nothing is published"


def test_a_sliding_attachment_hides_its_unsupported_reason_behind_other_entries(tmp_path):
    """Guard on the capture test's assertion: it must see `unsupported_sliding`, which `h[0]` never could."""
    b = t.Bundle.minimal(tmp_path / "b")
    b.edit("ziva_attributes.json", lambda a: a["zAttach1"]["attributes"].update(attachmentMode__label="sliding"))
    store = tmp_path / "store"
    v = t.view(store, t.bundle_import(b, store)["revision"])
    assert any(x.startswith("unsupported") for h in t.handling_lists(v) for x in h)
    assert not any(h[0].startswith("unsupported") for h in t.handling_lists(v)), "the old assertion could not see it"


@pytest.mark.parametrize("default, implicit", [(1.0, True), (1.0, False), (0.5, False), (0.0, False)])
def test_an_empty_weight_table_gives_every_source_vertex_its_default(tmp_path, default, implicit):
    """Exporter `weight_maps`: vertices that are not listed take the default; docs/03-asset.md 1.2: unlisted means 1.0."""
    table = {"default": default, "indices": [], "values": [], **({"implicit_default": True} if implicit else {})}
    b = t.Bundle.minimal(tmp_path / "b").edit("ziva_maps.json", lambda m: m["zAttach1"]["weight_maps"].update({"0": table}))
    store = tmp_path / "store"
    revision = t.bundle_import(b, store)["revision"]
    (edge,) = t.manifest(store, revision)["attachments"]
    sw, dense = edge["source_weights"], [default] * 3
    assert (sw["status"], sw["default"], sw["listed_count"], sw["defaulted_count"]) == ("empty_sparse", default, 0, 3)
    assert (sw["positive_count"], sw["handling"], edge["gradient"]) == (3 if default > 0 else 0, ["filled_default", "empty_sparse"], 0 < default < 1)
    assert t.load(store / "blobs" / sw["blob"]["sha256"]) == {"weights": dense, "legacy_order": None,
                                                              "reference_sha256": sw["reference_sha256"]}
    got = t.edge_query(store, revision, edge["id"], b)
    assert got["adopted"]["source_weights"] == dense
    assert got["adopted"]["participants"] == ([[i, default] for i in range(3)] if default > 0 else [])
    assert got["raw"]["source_weights"] == table
