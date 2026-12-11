"""Synthetic input, independent expectations and CLI helpers for the T-46 tests (nothing here is a lab value).

The scene is the tests/cube_scene.py box (a 10 mm cube cut into 4x4x4 hexes, 6 tets each), geometric mm x k = 0.5 so
every coordinate is exact in binary, with
- a skull that follows driver `head` (declared absent_means_rest, so a motion may leave it out),
- a plate that follows `plate_drive` (a pure translation OFFSET x min(1, f/RAMP)),
- three attachments: spring to the skull (bottom face), hard to the plate (top face), spring to the plate (x = 0),
- three landmarks with a dense skin (rows sum to 1) and non-zero landmark translations.
With the stand-in solver (tests/t46_standin.py) every tissue node moves by the plate's translation, so the physics
layer must equal rest display + d_f and the final layer physics + W @ T_f, both known by hand.
"""

import re
from pathlib import Path

import c02_support as c
import cube_scene as cs
import numpy as np
import t46_standin

from asrp_core import tetmesh

K = 0.5
FRAMES = 10
FPS = 30
RAMP = 4
OFFSET = (2.0, -1.5, 0.5)
LM = ["lm_a", "lm_b", "lm_c"]
E_BASE = 0.012
E_EDIT = 0.018
ATTACHMENTS = [
    ("tissue_on_skull", "skull", "spring", 3.0, lambda d: [i for i, p in enumerate(d) if p[2] < 1e-9]),
    ("tissue_on_plate", "plate", "hard", None, lambda d: [i for i, p in enumerate(d) if p[2] > 10 - 1e-9]),
    ("tissue_spring", "plate", "spring", 2.0,
     lambda d: [i for i, p in enumerate(d) if abs(p[0]) < 1e-9 and 1e-9 < p[2] < 10 - 1e-9]),
]


def weights(vertices: int) -> np.ndarray:
    w = np.random.default_rng(11).uniform(0.05, 1.0, size=(vertices, 3))
    w[::5, 2] = 0.0
    return w / w.sum(axis=1, keepdims=True)




SOLVER = dict(analysis="dynamic", fps=FPS, damping=0.0, gravity_mm_per_s2=[0.0, 0.0, -9810.0], substeps_per_frame=1)


def make_v2(folder: Path, store: Path, *, solver: dict | None = None, tissues=("tissue",), tet_edit=None, mesh=None,
            attachments=ATTACHMENTS, landmarks=True) -> dict:
    """`solver`: fields the scene declares in place of SOLVER's (the session settings go to session_defaults).
    `tissues`: the names of the tissue objects, each the same box. `tet_edit(path)`: changes the tet file before it is
    stored. `mesh`: another surface and tet mesh (the keys of tests/cube_scene.cube_mesh) in place of the box."""
    mesh = mesh or cs.cube_mesh(folder)
    if tet_edit is not None:
        tet_edit(mesh["tet_path"])
    fixture = cs.LegacyFixture(store, mesh, k=K, solver=SOLVER | (solver or {}))
    for name in tissues:
        fixture.tissue(name, mesh, E=E_BASE, density=1.06e-9)
    drivers = [fixture.driver("head", rest=True), fixture.driver(cs.DRIVER, pivot=[5.0, -10.0, 10.0],
                                                                axis=[1.0, 0.0, 0.0])]
    for i, (name, driver) in enumerate(zip(("skull", "plate"), drivers, strict=True)):
        fixture.object(name, "bone", i, [[0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0]], [[0, 1, 2]],
                       driver=driver, motion="prescribed")
    for name, target, kind, stiffness, select in attachments:
        fixture.attachment(name, "tissue", target, kind, stiffness, select(mesh["display"]))
    W = weights(len(mesh["display"]))
    if landmarks:
        fixture.binding("tissue", LM, W)
    return dict(mesh, W=W, revision=fixture.publish())


def plate_offsets() -> np.ndarray:
    """d_f in geometric mm, by hand."""
    return np.array([np.array(OFFSET) * min(1.0, f / RAMP) for f in range(FRAMES)])


def landmark_translations() -> np.ndarray:
    t = np.zeros((FRAMES, 3, 3))
    for f in range(2, FRAMES):
        for i in range(3):
            t[f, i, i % 3] = 0.25 * (f - 1) * (i + 1)  # exact in binary
    return t




def expected_physics(display: np.ndarray) -> np.ndarray:
    return display[None, :, :] + plate_offsets()[:, None, :]


def expected_final(display: np.ndarray, w: np.ndarray) -> np.ndarray:
    return expected_physics(display) + np.einsum("vk,fkc->fvc", w, landmark_translations())


# --- running the commands ---------------------------------------------------------------------------------------


def standin(tmp: Path, spec: dict | None = None) -> dict:
    return t46_standin.install(tmp / "standin", spec if spec is not None else {})




def build(revision: str, store: Path, out: Path, *more) -> dict:
    return c.ok(c.cli("build", revision, "--store", store, "--profile", "legacy-v1", "--out", out, *more))






def tissue_id(revision: str, store: Path) -> str:
    view = c.ok(c.cli("scene", "inspect", revision, "--store", store))
    (obj,) = [o for o in view["objects"] if o["role"] == "tissue"]
    return obj["id"]


def stream(manifest: dict, object_id: str, layer: str) -> dict:
    (s,) = [s for s in manifest["streams"] if s["object_id"] == object_id and s["layer"] == layer]
    return s


def load_array(root: Path, ref: dict) -> np.ndarray:
    return np.load(root / ref["path"], allow_pickle=False)


def read_pc2(path: Path) -> np.ndarray:
    data = path.read_bytes()
    assert data[:12] == b"POINTCACHE2\x00", data[:12]
    version, points, start, rate, samples = np.frombuffer(data[12:32], dtype="<i4,<i4,<f4,<f4,<i4")[0]
    assert version == 1
    return np.frombuffer(data[32:], dtype="<f4").reshape(samples, points, 3)


# --- the v1 generator as the independent reference ---------------------------------------------------------------






def normalise(text: str) -> str:
    """RULINGS weight item 1(b): each `rigid_fixed` body becomes six all-zero `rigid_displacement`/`rigid_rotation`
    curves and the load controllers from id 3 on are renumbered. Written from the ruling, not from the product."""
    blocks = list(re.finditer(r'    <rigid_bc name="([^"]+)" type="(\w+)">\n      <rb>(\w+)</rb>\n.*?    </rigid_bc>', text, re.S))
    ctrl = {int(m.group(1)): m for m in re.finditer(
        r'    <load_controller id="(\d+)" name="[^"]*" type="loadcurve">\n.*?    </load_controller>', text, re.S)}
    must = ctrl[2].group(0)
    times = re.findall(r"<pt>([^,]+),", must)
    new_blocks, new_ctrl, nxt = [], [], 3
    for b in blocks:
        name, kind, rb = b.groups()
        if kind == "rigid_fixed":
            stem = name[: -len("_fixed")]
            for dof, k in (("x", "rigid_displacement"), ("y", "rigid_displacement"), ("z", "rigid_displacement"),
                           ("Ru", "rigid_rotation"), ("Rv", "rigid_rotation"), ("Rw", "rigid_rotation")):
                new_blocks.append(f'    <rigid_bc name="{stem}_{dof}" type="{k}">\n      <rb>{rb}</rb>\n'
                                  f'      <dof>{dof}</dof>\n      <value lc="{nxt}">1.0</value>\n    </rigid_bc>')
                new_ctrl.append(f'    <load_controller id="{nxt}" name="lc{nxt}" type="loadcurve">\n'
                                "      <interpolate>LINEAR</interpolate>\n      <points>\n"
                                + "\n".join(f"        <pt>{t},0.0</pt>" for t in times)
                                + "\n      </points>\n    </load_controller>")
                nxt += 1
        else:
            old = int(re.search(r'<value lc="(\d+)">', b.group(0)).group(1))
            new_blocks.append(b.group(0).replace(f'<value lc="{old}">', f'<value lc="{nxt}">'))
            moved = ctrl[old].group(0).replace(f'id="{old}" name="lc{old}"', f'id="{nxt}" name="lc{nxt}"')
            new_ctrl.append(moved)
            nxt += 1
    out = text
    first, last = blocks[0], blocks[-1]
    out = out[: first.start()] + "\n".join(new_blocks) + out[last.end():]
    cs_ = [m for i, m in sorted(ctrl.items()) if i >= 3]
    # the shifted text moved: find the controller span again in the rewritten text
    again = list(re.finditer(r'    <load_controller id="(\d+)" name="[^"]*" type="loadcurve">\n.*?    </load_controller>', out, re.S))
    span = [m for m in again if int(m.group(1)) >= 3]
    assert len(span) == len(cs_)
    return out[: span[0].start()] + "\n".join(new_ctrl) + out[span[-1].end():]


def first_difference(a: str, b: str) -> str | None:
    la, lb = a.splitlines(), b.splitlines()
    for i, (x, y) in enumerate(zip(la, lb, strict=False)):
        if x != y:
            return f"line {i + 1}: {x!r} != {y!r}"
    if len(la) != len(lb):
        return f"length {len(la)} != {len(lb)}"
    return None




def worst(a: np.ndarray, b: np.ndarray) -> tuple[float, tuple]:
    """Largest |a - b| and where (frame, row, component); a shape difference is infinite."""
    if a.shape != b.shape:
        return float("inf"), ()
    d = np.abs(a - b)
    k = np.unravel_index(int(np.argmax(d)), d.shape)
    return float(d[k]), tuple(int(i) for i in k)


# --- a corner node pushed out or in: the volume-ratio fixtures --------------------------------------------------------




def make_ring(folder: Path, store: Path, weld=()) -> str:
    """A v2 revision whose tissue surface is the boundary of the slit-open lip ring (tests/test_tetmesh.lips_model())
    and whose tets are the ring with the slit welded shut at the x cells in `weld`: the lip seam the profile must
    demand."""
    import test_tetmesh as tm

    folder.mkdir(parents=True, exist_ok=True)
    surface = tm.lips_model()
    faces = tetmesh.boundary_faces(surface.tets)
    used = sorted({int(n) for n in faces.ravel()})
    index = {n: i for i, n in enumerate(used)}
    display = surface.nodes[used]
    faces = [[index[int(n)] for n in f] for f in faces]
    cs._obj(folder / "tissue.obj", display, faces)
    sha = tetmesh.file_sha256(folder / "tissue.obj")
    content = tetmesh.save(folder / "tissue_tet.json", tm.lips_model(weld), {
        "units": "mm", "up_axis": "Z", "axes_from_maya": "none: a test ring", "mm_per_scene_unit": 1.0,
        "source": {"path": "tissue.obj", "sha256": sha}, "params": {"tool": "tests/t46_scene.py"}})
    mesh = dict(display=display, faces=faces, tet_path=folder / "tissue_tet.json", tet_sha=content)
    held = [("tissue_on_skull", "skull", "spring", 3.0, lambda d: [0, 1, 2]),
            ("tissue_on_plate", "plate", "hard", None, lambda d: [3, 4, 5])]
    return make_v2(folder, store, mesh=mesh, attachments=held, landmarks=False)["revision"]


SEAM_PROFILE = {"format": "asrp-build-profile/1", "implementation": "legacy-v1",
                "mesh": {"default": {"source": "scene_preferred", "seam": "required"}, "overrides": {}}}


# --- a published candidate result with a doctored checks.json, sealed again ---------------------------------------




# --- many out-of-range element-frames: the volume warning summary fixture ---------------------------------------------






