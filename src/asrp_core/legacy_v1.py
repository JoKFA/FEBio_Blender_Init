"""Attachment grouping and numbering for the legacy-v1 build profile."""

from dataclasses import dataclass, field

import numpy as np

from asrp_core import embed
from asrp_core.scene_v2 import migrated_source_name

SPRING_LEVEL_TOLERANCE = 0.02  # each node's binned stiffness is within 2 % of its own value (T-06a review)
MAX_SPRING_LEVELS = 5000  # a stop for the search for the level count; one FEBio material per level is cheap
MAX_DISTANCE_EDGES = 2.0
SPRING_OFFSET_EDGES = 5.0


def is_legacy_lips(scene, obj, surface) -> bool:
    """True for the lips of a migrated v1 scene: the legacy lips seam is kept only for them."""
    return (scene["origin"]["kind"] == "scene_v1"
            and scene["source_to_id"].get("object/soft_tissues/lips") == obj["id"]
            and any(ref.get("path") == "meshes/lips.obj" for ref in surface["source"]))


class AttachmentError(ValueError):
    """The profile cannot resolve the attachment groups as specified."""


@dataclass
class Attachment:
    name: str
    kind: str
    target: str
    weights: list
    stiffness: float | None


@dataclass
class Group:
    name: str
    kind: str
    target: str
    vertices: np.ndarray  # display vertex indices with weight > 0
    weights: np.ndarray
    nodes: np.ndarray  # tet node indices (0-based), sorted
    clipped: int  # barycentric coordinates < 0 among the group's vertices (set to 0 in λ̃)
    max_distance_mm: float
    base_stiffness: float | None = None
    stiffness: dict = field(default_factory=dict)  # spring: node -> N/mm, after conflicts
    conflicts: int = 0  # spring nodes dropped because a hard attachment holds them
    shared: int = 0  # spring nodes also wanted by another spring group
    levels: list = field(default_factory=list)  # spring: stiffness of each level, N/mm
    level_of: dict = field(default_factory=dict)  # spring: node -> level index
    max_level_error: float = 0.0


def _bin(values: np.ndarray, n_levels: int) -> tuple[np.ndarray, np.ndarray, float]:
    lo, hi = float(values.min()), float(values.max())
    if n_levels == 1 or hi <= lo * (1 + 1e-12):
        which = np.zeros(len(values), dtype=int)
    else:
        edges = np.geomspace(lo, hi, n_levels + 1)
        which = np.clip(np.searchsorted(edges, values, side="right") - 1, 0, n_levels - 1)
    used = sorted(set(which.tolist()))
    renumber = {old: new for new, old in enumerate(used)}
    levels = np.array([values[which == old].mean() for old in used])
    which = np.array([renumber[int(w)] for w in which])
    return levels, which, float((np.abs(levels[which] - values) / values).max())


def _levels(stiffness: dict, tolerance: float = SPRING_LEVEL_TOLERANCE) -> tuple[list, dict, float]:
    """Put node stiffnesses into log-spaced levels, as few as keep every node's level within `tolerance` (relative)
    of its own value; each level gets its members' mean, so the total is kept. Returns (levels, node -> level, worst error)."""
    nodes = sorted(stiffness)
    values = np.array([stiffness[n] for n in nodes])
    n = 1
    while True:
        levels, which, error = _bin(values, n)
        if error <= tolerance:
            break
        n += 1
        if n > MAX_SPRING_LEVELS:
            raise AttachmentError(f"{n} stiffness levels are not enough to keep every spring within {tolerance:.0%} of its "
                                "value; the stiffnesses of this group spread too widely")
    return levels.tolist(), {nd: int(w) for nd, w in zip(nodes, which)}, error


def attachment_groups(attachments, mesh, e, level_tolerance=SPRING_LEVEL_TOLERANCE):
    """Map attachment support, resolve hard priority and bin the surviving spring stiffnesses."""
    groups, hard = [], {}
    for a in attachments:
        w = np.array([[i, x] for i, x in a.weights if x > 0], dtype=float).reshape(-1, 2)
        verts, weights = w[:, 0].astype(int), w[:, 1]
        g = Group(a.name, a.kind, a.target, verts, weights, np.unique(e.nodes[verts]),
                  int((e.bary[verts] < 0).sum()), float(e.distance_mm[verts].max()))
        if a.kind == "hard":
            for n in g.nodes.tolist():
                other = hard.get(n)
                if other is not None and other[0] != a.target:
                    raise AttachmentError(
                        f"tet node {n} is held hard by {other[1]!r} (to {other[0]!r}) and by {a.name!r} (to {a.target!r}): "
                        "one node cannot join two rigid bodies (docs/05 section 3 rule 4)")
                hard.setdefault(n, (a.target, a.name))
        else:
            g.base_stiffness = float(a.stiffness)
            share = np.zeros(len(mesh.nodes))
            np.add.at(share, e.nodes[verts], weights[:, None] * embed.spread(e.bary[verts]))
            g.stiffness = {int(n): g.base_stiffness * float(share[n]) for n in g.nodes}
        groups.append(g)
    spring_groups = [g for g in groups if g.kind == "spring"]
    for g in spring_groups:
        held = [n for n in g.stiffness if n in hard]
        g.conflicts = len(held)
        for n in held:
            del g.stiffness[n]
    for g in spring_groups:
        others = set().union(*[set(o.stiffness) for o in spring_groups if o is not g])
        g.shared = len(set(g.stiffness) & others)
        if g.stiffness:
            g.levels, g.level_of, g.max_level_error = _levels(g.stiffness, level_tolerance)

    return groups, hard


def febio_names(rows, table):
    """Use original v1 labels for solver-facing names even after a scene rename."""
    return {row["id"]: migrated_source_name(table, row) for row in rows}


def numbering(object_id, node_count, element_count, body_rows, groups, hard, *, start_id):
    """Allocate the legacy profile's tissue, rigid-stub and spring IDs in FEBio order."""
    tissue = dict(object_id=object_id, nodes=[start_id, start_id + node_count - 1],
                  elements=[start_id, start_id + element_count - 1], material=1, domain="tissue")
    next_node, next_material, next_controller, next_discrete = tissue["nodes"][1] + 1, 2, 3, 1
    bodies, anchors, edges = [], {}, []
    for body in body_rows:
        name = body["name"]
        if not body["solver"]:
            bodies.append(dict(object_id=body["object_id"], name=name, material=None, element=None, stub=[],
                               controllers={}, boundary=[], nodesets={}, domain=None, anchors=[]))
            continue
        dofs = body["dofs"]
        controllers = dict(zip(dofs, range(next_controller, next_controller + len(dofs)), strict=True))
        held = [node + start_id for node, target in sorted(hard.items()) if target == name]
        anchors[name] = []
        bodies.append(dict(object_id=body["object_id"], name=name, material=next_material,
                           element=tissue["elements"][1] + next_material - 1,
                           stub=list(range(next_node, next_node + 4)),
                           controllers=controllers, boundary=[f"{name}_{dof}" for dof in (dofs or ["fixed"])],
                           nodesets={f"hard_{name}": held} if held else {}, domain=f"rb_{name}", anchors=anchors[name]))
        next_node += 4
        next_material += 1
        next_controller += len(dofs)
    for group in groups:
        levels = [dict(id=next_discrete + i, name=f"springs_{group.name}_{i}", pairs=[])
                  for i in range(len(group.levels))]
        for node in sorted(group.stiffness):
            pairs = levels[group.level_of[node]]["pairs"]
            for axis in range(3):
                pairs.append([node + start_id, next_node, axis])
                anchors[group.target].append(next_node)
                next_node += 1
        edges.append(dict(name=group.name, levels=levels))
        next_discrete += len(levels)
    for body in bodies:
        if body["anchors"]:
            body["nodesets"][f"anchors_{body['name']}"] = body["anchors"]
    return dict(tissues=[tissue], node_count=next_node - start_id,
                display_node_ids=list(range(start_id, next_node)), body_rows=bodies, edges=edges,
                gravity_controller=1, must_points_controller=2)
