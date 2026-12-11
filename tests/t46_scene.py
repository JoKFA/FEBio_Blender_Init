"""Synthetic input, independent expectations and CLI helpers for the T-46 tests (nothing here is a lab value).

The scene is the tests/cube_scene.py box (a 10 mm cube cut into 4x4x4 hexes, 6 tets each), geometric mm x k = 0.5 so
every coordinate is exact in binary, with
- a skull that follows driver `head` (declared absent_means_rest, and absent from the motion: the generator writes it
  rigid_fixed; the candidate must make it a prescribed body with six zero curves),
- a plate that follows `plate_drive` (a pure translation OFFSET x min(1, f/RAMP)),
- three attachments: spring to the skull (bottom face), hard to the plate (top face), spring to the plate (x = 0),
- three landmarks with a dense skin (rows sum to 1) and non-zero landmark translations.
With the stand-in solver (tests/t46_standin.py) every tissue node moves by the plate's translation, so the physics
layer must equal rest display + d_f and the final layer physics + W @ T_f, both known by hand.
"""

import dataclasses
import json
import re
import shutil
from pathlib import Path

import c02_support as c
import cube_scene as cs
import numpy as np
import t46_standin

from asrp_core import scene as sc
from asrp_core import skinning, tetmesh, trajectory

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


def make_v1(folder: Path, *, E=E_BASE, landmarks=True, skull_driver=True, solver: dict | None = None) -> dict:
    """`solver`: solver fields the scene declares in place of the box scene's own (fps, substeps_per_frame, damping,
    gravity_mm_per_s2, numerical_damping_rhoi, motion_between_frames), each as its plain value."""
    out = cs.write(folder, k=K, E=E, attachments=ATTACHMENTS)
    s = sc.load(out["scene"])
    if skull_driver:
        bones = [dataclasses.replace(b, motion="prescribed", driver="head") if b.name == "skull" else b for b in s.bones]
        s = dataclasses.replace(s, bones=bones, drivers=[sc.Driver("head", None, absent_means_rest=True), *s.drivers])
    w = weights(len(out["display"]))
    if landmarks:
        eye = np.eye(4).ravel().tolist()
        skin = {"format": skinning.FORMAT, "units": "mm", "axes": "test", "convention": "column vectors, row by row",
                "mesh": "tissue", "names": LM, "rest_world": [eye] * 3, "bind_pre": [eye] * 3, "geom": eye,
                "weights": [[[k, float(w[i, k])] for k in range(3) if w[i, k] != 0.0] for i in range(len(w))]}
        (folder / "skin_mm.json").write_text(json.dumps(skin), encoding="utf-8", newline="\n")
        ref = sc.FileRef("skin_mm.json", tetmesh.file_sha256(folder / "skin_mm.json"))
        tissue = s.soft_tissues[0]  # the migration ties a binding to its tissue by the source file's name (mesh_<mesh>.obj)
        tissue = dataclasses.replace(tissue, source_obj=sc.SourceObj("mesh_tissue.obj", tissue.source_obj.sha256))
        s = dataclasses.replace(s, soft_tissues=[tissue], landmarks=sc.Landmarks(list(LM), [[0.0, 0.0, 0.0]] * 3, ref))
    if solver:
        declared = {key: sc.Param(value, "ours", "declared by the test") for key, value in solver.items()}
        s = dataclasses.replace(s, solver=dataclasses.replace(s.solver, **declared))
    sc.write(out["scene"], s)
    return {**out, "W": w, "folder": folder}


def make_v2(folder: Path, store: Path) -> dict:
    mesh = cs.cube_mesh(folder)
    fixture = cs.LegacyFixture(store, mesh, k=K, solver=dict(analysis="dynamic", fps=FPS, damping=0.0,
                               gravity_mm_per_s2=[0.0, 0.0, -9810.0], substeps_per_frame=1))
    fixture.tissue("tissue", mesh, E=E_BASE, density=1.06e-9)
    drivers = [fixture.driver("head", rest=True), fixture.driver(cs.DRIVER, pivot=[5.0, -10.0, 10.0],
                                                                axis=[1.0, 0.0, 0.0])]
    for i, (name, driver) in enumerate(zip(("skull", "plate"), drivers, strict=True)):
        fixture.object(name, "bone", i, [[0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0]], [[0, 1, 2]],
                       driver=driver, motion="prescribed")
    for name, target, kind, stiffness, select in ATTACHMENTS:
        fixture.attachment(name, "tissue", target, kind, stiffness, select(mesh["display"]))
    W = weights(len(mesh["display"]))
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


def make_motion(folder: Path, name="motion.json", landmarks=True, explicit_head=False, fps=FPS) -> Path:
    path = cs.motion(folder, cs.shift(FRAMES, RAMP, OFFSET), fps=fps, name=name)
    t = trajectory.read(path)
    if landmarks:
        t = dataclasses.replace(t, landmarks={"names": LM, "translations_mm": landmark_translations().tolist()})
    if explicit_head:
        t = dataclasses.replace(t, drivers={**t.drivers, "head": cs.still(FRAMES)})
    trajectory.write(path, t)
    return path


def expected_physics(display: np.ndarray) -> np.ndarray:
    return display[None, :, :] + plate_offsets()[:, None, :]


def expected_final(display: np.ndarray, w: np.ndarray) -> np.ndarray:
    return expected_physics(display) + np.einsum("vk,fkc->fvc", w, landmark_translations())


# --- running the commands ---------------------------------------------------------------------------------------


def standin(tmp: Path, spec: dict | None = None) -> dict:
    return t46_standin.install(tmp / "standin", spec if spec is not None else {})


def migrate(v1: Path, store: Path) -> dict:
    return c.imported(c.cli("scene", "migrate-v1", v1, "--store", store))


def build(revision: str, store: Path, out: Path, *more) -> dict:
    return c.ok(c.cli("build", revision, "--store", store, "--profile", "legacy-v1", "--out", out, *more))


def candidate_run(build_dir: Path, motion: Path, runs: Path, env: dict, *more, store: Path, name="m"):
    """`asrp run BUILD MOTION --candidate-build --store STORE ...`: the store is the scene store the build was made
    from (docs/architecture/store-and-results-interface.md 2.4), so every caller names it."""
    return c.cli("run", build_dir, motion, "--candidate-build", "--store", store, "--runs-dir", runs, "--name", name,
                 "--threads", "1", *more, extra_env=env)


def run_folder(proc) -> Path:
    lines = proc.stdout.splitlines()
    first = [ln for ln in lines if ln.startswith("run folder ")]
    assert first, proc.stdout + proc.stderr
    return Path(first[0][len("run folder "):])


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


def v1_text(folder: Path, motion: Path) -> str:
    from asrp_core import generate
    return generate.build(folder / "scene.json", motion).feb_text


def v1_feb_with_zero_head(folder: Path) -> str:
    """The unchanged generator's text for the same scene when the motion gives `head` an explicit identity track:
    this is the one documented change, written by the generator itself."""
    motion = make_motion(folder, "motion_head.json", explicit_head=True)
    return v1_text(folder, motion)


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


def copy_tree(src: Path, dst: Path) -> Path:
    shutil.copytree(src, dst)
    return dst


def worst(a: np.ndarray, b: np.ndarray) -> tuple[float, tuple]:
    """Largest |a - b| and where (frame, row, component); a shape difference is infinite."""
    if a.shape != b.shape:
        return float("inf"), ()
    d = np.abs(a - b)
    k = np.unravel_index(int(np.argmax(d)), d.shape)
    return float(d[k]), tuple(int(i) for i in k)


# --- a corner node pushed out or in: the volume-ratio fixtures --------------------------------------------------------


def corner_move(direction: float, target: float) -> tuple[list[float], float]:
    """A vector (FEBio units) for node 1 (the box corner at the origin) along `direction` * (-1,-1,-1) that takes the
    worst tet volume ratio to about `target` (> 1: grow, positive; < 0: turn inside out). Found by hand-written
    signed volumes of the box's own tets, not by the product. Returns (vector, the resulting worst ratio)."""
    nodes, tets = cs.box((10.0, 10.0, 10.0), (4, 4, 4))
    nodes = nodes * K

    def vols(p):
        a = p[tets[:, 1]] - p[tets[:, 0]]
        b = p[tets[:, 2]] - p[tets[:, 0]]
        d = p[tets[:, 3]] - p[tets[:, 0]]
        return np.einsum("ij,ij->i", np.cross(a, b), d) / 6.0

    rest = vols(nodes)
    unit = np.array([-1.0, -1.0, -1.0]) * direction / np.sqrt(3)
    for a in np.arange(0.05, 8.0, 0.01):
        moved = nodes.copy()
        moved[0] += unit * a
        ratio = vols(moved) / rest
        worst = ratio.max() if target > 1 else ratio.min()
        if (target > 1 and worst >= target) or (target < 1 and worst <= target):
            return (unit * a).tolist(), float(worst)
    raise AssertionError("no such move")


def make_ring(folder: Path, weld=()) -> dict:
    """A scene whose tissue surface is the boundary of the slit-open lip ring (tests/test_tetmesh.lips_model()) and
    whose tets are the ring with the slit welded shut at the x cells in `weld`: the lip seam the profile must demand."""
    import test_tetmesh as tm

    info = cs.write(folder, k=K, attachments=[
        ("tissue_on_skull", "skull", "spring", 3.0, lambda d: [0, 1, 2]),
        ("tissue_on_plate", "plate", "hard", None, lambda d: [3, 4, 5]),
    ])
    surface = tm.lips_model()
    faces = tetmesh.boundary_faces(surface.tets)
    used = sorted({int(n) for n in faces.ravel()})
    index = {n: i for i, n in enumerate(used)}
    cs._obj(folder / "tissue.obj", surface.nodes[used], [[index[int(n)] for n in f] for f in faces])
    sha = tetmesh.file_sha256(folder / "tissue.obj")
    mesh = tm.lips_model(weld)
    content = tetmesh.save(folder / "tissue_tet.json", mesh, {
        "units": "mm", "up_axis": "Z", "axes_from_maya": "none: a test ring", "mm_per_scene_unit": 1.0,
        "source": {"path": "tissue.obj", "sha256": sha}, "params": {"tool": "tests/t46_scene.py"}})
    s = sc.load(info["scene"])
    tissue = s.soft_tissues[0]
    tissue = dataclasses.replace(tissue, mesh=sc.FileRef("tissue.obj", sha), source_obj=sc.SourceObj("tissue.obj", sha),
                                 tet_mesh=sc.TetRef("tissue_tet.json", content))
    sc.write(info["scene"], dataclasses.replace(s, soft_tissues=[tissue]))
    return {"folder": folder}


SEAM_PROFILE = {"format": "asrp-build-profile/1", "implementation": "legacy-v1",
                "mesh": {"default": {"source": "scene_preferred", "seam": "required"}, "overrides": {}}}


# --- a published candidate result with a doctored checks.json, sealed again ---------------------------------------


def reseal_checks(run: Path, mutate) -> dict:
    """Apply `mutate(checks_dict)` to the run folder's checks.json and make results.json agree with the new bytes:
    the evidence entry for checks.json gets the new sha256 and length, and status.plausibility_passed / warnings are
    copied from the doctored checks.json when (and only when) the doctoring changed them. Everything is rewritten canonically (c.canonical, no trailing newline).
    Returns the new manifest. With a `mutate` that changes nothing the folder must still inspect as before (the
    positive control in the tests); only then does a refusal of a doctored one say anything."""
    import hashlib

    checks = json.loads((run / "checks.json").read_bytes())
    before = (checks["plausibility_passed"], json.dumps(checks["warnings"]))
    mutate(checks)
    raw = c.canonical(checks)
    (run / "checks.json").write_bytes(raw)
    manifest = json.loads((run / "results.json").read_bytes())
    (entry,) = [e for e in manifest["evidence"] if e["path"] == "checks.json"]
    entry["sha256"], entry["bytes"] = hashlib.sha256(raw).hexdigest(), len(raw)
    if before != (checks["plausibility_passed"], json.dumps(checks["warnings"])):  # only what the doctoring changed
        manifest["status"]["plausibility_passed"] = checks["plausibility_passed"]
        manifest["status"]["warnings"] = checks["warnings"]
    (run / "results.json").write_bytes(c.canonical(manifest))
    return manifest


# --- many out-of-range element-frames: the volume warning summary fixture ---------------------------------------------


def growing_edges(base: float = 0.3) -> list[dict]:
    """The twelve nodes of the four vertical box edges in the lower half (z up to 5, away from the plate-held top cells), pushed
    straight out along their own horizontal diagonal a little more at every step (a move entry per node and step,
    each from that step on, so the displacement at frame f is f * step * unit and a tet volume, linear in it, grows
    with the frame). The step sizes differ by node. FEBio units, 1-based node ids."""
    nodes, _ = cs.box((10.0, 10.0, 10.0), (4, 4, 4))
    edge = [i for i, p in enumerate(nodes) if p[2] < 5.0 + 1e-9 and all(abs(p[a] - 5.0) > 5.0 - 1e-9 for a in (0, 1))]
    assert len(edge) == 12
    moves = []
    for rank, i in enumerate(edge):
        outward = np.array([1.0 if nodes[i][0] > 5 else -1.0, 1.0 if nodes[i][1] > 5 else -1.0, 0.0])
        unit = outward / np.sqrt(2) * base * (1.0 + 0.03 * rank)
        moves += [{"node": i + 1, "from_step": s, "vec": unit.tolist()} for s in range(1, FRAMES)]
    return moves


def volume_truth(moves: list[dict]) -> list[tuple[int, int, float]]:
    """Every (frame, element, ratio) with the deformed tet volume ratio outside [0.5, 2.0] for the box under the extra
    `moves` of the stand-in (a uniform translation changes no volume), by hand-written signed volumes of the box's own
    tets, ordered by frame then element. Asserts every volume stays positive."""
    nodes, tets = cs.box((10.0, 10.0, 10.0), (4, 4, 4))
    nodes = nodes * K

    def vols(p):
        a, b, d = (p[tets[:, k]] - p[tets[:, 0]] for k in (1, 2, 3))
        return np.einsum("ij,ij->i", np.cross(a, b), d) / 6.0

    rest = vols(nodes)
    out = []
    for frame in range(FRAMES):
        p = nodes.copy()
        for m in moves:
            if frame >= m["from_step"]:
                p[m["node"] - 1] += m["vec"]
        ratio = vols(p) / rest
        assert (ratio > 0).all(), (frame, ratio.min())
        out += [(frame, int(e), float(ratio[e])) for e in np.flatnonzero((ratio < 0.5) | (ratio > 2.0))]
    return out


def raising_env(folder: Path, env: dict, name: str = "KeyError", message: str = "boom-t46") -> dict:
    """`env` plus a PYTHONPATH whose sitecustomize makes `asrp_core.checks.evaluate` (the step of the candidate run that
    reads the solver's positions and judges them) raise `name(message)`: an exception no code path maps. The ONLY
    internal name the tests rely on is that function, called as `checks.evaluate(...)` after the run folder exists."""
    import os

    folder.mkdir(parents=True, exist_ok=True)
    (folder / "sitecustomize.py").write_text(
        "import asrp_core.checks as _c\n\n\ndef _raise(*args, **kwargs):\n"
        f"    raise {name}({message!r})\n\n\n_c.evaluate = _raise\n", encoding="utf-8")
    existing = os.environ.get("PYTHONPATH")
    return {**env, "PYTHONPATH": str(folder) + (os.pathsep + existing if existing else "")}
