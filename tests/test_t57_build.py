"""T-57 S3, the `legacy-v1` build of a generated mesh reads the stored ownership (acceptance 7, P0-1, P0-3, P1-14) and nothing
downstream calls the generator (acceptance 3). Names and locations are pinned in E:\\audit\\asrp_t57\\s3\\API_S3.md.

Every store here is a one-tissue `LegacyFixture` scene (what `legacy-v1` builds) whose tissue surface is a committed T-49
sample solid in mm, published by the real entry `scene edit set_tet_mesh`. Expectations come from the committed sample
documents (`mouth.tetmesh.json`, `fold.tetmesh.json`, `expect.json`), written by S2 and judged there against geometry, not
from the product's build output.
"""

import ast
import json
import shutil
from pathlib import Path

import c02_support as c
import numpy as np
import pytest
import t45_bundle as t
import t47_session as ts
import t57_store as s

from asrp_core import build, tetmesh
from asrp_core.revision_store import RevisionError

SAMPLE = s.SAMPLE
EXPECT = json.loads((SAMPLE / "expect.json").read_text(encoding="utf-8"))
SHIFT = 2.0
REQUIRED = {"format": "asrp-build-profile/1", "implementation": "legacy-v1",
            "mesh": {"default": {"source": "scene_preferred", "seam": "required"}, "overrides": {}}}


def committed(name):
    return tetmesh.loads_generated((SAMPLE / f"{name}.tetmesh.json").read_bytes())


def positions(e, nodes):
    """Display rows for given node positions: sum of weight times corner (written here, not taken from `embed`)."""
    return np.einsum("vj,vjk->vk", e.bary, np.asarray(nodes, float)[e.nodes])


class World:
    def __init__(self, root, name, split, *, V=None, flat=None, off=None, store="store"):
        v, f, o = s.sample(name)
        self.V, self.flat, self.off = (v if V is None else V), (f if flat is None else flat), (o if off is None else off)
        self.root, self.name = Path(root), name
        self.store, rev, self.oid = s.legacy_store(root, self.V, self.flat, self.off, tet_size=10.0, store=store)
        self.legacy = rev
        self.rev = c.ok(s.set_split(self.store, rev, self.oid, split))["revision"]

    @property
    def tissue(self):
        return next(o for o in t.manifest(self.store, self.rev)["objects"] if o["id"] == self.oid)

    def build(self, out=None, *more, profile="legacy-v1"):
        out = Path(out or self.root / f"out_{len(list(self.root.glob('out_*')))}")
        proc = c.cli_in_process("build", self.rev, "--store", self.store, "--profile", profile, "--out", out, *more)
        return proc, out

    def built(self):
        if not hasattr(self, "_built"):
            proc, out = self.build()
            c.ok(proc)
            snap = build.load(out)
            self._built = (snap, out, snap.embeddings[self.oid][self.tissue["surface_id"]])
        return self._built


@pytest.fixture(scope="module")
def mouth(tmp_path_factory):
    return World(tmp_path_factory.mktemp("b57m"), "mouth", True)


@pytest.fixture(scope="module")
def fold(tmp_path_factory):
    return World(tmp_path_factory.mktemp("b57f"), "fold", False)


# --- the stored ownership is what the build uses -------------------------------------------------------------------------


def test_the_build_uses_the_stored_ownership_and_records_it(mouth):
    snap, out, e = mouth.built()
    doc, raw = s.document(mouth.store, mouth.tissue)
    assert np.array_equal(e.tet, doc.own_tet) and np.array_equal(e.bary, doc.own_bary), "the document's rows, not a new search"
    assert np.array_equal(e.nodes, doc.tets[doc.own_tet]) and (e.distance_mm >= 0).all()
    mesh = snap.meshes[mouth.oid]
    assert np.array_equal(mesh.nodes, doc.nodes) and np.array_equal(mesh.tets, doc.tets)
    rec = snap.record
    surface = next(x for x in rec["surfaces"] if x["object_id"] == mouth.oid)
    assert surface["embedding"]["algorithm"] == "scene_ownership"
    assert surface["embedding"]["ownership_sha256"] == raw["ownership_sha256"] == tetmesh.ownership_sha256(doc.own_tet, doc.own_bary)
    info = next(m for m in rec["meshes"] if m["object_id"] == mouth.oid)
    assert info["tip_tets"] == doc.tip_tets.tolist() and len(info["tip_tets"]) > 0
    chosen = rec["profile"]["effective"]["meshes"][mouth.oid]
    assert chosen["kind"] == "generated" and chosen["lattice"] is None and chosen["content_sha256"] == raw["content_sha256"]


def test_a_welded_generated_mesh_also_records_its_ownership_and_an_empty_tip_list(fold):
    snap, out, e = fold.built()
    doc, raw = s.document(fold.store, fold.tissue)
    info = next(m for m in snap.record["meshes"] if m["object_id"] == fold.oid)
    assert info["tip_tets"] == [] and np.array_equal(e.tet, doc.own_tet)
    assert next(x for x in snap.record["surfaces"] if x["object_id"] == fold.oid)["embedding"]["algorithm"] == "scene_ownership"


def test_published_through_the_real_entries_the_sample_surfaces_give_the_committed_documents(mouth, fold):
    """T-49 regression (P2-17): the committed mesh bytes, digests, ownership and tips are what the product publishes."""
    for world, name in ((mouth, "mouth"), (fold, "fold")):
        want_bytes = (SAMPLE / f"{name}.tetmesh.json").read_bytes()
        got = s.blob_bytes(world.store, world.tissue["preferred_tet"]["blob"])
        assert c.sha(got) == c.sha(want_bytes), f"{name}: the published document is the committed one, byte for byte"
        snap, _, e = world.built()
        ref = committed(name)
        assert np.array_equal(e.tet, ref.own_tet) and np.array_equal(e.bary, ref.own_bary)
        info = next(m for m in snap.record["meshes"] if m["object_id"] == world.oid)
        assert info["tip_tets"] == ref.tip_tets.tolist()
        assert tetmesh.content_sha256(snap.meshes[world.oid].nodes, snap.meshes[world.oid].tets) == ref.meta["content_sha256"]


# --- touching rows (the lips' failure mode) -----------------------------------------------------------------------------


def lower_side_moves_alone(e, nodes, a, b, truth):
    """Move the four nodes of the tet that `truth` (the committed document) gives row `a`, by SHIFT along z; the build's
    embedding must move row `a` by exactly SHIFT and row `b` not at all. Raises AssertionError otherwise."""
    support = set(truth.tets[truth.own_tet[a]].tolist())
    assert support.isdisjoint(truth.tets[truth.own_tet[b]].tolist()), "the pair is one the sample says shares no node"
    moved = np.array(nodes, float)
    moved[sorted(support)] += [0.0, 0.0, SHIFT]
    delta = positions(e, moved) - positions(e, nodes)
    assert np.allclose(delta[a], [0.0, 0.0, SHIFT], atol=1e-9), delta[a]
    assert np.abs(delta[b]).max() < 1e-12, f"row {b} moved with the other side: {delta[b]}"
    return int((np.abs(delta).max(axis=1) > 1e-12).sum())


DISJOINT = [(a, b) for a, b, shares in EXPECT["mouth"]["coincident_pairs"] if not shares]
SHARING = [(a, b) for a, b, shares in EXPECT["mouth"]["coincident_pairs"] if shares]


@pytest.mark.parametrize("pair", DISJOINT)
def test_moving_one_side_of_a_touching_pair_moves_only_that_surface(mouth, pair):
    snap, _, e = mouth.built()
    truth, nodes = committed("mouth"), snap.meshes[mouth.oid].nodes
    a, b = pair
    assert np.allclose(mouth.V[a], mouth.V[b], atol=1e-12), "the two rows sit at the same rest coordinates"
    assert lower_side_moves_alone(e, nodes, a, b, truth) >= 1
    assert lower_side_moves_alone(e, nodes, b, a, truth) >= 1


@pytest.mark.parametrize("pair", SHARING)
def test_touching_rows_of_one_tissue_that_share_a_node_keep_their_own_owners(mouth, pair):
    """Same-tissue coincident pairs that share a node (a fold line): each row keeps the owner the document gives it."""
    snap, _, e = mouth.built()
    truth = committed("mouth")
    a, b = pair
    assert (e.tet[a], e.tet[b]) == (truth.own_tet[a], truth.own_tet[b])
    moved = np.array(snap.meshes[mouth.oid].nodes, float)
    only_a = set(e.nodes[a].tolist()) - set(e.nodes[b].tolist())
    if only_a:  # moving what only a stands on cannot move b
        moved[sorted(only_a)] += [0.0, 0.0, SHIFT]
        delta = positions(e, moved) - positions(e, snap.meshes[mouth.oid].nodes)
        assert np.abs(delta[b]).max() < 1e-12


def test_the_storage_order_of_the_two_sides_does_not_change_the_result(mouth, tmp_path):
    a, b = DISJOINT[0]
    perm = np.arange(len(mouth.V))
    perm[[a, b]] = perm[[b, a]]
    perm[[11, 12]] = perm[[12, 11]]
    inv = np.argsort(perm)
    other = World(tmp_path, "mouth", True, V=mouth.V[perm], flat=inv[mouth.flat], store="store_swapped")
    _, _, e0 = mouth.built()
    _, _, e1 = other.built()
    assert np.array_equal(e1.tet[inv], e0.tet) and np.array_equal(e1.bary[inv], e0.bary) and np.array_equal(e1.nodes[inv], e0.nodes)


def test_an_extrapolated_vertex_keeps_its_negative_weight_and_the_embedding_reproduces_the_rest_rows(mouth):
    snap, _, e = mouth.built()
    row = EXPECT["mouth"]["extrapolated_row"]
    nodes = snap.meshes[mouth.oid].nodes
    assert e.distance_mm[row] > 0 and e.bary[row].min() < 0, "this row is outside the tets: it is extrapolated"
    assert np.allclose(positions(e, nodes), mouth.V, atol=1e-9), "the record reproduces every rest row"
    shift = np.array([1.5, -2.0, 3.0])
    assert np.allclose(positions(e, 2.0 * nodes + shift), 2.0 * mouth.V + shift, atol=1e-9), "affine map, also where extrapolated"


def test_rows_permuted_after_import_are_refused_by_the_build_with_every_digest_recomputed(mouth, tmp_path):
    store = tmp_path / "store"
    shutil.copytree(mouth.store, store)
    first = json.loads(s.blob_bytes(store, t.manifest(store, mouth.rev)["surfaces"][0]["mesh"]))
    perm = np.arange(len(first["vertices_mm"]))
    perm[[3, 40]] = perm[[40, 3]]
    inv = np.argsort(perm)
    rows = [first["vertices_mm"][p] for p in perm]
    faces = [[int(inv[i]) for i in f] for f in first["faces"]]
    data = c.canonical(dict(vertices_mm=rows, faces=faces))
    (store / "blobs" / c.sha(data)).write_bytes(data)

    def move(m):
        surface = m["surfaces"][0]
        surface["mesh"] = dict(surface["mesh"], bytes=len(data), sha256=c.sha(data))
        surface["reference_sha256"] = t.rest_sha256(rows, faces)

    bad = s.make_revision(store, mouth.rev, move)
    assert c.cli_in_process("scene", "inspect", bad, "--store", store).returncode == 0, "the store itself reads fine"
    proc = c.cli_in_process("build", bad, "--store", store, "--profile", "legacy-v1", "--out", tmp_path / "out")
    err = c.error(proc)
    assert (err["code"], err["at"]) == ("digest_mismatch", "scene.json#/objects/0/preferred_tet"), err
    assert not (tmp_path / "out").exists() or not any((tmp_path / "out").iterdir())
    ok = c.cli_in_process("build", mouth.rev, "--store", store, "--profile", "legacy-v1", "--out", tmp_path / "control")
    assert ok.returncode == 0, ok.stderr


# --- the record's tip list ------------------------------------------------------------------------------------------------


def test_the_decoder_range_checks_the_tip_list(mouth):
    snap, out, _ = mouth.built()
    files = {p.relative_to(out).as_posix(): p.read_bytes() for p in out.rglob("*") if p.is_file()}
    record = json.loads(files[build.NAME])
    index = next(i for i, m in enumerate(record["meshes"]) if m["object_id"] == mouth.oid)
    count = len(snap.meshes[mouth.oid].tets)
    assert build.load(out, sealed=files).record["meshes"][index]["tip_tets"], "control: the unmodified record loads"
    for bad in ([count], [-1], [5, 5], [7, 3], [True], [1.0], "tips", None, [0, "1"]):
        edited = json.loads(files[build.NAME])
        edited["meshes"][index]["tip_tets"] = bad
        edited.pop("build_id")
        edited["build_id"] = c.sha(c.canonical(edited))
        with pytest.raises(RevisionError) as raised:
            build.load(out, sealed={**files, build.NAME: c.canonical(edited)})
        assert (raised.value.details["code"], raised.value.details["at"]) == ("invalid", f"build.json#/meshes/{index}/tip_tets"), bad


# --- seam = required (P0-3) --------------------------------------------------------------------------------------------


def profile(folder):
    path = Path(folder) / "required.json"
    path.write_bytes(c.canonical(REQUIRED))
    return path


def test_seam_required_accepts_a_mesh_that_was_split_where_openings_were_found(mouth, tmp_path):
    proc, out = mouth.build(tmp_path / "o", profile=profile(tmp_path))
    c.ok(proc)
    snap = build.load(out)
    assert snap.record["profile"]["effective"]["meshes"][mouth.oid]["separation"] == "required"


def test_seam_required_refuses_a_welded_mesh_and_a_split_that_found_nothing(mouth, tmp_path):
    welded = World(tmp_path, "mouth", False, store="store_welded")
    nothing = World(tmp_path, "fold", True, store="store_nothing")
    for world in (welded, nothing):
        proc, _ = world.build(tmp_path / f"o_{world.name}_{world.rev[:6]}", profile=profile(tmp_path))
        err = c.error(proc)
        assert (err["code"], err["at"]) == ("invalid", "scene.json#/objects/0/preferred_tet/separation"), (world.name, err)


# --- nothing downstream calls the generator (acceptance 3) ----------------------------------------------------------------

SRC = Path(__file__).resolve().parents[1] / "src"


def reaches_tetgen(source: str, module: str) -> bool:
    """Does this module import `asrp_core.tetgen` by any static or dynamic route a reader can see?"""
    tree = ast.parse(source)
    package = module.rsplit(".", 1)[0] if "." in module else ""
    for node in ast.walk(tree):
        if isinstance(node, ast.Import) and any(a.name.split(".")[-1] == "tetgen" and "asrp_core" in a.name for a in node.names):
            return True
        if isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                base = ".".join(filter(None, [package if node.level == 1 else package.rsplit(".", node.level - 1)[0], base]))
            if base.split(".")[-1] == "tetgen" and "asrp_core" in base:
                return True
            if base in ("asrp_core", "") and any(a.name == "tetgen" for a in node.names):
                return True
        if isinstance(node, ast.Call):
            name = getattr(node.func, "id", None) or getattr(node.func, "attr", None)
            if name in ("import_module", "__import__") and any(
                    isinstance(a, ast.Constant) and isinstance(a.value, str) and "tetgen" in a.value for a in node.args):
                return True
    return False


def test_only_the_scene_tet_module_and_the_generator_itself_import_the_generator():
    found = set()
    for path in sorted((SRC / "asrp_core").rglob("*.py")):
        name = ".".join(p for p in path.relative_to(SRC).with_suffix("").parts if p != "__init__")
        if name != "asrp_core.tetgen" and reaches_tetgen(path.read_text(encoding="utf-8"), name):
            found.add(name)
    assert found == {"asrp_core.scene_tet"}, f"importers of tetgen: {sorted(found)}, expected exactly ['asrp_core.scene_tet']"


def test_build_session_and_results_never_call_the_generator(mouth, tmp_path):
    out = tmp_path / "out"
    proc, events = s.child(tmp_path, s.FORBID, "build", mouth.rev, "--store", mouth.store, "--profile", "legacy-v1", "--out", out, name="build")
    c.ok(proc)
    assert events == []
    env = ts.standin(tmp_path / "febio")
    profile_file = ts.write_profile(tmp_path / "profile")
    session = tmp_path / "session"
    proc, events = s.child(tmp_path, s.FORBID, "session", "create", mouth.rev, "--store", mouth.store, "--profile", profile_file,
                           "--out", session, "--threads", "1", extra_env=env, name="create")
    c.ok(proc)
    assert events == []
    segment = ts.write_segment(tmp_path / "seg", "root.json", ts.segment(0, 3, initialization={"kind": "gravity", "settle_until_frame": 3}))
    proc, events = s.child(tmp_path, s.FORBID, "session", "advance", session, "--parent", "root", "--segment", segment,
                           extra_env=env, name="advance")
    advanced = c.ok(proc)
    assert events == []
    proc, events = s.child(tmp_path, s.FORBID, "results", "inspect", session / advanced["results"], name="results")
    manifest = c.ok(proc)
    assert events == [] and manifest["streams"], "the results read back, and the generator was never called"
