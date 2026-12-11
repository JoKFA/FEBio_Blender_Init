"""Run the frozen lips-ours v2 input as one session root and judge it against the T-43 seal."""

import json
from pathlib import Path

import baseline as sealed_tool
import c02_support as c
import local_paths
import numpy as np
import pytest
import t46_scene as t

from asrp_core import doctor

CASE = "lips-ours"
TOL = 1e-9


def not_verified(what: str):
    print(f"NOT VERIFIED: {what}")
    pytest.skip(f"NOT VERIFIED: {what}; " + local_paths.HOW_TO_SET)


def frozen_case(case: str, sealed: Path) -> tuple[Path, Path, dict]:
    root = local_paths.baselines_v2()
    if root is None or not (root / case / "pair.json").is_file():
        not_verified(f"the frozen v2 baseline {case}")
    folder = root / case
    store, segment = folder / "store", folder / "segment.json"
    pair = json.loads((folder / "pair.json").read_bytes())
    assert pair["tag"] == case
    assert pair["sealed_manifest_sha256"] == sealed_tool.sha256(sealed / "baseline.json")
    assert pair["sealed_motion"]["sha256"] == sealed_tool.sha256(sealed / "inputs" / "trajectory.json")
    assert pair["segment"]["sha256"] == sealed_tool.sha256(segment)
    manifest = store / "scenes" / pair["revision"] / "scene.json"
    assert pair["revision"] == sealed_tool.sha256(manifest)
    scene = json.loads(manifest.read_bytes())
    assert scene["origin"] == {"kind": "scene_v1", "sha256": pair["origin_sha256"]}
    return store, segment, pair


def test_lips_ours_as_one_session_root_matches_the_sealed_arrays(tmp_path):
    root = local_paths.baselines()
    if root is None or not (root / CASE / "baseline.json").is_file():
        not_verified(f"the sealed baseline {CASE}")
    try:
        doctor.febio_exe()
    except FileNotFoundError:
        not_verified("FEBio 4.13 (febio4.exe)")
    sealed = root / CASE
    store, segment, pair = frozen_case(CASE, sealed)
    revision = pair["revision"]
    session = tmp_path / "session"
    moved = ("substeps_per_frame", "numerical_damping_rhoi", "motion_between_frames")
    source = json.loads((sealed / "inputs" / "scene.json").read_bytes())["solver"]
    declared = {key: source[key]["value"] for key in moved if source.get(key) is not None}
    scene = json.loads((store / "scenes" / revision / "scene.json").read_bytes())
    assert not set(moved) & set(scene["solver"]), sorted(scene["solver"])
    assert "substeps_per_frame" in declared, "the lips scene declares its substeps (the baseline was run with them)"
    assert {k: v["value"] for k, v in scene["session_defaults"].items()} == declared
    c.ok(c.cli("session", "create", revision, "--store", store, "--expect-store-id", pair["store_id"],
               "--profile", "legacy-v1", "--out", session, "--threads", "1", timeout=3600))
    locked = json.loads((session / "session.json").read_bytes())["solver_settings"]
    assert locked["values"]["substeps_per_frame"] == declared["substeps_per_frame"]
    assert locked["sources"]["substeps_per_frame"] == {"from": "scene",
                                                       "pointer": "scene.json#/session_defaults/substeps_per_frame"}
    out = c.ok(c.cli("session", "advance", session, "--parent", "root", "--segment", segment, timeout=7200))
    state = session / out["results"]
    manifest = c.ok(c.cli("results", "inspect", state))
    tissue = t.tissue_id(revision, store)
    surface = next(obj["surface_id"] for obj in pair["objects"] if obj["id"] == tissue)
    for layer in ("physics", "final"):
        found = [s for s in manifest["streams"] if (s["object_id"], s["surface_id"], s["layer"]) ==
                 (tissue, surface, layer) and s["available"]]
        assert len(found) == 1, layer
        new = sealed_tool.read_display(state.parent / found[0]["array"]["path"])
        old = sealed_tool.read_display(sealed / sealed_tool.display_path(layer))
        assert new.shape == old.shape, (layer, new.shape, old.shape)
        maximum, worst = sealed_tool.worst_difference(old, new)
        print(f"[{CASE}] session root {layer}: max |new - sealed| = {maximum:.3e} mm  worst {worst}")
        assert np.isfinite(maximum) and maximum <= TOL, (layer, maximum, worst)
