"""Submission checks over measured node IDs, absolute frames, and immutable build geometry."""

import numpy as np

from asrp_core import checks, plausibility, scene_v2
from asrp_core.revision_store import RevisionError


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


def evaluate(snapshot, effective, frames, columns, positions, node_frames, tracks, layers):
    root = effective["initialization"] is not None
    report = dict(objects={}, surfaces={}, warnings=[])
    for tissue in snapshot.record["numbering"]["tissues"]:
        oid = tissue["object_id"]
        nodes = node_frames[oid]
        mesh = snapshot.meshes[oid]
        element0 = tissue["elements"][0]
        at = f"checks.json#/objects/{oid}/checks/"
        volume = plausibility.tet_mesh_valid(mesh.nodes, mesh.tets, nodes)
        for key in ("min_volume_ratio_frame", "max_volume_ratio_frame"):
            volume.numbers[key] = frames[volume.numbers[key]]
        if volume.numbers["inverted_tets"]:
            raise RevisionError("invalid", "Non-positive or non-finite deformed tetrahedron volume", at + "d",
                                actual=volume.numbers)
        if volume.numbers["out_of_bound_tets"]:
            for warning in checks._volume_warnings(mesh, nodes, oid):
                for entry in [warning, warning["worst"], *warning["examples"]]:
                    entry["frame"] = frames[entry["frame"]]
                    entry["element"] += element0
                report["warnings"].append(warning)
        verdicts = dict(d=dict(applicable=True, passed=True, threshold=dict(min_exclusive=0, warning_band=[0.5, 2]),
                               measurement=volume.numbers, reason="All signed volume ratios are finite and positive"))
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
