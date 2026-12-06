"""Play both exported lips layers in one headless Blender process and judge them against the run's arrays.

The spec names each layer's receipt and float64 array, the sealed rest mesh, the bad final expectations and the JSON
verdict output. The cache is evaluated on a fresh Blender mesh and scene for each layer. The final layer's evaluated
frames and receipt mesh are also used to judge the three bad expectations.
"""

import json
import sys
from pathlib import Path

import bpy
import numpy as np


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def evaluate(receipt_path):
    receipt_path = Path(receipt_path)
    receipt = read_json(receipt_path)
    verts = np.array(receipt["vertices_mm"], dtype=np.float64)
    faces = [tuple(int(i) for i in face) for face in receipt["faces"]]

    bpy.ops.wm.read_factory_settings(use_empty=True)
    mesh = bpy.data.meshes.new("rest")
    mesh.from_pydata(verts.tolist(), [], faces)
    obj = bpy.data.objects.new("rest", mesh)
    scene = bpy.context.scene
    scene.collection.objects.link(obj)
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
    scene.frame_start, scene.frame_end = 0, frames - 1
    positions = np.empty((frames, len(verts), 3), dtype=np.float64)
    coords = np.empty(verts.size, dtype=np.float32)
    for frame in range(frames):
        scene.frame_set(frame)
        evaluated = obj.evaluated_get(bpy.context.evaluated_depsgraph_get())
        evaluated_mesh = evaluated.to_mesh()
        try:
            assert len(evaluated_mesh.vertices) == len(verts), (frame, len(evaluated_mesh.vertices), len(verts))
            evaluated_mesh.vertices.foreach_get("co", coords)
            assert np.isfinite(coords).all(), (frame, "Blender evaluated non-finite coordinates")
            positions[frame] = coords.reshape(-1, 3)  # copy from Blender's float32 to the float64 comparison array
        finally:
            evaluated.to_mesh_clear()

    moved = float(np.abs(positions - verts).max())
    return positions, verts, faces, moved


def judge(playback, expected, rest, tolerance):
    positions, verts, faces, moved = playback
    assert positions.shape == expected.shape, (positions.shape, expected.shape)
    assert np.isfinite(expected).all(), "the expected positions contain non-finite coordinates"
    diff = np.abs(positions - expected)
    k = np.unravel_index(int(np.argmax(diff)), diff.shape)
    worst = float(diff[k])
    where = ({"frame": int(k[0]), "vertex": int(k[1]), "component": "xyz"[k[2]],
              "blender_mm": float(positions[k]), "expected_mm": float(expected[k])} if worst > 0.0 else None)

    rest_verts = np.array(rest["vertices_mm"], dtype=np.float64)
    faces_equal = bool(faces) and faces == [tuple(int(i) for i in face) for face in rest["faces"]]
    rest_worst = float(np.abs(verts - rest_verts).max()) if verts.shape == rest_verts.shape else float("inf")
    return {"frames": len(positions), "worst_mm": worst, "worst_at": where, "moved_mm": moved,
            "rest_worst_mm": rest_worst, "faces_equal": faces_equal, "faces": len(faces),
            "passed": worst < tolerance and moved > 0.0 and faces_equal and rest_worst < tolerance}


def main(spec):
    rest = read_json(spec["rest"])
    tolerance = spec["tolerance"]
    layers = spec["layers"]
    physics = evaluate(layers["physics"]["receipt"])
    results = {"physics": judge(physics, np.load(layers["physics"]["expected"], allow_pickle=False), rest, tolerance)}
    final = evaluate(layers["final"]["receipt"])
    expected = np.load(layers["final"]["expected"], allow_pickle=False)
    results["final"] = judge(final, expected, rest, tolerance)
    controls = spec["controls"]
    swapped = np.load(controls["swapped"]["expected"], allow_pickle=False)
    results["swapped"] = judge(final, swapped, rest, tolerance)
    for name in ("moved_vertex", "flipped_face"):
        results[name] = judge(final, expected, read_json(controls[name]["rest"]), tolerance)
    Path(spec["result"]).write_text(json.dumps(results), encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main(read_json(sys.argv[sys.argv.index("--") + 1]))
