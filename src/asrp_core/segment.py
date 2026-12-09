"""Resolve a dense segment against a verified build and its parent's sealed endpoints."""

import numpy as np

from asrp_core import scene_v2 as v2
from asrp_core import solver_settings, trajectory
from asrp_core.backends import febio as writer
from asrp_core.revision_store import RevisionError, strict_json

SEAM_TOLERANCE = 1e-9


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
                try:
                    writer.rotation_vector(np.asarray(value).reshape(4, 4)[:3, :3])
                except ValueError as exc:
                    raise RevisionError("invalid", str(exc), row) from exc
            if key not in declared:
                v2.require(value == neutral, row, f"Unknown channel {key!r} is non-neutral")
            if key in undrivable:
                v2.require(value == neutral, row, f"Landmark channel {key!r} {undrivable[key]}")
        if key not in declared:
            ignored.append(key)
            continue
        samples = [[float(v) for v in value] for value in values]
        if prior is not None:
            expected = prior[key][-1]
            if np.max(np.abs(np.subtract(samples[0], expected))) > SEAM_TOLERANCE:
                raise RevisionError("invalid", f"Seam mismatch for {key!r}", loc + "/0", expected, samples[0])
            samples[0] = expected
        tracks[key] = samples
    return tracks, sorted(ignored)


def resolve(raw, filename, snapshot, parent):
    doc = strict_json(raw, filename)
    at = filename + "#"
    _keys(doc, {"format", "fps", "start_frame", "end_frame", "initialization", "drivers", "landmarks",
                "interpolation"}, at)
    if doc.get("format") != "asrp-segment/1":
        raise RevisionError("unsupported_format", "Expected asrp-segment/1", at + "/format")
    fps = snapshot.record["physical"]["values"]["fps"]
    v2.require(v2.number(doc.get("fps")) and doc["fps"] > 0 and abs(doc["fps"] - fps) <= 1e-9,
               at + "/fps", "Frame rate differs from the build")
    first, last = doc.get("start_frame"), doc.get("end_frame")
    root = parent is None
    v2.require(v2.count(first) and first == (0 if root else parent["end_frame"]), at + "/start_frame")
    v2.require(v2.count(last) and last > first, at + "/end_frame")
    init = _initialization(doc, first, last, root, at)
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
    for d in drivers:
        if blend := d["blend"]:
            main = rigid[channels[blend["of"]]]
            if blend["relative_to"] is None:
                track = trajectory.blend_transforms(main, blend["factor"])
            else:
                track = trajectory.relative_blend_transforms(rigid[channels[blend["relative_to"]]], main,
                                                            blend["factor"])
            rigid[d["channel"]] = track
    effective = dict(start_frame=first, end_frame=last, interpolation=mode, initialization=init,
                     drivers=rigid, landmarks=landmarks)
    return effective, dict(drivers=ignored_d, landmarks=ignored_l)
