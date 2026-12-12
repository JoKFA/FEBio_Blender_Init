"""Submission checks over measured node IDs, absolute frames, and immutable build geometry."""

import numpy as np

from asrp_core import checks, plausibility, scene_v2, tetmesh
from asrp_core import session_results as sr
from asrp_core.revision_store import RevisionError

TIP_WARNING = "volume_ratio_at_tip"  # /2: above the band, inside a generated mesh's tip set
UNMARKED_WARNING = "volume_ratio_unmarked_mesh"  # /2: above the band, on a mesh with no tip set


def _verdict(result, threshold=None):
    return dict(applicable=result.passed is not None, passed=result.passed, reason=result.message,
                threshold=threshold, measurement=result.numbers)


def _gate(result, pointer, threshold=None, guidance=""):
    if result.passed is False:
        raise RevisionError("invalid", result.message + guidance, pointer)
    return _verdict(result, threshold)


def _gravity(snapshot, oid, rest, display, edges, init):
    if not init or init["kind"] != "gravity":
        return plausibility.Check("gravity sag", None, "This segment has no gravity initialization window")
    held = np.array(sorted({v for edge in edges for v in edge["group"]["vertices"]}), dtype=int)
    free = np.setdiff1d(np.arange(len(rest)), held)
    gravity = snapshot.record["physical"]["values"]["gravity_mm_per_s2"]
    material = next(m for m in snapshot.record["materials"] if m["object_id"] == oid)
    estimate = plausibility.expected_sag(rest, free, held, gravity, material["density_t_per_mm3"],
                                         material["E_mpa"], snapshot.record["physics_length_scale"])
    end = init["settle_until_frame"]
    return plausibility.gravity_sag(rest, display, free, gravity, estimate,
                                   range(max(1, end - checks.SETTLE_FRAMES + 1), end + 1))


SAG_WARNING = "sag_outside_estimate"
NO_SAG_FRACTION = 1e-6  # a sag of at most this fraction of the estimate: gravity had no visible effect


def _sag(result, oid, sid, pointer, warnings):
    """Check c of a gravity root (3.1): the one-fixed-end estimate is no gate for a tissue held in several places. Only
    a sag of at most NO_SAG_FRACTION of the estimate is refused; outside the band [1/SAG_FACTOR, SAG_FACTOR] x the
    estimate the state publishes with a `sag_outside_estimate` warning."""
    if result.passed is None:
        return _verdict(result)
    sag, expected = result.numbers["mean_sag_along_gravity_mm"], result.numbers["expected_sag_mm"]
    band = [1 / plausibility.SAG_FACTOR, plausibility.SAG_FACTOR]
    threshold = dict(refused_at_or_below_mm=NO_SAG_FRACTION * expected, warning_band_mm=result.numbers["range_mm"])
    if sag <= NO_SAG_FRACTION * expected:
        raise RevisionError("invalid", f"Gravity had no visible effect on the tissue: {result.message}. Lengthen the "
                            "gravity window.", pointer, actual=sag, expected=expected)
    if not result.passed:
        warnings.append(dict(code=SAG_WARNING, object_id=oid, surface_id=sid, actual=sag, expected=expected,
                             ratio=sag / expected, band=band,
                             message="The estimate assumes a tissue fixed at one end; a tissue held in several places "
                                     "sags less than it, which is normal"))
    return dict(applicable=True, passed=True, reason=result.message, threshold=threshold, measurement=result.numbers)


def _anchors(snapshot, edges, positions, columns, tracks, root):
    observations = {anchor: edge["target_object_id"] for edge in edges for level in edge["discrete"]
                    for _, anchor, _ in level["pairs"]}
    ids = sorted(observations)
    rest = np.asarray([snapshot.anchor_positions_febio[n] for n in ids]).reshape(-1, 3)
    rest = rest / snapshot.record["physics_length_scale"]
    measured = positions[:, [columns[n] for n in ids]]
    if root:
        measured = np.concatenate((rest[None], measured))
    return plausibility.anchors_follow_bodies(rest, [observations[n] for n in ids], measured, tracks)


def _tip_tets(record, oid):
    """The tip set of a generated mesh (its build record's `tip_tets`, empty when welded), or None for a mesh with no
    tip set (`fine`, `lattice`: made before T-57), which cannot tell an opening's tip from a bad element (07 (d))."""
    row = next(row for row in record["meshes"] if row["object_id"] == oid)
    return row["tip_tets"] if row["kind"] == tetmesh.KIND_GENERATED else None


def _sample(oid, element0, frames, ratio, f, t):
    """One (frame row, tet) of a ratio array: the tet's zero-based row in its mesh, its element number, the absolute
    frame and the ratio."""
    return dict(object_id=oid, tet=int(t), element=element0 + int(t), frame=frames[f], ratio=float(ratio[f, t]))


def _over_limit(code, oid, element0, frames, ratio, rest, mask):
    """The report entry of the (frame, tet) pairs `mask` marks (2.9): their count and distinct tets, the largest ratio
    (ties: the lowest frame, then the lowest tet: argmax's row-major order), the first pairs by (frame, tet) and the
    rest volume (mm^3) of the distinct tets."""
    f, t = np.unravel_index(np.argmax(np.where(mask, ratio, -np.inf)), ratio.shape)
    hit = mask.any(axis=0)
    return dict(code=code, object_id=oid, count=int(mask.sum()), tets=int(hit.sum()),
                worst=_sample(oid, element0, frames, ratio, f, t),
                examples=[_sample(oid, element0, frames, ratio, f, t)
                          for f, t in np.argwhere(mask)[:checks.VOLUME_EXAMPLE_LIMIT]],
                over_limit_rest_volume_mm3=float(rest[hit].sum()), volume_basis="rest",
                expected=[plausibility.VOLUME_RATIO_MIN, plausibility.VOLUME_RATIO_MAX])


def _volume_v2(mesh, nodes, frames, oid, element0, tips, at, warnings):
    """Check d under asrp-session-checks/2 (07 (d)), judged on every (frame, tet) ratio, never on a capped summary.
    `nodes` passed the sign check, so every ratio is finite and positive. Below VOLUME_RATIO_MIN fails on every mesh;
    above VOLUME_RATIO_MAX fails outside the tip set of a generated mesh and is reported inside it, and is reported on
    a mesh with no tip set (`tips` None). Both ends pass. A failure names the worst offender of the failing kind.
    Returns the verdict's threshold and reason."""
    low, high = plausibility.VOLUME_RATIO_MIN, plausibility.VOLUME_RATIO_MAX
    rest = tetmesh.signed_volumes(mesh.nodes, mesh.tets)
    ratio = np.stack([tetmesh.signed_volumes(n, mesh.tets) for n in nodes]) / rest
    below = ratio < low
    if below.any():
        worst = _sample(oid, element0, frames, ratio,
                        *np.unravel_index(np.argmin(np.where(below, ratio, np.inf)), ratio.shape))
        raise RevisionError("invalid", f"Tet {worst['tet']} (element {worst['element']}) shrank to {worst['ratio']:.4g} "
                            f"of its rest volume at frame {worst['frame']}, below {low} ({int(below.sum())} tet-frames "
                            "below); the solution is not to be trusted there. Soften the motion, raise the substeps "
                            "or remesh", at, [low, high], worst)
    above = ratio > high
    if tips is None:
        if above.any():
            warnings.append(_over_limit(UNMARKED_WARNING, oid, element0, frames, ratio, rest, above))
        return (dict(min_exclusive=0, fail_below=low, report_above=high, tip_tets=None),
                f"Every signed volume ratio is finite, positive and at least {low}; the mesh carries no tip set, so a "
                f"ratio above {high} is reported, not failed")
    tip = np.zeros(len(mesh.tets), dtype=bool)
    tip[tips] = True
    outside = above & ~tip
    if outside.any():
        worst = _sample(oid, element0, frames, ratio,
                        *np.unravel_index(np.argmax(np.where(outside, ratio, -np.inf)), ratio.shape))
        raise RevisionError("invalid", f"Tet {worst['tet']} (element {worst['element']}) grew to {worst['ratio']:.4g} "
                            f"times its rest volume at frame {worst['frame']}, above {high} outside the mesh's opening "
                            f"tips ({int(outside.sum())} tet-frames); the solution is not to be trusted there. Soften "
                            "the motion, raise the substeps or remesh", at, [low, high], worst)
    if above.any():
        warnings.append(_over_limit(TIP_WARNING, oid, element0, frames, ratio, rest, above))
    where = f"only at the mesh's {len(tips)} opening tip tets, where it is reported" if tips else \
        "nowhere: the mesh is welded, without opening tip tets"
    return (dict(min_exclusive=0, fail_below=low, fail_above_outside_tips=high, tip_tets=len(tips)),
            f"Every signed volume ratio is finite, positive and at least {low}; above {high} {where}")


def _volume(policy, snapshot, oid, nodes, frames, element0, at, warnings):
    """Check d of one tissue under the check policy the session pinned: the verdict, or the refusal."""
    mesh = snapshot.meshes[oid]
    volume = plausibility.tet_mesh_valid(mesh.nodes, mesh.tets, nodes)
    for key in ("min_volume_ratio_frame", "max_volume_ratio_frame"):
        volume.numbers[key] = frames[volume.numbers[key]]
    if volume.numbers["inverted_tets"]:  # both policies
        raise RevisionError("invalid", "Non-positive or non-finite deformed tetrahedron volume", at,
                            actual=volume.numbers)
    if policy == sr.POLICY_V1:  # only warns outside the band
        if volume.numbers["out_of_bound_tets"]:
            for warning in checks._volume_warnings(mesh, nodes, oid):
                for entry in [warning, warning["worst"], *warning["examples"]]:
                    entry["frame"] = frames[entry["frame"]]
                    entry["element"] += element0
                warnings.append(warning)
        return dict(applicable=True, passed=True, threshold=dict(min_exclusive=0, warning_band=[0.5, 2]),
                    measurement=volume.numbers, reason="All signed volume ratios are finite and positive")
    threshold, reason = _volume_v2(mesh, nodes, frames, oid, element0, _tip_tets(snapshot.record, oid), at, warnings)
    return dict(applicable=True, passed=True, threshold=threshold, measurement=volume.numbers, reason=reason)


def evaluate(snapshot, effective, frames, columns, positions, node_frames, tracks, layers, *, policy):
    """The state's checks report under `policy`, the check policy of the session (sessions-and-results.md 1 "格式升级"):
    `advance` judges by the pinned (current) one, the deep audit replays the pinned one, whichever it is."""
    if policy not in sr.READABLE_POLICIES:
        raise RevisionError("unsupported", "Unknown session check policy", "session.json#/policy",
                            list(sr.READABLE_POLICIES), policy)
    root = effective["initialization"] is not None
    report = dict(objects={}, surfaces={}, warnings=[])
    for tissue in snapshot.record["numbering"]["tissues"]:
        oid = tissue["object_id"]
        nodes = node_frames[oid]
        mesh = snapshot.meshes[oid]
        at = f"checks.json#/objects/{oid}/checks/"
        verdicts = dict(d=_volume(policy, snapshot, oid, nodes, frames, tissue["elements"][0], at + "d",
                                  report["warnings"]))
        obj_edges = [edge for edge in snapshot.attachments_by_id.values()
                     if edge["source_surface_id"] in snapshot.embeddings[oid]]
        verdicts["b2"] = _gate(_anchors(snapshot, obj_edges, positions, columns, tracks, root), at + "b2",
                               plausibility.ANCHOR_TOLERANCE_MM)
        per_b, per_c = {}, {}
        for sid in snapshot.embeddings[oid]:
            rest = np.asarray(snapshot.rests[sid]["vertices_mm"])
            edges = [edge for edge in obj_edges if edge["source_surface_id"] == sid]
            hard = [dict(name=edge["id"], kind="hard", target=edge["target_object_id"], nodes=edge["hard_held"],
                         vertices=edge["group"]["vertices"]) for edge in edges if edge["kind"] == "hard"]
            physics = layers[oid, sid]["physics"]
            b = plausibility.follows_bones(hard, mesh.nodes, nodes, rest, physics, tracks)
            per_b[sid] = _gate(b, at + "b", plausibility.HARD_TOLERANCE_MM)
            c = _gravity(snapshot, oid, rest, physics, edges, effective["initialization"])
            per_c[sid] = _sag(c, oid, sid, at + "c", report["warnings"])
        for name, per in (("b", per_b), ("c", per_c)):
            applicable = any(v["applicable"] for v in per.values())
            verdicts[name] = dict(applicable=applicable, passed=True if applicable else None,
                                  reason="; ".join(v["reason"] for v in per.values()),
                                  threshold={sid: v["threshold"] for sid, v in per.items()}, measurement=per)
        init = effective["initialization"]
        settle = (plausibility.tissue_step(nodes, init["settle_until_frame"])
                  if init and init["kind"] == "gravity" else {})
        report["objects"][oid] = dict(checks=verdicts, settled=settle.get("tissue_settled", False), settling=settle)

    for (oid, sid), streams in layers.items():
        rest = snapshot.rests[sid]
        health = {}
        for layer, array in streams.items():
            at = f"checks.json#/surfaces/{sid}/layers/{layer}"
            scene_v2.require(array.shape == (len(frames), len(rest["vertices_mm"]), 3)
                             and array.size and np.isfinite(array).all(), at, "Missing or invalid surface samples")
            item = plausibility.surface_health(np.asarray(rest["vertices_mm"]), array, rest["faces"])
            item["worst"]["frame"] = frames[item["worst"]["frame"]]
            item["last"]["frame"] = frames[-1]
            health[layer] = item
        if binding := snapshot.skins.get(oid, {}).get(sid):
            # every bound surface, whichever base: controls that should move it must have moved its `final` off the
            # base the binding declares. A missing `final` passes only when nothing drives it (object_not_solved).
            # Driven means base + W @ T changes a float64 coordinate, computed here, not by the producer of `final`:
            # a control too small to change any coordinate drives nothing (sessions-and-results.md 3).
            start = 0 if root else 1
            controls = np.stack([effective["landmarks"][k][start:] for k in binding.names], axis=1)
            base = streams.get("physics") if snapshot.bases[sid] == "physics" else np.asarray(rest["vertices_mm"])
            moved = binding.weights @ controls
            driven = np.any(moved) if base is None else np.any(base + moved != base)
            final = streams.get("final")
            scene_v2.require(not driven or (final is not None and base is not None and np.any(final != base)),
                             f"checks.json#/surfaces/{sid}/layers/final", "Landmark controls had no display effect")
        report["surfaces"][sid] = dict(object_id=oid, layers=health)
    return report
