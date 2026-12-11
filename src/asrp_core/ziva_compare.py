"""`asrp compare`: one surface of a results manifest against a Ziva export (T-55; store-and-results-interface.md 2.7,
RULINGS R-1; docs/07 section 4.2).

    asrp compare RESULTS ZIVA --object OBJECT --surface SURFACE --out OUT [--ziva-physics STREAM]
                 [--ziva-final STREAM] [--ziva-driver SOURCE_NAME] [--target FILE]

    compare_results(...) -> the report (also written)

Ours is read from the manifest only: the selected (object, surface) and layer, its reference rest rows in their
original order, its absolute frames and fps, and the rigid track of the driver Ziva's joint is paired with. Each given
Ziva stream pairs with the layer of its option. The pairing gate (R-1), in this order, refuses at the first difference:
the same vertex count; the same face table when the export's topology is fixed (Ziva re-triangulates the lips per
frame, `topology_varies`, and then frame 0's triangles are no identity); frame 0 within PACKAGE_TOLERANCE_MM of our
rest rows, row by row; the same frame count at the same fps; the driver frame by frame within SAME_JAW_TOLERANCE.
A point count alone never pairs two surfaces. A refused pairing writes nothing.

Ziva's points are scene units of the export's declared `linear_unit`, converted once through asrp_core.asset.coords:
`cm` is the lab's scene, whose scale is ADR-31's (the same rule as `import-bundle`), `mm` is one to one; any other unit
is refused. The rest gate then shows whether the conversion fits.

writes into OUT (staged in a sibling folder and moved there whole):

    compare_report.json   numbers only: per layer and frame the mean / p95 / max distance (mm), the pairing's evidence,
                          the distance to the artist's target pose or why it is not available. No pass line (ADR-17).
    heatmap.json          the header of the heat-map data
    heatmap_<layer>.f32   per frame, per vertex: the distance in mm, little-endian float32, frame-major
    ziva_playback/        Ziva's surface as a playback package (playback.json, playback.pc2[, playback_final.pc2])

The folder holds lab data (Ziva's shapes), so it must be outside the repository, or under its git-ignored runs/.
"""

import datetime
import json
import os
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from asrp_core import (
    build,
    compare,
    export_playback,
    landmark_geometry,
    playback,
    results,
    ziva_export,
)
from asrp_core import revision_store as store
from asrp_core.asset import coords
from asrp_core.revision_store import RevisionError

FORMAT = "asrp-compare/2"
HEATMAP_FORMAT = "asrp-heatmap/1"
REPORT, HEATMAP = "compare_report.json", "heatmap.json"
PACKAGE = "ziva_playback"
TARGET_START, TARGET_END = "x_middleres_OrbicularisOris0", "x_middleres_OrbicularisOris1"  # names in the lab's file
PACKAGE_TOLERANCE_MM = 1e-4
SAME_JAW_TOLERANCE = 1e-9  # largest difference of one element of the jaw's 4x4 transform (rotation unitless, translation mm)
UNITS = {"cm": coords.DEFAULT_MM_PER_SCENE_UNIT, "mm": 1.0}  # mm per scene unit by the export's linear_unit (ADR-31)
LAYERS = ("physics", "final")
# the `role` an export writes for a stream, by the layer whose option may take it (2.7): the two layers agree at frame
# 0 in count, frames and driver, so no pairing gate tells them apart, and a stream of the other layer is refused
ROLES = {"physics": ("physics", "body_physics"), "final": ("final",)}
REPO =Path(__file__).resolve().parents[2]

TOPOLOGY_NOTE = (
    "Ziva re-triangulates the lips every frame (polyTriangulate); the vertex numbering and count do not change. "
    "This package has fixed topology, so it carries ONE connectivity: the triangles of frame 0 (the export's rest "
    "OBJ). The points are compared and played in the export's own vertex order; the connectivity of any later "
    "frame is not carried and not claimed to match")


class CompareRunError(ValueError):
    """The comparison cannot be made as asked; the message says why and what to do."""


@dataclass
class Side:
    """One result, in the core's units (mm, Z up). `jaw` is the jaw's motion as 4x4 column-vector transforms in mm,
    one per frame; None when it is not known."""

    label: str
    physics: np.ndarray
    final: np.ndarray | None = None
    final_missing: str = ""
    jaw: np.ndarray | None = None
    jaw_missing: str = ""


MOVES_MM = 1e-9  # a rigid track moves when an element leaves the identity by more than this (float noise of a still body stays below)

def _invalid(message, at=None, expected=None, actual=None):
    return RevisionError("invalid", message, at, expected, actual)


def check_out_folder(out) -> Path:
    """The output folder, resolved, or an error: the folder holds Ziva's shapes (lab data), so it must not be
    inside this repository's tree unless git ignores it (that is `runs/`). Outside the repository it is free."""
    out = Path(out).resolve()
    inside = REPO == out or REPO in out.parents
    if not inside or not (REPO / ".git").exists():
        return out
    try:
        ignored = subprocess.run(["git", "-C", str(REPO), "check-ignore", "-q", "--no-index", str(out)],
                                 capture_output=True, timeout=30).returncode == 0
    except (OSError, subprocess.SubprocessError):
        ignored = (out.relative_to(REPO).parts or ("",))[0] == "runs"
    if not ignored:
        raise CompareRunError(
            f"{out} is inside the repository and git does not ignore it. The comparison holds Ziva's shapes, which "
            "are the lab's data and must never be committed: give a folder outside the repository, or one under "
            "runs/ (which git ignores)")
    return out


# --- ours: one surface of a results manifest -------------------------------------------------------------------


@dataclass
class Ours:
    layers: dict  # layer -> (frames, vertices, 3) float64, mm, Z up
    rest_mm: np.ndarray
    faces: list
    fps: float
    frames: list
    results_sha256: str
    kind: str
    jaw: np.ndarray | None
    channel: str | None
    driver_object: str | None = None
    groups: dict | None = None  # attachment id -> (vertex indices, the target's track, target object id, label)
    settle: int | None = None  # index of the root segment's settle_until_frame in `frames`
    snapshot: object = None


def _array(root: Path, stream: dict, shape: tuple) -> np.ndarray:
    ref = stream["array"]
    if stream["first_row"] != 0 or stream["shape"] != list(shape):
        raise _invalid("The stream does not fit the timeline and the rest surface", ref["path"], list(shape),
                       stream["shape"])
    data = export_playback._file(root, ref)
    if stream["dtype"] == "float64":
        return export_playback.read_npy(data, ref["path"], shape)
    return export_playback.read_pc2(data, ref["path"]).astype(np.float64)


def _driver(root: Path, manifest: dict, source: str | None, frames: int):
    """(rows, what) of our rigid motion that Ziva's joint `source` is paired with. A live state's driver whose channel
    is that name gives the track of a body that follows it; otherwise the one motion of the rigid tracks that is not
    the identity (none moving: the identity). Two different moving tracks and no channel of that name are ambiguous
    and refused: a guess would compare the wrong bone."""
    tracks = manifest.get("rigid_tracks") or []
    if source is None:  # a body that stays at the identity (a gravity settle) needs no driver pairing (2.7)
        if any(np.abs(np.asarray(t["transforms"], dtype=np.float64).reshape(-1, 4, 4) - np.eye(4)).max() > MOVES_MM
               for t in tracks):
            raise RevisionError("usage", "Give --ziva-driver SOURCE_NAME: these results move rigid bodies, and the "
                                "pairing compares the driver frame by frame", "--ziva-driver")
        return None, None, None
    if not tracks:
        raise _invalid("These results have no rigid track to pair Ziva's driver with", "rigid_tracks", None, source)
    rows = {t["object_id"]: np.asarray(t["transforms"], dtype=np.float64).reshape(-1, 4, 4) for t in tracks}
    if manifest["subject"]["kind"] == "session_state":  # a live state's build names the channel: no guess (2.7)
        record = results.read_json_member(root.parent.parent / "build", "build.json")
        named = [d["id"] for d in record["drivers"] if d["channel"] == source]
        followers = [b["object_id"] for b in record["bodies"] if named and b.get("driver_id") == named[0]]
        if not followers or followers[0] not in rows:
            raise _invalid(f"No rigid body of these results follows a driver channel called {source!r}",
                           "--ziva-driver", sorted(d["channel"] for d in record["drivers"]), source)
        return rows[followers[0]], f"channel {source}", followers[0]
    # an exported state carries no build, so the channel cannot be looked up: the one moving body, said so below
    moving = {}
    for oid, a in rows.items():
        if np.abs(a - np.eye(4)).max() > MOVES_MM:
            moving.setdefault(a.tobytes(), (oid, a))
    if len(moving) > 1:
        raise _invalid(f"No driver channel is called {source!r} and {len(moving)} rigid bodies move differently: "
                       "which one Ziva's joint is cannot be told", "--ziva-driver",
                       sorted(oid for oid, _ in moving.values()), source)
    unchecked = f": an exported state carries no build, so the channel {source!r} is not checked"
    if not moving:
        return np.broadcast_to(np.eye(4), (frames, 4, 4)), "no rigid body moves" + unchecked, None
    oid, a = next(iter(moving.values()))
    return a, f"the one moving rigid body {oid}" + unchecked, oid


def read_ours(path: Path, object_id: str, surface_id: str, layers, source: str | None) -> Ours:
    read = results.inspect(path)
    manifest = read.manifest
    root = (path.parent if path.is_file() else path).resolve()
    fps, frames, _ = export_playback._timeline(manifest)
    if frames[0] != 0:  # 2.7 pairs frame 0 with the rest surface; a continuation state does not hold frame 0
        raise RevisionError("unsupported", f"This state continues its parent from frame {frames[0]}: the pairing "
                            "holds Ziva's frame 0 against the rest surface (2.7), and frame 0 is the root state's. "
                            "Compare a root state", "results.json#/timeline", 0, frames[0])
    arrays = {}
    for layer in layers:
        surface, arrays[layer] = export_playback._select(manifest, object_id, surface_id, layer)
    rest, faces = export_playback._rest(results.rest_root(root, surface), surface)
    shape = (len(frames), len(rest), 3)
    arrays = {layer: _array(root, stream, shape) for layer, stream in arrays.items()}
    jaw, channel, driver_object = _driver(root, manifest, source, len(frames))
    ours = Ours(arrays, np.asarray(rest, dtype=np.float64), faces, float(fps), list(frames), read.sha256,
                manifest["subject"]["kind"], jaw, channel, driver_object)
    tracks = {t["object_id"]: np.asarray(t["transforms"], dtype=np.float64).reshape(-1, 4, 4)
              for t in manifest.get("rigid_tracks") or []}
    # a root state: a live one's settle frame is in its digest-bound effective input; a package carries its segment
    init = results.read_json_member(root, "input.json" if ours.kind == "session_state" else "segment.json").get(
        "initialization") or {}
    settle = init.get("settle_until_frame")
    ours.settle = ours.frames.index(settle) if settle in ours.frames and settle else None
    if ours.kind == "session_state":  # the attachment table and the landmark binding live in the sealed build
        ours.snapshot = build.load(root.parent.parent / "build")
        ours.groups = {}
        for row in ours.snapshot.attachments_by_id.values():  # the build record's rows, not a solver's groups
            if row["source_surface_id"] == surface_id and row["target_object_id"] in tracks:
                index = np.asarray([s["vertex"] for s in row["support"] if s["weight"] > 0], dtype=np.int64)
                # keyed by attachment id (2.7); a label only from a field any profile may write, never a solver group
                ours.groups[row["id"]] = (index, tracks[row["target_object_id"]], row["target_object_id"],
                                          {})
    return ours


def training_shape(ours: Ours, root: Path, object_id: str, surface_id: str) -> tuple[np.ndarray | None, str]:
    """The training shape (ADR-25): the rest shape plus the landmark-skinned displacement of the state's own segment,
    no physics, through `landmark_geometry`; or None and why not."""
    if ours.snapshot is None:
        return None, "an exported state carries no landmark binding; compare the live state"
    skin = ours.snapshot.skins.get(object_id, {}).get(surface_id)
    if skin is None:
        return None, "the selected surface has no landmark binding"
    # the effective input bound by the state's identity (3.2): every bound landmark channel, every frame
    channels = results.read_json_member(root, "input.json")["landmarks"]
    missing = [name for name in skin.names if name not in channels]
    if missing:
        return None, f"the state's effective input has no landmark {missing[0]!r}"
    moved = np.stack([np.asarray(channels[name], dtype=np.float64) for name in skin.names], axis=1)
    moved = moved[len(moved) - len(ours.frames):]  # a child state does not publish its row 0
    rest = np.asarray(skin.rest_world, dtype=np.float64)[:, :3, 3]
    model = landmark_geometry.LipModel(tuple(skin.names), np.asarray(skin.weights, dtype=np.float64),
                                       coords.from_mm_zup(rest, 1.0), ours.rest_mm, "rest", 1.0)
    return np.stack([coords.to_mm_zup(landmark_geometry.final_shape(model, None, coords.from_mm_zup(rest + d, 1.0)),
                                      1.0) for d in moved]), ""


# --- Ziva's side and the pairing gate (R-1) ----------------------------------------------------------------------


def pair(folder: Path, streams: dict, ours: Ours, source: str | None) -> dict:
    """{"mm_per_scene_unit", "unit", "fps", "layers": {layer: (points mm, identity, real frames)}, "jaw",
    "triangles", "rest_max_mm", "faces"}; refused at the first difference."""
    try:
        report = ziva_export.session(folder)
        unit = report.get("linear_unit")
        if unit not in UNITS:
            raise RevisionError("unsupported", "The export's linear unit has no known scale", "session_report.json"
                                "#/linear_unit", sorted(UNITS), unit)
        mm = UNITS[unit]
        out = dict(unit=unit, mm_per_scene_unit=mm, fps=float(report.get("fps", 0)), layers={})
        rest_worst, notes, triangles = 0.0, {}, {}  # each stream keeps its own face note and triangles
        for layer, sid in streams.items():
            ident = ziva_export.identity(folder, sid)
            if ident["role"] not in ROLES[layer]:
                raise _invalid(f"Ziva's {sid} is written as role {ident['role']!r}; --ziva-{layer} takes "
                               f"{' or '.join(ROLES[layer])} only: the layers agree at frame 0, so a stream of the "
                               "other layer would pass every gate and be compared as the wrong one",
                               f"--ziva-{layer}", list(ROLES[layer]), ident["role"])
            if not ident["complete"]:
                raise _invalid(f"Ziva's {sid} cannot be used as a complete run: {'; '.join(ident['why_not_complete'])}",
                               sid)
            if ident["vertices"] != len(ours.rest_mm):
                raise _invalid(f"Ziva's {sid} has {ident['vertices']} vertices, the selected surface "
                               f"{len(ours.rest_mm)}", f"{sid}/vertices", len(ours.rest_mm), ident["vertices"])
            _, tri = ziva_export.rest_faces(folder, sid)
            triangles[layer] = tri
            if ident["topology"]["varies_per_frame"]:
                notes[layer] = "not compared: the export re-triangulates per frame, so frame 0's triangles are no identity"
            else:
                _same_faces(ours.faces, tri, sid)
                notes[layer] = "the same face table"
            points, real = ziva_export.read_points(folder, sid)
            points = np.stack([coords.to_mm_zup(f, mm) for f in points])
            gap = np.linalg.norm(points[0] - ours.rest_mm, axis=1)
            if gap.max() > PACKAGE_TOLERANCE_MM:
                row = int(np.flatnonzero(gap > PACKAGE_TOLERANCE_MM)[0])
                raise _invalid(f"Frame 0 of Ziva's {sid} is {gap[row]:.3g} mm from our rest row {row} (gate "
                               f"{PACKAGE_TOLERANCE_MM:g} mm): not the same surface in the same order",
                               f"{sid}/frame 0/row {row}", PACKAGE_TOLERANCE_MM, float(gap[row]))
            rest_worst = max(rest_worst, float(gap.max()))
            if out["fps"] != ours.fps or real != ours.frames:
                raise _invalid(f"Ziva's {sid} holds {len(real)} frames at {out['fps']:g} fps, ours {len(ours.frames)} at "
                               f"{ours.fps:g}: compare the same frames of the same motion", f"{sid}/frames",
                               [len(ours.frames), ours.fps], [len(real), out["fps"]])
            out["layers"][layer] = (points, ident, real)
        reals = {tuple(v[2]) for v in out["layers"].values()}
        if len(reals) > 1:
            raise _invalid("The two Ziva streams hold different frames", "--ziva-final")
        jaw, real = None, next(iter(out["layers"].values()))[2]
        if source is not None:
            jaw = ziva_export.body_transforms(folder, source, mm, real)
        else:
            out["jaw"], out["still"] = _ziva_still(folder, mm, real)
    except ziva_export.ZivaExportError as exc:
        raise _invalid(str(exc), str(folder)) from None
    if source is not None:
        out["jaw"] = check_same_jaw_motion(Side("ours", ours.layers[next(iter(ours.layers))], jaw=ours.jaw),
                                           Side("ziva", np.empty((0, 0, 3)), jaw=jaw))
    faces = (next(iter(notes.values())) if len(set(notes.values())) == 1
             else "; ".join(f"{layer}: {note}" for layer, note in notes.items()))
    out.update(rest_max_mm=rest_worst, faces=faces, triangles=triangles, jaw_rows=jaw)
    return out


def _ziva_still(folder: Path, mm: float, frames: list) -> tuple[float, str]:
    """(largest element difference, how it was checked) when no entry of Ziva's motion.json moves over `frames`;
    refused otherwise (2.7). Our side is already known to be still (`_driver`), so with no --ziva-driver the pairing
    holds only when Ziva's run is still too: every entry, the landmark locators included, within SAME_JAW_TOLERANCE
    of its own frame-0 pose."""
    motions = ziva_export.all_motions(folder, mm, frames)
    if not motions:
        raise _invalid("Ziva's motion.json lists no entry, so whether its run moved cannot be told: give "
                       "--ziva-driver SOURCE_NAME", "--ziva-driver")
    worst = {name: float(np.abs(rows - np.eye(4)).max()) for name, rows in motions.items()}
    moving = sorted(name for name, d in worst.items() if not d <= SAME_JAW_TOLERANCE)
    if moving:
        raise RevisionError("usage", f"Give --ziva-driver SOURCE_NAME: no rigid body of ours moves, but "
                            f"{len(moving)} entries of Ziva's motion.json do ({', '.join(moving[:5])}"
                            f"{', ...' if len(moving) > 5 else ''}): which joint is paired with ours must be named",
                            "--ziva-driver")
    return max(worst.values()), (f"no rigid body of ours moves and none of the {len(motions)} entries of Ziva's "
                                 f"motion.json moves (each within {SAME_JAW_TOLERANCE:g} of its frame-0 pose)")


def _turn(face) -> tuple:
    """A triangle with its smallest vertex first, its winding kept: (2, 0, 1) -> (0, 1, 2), (0, 2, 1) stays."""
    k = face.index(min(face))
    return tuple(face[k:] + face[:k])


def _same_faces(ours_faces, theirs_triangles, sid: str) -> None:
    """Refuse a face table that differs from ours: triangles compared up to rotation (a flipped one differs), a quad
    matched by either of its two triangulations; a face of more sides would need a triangulation choice, refused."""
    left = {}
    for t in theirs_triangles:
        key = _turn([int(i) for i in t])
        left[key] = left.get(key, 0) + 1
    count = sum(left.values())
    for n, face in enumerate(ours_faces):
        face = [int(i) for i in face]
        options = {3: lambda f: [[f]], 4: lambda f: [[f[:3], [f[0], *f[2:]]], [f[1:], [f[0], f[1], f[3]]]]}
        if len(face) not in options:
            raise _invalid(f"Face {n} of the selected surface has {len(face)} sides: which triangles Ziva made of it "
                           "is a choice that cannot be compared", f"{sid}/faces/{n}", "3 or 4 sides", len(face))
        for split in options[len(face)](face):
            keys = [_turn(t) for t in split]
            if all(left.get(k, 0) >= keys.count(k) for k in keys):
                for k in keys:
                    left[k] -= 1
                count -= len(keys)
                break
        else:
            raise _invalid(f"Ziva's {sid} has another face table than the selected surface: our face {n} {face} is not "
                           "among its triangles with the same winding", f"{sid}/faces/{n}", face, None)
    if count:
        extra = next(k for k, v in left.items() if v)
        raise _invalid(f"Ziva's {sid} has {count} triangles more than the selected surface", f"{sid}/faces",
                       None, list(extra))


def check_same_jaw_motion(ours: Side, theirs: Side) -> float:
    """Refuse two runs of different jaw motions; return the largest element difference when they are the same.

    Both jaws are taken relative to their own first frame (Ziva's reader already does that; ours is rest-relative, so
    it is multiplied by the inverse of its first frame). Every element of every frame's 4x4 transform must agree
    within SAME_JAW_TOLERANCE: the same motion on both sides agrees to about 1e-13 (docs/13 E-19), a jaw 0.1 degree
    off differs by about 1.7e-3. When either side's jaw is not known, the motions cannot be matched, which is refused
    as well: a difference between two runs is meaningless when it is not known that they did the same thing."""
    for side in (ours, theirs):
        if side.jaw is None:
            raise CompareRunError(f"cannot tell whether both runs did the same jaw motion: {side.label}: "
                                  f"{side.jaw_missing or 'the jaw motion is not known'}")
    arrays = {}
    for side in (ours, theirs):
        try:
            arrays[side.label] = np.asarray(side.jaw, dtype=np.float64)
        except (TypeError, ValueError):
            raise CompareRunError(f"the {side.label} jaw motion is not an array of numbers") from None
        if arrays[side.label].ndim != 3 or arrays[side.label].shape[0] < 1 or arrays[side.label].shape[1:] != (4, 4):
            raise CompareRunError(f"the {side.label} jaw motion has shape {arrays[side.label].shape}; it must be "
                                  "(frames, 4, 4) with at least one frame")
        bad = np.argwhere(~np.isfinite(arrays[side.label]).all(axis=(1, 2)))
        if len(bad):
            who = "Ziva's export" if side.label == "ziva" else "our run"
            raise CompareRunError(f"the jaw transform of {who} is not finite (NaN or infinite) at frame "
                                  f"{int(bad[0][0])}; the motions cannot be compared")
    a, b = arrays[ours.label], arrays[theirs.label]
    if a.shape != b.shape:
        raise CompareRunError(f"the two runs have jaw motions of different length: ours {a.shape[0]} frames, "
                              f"Ziva's {b.shape[0]}")
    try:
        a = a @ np.linalg.inv(a[0])
    except np.linalg.LinAlgError:
        raise CompareRunError("our jaw transform of the first frame cannot be inverted") from None
    difference = np.abs(a - b)
    if not np.all(np.isfinite(difference)) or difference.max() > SAME_JAW_TOLERANCE:
        worst = int(np.nanargmax(difference.reshape(len(a), -1).max(axis=1))) if np.any(np.isfinite(difference)) else 0
        raise CompareRunError(
            f"the two runs did not do the same jaw motion: the jaw's 4x4 transform differs by "
            f"{float(np.nanmax(difference)):.3g} at frame {worst} (allowed {SAME_JAW_TOLERANCE:g}). A comparison of "
            "two different motions says nothing; compare our run of the motion the Ziva export holds")
    return float(difference.max())


def read_target(path, mm_per_scene_unit: float) -> dict:
    """The artist's target pose from the lab's file (`dataV22_phoneme_AA_for_d2.py`): the start shape (`...0`) and
    the target shape (`...1`, the set the card names) of the lips, in mm, Z up. The file is parsed, never run."""
    import ast

    path = Path(path)
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except (OSError, SyntaxError, ValueError) as e:
        raise CompareRunError(f"the target file {path.name} cannot be read: {e}") from None
    found = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name) \
                and node.targets[0].id in (TARGET_START, TARGET_END):
            found[node.targets[0].id] = np.asarray(ast.literal_eval(node.value), dtype=np.float64)
    if TARGET_END not in found:
        raise CompareRunError(f"the target file {path.name} has no {TARGET_END}; it is not the lab's target file")
    for name, a in found.items():
        if a.ndim != 2 or a.shape[1] != 3:
            raise CompareRunError(f"{name} in {path.name} is not a list of (x, y, z) points")
    return {"file": path.name, "end": coords.to_mm_zup(found[TARGET_END], mm_per_scene_unit),
            "start": coords.to_mm_zup(found[TARGET_START], mm_per_scene_unit) if TARGET_START in found else None}


# --- the report ---------------------------------------------------------------------------------------------


def _round(values, digits: int = 6):
    if isinstance(values, dict):
        return {k: _round(v, digits) for k, v in values.items()}
    if isinstance(values, (list, tuple)):
        return [_round(v, digits) for v in values]
    if isinstance(values, (float, np.floating)):
        return round(float(values), digits)
    if isinstance(values, np.integer):
        return int(values)
    return values


def _not_available(reason: str) -> dict:
    return {"available": False, "reason": reason}


def _target_distance(shape: np.ndarray, target: dict, end_frame: int) -> dict:
    stats = compare.distance_to_target(shape, target["end"])
    out = {"per_frame": {k: stats[k] for k in ("mean_mm", "p95_mm", "max_mm")},
           "at_frame": {"frame": end_frame, **{k: stats[k][end_frame] for k in ("mean_mm", "p95_mm", "max_mm")}}}
    if target["start"] is not None:
        initial = compare.distance_to_target(target["start"][None], target["end"])
        out["initial_distance_mm"] = {k: initial[k][0] for k in ("mean_mm", "p95_mm", "max_mm")}
        out["final_over_initial"] = {k: (out["at_frame"][k] / initial[k][0] if initial[k][0] > 0 else None)
                                     for k in ("mean_mm", "p95_mm", "max_mm")}
    return out


def build_report(ours: Side, theirs: Side, groups: dict | None, *, settle_frame: int | None = None,
                 training: np.ndarray | None = None, training_missing: str = "", target: dict | None = None,
                 target_missing: str = "no target pose file was given (--target)") -> tuple[dict, dict]:
    """The numbers. Returns (report parts, heat maps): {"layers", "indicators", "rest_agreement", "frames"} and
    {"physics": (F, V) mm, "final": (F, V) mm or absent}. Everything else in the report is the caller's record."""
    a, b = (ours.physics, theirs.physics) if ours.physics is not None else (ours.final, theirs.final)
    if a.shape != b.shape:
        raise CompareRunError(
            f"the two results differ in size: ours {a.shape[0]} frames of {a.shape[1]} "
            f"vertices, Ziva's {b.shape[0]} frames of {b.shape[1]}; compare the same "
            "frames of the same mesh")
    frames, vertices = a.shape[:2]
    layers, heat = {}, {}
    if ours.physics is not None:
        layers["physics"] = {"what": "the surface before the landmark layer (Ziva: before its skin deformer)",
                             **compare.per_frame(ours.physics, theirs.physics)}
        heat["physics"] = compare.distances(ours.physics, theirs.physics)
    else:
        layers["physics"] = _not_available("no Ziva stream was given for the physics layer (--ziva-physics)")
    if ours.final is not None and theirs.final is not None:
        layers["final"] = {"what": "the lips after the landmark layer (Ziva: after skinCluster7)",
                           **compare.per_frame(ours.final, theirs.final)}
        heat["final"] = compare.distances(ours.final, theirs.final)
    else:
        layers["final"] = _not_available("; ".join(r for r in (ours.final_missing, theirs.final_missing) if r)
                                         or "one side has no final shape")
    end_frame = None
    if ours.jaw is not None:
        moving = np.flatnonzero(np.abs(np.diff(ours.jaw, axis=0)).reshape(frames - 1, -1).max(axis=1) > 1e-9)
        end_frame = int(moving[-1]) + 1 if len(moving) else None
    indicators = {}

    # the distance to the artist's target pose (ADR-25): the final shapes, and the training shape
    if target is None:
        indicators["distance_to_target"] = _not_available(target_missing)
    elif target["end"].shape != (vertices, 3):
        raise CompareRunError(f"the target pose has {target['end'].shape[0]} vertices, the lips {vertices}")
    else:
        at = end_frame if end_frame is not None else frames - 1
        d = {"available": True, "target_file": target["file"], "set": "the `1` set (the target shape; the card's "
             "'frame 50' group, docs/03 section 13.7)", "frame_looked_at": at,
             "frame_looked_at_is": "the last frame the jaw moves" if end_frame is not None else "the last frame",
             "notes": ["not a pass line, not a material error (ADR-17, ADR-25)",
                       "the playback's final shape is not the training shape: in playback the physics carries the "
                       "lower lip along with the jaw, so it can be far from the target (docs/13 E-13)"]}
        d["training_shape"] = (_target_distance(training, target, at) if training is not None
                               else _not_available(training_missing))
        d["ours_final"] = (_target_distance(ours.final, target, at) if ours.final is not None
                           else _not_available(ours.final_missing))
        d["ziva_final"] = (_target_distance(theirs.final, target, at) if theirs.final is not None
                           else _not_available(theirs.final_missing))
        indicators["distance_to_target"] = d

    # the follow ratio of every attachment of the surface to a rigid body (docs/07 section 4.2), physics layer only
    definition = ("sum(u . r) / sum(r . r) over the attachment's vertices; u = their displacement from the reference "
                  "frame, r = where they would go if glued to the body (its rigid motion between the same two "
                  "frames); 1 follows the body, 0 does not, negative goes the other way (docs/07 section 4.2)")
    follow = {}
    for name, value in (groups or {}).items():
        index, r_ours, r_ziva, *about = value if isinstance(value, tuple) else (value, ours.jaw, theirs.jaw)
        if ours.physics is None or r_ours is None:
            follow[name] = _not_available("the physics layer or our body's motion is missing")
            continue
        moving = np.flatnonzero(np.abs(np.diff(r_ours, axis=0)).reshape(frames - 1, -1).max(axis=1) > 1e-9)
        if not len(moving):
            follow[name] = _not_available("the body does not move in this motion")
            continue
        at, by_ref = int(moving[-1]) + 1, {}
        for ref in [0] + ([settle_frame] if settle_frame else []):
            row = {}
            for label, side, r in (("ours", ours, r_ours), ("ziva", theirs, r_ziva)):
                if r is None:  # Ziva's motion is read for the paired driver only; ours is never put in its place
                    row[label] = _not_available("Ziva's motion of this attachment's body is not known: only the "
                                                "--ziva-driver body is read from the export")
                    continue
                f = compare.follow_ratio(side.physics, r, ref, index)
                row[label] = {"ratio": f["per_frame"][at], "moved_mean_mm": f["moved_mean_mm"][at],
                              "rigid_mean_mm": f["rigid_mean_mm"][at], "applicable": f["per_frame"][at] is not None}
            by_ref[str(ref)] = row
        follow[name] = {**(about[0] if about else {}), "available": True, "definition": definition,
                        "vertices": int(len(index)),
                        "measured_at_frame": at, "measured_at_is": "the last frame the body moves",
                        "by_reference_frame": by_ref}
    # groups None: no attachment table is known (an exported state carries no build), which is not "none attached"
    indicators["follow"] = follow if groups is not None else _not_available(
        "an exported state carries no build, so there is no attachment table: compare the live state for the follow "
        "ratios")
    rest =float(np.linalg.norm(a[0] - b[0], axis=1).max())
    return ({"frames": frames, "vertices": vertices, "layers": layers, "indicators": indicators,
             "rest_agreement_max_mm": rest}, heat)


# --- the package, the heat maps, the command ----------------------------------------------------------------


def write_heatmaps(out: Path, heat: dict, header: dict) -> dict:
    layers = {}
    for name in ("physics", "final"):
        if name not in heat:
            layers[name] = header["_unavailable"][name]
            continue
        a = np.ascontiguousarray(heat[name], dtype="<f4")
        a.tofile(out / f"heatmap_{name}.f32")
        layers[name] = {"file": f"heatmap_{name}.f32", "max_mm": float(a.max()), "mean_mm": float(a.mean()),
                        "p99_mm": float(np.percentile(a, 99)), "size_bytes": int(a.nbytes)}
    body = {k: v for k, v in header.items() if k != "_unavailable"}
    body["layers"] = layers
    (out / HEATMAP).write_text(json.dumps(_round(body), indent=1) + "\n", encoding="utf-8", newline="\n")
    return layers



def write_package(folder: Path, theirs: dict, streams: dict, export: str, fps: float) -> dict:
    """Ziva's surface as a playback package, then read back and held against the points it was made from."""
    folder.mkdir(parents=True)
    physics, final = (theirs["layers"][k][0] if k in theirs["layers"] else None for k in LAYERS)
    points = physics if physics is not None else final  # a final stream alone is never written as the physics cache
    source = {"feb": f"ziva_{export}", "kind": "ziva export", "export": export,
              "streams": {layer: theirs["layers"][layer][1]["file"]["name"] for layer in theirs["layers"]}}
    # points[0] is Ziva's frame 0 of a root state, held within the rest gate of our rest surface
    playback.write_reference_bundle(folder, points[0], theirs["triangles"]["physics" if physics is not None else "final"],
                                    physics, fps, source, TOPOLOGY_NOTE,
                                    material="ziva", final_frames=final)
    worst = {}
    for name, values in (("playback.pc2", physics), ("playback_final.pc2", final)):
        if values is None:
            continue
        back = playback.read_pc2(folder / name).astype(np.float64)
        worst[name] = float(np.linalg.norm(back - values, axis=2).max()) if back.shape == values.shape else float("inf")
        if not worst[name] <= PACKAGE_TOLERANCE_MM:
            raise _invalid(f"{PACKAGE}/{name} differs from the export's points by {worst[name]} mm", PACKAGE,
                           PACKAGE_TOLERANCE_MM, worst[name])
    return {"folder": PACKAGE, "streams": streams, "files": sorted(p.name for p in folder.iterdir()), "fps": fps,
            "frames": int(points.shape[0]), "read_back_max_mm": worst, "read_back_limit_mm": PACKAGE_TOLERANCE_MM,
            "topology": {"faces_from": "frame 0 (the export's rest OBJ)", "fixed": True,
                         "faces": int(len(theirs["triangles"]["physics" if "physics" in theirs["triangles"] else "final"])), "note": TOPOLOGY_NOTE}}


def compare_results(results_path, ziva_folder, out_folder, object_id: str, surface_id: str, *, physics=None,
                    final=None, driver=None, target=None) -> dict:
    """The command. Returns the report, written as compare_report.json with the other files (see the module)."""
    streams = {layer: sid for layer, sid in (("physics", physics), ("final", final)) if sid}
    if not streams:
        raise RevisionError("usage", "Give at least one Ziva stream: --ziva-physics STREAM or --ziva-final STREAM",
                            "--ziva-physics")
    try:
        out = check_out_folder(out_folder)
    except CompareRunError as exc:
        raise _invalid(str(exc), "--out") from None
    if os.path.lexists(out):
        raise RevisionError("conflict", "The output folder already exists", "--out")
    results_path, ziva_folder = Path(results_path), Path(ziva_folder)
    ours = read_ours(results_path, object_id, surface_id, list(streams), driver)
    try:
        theirs = pair(ziva_folder, streams, ours, driver)
        pose = None if target is None else read_target(target, theirs["mm_per_scene_unit"])
    except CompareRunError as exc:
        raise _invalid(str(exc), "pairing") from None
    missing = {layer: f"no Ziva stream was given for the {layer} layer (--ziva-{layer})" for layer in LAYERS}
    mine = Side("ours", ours.layers.get("physics"), ours.layers.get("final"), missing["final"], jaw=ours.jaw)
    zl = {layer: v[0] for layer, v in theirs["layers"].items()}
    ziva = Side("ziva", zl.get("physics"), zl.get("final"), jaw=theirs["jaw_rows"])
    # Ziva's motion is known for the paired driver's body only; any other body's is not available, never ours copied
    groups = None if ours.groups is None else {
        name: (index, track, theirs["jaw_rows"] if target_id == ours.driver_object else None, about)
        for name, (index, track, target_id, about) in ours.groups.items()}
    training, training_missing = (training_shape(ours, results_path.parent if results_path.is_file() else results_path,
                                                 object_id, surface_id) if pose is not None else (None, ""))
    try:
        parts, heat = build_report(mine, ziva, groups, settle_frame=ours.settle, training=training,
                                   training_missing=training_missing, target=pose)
    except CompareRunError as exc:
        raise _invalid(str(exc), "pairing") from None
    out.parent.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix=".asrp-compare-", dir=out.parent))
    try:
        package = write_package(stage / PACKAGE, theirs, streams, ziva_folder.name, ours.fps)
        heat_layers = write_heatmaps(stage, heat, {
            "format": HEATMAP_FORMAT, "units": "mm", "fps": ours.fps, "frames": len(ours.frames),
            "vertex_count": len(ours.rest_mm), "dtype": "float32 little-endian",
            "layout": "frame-major: the value of frame f, vertex v is at index f * vertex_count + v",
            "meaning": "the distance between our row and Ziva's row of the same number; not a verdict (ADR-17)",
            "_unavailable": {layer: parts["layers"][layer] for layer in LAYERS}})
        report = {
            "format": FORMAT, "made": {"date": datetime.date.today().isoformat(), "command": "asrp compare"},
            "read_this_first": ["No pass line: the difference is reported, not judged (ADR-17).",
                                "Each layer is compared with the Ziva stream given for it; the two are not mixed."],
            "ours": {"results_sha256": ours.results_sha256, "subject_kind": ours.kind, "object_id": object_id,
                     "surface_id": surface_id, "absolute_frames": ours.frames, "fps": ours.fps,
                     "vertices": len(ours.rest_mm)},
            "ziva": {"export": ziva_folder.name, "fps": theirs["fps"], "linear_unit": theirs["unit"],
                     "mm_per_scene_unit": theirs["mm_per_scene_unit"],
                     "unit_rule": "cm is the lab's scene at ADR-31's scale; mm is one to one",
                     "streams": [v[1] for v in theirs["layers"].values()]},
            "pairing": {"vertices": len(ours.rest_mm), "faces": theirs["faces"],
                        "rest_max_mm": theirs["rest_max_mm"], "rest_gate_mm": PACKAGE_TOLERANCE_MM,
                        "frames": len(ours.frames),
                        "driver": {"ziva_source": driver,
                                   "channel": ours.channel if driver is not None else theirs["still"],
                                   "largest_element_difference": theirs["jaw"],
                                   "tolerance": SAME_JAW_TOLERANCE}},
            "layers": parts["layers"], "indicators": parts["indicators"],
            "rest_agreement_max_mm": parts["rest_agreement_max_mm"],
            "heatmap": {"header": HEATMAP, "layers": heat_layers}, "ziva_playback": package}
        written = _round(report)
        written["pairing"]["driver"] = report["pairing"]["driver"]  # 1e-9 rounded to 6 places would read 0
        (stage / REPORT).write_text(json.dumps(written, indent=1, ensure_ascii=False) + "\n", encoding="utf-8",
                                    newline="\n")
        if not store.install_new(stage, out):  # no-clobber: a folder made meanwhile by another call is a conflict
            raise RevisionError("conflict", "The output folder already exists", "--out")
    except BaseException:
        shutil.rmtree(stage, ignore_errors=True)
        raise
    return report
