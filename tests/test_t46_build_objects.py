"""The build record lists its objects by ID (ADR-63 point 3), through the real CLI, on the synthetic stand-in.

docs/architecture/build-and-attachments.md section 2, "建造记录按对象": mesh, embedding, display binding, materials and
the numbering table are listed per object ID; every solved tissue has its own node range, element range, material
and domain; rigid stubs and spring anchors have their own ranges; ranges are contiguous and do not overlap; with one
tissue the model is byte for byte today's (tests/test_t46_milestone.py compares it with the v1 generator, so it is
not repeated here). Until T-49/T-50 legacy-v1 accepts one tissue and refuses more, pointing at the object ID.

Expected values: the synthetic box's own counts (tests/cube_scene.py: a 10 mm box in 4 x 4 x 4 hexes of 6 tets, so
125 nodes and 384 tets, recounted here with cube_scene.box) and the solver-facing model.feb of the candidate run
(the file the existing tests prove equal to the unchanged generator's text). Never the record read back as its own
reference.

The docs fix the structure, not every name. Names this file assumes (the report that came with it lists them; a
rename is a change request):
- build.json `meshes`: a list of per-object entries {object_id, nodes, tets}, nodes and tets file references (a list
  under the old key `mesh` is accepted as well);
- build.json `numbering.tissues`: a list of per-object entries {object_id, nodes, elements, material, domain}, with
  `nodes` and `elements` inclusive [first, last] ID pairs, `material` the FEBio material id and `domain` its name;
- the single-tissue keys `numbering.tissue_nodes`, `tissue_elements`, `tissue_material` and `tissue_domain` are gone;
- rigid stubs and anchors stay where they are today: `numbering.body_rows[]` keyed by `object_id`, with `stub` and
  `anchors` the explicit node IDs and `element` the stub element ID.
"""

import dataclasses
import json
import shutil
import xml.etree.ElementTree as ET
from pathlib import Path

import c02_support as c
import cube_scene as cs
import numpy as np
import pytest
import t46_scene as t

from asrp_core import scene as sc

NODES, TETS = (len(a) for a in cs.box((10.0, 10.0, 10.0), (4, 4, 4)))  # the box tests/cube_scene.py writes by default
START = 1  # the legacy-v1 writer starts at FEBio ID 1 (today's model.feb, which must not change)


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("t46_build_objects")
    t.make_v1(tmp / "v1")
    motion = t.make_motion(tmp / "v1")
    store = tmp / "store"
    rev = t.migrate(tmp / "v1", store)["revision"]
    built = t.build(rev, store, tmp / "build")
    record = json.loads((tmp / "build" / "build.json").read_text(encoding="utf-8"))
    return {"tmp": tmp, "motion": motion, "store": store, "rev": rev, "built": built, "build": tmp / "build",
            "record": record, "tissue": t.tissue_id(rev, store), "env": t.standin(tmp)}


@pytest.fixture(scope="module")
def run(world):
    proc = t.candidate_run(world["build"], world["motion"], world["tmp"] / "runs", world["env"], store=world["store"],
                           name="objects")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    folder = t.run_folder(proc)
    return {"proc": proc, "folder": folder, "manifest": c.ok(c.cli("results", "inspect", folder)),
            "feb": ET.parse(folder / "model.feb").getroot()}


# --- reading the record ------------------------------------------------------------------------------------------------


def span(pair, where: str) -> set[int]:
    assert (isinstance(pair, list) and len(pair) == 2 and all(type(x) is int for x in pair)
            and 1 <= pair[0] <= pair[1]), f"{where} is not an inclusive [first, last] ID pair: {pair!r}"
    return set(range(pair[0], pair[1] + 1))


def per_object(rows, where: str) -> dict[str, dict]:
    assert isinstance(rows, list) and rows and all(isinstance(r, dict) and isinstance(r.get("object_id"), str)
                                                   for r in rows), f"{where} is not a list of entries keyed by object_id: {rows!r}"[:600]
    ids = [r["object_id"] for r in rows]
    assert len(ids) == len(set(ids)), f"{where} lists an object twice: {ids}"
    return {r["object_id"]: r for r in rows}


def tissue_numbering(record: dict) -> dict[str, dict]:
    numbering = record["numbering"]
    assert "tissues" in numbering, ("build.json has no per-object tissue numbering `numbering.tissues`; it still has "
                                    f"the single-tissue keys {sorted(k for k in numbering if k.startswith('tissue'))}")
    return per_object(numbering["tissues"], "numbering.tissues")


def meshes(record: dict) -> dict[str, dict]:
    rows = record.get("meshes", record.get("mesh"))
    assert isinstance(rows, list), ("build.json lists no per-object meshes (`meshes`, or a list under `mesh`); "
                                    f"`mesh` is a {type(record.get('mesh')).__name__} for one object")
    return per_object(rows, "meshes")


def bodies(record: dict) -> dict[str, dict]:
    return per_object(record["numbering"]["body_rows"], "numbering.body_rows")


def contiguous(ids: list[int], where: str) -> set[int]:
    assert ids == list(range(ids[0], ids[0] + len(ids))), f"{where} is not one contiguous run of IDs: {ids}"
    return set(ids)


# --- (1) the per-object record -----------------------------------------------------------------------------------------


def test_the_build_lists_the_lips_tissue_once_with_ranges_that_cover_exactly_its_nodes_and_tets(world):
    record, tissue = world["record"], world["tissue"]
    entries = tissue_numbering(record)
    assert set(entries) == {tissue}, entries
    entry = entries[tissue]
    assert span(entry["nodes"], "numbering.tissues[].nodes") == set(range(START, START + NODES))
    assert span(entry["elements"], "numbering.tissues[].elements") == set(range(START, START + TETS))
    assert type(entry["material"]) is int and isinstance(entry["domain"], str) and entry["domain"]
    (material,) = [m for m in record["materials"] if m["object_id"] == tissue]
    assert material["E_mpa"] == t.E_BASE and len(record["materials"]) == 1


def test_the_single_tissue_keys_are_gone_so_no_reader_can_assume_one_tissue(world):
    left = sorted(k for k in ("tissue_nodes", "tissue_elements", "tissue_material", "tissue_domain")
                  if k in world["record"]["numbering"])
    assert left == [], f"numbering still has the single-tissue keys {left}"


def test_the_mesh_embedding_and_display_binding_are_listed_under_the_tissues_object_id(world):
    record, tissue = world["record"], world["tissue"]
    rows = meshes(record)
    assert set(rows) == {tissue}, rows
    nodes = np.load(world["build"] / rows[tissue]["nodes"]["path"], allow_pickle=False)
    tets = np.load(world["build"] / rows[tissue]["tets"]["path"], allow_pickle=False)
    assert nodes.shape == (NODES, 3) and tets.shape == (TETS, 4)
    embedded = [s for s in record["surfaces"] if s["embedding"] is not None]
    bound = [s for s in record["surfaces"] if s["display_binding"] is not None]
    assert [s["object_id"] for s in embedded] == [tissue] and [s["object_id"] for s in bound] == [tissue]


def test_stub_and_anchor_ranges_follow_the_tissue_without_gaps_or_overlap(world):
    record, tissue = world["record"], world["tissue"]
    entry = tissue_numbering(record)[tissue]
    tissue_nodes = span(entry["nodes"], "numbering.tissues[].nodes")
    tissue_elements = span(entry["elements"], "numbering.tissues[].elements")
    rows = bodies(record)
    solved = [r for r in rows.values() if r["material"] is not None]
    assert len(solved) == 2, rows  # skull and plate: both carry springs or hard nodes
    stubs = [contiguous(r["stub"], f"stub of {r['object_id']}") for r in solved]
    anchors = [contiguous(r["anchors"], f"anchors of {r['object_id']}") for r in solved if r["anchors"]]
    assert all(len(s) == 4 for s in stubs) and len(anchors) == 2 and all(len(a) % 3 == 0 for a in anchors)
    blocks = sorted([tissue_nodes, *stubs, *anchors], key=min)
    assert blocks[0] == tissue_nodes, "the tissue's nodes come first"
    assert all(max(a) + 1 == min(b) for a, b in zip(blocks, blocks[1:], strict=False)), [(min(b), max(b)) for b in blocks]
    assert max(blocks[-1]) == record["numbering"]["node_count"]
    assert max(max(s) for s in stubs) < min(min(a) for a in anchors), "stubs come before anchors"
    elements = sorted(r["element"] for r in solved)
    assert elements == list(range(max(tissue_elements) + 1, max(tissue_elements) + 1 + len(solved)))
    materials = [entry["material"], *(r["material"] for r in solved)]
    domains = [entry["domain"], *(r["domain"] for r in solved)]
    assert len(set(materials)) == len(materials) and len(set(domains)) == len(domains), (materials, domains)


# --- (2) two tissues --------------------------------------------------------------------------------------------------


def test_legacy_v1_refuses_a_second_tissue_and_points_at_its_object(tmp_path):
    folder = tmp_path / "v1"
    t.make_v1(folder, landmarks=False)
    for name in ("tissue.obj", "tissue_tet.json"):
        shutil.copyfile(folder / name, folder / name.replace("tissue", "tissue_b"))
    s = sc.load(folder / "scene.json")
    first = s.soft_tissues[0]  # a second box in the same place: what matters is that there are two tissue objects
    second = dataclasses.replace(first, name="tissue_b", mesh=sc.FileRef("tissue_b.obj", first.mesh.sha256),
                                 source_obj=sc.SourceObj("tissue_b.obj", first.source_obj.sha256),
                                 tet_mesh=sc.TetRef("tissue_b_tet.json", first.tet_mesh.content_sha256))
    sc.write(folder / "scene.json", dataclasses.replace(s, soft_tissues=[first, second]))
    store = tmp_path / "store"
    rev = t.migrate(folder, store)["revision"]
    objects = json.loads((store / "scenes" / rev / "scene.json").read_bytes())["objects"]
    tissues = [(i, o) for i, o in enumerate(objects) if o["role"] == "tissue"]
    assert len(tissues) == 2, objects
    view = {o["id"]: o for o in c.ok(c.cli("scene", "inspect", rev, "--store", store))["objects"]}
    index, obj = tissues[1]
    assert view[obj["id"]]["display_name"] == "tissue_b", view[obj["id"]]
    err = c.error(c.cli("build", rev, "--store", store, "--profile", "legacy-v1", "--out", tmp_path / "b"))
    assert err["code"] == "unsupported_format", err
    pointer = f"scene.json#/objects/{index}"
    assert err["at"] == pointer or err["at"].startswith(pointer + "/"), err
    actual = err["actual"]
    assert actual == obj["id"] or (isinstance(actual, dict) and actual.get("object_id") == obj["id"]), err
    assert not (tmp_path / "b").exists()


# --- (3) the candidate run reads the per-object build -----------------------------------------------------------------


def feb_ranges(feb: ET.Element) -> dict:
    materials = {m.get("name"): int(m.get("id")) for m in feb.find("Material")}
    domains = {d.get("name"): materials[d.get("mat")] for d in feb.find("MeshDomains")}
    elements = {}
    for block in feb.iter("Elements"):
        rows = [(int(e.get("id")), [int(x) for x in e.text.split(",")]) for e in block]
        elements[block.get("name")] = ([i for i, _ in rows], sorted({n for _, r in rows for n in r}))
    node_sets = {s.get("name"): [int(x) for x in s.text.split(",")] for s in feb.iter("NodeSet")}
    nodes = [int(n.get("id")) for n in feb.find("Mesh/Nodes")]
    return {"domains": domains, "elements": elements, "node_sets": node_sets, "nodes": nodes}


def test_the_candidate_run_and_inspect_work_on_the_per_object_build_and_the_ranges_are_the_models(world, run):
    assert run["proc"].stdout.splitlines()[-1] == f"run COMPLETE: {t.FRAMES} frames"
    manifest = run["manifest"]
    assert manifest["subject"]["build_id"] == world["built"]["build_id"]
    assert manifest["status"]["execution"] == "complete" and manifest["status"]["plausibility_passed"] is True
    assert {s["object_id"] for s in manifest["streams"] if s["layer"] == "final" and s["available"]} == {world["tissue"]}
    model = feb_ranges(run["feb"])
    assert model["nodes"] == list(range(1, len(model["nodes"]) + 1))
    record = json.loads((run["folder"] / "build" / "build.json").read_text(encoding="utf-8"))
    entry = tissue_numbering(record)[world["tissue"]]
    ids, used = model["elements"][entry["domain"]]
    assert set(ids) == span(entry["elements"], "elements") and set(used) == span(entry["nodes"], "nodes")
    assert model["domains"][entry["domain"]] == entry["material"]
    for row in bodies(record).values():
        if row["material"] is None:
            continue
        ids, used = model["elements"][row["domain"]]
        assert ids == [row["element"]] and used == row["stub"] and model["domains"][row["domain"]] == row["material"]
        if row["anchors"]:
            assert model["node_sets"][f"anchors_{row['name']}"] == row["anchors"]
    assert record["numbering"]["node_count"] == len(model["nodes"])


def test_the_run_copy_of_the_build_is_the_build(world, run):
    built = {p.relative_to(world["build"]).as_posix(): p.read_bytes() for p in Path(world["build"]).rglob("*") if p.is_file()}
    copied = {p.relative_to(run["folder"] / "build").as_posix(): p.read_bytes()
              for p in (run["folder"] / "build").rglob("*") if p.is_file()}
    assert built == copied


# --- (4) a configurable start ID (ADR-63 point 3) -----------------------------------------------------------------------
# Added after the T-46 cross-card review (2026-12-06): the promise had no test. Expected values: the same scene and
# motion built from ID 1 (the run above) and from ID 1001 must give the same physics and final arrays bit for bit,
# since only the FEBio labels move; the model's node IDs must be the record's ranges shifted by 1000.

SHIFT = 1000


def test_a_build_from_start_id_1001_runs_to_the_same_arrays_with_every_id_shifted(world, run):
    profile = json.loads((Path(__file__).resolve().parents[1] / "src/asrp_core/profiles/legacy-v1.json").read_text(encoding="utf-8"))
    profile["start_id"] = START + SHIFT
    # A profile file may not use the packaged lips rule; on this box (not the v1 lips) that rule means no seam anyway.
    profile["mesh"]["default"]["seam"] = "none"
    path = world["tmp"] / "start_1001.json"
    path.write_text(json.dumps(profile), encoding="utf-8")
    out = world["tmp"] / "build_1001"
    c.ok(c.cli("build", world["rev"], "--store", world["store"], "--profile", path, "--out", out))
    proc = t.candidate_run(out, world["motion"], world["tmp"] / "runs_1001", world["env"], store=world["store"],
                           name="start1001")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    folder = t.run_folder(proc)
    manifest = c.ok(c.cli("results", "inspect", folder))
    for layer in ("physics", "final"):
        shifted = t.load_array(folder, t.stream(manifest, world["tissue"], layer)["array"])
        base = t.load_array(run["folder"], t.stream(run["manifest"], world["tissue"], layer)["array"])
        assert shifted.shape == base.shape and np.array_equal(shifted, base), layer

    record = json.loads((out / "build.json").read_text(encoding="utf-8"))
    base_record = world["record"]
    entry, base_entry = tissue_numbering(record)[world["tissue"]], tissue_numbering(base_record)[world["tissue"]]
    assert entry["nodes"] == [START + SHIFT, START + SHIFT + NODES - 1]
    assert entry["elements"] == [START + SHIFT, START + SHIFT + TETS - 1]
    assert entry["nodes"] == [x + SHIFT for x in base_entry["nodes"]]
    model = feb_ranges(ET.parse(folder / "model.feb").getroot())
    assert model["nodes"] == list(range(START + SHIFT, START + SHIFT + len(model["nodes"])))
    ids, used = model["elements"][entry["domain"]]
    assert set(ids) == span(entry["elements"], "elements") and set(used) == span(entry["nodes"], "nodes")
    for row, base_row in zip(bodies(record).values(), bodies(base_record).values(), strict=True):
        assert row["stub"] == [x + SHIFT for x in base_row["stub"]] and row["anchors"] == [x + SHIFT for x in base_row["anchors"]]
