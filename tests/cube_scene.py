"""Small box scenes with textbook answers for the generator's tests (T-06a, docs/07 section 2).

`write` puts a complete asrp-scene/1 folder on disk: a box of soft tissue cut into tets (each hex of a
grid split into six, positively oriented), its boundary as the display mesh (optionally with some
vertices pushed outward, so that they lie outside every tet), a fixed bone "skull", a bone "plate" that
follows driver "plate_drive", and the attachments asked for. `motion` writes the trajectory.
"""

import itertools
import json
from pathlib import Path
from uuid import uuid4

import c02_support as c
import numpy as np
from t45_bundle import rest_sha256

from asrp_core import scene, tetmesh, trajectory

DRIVER = "plate_drive"


def box(size, cells):
    """Nodes (n, 3) and positive tets of a box [0, size] split into cells[0] x cells[1] x cells[2] hexes."""
    nx, ny, nz = cells
    ids = {}
    nodes = []
    for k in range(nz + 1):
        for j in range(ny + 1):
            for i in range(nx + 1):
                ids[i, j, k] = len(nodes)
                nodes.append([size[0] * i / nx, size[1] * j / ny, size[2] * k / nz])
    nodes = np.array(nodes, dtype=float)
    tets = []
    for i, j, k in itertools.product(range(nx), range(ny), range(nz)):
        for axes in itertools.permutations(range(3)):
            corner, tet = [0, 0, 0], [ids[i, j, k]]
            for axis in axes:
                corner[axis] = 1
                tet.append(ids[i + corner[0], j + corner[1], k + corner[2]])
            if tetmesh.signed_volumes(nodes, np.array([tet]))[0] < 0:
                tet[1], tet[2] = tet[2], tet[1]
            tets.append(tet)
    return nodes, np.array(tets, dtype=np.int64)


def _obj(path: Path, vertices, faces) -> None:
    lines = [f"v {float(x)!r} {float(y)!r} {float(z)!r}" for x, y, z in vertices]
    lines += ["f " + " ".join(str(int(i) + 1) for i in f) for f in faces]
    path.write_text("\n".join(lines) + "\n", encoding="ascii", newline="\n")


def write(folder: Path, *, size=(10.0, 10.0, 10.0), cells=(4, 4, 4), E=0.015, nu=0.45, density=1.06e-9,
          gravity=(0.0, 0.0, -9810.0), k=1.0, write_k=True, hinge=((5.0, -10.0, 10.0), (1.0, 0.0, 0.0)),
          attachments=(), push=None, fps=30, unused_node=False) -> dict:
    """attachments: [(name, target "skull" | "plate", kind, stiffness or None, select(vertices) -> indices)].
    push: {display vertex index: outward offset vector}. unused_node: add a tet-mesh node no tet uses.
    Returns the display vertices, the tet mesh and the scene path."""
    geometry = cube_mesh(folder, size=size, cells=cells, push=push, unused_node=unused_node)
    nodes, tets, display = (geometry[key] for key in ("nodes", "tets", "display"))
    sha, content = geometry["obj_sha"], geometry["tet_sha"]
    for bone in ("skull", "plate"):
        _obj(folder / f"{bone}.obj", [[0, 0, 0], [1, 0, 0], [0, 1, 0]], [[0, 1, 2]])

    def ours(v, note="test"):
        return scene.Param(v, "ours", note)

    def ref(name):
        return scene.FileRef(name, tetmesh.file_sha256(folder / name))

    atts = []
    for name, target, kind, stiffness, select in attachments:
        atts.append(scene.Attachment(name, "tissue", target, kind, ours(stiffness),
                                     [[int(v), 1.0] for v in select(display)]))
    model = scene.Scene(
        origin={"asset": "test box", "export": "none", "tool": "tests/cube_scene.py", "notes": ""},
        units=scene.Units(ours(1.0), ours(k), "none", physics_length_scale_defaulted=not write_k),
        soft_tissues=[scene.SoftTissue("tissue", ref("tissue.obj"), scene.SourceObj("tissue.obj", sha),
                                       scene.TetRef("tissue_tet.json", content),
                                       scene.Material("neo-Hookean", {"E_mpa": ours(E), "nu": ours(nu),
                                                                      "density_t_per_mm3": ours(density)}))],
        bones=[scene.Bone("skull", ref("skull.obj"), scene.SourceObj("skull.obj", "0"), ours(None), "fixed"),
               scene.Bone("plate", ref("plate.obj"), scene.SourceObj("plate.obj", "0"), ours(None), "prescribed", DRIVER)],
        drivers=[scene.Driver(DRIVER, None if hinge is None else scene.Hinge(list(hinge[0]), list(hinge[1]), "ours"))],
        attachments=atts,
        landmarks=None,
        solver=scene.Solver("dynamic", ours(fps), ours(1), ours(0.0), ours(list(gravity))),
    )
    scene.write(folder / "scene.json", model)
    return {"display": display, "nodes": nodes, "tets": tets, "scene": folder / "scene.json"}


def cube_mesh(folder, *, size=(10.0, 10.0, 10.0), cells=(4, 4, 4), push=None, unused_node=False):
    folder.mkdir(parents=True, exist_ok=True)
    nodes, tets = box(size, cells)
    faces = tetmesh.boundary_faces(tets)
    used = sorted({int(n) for n in faces.ravel()})
    index = {n: i for i, n in enumerate(used)}
    display = nodes[used].copy()
    for v, offset in (push or {}).items():
        display[v] += offset
    faces = [[index[int(n)] for n in f] for f in faces]
    _obj(folder / "tissue.obj", display, faces)
    sha = tetmesh.file_sha256(folder / "tissue.obj")
    saved = np.vstack([nodes, [[50.0, 50.0, 50.0]]]) if unused_node else nodes
    content = tetmesh.save(folder / "tissue_tet.json", tetmesh.TetMesh(saved, tets), {
        "units": "mm", "up_axis": "Z", "axes_from_maya": "none: a test box", "mm_per_scene_unit": 1.0,
        "source": {"path": "tissue.obj", "sha256": sha}, "params": {"tool": "tests/cube_scene.py"}})
    return dict(display=display, nodes=nodes, tets=tets, faces=faces, obj_sha=sha, tet_sha=content,
                tet_path=folder / "tissue_tet.json")


KINDS = dict(objects="object", surfaces="surface", materials="material", drivers="driver",
             attachments="attachment", fibers="fiber")


def fixture_field(value, ref=None, *, handling="legacy_exact"):
    return dict(value=value, source=[ref or {"rule": "synthetic cube fixture"}], handling=[handling])


class LegacyFixture:
    """Write a v2 cube directly. Its synthetic `scene_v1` provenance is only for the `legacy-v1` build profile."""

    def __init__(self, store, mesh, *, k, solver):
        self.store = store
        self.ids = {}
        self.manifest = dict(format_version="asrp-scene/2", source_to_id={}, display_bindings=[],
                             origin={"kind": "scene_v1", "sha256": mesh["tet_sha"]},
                             coordinates=dict(length_unit="mm", up="Z", space="world", vertex_order="source_rows_0_based",
                                              mm_per_scene_unit=fixture_field(1.0), physics_length_scale=fixture_field(k),
                                              axes_from_source="none"),
                             solver={key: fixture_field(solver[key]) for key in ("analysis", "fps", "damping", "gravity_mm_per_s2")},
                             session_defaults={key: fixture_field(solver[key]) for key in
                                               ("substeps_per_frame", "numerical_damping_rhoi", "motion_between_frames")
                                               if key in solver},
                             simplifications=[], warnings=[], **{key: [] for key in KINDS})
        for folder in ("blobs", "scenes", "history"):
            (store / folder).mkdir(parents=True)

    def blob(self, fmt, value):
        data = value if isinstance(value, bytes) else c.canonical(value)
        digest = c.sha(data)
        (self.store / "blobs" / digest).write_bytes(data)
        return dict(format=fmt, bytes=len(data), sha256=digest)

    def add(self, table, group, name, **fields):
        identity = str(uuid4())
        row = dict(id=identity, **fields)
        self.manifest[table].append(row)
        self.manifest["source_to_id"][f"{KINDS[table]}/{group}/{name}"] = identity
        return row

    def driver(self, name, *, pivot=None, axis=None, rest=False, blend=None):
        index = len(self.manifest["drivers"])
        ref = dict(path="scene.json", pointer=f"/drivers/{index}/absent_means_rest", name=name)
        hinge = None if pivot is None else dict(pivot_mm=fixture_field(pivot), axis=fixture_field(axis))
        row = self.add("drivers", "drivers", name, display_name=name, channel=name, hinge=hinge,
                       blend=blend, absent_means_rest=fixture_field(rest, ref))
        return row["id"]

    def object(self, name, role, index, vertices, faces, *, driver=None, tet=None, material=None, motion=None):
        group = "soft_tissues" if role == "tissue" else "bones"
        ref = dict(path="scene.json", pointer=f"/{group}/{index}", name=name)
        fields = {} if motion is None else dict(motion=fixture_field(motion), mass_t=fixture_field(None))
        obj = self.add("objects", group, name, display_name=name, role=role, driver_id=driver,
                       preferred_tet=tet, material_ids=[] if material is None else [material], fields=fields,
                       source=[ref], handling=["legacy_exact"])
        surface = self.add("surfaces", group, name, object_id=obj["id"], vertex_count=len(vertices),
                           face_count=len(faces), reference_sha256=rest_sha256(vertices, faces), source=[ref],
                           mesh=self.blob("asrp-rest-mesh/1", dict(vertices_mm=vertices, faces=faces)),
                           handling=["legacy_exact"])
        obj["surface_id"] = surface["id"]
        self.ids[name] = obj, surface

    def tissue(self, name, mesh, *, E, density):
        ref = dict(path="scene.json", pointer="/soft_tissues/0/material/E_mpa/value", name=name)
        fields = dict(model=fixture_field("neo-Hookean"), E_mpa=fixture_field(E, ref),
                      nu=fixture_field(0.45), density_t_per_mm3=fixture_field(density))
        material = self.add("materials", "soft_tissues", name, fields=fields)
        tet = dict(blob=self.blob("asrp-tetmesh/1", mesh["tet_path"].read_bytes()), content_sha256=mesh["tet_sha"])
        self.object(name, "tissue", 0, mesh["display"].tolist(), mesh["faces"], tet=tet, material=material["id"])

    def attachment(self, name, source, target, kind, stiffness, indices):
        _, surface = self.ids[source]
        body, target_surface = self.ids[target]
        index = len(self.manifest["attachments"])
        ref = dict(path="scene.json", pointer=f"/attachments/{index}", name=name)
        side = dict(status="not_applicable", blob=None, source=[ref], handling=["not_applicable"])
        selected = set(indices)
        dense = [float(i in selected) for i in range(surface["vertex_count"])]
        fingerprint = surface["reference_sha256"]
        blob = self.blob("asrp-weights/1", dict(weights=dense, legacy_order=indices, reference_sha256=fingerprint))
        weights = dict(surface_id=surface["id"], reference_sha256=fingerprint, status="present", blob=blob,
                       default=0.0, listed_count=len(indices), defaulted_count=len(dense) - len(indices),
                       positive_count=len(indices), source=[ref], handling=["legacy_exact", "filled_default"])
        fields = {key: fixture_field(None, ref, handling="not_applicable")
                  for key in ("mode", "correspondence", "maintain_offset", "damping", "envelope")}
        fields.update(kind=fixture_field(kind, ref), stiffness_n_per_mm=fixture_field(stiffness, ref))
        self.add("attachments", "attachments", name, display_name=name, fields=fields, source=[ref],
                 source_surface_id=surface["id"], target_object_id=body["id"], target_surface_id=target_surface["id"],
                 gradient=False, handling=["legacy_exact"], source_weights=weights,
                 target_weights=dict(side, surface_id=target_surface["id"]),
                 envelope_weights=dict(side, surface_id=surface["id"]))

    def binding(self, tissue, names, weights):
        eye = np.eye(4).ravel().tolist()
        rest = [[0.0] * 3 for _ in names]
        skin = dict(format="asrp-skin/1", units="mm", axes="test", convention="column vectors, row by row",
                    mesh=tissue, names=names, rest_world=[eye] * len(names), bind_pre=[eye] * len(names), geom=eye,
                    weights=[[[i, float(w)] for i, w in enumerate(row) if w != 0] for row in weights])
        self.manifest["display_bindings"].append(dict(surface_id=self.ids[tissue][1]["id"],
            blob=self.blob("asrp-skin/1", skin), base="physics", rest_positions_mm=fixture_field(rest),
            source=[{"rule": "synthetic cube fixture"}], handling=["legacy_exact"]))

    def publish(self):
        data = c.canonical(self.manifest)
        revision = c.sha(data)
        scene_dir = self.store / "scenes" / revision
        scene_dir.mkdir()
        (scene_dir / "scene.json").write_bytes(data)
        (self.store / "store.json").write_bytes(c.canonical(dict(format="asrp-store/1", store_id=str(uuid4()))))
        return revision


def motion(folder: Path, transforms, fps=30, name="motion.json", settle=None) -> Path:
    """settle: the trajectory's settle_until_frame (None: not stated, so check (c) is not run)."""
    path = folder / name
    trajectory.write(path, trajectory.Trajectory(fps, len(transforms), {DRIVER: [list(map(float, m)) for m in transforms]},
                                                 "tests/cube_scene.py", settle_until_frame=settle))
    return path


def still(frames: int) -> list:
    return [np.eye(4).ravel().tolist()] * frames


def turn(frames: int, ramp: int, angle: float, pivot, axis) -> list:
    angles = [angle * min(1.0, f / ramp) for f in range(frames)]
    return trajectory.hinge_transforms(pivot, axis, angles)


def shift(frames: int, ramp: int, offset) -> list:
    out = []
    for f in range(frames):
        m = np.eye(4)
        m[:3, 3] = np.asarray(offset, dtype=float) * min(1.0, f / ramp)
        out.append(m.ravel().tolist())
    return out


def report(run_dir: Path) -> dict:
    return json.loads((run_dir / "run_report.json").read_text(encoding="utf-8"))
