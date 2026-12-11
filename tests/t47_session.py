"""Synthetic scene, segment files, hand arithmetic and readers for the T-47 judge tests (nothing here is a lab value).

Expected values come from the segment files written here and arithmetic on them (store-and-results-interface.md 3.1, 3.2;
RULINGS R-7, R-15; spike.md), never from the code under test. The session fixture writes the v2 store directly. It is a
10 mm cube of 4x4x4 hexes
(125 nodes), K = 0.5, tissue `orbicularis`, three prescribed rigid bodies (`skull` on `head`, pivot (2, 3, -4); `plate` on
`plate_drive`, the tissue top held HARD; `corner` on the derived `corner_drive`, half of the plate seen from the head),
springs to each body, three landmarks with a dense skin, 30 fps, TWO substeps, rhoi 0.25 (neither a project default), FEBio
node ids from START_ID = 1001 so the ids an ordinary session writes are not contiguous.
"""

import dataclasses
import hashlib
import json
import math
import re
import xml.etree.ElementTree as ET
from pathlib import Path

import c02_support as c
import cube_scene as cs
import numpy as np

from asrp_core import scene as sc
from asrp_core import skinning, tetmesh

K = 0.5
FPS = 30
SUBSTEPS = 2
RHOI = 0.25
DT = 1.0 / (FPS * SUBSTEPS)
START_ID = 1001
TISSUE = "orbicularis"
LM = ["lm_a", "lm_b", "lm_c"]
HEAD_PIVOT = (2.0, 3.0, -4.0)
PLATE_PIVOT = (5.0, -10.0, 10.0)
CORNER_FACTOR = 0.5
DIRECT = ("head", "plate_drive")  # the direct (independent) driver channels
DERIVED = ("corner_drive",)
BODY_CHANNEL = {"skull": "head", "plate": "plate_drive", "corner": "corner_drive"}
PIVOT = {"skull": HEAD_PIVOT, "plate": PLATE_PIVOT, "corner": PLATE_PIVOT}  # a blend body turns about its source's hinge
E_MPA = 0.012
DENSITY = 1.06e-9
GRAVITY = (0.0, 0.0, -9810.0)
EYE = [1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0]
LOCKED = {"analysis": "dynamic", "substeps_per_frame": SUBSTEPS, "numerical_damping_rhoi": RHOI, "max_retries": 8,
          "opt_iter": 10, "dtmin_fraction": 1 / 256, "qn_method": "BFGS"}
LIMIT_POSITION_MM = 1e-5
LIMIT_VELOCITY_MM_S = 1e-4
LIMIT_STRESS_MPA = 1e-6


# --- the scene ------------------------------------------------------------------------------------------------------


def skin_weights(vertices: int) -> np.ndarray:
    w = np.random.default_rng(23).uniform(0.05, 1.0, size=(vertices, 3))
    w[::4, 1] = 0.0
    return w / w.sum(axis=1, keepdims=True)


BONE_REST = {"skull": [[0.0, 0.0, -1.0], [1.0, 0.0, -1.0], [0.0, 1.0, -1.0]],
             "plate": [[0.0, 0.0, 11.0], [1.0, 0.0, 11.0], [0.0, 1.0, 11.0]],
             "corner": [[3.0, -1.0, 4.0], [4.0, -1.0, 4.0], [3.0, 0.0, 4.0]],
             "lid": [[12.0, 12.0, 2.0], [13.0, 12.0, 2.0], [12.0, 13.0, 2.0]]}
# slice 3: an optional fourth rigid body `lid`, prescribed by its own direct driver `lid_drive` and the target of no
# attachment, so the build gives it no solver body and no solver curve (build.py: a body is a solver body only when an
# attachment targets it); moving it changes no number sent to FEBio, only the effective input (3.2: a new state_id)
LID_PIVOT = (8.0, 8.0, -2.0)


HOLDS = {
    # name: (target, kind, stiffness, which display vertices)
    "boxed": {"tissue_on_skull": ("skull", "spring", 3.0, lambda p: p[2] < 1e-9),
              "tissue_on_plate": ("plate", "hard", None, lambda p: p[2] > 10 - 1e-9),
              "tissue_spring": ("plate", "spring", 2.0, lambda p: abs(p[0]) < 1e-9 and 1e-9 < p[2] < 10 - 1e-9),
              "tissue_on_corner": ("corner", "spring", 1.5,
                                   lambda p: abs(p[1]) < 1e-9 and p[0] > 1e-9 and 1e-9 < p[2] < 10 - 1e-9)},
    # the same bodies, but the tissue hangs from its top face: weak springs only on the top ring of three side faces,
    # so a gravity settle sags the free bottom part by about what check (c) expects (the boxed cube sags ~40 times
    # less than the bar estimate, measured with real FEBio 4.13 on this machine, and can never pass c)
    "hanging": {"tissue_on_skull": ("skull", "spring", 0.05, lambda p: abs(p[1] - 10) < 1e-9 and abs(p[2] - 7.5) < 1e-9),
                "tissue_on_plate": ("plate", "hard", None, lambda p: p[2] > 10 - 1e-9),
                "tissue_spring": ("plate", "spring", 0.05, lambda p: abs(p[0]) < 1e-9 and abs(p[2] - 7.5) < 1e-9),
                "tissue_on_corner": ("corner", "spring", 0.05,
                                     lambda p: abs(p[1]) < 1e-9 and p[0] > 1e-9 and abs(p[2] - 7.5) < 1e-9)},
}


def make_v1(folder: Path, *, solver: dict | None = None, holds: str = "boxed", E: float | None = None,
            extra_bone: bool = False, corner: bool = True) -> dict:
    """The v1 scene folder. Returns the display vertices (rest, geometric mm), the tet nodes (geometric mm) and their
    tets, the skin weights W (display vertex x landmark), which display vertices each attachment takes, and the path.
    `extra_bone`: add the unattached prescribed `lid` with its direct driver `lid_drive` (slice 3).
    `corner=False`: leave out the `corner` body, its derived driver and its attachment, so no blend scales a rotation
    of the plate or the head (the outside review's half-turn tests: a blend cannot scale a half turn)."""
    table = {k: v for k, v in HOLDS[holds].items() if corner or k != "tissue_on_corner"}
    attachments = [(name, target, kind, stiff, lambda d, sel=sel: [i for i, p in enumerate(d) if sel(p)])
                   for name, (target, kind, stiff, sel) in table.items() if target != "corner"]
    out = cs.write(folder, k=K, E=E or E_MPA, density=DENSITY, gravity=GRAVITY, attachments=attachments,
                   hinge=(PLATE_PIVOT, (1.0, 0.0, 0.0)))
    display = out["display"]
    if corner:
        corner_target, _, corner_stiff, corner_sel = table["tissue_on_corner"]
        corner_rows = [i for i, p in enumerate(display) if corner_sel(p)]
    for bone in ("skull", "plate") + (("corner",) if corner else ()) + (("lid",) if extra_bone else ()):
        rest = BONE_REST[bone]
        cs._obj(folder / f"{bone}.obj", rest, [[0, 1, 2]])
    s = sc.load(out["scene"])

    def ours(v, note="declared by tests/t47_session.py"):
        return sc.Param(v, "ours", note)

    def ref(name):
        return sc.FileRef(name, tetmesh.file_sha256(folder / name))

    bones = [sc.Bone("skull", ref("skull.obj"), sc.SourceObj("skull.obj", "0"), ours(None), "prescribed", "head"),
             sc.Bone("plate", ref("plate.obj"), sc.SourceObj("plate.obj", "0"), ours(None), "prescribed", "plate_drive")]
    drivers = [sc.Driver("head", sc.Hinge(list(HEAD_PIVOT), [0.0, 0.0, 1.0], "ours"), absent_means_rest=True),
               sc.Driver("plate_drive", sc.Hinge(list(PLATE_PIVOT), [1.0, 0.0, 0.0], "ours"))]
    if corner:
        bones.append(sc.Bone("corner", ref("corner.obj"), sc.SourceObj("corner.obj", "0"), ours(None), "prescribed",
                             "corner_drive"))
        drivers.append(sc.Driver("corner_drive", None, sc.Blend("plate_drive", ours(CORNER_FACTOR), "head")))
    if extra_bone:
        bones.append(sc.Bone("lid", ref("lid.obj"), sc.SourceObj("lid.obj", "0"), ours(None), "prescribed", "lid_drive"))
        drivers.append(sc.Driver("lid_drive", sc.Hinge(list(LID_PIVOT), [1.0, 0.0, 0.0], "ours")))
    atts = [dataclasses.replace(a, source=TISSUE) for a in s.attachments]
    if corner:
        atts.append(sc.Attachment("tissue_on_corner", TISSUE, corner_target, "spring", ours(corner_stiff),
                                  [[int(v), 1.0] for v in corner_rows]))
    w = skin_weights(len(display))
    skin = {"format": skinning.FORMAT, "units": "mm", "axes": "test", "convention": "column vectors, row by row",
            "mesh": TISSUE, "names": LM, "rest_world": [EYE] * 3, "bind_pre": [EYE] * 3, "geom": EYE,
            "weights": [[[k, float(w[i, k])] for k in range(3) if w[i, k] != 0.0] for i in range(len(w))]}
    (folder / "skin_mm.json").write_text(json.dumps(skin), encoding="utf-8", newline="\n")
    tissue = s.soft_tissues[0]
    # the migration ties a landmark binding to its tissue by the source file's name (mesh_<mesh>.obj)
    tissue = dataclasses.replace(tissue, name=TISSUE,
                                 source_obj=sc.SourceObj(f"mesh_{TISSUE}.obj", tissue.source_obj.sha256))
    declared = {"substeps_per_frame": SUBSTEPS, "numerical_damping_rhoi": RHOI, **(solver or {})}
    solver_fields = {key: ours(value) for key, value in declared.items()}
    s = dataclasses.replace(s, soft_tissues=[tissue], bones=bones, drivers=drivers, attachments=atts,
                            landmarks=sc.Landmarks(list(LM), [[0.0, 0.0, 0.0]] * 3, ref("skin_mm.json")),
                            solver=dataclasses.replace(s.solver, **solver_fields))
    sc.write(out["scene"], s)
    selected = {name: [i for i, p in enumerate(display) if sel(p)] for name, (_, _, _, sel) in table.items()}
    assert all(selected.values()), selected
    return {**out, "W": w, "folder": folder, "attached": selected, "holds": holds}


def expected_sag_mm(v: dict) -> float:
    """What check (c) expects (docs/07 section 3 (c); plausibility.py docstring): rho |g| k L^2 / (2 E), with L the
    largest distance from a free display vertex to the nearest held one. Written here from that formula."""
    display = np.asarray(v["display"])
    held = sorted({i for rows in v["attached"].values() for i in rows})
    free = [i for i in range(len(display)) if i not in set(held)]
    d = np.sqrt(((display[free][:, None, :] - display[held][None, :, :]) ** 2).sum(axis=2)).min(axis=1)
    length = float(d.max())
    g = float(np.linalg.norm(GRAVITY))
    return DENSITY * g * K * length ** 2 / (2 * (v.get("E") or E_MPA))


def make_v2(folder: Path, store: Path, *, solver=None, holds="boxed", E=None, extra_bone=False, corner=True):
    data = cs.cube_mesh(folder)
    declared = dict(analysis="dynamic", fps=FPS, damping=0.0, gravity_mm_per_s2=GRAVITY,
                    substeps_per_frame=SUBSTEPS, numerical_damping_rhoi=RHOI) | (solver or {})
    fixture = cs.LegacyFixture(store, data, k=K, solver=declared)
    fixture.tissue(TISSUE, data, E=E or E_MPA, density=DENSITY)
    head = fixture.driver("head", pivot=HEAD_PIVOT, axis=[0.0, 0.0, 1.0], rest=True)
    plate = fixture.driver("plate_drive", pivot=PLATE_PIVOT, axis=[1.0, 0.0, 0.0])
    bones = {"skull": head, "plate": plate}
    if corner:
        bones["corner"] = fixture.driver("corner_drive", blend=dict(of=plate, relative_to=head,
                                                                   factor=cs.fixture_field(CORNER_FACTOR)))
    if extra_bone:
        bones["lid"] = fixture.driver("lid_drive", pivot=LID_PIVOT, axis=[1.0, 0.0, 0.0])
    for i, (name, driver) in enumerate(bones.items()):
        fixture.object(name, "bone", i, BONE_REST[name], [[0, 1, 2]], driver=driver, motion="prescribed")
    attached = {}
    for name, (target, kind, stiffness, select) in HOLDS[holds].items():
        if target in bones:
            attached[name] = [i for i, p in enumerate(data["display"]) if select(p)]
            fixture.attachment(name, TISSUE, target, kind, stiffness, attached[name])
    W = skin_weights(len(data["display"]))
    fixture.binding(TISSUE, LM, W)
    return dict(data, W=W, folder=folder, holds=holds, attached=attached, revision=fixture.publish())


PROFILE = {"format": "asrp-build-profile/1", "implementation": "legacy-v1", "start_id": START_ID,
           "mesh": {"default": {"source": "scene_preferred", "seam": "none"}, "overrides": {}}}


def write_profile(folder: Path) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "profile_offset.json"
    path.write_bytes(c.canonical(PROFILE))
    return path


def migrate(v1: Path, store: Path) -> str:
    return c.imported(c.cli("scene", "migrate-v1", v1, "--store", store))["revision"]


def objects(revision: str, store: Path) -> dict:
    """{v1 name: object id} from `scene inspect` (the tissue under its own name)."""
    view = c.ok(c.cli("scene", "inspect", revision, "--store", store))
    out = {}
    for o in view["objects"]:
        name = o.get("display_name") or o.get("name")
        out[name] = o["id"]
    return out


# --- the stand-in solver ---------------------------------------------------------------------------------------------


def standin(folder: Path) -> dict:
    import t47_standin

    return t47_standin.install(folder)


def spec_env(env: dict, folder: Path, spec: dict, name: str = "spec") -> dict:
    """`env` plus a stand-in spec file (defects, markers, the sag) for one command."""
    import t47_standin

    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{name}.json"
    path.write_text(json.dumps(spec), encoding="utf-8")
    return {**env, t47_standin.SPEC_ENV: str(path)}


# --- the session commands --------------------------------------------------------------------------------------------


def create(revision: str, store: Path, out: Path, env: dict, *, profile: Path | str, threads: int = 1, more=()):
    return c.cli("session", "create", revision, "--store", store, "--profile", profile, "--out", out,
                 "--threads", str(threads), *more, extra_env=env)


def advance(session: Path, parent: str, segment: Path, env: dict, *more, timeout: float = 600):
    return c.cli("session", "advance", session, "--parent", parent, "--segment", segment, *more, extra_env=env,
                 timeout=timeout)


def state_dir(session: Path, state_id: str) -> Path:
    return session / "states" / state_id


def published_states(session: Path) -> list[str]:
    root = session / "states"
    return sorted(p.name for p in root.iterdir()) if root.is_dir() else []


def tree(folder: Path) -> dict[str, bytes]:
    return {p.relative_to(folder).as_posix(): p.read_bytes() for p in sorted(Path(folder).rglob("*")) if p.is_file()}


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# --- segment files ---------------------------------------------------------------------------------------------------


def translation(x: float, y: float, z: float) -> list[float]:
    return [1.0, 0.0, 0.0, float(x), 0.0, 1.0, 0.0, float(y), 0.0, 0.0, 1.0, float(z), 0.0, 0.0, 0.0, 1.0]


def turn_z(angle: float, pivot) -> list[float]:
    """A right-handed turn by `angle` (rad) about the z axis through `pivot` (mm): p' = R (p - pivot) + pivot."""
    co, si = math.cos(angle), math.sin(angle)
    r = np.array([[co, -si, 0.0], [si, co, 0.0], [0.0, 0.0, 1.0]])
    p = np.asarray(pivot, dtype=float)
    t = p - r @ p
    return [r[0, 0], r[0, 1], r[0, 2], t[0], r[1, 0], r[1, 1], r[1, 2], t[1], r[2, 0], r[2, 1], r[2, 2], t[2],
            0.0, 0.0, 0.0, 1.0]


def ramp(a: list[float], b: list[float], n: int) -> list[list[float]]:
    """n + 1 rows from a to b; translations interpolate, the rotation part must be equal at both ends."""
    return [[float(x + (y - x) * i / n) for x, y in zip(a, b, strict=True)] for i in range(n + 1)]


def turn_ramp(angle_from: float, angle_to: float, n: int, pivot) -> list[list[float]]:
    return [turn_z(angle_from + (angle_to - angle_from) * i / n, pivot) for i in range(n + 1)]


def segment(start: int, end: int, *, drivers=None, landmarks=None, initialization=None, interpolation=None,
            fps=FPS, **extra) -> dict:
    doc = {"format": "asrp-segment/1", "fps": fps, "start_frame": start, "end_frame": end,
           "drivers": drivers if drivers is not None else {}, "landmarks": landmarks if landmarks is not None else {}}
    if initialization is not None:
        doc["initialization"] = initialization
    if interpolation is not None:
        doc["interpolation"] = interpolation
    doc.update(extra)
    return doc


def write_segment(folder: Path, name: str, doc) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    data = doc if isinstance(doc, bytes) else json.dumps(doc, indent=1).encode("utf-8")
    path.write_bytes(data)
    return path


def lm_rows(start_vec, end_vec, n: int) -> list[list[float]]:
    return [[float(a + (b - a) * i / n) for a, b in zip(start_vec, end_vec, strict=True)] for i in range(n + 1)]


# --- hand arithmetic: effective tracks, blends, FEBio curve values ------------------------------------------------


def mat(row) -> np.ndarray:
    return np.asarray(row, dtype=float).reshape(4, 4)


def _skew(w):
    return np.array([[0.0, -w[2], w[1]], [w[2], 0.0, -w[0]], [-w[1], w[0], 0.0]])


def rotation_log(r: np.ndarray) -> np.ndarray:
    """Axis times angle (rad) of a rotation matrix, angle in [0, pi): written from Rodrigues' formula."""
    cos_a = max(-1.0, min(1.0, (np.trace(r) - 1.0) / 2.0))
    a = math.acos(cos_a)
    v = np.array([r[2, 1] - r[1, 2], r[0, 2] - r[2, 0], r[1, 0] - r[0, 1]])
    if a < 1e-12:
        return v / 2.0
    return v * (a / (2.0 * math.sin(a)))


def rotation_exp(w) -> np.ndarray:
    w = np.asarray(w, dtype=float)
    a = float(np.linalg.norm(w))
    if a < 1e-15:
        return np.eye(3) + _skew(w)
    k = _skew(w / a)
    return np.eye(3) + math.sin(a) * k + (1.0 - math.cos(a)) * (k @ k)


def _v_matrix(w) -> np.ndarray:
    a = float(np.linalg.norm(w))
    k = _skew(w)
    if a < 1e-12:
        return np.eye(3) + 0.5 * k
    return np.eye(3) + (1 - math.cos(a)) / a ** 2 * k + (a - math.sin(a)) / a ** 3 * (k @ k)


def se3_power(m: np.ndarray, factor: float) -> np.ndarray:
    """exp(factor * log(M)) on SE(3) (a screw scaled by `factor`); docs/architecture/scene-and-data.md, blend."""
    w = rotation_log(m[:3, :3])
    u = np.linalg.solve(_v_matrix(w), m[:3, 3])
    out = np.eye(4)
    out[:3, :3] = rotation_exp(factor * w)
    out[:3, 3] = _v_matrix(factor * w) @ (factor * u)
    return out


def corner_of(head: np.ndarray, plate: np.ndarray) -> np.ndarray:
    """corner_drive = head * (head^-1 plate)^factor: half of the plate's motion as seen from the head."""
    return head @ se3_power(np.linalg.inv(head) @ plate, CORNER_FACTOR)


def effective(chain: list[dict]) -> dict[str, dict[int, np.ndarray]]:
    """{channel: {absolute frame: 4x4}} for every direct and derived channel over a root-to-leaf chain of segment
    documents, by the rules of 3.1: a root channel left out is the identity; a child channel left out is held at the
    parent's end; row 0 of a child is the parent's end (the seam); derived channels come from the effective direct
    tracks, never from whether a channel is present in a file."""
    tracks = {name: {} for name in DIRECT}
    for doc in chain:
        start, end = doc["start_frame"], doc["end_frame"]
        for name in DIRECT:
            rows = doc["drivers"].get(name)
            for i, f in enumerate(range(start, end + 1)):
                if rows is not None:
                    value = mat(rows[i])
                elif tracks[name]:
                    value = tracks[name][start]
                else:
                    value = np.eye(4)
                if f == start and f in tracks[name]:
                    continue  # the seam frame belongs to the parent
                tracks[name][f] = value
    tracks["corner_drive"] = {f: corner_of(tracks["head"][f], tracks["plate_drive"][f]) for f in tracks["head"]}
    return tracks


def landmark_tracks(chain: list[dict]) -> dict[str, dict[int, np.ndarray]]:
    out = {name: {} for name in LM}
    for doc in chain:
        start, end = doc["start_frame"], doc["end_frame"]
        for name in LM:
            rows = doc["landmarks"].get(name)
            for i, f in enumerate(range(start, end + 1)):
                if rows is not None:
                    value = np.asarray(rows[i], dtype=float)
                elif out[name]:
                    value = out[name][start]
                else:
                    value = np.zeros(3)
                if f == start and f in out[name]:
                    continue
                out[name][f] = value
    return out


def curve_values(m: np.ndarray, pivot) -> dict[str, float]:
    """What FEBio's six rigid curves hold for a body at pose `m` (geometric mm): the displacement of the body's centre
    (its pivot) in FEBio length (x K), and the rotation vector (rad)."""
    c = np.asarray(pivot, dtype=float)
    d = (m[:3, :3] @ c + m[:3, 3] - c) * K
    w = rotation_log(m[:3, :3])
    return {"x": d[0], "y": d[1], "z": d[2], "Ru": w[0], "Rv": w[1], "Rw": w[2]}


def frame_time(f: int) -> float:
    return f / FPS


# --- reading the solver input (an independent decoder of FEBio 4 XML) -----------------------------------------------


def _floats(text: str) -> list[float]:
    return [float(x) for x in text.split(",")]


class Input:
    """A root `febio_spec` or a restart `febio_restart` document, read with an XML parser. Only FEBio's own language is
    used: load controllers by id, the Control block wherever it is (top level or inside Step/step), rigid boundary
    conditions, rigid materials, node data requests."""

    def __init__(self, path_or_text):
        text = path_or_text if isinstance(path_or_text, str) and path_or_text.lstrip().startswith("<") \
            else Path(path_or_text).read_text(encoding="iso-8859-1")
        self.text = text
        self.root = ET.fromstring(text.encode("iso-8859-1"))
        self.kind = self.root.tag
        self.controls = list(self.root.iter("Control"))
        self.curves = {}
        self.interpolation = {}
        for lc in self.root.iter("load_controller"):
            cid = int(lc.get("id"))
            assert cid not in self.curves, f"load controller {cid} is defined twice"
            self.curves[cid] = [tuple(_floats(p.text)) for p in lc.iter("pt")]
            self.interpolation[cid] = (lc.findtext("interpolate") or "").strip()
        self.archive = (self.root.findtext("Archive") or "").strip() or None

    @property
    def control(self) -> ET.Element:
        assert len(self.controls) == 1, f"expected one Control block, found {len(self.controls)}"
        return self.controls[0]

    def control_values(self) -> dict:
        ctl = self.control
        stepper = ctl.find("time_stepper")
        solver = ctl.find("solver")
        out = {"analysis": (ctl.findtext("analysis") or "").strip() or None,
               "time_steps": int(ctl.findtext("time_steps")) if ctl.findtext("time_steps") else None,
               "step_size": float(ctl.findtext("step_size")) if ctl.findtext("step_size") else None,
               "plot_level": (ctl.findtext("plot_level") or "").strip() or None,
               "output_level": (ctl.findtext("output_level") or "").strip() or None,
               "max_retries": None, "opt_iter": None, "dtmin": None, "dtmax": None, "dtmax_lc": None,
               "qn_method": None, "rhoi": None, "solver": solver is not None}
        if stepper is not None:
            for key, cast in (("max_retries", int), ("opt_iter", int), ("dtmin", float), ("dtmax", float)):
                text = stepper.findtext(key)
                out[key] = cast(text) if text and text.strip() else None
            dtmax = stepper.find("dtmax")
            out["dtmax_lc"] = int(dtmax.get("lc")) if dtmax is not None and dtmax.get("lc") else None
        if solver is not None:
            qn = solver.find("qn_method")
            out["qn_method"] = qn.get("type") if qn is not None else None
            out["rhoi"] = float(solver.findtext("rhoi")) if solver.findtext("rhoi") else None
        return out

    def rigid_bcs(self) -> dict[tuple[str, str], int]:
        """{(rigid body domain, dof): load controller id} of the prescribed rigid dofs."""
        out = {}
        for bc in self.root.iter("rigid_bc"):
            if bc.get("type") in ("rigid_displacement", "rigid_rotation"):
                out[(bc.findtext("rb").strip(), bc.findtext("dof").strip())] = int(bc.find("value").get("lc"))
                assert float(bc.findtext("value")) == 1.0, "a prescribed rigid dof scales its curve"
        return out

    def rigid_centres(self) -> dict[str, list[float]]:
        out = {}
        for m in self.root.iter("material"):
            if m.get("type") == "rigid body":
                out[m.get("name")] = _floats(m.findtext("center_of_mass"))
        return out

    def node_data(self) -> list[ET.Element]:
        return list(self.root.iter("node_data"))

    def element_data(self) -> list[ET.Element]:
        return list(self.root.iter("element_data"))

    def node_ids(self) -> list[int]:
        nodes = self.root.find("Mesh/Nodes")
        return [int(n.get("id")) for n in nodes] if nodes is not None else []

    def element_node_sets(self) -> tuple[set[int], set[int]]:
        """(tissue nodes, rigid stub nodes) from the elements and the materials of their domains."""
        mats = {m.get("name"): m.get("type") for m in self.root.find("Material")}
        domains = {d.get("name"): d.get("mat") for d in self.root.find("MeshDomains")}
        tissue, stub = set(), set()
        for el in self.root.find("Mesh").iter("Elements"):
            target = stub if mats.get(domains.get(el.get("name"))) == "rigid body" else tissue
            for e in el:
                target.update(int(x) for x in e.text.split(","))
        return tissue, stub

    def spring_anchor_nodes(self) -> set[int]:
        out = set()
        for ds in self.root.iter("DiscreteSet"):
            for d in ds.iter("delem"):
                out.add(int(d.text.split(",")[1]))
        return out


def evaluate(points, t: float) -> float:
    """A LINEAR load curve at time t, constant outside its points (FEBio's default extension)."""
    ts = [p[0] for p in points]
    vs = [p[1] for p in points]
    if t <= ts[0]:
        return vs[0]
    for i in range(1, len(ts)):
        if t <= ts[i]:
            return vs[i - 1] + (vs[i] - vs[i - 1]) * (t - ts[i - 1]) / (ts[i] - ts[i - 1])
    return vs[-1]


# --- reading what the solver wrote -----------------------------------------------------------------------------------


def records(path: Path) -> list[tuple[float, list[tuple[int, float, float, float]]]]:
    """[(time, [(node id, x, y, z), ...])] of a FEBio node_data file, read independently and leniently (for
    comparisons only; the gates are judged through the command)."""
    out, rows = [], None
    for line in Path(path).read_text(encoding="ascii").splitlines():
        s = line.strip()
        if s.startswith("*Step"):
            rows = None
        elif s.startswith("*Time"):
            out.append((float(s.split("=")[1]), []))
            rows = out[-1][1]
        elif s.startswith("*Data"):
            continue
        elif s and rows is not None:
            parts = s.split(",")
            rows.append((int(parts[0]), *(float(x) for x in parts[1:])))
    return out


def febio_element_ids(doc: "Input") -> list[int]:
    """Every element id real FEBio 4.13 numbers (and writes for an element_data with no id list), in order: the
    Mesh/Elements ids in file order (tissue, then the rigid stubs), then each <delem> of each DiscreteSet numbered on
    from the largest. Measured on this fixture (E:/audit/asrp_t47/spike_stress): 384 tets + 3 stubs + 60 springs."""
    mesh = doc.root.find("Mesh")
    ids = [int(e.get("id")) for el in mesh.iter("Elements") for e in el]
    springs = sum(len(s) for s in mesh.iter("DiscreteSet"))
    return ids + list(range(max(ids) + 1, max(ids) + 1 + springs))


def comparison_element_ids(doc: "Input") -> list[int]:
    """3.2 (ruling in 84a8051): the comparison lineage's "all elements" are every deformable and spring element, in
    FEBio's numbering, WITHOUT the rigid-stub elements (FEBio 4.13 crashes on a restart that asks for their element
    data). So the springs keep their numbers after the stubs: on this fixture 384 tets + 60 springs = 444 ids."""
    mats = {m.get("name"): m.get("type") for m in doc.root.find("Material")}
    domains = {d.get("name"): d.get("mat") for d in doc.root.find("MeshDomains")}
    stubs = {int(e.get("id")) for el in doc.root.find("Mesh").iter("Elements")
             if mats.get(domains.get(el.get("name"))) == "rigid body" for e in el}
    return [e for e in febio_element_ids(doc) if e not in stubs]


def output_items(doc: "Input") -> list[dict]:
    """The text outputs a root input asks for: tag, data, file and the explicit id list (None: all)."""
    out = doc.root.find("Output")
    items = []
    for item in out.iter() if out is not None else []:
        if item.tag in ("node_data", "element_data"):
            text = (item.text or "").strip()
            items.append({"tag": item.tag, "data": item.get("data"), "file": item.get("file"),
                          "ids": [int(x) for x in text.split(",")] if text else None})
    return items


def converged_times(log: Path) -> list[float]:
    return [float(x) for x in re.findall(r"^-+ converged at time\s*:\s*([0-9.eE+-]+)", Path(log).read_text(
        encoding="utf-8", errors="replace"), re.M)]



# --- one whole input from the files a session sealed (outcome 7) ---------------------------------------------------


def whole_input(root_text: str, child_texts: list[str], output: str) -> str:
    """One `febio_spec` that computes a whole chain in one go, built only from the files the session sealed: the root
    state's model.feb and each child state's model.feb (a `febio_restart` document), in order. The root's top-level
    Control is replaced by one `<step>` per segment, each with that segment's own Control (docs/05 pit 24: a Control
    left at the top level would be used for every step). Each load controller keeps the root's points and gets each
    child's points after its seam time (a child redefines a curve from its seam on). `output` replaces <Output>."""
    root = ET.fromstring(root_text.encode("iso-8859-1"))
    assert root.tag == "febio_spec", root.tag
    controls = [root.find("Control")]
    root.remove(controls[0])
    load = root.find("LoadData")
    by_id = {int(lc.get("id")): lc for lc in load}
    for text in child_texts:
        child = ET.fromstring(text.encode("iso-8859-1"))
        assert child.tag == "febio_restart", child.tag
        (step,) = child.findall("Step/step")
        controls.append(step.find("Control"))
        for lc in child.iter("load_controller"):
            cid = int(lc.get("id"))
            new = [p.text for p in lc.iter("pt")]
            if cid not in by_id:
                load.append(lc)
                by_id[cid] = lc
                continue
            pts = by_id[cid].find("points")
            old_end = _floats(list(pts)[-1].text)[0]
            for text_pt in new:
                if _floats(text_pt)[0] > old_end + 1e-12:
                    el = ET.SubElement(pts, "pt")
                    el.text = text_pt
    steps = ET.Element("Step")
    for k, ctl in enumerate(controls, 1):
        s = ET.SubElement(steps, "step", {"id": str(k)})
        s.append(ctl)
    root.insert(list(root).index(load) + 1, steps)
    old = root.find("Output")
    if old is not None:
        root.remove(old)
    root.append(ET.fromstring(output))
    return '<?xml version="1.0" encoding="ISO-8859-1"?>\n' + ET.tostring(root, encoding="unicode")


def output_all(ids: list[int], *, velocity: bool = False, stress: bool | list[int] = False) -> str:
    """`stress`: True for every element (no id list), or the explicit element ids."""
    text = ",".join(str(i) for i in ids)
    rows = [f'<node_data data="x;y;z" name="positions" delim="," file="positions.txt">{text}</node_data>']
    if velocity:
        rows.append(f'<node_data data="vx;vy;vz" name="velocity" delim="," file="velocity.txt">{text}</node_data>')
    if stress is True:
        rows.append('<element_data data="sx;sy;sz;sxy;syz;sxz" name="stress" delim="," file="stress.txt"/>')
    elif stress:
        rows.append('<element_data data="sx;sy;sz;sxy;syz;sxz" name="stress" delim="," file="stress.txt">'
                    + ",".join(str(e) for e in stress) + "</element_data>")
    return "<Output><logfile>" + "".join(rows) + "</logfile></Output>"


def febio_exe() -> Path | None:
    """The real FEBio, as `asrp doctor` finds it (ASRP_FEBIO or the usual install folder); None if there is none."""
    import os

    for candidate in (os.environ.get("ASRP_FEBIO"), r"C:\Program Files\FEBioStudio\bin\febio4.exe"):
        if candidate and Path(candidate).is_file() and "standin" not in Path(candidate).name:
            return Path(candidate)
    return None


# --- slice 3: the current pointer, settings files, real processes ---------------------------------------------------


def current(session: Path) -> str | None:
    """The state the session's pointer names (3.2: current.json holds session_id and state_id)."""
    return json.loads((Path(session) / "current.json").read_bytes())["state_id"]


def settings_file(folder: Path, name: str = "my_settings.json", *, raw: bytes | None = None, **keys) -> Path:
    """An `asrp-session-settings/1` file (2.4): `keys` after the format, written as given (not canonical: the page's
    own example is not in key order either), or `raw` bytes."""
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    path.write_bytes(raw if raw is not None else json.dumps({"format": "asrp-session-settings/1", **keys}).encode())
    return path


def popen_cli(*args, extra_env: dict):
    """`python -m asrp_core.cli ARGS` as a child process that the test can kill (stdout and stderr to pipes)."""
    import subprocess

    return subprocess.Popen(c.argv(*args), cwd=c.REPO, env=c.env(extra_env), stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True, encoding="utf-8")


def wait_ready(ready: Path, proc, timeout: float = 120) -> int:
    """Wait until the stand-in wrote `ready` (it is hanging now); return the stand-in's own process id."""
    import time

    deadline = time.monotonic() + timeout
    while not Path(ready).is_file():
        if proc.poll() is not None:
            out, err = proc.communicate()
            raise AssertionError(f"the command ended (exit {proc.returncode}) before the solver hung\n{out}\n{err}")
        assert time.monotonic() < deadline, "the stand-in never reached its hang"
        time.sleep(0.05)
    return int(json.loads(Path(ready).read_text(encoding="utf-8"))["pid"])


def kill_tree(pid: int) -> None:
    """Kill a real process and every process it started (Windows: taskkill /T /F), as a user's kill would."""
    import subprocess

    subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, timeout=60)


def alive(pid: int) -> bool:
    """Whether a process with this id is still running (Windows API: an exit code of STILL_ACTIVE)."""
    import ctypes

    kernel = ctypes.windll.kernel32
    handle = kernel.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return False
    try:
        code = ctypes.c_ulong()
        kernel.GetExitCodeProcess(handle, ctypes.byref(code))
        return code.value == 259
    finally:
        kernel.CloseHandle(handle)


def gone(pid: int, timeout: float = 20) -> bool:
    import time

    deadline = time.monotonic() + timeout
    while alive(pid) and time.monotonic() < deadline:
        time.sleep(0.1)
    return not alive(pid)


def pc2_header(path: Path) -> dict:
    """The 32-byte little-endian PC2 header (3: POINTCACHE2, version, points, start, sample rate, samples)."""
    import struct

    magic, version, points, start, rate, samples = struct.unpack("<12siiffi", Path(path).read_bytes()[:32])
    return {"magic": magic, "version": version, "points": points, "start": start, "rate": rate, "samples": samples}


def run_febio(folder: Path, args: list[str], *, timeout: float = 1800):
    import os
    import subprocess

    exe = febio_exe()
    env = {**os.environ, "OMP_NUM_THREADS": "1", "MKL_NUM_THREADS": "1"}
    return subprocess.run([str(exe), *args, "-noconfig", "-silent"], cwd=folder, env=env, capture_output=True,
                          text=True, timeout=timeout)


# --- slice 4: return to neutral against a cold start (card acceptance 6; the cold reference is `--candidate-build`) ---


def trajectory_of_root(doc: dict, landmark_names: list[str]) -> dict:
    """The asrp-trajectory/1 a cold start gets for the same input as a root segment (3.1): every frame 0..end_frame,
    the segment's driver channels as given (an omitted one is absent and means rest, as at a root), the landmarks per
    name in `landmark_names` order (an omitted one is zero at every frame, as at a root), and the gravity window as
    the trajectory's settle_until_frame. Written from the two pages, not from either command's code."""
    frames = doc["end_frame"] - doc["start_frame"] + 1
    assert doc["start_frame"] == 0 and doc["initialization"]["kind"] == "gravity", "a gravity root only"
    zero = [[0.0, 0.0, 0.0]] * frames
    per_name = [doc["landmarks"].get(name, zero) for name in landmark_names]
    return {"format_version": "asrp-trajectory/1", "fps": doc["fps"], "frames": frames,
            "drivers": {k: [list(map(float, r)) for r in v] for k, v in doc["drivers"].items()},
            "landmarks": {"names": list(landmark_names),
                          "translations_mm": [[list(map(float, rows[f])) for rows in per_name] for f in range(frames)]},
            "settle_until_frame": doc["initialization"]["settle_until_frame"], "source": "tests/t47_session.py"}


def results_arrays(results: Path) -> dict[tuple[str, str, str], np.ndarray]:
    """{(object_id, surface_id, layer): array} of every available stream of a results.json (live state or run)."""
    m = json.loads(Path(results).read_bytes())
    return {(s["object_id"], s["surface_id"], s["layer"]): np.load(Path(results).parent / s["array"]["path"],
                                                                     allow_pickle=False)
            for s in m["streams"] if s["available"]}


def worst_against_cold(session_results: Path, cold_results: Path, frames: int) -> tuple[float, tuple]:
    """The largest coordinate difference (mm) between a session root and a cold start over frames 0..frames-1 of every
    stream both publish; both must publish the same available streams, each with at least `frames` rows."""
    a, b = results_arrays(session_results), results_arrays(cold_results)
    assert set(a) == set(b), (sorted(set(a) - set(b)), sorted(set(b) - set(a)))
    assert any(k[2] == "final" for k in a) and any(k[2] == "physics" for k in a), sorted(a)
    worst, where = 0.0, None
    for key in a:
        assert a[key].shape[0] >= frames and b[key].shape[0] >= frames, (key, a[key].shape, b[key].shape)
        d = float(np.abs(a[key][:frames] - b[key][:frames]).max())
        if d > worst or where is None:
            worst, where = max(worst, d), key
    return worst, where


def cold_start(revision: str, store: Path, profile, trajectory_doc: dict, folder: Path, env: dict, *,
               settings: dict | None = None, timeout: float = 600) -> Path:
    """`asrp build` then `asrp run BUILD MOTION --candidate-build` (2.4) on `trajectory_doc`; returns the run's
    results.json. The old run command prints no JSON, so only its exit code is checked."""
    build = folder / "build"
    c.ok(c.cli("build", revision, "--store", store, "--profile", profile, "--out", build, extra_env=env,
               timeout=timeout))
    motion = folder / "motion.json"
    motion.write_text(json.dumps(trajectory_doc), encoding="utf-8")
    more = []
    if settings is not None:
        path = folder / "settings.json"
        path.write_bytes(c.canonical({"format": "asrp-session-settings/1", **settings}))
        more = ["--settings", path]
    proc = c.cli("run", build, motion, "--candidate-build", "--store", store, "--runs-dir", folder / "runs", "--name",
                 "cold", "--threads", "1", *more, extra_env=env, timeout=timeout)
    assert proc.returncode == 0, proc.stdout[-800:] + proc.stderr[-800:]
    (results,) = (folder / "runs").rglob("results.json")
    return results



# --- the session tests' chain root -> A -> B (tests/test_t47_session.py, _transactions.py, _review.py) ---------------
# The root settles under gravity until SETTLE, then screws the plate to PLATE_A and turns the head (off-origin hinge) to
# HEAD_A; A moves the plate on to PLATE_B, omits the head (held turned), returns lm_a to zero explicitly, starts lm_b and
# omits lm_c (held at its non-zero rest, allowed at a root: 3.1); B names no channel.

ROOT_END, A_END, B_END = 8, 13, 16
SETTLE = 3
PLATE_A = mat(translation(0.6, -0.3, 0.45)) @ mat(turn_z(0.15, PLATE_PIVOT))
PLATE_B = mat(translation(1.0, -0.5, 0.2)) @ mat(turn_z(0.25, PLATE_PIVOT))
HEAD_A = 0.12  # rad about z through HEAD_PIVOT
LM_A_END = [0.0, 0.0, 0.5]
LM_C_REST = [0.1, 0.0, 0.0]


def rows(m) -> list[float]:
    return [float(x) for x in np.asarray(m).ravel()]


def screw_ramp(target: np.ndarray, n: int, start: np.ndarray | None = None) -> list[list[float]]:
    """n + 1 rigid rows from `start` (identity) to `target` along the screw between them (every row exactly rigid)."""
    a = np.eye(4) if start is None else start
    rel = np.linalg.inv(a) @ target
    return [rows(a @ se3_power(rel, i / n)) for i in range(n + 1)]


def root_doc() -> dict:
    still = [EYE] * (SETTLE + 1)
    moving = ROOT_END - SETTLE
    plate = still + screw_ramp(PLATE_A, moving)[1:]
    head = still + turn_ramp(0.0, HEAD_A, moving, HEAD_PIVOT)[1:]
    lm_a = [[0.0, 0.0, 0.0]] * (SETTLE + 1) + lm_rows([0, 0, 0], LM_A_END, moving)[1:]
    return segment(0, ROOT_END, initialization={"kind": "gravity", "settle_until_frame": SETTLE},
                   drivers={"plate_drive": plate, "head": head},
                   landmarks={"lm_a": lm_a, "lm_c": [LM_C_REST] * (ROOT_END + 1)})


def child_a_doc() -> dict:
    n = A_END - ROOT_END
    lm_a = [LM_A_END, [0.0, 0.0, 0.2], [0.0, 0.0, 0.0], [0.0, 0.0, 0.0], [0.0, 0.0, 0.0], [0.0, 0.0, 0.0]]
    return segment(ROOT_END, A_END, drivers={"plate_drive": screw_ramp(PLATE_B, n, PLATE_A)},
                   landmarks={"lm_a": lm_a, "lm_b": lm_rows([0, 0, 0], [0.2, 0.2, 0.0], n)})


def child_b_doc() -> dict:
    return segment(A_END, B_END)


def probe_doc(tag: int) -> dict:
    """A child of the root like A with its own plate end: never the same request as another tag (no reuse)."""
    target = PLATE_B @ mat(translation(0.0, 0.0, 0.01 * tag))
    return segment(ROOT_END, A_END, drivers={"plate_drive": screw_ramp(target, A_END - ROOT_END, PLATE_A)})


def root_variant(tag: int) -> dict:
    """The root with its own plate end, for the same reason."""
    doc = root_doc()
    target = PLATE_A @ mat(translation(0.01 * tag, 0.0, 0.0))
    doc["drivers"] = {**doc["drivers"], "plate_drive": [EYE] * (SETTLE + 1) + screw_ramp(target, ROOT_END - SETTLE)[1:]}
    return doc


CHAIN = [root_doc(), child_a_doc(), child_b_doc()]


# --- the session kit: one scene per test module, sessions made from it, advances with a solver journal ---------------


class World:
    pass


class Session:
    def __init__(self, path: Path, created: dict):
        self.path, self.created, self.states = Path(path), created, {}

    @property
    def id(self) -> str:
        return self.created["session_id"]


def make_world(tmp: Path, **v1) -> World:
    """The hanging cube, its v2 store, profile, stand-in and the chain's segment files."""
    w = World()
    w.tmp, w.counter = tmp, 0
    w.store = tmp / "store"
    w.v1 = make_v2(tmp / "cube", w.store, holds="hanging", **v1)
    w.revision = w.v1["revision"]
    w.profile = write_profile(tmp)
    w.env = standin(tmp / "standin")
    w.sag_mm = expected_sag_mm(w.v1)
    w.sag = w.sag_mm * K  # febio length: the stand-in sags the free tissue by exactly what check (c) expects
    w.ids = objects(w.revision, w.store)
    w.seg = {name: write_segment(tmp / "segments", f"{name}.json", doc)
             for name, doc in zip(("root", "a", "b"), CHAIN, strict=True)}
    return w


def journal_env(w, tag: str, base: dict | None = None, **spec) -> tuple[dict, Path]:
    """The stand-in's environment with a spec (`spec` keys) and a fresh journal folder of its calls."""
    w.counter += 1
    name = f"{w.counter:03d}_{tag}"
    folder = w.tmp / "journals" / name
    return spec_env(base or w.env, w.tmp / "specs", {"journal": str(folder), "sag": w.sag, **spec}, name), folder


def calls(folder: Path) -> list[dict]:
    if not Path(folder).is_dir():
        return []
    return [json.loads((p / "call.json").read_text(encoding="utf-8")) for p in sorted(Path(folder).iterdir())]


def seg(w, tag: str, doc) -> Path:
    w.counter += 1
    return write_segment(w.tmp / "segments", f"{w.counter:03d}_{tag}.json", doc)


def advance_in(w, s: Session, parent: str, segment_path: Path, tag: str, *more, base=None, timeout=600, **spec):
    """`session advance` on `s` with a journal; (process, journal folder)."""
    env, folder = journal_env(w, tag, base=base, **spec)
    return advance(s.path, parent, segment_path, env, *more, timeout=timeout), folder


def advance_ok(w, s: Session, parent: str, segment_path: Path, tag: str, *more, **kw):
    proc, folder = advance_in(w, s, parent, segment_path, tag, *more, **kw)
    assert proc.returncode == 0, (tag, proc.stdout, proc.stderr)
    assert proc.stderr == ""
    return c.ok(proc), folder


def session(w, tag: str, chain=("root", "a"), *, store: Path | None = None, env: dict | None = None,
            threads: int = 1, more=()) -> Session:
    """A new session of w's revision, advanced along `chain` (names of w.seg)."""
    w.counter += 1
    path = w.tmp / "s" / f"{w.counter:03d}"  # short: 2.9 refuses an --out longer than 100 characters
    s = Session(path, c.ok(create(w.revision, store or w.store, path, env or w.env, profile=w.profile,
                                  threads=threads, more=more)))
    parent = "root"
    for name in chain:
        out, _ = advance_ok(w, s, parent, w.seg[name], f"{tag}_{name}")
        s.states[name] = parent = out["state_id"]
    return s


def sd(s: Session, state: str) -> Path:
    return state_dir(s.path, s.states.get(state, state))


def names(s: Session) -> list[str]:
    return published_states(s.path)


def pointer(s: Session) -> bytes:
    return (s.path / "current.json").read_bytes()


def clear(s: Session, state: str, env: dict | None = None):
    return c.cli("session", "clear-archive", s.path, "--state", s.states.get(state, state), extra_env=env)


def settings_sha256(session_path: Path, interpolation: str) -> str:
    """3.2 / G-8: sha256(canonical({"solver_settings": session.json#/solver_settings, "segment_settings": ...}))."""
    solver = json.loads((Path(session_path) / "session.json").read_bytes())["solver_settings"]
    return sha(c.canonical({"solver_settings": solver,
                            "segment_settings": {"interpolation": interpolation, "smooth_samples_per_substep": 4}}))


def rigid_set_nodes(root_input: "Input") -> set[int]:
    """Every node a rigid boundary condition of the root input holds (the hard-attached tissue nodes among them)."""
    sets = {s.get("name"): {int(x) for x in s.text.split(",")} for s in root_input.root.iter("NodeSet")}
    out = set()
    for bc in root_input.root.find("Boundary"):
        if bc.get("type") == "rigid":
            out |= sets[bc.get("node_set")]
    return out


def node_of_display(w) -> list[int]:
    """FEBio node id of each display vertex, found by coordinates in the root input (geometric mm x K)."""
    nodes = {}
    for n in w.root_input.root.find("Mesh/Nodes"):
        nodes[tuple(round(float(x) / K, 9) for x in n.text.split(","))] = int(n.get("id"))
    tissue, _ = w.root_input.element_node_sets()
    out = []
    for p in np.asarray(w.v1["display"]):
        key = tuple(round(float(x), 9) for x in p)
        assert key in nodes and nodes[key] in tissue
        out.append(nodes[key])
    return out


def expected_physics(w, f: int) -> np.ndarray:
    """The stand-in's rule (w needs root_input and effective): every tissue node follows the plate; a node in no rigid
    set also sags by the stand-in's sag along -z once the run has started (frame 0 is the rest pose)."""
    rest = np.asarray(w.v1["display"])
    m = w.effective["plate_drive"][f]
    moved = rest @ m[:3, :3].T + m[:3, 3]
    if f > 0:
        held = rigid_set_nodes(w.root_input)
        moved[np.array([n not in held for n in node_of_display(w)]), 2] -= w.sag_mm
    return moved


_WORLDS: dict = {}


def shared_world(factory, **v1) -> World:
    """One scene per pytest run for the same `make_world` arguments: modules that only add sessions under their own
    folder names and never change the store share it instead of each writing and inspecting a store."""
    key = tuple(sorted(v1.items()))
    if key not in _WORLDS:
        _WORLDS[key] = make_world(factory.mktemp(f"t47w{len(_WORLDS)}"), **v1)
    return _WORLDS[key]
