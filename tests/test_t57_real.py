"""T-57 S5a (heavy tier, resource heavy): acceptance 6 on the lab's real demo static bundle, through the product's own entries.

One module fixture drives the real CLI on the capture (`ziva_static`, found by tools/local_paths.py): `asrp import-bundle`
(default, every tissue welded), then one `asrp scene edit` whose patch turns `set_tet_mesh split_openings` on for all 41 tissues.
Every real tissue is generated once per mode, here. The stored `asrp-tetmesh/2` documents are read back from the blobs.

Expected values never come from the product's own output: the digests and counts are what the S1 spike measured
(tests/fixtures/t57/lab_reference_digests.json), the pieces, refined set, eye-corner lengths and tet volume / surface volume
are recomputed here from the stored nodes, tets, ownership and surface (tests/t57_real_support.py), the E-25 numbers are
quoted from the entry, and S1's per-tissue ratios come from its stats files where this machine has them. The card's totals
and eye-corner lengths are the T-57 generator's (S1); E-25's 5,103 and 4-11 mm were the older trial generator's.
Without the capture everything here skips as NOT VERIFIED.
"""

import json
import time
from pathlib import Path

import c02_support as c
import local_paths
import numpy as np
import pytest
import t45_bundle as t
import t57_real_support as r
import t57_support as s

pytest.importorskip("scipy")
from asrp_core import revision_store, scene_v2, tetmesh  # noqa: E402

TABLE = {g: row for g, row in s.lab_table().items() if g != "_source"}
GEOS = sorted(TABLE, key=lambda g: int(g[4:]))
SPIKE = Path(__file__).resolve().parents[1] / "spike" / "cc_lattice" / "t57"
KEYS = ("content_sha256", "ownership_sha256", "tip_sha256", "tets", "nodes", "tip_tets")
REFINED = ["zGeo1", "zGeo18", "zGeo19", "zGeo21", "zGeo22"]  # mouth, both depressor labii inferioris, both eyes (S1 REPORT, E-25 item 5)
LIPS = "zGeo1"
S1_LIPS_TIP_SHA = "ed2d4caee58c8620c43066cb77ea26338a14b6e0f0f69311b17dbdd889997627"  # S1's 111 tips, before the cut-seam rule
S1_LIPS_TIPS_DROPPED = [44, 45, 104]  # the 3 tets of the lips' second region (2 pairs, both still welded: the lip corner fold)
EYES = ("zGeo21", "zGeo22")  # left, right
NOSE_WING = "zGeo35"
E25_TOTAL = 5103  # E-25 item 5: the old generator's total with every switch on
# S1 REPORT check 4 (eyes_check4.py on ref_split): both eyes, left == right
S1_CORNERS = {"inner": dict(farthest_mm=12.98, share10_mm=13.0), "outer": dict(farthest_mm=9.79, share10_mm=9.0)}
S1_TIP_ELEMENT_MM = 1.684
# S1 REPORT item 8: final tets / surface volume, smallest and largest tissue, per mode (printed to 2 decimals)
S1_RATIO_RANGE = {"split": (2.21, 28.40), "welded": (2.00, 28.40)}


@pytest.fixture(scope="module")
def face(tmp_path_factory):
    trip = local_paths.ziva_trip()
    if trip is None or not (trip / "ziva_static").is_dir():
        pytest.skip("NOT VERIFIED: the Ziva trip's ziva_static capture is not on this machine; " + local_paths.HOW_TO_SET)
    store = tmp_path_factory.mktemp("t57real") / "store"
    started = time.perf_counter()
    imported = t.bundle_import(trip / "ziva_static", store)
    import_s = time.perf_counter() - started
    manifest = t.manifest(store, imported["revision"])
    tissues = [o for o in manifest["objects"] if o["role"] == "tissue"]
    patch = store.parent / "all_on.json"
    patch.write_text(json.dumps({"format": "asrp-scene-patch/1", "ops": [
        {"op": "set_tet_mesh", "id": o["id"], "split_openings": True} for o in tissues]}), encoding="utf-8")
    started = time.perf_counter()
    edited = c.ok(c.cli("scene", "edit", imported["revision"], "--store", store, "--patch", patch, timeout=1800))
    edit_s = time.perf_counter() - started
    out = {"import_s": import_s, "edit_s": edit_s, "imported": imported, "edited": edited, "tissues": {}}
    for mode, revision in (("welded", imported["revision"]), ("split", edited["revision"])):
        m = t.manifest(store, revision)
        geo_of = {v: k.split("/", 1)[1] for k, v in m["source_to_id"].items() if k.startswith("object/")}
        surfaces = {x["id"]: x for x in m["surfaces"]}
        if mode == "welded":  # what the retired test of test_t45_real.py also asserted: every tissue is meshed, nothing else is
            out["meshed_roles"] = sorted(o["role"] for o in m["objects"] if o["preferred_tet"] is not None)
        for o in m["objects"]:
            if o["role"] != "tissue":
                continue
            geo = geo_of[o["id"]]
            blob = (store / "blobs" / o["preferred_tet"]["blob"]["sha256"]).read_bytes()
            row = out["tissues"].setdefault(geo, {})
            row[mode] = dict(obj=o, blob=blob, doc=tetmesh.loads_generated(blob))
            if "V" not in row:
                sf = surfaces[o["surface_id"]]
                mesh = scene_v2.read_surface(store, sf, revision_store._read_blob(store, sf["mesh"]))
                faces = mesh["faces"]
                row.update(V=np.asarray(mesh["vertices_mm"], np.float64), flat=np.array([i for f in faces for i in f], np.int64),
                           off=np.cumsum([0] + [len(f) for f in faces]).astype(np.int64), surface_sf=sf)
    print(f"\nreal bundle: import-bundle {import_s:.1f} s (default, 41 tissues welded), scene edit set_tet_mesh x41 {edit_s:.1f} s")
    return out


def matches(face_row, mode, geo):
    """The stored document of `geo` in `mode` carries the reference's digests and counts (an AssertionError when not)."""
    got, want = s.array_digests(face_row[mode]["doc"]), TABLE[geo][mode]
    assert {k: got[k] for k in KEYS} == {k: want[k] for k in KEYS}, (geo, mode)
    assert face_row[mode]["doc"].meta["params"]["fine_halvings"] == want["fine_halvings"], (geo, mode)
    assert face_row[mode]["doc"].meta["source"]["surface_reference_sha256"] == TABLE[geo]["surface_reference_sha256"], geo


def test_the_default_import_stores_the_welded_reference_for_all_41_tissues(face):
    rows = face["tissues"]
    assert sorted(rows, key=lambda g: int(g[4:])) == GEOS and len(GEOS) == 41
    assert len(face["imported"]["tet_meshes"]) == 41 and not any(m["from_cache"] for m in face["imported"]["tet_meshes"])
    assert face["meshed_roles"] == ["tissue"] * 41
    for geo in GEOS:
        row, want = rows[geo], TABLE[geo]
        matches(row, "welded", geo)
        obj, doc = row["welded"]["obj"], row["welded"]["doc"]
        assert row["surface_sf"]["reference_sha256"] == want["surface_reference_sha256"], geo
        assert (len(row["V"]), len(row["off"]) - 1) == (want["vertex_count"], want["face_count"]), geo
        assert obj["fields"]["split_openings"]["value"] is False and obj["fields"]["tet_size_mm"]["value"] == pytest.approx(want["cell_mm"], rel=1e-12)
        assert doc.meta["params"]["split_openings"] is False and doc.meta["openings"] == [] and len(doc.tip_tets) == 0, geo
        # independent of the digests: rows sit on the surface, positive elements, one piece, nothing refined, bytes round trip
        assert np.abs(s.rest_rows(doc) - row["V"]).max() <= 1e-9, geo
        assert s.tet_volumes(doc.nodes, doc.tets).min() > 0 and not r.is_refined(doc.nodes, doc.tets, want["cell_mm"]), geo
        assert tetmesh.dumps_generated(tetmesh.loads_generated(row["welded"]["blob"])) == row["welded"]["blob"], geo
    # known-bad inputs fail the comparison: the split reference against a welded document, another tissue's reference
    with pytest.raises(AssertionError):
        matches({"welded": rows["zGeo1"]["welded"]}, "welded", "zGeo4")
    with pytest.raises(AssertionError):
        matches({"split": rows["zGeo1"]["welded"]}, "split", "zGeo1")
    print(f"welded total tets {sum(rows[g]['welded']['doc'].tets.shape[0] for g in GEOS)} (S1 reference {sum(TABLE[g]['welded']['tets'] for g in GEOS)})")


def test_all_switches_on_store_the_split_reference_in_one_piece_per_tissue_and_refine_only_the_openings(face):
    rows = face["tissues"]
    assert len(face["edited"]["tet_meshes"]) == 41 and not any(m["from_cache"] for m in face["edited"]["tet_meshes"])
    pieces, refined = {}, []
    for geo in GEOS:
        row, want = rows[geo], TABLE[geo]
        matches(row, "split", geo)
        obj, doc = row["split"]["obj"], row["split"]["doc"]
        assert obj["fields"]["split_openings"]["value"] is True and doc.meta["params"]["split_openings"] is True, geo
        assert np.abs(s.rest_rows(doc) - row["V"]).max() <= 1e-9 and s.tet_volumes(doc.nodes, doc.tets).min() > 0, geo
        assert tetmesh.dumps_generated(tetmesh.loads_generated(row["split"]["blob"])) == row["split"]["blob"], geo
        # one piece per surface piece, counted here from the stored arrays (the nose wing surface is two pieces)
        pieces[geo] = (int(s.tet_components(doc.tets).max()) + 1, r.surface_pieces(row["flat"], row["off"]))
        # no surface neighbours cut apart: the document's own count, and the owner tets of the two ends of every surface edge
        # share a node or are one tet-to-tet hop apart (S1 measured exactly this on all 41)
        assert doc.meta["checks"]["split_neighbours"] == 0, geo
        assert r.surface_neighbour_hops(doc.tets, doc.own_tet, row["V"], row["flat"], row["off"]) <= 1, geo
        if r.is_refined(doc.nodes, doc.tets, want["cell_mm"]):
            refined.append(geo)
        assert (len(doc.tip_tets) > 0) == (geo == "zGeo1"), geo  # tips only where a seam was cut: the lips (S6 / DESIGN section 12)
    assert all(a == b for a, b in pieces.values()), pieces
    assert {g: a for g, (a, _) in pieces.items() if a != 1} == {NOSE_WING: 2}
    assert refined == REFINED, refined
    counts = {g: len(rows[g]["split"]["doc"].tets) for g in GEOS}
    assert counts == {g: TABLE[g]["split"]["tets"] for g in GEOS}
    total = sum(counts.values())
    assert total == sum(TABLE[g]["split"]["tets"] for g in GEOS) == 5015  # S1 REPORT check 7
    print("split tets per tissue " + " ".join(f"{g[4:]}:{n}" for g, n in counts.items()) + f"; total {total} (E-25 old generator: {E25_TOTAL})")
    # known-bad inputs: a welded document is not the split reference; the lips' owner tets in reverse order cut neighbours apart
    with pytest.raises(AssertionError):
        matches({"split": rows["zGeo1"]["welded"]}, "split", "zGeo1")
    lips, doc = rows["zGeo1"], rows["zGeo1"]["split"]["doc"]
    assert r.surface_neighbour_hops(doc.tets, doc.own_tet[::-1].copy(), lips["V"], lips["flat"], lips["off"]) > 1


def openings_key(meta):
    return sorted((o["pairs"], o["welded_pairs"], o["welded_tets"]) for o in meta["openings"])


def test_tips_and_openings_are_only_on_seams_that_were_cut_on_all_41_tissues(face):
    """The oracle of t57_support (ADR-64 item 2 written out again from the surface rows) against the stored split documents."""
    for geo in GEOS:
        row, doc = face["tissues"][geo], face["tissues"][geo]["split"]["doc"]
        want = s.seam_expectation(row["V"], row["flat"], row["off"], TABLE[geo]["cell_mm"], doc.tets, doc.own_tet)
        assert doc.tip_tets.tolist() == want["tips"], geo
        assert openings_key(doc.meta) == sorted((o["pairs"], o["welded_pairs"], o["welded_tets"]) for o in want["openings"]), geo
        assert all(o["welded_pairs"] <= o["pairs"] and o["pairs"] > o["welded_pairs"] for o in doc.meta["openings"]), geo  # a cut seam
    rows = face["tissues"][LIPS]
    lips = rows["split"]["doc"]
    # the lips lose exactly the 3 tets of the corner fold (S1's 111 = these 108 + 3), mesh and ownership digests are untouched
    assert len(lips.tip_tets) == 108 and not set(lips.tip_tets.tolist()) & set(S1_LIPS_TIPS_DROPPED)
    assert s.tip_sha(np.union1d(lips.tip_tets, S1_LIPS_TIPS_DROPPED)) == S1_LIPS_TIP_SHA
    assert openings_key(lips.meta) == [(4590, 3210, 108)]
    for geo in ("zGeo18", "zGeo19", *EYES):  # the four other tissues that had tips: nothing was cut there
        assert face["tissues"][geo]["split"]["doc"].tip_tets.tolist() == [] and face["tissues"][geo]["split"]["doc"].meta["openings"] == [], geo
    # known-bad rule: marking every kept region (the old rule) gives the old 111 on the lips and tips on the eyes
    old = s.seam_expectation(rows["V"], rows["flat"], rows["off"], TABLE[LIPS]["cell_mm"], lips.tets, lips.own_tet, cut_only=False)
    assert len(old["tips"]) == 111 and s.tip_sha(old["tips"]) == S1_LIPS_TIP_SHA


def eye_measure(face, mode):
    out = {}
    for geo in EYES:
        row = face["tissues"][geo]
        doc = row[mode]["doc"]
        out[geo] = r.eye_corner_welded_mm(row["V"], row["flat"], row["off"], doc.tets, doc.own_tet)
    return out


@pytest.fixture(scope="module")
def corners(face):
    return eye_measure(face, "split")


def test_the_eye_corners_stay_welded_by_the_measured_amount_and_left_equals_right(face, corners):
    tip = r.tip_cell_mm(TABLE[EYES[0]]["cell_mm"])
    assert tip == pytest.approx(S1_TIP_ELEMENT_MM, abs=1e-3) and tip == pytest.approx(face["tissues"][EYES[0]]["split"]["doc"].meta["params"]["tip_mm"], rel=1e-9)
    left, right = (corners[g] for g in EYES)
    print("eye corners welded (mm), this measure (S1's eyes_check4 rule) on the stored split meshes:")
    for name in ("inner", "outer"):
        for key in ("farthest_mm", "share10_mm"):
            print(f"  {name} {key}: left {left[name][key]} right {right[name][key]}; S1 reference {S1_CORNERS[name][key]}; one tip element {tip:.3f}")
            assert abs(left[name][key] - right[name][key]) <= tip
            for side in (left, right):
                assert side[name][key] == pytest.approx(S1_CORNERS[name][key], abs=0.01)


def ratios(face, mode):
    return {g: r.tet_volume_ratio(face["tissues"][g][mode]["doc"].nodes, face["tissues"][g][mode]["doc"].tets,
                                  face["tissues"][g]["V"], face["tissues"][g]["flat"], face["tissues"][g]["off"]) for g in GEOS}


def test_tet_volume_over_surface_volume_per_tissue_matches_the_s1_ranges(face):
    whole = {}
    for mode in ("split", "welded"):
        got = ratios(face, mode)
        low, high = S1_RATIO_RANGE[mode]
        assert min(got.values()) == pytest.approx(low, abs=0.006) and max(got.values()) == pytest.approx(high, abs=0.006), mode
        total_tet = sum(s.tet_volumes(face["tissues"][g][mode]["doc"].nodes, face["tissues"][g][mode]["doc"].tets).sum() for g in GEOS)
        total_surface = sum(s.surface_volume(face["tissues"][g]["V"], face["tissues"][g]["flat"], face["tissues"][g]["off"]) for g in GEOS)
        whole[mode] = total_tet / total_surface
        print(f"tet volume / surface volume, {mode}: smallest {min(got.values()):.2f} ({min(got, key=got.get)}), "
              f"largest {max(got.values()):.2f} ({max(got, key=got.get)}), whole face {whole[mode]:.2f}; "
              "(current whole-element integration; says nothing about how material is integrated)")
        print("  per tissue " + " ".join(f"{g[4:]}:{v:.2f}" for g, v in got.items()))
    assert whole["split"] == pytest.approx(7.8, abs=0.05)

