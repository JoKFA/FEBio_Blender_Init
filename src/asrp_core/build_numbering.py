"""Validate sealed FEBio IDs and recover the geometry referenced by them."""

from collections import defaultdict

import numpy as np

from asrp_core.scene_v2 import require

AT = "build.json#/numbering"


def _check(condition):
    require(condition, AT, "Numbering differs from the sealed static model")


def _id(value):
    return type(value) is int and value > 0


def _ids(values, *, first=1):
    """One complete, non-overlapping ID space, in any order."""
    _check(all(_id(value) for value in values) and len(set(values)) == len(values))
    _check(not values or (min(values) == first and max(values) == first + len(values) - 1))


def _span(bounds, size):
    _check(isinstance(bounds, list) and len(bounds) == 2 and all(_id(n) for n in bounds)
           and bounds[1] - bounds[0] + 1 == size)
    return range(bounds[0], bounds[1] + 1)


def read(numbering, meshes, mesh_records, bodies, attachments, groups, surfaces, start_id, scale):
    """Check ranges and references against sealed objects and attachments, then read anchor positions."""
    _check(_id(start_id) and isinstance(numbering["tissues"], list))
    tissues, node_ids, element_ids, materials, domains = {}, [], [], [], []
    for row in numbering["tissues"]:
        oid = row["object_id"]
        _check(oid in meshes and oid not in tissues)
        mesh = meshes[oid]
        nodes = _span(row["nodes"], len(mesh.nodes))
        tissues[oid] = nodes
        node_ids.extend(nodes)
        element_ids.extend(_span(row["elements"], len(mesh.tets)))
        materials.append(row["material"])
        domains.append(row["domain"])
    _check(set(tissues) == set(meshes))

    holds = defaultdict(set)
    for attachment in attachments:
        nodes = tissues[surfaces[attachment["source_surface_id"]]]
        holds[attachment["target_object_id"]].update(nodes[n] for n in attachment["hard_held"])

    controllers = [numbering["gravity_controller"], numbering["must_points_controller"]]
    by_id = {body["object_id"]: body for body in bodies}
    anchor_ids, seen, boundaries, stub_ids = {}, set(), [], []
    for row in numbering["body_rows"]:
        oid = row["object_id"]
        _check(oid in by_id and oid not in seen)
        seen.add(oid)
        body = by_id[oid]
        _check(row["name"] == body["name"])
        if not body["solver"]:
            _check(row["material"] is None and row["element"] is None and row["domain"] is None
                   and not any(row[key] for key in ("stub", "controllers", "boundary", "nodesets", "anchors")))
            continue
        stub, anchors = row["stub"], row["anchors"]
        _check(isinstance(stub, list) and len(stub) == 4 and all(_id(n) for n in stub)
               and stub == list(range(stub[0], stub[0] + 4)))
        _check(isinstance(anchors, list) and all(_id(n) for n in anchors) and len(anchors) % 3 == 0
               and len(set(anchors)) == len(anchors))
        stub_ids.extend(stub)
        element_ids.append(row["element"])
        materials.append(row["material"])
        domains.append(row["domain"])
        anchor_ids[oid] = set(anchors)
        expected_sets = {}
        if holds[oid]:
            expected_sets[f"hard_{row['name']}"] = sorted(holds[oid])
        if anchors:
            expected_sets[f"anchors_{row['name']}"] = anchors
        _check(row["nodesets"] == expected_sets and set(row["controllers"]) == set(body["dofs"])
               and len(row["boundary"]) == (len(body["dofs"]) or 1))
        controllers.extend(row["controllers"].values())
        boundaries.extend(row["boundary"])
    _check(seen == set(by_id))
    anchors = [n for ids in anchor_ids.values() for n in ids]
    _ids(stub_ids, first=start_id + len(node_ids))
    _ids(anchors, first=start_id + len(node_ids) + len(stub_ids))
    node_ids.extend(stub_ids)
    node_ids.extend(anchors)
    _ids(node_ids, first=start_id)
    _ids(element_ids, first=start_id)
    _ids(materials)
    _ids(controllers)
    for names in (domains, boundaries):
        _check(all(isinstance(name, str) and bool(name) and name.isascii() for name in names)
               and len(set(names)) == len(names))
    _check(type(numbering["node_count"]) is int and numbering["node_count"] == len(node_ids)
           and all(_id(n) for n in numbering["display_node_ids"])
           and numbering["display_node_ids"] == sorted(node_ids))

    positions, discrete_ids, discrete_names = {}, [], set()
    axes = np.eye(3)
    _check(len(numbering["edges"]) == len(attachments))
    for edge, attachment, group in zip(numbering["edges"], attachments, groups, strict=True):
        _check(edge["name"] == group.name and edge["levels"] == attachment["discrete"]
               and len(edge["levels"]) == len(group.levels))
        oid = surfaces[attachment["source_surface_id"]]
        bulk_nodes, mesh = tissues[oid], meshes[oid]
        target_anchors = anchor_ids[attachment["target_object_id"]]
        offset = mesh_records[oid]["spring_offset_febio"]
        pairs = set()
        for level_index, level in enumerate(edge["levels"]):
            discrete_ids.append(level["id"])
            name = level["name"]
            _check(isinstance(name, str) and bool(name) and name.isascii() and name not in discrete_names)
            discrete_names.add(name)
            for bulk, anchor, axis in level["pairs"]:
                _check(_id(bulk) and bulk in bulk_nodes and _id(anchor) and anchor in target_anchors
                       and anchor not in positions and type(axis) is int and 0 <= axis < 3)
                local = bulk - bulk_nodes.start
                _check((local, axis) not in pairs and group.level_of.get(local) == level_index)
                pairs.add((local, axis))
                positions[anchor] = mesh.nodes[local] * scale + axes[axis] * offset
        _check(len(pairs) == 3 * len(group.stiffness))
    _ids(discrete_ids)
    _check(set(positions) == set().union(*anchor_ids.values()))
    return dict(sorted(positions.items()))
