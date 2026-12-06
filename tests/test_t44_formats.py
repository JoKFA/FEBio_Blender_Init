"""Frozen T-44 wire formats, checked through the CLI with independent expected bytes."""

import json
import os
import shutil
import struct
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import numpy as np
import pytest
from c02_support import (
    REPO,
    RFC3339_UTC,
    S1,
    S1_INVENTORY,
    blob,
    canonical,
    copy_s1,
    is_uuid4,
    manifest,
    sha,
    strict_loads,
)

COORDINATES = dict(length_unit="mm", up="Z", space="world", vertex_order="source_rows_0_based")
TISSUE = "tissue.tissue"
OBJECTS = (TISSUE, "bone.skull", "bone.jaw")
MESHES = dict(zip(OBJECTS, ("tissue.obj", "skull.obj", "jaw.obj")))
IDENTITY = [float(i % 5 == 0) for i in range(16)]
TIMELINE = dict(fps=30.0, absolute_frames=[0, 1], seconds=[0.0, 1 / 30])


def cli(work, *args, stdin=None, archive=None):
    env = {k: v for k, v in os.environ.items() if not k.startswith("ASRP_")}
    env.update(PYTHONPATH=str(REPO / "src"), TEMP=str(work), TMP=str(work), TMPDIR=str(work),
               OPENBLAS_NUM_THREADS="1")
    entry = ["-m", "asrp_core.cli"]
    if archive is not None:
        # Keep the CLI, start callback, result publisher and mailbox real. Replace only the solve.
        entry = ["-c", """
import runpy, sys
from pathlib import Path
from asrp_core import cli, doctor, simulate
stand_in = runpy.run_path(sys.argv[1])["archive_instead_of_solving"]
doctor.febio_exe = lambda: None
simulate.run_scene = stand_in(Path(sys.argv[2]))
raise SystemExit(cli.main(sys.argv[3:]))
""", str(Path(__file__).resolve()), str(archive)]
        env["PYTHONPATH"] += os.pathsep + str(REPO / "tests")
    return subprocess.run([sys.executable, "-B", *entry, *map(str, args)], cwd=work, env=env,
                          input=stdin, capture_output=True, timeout=12)


def json_line(raw):
    assert raw.endswith(b"\n") and b"\r" not in raw and raw.count(b"\n") == 1, raw
    value = strict_loads(raw)
    assert type(value) is dict
    return value


def success(proc):
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    return json_line(proc.stdout)


def refusal(proc, code, at=None, expected=None, actual=None):
    assert proc.returncode == (2 if code == "usage" else 1), (proc.stdout, proc.stderr)
    assert proc.stdout == b""
    error = json_line(proc.stderr)
    assert type(error["message"]) is str
    assert canonical(error) == canonical(dict(code=code, message=error["message"], at=at,
                                               expected=expected, actual=actual))


def surface(oid):
    return f"surface.{oid}.rest"


def geometry(path):
    rows, faces = [], []
    for line in path.read_text(encoding="utf-8").splitlines():
        tag, *values = line.split() or [""]
        if tag == "v":
            rows.append(list(map(float, values[:3])))
        elif tag == "f":
            faces.append([int(i.split("/")[0]) - 1 for i in values])
    return rows, faces


def fingerprint(rows, faces):
    data = b"ASRP-REST-1\0" + struct.pack("<Q", len(rows))
    data += b"".join(struct.pack("<3d", *(x or 0.0 for x in row)) for row in rows)
    data += struct.pack("<Q", len(faces))
    data += b"".join(struct.pack(f"<{len(face) + 1}Q", len(face), *face) for face in faces)
    return sha(data)


def file_ref(path, fmt, data):
    return dict(path=path, format=fmt, bytes=len(data), sha256=sha(data))


def write(root, path, data):
    target = root / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    return target


@pytest.fixture(scope="module")
def s1_store(tmp_path_factory):
    work = tmp_path_factory.mktemp("s")
    store = work / "store"
    imported = success(cli(work, "scene", "import-v1", S1, "--store", store))
    return work, store, imported


def warnings(value):
    assert type(value) is list and all(type(item) is str for item in value)
    return value


def check_event(store, reply, revision, *, parent=None, note=None):
    event_id = reply["event_id"]
    assert is_uuid4(event_id)
    want = dict(store_id=reply["store_id"], revision=revision, event_id=event_id,
                warnings=warnings(reply["warnings"]))
    assert want["warnings"] == sorted(want["warnings"])
    raw = (store / "history" / f"{event_id}.json").read_bytes()
    event = strict_loads(raw)
    stamp = event["time_utc"]
    assert RFC3339_UTC.fullmatch(stamp) and datetime.fromisoformat(stamp).utcoffset() == timedelta(0)
    source = event["source_hint"]
    if parent is None:
        assert type(source) is str and Path(source).resolve() == S1 / "scene.json"
    assert raw == canonical(dict(
        event_id=event_id, action="import_v1" if parent is None else "edit", parent_revision=parent,
        revision=revision, time_utc=stamp, actor=None, note=note, warnings=want["warnings"],
        source_hint=source if parent is None else None,
        source_json_sha256=sha((S1 / "scene.json").read_bytes()) if parent is None else None,
    ))
    if parent is not None:
        want["parent_revision"] = parent
    assert canonical(reply) == canonical(want)


def test_store_format(s1_store):
    _, store, reply = s1_store
    sid = reply["store_id"]
    assert is_uuid4(sid)
    expected = manifest(S1, S1_INVENTORY)
    revision = sha(expected)
    assert (len(expected), revision) == (1604, "dc84936c4a28aeb2c76ffa4cbe7c0f23178764043ecc2915a94000ba60b35c8b")
    scene = (S1 / "scene.json").read_bytes()
    assert (len(scene), sha(scene)) == (4807, "f690fbe755c9a566179f260fa1f053806faea12d5e7222b093e68230958e00c3")
    changed = json.loads(expected) | {"scene": blob(scene + b" ", "scene_declaration", "asrp-scene/1")}
    assert sha(canonical(changed)) != revision
    sample = canonical({"z": "\u5507", "a": [1.0, -0.0, 1e-7]})
    assert sample.hex() == "7b2261223a5b312e302c2d302e302c31652d30375d2c227a223a22e59487227d"
    assert sha(sample) == "f1f8e063bb66587b3c3c856afea428c8c135d8e72fa3dd8c6a1ccb209af2f22a"
    assert canonical(1) != canonical(1.0)

    paths = {
        "store.json": canonical(dict(format="asrp-store/1", store_id=sid)),
        f"scenes/{revision}/scene.json": expected,
    }
    for name in ("scene.json", *S1_INVENTORY):
        raw = (S1 / name).read_bytes()
        paths[f"blobs/{sha(raw)}"] = raw
    observed = {p.relative_to(store).as_posix() for p in store.rglob("*")
                if p.is_file() and p.relative_to(store).parts[0] != ".stage"}
    assert observed == {*paths, f"history/{reply['event_id']}.json", ".writer.lock"}
    assert (store / ".writer.lock").stat().st_size == 0  # T-45: the file stays; the OS lock on it is what holds
    for path, data in paths.items():
        assert (store / path).read_bytes() == data, path
    check_event(store, reply, revision)


def pc2(rows):
    flat = [x for frame in rows for row in frame for x in row]
    return struct.pack("<12siiffi", b"POINTCACHE2\0", 1, len(rows[0]), 0.0, 1.0, len(rows)) + struct.pack(
        f"<{len(flat)}f", *flat)


@pytest.fixture(scope="module")
def bound_source(tmp_path_factory):
    work = tmp_path_factory.mktemp("b")
    source = work / "source"
    tree = json.loads((S1 / "scene.json").read_bytes())
    vertices, _ = geometry(S1 / "tissue.obj")
    skin = canonical(dict(format="asrp-skin/1", names=["tip"], rest_world=[IDENTITY], bind_pre=[IDENTITY],
                          geom=IDENTITY, weights=[[[0, 1.0]]] * len(vertices)))
    write(source, "weights.json", skin)
    tree["landmarks"] = dict(names=["tip"], rest_positions_mm=[[0.0, 0.0, 0.0]],
                             weights=dict(path="weights.json", sha256=sha(skin)), note="Synthetic binding")
    tree["drivers"].append(dict(name="half", blend=dict(of="jaw_hinge", factor=dict(value=0.5, source="ours"))))
    tree["anchors"] = [dict(name="pin", driver="half")]
    tree["attachments"].append({
        "name": "pin_edge", "from": "tissue", "to": "pin", "kind": "spring",
        "stiffness": dict(value=1.0, source="ours"), "weights": [[3, 0.0], [2, 0.5]],
    })
    tree["simplifications"] = ["Fixed skull", "Single tissue"]
    tree["soft_tissues"][0]["material"]["E_mpa"]["extension"] = {"z": "\u5507", "a": [1.0, -0.0, 1e-7]}
    for name in S1_INVENTORY:
        raw = (S1 / name).read_bytes()
        if name == "jaw.obj":
            raw = raw.replace(b"v 0.0 0.0 -5.0", b"v -0.0 0.0 -5.0", 1)
            jaw = tree["bones"][1]
            jaw["mesh"]["sha256"] = jaw["source_obj"]["sha256"] = sha(raw)
        write(source, name, raw)
    write(source, "scene.json", canonical(tree))
    inventory = S1_INVENTORY | {"weights.json": ("landmark_binding", "asrp-skin/1")}
    store = work / "store"
    reply = success(cli(work, "scene", "import-v1", source, "--store", store))
    expected = manifest(source, inventory)
    assert reply["revision"] == sha(expected)
    return work, source, store, reply["store_id"], expected


def test_scene_view_format(bound_source):
    work, source, store, sid, revision_bytes = bound_source
    revision = sha(revision_bytes)
    view = success(cli(work, "scene", "inspect", revision, "--store", store, "--expect-store-id", sid))
    tree = json.loads((source / "scene.json").read_bytes())
    raw = (source / "tissue_tet.json").read_bytes()
    tet = json.loads(raw)
    content = sha(b"".join(struct.pack("<3d", *row) for row in tet["nodes"])
                  + b"".join(struct.pack("<4q", *row) for row in tet["tets"]))
    assert (len(raw), sha(raw), content) == (
        5002, "3f44da1fa34bbf8549f0305c2860d62c32ed2b47ca99acff2a5c80c2a9f38600",
        "55e30fcd7526f091f326460fb4a15c1dc300b09080f0dab4fe6f1d35904994c7")
    assert content == tet["content_sha256"] == tree["soft_tissues"][0]["tet_mesh"]["content_sha256"]
    tet_view = dict(kind="fine", nodes=len(tet["nodes"]), tets=len(tet["tets"]), blob_sha256=sha(raw),
                    content_sha256=content)
    objects = [
        dict(id=oid, role=oid.split(".")[0], display_name=oid.split(".")[1],
             surface_ids=[surface(oid)] if oid in OBJECTS else [], motion=motion, driver_id=driver, tet=mesh)
        for oid, motion, driver, mesh in [(TISSUE, None, None, tet_view), ("bone.skull", "fixed", None, None),
                                         ("bone.jaw", "prescribed", "driver.jaw_hinge", None),
                                         ("anchor.pin", None, "driver.half", None)]
    ]
    surfaces = []
    for oid, name in MESHES.items():
        rows, faces = geometry(source / name)
        surfaces.append(dict(id=surface(oid), object_id=oid, role="reference_display", vertices_mm=rows,
                             faces=faces, vertex_count=len(rows), reference_sha256=fingerprint(rows, faces)))
    first = surfaces[0]
    assert (first["vertex_count"], len(first["faces"]), first["reference_sha256"]) == (
        58, 112, "b2a2dfd932a121cd1f3c0a3a4c65e2ae16dfe9f97e63db58b0f8b5b2ab96e680")
    assert first["vertices_mm"][:3] == [[0., 0., 0.], [5., 0., 0.], [10., 0., 0.]]

    def param(raw, unit):
        return dict(value=raw["value"], unit=unit, source=raw["source"], note=raw.get("note"))

    def row(oid, field, raw, unit, editable=False):
        return dict(owner_id=oid, field=field, editable=editable, **param(raw, unit))

    material = tree["soft_tissues"][0]["material"]
    params = [row(TISSUE, f"material.{key}", material[key], unit, True) for key, unit in
              [("E_mpa", "MPa"), ("nu", "1"), ("density_t_per_mm3", "t/mm\u00b3")]]
    params.extend(row("bone." + bone["name"], "mass_t", bone["mass_t"], "t") for bone in tree["bones"])
    params.extend(row("scene", f"{section}.{key}", tree[section][key], unit, key == "damping")
                  for section, key, unit in [
                      ("units", "mm_per_scene_unit", "mm"), ("units", "physics_length_scale", "1"),
                      ("solver", "fps", "fps"), ("solver", "substeps_per_frame", "1"),
                      ("solver", "damping", "s\u207b\u00b9"), ("solver", "gravity_mm_per_s2", "mm/s\u00b2")])
    params.append(row("driver.half", "blend.factor", tree["drivers"][1]["blend"]["factor"], "1"))
    for name, value, unit in [("numerical_damping_rhoi", 0.0, "1"), ("motion_between_frames", "linear", None)]:
        field = "solver." + name
        note = next(r["note"] for r in view["parameters"] if r["field"] == field)
        assert type(note) is str
        params.append(row("scene", field, dict(value=value, source="ours", note=note), unit))
    edges = []
    for edge in tree["attachments"]:
        name = edge["name"]
        target = "anchor.pin" if edge["to"] == "pin" else "bone." + edge["to"]
        stiffness = edge["stiffness"]
        params.append(row("attachment." + name, "stiffness", stiffness, "N/mm"))
        edges.append(dict(id="attachment." + name, display_name=name, source_object_id=TISSUE,
                          source_surface_id=surface(TISSUE), target_object_id=target,
                          target_surface_id=surface(target) if target in OBJECTS else None, kind=edge["kind"],
                          stiffness=param(stiffness, "N/mm"), participants=[p for p in edge["weights"] if p[1] > 0]))
    drivers = [
        dict(id="driver.jaw_hinge", display_name="jaw_hinge", hinge=tree["drivers"][0]["hinge"],
             blend=None, absent_means_rest=False),
        dict(id="driver.half", display_name="half", hinge=None,
             blend=dict(of="driver.jaw_hinge", factor=0.5, relative_to=None), absent_means_rest=False),
    ]
    lm = tree["landmarks"]
    landmark = dict(id="landmarks." + TISSUE, object_id=TISSUE, surface_id=surface(TISSUE), names=lm["names"],
                    rest_positions_mm=lm["rest_positions_mm"], binding_sha256=lm["weights"]["sha256"], note=lm["note"])
    assert canonical(view) == canonical(dict(
        format="asrp-scene-view/1", store_id=sid, revision=revision, source_format="asrp-scene/1",
        coordinates=COORDINATES, objects=objects, surfaces=surfaces, attachments=edges, drivers=drivers,
        parameters=sorted(params, key=lambda p: (p["owner_id"], p["field"])),
        landmark_groups=[landmark], simplifications=tree["simplifications"], warnings=warnings(view["warnings"])))


def test_scene_patch_format(bound_source):
    work, source, store, sid, base = bound_source
    parent = sha(base)
    label, note = "\u4e0b\u988c", "\u6750\u6599\u5b9e\u9a8c"
    rename = dict(op="rename", id="bone.jaw", display_name=label)
    material = dict(op="set_material", id=TISSUE, field="E_mpa", value=0.03)
    damping = dict(op="set_mass_damping", value=0)  # Same magnitude as S1's 0.0, a different JSON number type.
    patch = dict(format="asrp-scene-patch/1", ops=[rename, material, damping], note=note)

    def edit(value):
        return cli(work, "scene", "edit", parent, "--store", store, "--expect-store-id", sid,
                   "--patch", "-", stdin=canonical(value))

    tree = json.loads((source / "scene.json").read_bytes())
    for param, op in [(tree["soft_tissues"][0]["material"]["E_mpa"], material), (tree["solver"]["damping"], damping)]:
        param.update(value=op["value"], source="ours")
        del param["note"]
    decl = (json.dumps(tree, indent=2, ensure_ascii=False, allow_nan=False) + "\n").encode()
    child = json.loads(base)
    child["scene"] = blob(decl, "scene_declaration", "asrp-scene/1")
    next(row for row in child["entities"] if row["id"] == "bone.jaw")["display_name"] = label
    revision = sha(canonical(child))
    reply = success(edit(patch))
    assert reply["store_id"] == sid
    check_event(store, reply, revision, parent=parent, note=note)
    assert (store / "scenes" / revision / "scene.json").read_bytes() == canonical(child)
    assert (store / "blobs" / sha(decl)).read_bytes() == decl
    check_event(store, success(edit({"format": patch["format"], "ops": list(reversed(patch["ops"]))})),
                revision, parent=parent)

    before = set(store.rglob("*.json"))
    bad_patches = [
        (patch | {"format": "asrp-scene-patch/2"}, "unsupported_format"),
        ({k: v for k, v in patch.items() if k != "format"}, "invalid"),
        (patch | {"extra": True}, "invalid"),
        (patch | {"ops": rename}, "invalid"),
        ({k: v for k, v in patch.items() if k != "ops"}, "invalid"),
        (patch | {"note": 1}, "invalid"),
        (patch | {"ops": [rename | {"extra": 1}]}, "invalid"),
        (patch | {"ops": [rename | {"display_name": 1}]}, "invalid"),
        (patch | {"ops": [dict(op="rename", id="bone.jaw")]}, "invalid"),
        (patch | {"ops": [material | {"extra": 1}]}, "invalid"),
        (patch | {"ops": [material | {"field": 1}]}, "invalid"),
        (patch | {"ops": [dict(op="set_material", id=TISSUE, value=0.03)]}, "invalid"),
        (patch | {"ops": [damping | {"extra": 1}]}, "invalid"),
        (patch | {"ops": [damping | {"value": True}]}, "invalid"),
        (patch | {"ops": [damping | {"value": 10**400}]}, "invalid"),
        (patch | {"ops": [dict(op="set_mass_damping")]}, "invalid"),
    ]
    with ThreadPoolExecutor(max_workers=4) as pool:
        replies = list(pool.map(edit, (bad for bad, _ in bad_patches)))
    for (bad, code), proc in zip(bad_patches, replies):
        assert proc.returncode == 1 and proc.stdout == b"", (bad, proc.stdout, proc.stderr)
        assert json_line(proc.stderr)["code"] == code, bad
    assert set(store.rglob("*.json")) == before


def test_scene_view_distinguishes_literal_dot(s1_store, tmp_path):
    work, store, sample = s1_store
    view = success(cli(work, "scene", "inspect", sample["revision"], "--store", store,
                       "--expect-store-id", sample["store_id"]))
    # The original rows pinned in test_scene_view_format, without its synthetic pin and blend.
    assert [(row["owner_id"], row["field"]) for row in view["parameters"]] == [
        ("attachment.tissue_on_jaw", "stiffness"),
        ("attachment.tissue_on_skull", "stiffness"),
        ("bone.jaw", "mass_t"),
        ("bone.skull", "mass_t"),
        ("scene", "solver.damping"),
        ("scene", "solver.fps"),
        ("scene", "solver.gravity_mm_per_s2"),
        ("scene", "solver.motion_between_frames"),
        ("scene", "solver.numerical_damping_rhoi"),
        ("scene", "solver.substeps_per_frame"),
        ("scene", "units.mm_per_scene_unit"),
        ("scene", "units.physics_length_scale"),
        (TISSUE, "material.E_mpa"),
        (TISSUE, "material.density_t_per_mm3"),
        (TISSUE, "material.nu"),
    ]

    source = copy_s1(tmp_path / "source")
    tree = strict_loads((source / "scene.json").read_bytes())
    tissue = tree["soft_tissues"][0]
    field = "material.E_mpa"
    unknown = dict(value=0.07, source="ours", note="Unknown parameter")
    tissue[field] = unknown
    write(source, "scene.json", canonical(tree))
    store = tmp_path / "store"
    imported = success(cli(tmp_path, "scene", "import-v1", source, "--store", store))
    base = imported["revision"]
    store_args = ("--store", store, "--expect-store-id", imported["store_id"])

    def material_rows(revision):
        view = success(cli(tmp_path, "scene", "inspect", revision, *store_args))
        return [(row["field"], row["value"], row["editable"]) for row in view["parameters"]
                if row["owner_id"] == TISSUE and row["field"] not in ("material.density_t_per_mm3", "material.nu")]

    before = material_rows(base)
    patch = dict(format="asrp-scene-patch/1", ops=[dict(op="set_material", id=TISSUE, field="E_mpa", value=0.03)])
    edited = success(cli(tmp_path, "scene", "edit", base, *store_args, "--patch", "-", stdin=canonical(patch)))
    child = edited["revision"]
    child_manifest = strict_loads((store / "scenes" / child / "scene.json").read_bytes())
    child_scene = (store / "blobs" / child_manifest["scene"]["sha256"]).read_bytes()
    tissue["material"]["E_mpa"] = dict(value=0.03, source="ours")
    assert canonical(strict_loads(child_scene)) == canonical(tree)
    escaped = r"material\.E_mpa"
    after = material_rows(child)
    assert before == [(field, 0.02, True), (escaped, unknown["value"], False)]
    assert after == [(field, 0.03, True), (escaped, unknown["value"], False)]


def archive_instead_of_solving(seed):
    def finish(scene, motion, runs, _exe, _name, _show, _cancel, _timeout, _threads, on_start, *, revision_inputs):
        for path, name in [(scene, "scene.json"), (motion, "trajectory.json"),
                           *((scene.parent / name, name) for name in revision_inputs)]:
            assert path.read_bytes() == (seed / name).read_bytes()
        run = runs / "run"
        run.mkdir(parents=True)
        on_start(run)
        shutil.copytree(seed, run, dirs_exist_ok=True)
        report = json.loads((seed / "run_report.json").read_bytes())
        return SimpleNamespace(status="complete", passed=True, run_dir=run, report=report)

    return finish


@pytest.fixture(scope="module")
def run_case(bound_source):
    work, source, store, sid, revision_bytes = bound_source
    revision = sha(revision_bytes)
    seed = work / "seed"
    shutil.copytree(source, seed)
    moved = IDENTITY.copy()
    moved[11] = 2.0
    motion = dict(format_version="asrp-trajectory/1", fps=30, frames=2, drivers={"jaw_hinge": [IDENTITY, moved]},
                  landmarks=dict(names=["tip"], translations_mm=[[[0.0, 0.0, 0.0]], [[0.0, 0.0, 3.0]]]))
    motion_path = write(seed, "trajectory.json", canonical(motion))
    model = b'<febio_spec version="4.0"/>'
    write(seed, "model.feb", model)
    rows, faces = geometry(seed / "tissue.obj")
    physics = [rows, [[x, y, z + (2.00000003 if i == 1 else 2.0)] for i, (x, y, z) in enumerate(rows)]]
    final = [rows, [[x, y, z + 3.0] for x, y, z in physics[1]]]
    shape = [2, len(rows), 3]
    inputs = {"scene.json": "asrp-scene/1", "trajectory.json": "asrp-trajectory/1", "model.feb": "feb",
              "tissue_tet.json": "asrp-tetmesh/1", "weights.json": "asrp-skin/1",
              **dict.fromkeys(MESHES.values(), "obj")}
    caches = {"physics": "playback.pc2", "final": "playback_final.pc2"}
    outputs = {"playback.json": "asrp-playback/1", "run_report.json": "asrp-run-report/1",
               "physics/positions.json": "asrp-positions/2", "physics/positions.npy": "npy"}
    for layer, frames in [("physics", physics), ("final", final)]:
        header, array, cache = f"{layer}/display.json", f"{layer}/display.npy", caches[layer]
        write(seed, cache, pc2(frames))
        write(seed, header, canonical(dict(format="asrp-display/2", fps=30, units="mm", frames=2,
                                           vertex_count=len(rows), mesh="tissue.obj", array="display.npy", shape=shape)))
        np.save(seed / array, np.array(frames, dtype="<f8"), allow_pickle=False)
        outputs.update({header: "asrp-display/2", array: "npy", cache: "pc2/1"})

    vertices = json.loads((seed / "tissue_tet.json").read_bytes())["nodes"]
    np.save(seed / "physics/positions.npy", np.array([vertices], dtype="<f8"), allow_pickle=False)
    write(seed, "physics/positions.json", canonical(dict(
        format="asrp-positions/2", units="mm", times_s=[1 / 30], node_ids=list(range(1, len(vertices) + 1)),
        array="positions.npy", shape=[1, len(vertices), 3])))
    write(seed, "playback.json", canonical(dict(
        format="asrp-playback/1", units="mm", fps=30, frame_count=2, vertices=rows, faces=faces, node_ids=None,
        materials=["tissue"], face_materials=[0] * len(faces), cache=caches["physics"], versions=caches,
        source=dict(feb="model.feb", surface="tissue.obj", feb_sha256=sha(model)))))
    run_id = "synthetic"
    write(seed, "run_report.json", canonical(dict(
        format="asrp-run-report/1", run_id=run_id, status="complete", passed=True, frames=2, timing={},
        checks={"a": dict(passed=True, name="Synthetic evidence", message="Handwritten archive")},
        generator=dict(physics_length_scale_k=1.0, febio_nodes={"tissue": len(vertices)}, tets=0, hard_nodes=0,
                       springs=0, display_max_distance_mm=0., max_distance_limit_mm=0., groups=[]),
        landmark_layer=dict(applied=True, landmarks_moved=1, max_translation_mm=3.0,
                            max_final_minus_physics_mm=3.0, frame=1))))
    files = {path: file_ref(path, fmt, (seed / path).read_bytes()) for path, fmt in (inputs | outputs).items()}
    records = {path: {k: files[path][k] for k in ("bytes", "sha256")} for path in files}
    software = {"asrp": "test"}
    prov = canonical(dict(format="asrp-provenance/1", run_id=run_id, mode="generated", status="complete",
                          software=software, inputs={p: records[p] for p in inputs},
                          outputs={p: records[p] for p in outputs}))
    write(seed, "provenance.json", prov)
    files["provenance.json"] = file_ref("provenance.json", "asrp-provenance/1", prov)

    surfaces, streams = [], []
    for oid, path in MESHES.items():
        surfaces.append(dict(object_id=oid, surface_id=surface(oid), order_scope="archived_reference",
                             reference_sha256=fingerprint(*geometry(seed / path)), rest=files[path]))
        for layer, producer, reason in [("physics", "v1.embed", "legacy_no_vertex_array"),
                                        ("final", "v1.landmark_skinning", "no_display_postprocess")]:
            available = oid == TISSUE
            streams.append(dict(
                object_id=oid, surface_id=surface(oid), layer=layer, available=available,
                reason=None if available else reason, producer=producer if available else None,
                header=files[f"{layer}/display.json"] if available else None,
                array=files[f"{layer}/display.npy"] if available else None, dtype="float64" if available else None,
                shape=shape if available else None, first_row=0 if available else None))
    old = dict(
        format="asrp-results/1", coordinates=COORDINATES, timeline=TIMELINE,
        subject=dict(kind="legacy_run", id="legacy-run." + sha(prov), recorded_run_id=run_id, session_id=None,
                     state_id=None, parent_state_id=None, build_id=None, absent_reason="not_recorded_by_v1",
                     continuable=False),
        scene=dict(store_id=None, revision=revision, verification="archived_v1"),
        producer=dict(adapter="asrp-legacy-results/1", software=software),
        status=dict(execution="complete", plausibility_passed=True, verification_scope="archived_reference", warnings=[]),
        evidence=[files[p] for p in sorted(files)], surfaces=surfaces, streams=streams,
        rigid_tracks=[dict(object_id=oid, surface_id=surface(oid), producer="v1.driver_motion",
                           transforms=[IDENTITY, second]) for oid, second in [("bone.skull", IDENTITY), ("bone.jaw", moved)]],
    )
    owner = write(work, "Owner.blend", b"").as_posix()
    request = dict(job_id=str(uuid4()), document_id=str(uuid4()), binding_id=str(uuid4()), owner_file=owner,
                   store_id=sid, revision=revision, session_id=None, parent_state_id=None, target="files",
                   trajectory_sha256=sha(canonical(motion)))
    bindings = {
        "results-required.json": dict(format="asrp-results-required/1"),
        "scene-binding.json": dict(
            format="asrp-run-binding/1", store_id=sid, revision=revision, scene_input_sha256=files["scene.json"]["sha256"],
            display_names={row["id"]: row["display_name"] for row in json.loads(revision_bytes)["entities"]}),
        "job-binding.json": dict(format="asrp-run-job/1", job_id=request["job_id"], request_sha256=sha(canonical(request))),
    }
    runs = work / "runs"
    request_path = write(work, "request.json", (json.dumps(request, indent=2) + "\n").encode())
    proc = cli(work, "run", revision, motion_path, "--store", store, "--expect-store-id", sid,
               "--job", request_path, "--runs-dir", runs, archive=seed)
    for path in ("scene-binding.json", "job-binding.json"):
        member = runs / "run" / path
        data = member.read_bytes() if member.is_file() else b""
        files[path] = file_ref(path, bindings[path]["format"], data)
    published = old | dict(scene=dict(store_id=sid, revision=revision, verification="bound_revision"),
                           evidence=[files[p] for p in sorted(files)])
    return SimpleNamespace(work=work, store=store, run=runs / "run", seed=seed, proc=proc, request=request,
                           bindings=bindings, old=old, published=published, final=final)


def test_results_manifest_format(run_case):
    c = run_case
    raw = canonical(c.published)
    assert c.proc.returncode == 0, (c.proc.stdout, c.proc.stderr)
    assert (c.run / "results.json").read_bytes() == raw
    for target, expected in [(c.run / "results.json", c.published), (c.seed, c.old)]:
        reply = success(cli(c.work, "results", "inspect", target, "--expect-sha256", sha(canonical(expected))))
        assert canonical(reply) == canonical(expected)


def test_archived_display_format_independent_of_writer(run_case, tmp_path, monkeypatch):
    from asrp_core import results, simulate
    from asrp_core.revision_store import RevisionError

    expected = canonical(run_case.old)
    # Use the same reader as the CLI in process so monkeypatch can change the writer's constant.
    baseline = results.inspect(run_case.seed)
    assert (canonical(baseline.manifest), baseline.sha256) == (expected, sha(expected))

    wrong_archive = tmp_path / "wrong"
    shutil.copytree(run_case.seed, wrong_archive)
    path = "physics/display.json"
    later_format = "asrp-display/3"
    header = strict_loads((wrong_archive / path).read_bytes())
    wrong_header = canonical(header | {"format": later_format})
    write(wrong_archive, path, wrong_header)
    prov = strict_loads((wrong_archive / "provenance.json").read_bytes())
    prov["outputs"][path] = dict(bytes=len(wrong_header), sha256=sha(wrong_header))
    write(wrong_archive, "provenance.json", canonical(prov))

    monkeypatch.setattr(simulate, "DISPLAY_FORMAT", later_format)
    archived = results.inspect(run_case.seed)
    assert (canonical(archived.manifest), archived.sha256) == (expected, sha(expected))
    with pytest.raises(RevisionError) as refused:
        results.inspect(wrong_archive)
    details = refused.value.details
    assert (details["code"], details["at"], details["expected"], details["actual"]) == (
        "unsupported_format", f"{path}#/format", "asrp-display/2", later_format)


def test_bundle_manifest_format(tmp_path):
    rows = [[0., 0., 0.], [1., 0., 0.], [1., 1., 0.], [0., 1., 0.]]
    faces = [[0, 1, 2], [0, 2, 3]]
    lifted = rows[:2] + [[1., 1., 2.]] + rows[3:]
    cache = pc2([rows, lifted])
    playback = canonical(dict(format="asrp-playback/1", units="mm", fps=30, frame_count=2,
                              vertices=rows, faces=faces, cache="playback.pc2"))
    write(tmp_path, "playback.json", playback)
    write(tmp_path, "playback.pc2", cache)
    rest = file_ref("playback.json", "asrp-playback/1", playback)
    array = file_ref("playback.pc2", "pc2/1", cache)
    oid, fid = "bundle.object", "bundle.surface"
    stream = dict(object_id=oid, surface_id=fid, layer="physics", available=True, reason=None, producer="legacy.pc2",
                  header=rest, array=array, dtype="float32", shape=[2, 4, 3], first_row=0)
    reply = success(cli(tmp_path, "results", "inspect", tmp_path))
    expected = dict(
        format="asrp-results/1", coordinates=COORDINATES, timeline=TIMELINE,
        subject=dict(kind="legacy_bundle", id="legacy-bundle." + sha(canonical([rest, array])), recorded_run_id=None,
                     session_id=None, state_id=None, parent_state_id=None, build_id=None,
                     absent_reason="not_recorded_by_v1", continuable=False),
        scene=dict(store_id=None, revision=None, verification="unavailable"),
        producer=dict(adapter="asrp-legacy-results/1", software=None), evidence=[rest, array], rigid_tracks=[],
        status=dict(execution="unknown", plausibility_passed=None, verification_scope="bundle_only",
                    warnings=warnings(reply["status"]["warnings"])),
        surfaces=[dict(object_id=oid, surface_id=fid, order_scope="bundle_only", rest=rest,
                       reference_sha256=fingerprint(rows, faces))],
        streams=[stream, stream | dict(layer="final", available=False, reason="package_declares_no_final_layer",
                                      producer=None, header=None, array=None, dtype=None, shape=None, first_row=None)])
    assert canonical(reply) == canonical(expected)


def test_run_bindings_format(run_case):
    c = run_case
    for name, value in c.bindings.items():
        assert canonical(strict_loads((c.run / name).read_bytes())) == canonical(value), name
    pending = c.work / "pending"
    write(pending, "results-required.json", canonical(c.bindings["results-required.json"]))
    refusal(cli(c.work, "results", "inspect", pending), "missing", "results-required.json")


def test_playback_export_format(run_case):
    c = run_case
    out = c.work / "out"
    h = sha(canonical(c.published))
    reply = success(cli(c.work, "results", "export-playback", c.run / "results.json", "--object", TISSUE,
                        "--surface", surface(TISSUE), "--layer", "final", "--out", out, "--expect-sha256", h))
    rows, faces = geometry(c.seed / "tissue.obj")
    cache = pc2(c.final)
    expected = dict(
        format="asrp-playback/2", results_sha256=h, subject_kind="legacy_run", subject_id=c.old["subject"]["id"],
        store_id=c.request["store_id"], revision=c.request["revision"], object_id=TISSUE, surface_id=surface(TISSUE),
        layer="final", producer="v1.landmark_skinning", order_scope="archived_reference",
        reference_sha256=fingerprint(rows, faces), vertices_mm=rows, faces=faces, coordinates=COORDINATES,
        source_array_sha256=sha((c.seed / "final/display.npy").read_bytes()), shape=[2, len(rows), 3],
        cache=file_ref("playback.pc2", "pc2/1", cache), **TIMELINE)
    assert {p.name for p in out.iterdir()} == {"playback.json", "playback.pc2"}
    assert canonical(strict_loads((out / "playback.json").read_bytes())) == canonical(expected)
    raw = (out / "playback.pc2").read_bytes()
    assert raw == cache
    assert struct.unpack_from("<3f", raw, 32 + 12 * (len(rows) + 2)) == (10.0, 0.0, 5.0)
    assert canonical(reply) == canonical(dict(manifest="playback.json", receipt_sha256=sha(canonical(expected)),
                                              results_sha256=h))


def test_job_record_and_listing_format(run_case):
    c = run_case
    r = c.request
    want = dict(format="asrp-job/1", request=r, status="complete", run_hint="../runs/run",
                results_sha256=sha(canonical(c.published)), diagnostic=None)
    assert canonical(strict_loads((c.store / "jobs" / f"{r['job_id']}.json").read_bytes())) == canonical(want)
    failed = want | dict(request=r | {"job_id": str(uuid4())}, status="failed", run_hint=None,
                         results_sha256=None, diagnostic="Synthetic failure")
    write(c.store, f"jobs/{failed['request']['job_id']}.json", canonical(failed))
    unreadable = sorted(str(uuid4()) for _ in range(2))
    for job_id in reversed(unreadable):
        write(c.store, f"jobs/{job_id}.json", canonical({"format": "asrp-job/2"}))
    reply = success(cli(c.work, "jobs", "list", "--store", c.store, "--expect-store-id", r["store_id"],
                        "--document", r["document_id"], "--binding", r["binding_id"], "--owner-file", r["owner_file"]))
    jobs = sorted([want, failed], key=lambda job: job["request"]["job_id"])
    assert canonical(reply) == canonical(dict(jobs=jobs, unreadable=unreadable))


def test_refusal_format(s1_store, tmp_path):
    _, store, r = s1_store
    refusal(cli(tmp_path, "scene", "inspect"), "usage")
    missing = tmp_path / "missing"
    refusal(cli(tmp_path, "results", "inspect", missing), "missing", str(missing))
    wrong = str(uuid4())
    refusal(cli(tmp_path, "scene", "inspect", r["revision"], "--store", store, "--expect-store-id", wrong),
            "store_mismatch", str(store / "store.json"), wrong, r["store_id"])
