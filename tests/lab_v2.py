"""The lab's lips as the kept v2 path holds them, for the judges of lab facts (weights, rest positions, units, order).

The input is the frozen lips-ours v2 store (tools/local_paths.baselines_v2, migrated from the scene the lab asset
import made), copied first because the frozen store is read-only, built with `asrp build --profile legacy-v1` and
read back with asrp_core.build.load. Without that store a judge is NOT VERIFIED.
"""

import json
import shutil
from pathlib import Path

import local_paths
import numpy as np
import pytest

from asrp_core import build, cli
from asrp_core.asset import coords
from asrp_core.landmark_geometry import LipModel

CASE = "lips-ours"


def _value(field):
    return field["value"] if isinstance(field, dict) else field


def frozen_lips(tmp: Path) -> dict:
    """{"skin", "lips_mm" (V, 3), "mm" (mm per scene unit), "pivot" (the jaw01 hinge pivot, mm), "store", "revision"}"""
    root = local_paths.baselines_v2()
    if root is None or not (root / CASE / "pair.json").is_file():
        pytest.skip(f"NOT VERIFIED: the frozen v2 baseline {CASE}; " + local_paths.HOW_TO_SET)
    store, out = tmp / "store", tmp / "build"
    shutil.copytree(root / CASE / "store", store)
    revision = json.loads((root / CASE / "pair.json").read_bytes())["revision"]
    assert cli.main(["build", revision, "--store", str(store), "--profile", "legacy-v1", "--out", str(out)]) == 0
    snapshot = build.load(out)
    [(_, surfaces)] = snapshot.skins.items()
    [(surface_id, skin)] = surfaces.items()
    scene = json.loads((store / "scenes" / revision / "scene.json").read_bytes())
    [jaw] = [d for d in scene["drivers"] if d["channel"] == "jaw01"]
    return {"skin": skin, "lips_mm": np.asarray(snapshot.rests[surface_id]["vertices_mm"], dtype=np.float64),
            "mm": float(_value(scene["coordinates"]["mm_per_scene_unit"])),
            "pivot": [float(p) for p in _value(jaw["hinge"]["pivot_mm"])], "store": store, "revision": revision}


def rest_model(lips: dict) -> LipModel:
    """The rest lip model: the binding's landmark rest positions (scene units, Y up) and the rest lips as the base."""
    rest_mm = np.asarray(lips["skin"].rest_world, dtype=np.float64)[:, :3, 3]
    return LipModel(tuple(lips["skin"].names), np.asarray(lips["skin"].weights, dtype=np.float64),
                    coords.from_mm_zup(rest_mm, lips["mm"]), lips["lips_mm"], "rest", lips["mm"])
