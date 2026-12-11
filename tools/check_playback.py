"""Session results -> Blender, checked frame by frame inside a real Blender (T-55 slice 3; DESIGN 4.6).

    blender --background --factory-startup --python-exit-code 1 --python tools/check_playback.py

The core's venv first makes the synthetic v2 scene of tests/t47_session.py (the hanging cube), a real-FEBio session
root -> a, and a state package of `a` (`results export-state`). The add-on's `asrp.load_result_manifest` then plays the
final layer of the live leaf with its ancestors and of the package. Blender's evaluated mesh is compared at every frame
and point with the manifests' float64 arrays rounded to float32 (read here with numpy, not from the PC2), and its rest
mesh with the receipt's rows. A wrong surface and a wrong object must be refused with the scene unchanged.
"""

import json
import shutil
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path

sys.dont_write_bytecode = True  # keep the repo clean when run from the verify gate
REPO = Path(__file__).resolve().parents[1]


def make(out: Path, standin: bool = False) -> None:
    """In the core's venv: the scene, the session (real FEBio, or the T-47 stand-in solver for the add-on check) and
    the package; prints where they are."""
    sys.path[:0] = [str(REPO / "tests"), str(REPO / "tools")]
    import c02_support as c
    import t47_session as ts

    v = ts.make_v2(out / "cube", out / "store", holds="hanging")
    session, env = out / "s", {}
    if standin:  # told the sag that check (c) expects, as tests/test_t47_examples.py does
        env = ts.spec_env(ts.standin(out / "standin"), out / "specs", {"sag": ts.expected_sag_mm(v) * ts.K})
    c.ok(ts.create(v["revision"], out / "store", session, env, profile=ts.write_profile(out)))
    parent, states = "root", []
    for name, doc in zip(("root", "a"), ts.CHAIN):
        proc = ts.advance(session, parent, ts.write_segment(out / "segments", f"{name}.json", doc), env, timeout=1800)
        assert proc.returncode == 0, proc.stderr[-2000:]
        parent = json.loads(proc.stdout)["state_id"]
        states.append(str(session / "states" / parent / "results.json"))
    c.ok(c.cli("results", "export-state", states[-1], "--out", out / "package"))
    tissue = ts.objects(v["revision"], out / "store")[ts.TISSUE]
    print(json.dumps({"root": states[0], "live": states[1], "package": str(out / "package" / "results.json"),
                      "object": tissue}))


def final_array(results: Path, object_id: str):
    import numpy as np

    manifest = json.loads(results.read_bytes())
    (stream,) = [s for s in manifest["streams"] if s["object_id"] == object_id and s["layer"] == "final" and s["available"]]
    return np.load(results.parent / stream["array"]["path"], allow_pickle=False), stream["surface_id"]


def play(bpy, np, results: Path, object_id: str, expected, *, with_ancestors=False) -> str:
    _, surface = final_array(results, object_id)
    assert bpy.ops.asrp.load_result_manifest(filepath=str(results), object_id=object_id, surface_id=surface,
                                             layer="final", with_ancestors=with_ancestors) == {"FINISHED"}
    obj = bpy.context.view_layer.objects.active
    receipt = json.loads((Path(obj["asrp_preview"]) / "playback.json").read_bytes())
    rest = np.empty(len(obj.data.vertices) * 3, dtype=np.float32)
    obj.data.vertices.foreach_get("co", rest)
    assert np.array_equal(rest, np.asarray(receipt["vertices_mm"], dtype=np.float32).ravel()), "rest rows differ"
    assert all(abs(s - 0.001) < 1e-9 for s in obj.scale), tuple(obj.scale)  # mm -> m, stored as float32
    assert len(obj.data.polygons) == len(receipt["faces"])
    want = expected.astype("<f4")
    scene = bpy.context.scene
    assert (scene.frame_start, scene.frame_end) == (0, len(want) - 1), (scene.frame_end, len(want))
    got = np.empty(want.shape[1] * 3, dtype=np.float32)
    worst = 0.0
    for frame in range(len(want)):
        scene.frame_set(frame)
        evaluated = obj.evaluated_get(bpy.context.evaluated_depsgraph_get())
        mesh = evaluated.to_mesh()
        mesh.vertices.foreach_get("co", got)
        evaluated.to_mesh_clear()
        worst = max(worst, float(np.abs(got.reshape(-1, 3) - want[frame]).max()))
    moved = float(np.abs(want - want[0]).max())
    assert worst == 0.0 and moved > 0.0, (worst, moved)
    return f"{results.parent.name[:12]}: {len(want)} frames x {want.shape[1]} points equal, moves {moved:.3f} mm"


def refused(bpy, **request) -> bool:
    before = set(bpy.data.objects.keys())
    try:  # an operator that reports an ERROR raises in a script
        ok = bpy.ops.asrp.load_result_manifest(layer="final", **request) == {"FINISHED"}
    except RuntimeError:
        ok = False
    return not ok and set(bpy.data.objects.keys()) == before


def main() -> None:
    import bpy
    import numpy as np

    sys.path.insert(0, str(REPO / "blender_addon"))
    import asrp_blender

    out = Path(tempfile.mkdtemp(prefix="asrp_pb_"))
    proc = subprocess.run([shutil.which("uv"), "run", "--project", str(REPO), "python", str(Path(__file__)), "--make",
                           str(out)], capture_output=True, text=True, encoding="utf-8")
    assert proc.returncode == 0, f"making the session failed:\n{proc.stdout[-2000:]}\n{proc.stderr[-2000:]}"
    info = json.loads(proc.stdout.strip().splitlines()[-1])
    tissue = info["object"]
    asrp_blender.register()
    try:
        root, live, package = (Path(info[k]) for k in ("root", "live", "package"))
        joined = np.concatenate([final_array(root, tissue)[0], final_array(live, tissue)[0]])
        print(play(bpy, np, live, tissue, joined, with_ancestors=True))
        print(play(bpy, np, package, tissue, final_array(package, tissue)[0]))
        _, surface = final_array(live, tissue)
        assert refused(bpy, filepath=str(live), object_id=tissue, surface_id=tissue), "a wrong surface was loaded"
        assert refused(bpy, filepath=str(live), object_id=str(uuid.uuid4()), surface_id=surface), "a wrong object was loaded"
        print("wrong surface and wrong object refused, scene unchanged")
        print("PLAYBACK CHECK PASSED")
        shutil.rmtree(out, ignore_errors=True)
    finally:
        asrp_blender.unregister()


if __name__ == "__main__":
    if "--make" in sys.argv:
        make(Path(sys.argv[sys.argv.index("--make") + 1]), standin="--standin" in sys.argv)
    else:
        main()
