"""Resolve an edge's raw evidence from the verified source and its adopted rows from the store."""

from asrp_core import revision_store as store
from asrp_core import scene_v2 as v2
from asrp_core.revision_store import RevisionError, strict_json
from asrp_core.scene_v2 import number, pointer, require


def _origin(expected, actual, at):
    if expected != actual:
        raise RevisionError("digest_mismatch", "Source closure SHA-256 differs", at, expected, actual)


def _raw(manifest, edge_id, source_root):
    kind, expected = (manifest["origin"][key] for key in ("kind", "sha256"))
    key = next(k for k, identity in manifest["source_to_id"].items() if identity == edge_id)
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
    row = next((row for row in tree["attachments"] if row["name"] == name), None)
    require(row is not None, "scene.json#/source_to_id" + pointer(key))
    return dict(attributes={k: v for k, v in row.items() if k != "weights"}, source_weights=row["weights"],
                connections_in=None, target_weights=None, envelope_weights=None, map_error=None)


def query(root, manifest, store_id, revision, edge_id, source_root):
    edge = next((row for row in manifest["attachments"] if row["id"] == edge_id), None)
    if edge is None:
        raise RevisionError("missing", "Edge is missing from the revision", "scene.json#/attachments", actual=edge_id)
    wanted = {edge["source_surface_id"], edge["target_surface_id"]}
    surfaces = {row["id"]: row for row in manifest["surfaces"] if row["id"] in wanted}
    for surface in surfaces.values():
        v2.read_surface(root, surface)
    weights, participants = None, []
    weights_map = edge["source_weights"]
    if weights_map["blob"] is not None:
        desc = weights_map["blob"]
        at = root / "blobs" / desc["sha256"]
        payload = strict_json(store._read_blob(root, desc), at)
        v2._shape(payload, dict(weights=[lambda v: number(v) and 0 <= v <= 1], legacy_order=None), str(at) + "#")
        weights, order = payload["weights"], payload["legacy_order"]
        require(len(weights) == surfaces[edge["source_surface_id"]]["vertex_count"], str(at) + "#/weights")
        if manifest["origin"]["kind"] == "scene_v1":
            require(isinstance(order, list) and len(order) == weights_map["listed_count"]
                    and all(v2.count(i) and i < len(weights) for i in order) and len(order) == len(set(order)),
                    str(at) + "#/legacy_order")
        else:
            require(order is None, str(at) + "#/legacy_order")
        participants = [[i, weights[i]] for i in (range(len(weights)) if order is None else order) if weights[i] > 0]
        require(len(participants) == weights_map["positive_count"], str(at) + "#/weights")
    return dict(format="asrp-edge-provenance/1", revision=revision, store_id=store_id, edge=edge,
                raw=_raw(manifest, edge_id, source_root),
                adopted=dict(source_weights=weights, target_weights=None, envelope_weights=None,
                             participants=participants))
