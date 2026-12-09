"""Project session observations and read the live state's immutable results."""

import hashlib
import os

import numpy as np

from asrp_core import embed, results, skinning
from asrp_core import revision_store as store
from asrp_core import scene_v2 as v2
from asrp_core.revision_store import RevisionError

POLICY = "asrp-session-checks/1"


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
    for row in snapshot.record["result_seed"]["surfaces"]:
        oid, sid = row["object_id"], row["surface_id"]
        if oid in bodies:
            rest = np.asarray(snapshot.rests[sid]["vertices_mm"])
            matrices = np.asarray(bodies[oid]).reshape(-1, 4, 4)
            physics = rest @ matrices[:, :3, :3].transpose(0, 2, 1) + matrices[:, None, :3, 3]
        else:
            physics = np.stack([embed.apply(snapshot.embeddings[oid][sid], n) for n in nodes[oid]])
        streams = {"physics": physics}
        if binding := snapshot.skins.get(oid, {}).get(sid):
            controls = np.stack([effective["landmarks"][key][offset:] for key in binding.names], axis=1)
            streams["final"] = skinning.deform(physics, binding.weights, controls)
        layers[oid, sid] = streams
    return frames, bodies, columns, positions, nodes, layers


def publish_manifest(folder, snapshot, ident, frames, bodies, layers, warnings, evidence):
    record = snapshot.record
    state_id = digest(ident)
    fps = record["physical"]["values"]["fps"]
    timeline = dict(fps=fps, absolute_frames=frames, seconds=[f / fps for f in frames])
    surfaces, streams, rigid_tracks = [], [], []
    for row in record["result_seed"]["surfaces"]:
        oid, sid = row["object_id"], row["surface_id"]
        pair = dict(object_id=oid, surface_id=sid)
        surfaces.append(dict(**pair, rest=dict(base="session_build", **row["rest"]),
                             reference_sha256=row["reference_sha256"], order_scope=row["order_scope"],
                             vertex_count=row["vertex_count"]))
        if oid in bodies:
            rigid_tracks.append(dict(**pair, producer="rigid_transform", transforms=bodies[oid]))
        for layer in ("physics", "final"):
            values = layers[oid, sid].get(layer)
            stream = dict(**pair, layer=layer, available=values is not None, reason="no_display_processing",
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
                    stream["base"] = header["base"] = "physics"
                put(folder, path + ".json", header)
                stream.update(available=True, reason=None, producer=producer, dtype="float64", first_row=0,
                              shape=list(values.shape), array=array, header=file_ref(folder, path + ".json", header["format"]))
            streams.append(stream)
    subject = dict(kind="session_state", id="session-state." + state_id, recorded_run_id=None, state_id=state_id,
                   session_id=ident["session_id"], build_id=ident["build_id"], parent_state_id=ident["parent_state_id"],
                   continuable=True, absent_reason=None)
    manifest = dict(format=results.FORMAT, subject=subject, scene=dict(**record["result_seed"]["scene"],
                    verification="sealed_build"), coordinates=results.COORDINATES, producer=dict(writer="asrp-session/1",
                    adapter=None), status=dict(execution="complete", verification_scope="sealed_build", warnings=warnings),
                    evidence=[file_ref(folder, name, fmt) for name, fmt in sorted(evidence.items())], surfaces=surfaces,
                    streams=streams, timeline=timeline, rigid_tracks=rigid_tracks)
    put(folder, "results.json", manifest)
    return digest(manifest)


def verify_live(folder, manifest):
    state_id = folder.name
    v2.require(folder.parent.name == "states" and v2.digest(state_id), "results.json#/subject/state_id")
    session = folder.parent.parent
    subject = manifest["subject"]
    meta = results.read_json_member(session, "session.json")
    identity = results.read_json_member(folder, "state.json")["identity"]
    if digest(identity) != state_id or subject["state_id"] != state_id or identity["session_id"] != meta["session_id"]:
        raise RevisionError("digest_mismatch", "State identity differs from the session or its published name",
                            "state.json#/identity")
    v2.require(subject["session_id"] == meta["session_id"] and subject["build_id"] == identity["build_id"]
               == meta["build_id"] and subject["parent_state_id"] == identity["parent_state_id"], "results.json#/subject")

    def verify(base, ref):
        actual = file_ref(base, ref["path"], ref["format"])
        if actual["sha256"] != ref["sha256"] or actual["bytes"] != ref["bytes"]:
            raise RevisionError("digest_mismatch", "Published member differs from its reference", ref["path"])

    for ref in manifest["evidence"]:
        verify(folder, ref)
    record = results.read_json_member(session / "build", "build.json")
    if record["build_id"] != identity["build_id"] or digest({k: v for k, v in record.items() if k != "build_id"}) != record["build_id"]:
        raise RevisionError("digest_mismatch", "Different session build", "build.json#/build_id")
    refs = {(s["object_id"], s["surface_id"]): s for s in record["result_seed"]["surfaces"]}
    for s in manifest["surfaces"]:
        sealed = refs.get((s["object_id"], s["surface_id"]))
        v2.require(sealed and s["rest"] == dict(base="session_build", **sealed["rest"])
                   and s["reference_sha256"] == sealed["reference_sha256"], "results.json#/surfaces")
        verify(session / "build", s["rest"])
    for s in manifest["streams"]:
        if s["available"]:
            verify(folder, s["header"])
            verify(folder, s["array"])
            header = results.read_json_member(folder, s["header"]["path"])
            v2.require(all(header[k] == s[k] for k in ("object_id", "surface_id", "layer", "shape", "array"))
                       and header["reference_sha256"] == refs[s["object_id"], s["surface_id"]]["reference_sha256"]
                       and header["timeline_sha256"] == digest(manifest["timeline"]), "results.json#/streams")
