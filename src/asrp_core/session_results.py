"""Project session observations, read a state's immutable results (live or exported) and export a state."""

import hashlib
import io
import os
import shutil
from contextlib import suppress
from pathlib import Path
from uuid import uuid4

import numpy as np

from asrp_core import embed, results, skinning
from asrp_core import revision_store as store
from asrp_core import scene_v2 as v2
from asrp_core.backends.febio import IDENTITY
from asrp_core.export_playback import _make_parents
from asrp_core.revision_store import RevisionError

POLICY_V1 = "asrp-session-checks/1"
POLICY = "asrp-session-checks/2"  # what a new session pins (sessions-and-results.md 1 "格式升级")
READABLE_POLICIES = (POLICY_V1, POLICY)  # read, verify live, export, deep-audit (replaying the pinned one), clear
ADVANCEABLE_POLICIES = (POLICY,)
STATE_FORMAT = "asrp-session-state/1"
WRITER = "asrp-session/1"
HEADER_FORMAT = "asrp-display/2"
ORDER_SCOPE = "archived_reference"  # the build seals every surface it publishes with this scope
LIVE, EXPORT = "session_state", "session_state_export"
# what tells the two forms of one state apart in `results.json#/subject` (and the base of each rest reference)
SUBJECTS = {LIVE: dict(continuable=True, absent_reason=None),
            EXPORT: dict(continuable=False, absent_reason="exported_state")}


def evidence_formats(policy):
    """3.2: the evidence of a session state, live or exported, with the format each is listed under; `checks.json`
    under the check policy the state's identity pins, never this program's current one. The other files of a live
    state are verified through the identity (input.json, output_plan.json) and through attempt.json (the solver's own
    files)."""
    return {"attempt.json": "json", "checks.json": policy, "samples.json": "asrp-segment-samples/1",
            "segment.json": "asrp-segment/1", "state.json": STATE_FORMAT}


EVIDENCE = tuple(evidence_formats(POLICY))
# a rigid surface's physics array against the transforms of its track: the same product, so only rounding may differ
RIGID_TOLERANCE_MM = 1e-9
# A published transform is an effective pose (backends.febio.effective_pose): a polar factor, orthonormal to rounding.
RIGID_ORTHONORMAL_TOLERANCE = 1e-12


def put(folder, name, doc):
    (folder / name).write_bytes(store.canonical(doc))


def digest(value):
    return store.sha256(store.canonical(value))


def file_ref(folder, name, fmt):
    path = store.resolved_under(folder, results.check_member_name(name, name))
    try:
        with os.fdopen(store._open_under(folder, path), "rb") as source:
            size = os.fstat(source.fileno()).st_size
            sha = hashlib.file_digest(source, "sha256").hexdigest()
    except FileNotFoundError as exc:
        raise RevisionError("missing", "Missing session member", name) from exc
    return dict(path=name, format=fmt, bytes=size, sha256=sha)


def surfaces_of(record):
    """The surfaces a session state publishes, in the build's sealed order: the solved and rigid ones the build's
    `result_seed` names, then every other surface that carries a display binding (an eye, a brow: no solver in it)."""
    seed = record["result_seed"]["surfaces"]
    solved = {row["surface_id"] for row in seed}
    bound = [dict({key: row[key] for key in ("object_id", "surface_id", "reference_sha256", "rest", "order_scope",
                                             "vertex_count")}, tissue=False, landmark=True)
             for row in record["surfaces"] if row["display_binding"] and row["surface_id"] not in solved]
    return [*seed, *bound]


# --- what a state publishes: one derivation for the writer and for every reader ----------------------------------------


def _reason(base, layer):
    """Why a surface has no such layer (3.1), `base` being its binding's or None: a rest-based binding has no
    `physics`; a physics-based binding on an object this build does not solve has neither layer; an unbound surface
    has no `final`."""
    if layer == "physics":
        return "display_only_surface" if base == "rest" else "object_not_solved"
    return "no_display_processing" if base is None else "object_not_solved"


def layout(rigid, solved, base):
    """Per layer of one surface (3.2 "层与基底"): whether a state publishes it, why not, and who produces it. `rigid`:
    the surface belongs to a rigid body; `solved`: to a tissue this build solves; `base`: its binding's, or None."""
    physics = rigid or solved
    present = {"physics": physics, "final": base == "rest" or (base == "physics" and physics)}
    return {layer: dict(available=ok, reason=None if ok else _reason(base, layer),
                        producer=None if not ok else "rigid_transform" if rigid else
                        "landmark_skinning" if layer == "final" else "tet_embedding")
            for layer, ok in present.items()}


def stream_path(sid, layer):
    # Surface IDs are unique in a scene; the candidate results use the same layout. A second UUID level would push a
    # published member past Windows' 260-character path limit.
    return f"streams/{sid}/{layer}"


def timeline_of(fps, frames):
    return dict(fps=fps, absolute_frames=frames, seconds=[f / fps for f in frames])


def surface_record(row, rest):
    return dict(object_id=row["object_id"], surface_id=row["surface_id"], rest=rest,
                reference_sha256=row["reference_sha256"], order_scope=row["order_scope"],
                vertex_count=row["vertex_count"])


def header_of(row, layer, plan, base, ident, timeline, array):
    header = dict(format=HEADER_FORMAT, object_id=row["object_id"], surface_id=row["surface_id"], layer=layer,
                  producer=plan["producer"], reference_sha256=row["reference_sha256"], build_id=ident["build_id"],
                  state_id=digest(ident), shape=[len(timeline["absolute_frames"]), row["vertex_count"], 3],
                  coordinates=results.COORDINATES, array=array, timeline_sha256=digest(timeline))
    if layer == "final":
        header["base"] = base
    return header


def stream_record(row, layer, plan, base, frames, header=None, array=None):
    record = dict(object_id=row["object_id"], surface_id=row["surface_id"], layer=layer, available=plan["available"],
                  reason=plan["reason"], producer=plan["producer"], header=header, array=array, dtype=None,
                  first_row=None, shape=None)
    if plan["available"]:
        record.update(dtype="float64", first_row=0, shape=[frames, row["vertex_count"], 3])
        if layer == "final":
            record["base"] = base
    return record


def manifest_of(kind, ident, timeline, surfaces, streams, tracks, warnings, evidence):
    """The whole `results.json` of a state from what it was computed from. The writer publishes it; every reader
    derives it again from the sealed evidence and compares it with the published one in one piece. The scene is the
    one the state identity names (G-39), so a package proves its scene as a live state does."""
    state_id = digest(ident)
    subject = dict(SUBJECTS[kind], kind=kind, id="session-state." + state_id, recorded_run_id=None, state_id=state_id,
                   session_id=ident["session_id"], build_id=ident["build_id"], parent_state_id=ident["parent_state_id"])
    return dict(format=results.FORMAT, subject=subject, scene=dict(ident["scene"], verification="sealed_build"),
                coordinates=results.COORDINATES, producer=dict(writer=WRITER, adapter=None),
                status=dict(execution="complete", verification_scope="sealed_build", warnings=warnings),
                evidence=evidence, surfaces=surfaces, streams=streams, timeline=timeline, rigid_tracks=tracks)


IDENTITY_KEYS = {"version", "session_id", "parent_state_id", "build_id", "scene", "input_sha256", "settings_sha256",
                 "output_plan_sha256", "policy"}


def scene_of(record):
    """The scene a state identity names: the session build's `{format, store_id, revision}`."""
    return dict(record["result_seed"]["scene"])


def read_identity(folder):
    """The identity object of a state this program reads: a known state format and the nine identity members, the
    scene among them a v2 scene's store and revision."""
    state = results.read_json_member(folder, "state.json")
    if not isinstance(state, dict) or state.get("format") != STATE_FORMAT:
        raise RevisionError("unsupported_format", "Unsupported session state", "state.json#/format", STATE_FORMAT,
                            state.get("format") if isinstance(state, dict) else None)
    identity = state.get("identity")
    v2.require(isinstance(identity, dict) and set(identity) == IDENTITY_KEYS, "state.json#/identity")
    if identity["policy"] not in READABLE_POLICIES:  # its checks.json is listed and replayed under that policy
        raise RevisionError("unsupported", "The state was judged by check rules this program does not have",
                            "state.json#/identity/policy", list(READABLE_POLICIES), identity["policy"])
    scene = identity["scene"]
    v2.require(isinstance(scene, dict) and set(scene) == {"format", "store_id", "revision"}
               and scene["format"] == v2.FORMAT and store.is_uuid4(scene["store_id"]) and v2.digest(scene["revision"]),
               "state.json#/identity/scene")
    return identity


def project(snapshot, effective, tracks, plan, raw):
    root = effective["initialization"] is not None
    offset = 0 if root else 1
    frames = list(range(effective["start_frame"] + offset, effective["end_frame"] + 1))
    columns = {node: i for i, node in enumerate(plan["positions"])}
    with np.errstate(over="ignore", invalid="ignore"):
        positions = raw / snapshot.record["physics_length_scale"]
    v2.require(np.isfinite(positions).all(), "positions.txt", "Coordinates overflow geometric mm")
    bodies = {oid: track[offset:] for oid, track in tracks.items()}
    nodes, layers = {}, {}
    for tissue in snapshot.record["numbering"]["tissues"]:
        oid = tissue["object_id"]
        rest = snapshot.meshes[oid].nodes
        # Local mesh indexing comes from this object's sealed numbering. A node unused by any
        # element, display or mandatory check has no ordinary observation.
        ids = range(tissue["nodes"][0], tissue["nodes"][1] + 1)
        local = [i for i, node in enumerate(ids) if node in columns]
        measured = np.broadcast_to(rest, (len(positions), *rest.shape)).copy()
        measured[:, local] = positions[:, [columns[ids[i]] for i in local]]
        nodes[oid] = np.concatenate((rest[None], measured)) if root else measured
    for row in surfaces_of(snapshot.record):
        oid, sid = row["object_id"], row["surface_id"]
        rest = np.asarray(snapshot.rests[sid]["vertices_mm"], dtype=float)
        streams = {}
        if oid in bodies:
            matrices = np.asarray(bodies[oid]).reshape(-1, 4, 4)
            streams["physics"] = rest @ matrices[:, :3, :3].transpose(0, 2, 1) + matrices[:, None, :3, 3]
        elif oid in nodes:
            streams["physics"] = np.stack([embed.apply(snapshot.embeddings[oid][sid], n) for n in nodes[oid]])
        # the base a binding declares: the surface's own physics layer (absent when its object is not solved here,
        # and then there is no final either, never the rest shape in its place), or the rest shape
        base = streams.get("physics") if snapshot.bases.get(sid) == "physics" else rest
        if (binding := snapshot.skins.get(oid, {}).get(sid)) and base is not None:
            controls = np.stack([effective["landmarks"][key][offset:] for key in binding.names], axis=1)
            streams["final"] = skinning.deform(base, binding.weights, controls)
        layers[oid, sid] = streams
    return frames, bodies, columns, positions, nodes, layers


def publish_manifest(folder, snapshot, ident, frames, bodies, layers, warnings, evidence):
    """Write the stream arrays and headers of a state and its `results.json` (`manifest_of`). `evidence`: name ->
    format of the evidence files. Returns the manifest's digest."""
    record = snapshot.record
    timeline = timeline_of(record["physical"]["values"]["fps"], frames)
    solved = {row["object_id"] for row in record["numbering"]["tissues"]}
    surfaces, streams, tracks = [], [], []
    for row in surfaces_of(record):
        oid, sid = row["object_id"], row["surface_id"]
        surfaces.append(surface_record(row, dict(base="session_build", **row["rest"])))
        if oid in bodies:
            tracks.append(dict(object_id=oid, surface_id=sid, producer="rigid_transform", transforms=bodies[oid]))
        base = snapshot.bases.get(sid)
        for layer, plan in layout(oid in bodies, oid in solved, base).items():
            values = layers[oid, sid].get(layer)
            v2.require((values is not None) is plan["available"], f"checks.json#/surfaces/{sid}/layers/{layer}",
                       "The computed layers differ from what the build says a state publishes")
            header = array = None
            if values is not None:
                path = stream_path(sid, layer)
                (folder / path).parent.mkdir(exist_ok=True, parents=True)
                np.save(folder / (path + ".npy"), np.asarray(values, dtype="<f8"), allow_pickle=False)
                array = file_ref(folder, path + ".npy", "npy")
                put(folder, path + ".json", header_of(row, layer, plan, base, ident, timeline, array))
                header = file_ref(folder, path + ".json", HEADER_FORMAT)
            streams.append(stream_record(row, layer, plan, base, len(frames), header, array))
    manifest = manifest_of(LIVE, ident, timeline, surfaces, streams, tracks, warnings,
                           [file_ref(folder, name, fmt) for name, fmt in sorted(evidence.items())])
    put(folder, "results.json", manifest)
    return digest(manifest)


def _verify(base, ref):
    """A file reference against the bytes on disk; returns the reference as the bytes say it."""
    v2.require(isinstance(ref, dict), "results.json", "Expected a file reference")
    actual = file_ref(base, ref.get("path"), ref.get("format"))
    if actual["sha256"] != ref.get("sha256") or actual["bytes"] != ref.get("bytes"):
        raise RevisionError("digest_mismatch", "Published member differs from its reference", ref["path"])
    return actual


def _first_difference(expected, actual, at):
    """The JSON Pointer of the first member where two JSON values differ (keys in sorted order)."""
    if isinstance(expected, dict) and isinstance(actual, dict):
        for key in sorted(set(expected) | set(actual)):
            if key not in expected or key not in actual:
                return at + v2.pointer(key)
            found = _first_difference(expected[key], actual[key], at + v2.pointer(key))
            if found:
                return found
        return None
    if isinstance(expected, list) and isinstance(actual, list):
        for i in range(max(len(expected), len(actual))):
            if i >= len(expected) or i >= len(actual):
                return at + v2.pointer(i)
            found = _first_difference(expected[i], actual[i], at + v2.pointer(i))
            if found:
                return found
        return None
    return None if store.canonical(expected) == store.canonical(actual) else at


def _sealed_frames(folder, identity):
    """The absolute frames a state publishes, from its segment file: a root from its start frame, a child from the
    frame after its parent's end."""
    segment = results.read_json_member(folder, "segment.json")
    start, end = segment["start_frame"], segment["end_frame"]
    v2.require(v2.count(start) and v2.count(end) and end > start, "segment.json")
    return list(range(start + (identity["parent_state_id"] is not None), end + 1))


class _Sealed:
    """What a live state is derived from beyond its own folder: its session's sealed build (the record and the rest
    vertices of a surface) and the effective input the identity seals."""

    def __init__(self, record, rest_vertices, effective):
        self.record, self.rest_vertices, self.effective = record, rest_vertices, effective


def _implied_live(identity, frames, sealed):
    record = sealed.record
    timeline = timeline_of(record["physical"]["values"]["fps"], frames)
    rows = surfaces_of(record)
    rigid = {row["object_id"] for row in record["bodies"]}
    solved = {row["object_id"] for row in record["numbering"]["tissues"]}
    bases = {row["surface_id"]: row["display_binding"]["base"] for row in record["surfaces"] if row["display_binding"]}
    plans = [(row, layout(row["object_id"] in rigid, row["object_id"] in solved, bases.get(row["surface_id"])),
              bases.get(row["surface_id"])) for row in rows]
    channels = {row["id"]: row["channel"] for row in record["drivers"]}
    drivers = sealed.effective["drivers"]
    offset = identity["parent_state_id"] is not None  # a child does not publish its row 0, the parent's end
    by_object = {body["object_id"]: body for body in record["bodies"]}
    tracks = [dict(object_id=row["object_id"], surface_id=row["surface_id"], producer="rigid_transform",
                   transforms=drivers[channels[by_object[row["object_id"]]["driver_id"]]][offset:]
                   if by_object[row["object_id"]]["driver_id"] else [IDENTITY] * len(frames))
              for row in rows if row["object_id"] in rigid]
    surfaces = [surface_record(row, dict(base="session_build", **row["rest"])) for row in rows]
    return timeline, surfaces, plans, tracks


def _rigid_problem(m):
    """Why one published transform is not a proper rigid matrix, or None: 16 finite numbers, an orthonormal rotation
    block of determinant +1 and a last row of exactly 0 0 0 1."""
    if not (isinstance(m, list) and len(m) == 16 and all(v2.number(v) for v in m)):
        return "A rigid transform is 16 finite numbers"
    a = np.asarray(m, dtype=float).reshape(4, 4)
    if a[3].tolist() != [0.0, 0.0, 0.0, 1.0]:
        return "A rigid transform's last row is exactly 0 0 0 1"
    if not np.all(np.abs(a[:3, :3] @ a[:3, :3].T - np.eye(3)) <= RIGID_ORTHONORMAL_TOLERANCE):
        return "A rigid transform's rotation block is orthonormal"
    if np.linalg.det(a[:3, :3]) <= 0:
        return "A rigid transform's rotation block has determinant +1"
    return None


def _implied_package(folder, manifest, frames, report, rests):
    """An exported state has no build: its scene is the one its identity names, its surfaces and layers are the ones
    its check report covers, each rest file's geometry gives its fingerprint and size, and a final layer's base is the
    one its array header (evidence) names; a rest reference's format and path are the ones every package writes
    (G-45). What no file of a package says is taken from the manifest and pinned elsewhere, and nothing else is (G-48):
    the order of the surfaces (each named once, G-46), the frame rate (bound by every header's timeline digest) and the
    rigid transforms. No evidence file of a package carries the effective rigid transforms (`input.json` stays in the
    live state; `samples.json` keeps only the solver curves of moving solver bodies, about the pivot the build holds;
    `segment.json` is the raw request, without the held, derived and projected poses), so each transform is checked
    to be a proper rigid matrix here and bound to the rigid arrays in `_read_state`."""
    timeline = manifest["timeline"] if isinstance(manifest["timeline"], dict) else {}
    fps = timeline.get("fps")
    timeline = timeline_of(fps if v2.number(fps) and fps > 0 else 1.0, frames)
    checked = report["surfaces"]
    # each surface once: a surface named twice, with its streams and track, is no surface of the evidence (G-46)
    named = list(dict.fromkeys(s["surface_id"] for s in manifest["surfaces"]))
    order = [sid for sid in named if sid in checked] + sorted(set(checked) - set(named))
    tracked = {(t.get("object_id"), t.get("surface_id")): t.get("transforms") for t in manifest["rigid_tracks"]
               if isinstance(t, dict)}
    surfaces, plans, tracks = [], [], []
    for sid in order:
        oid, present = checked[sid]["object_id"], checked[sid]["layers"]
        shape = rests.get(sid)
        # the reference's own bytes and digest were verified against the file; its format and path are derived
        rest = dict(path=f"surfaces/{sid}/rest.json", format=v2.REST,
                    **({} if shape is None else {key: shape["ref"][key] for key in ("bytes", "sha256")}))
        row = dict(object_id=oid, surface_id=sid, rest=rest,
                   reference_sha256=None if shape is None else shape["fingerprint"],
                   order_scope=ORDER_SCOPE, vertex_count=None if shape is None else len(shape["vertices"]))
        surfaces.append(row)
        base = None
        if "final" in present:
            # the check report says the layer is there: its header must be, never read as "no final layer" (G-47)
            name = stream_path(sid, "final") + ".json"
            header = results.read_json_member(folder, name)
            v2.require(isinstance(header, dict) and header.get("base") in v2.BASES, name,
                       "A final layer's array header names its base")
            base = header["base"]
        elif "physics" not in present:
            base = "physics"  # neither layer: a physics-based binding on an object the build did not solve
        rigid = "physics" in present and oid not in report["objects"]
        plans.append((row, layout(rigid, oid in report["objects"], base), base))
        if rigid:
            transforms = tracked.get((oid, sid))
            at = f"results.json#/rigid_tracks/{len(tracks)}/transforms"
            v2.require(isinstance(transforms, list) and len(transforms) == len(frames), at,
                       "A rigid track has one transform per published frame")
            for j, m in enumerate(transforms):
                problem = _rigid_problem(m)
                v2.require(problem is None, f"{at}/{j}", problem)
            tracks.append(dict(object_id=oid, surface_id=sid, producer="rigid_transform", transforms=transforms))
    return timeline, surfaces, plans, tracks


def _read_state(folder, manifest, kind, sealed=None):
    """Read one state, live (`sealed`: its session's build and effective input) or exported (None): every file
    reference against the bytes, then the whole manifest against the one the sealed evidence implies, in one
    comparison, then each array header and each rigid array against the same derivation. Returns the identity."""
    subject = manifest["subject"]
    state_id = subject.get("state_id") if isinstance(subject, dict) else None
    identity = read_identity(folder)
    if not v2.digest(state_id) or digest(identity) != state_id:
        raise RevisionError("digest_mismatch", "State identity differs from the state the results name",
                            "state.json#/identity")
    # 1. the file references themselves, against the bytes on disk
    evidence = manifest["evidence"]
    v2.require(isinstance(evidence, list) and all(isinstance(ref, dict) for ref in evidence)
               and sorted(ref.get("path") for ref in evidence) == sorted(EVIDENCE), "results.json#/evidence",
               "A session state lists exactly its five evidence files")
    refs = {ref["path"]: _verify(folder, ref) for ref in evidence}
    v2.require(isinstance(manifest["surfaces"], list) and isinstance(manifest["streams"], list)
               and isinstance(manifest["rigid_tracks"], list), "results.json",
               "Expected the lists of surfaces, streams and rigid tracks")
    rests = {}
    if sealed is None:
        for s in manifest["surfaces"]:
            v2.require(isinstance(s, dict) and isinstance(s.get("surface_id"), str) and isinstance(s.get("rest"), dict),
                       "results.json#/surfaces")
            ref = _verify(folder, {k: v for k, v in s["rest"].items() if k != "base"})
            # the file a surface names must be that surface's geometry, not merely a file whose digest was copied along
            shape = results.read_json_member(folder, ref["path"])
            actual = v2.reference_sha256(shape["vertices_mm"], shape["faces"])
            if actual != s.get("reference_sha256"):
                raise RevisionError("digest_mismatch", "The rest surface differs from its reference fingerprint",
                                    ref["path"], s.get("reference_sha256"), actual)
            rests[s.get("surface_id")] = dict(ref=ref, fingerprint=actual, vertices=shape["vertices_mm"])
    for stream in manifest["streams"]:
        v2.require(isinstance(stream, dict), "results.json#/streams")
        if stream.get("available"):
            for key in ("header", "array"):
                refs[stream[key]["path"]] = _verify(folder, stream[key])
    attempt = results.read_json_member(folder, "attempt.json")
    if digest(attempt["settings"]) != identity["settings_sha256"]:
        raise RevisionError("digest_mismatch", "The kept settings differ from the state identity",
                            "attempt.json#/settings")
    report = results.read_json_member(folder, "checks.json")
    frames = _sealed_frames(folder, identity)
    # 2. the manifest the sealed evidence implies, compared in one piece
    if sealed is None:
        timeline, surfaces, plans, tracks = _implied_package(folder, manifest, frames, report, rests)
    else:
        timeline, surfaces, plans, tracks = _implied_live(identity, frames, sealed)

    def reference(path, fmt):
        return dict(refs[path], format=fmt) if path in refs else file_ref(folder, path, fmt)

    streams = []
    for row, plan, base in plans:
        for layer in ("physics", "final"):
            header = array = None
            if plan[layer]["available"]:
                path = stream_path(row["surface_id"], layer)
                header, array = reference(path + ".json", HEADER_FORMAT), reference(path + ".npy", "npy")
            streams.append(stream_record(row, layer, plan[layer], base, len(frames), header, array))
    implied = manifest_of(kind, identity, timeline, surfaces, streams, tracks, report["warnings"],
                          [dict(refs[name], format=fmt)
                           for name, fmt in sorted(evidence_formats(identity["policy"]).items())])
    if store.canonical(implied) != store.canonical(manifest):
        at = _first_difference(implied, manifest, "results.json#")
        raise RevisionError("invalid", "The results manifest differs from what the state's sealed evidence implies", at)
    # 3. each array header says what the manifest says; each rigid array is its track's motion of its rest surface
    i = 0
    for row, plan, base in plans:
        for layer in ("physics", "final"):
            if plan[layer]["available"]:
                header = header_of(row, layer, plan[layer], base, identity, timeline, streams[i]["array"])
                v2.require(results.read_json_member(folder, streams[i]["header"]["path"]) == header,
                           f"results.json#/streams/{i}", "The stream record and its array header say different things")
            i += 1
    rest_vertices = sealed.rest_vertices if sealed is not None else (lambda sid: rests[sid]["vertices"])
    for i, track in enumerate(tracks):
        data = results.read_member(folder, stream_path(track["surface_id"], "physics") + ".npy")
        values = np.load(io.BytesIO(data), allow_pickle=False)
        m = np.asarray(track["transforms"], dtype=float).reshape(-1, 4, 4)
        rest = np.asarray(rest_vertices(track["surface_id"]), dtype=float)
        moved = rest @ m[:, :3, :3].transpose(0, 2, 1) + m[:, None, :3, 3]
        v2.require(values.shape == moved.shape and bool(np.all(np.abs(values - moved) <= RIGID_TOLERANCE_MM)),
                   f"results.json#/rigid_tracks/{i}/transforms",
                   "The rigid track differs from the motion of its surface's physics array")
    return identity


def verify_live(folder, manifest, snapshot=None):
    """A published state in its session: also the session it belongs to, the sealed build its rest surfaces come
    from, the two identity inputs it would be continued from, and the solver's own files. `snapshot`: the session's
    build as `build.load` verified it, when the caller has it (no second read of the build). Returns the state's
    effective input."""
    v2.require(folder.parent.name == "states" and v2.digest(folder.name)
               and isinstance(manifest["subject"], dict) and manifest["subject"].get("state_id") == folder.name,
               "results.json#/subject/state_id")
    session = folder.parent.parent
    meta = results.read_json_member(session, "session.json")
    if not isinstance(meta, dict) or meta.get("format") != WRITER:  # the same code as every session command (2.9)
        raise RevisionError("unsupported_format", "Unsupported session", "session.json#/format", WRITER,
                            meta.get("format") if isinstance(meta, dict) else None)
    if "policy" in meta and meta["policy"] not in READABLE_POLICIES:  # a missing one fails the identity check below
        raise RevisionError("unsupported", "The session is pinned to check rules this program does not have",
                            "session.json#/policy", list(READABLE_POLICIES), meta["policy"])
    identity = read_identity(folder)
    if digest(identity) != folder.name:
        raise RevisionError("digest_mismatch", "State identity differs from the state the results name",
                            "state.json#/identity")
    if identity["session_id"] != meta["session_id"] or identity["build_id"] != meta["build_id"]:
        raise RevisionError("digest_mismatch", "State identity differs from the session", "state.json#/identity")
    if identity["policy"] != meta.get("policy"):
        raise RevisionError("invalid", "The state was judged by other check rules than its session pins",
                            "state.json#/identity/policy", meta.get("policy"), identity["policy"])
    attempt = results.read_json_member(folder, "attempt.json")
    v2.require(attempt["settings"]["solver_settings"] == meta["solver_settings"],
               "attempt.json#/settings/solver_settings")
    sealed = {}
    for name in ("input", "output_plan"):
        data = results.read_member(folder, name + ".json")
        if store.sha256(data) != identity[name + "_sha256"]:
            raise RevisionError("digest_mismatch", "Published member differs from the state identity", name + ".json")
        sealed[name] = data
    for ref in attempt["solver_files"]:
        _verify(folder, ref)
    build = session / "build"
    if snapshot is not None:
        record = snapshot.record

        def rest_vertices(sid):
            return snapshot.rests[sid]["vertices_mm"]
    else:
        record = results.read_json_member(build, "build.json")
        from asrp_core import (
            build as builds,  # the module: `build` here is the session's build folder
        )

        if not isinstance(record, dict) or record.get("format") != builds.FORMAT:
            raise RevisionError("unsupported_format", "Unsupported build", "build.json#/format", builds.FORMAT,
                                record.get("format") if isinstance(record, dict) else None)

        def rest_vertices(sid):
            row = next(row for row in surfaces_of(record) if row["surface_id"] == sid)
            return results.read_json_member(build, row["rest"]["path"])["vertices_mm"]
    if record["build_id"] != identity["build_id"] or digest({k: v for k, v in record.items() if k != "build_id"}) != record["build_id"]:
        raise RevisionError("digest_mismatch", "Different session build", "build.json#/build_id")
    if identity["scene"] != scene_of(record):
        raise RevisionError("digest_mismatch", "State identity names another scene than the session's build",
                            "state.json#/identity/scene")
    if snapshot is None:
        for row in surfaces_of(record):
            _verify(build, row["rest"])
    effective = store.strict_json(sealed["input"], "input.json")
    _read_state(folder, manifest, LIVE, _Sealed(record, rest_vertices, effective))
    return effective


def read_live(folder, snapshot=None):
    """A published state of a session as `results inspect` reads it (the one reader of a live state), for a caller
    that holds the session's verified build. Returns (the read manifest, the state's effective input)."""
    read = results.read_results_manifest(folder)
    subject = read.manifest["subject"]
    v2.require(isinstance(subject, dict) and subject.get("kind") == LIVE, "results.json#/subject/kind",
               "Expected a session state manifest")
    return read, verify_live(folder, read.manifest, snapshot)


def verify_package(folder, manifest):
    """An exported state, read with nothing but its own folder."""
    _read_state(folder, manifest, EXPORT)


# --- carrying a state away (`results export-state`) -------------------------------------------------------------------


def as_package(manifest):
    """The manifest of the exported form of a live state's manifest. `as_live` is its exact inverse, so a package
    alone tells the digest of the live results it was made from."""
    surfaces = [dict(s, rest={k: v for k, v in s["rest"].items() if k != "base"}) for s in manifest["surfaces"]]
    return dict(manifest, subject=dict(manifest["subject"], kind=EXPORT, **SUBJECTS[EXPORT]), surfaces=surfaces)


def as_live(manifest):
    surfaces = [dict(s, rest=dict(s["rest"], base="session_build")) for s in manifest["surfaces"]]
    return dict(manifest, subject=dict(manifest["subject"], kind=LIVE, **SUBJECTS[LIVE]), surfaces=surfaces)


def _same_package(out, package, sources, done):
    """The output folder is there: the same package is left as it is; anything else is refused and not touched."""
    if os.path.islink(out) or os.path.isjunction(out) or not out.is_dir():
        raise RevisionError("conflict", "The output path exists and is not a real folder", out)
    have = {p.relative_to(out).as_posix() for p in out.rglob("*") if not p.is_dir()}
    try:
        same = results.read_member(out, results.RESULTS_NAME) == package
    except RevisionError:
        same = False
    if not same or have != {results.RESULTS_NAME, *sources}:
        raise RevisionError("conflict", "The output folder exists and does not hold this exported state", out)
    verify_package(out, store.strict_json(package, results.RESULTS_NAME))
    return done


def export_state(target, out, expect_sha256=None):
    """Copy one verified state (live, or already exported) into a folder that needs nothing else to be read: the
    results, the five evidence files, the stream headers and arrays and the rest surfaces. No restart cache, no solver
    file, no build. `out` appears whole by one rename, or an identical one is left as it is."""
    # A relative OUT is taken from the working folder. The members are checked as resolved paths under OUT, so OUT
    # itself must be absolute; its last name is kept as given (a link there is refused, not followed).
    out = Path(os.path.abspath(out))
    read = results.inspect(target)
    if expect_sha256 is not None and read.sha256 != expect_sha256:
        raise RevisionError("digest_mismatch", "The results manifest differs from the expected digest", str(target),
                            expect_sha256, read.sha256)
    manifest = read.manifest
    kind = manifest["subject"]["kind"]
    if kind not in SUBJECTS:
        raise RevisionError("unsupported_format", "Only a session state can be exported as a state",
                            "results.json#/subject/kind", "session_state or session_state_export", kind)
    root = (target if target.is_dir() else target.parent).resolve()
    exported = as_package(manifest) if kind == LIVE else manifest
    package = store.canonical(exported)
    done = dict(manifest=results.RESULTS_NAME, results_sha256=store.sha256(package),
                source_results_sha256=read.sha256 if kind == LIVE else digest(as_live(manifest)),
                state_id=manifest["subject"]["state_id"])
    sources = {ref["path"]: root for ref in manifest["evidence"]}
    sources.update({s["rest"]["path"]: results.rest_root(root, s) for s in manifest["surfaces"]})
    sources.update({s[key]["path"]: root for s in manifest["streams"] if s["available"] for key in ("header", "array")})
    if os.path.lexists(out):
        return _same_package(out, package, sources, done)
    store.logical_path(out.name)
    created = _make_parents(out.parent)
    try:
        stage = out.parent / f".partial-{uuid4().hex}"
        stage.mkdir()
        try:
            for name, base in sources.items():
                (stage / name).parent.mkdir(parents=True, exist_ok=True)
                with os.fdopen(store._open_under(base, store.resolved_under(base, name)), "rb") as source, \
                        (stage / name).open("xb") as copy:
                    shutil.copyfileobj(source, copy)
            store.write_new(stage / results.RESULTS_NAME, package)
            verify_package(stage, exported)  # the copies, not the source, are what the package promises
            if store.install_new(stage, out):
                return done
        finally:
            with suppress(OSError):
                shutil.rmtree(stage)
        return _same_package(out, package, sources, done)  # another request, or the same one, got there first
    except BaseException:
        for made in reversed(created):  # a refusal leaves no folder this call made
            with suppress(OSError):
                made.rmdir()
        raise
