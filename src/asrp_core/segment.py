"""Resolve a dense segment against a verified build and its parent's sealed endpoints."""

import math
import unicodedata

import numpy as np

from asrp_core import scene_v2 as v2
from asrp_core import solver_settings, trajectory
from asrp_core.backends import febio as writer
from asrp_core.revision_store import RevisionError, strict_json

SEAM_TOLERANCE = 1e-9
TIME_DIGITS = 9  # FEBio prints a record's time with this many significant digits


def frame_times_are_distinct(first, last, fps):
    """Whether every frame after `first` up to `last` prints a time unlike the frame before it. Decided from the
    numbers alone, a decade of time at a go: a 9-digit rendering there moves in units of `unit`, and frames further
    apart than one unit cannot share a rendering. Where they are not (a spacing of one unit, give or take rounding,
    included: whole seconds at 1 fps from 1e8 s print distinctly, G-40), the frames of the segment in that decade are
    compared; more than a million such frames count as not distinct without looking."""
    step = 1.0 / fps
    for exponent in range(math.floor(math.log10(max(first, 1) / fps)) - 1, math.floor(math.log10(last / fps)) + 2):
        unit = 10.0 ** (exponent - TIME_DIGITS + 1)
        if step > unit * (1 + 1e-9):
            continue
        start = max(first + 1, math.ceil(10.0 ** exponent * fps))
        stop = min(last, math.ceil(10.0 ** (exponent + 1) * fps))
        if start > stop:
            continue
        if stop - start > 1_000_000:
            return False
        if any(format(f / fps, ".9g") == format((f - 1) / fps, ".9g") for f in range(start, stop + 1)):
            return False
    return True


def _keys(obj, allowed, at):
    v2.require(isinstance(obj, dict), at, "Expected an object")
    for key in obj:
        v2.require(key in allowed, at + v2.pointer(key), "Unknown field")


def _initialization(doc, first, last, root, at):
    loc = at + "/initialization"
    if not root:
        v2.require("initialization" not in doc, loc, "A continuation cannot add initialization")
        return None
    init = doc.get("initialization")
    v2.require(isinstance(init, dict), loc, "Root initialization is required")
    kind = init.get("kind")
    v2.require(kind in ("gravity", "non_neutral"), loc + "/kind", "Unknown initialization")
    _keys(init, {"kind", "settle_until_frame"} if kind == "gravity" else {"kind"}, loc)
    if kind == "gravity":
        settle = init.get("settle_until_frame")
        v2.require(type(settle) is int and first < settle <= last, loc + "/settle_until_frame",
                   "Settle frame is outside the root segment")
    return init


def _tracks(doc, field, declared, forbidden, size, prior, at, undrivable=()):
    """`undrivable`: declared channels that may only hold the neutral value, each with the reason a moving row gets."""
    group = doc.get(field)
    prefix = at + "/" + field
    v2.require(isinstance(group, dict), prefix, "Expected a channel object")
    neutral = writer.IDENTITY if field == "drivers" else [0., 0., 0.]
    tracks = {key: [prior[key][-1] if prior is not None else neutral] * size for key in declared}
    ignored = []
    for key, values in group.items():
        loc = prefix + v2.pointer(key)
        v2.require(v2.valid_channel(key) and key not in forbidden, loc, "Invalid or derived channel")
        v2.require(isinstance(values, list) and len(values) == size, loc, "Wrong number of samples")
        for i, value in enumerate(values):
            row = loc + f"/{i}"
            v2.require(isinstance(value, list) and len(value) == len(neutral) and all(v2.number(v) for v in value),
                       row, "Invalid numeric sample")
            if field == "drivers":
                problem = trajectory.rigid_problem(value)
                v2.require(problem is None, row, problem)
            if key not in declared:
                v2.require(value == neutral, row, f"Unknown channel {key!r} is non-neutral")
            if key in undrivable:
                v2.require(value == neutral, row, f"Landmark channel {key!r} {undrivable[key]}")
        if key not in declared:
            ignored.append(key)
            continue
        # one effective value per row, before anything is judged or hashed: the pose a matrix stands for, and no
        # negative zero (it is the same number, and would make another state of the same input)
        samples = [writer.effective_pose(value) if field == "drivers" else [float(v) + 0.0 for v in value]
                   for value in values]
        if prior is not None:
            expected = prior[key][-1]
            if np.max(np.abs(np.subtract(samples[0], expected))) > SEAM_TOLERANCE:
                raise RevisionError("invalid", f"Seam mismatch for {key!r}", loc + "/0", expected, samples[0])
            samples[0] = expected
        tracks[key] = samples
    return tracks, sorted(ignored)


FORMAT = "asrp-segment/1"
KEYS = {"format", "fps", "start_frame", "end_frame", "initialization", "drivers", "landmarks", "interpolation", "title",
        "source"}
SOURCE_KEYS = {"motion_sha256", "table_sha256", "motion_hint", "transitions", "source_unit", "bound_columns",
               "unused_columns"}


def valid_title(title) -> bool:
    """One line of at most trajectory.TITLE_MAX characters, no control or separator characters."""
    return (isinstance(title, str) and 0 < len(title) <= trajectory.TITLE_MAX and bool(title.strip())
            and not any(unicodedata.category(ch) in ("Cc", "Cf", "Zl", "Zp") for ch in title))


def _columns(entry, at, key, used):
    """Add the entry's columns to `used`, a list of [first, last] intervals: a group's range is never expanded."""
    columns = entry.get("columns")
    v2.require(isinstance(columns, list) and columns and all(v2.count(c) for c in columns), at + "/columns",
               "Expected column numbers from 0")
    if key == "group":
        v2.require(len(columns) == 2 and columns[0] <= columns[1], at + "/columns", "Expected [first, last]")
        spans = [(columns[0], columns[1])]
    else:
        spans = [(c, c) for c in columns]
    for first, last in spans:
        clash = next((max(first, a) for a, b in used if first <= b and a <= last), None)
        v2.require(clash is None, at + "/columns", "A column is named twice", actual=clash)
        used.append((first, last))


def _metadata(doc, at):
    """The optional title and converter source (3.1): checked here, never part of the effective input."""
    if "title" in doc:
        v2.require(valid_title(doc["title"]), at + "/title", "A title is one line of at most 34 characters")
    if "source" not in doc:
        return
    source, loc = doc["source"], at + "/source"
    v2.require(isinstance(source, dict) and set(source) == SOURCE_KEYS, loc, "Expected the converter's source keys")
    for key in ("motion_sha256", "table_sha256"):
        v2.require(v2.digest(source[key]), loc + "/" + key, "Expected a SHA-256")
    v2.require(isinstance(source["motion_hint"], str), loc + "/motion_hint")
    v2.require(isinstance(source["transitions"], list) and source["transitions"]
               and all(isinstance(n, str) for n in source["transitions"]), loc + "/transitions")
    unit = source["source_unit"]
    v2.require(isinstance(unit, dict) and set(unit) == {"mm_per_scene_unit", "axes_from_source"}
               and v2.number(unit["mm_per_scene_unit"]) and unit["mm_per_scene_unit"] > 0
               and isinstance(unit["axes_from_source"], str), loc + "/source_unit")
    used = []
    for field, key in (("bound_columns", "channel"), ("unused_columns", "group")):
        entries = source[field]
        v2.require(isinstance(entries, list), loc + "/" + field)
        for i, entry in enumerate(entries):
            where = f"{loc}/{field}/{i}"
            v2.require(isinstance(entry, dict) and set(entry) == {key, "columns"} and v2.valid_channel(entry[key]),
                       where, "Bad column entry")
            _columns(entry, where, key, used)


def outline(raw, filename) -> dict:
    """A segment checked without a build (list-motions, set-motion-title): format, keys, frames, metadata and the shape of
    every track. The build-bound checks stay with `resolve`."""
    doc = strict_json(raw, filename)
    at = filename + "#"
    v2.require(isinstance(doc, dict), at, "Expected an object")
    if doc.get("format") != FORMAT:
        raise RevisionError("unsupported_format", "Expected asrp-segment/1", at + "/format", FORMAT, doc.get("format"))
    _keys(doc, KEYS, at)
    _metadata(doc, at)
    first, last = doc.get("start_frame"), doc.get("end_frame")
    v2.require(v2.number(doc.get("fps")) and doc["fps"] > 0, at + "/fps")
    v2.require(v2.count(first), at + "/start_frame")
    v2.require(v2.count(last) and last > first, at + "/end_frame")
    for field, width in (("drivers", 16), ("landmarks", 3)):
        group = doc.get(field)
        v2.require(isinstance(group, dict), at + "/" + field, "Expected a channel object")
        for key, rows in group.items():
            v2.require(isinstance(rows, list) and len(rows) == last - first + 1 and all(
                isinstance(r, list) and len(r) == width and all(v2.number(v) for v in r) for r in rows),
                at + v2.pointer(field, key), "Wrong samples")
    return doc


def resolve(raw, filename, snapshot, parent):
    doc = strict_json(raw, filename)
    at = filename + "#"
    _keys(doc, KEYS, at)
    if doc.get("format") != FORMAT:
        raise RevisionError("unsupported_format", "Expected asrp-segment/1", at + "/format")
    _metadata(doc, at)
    fps = snapshot.record["physical"]["values"]["fps"]
    v2.require(v2.number(doc.get("fps")) and doc["fps"] > 0 and abs(doc["fps"] - fps) <= 1e-9,
               at + "/fps", "Frame rate differs from the build")
    first, last = doc.get("start_frame"), doc.get("end_frame")
    root = parent is None
    v2.require(v2.count(first) and first == (0 if root else parent["end_frame"]), at + "/start_frame")
    v2.require(v2.count(last) and last > first, at + "/end_frame")
    init = _initialization(doc, first, last, root, at)
    if not frame_times_are_distinct(first, last, fps):  # from the frame numbers alone, before any track is built
        raise RevisionError("unsupported", "Two neighbouring frames of this segment print the same time with "
                            f"{TIME_DIGITS} significant digits; the solver's records could not tell them apart",
                            at + "/end_frame", actual=last)
    mode = doc.get("interpolation", "linear")
    v2.require(mode in solver_settings.MOTION_BETWEEN_FRAMES, at + "/interpolation")
    drivers = snapshot.record["drivers"]
    direct = {d["channel"] for d in drivers if d["blend"] is None}
    derived = {d["channel"] for d in drivers if d["blend"] is not None}
    # Bound channels like any other (seam, identity) that a segment still may not move: nothing could show it.
    names, undrivable = set(), {}
    for oid, surfaces in snapshot.skins.items():
        for sid, skin in surfaces.items():
            names.update(skin.names)
            for column, name in enumerate(skin.names):
                if snapshot.bases[sid] == "physics" and oid not in snapshot.meshes:
                    undrivable[name] = ("drives a base physics binding whose object this build does not solve "
                                        "(object_not_solved)")
                elif not np.any(skin.weights[:, column]):
                    undrivable[name] = "has no weight on its surface: it moves no vertex"
    size = last - first + 1
    rigid, ignored_d = _tracks(doc, "drivers", direct, derived, size, None if root else parent["drivers"], at)
    landmarks, ignored_l = _tracks(doc, "landmarks", names, (), size, None if root else parent["landmarks"], at,
                                   undrivable)
    if root:
        until = init.get("settle_until_frame", 0)
        for channel, track in rigid.items():
            for i in range(until + 1):
                v2.require(track[i] == writer.IDENTITY, at + v2.pointer("drivers", channel, i),
                           "Root rigid motion must start at neutral and be still throughout gravity initialization")
        if init["kind"] == "non_neutral":
            v2.require(any(v != writer.IDENTITY for track in rigid.values() for v in track),
                       at + "/initialization", "A still root must declare gravity initialization")
    channels = {d["id"]: d["channel"] for d in drivers}

    def row_of(d, i):
        """Where a refusal about frame row `i` of a driver points: its own row for a direct driver; for a derived one
        a row the caller wrote, the reference driver's or else its base's (`relative_to`), and the derived channel's
        own row when this segment gives neither (both held from the parent)."""
        blend = d["blend"] or {}
        written = [channels[blend[key]] for key in ("of", "relative_to") if blend.get(key) is not None]
        channel = next((name for name in written if name in doc["drivers"]), d["channel"])
        return at + v2.pointer("drivers", channel, i)

    for d in drivers:
        if blend := d["blend"]:
            main = rigid[channels[blend["of"]]]
            base = None if blend["relative_to"] is None else rigid[channels[blend["relative_to"]]]
            track = []
            for i, pose in enumerate(main):
                try:
                    if base is None:
                        track.extend(trajectory.blend_transforms([pose], blend["factor"]))
                    else:
                        track.extend(trajectory.relative_blend_transforms([base[i]], [pose], blend["factor"]))
                except ValueError as exc:  # a half turn has no direction to scale along
                    raise RevisionError("invalid", f"Derived driver {d['channel']!r}: {exc}", row_of(d, i)) from exc
            rigid[d["channel"]] = [writer.effective_pose(pose) for pose in track]
    for d in drivers:
        channel = d["channel"]
        try:
            writer.rotation_track(rigid[channel], None if root else writer.seam_rotation(parent, d["id"], channel))
        except writer.RotationStep as exc:
            raise RevisionError("invalid", f"Driver {channel!r}: {exc}", row_of(d, exc.row)) from exc
    effective = dict(start_frame=first, end_frame=last, interpolation=mode, initialization=init,
                     drivers=rigid, landmarks=landmarks)
    return effective, dict(drivers=ignored_d, landmarks=ignored_l)
