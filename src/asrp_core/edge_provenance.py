"""Resolve an edge's raw evidence from the verified source and its adopted rows from the store."""

from asrp_core import scene_v2 as v2
from asrp_core.revision_store import RevisionError
from asrp_core.scene_v2 import pointer, require


def _origin(expected, actual, at):
    if expected != actual:
        raise RevisionError("digest_mismatch", "Source closure SHA-256 differs", at, expected, actual)


def _raw(manifest, edge, source_root):
    kind, expected = (manifest["origin"][key] for key in ("kind", "sha256"))
    key = next(k for k, identity in manifest["source_to_id"].items() if identity == edge["id"])
    if kind == "ziva_static":
        from asrp_core.ziva_bundle import Capture

        capture = Capture(source_root)
        _origin(expected, capture.sha256, "seal.json#/files")
        name = key.removeprefix("attachment/")
        require(name in capture.attrs and name in capture.maps, "scene.json#/source_to_id" + pointer(key))
        return capture.raw_edge(name)

    from asrp_core import scene_migration

    frozen, tree = scene_migration.read(source_root)
    _origin(expected, scene_migration.origin(frozen), "scene.json#")
    name = key.removeprefix("attachment/attachments/")
    ref = edge["source"][0]
    row = next((row for i, row in enumerate(tree["attachments"])
                if row["name"] == name and ref["pointer"] == pointer("attachments", i)), None)
    require(row is not None, "scene.json#/source_to_id" + pointer(key))
    return dict(attributes={k: v for k, v in row.items() if k != "weights"}, source_weights=row["weights"],
                connections_in=None, target_weights=None, envelope_weights=None, map_error=None)


def query(root, manifest, store_id, revision, edge_id, source_root):
    verified = v2.verified_blobs(root, manifest)
    index, edge = next(((i, row) for i, row in enumerate(manifest["attachments"]) if row["id"] == edge_id),
                       (None, None))
    wanted = () if edge is None else (edge["source_surface_id"], edge["target_surface_id"])
    surfaces = {row["id"]: row for row in manifest["surfaces"] if row["id"] in wanted}
    desc = None if edge is None else edge["source_weights"]["blob"]
    keys = {surface["mesh"]["sha256"] for surface in surfaces.values()}
    if desc is not None:
        keys.add(desc["sha256"])
    payloads = {key: data for key, data in verified if key in keys}
    if edge is None:
        raise RevisionError("missing", "Edge is missing from the revision", "scene.json#/attachments", actual=edge_id)
    for surface in surfaces.values():
        v2.read_surface(root, surface, payloads[surface["mesh"]["sha256"]])
    weights, participants = None, []
    weights_map = edge["source_weights"]
    if desc is not None:
        at = "scene.json#" + pointer("attachments", index, "source_weights", "blob")
        weights, order = v2.read_weights(payloads[desc["sha256"]], surfaces[edge["source_surface_id"]], at)
        if manifest["origin"]["kind"] == "scene_v1":
            require(isinstance(order, list) and len(order) == weights_map["listed_count"]
                    and all(v2.count(i) and i < len(weights) for i in order) and len(order) == len(set(order)),
                    at + "/legacy_order")
        else:
            require(order is None, at + "/legacy_order")
        participants = [[i, weights[i]] for i in (range(len(weights)) if order is None else order) if weights[i] > 0]
        require(len(participants) == weights_map["positive_count"], at + "/weights")
    return dict(format="asrp-edge-provenance/1", revision=revision, store_id=store_id, edge=edge,
                raw=_raw(manifest, edge, source_root),
                adopted=dict(source_weights=weights, target_weights=None, envelope_weights=None,
                             participants=participants))
