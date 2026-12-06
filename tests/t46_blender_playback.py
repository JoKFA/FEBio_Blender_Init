"""Runs INSIDE a headless Blender (`blender --background --factory-startup --python this -- spec.json`).

Reads the exported receipt (asrp-playback/2) and its PC2, builds the receipt's reference mesh, attaches the PC2 the way the
add-on does (Mesh Cache modifier, OVERWRITE, frame mode, Z-up both sides), and for EVERY frame compares Blender's evaluated
world mesh with `expected.npy` (the run's float64 layer, read independently of the receipt). Writes a JSON verdict.
Spec: {"receipt": "<playback.json>", "expected": "<layer.npy>", "rest": "<the run's sealed rest.json>",
"result": "<out.json>", "tolerance": 1e-4}. The receipt's reference mesh (vertices_mm, faces) is also compared with
`rest` (the sealed rest mesh of the surface, read independently of the receipt): vertices to the tolerance, faces
exactly, and the faces must not be empty.
"""

import json
import sys
from pathlib import Path

import bpy
import numpy as np

spec = json.loads(Path(sys.argv[sys.argv.index("--") + 1]).read_text(encoding="utf-8"))
receipt_path = Path(spec["receipt"])
receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
expected = np.load(spec["expected"], allow_pickle=False)
verts = np.array(receipt["vertices_mm"], dtype=float)
faces = [tuple(int(i) for i in f) for f in receipt["faces"]]
rest = json.loads(Path(spec["rest"]).read_text(encoding="utf-8"))
rest_verts = np.array(rest["vertices_mm"], dtype=float)
faces_equal = bool(faces) and faces == [tuple(int(i) for i in f) for f in rest["faces"]]
rest_worst = float(np.abs(verts - rest_verts).max()) if verts.shape == rest_verts.shape else float("inf")

bpy.ops.wm.read_factory_settings(use_empty=True)
mesh = bpy.data.meshes.new("rest")
mesh.from_pydata(verts.tolist(), [], faces)
obj = bpy.data.objects.new("rest", mesh)
bpy.context.scene.collection.objects.link(obj)
bpy.context.view_layer.objects.active = obj
mod = obj.modifiers.new("ASRP result", "MESH_CACHE")
mod.cache_format = "PC2"
mod.filepath = str(receipt_path.parent / receipt["cache"]["path"])
mod.deform_mode = "OVERWRITE"
mod.time_mode = "FRAME"
mod.play_mode = "SCENE"
mod.frame_start = 0.0
mod.frame_scale = 1.0
mod.forward_axis = "POS_Y"
mod.up_axis = "POS_Z"

frames = int(receipt["shape"][0])
bpy.context.scene.frame_start, bpy.context.scene.frame_end = 0, frames - 1
worst, where, moved = 0.0, None, 0.0
for frame in range(frames):
    bpy.context.scene.frame_set(frame)
    evaluated = obj.evaluated_get(bpy.context.evaluated_depsgraph_get())
    m = evaluated.to_mesh()
    got = np.array([v.co[:] for v in m.vertices], dtype=float)
    evaluated.to_mesh_clear()
    assert got.shape == expected[frame].shape, (frame, got.shape, expected[frame].shape)
    d = np.abs(got - expected[frame])
    k = np.unravel_index(int(np.argmax(d)), d.shape)
    if d[k] > worst:
        worst, where = float(d[k]), {"frame": frame, "vertex": int(k[0]), "component": "xyz"[k[1]],
                                     "blender_mm": float(got[k]), "expected_mm": float(expected[frame][k])}
    moved = max(moved, float(np.abs(got - verts).max()))
Path(spec["result"]).write_text(json.dumps({"frames": frames, "worst_mm": worst, "worst_at": where,
                                            "moved_mm": moved, "rest_worst_mm": rest_worst,
                                            "faces_equal": faces_equal, "faces": len(faces),
                                            "passed": worst < spec["tolerance"] and moved > 0.0 and faces_equal
                                            and rest_worst < spec["tolerance"]}),
                                encoding="utf-8")
