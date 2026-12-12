"""T-57 S2: the stored document `asrp-tetmesh/2` (writer, reader, refusals). API: E:/audit/asrp_t57/s2/API.md.

Known-good inputs are the hand-sealed goldens of tests/fixtures/t57 (made from the S1 reference arrays by the independent
writer of tests/t57_support.py). Each refusal test breaks ONE invariant of a golden, re-seals the digests the break does not
concern (DESIGN 8 P1-13), and expects the reader to name the invariant. A reader that skips a check fails its row.
"""

import json
import re

import numpy as np
import pytest
import t57_support as s

pytest.importorskip("asrp_core.tetgen")
from asrp_core import build_mesh, tetmesh  # noqa: E402
from asrp_core.revision_store import RevisionError  # noqa: E402

GOLDENS = ["split", "welded"]
FLOAT_KEYS = set(s.KEYS)


def read(doc: dict):
    return tetmesh.loads_generated(s.to_bytes(doc))


def refused(doc: dict, code: str, check: str):
    with pytest.raises(tetmesh.GeneratedMeshError) as err:
        read(doc)
    assert (err.value.code, err.value.check) == (code, check), (err.value.code, err.value.check, str(err.value))
    assert err.value.at.startswith("#")


# --- the goldens themselves, and the round trip -------------------------------------------------------------------------


@pytest.mark.parametrize("name", GOLDENS)
def test_the_golden_is_a_valid_document_and_the_reader_returns_its_arrays(name):
    doc = s.golden(name)
    assert list(doc) == list(s.KEYS)
    mesh = read(doc)
    assert np.array_equal(mesh.nodes, np.array(doc["nodes"], np.float64)) and mesh.nodes.dtype == np.float64
    assert np.array_equal(mesh.tets, np.array(doc["tets"], np.int64)) and mesh.tets.dtype == np.int64
    assert np.array_equal(mesh.own_tet, np.array(doc["ownership"]["tet"], np.int64))
    assert np.array_equal(mesh.own_bary, np.array(doc["ownership"]["bary"], np.float64))
    assert mesh.tip_tets.tolist() == doc["tip_tets"] and mesh.tip_tets.dtype == np.int64
    assert mesh.meta["params"] == doc["params"] and mesh.meta["source"] == doc["source"]
    assert {k: v for k, v in mesh.meta.items()} == {k: doc[k] for k in doc if k not in ("nodes", "tets", "ownership", "tip_tets")}
    assert (len(mesh.tip_tets) > 0) is (name == "split")  # guard: the split golden has tips, the welded one has none


@pytest.mark.parametrize("name", GOLDENS)
def test_writer_then_reader_give_equal_arrays_and_fields_and_the_bytes_are_stable(name):
    mesh = read(s.golden(name))
    blob = tetmesh.dumps_generated(mesh)
    assert tetmesh.dumps_generated(mesh) == blob
    back = tetmesh.loads_generated(blob)
    for field in ("nodes", "tets", "own_tet", "own_bary", "tip_tets"):
        assert np.array_equal(getattr(mesh, field), getattr(back, field)) and getattr(back, field).dtype == getattr(mesh, field).dtype
    assert back.meta == mesh.meta
    assert tetmesh.dumps_generated(back) == blob  # idempotent
    text = blob.decode("utf-8")
    assert text.endswith("\n") and "\r" not in text and "NaN" not in text and "Infinity" not in text
    doc = json.loads(text)
    assert set(doc) == FLOAT_KEYS
    assert doc["format"] == "asrp-tetmesh" and doc["format_version"] == 2 and doc["kind"] == "generated"
    golden = s.golden(name)
    for k in ("params", "source", "key_sha256", "content_sha256", "ownership_sha256", "openings", "checks", "tip_tets"):
        assert doc[k] == golden[k], k
    assert doc["nodes"] == golden["nodes"] and doc["tets"] == golden["tets"] and doc["ownership"] == golden["ownership"]


def test_the_document_holds_no_path_time_id_or_library_version():
    text = tetmesh.dumps_generated(read(s.golden("split"))).decode("utf-8")
    for pattern in (r"[A-Za-z]:[\\/]", r"/(tmp|home|Users)/", r"\d{4}-\d\d-\d\d[T ]\d\d:\d\d",
                    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", r"libigl|scipy|numpy|python"):
        assert re.search(pattern, text, re.I) is None, pattern


# --- refusals: one broken invariant at a time ----------------------------------------------------------------------------


def edit(path: str, value, *, delete=False):
    """A mutation: set (or delete) the field at a `/`-path."""
    def apply(doc):
        node = doc
        *head, last = path.split("/")
        for part in head:
            node = node[int(part)] if isinstance(node, list) else node[part]
        key = int(last) if isinstance(node, list) else last
        if delete:
            del node[key]
        else:
            node[key] = value
    return apply


def pop_last(path: str):
    def apply(doc):
        node = doc
        for part in path.split("/"):
            node = node[int(part)] if isinstance(node, list) else node[part]
        node.pop()
    return apply


def bad_tet_volume(doc):  # swap two nodes of a tet AND the matching weights, so only the orientation is wrong
    doc["tets"][0][1], doc["tets"][0][2] = doc["tets"][0][2], doc["tets"][0][1]
    for row, t in zip(doc["ownership"]["bary"], doc["ownership"]["tet"], strict=True):
        if t == 0:
            row[1], row[2] = row[2], row[1]


def shift_weight(doc):  # move 0.25 between two weights of row 0: still sums to 1, but the rest position is another point
    doc["ownership"]["bary"][0][0] += 0.25
    doc["ownership"]["bary"][0][1] -= 0.25


SPLIT_REFUSALS = [
    ("version 3", edit("format_version", 3), "unsupported_format", "format_version"),
    ("version 1", edit("format_version", 1), "unsupported_format", "format_version"),
    ("other format", edit("format", "asrp-tetmesh-x"), "unsupported_format", "format_version"),
    ("kind fine", edit("kind", "fine"), "invalid", "kind"),
    ("kind lattice", edit("kind", "lattice"), "invalid", "kind"),
    ("missing checks", edit("checks", None, delete=True), "invalid", "fields"),
    ("missing nodes", edit("nodes", None, delete=True), "invalid", "fields"),
    ("unknown key", edit("extra", 1), "invalid", "fields"),
    ("units m", edit("units", "m"), "invalid", "units"),
    ("up axis y", edit("up_axis", "y"), "invalid", "units"),
    ("scene unit 0", edit("mm_per_scene_unit", 0.0), "invalid", "units"),
    ("scene unit negative", edit("mm_per_scene_unit", -1.0), "invalid", "units"),
    ("other generator", edit("generator", "asrp-tetgen/2"), "invalid", "generator"),
    ("cell 0", edit("params/cell_mm", 0.0), "invalid", "params"),
    ("cell negative", edit("params/cell_mm", -3.0), "invalid", "params"),
    ("cell bool", edit("params/cell_mm", True), "invalid", "params"),
    ("cell string", edit("params/cell_mm", "10"), "invalid", "params"),
    ("switch string", edit("params/split_openings", "yes"), "invalid", "params"),
    ("switch int", edit("params/split_openings", 1), "invalid", "params"),
    ("halvings 3", edit("params/fine_halvings", 3), "invalid", "params"),
    ("midline moved", edit("params/midline_x_mm", 1.0), "invalid", "params"),
    ("origin short", edit("params/origin_mm", [0.0, 1.0]), "invalid", "params"),
    ("digest upper case", edit("source/surface_reference_sha256", "A" * 64), "invalid", "source"),
    ("digest short", edit("source/surface_reference_sha256", "a" * 63), "invalid", "source"),
    ("vertex count off", edit("source/vertex_count", 91), "invalid", "source"),
    ("face count negative", edit("source/face_count", -1), "invalid", "source"),
    ("node is a string", edit("nodes/0/0", "1.0"), "invalid", "nodes"),
    ("node short", edit("nodes/0", [0.0, 1.0]), "invalid", "nodes"),
    ("tet index out of range", edit("tets/0/0", 20), "invalid", "tets"),
    ("tet index negative", edit("tets/0/0", -1), "invalid", "tets"),
    ("tet repeats a node", edit("tets/0/1", None), "invalid", "tets"),  # replaced below by the node of column 0
    ("inverted tet", bad_tet_volume, "invalid", "positive_volume"),
    ("owner out of range", edit("ownership/tet/3", 24), "invalid", "ownership_tet"),
    ("owner negative", edit("ownership/tet/3", -1), "invalid", "ownership_tet"),
    ("owner bool", edit("ownership/tet/3", True), "invalid", "ownership_tet"),
    ("owner float", edit("ownership/tet/3", 2.0), "invalid", "ownership_tet"),
    ("weights sum 1.5", edit("ownership/bary/5/0", 5.0), "invalid", "ownership_bary"),
    ("weights short", edit("ownership/bary/5", [0.5, 0.5, 0.0]), "invalid", "ownership_bary"),
    ("owner list shorter", pop_last("ownership/tet"), "invalid", "ownership_shape"),
    ("both owner lists shorter", lambda d: (d["ownership"]["tet"].pop(), d["ownership"]["bary"].pop()), "invalid", "source"),
    ("tips unsorted", lambda d: d["tip_tets"].reverse(), "invalid", "tip_tets"),
    ("tips repeated", lambda d: d["tip_tets"].append(d["tip_tets"][-1]), "invalid", "tip_tets"),
    ("tip out of range", edit("tip_tets/0", 24), "invalid", "tip_tets"),
    ("tip negative", edit("tip_tets/0", -1), "invalid", "tip_tets"),
    ("tip bool", edit("tip_tets/0", True), "invalid", "tip_tets"),
    ("tip float", edit("tip_tets/0", 0.0), "invalid", "tip_tets"),
    ("opening count negative", edit("openings/0/pairs", -1), "invalid", "openings"),
    ("opening field missing", edit("openings/0/split_length_mm", None, delete=True), "invalid", "openings"),
    ("check missing", edit("checks/min_bary", None, delete=True), "invalid", "checks"),
    ("check not a number", edit("checks/pieces", "1"), "invalid", "checks"),
]


@pytest.mark.parametrize("label, mutate, code, check", SPLIT_REFUSALS, ids=[r[0] for r in SPLIT_REFUSALS])
def test_the_reader_refuses_a_document_with_one_broken_invariant(label, mutate, code, check):
    doc = s.golden("split")
    if label == "tet repeats a node":
        doc["tets"][0][1] = doc["tets"][0][0]
    else:
        mutate(doc)
    s.seal(doc)  # the digests describe the broken fields: only the broken invariant is wrong
    refused(doc, code, check)


WELDED_REFUSALS = [
    ("tips on a welded mesh", edit("tip_tets", [0]), "invalid", "tip_tets_welded"),
    ("openings on a welded mesh", edit("openings", [{"pairs": 1, "welded_pairs": 0, "split_length_mm": 1.0,
                                                    "welded_tets": 0}]), "invalid", "openings"),
]


@pytest.mark.parametrize("label, mutate, code, check", WELDED_REFUSALS, ids=[r[0] for r in WELDED_REFUSALS])
def test_the_reader_refuses_a_welded_document_that_carries_split_data(label, mutate, code, check):
    doc = s.golden("welded")
    mutate(doc)
    s.seal(doc)
    refused(doc, code, check)


# --- digests: each stored digest is recomputed on read -------------------------------------------------------------------


def test_a_changed_node_with_the_old_content_digest_is_a_content_mismatch():
    doc = s.golden("split")
    doc["nodes"][0][0] += 1e-9
    refused(doc, "digest_mismatch", "content_sha256")


def test_a_changed_weight_with_the_old_ownership_digest_is_an_ownership_mismatch():
    doc = s.golden("split")
    shift_weight(doc)
    refused(doc, "digest_mismatch", "ownership_sha256")


def test_a_changed_cell_with_the_old_key_is_a_key_mismatch():
    doc = s.golden("split")
    doc["params"]["cell_mm"] = 11.0
    refused(doc, "digest_mismatch", "key_sha256")


def test_a_changed_source_digest_with_the_old_key_is_a_key_mismatch():
    doc = s.golden("welded")
    doc["source"]["surface_reference_sha256"] = "0" * 64
    refused(doc, "digest_mismatch", "key_sha256")


def test_a_wrong_key_digest_is_refused_even_when_the_fields_are_right():
    doc = s.golden("welded")
    doc["key_sha256"] = "f" * 64
    refused(doc, "digest_mismatch", "key_sha256")


# --- not even a document ------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("data", [b"not json", b"[]", b"null", b"", b'{"format": "asrp-tetmesh"',
                                  b'{"a": 1, "a": 2}', b"\xff\xfe"], ids=["text", "list", "null", "empty", "truncated",
                                                                         "duplicate key", "not utf-8"])
def test_the_reader_refuses_what_is_not_a_json_object(data):
    with pytest.raises(tetmesh.GeneratedMeshError) as err:
        tetmesh.loads_generated(data)
    assert (err.value.code, err.value.check) == ("invalid", "json")


def test_the_reader_refuses_a_nan_or_infinity_token():
    text = json.dumps(s.golden("welded"))
    first = text.index("[", text.index('"nodes"') + 8)
    for token in ("NaN", "Infinity", "-Infinity"):
        broken = text[:first + 1] + token + text[text.index(",", first):]
        with pytest.raises(tetmesh.GeneratedMeshError) as err:
            tetmesh.loads_generated(broken.encode("utf-8"))
        assert (err.value.code, err.value.check) == ("invalid", "json"), token


def test_a_document_of_the_old_format_is_not_read_here():
    with pytest.raises(tetmesh.GeneratedMeshError) as err:
        tetmesh.loads_generated(json.dumps({"format": "asrp-tetmesh", "format_version": 1, "units": "mm", "nodes": [],
                                            "tets": []}).encode("utf-8"))
    assert err.value.code == "unsupported_format"


# --- the v1 readers refuse a version 2 document (a v1 reader that ignored the ownership would embed by coordinates and silently
# pick the wrong side of a coincident pair) -----------------------------------------------------------------------------------


@pytest.mark.parametrize("name", GOLDENS)
def test_the_v1_loader_refuses_a_version_2_document(name):
    doc = s.golden(name)
    assert doc["format"] == tetmesh.FORMAT and doc["format_version"] == 2  # guard: the fixture is what the test says
    with pytest.raises(ValueError, match="version 2"):
        tetmesh.load(tetmesh.TetMeshDocument("golden", doc))


@pytest.mark.parametrize("name", GOLDENS)
def test_the_build_side_reader_refuses_it_as_an_unsupported_format(name):
    data = json.dumps(s.golden(name)).encode("utf-8")
    with pytest.raises(RevisionError) as err:
        build_mesh._archive_mesh(data, "blobs/x", "scene.json#/objects/0/preferred_tet", {"object_id": "x"})
    assert err.value.details["code"] == "unsupported_format"
    assert err.value.details["at"].endswith("#/format_version")
