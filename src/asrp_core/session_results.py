"""Project session observations, read a state's immutable results (live or exported) and export a state."""

import hashlib
import os
import shutil
from contextlib import suppress
from pathlib import Path
from uuid import uuid4

import numpy as np

from asrp_core import embed, results, skinning
from asrp_core import revision_store as store
from asrp_core import scene_v2 as v2
from asrp_core.export_playback import _make_parents
from asrp_core.revision_store import RevisionError

POLICY = "asrp-session-checks/1"
STATE_FORMAT = "asrp-session-state/1"
LIVE, EXPORT = "session_state", "session_state_export"
# what tells the two forms of one state apart in `results.json#/subject` (and the base of each rest reference)
SUBJECTS = {LIVE: dict(continuable=True, absent_reason=None),
            EXPORT: dict(continuable=False, absent_reason="exported_state")}
# 3.2: the evidence of a session state, live or exported; the other files of a live state are verified through
# the identity (input.json, output_plan.json) and through attempt.json (the solver's own files)
EVIDENCE = ("segment.json", "samples.json", "checks.json", "attempt.json", "state.json")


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


def _reason(base, layer):
    """Why a surface has no such layer (3.1), `base` being its binding's or None: a rest-based binding has no
    `physics`; a physics-based binding on an object this build does not solve has neither layer; an unbound surface
    has no `final`."""
    if layer == "physics":
        return "display_only_surface" if base == "rest" else "object_not_solved"
    return "no_display_processing" if base is None else "object_not_solved"


def expected_streams(record):
    """What the sealed build says a state of it publishes, per surface and layer, in the manifest's order:
    (object, surface, layer, available, reason, producer, base)."""
    rigid = {row["object_id"] for row in record["bodies"]}
    solved = {row["object_id"] for row in record["numbering"]["tissues"]}
    bases = {row["surface_id"]: row["display_binding"]["base"] for row in record["surfaces"] if row["display_binding"]}
    out = []
    for row in surfaces_of(record):
        oid, sid = row["object_id"], row["surface_id"]
        base = bases.get(sid)
        physics = oid in rigid or oid in solved
        final = base == "rest" or (base == "physics" and physics)
        for layer, available in (("physics", physics), ("final", final)):
            producer = None
            if available:
                producer = "rigid_transform" if oid in rigid else ("landmark_skinning" if layer == "final"
                                                                   else "tet_embedding")
            out.append((oid, sid, layer, available, None if available else _reason(base, layer), producer,
                        base if available and layer == "final" else None))
    return out


IDENTITY_KEYS = {"version", "session_id", "parent_state_id", "build_id", "input_sha256", "settings_sha256",
                 "output_plan_sha256", "policy"}


def read_identity(folder):
    """The identity object of a state this program reads: a known state format and the eight identity members."""
    state = results.read_json_member(folder, "state.json")
    if not isinstance(state, dict) or state.get("format") != STATE_FORMAT:
        raise RevisionError("unsupported_format", "Unsupported session state", "state.json#/format", STATE_FORMAT,
                            state.get("format") if isinstance(state, dict) else None)
    identity = state.get("identity")
    v2.require(isinstance(identity, dict) and set(identity) == IDENTITY_KEYS, "state.json#/identity")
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
    record = snapshot.record
    state_id = digest(ident)
    fps = record["physical"]["values"]["fps"]
    timeline = dict(fps=fps, absolute_frames=frames, seconds=[f / fps for f in frames])
    surfaces, streams, rigid_tracks = [], [], []
    for row in surfaces_of(record):
        oid, sid = row["object_id"], row["surface_id"]
        pair = dict(object_id=oid, surface_id=sid)
        surfaces.append(dict(**pair, rest=dict(base="session_build", **row["rest"]),
                             reference_sha256=row["reference_sha256"], order_scope=row["order_scope"],
                             vertex_count=row["vertex_count"]))
        if oid in bodies:
            rigid_tracks.append(dict(**pair, producer="rigid_transform", transforms=bodies[oid]))
        for layer in ("physics", "final"):
            values = layers[oid, sid].get(layer)
            stream = dict(**pair, layer=layer, available=values is not None, reason=_reason(snapshot.bases.get(sid), layer),
                          producer=None, header=None, array=None, dtype=None, first_row=None, shape=None)
            if values is not None:
                # Surface IDs are unique in a scene; the candidate results use the same layout. A second
                # UUID level would push a published member past Windows' 260-character path limit.
                path = f"streams/{sid}/{layer}"
                (folder / path).parent.mkdir(exist_ok=True, parents=True)
                np.save(folder / (path + ".npy"), np.asarray(values, dtype="<f8"), allow_pickle=False)
                array = file_ref(folder, path + ".npy", "npy")
                producer = "rigid_transform" if oid in bodies else ("landmark_skinning" if layer == "final"
                                                                    else "tet_embedding")
                header = dict(format="asrp-display/2", **pair, layer=layer, producer=producer,
                              reference_sha256=row["reference_sha256"], build_id=ident["build_id"], state_id=state_id,
                              shape=list(values.shape), coordinates=results.COORDINATES, array=array,
                              timeline_sha256=digest(timeline))
                if layer == "final":
                    stream["base"] = header["base"] = snapshot.bases[sid]
                put(folder, path + ".json", header)
                stream.update(available=True, reason=None, producer=producer, dtype="float64", first_row=0,
                              shape=list(values.shape), array=array, header=file_ref(folder, path + ".json", header["format"]))
            streams.append(stream)
    subject = dict(SUBJECTS[LIVE], kind=LIVE, id="session-state." + state_id, recorded_run_id=None,
                   state_id=state_id, session_id=ident["session_id"], build_id=ident["build_id"],
                   parent_state_id=ident["parent_state_id"])
    manifest = dict(format=results.FORMAT, subject=subject, scene=dict(**record["result_seed"]["scene"],
                    verification="sealed_build"), coordinates=results.COORDINATES, producer=dict(writer="asrp-session/1",
                    adapter=None), status=dict(execution="complete", verification_scope="sealed_build", warnings=warnings),
                    evidence=[file_ref(folder, name, fmt) for name, fmt in sorted(evidence.items())], surfaces=surfaces,
                    streams=streams, timeline=timeline, rigid_tracks=rigid_tracks)
    put(folder, "results.json", manifest)
    return digest(manifest)


def _verify(base, ref):
    actual = file_ref(base, ref["path"], ref["format"])
    if actual["sha256"] != ref["sha256"] or actual["bytes"] != ref["bytes"]:
        raise RevisionError("digest_mismatch", "Published member differs from its reference", ref["path"])


STREAM_KEYS = {"object_id", "surface_id", "layer", "available", "reason", "producer", "header", "array", "dtype",
               "first_row", "shape"}
REASONS = {"physics": {"display_only_surface", "object_not_solved"},
           "final": {"no_display_processing", "object_not_solved"}}
PRODUCERS = {"physics": {"rigid_transform", "tet_embedding"}, "final": {"landmark_skinning"}}


def _verify_state(folder, manifest, kind, rest_base):
    """What a live state and an exported one have in common: the identity, the five evidence files, the settings
    digest, the whole set of surfaces and streams its own check report implies (none missing, none more), every
    stream against a header that says the same, each rest file against the fingerprint of the surface that names it,
    and the warnings against the check report. Returns the identity."""
    subject = manifest["subject"]
    state_id = subject["state_id"]
    identity = read_identity(folder)
    if not v2.digest(state_id) or digest(identity) != state_id:
        raise RevisionError("digest_mismatch", "State identity differs from the state the results name",
                            "state.json#/identity")
    v2.require(subject == dict(SUBJECTS[kind], kind=kind, id="session-state." + state_id, recorded_run_id=None,
                               state_id=state_id, session_id=identity["session_id"], build_id=identity["build_id"],
                               parent_state_id=identity["parent_state_id"]), "results.json#/subject")
    v2.require(sorted(ref["path"] for ref in manifest["evidence"]) == sorted(EVIDENCE), "results.json#/evidence",
               "A session state lists exactly its five evidence files")
    for ref in manifest["evidence"]:
        _verify(folder, ref)
    attempt = results.read_json_member(folder, "attempt.json")
    if digest(attempt["settings"]) != identity["settings_sha256"]:
        raise RevisionError("digest_mismatch", "The kept settings differ from the state identity",
                            "attempt.json#/settings")
    report = results.read_json_member(folder, "checks.json")
    status = manifest["status"]
    v2.require(isinstance(status, dict) and set(status) == {"execution", "verification_scope", "warnings"}
               and store.canonical(status["warnings"]) == store.canonical(report["warnings"]),
               "results.json#/status/warnings", "The manifest warnings differ from the state's check report")
    timeline = manifest["timeline"]
    frames = timeline["absolute_frames"]
    v2.require(isinstance(frames, list) and frames and all(v2.count(f) for f in frames)
               and frames == list(range(frames[0], frames[0] + len(frames)))
               and timeline["seconds"] == [f / timeline["fps"] for f in frames], "results.json#/timeline")
    checked = report["surfaces"]
    surfaces = manifest["surfaces"]
    v2.require(len({s["surface_id"] for s in surfaces}) == len(surfaces) == len(checked)
               and all(s["surface_id"] in checked and checked[s["surface_id"]]["object_id"] == s["object_id"]
                       for s in surfaces), "results.json#/surfaces",
               "The manifest's surfaces are not the ones the state's check report covers")
    streams = manifest["streams"]
    v2.require(isinstance(streams, list) and len(streams) == 2 * len(surfaces), "results.json#/streams",
               "A session state lists a physics and a final stream record for every surface")
    moved = [(t["object_id"], t["surface_id"]) for t in manifest["rigid_tracks"]]
    for i, s in enumerate(surfaces):
        v2.require(s["rest"].get("base") == rest_base and v2.count(s["vertex_count"]), "results.json#/surfaces")
        rest = results.rest_root(folder, s)
        _verify(rest, s["rest"])
        # the file a surface names must be that surface's geometry, not merely a file whose digest was copied along
        shape = results.read_json_member(rest, s["rest"]["path"])
        actual = v2.reference_sha256(shape["vertices_mm"], shape["faces"])
        if actual != s["reference_sha256"] or len(shape["vertices_mm"]) != s["vertex_count"]:
            raise RevisionError("digest_mismatch", "The rest surface differs from its reference fingerprint",
                                s["rest"]["path"], s["reference_sha256"], actual)
        pair = dict(object_id=s["object_id"], surface_id=s["surface_id"])
        for layer, row in zip(("physics", "final"), streams[2 * i:2 * i + 2], strict=True):
            at = f"results.json#/streams/{2 * i + (layer == 'final')}"
            extra = {"base"} if layer == "final" and row.get("available") else set()
            v2.require(isinstance(row, dict) and set(row) == STREAM_KEYS | extra
                       and all(row[k] == v for k, v in pair.items()) and row["layer"] == layer
                       and row["available"] is (layer in checked[s["surface_id"]]["layers"]), at,
                       "The stream record is not the one the state's check report implies")
            if not row["available"]:
                v2.require(row == dict(**pair, layer=layer, available=False, reason=row["reason"], producer=None,
                                       header=None, array=None, dtype=None, first_row=None, shape=None)
                           and row["reason"] in REASONS[layer], at)
                continue
            _verify(folder, row["header"])
            _verify(folder, row["array"])
            header = dict(format="asrp-display/2", **pair, layer=layer, producer=row["producer"],
                          reference_sha256=s["reference_sha256"], build_id=identity["build_id"], state_id=state_id,
                          shape=[len(frames), s["vertex_count"], 3], coordinates=results.COORDINATES,
                          array=row["array"], timeline_sha256=digest(timeline))
            if layer == "final":
                header["base"] = row["base"]
            rigid = (s["object_id"], s["surface_id"]) in moved
            v2.require(row["reason"] is None and row["dtype"] == "float64" and row["first_row"] == 0
                       and row["shape"] == header["shape"] and row["header"]["format"] == header["format"]
                       and row["producer"] in PRODUCERS[layer] and (row["producer"] == "rigid_transform") is rigid
                       and (layer != "final" or row["base"] in v2.BASES)
                       and results.read_json_member(folder, row["header"]["path"]) == header, at,
                       "The stream record and its array header say different things")
    v2.require(len(set(moved)) == len(moved) and set(moved) <= {(s["object_id"], s["surface_id"]) for s in surfaces}
               and all(t.get("producer") == "rigid_transform" and isinstance(t.get("transforms"), list)
                       and len(t["transforms"]) == len(frames) for t in manifest["rigid_tracks"]),
               "results.json#/rigid_tracks")
    return identity, attempt


def verify_live(folder, manifest):
    """A published state in its session: also the session it belongs to, the sealed build its rest surfaces come
    from, the two identity inputs it would be continued from, and the solver's own files."""
    v2.require(folder.parent.name == "states" and v2.digest(folder.name)
               and manifest["subject"]["state_id"] == folder.name, "results.json#/subject/state_id")
    session = folder.parent.parent
    meta = results.read_json_member(session, "session.json")
    identity, attempt = _verify_state(folder, manifest, LIVE, "session_build")
    if identity["session_id"] != meta["session_id"] or identity["build_id"] != meta["build_id"]:
        raise RevisionError("digest_mismatch", "State identity differs from the session", "state.json#/identity")
    v2.require(attempt["settings"]["solver_settings"] == meta["solver_settings"],
               "attempt.json#/settings/solver_settings")
    for name in ("input", "output_plan"):
        if file_ref(folder, name + ".json", "json")["sha256"] != identity[name + "_sha256"]:
            raise RevisionError("digest_mismatch", "Published member differs from the state identity", name + ".json")
    for ref in attempt["solver_files"]:
        _verify(folder, ref)
    record = results.read_json_member(session / "build", "build.json")
    if record["build_id"] != identity["build_id"] or digest({k: v for k, v in record.items() if k != "build_id"}) != record["build_id"]:
        raise RevisionError("digest_mismatch", "Different session build", "build.json#/build_id")
    # the whole set the sealed build implies: every surface it publishes, as it seals it, and for each layer the
    # stream it says exists (or the reason it does not), with its producer and base
    sealed = [dict(object_id=s["object_id"], surface_id=s["surface_id"], rest=dict(base="session_build", **s["rest"]),
                   reference_sha256=s["reference_sha256"], order_scope=s["order_scope"],
                   vertex_count=s["vertex_count"]) for s in surfaces_of(record)]
    v2.require(manifest["surfaces"] == sealed, "results.json#/surfaces",
               "The manifest's surfaces are not the ones the session's build publishes")
    said = [(s["object_id"], s["surface_id"], s["layer"], s["available"], s["reason"], s["producer"], s.get("base"))
            for s in manifest["streams"]]
    v2.require(said == expected_streams(record), "results.json#/streams",
               "The manifest's streams are not the ones the session's build implies")
    rigid = {row["object_id"] for row in record["bodies"]}
    v2.require([(t["object_id"], t["surface_id"]) for t in manifest["rigid_tracks"]]
               == [(s["object_id"], s["surface_id"]) for s in sealed if s["object_id"] in rigid],
               "results.json#/rigid_tracks")


def verify_package(folder, manifest):
    """An exported state, read with nothing but its own folder."""
    _verify_state(folder, manifest, EXPORT, None)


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
