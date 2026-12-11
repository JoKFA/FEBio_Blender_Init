"""Pictures of one `asrp compare`: our surface, Ziva's surface and the distance heat map, at chosen frames.

    uv run python tools/render_comparison.py COMPARE_OUT --playback PLAYBACK --out DIR [--layer physics] [--frames 0,36]

COMPARE_OUT is the folder `asrp compare ... --out` wrote (compare_report.json, heatmap.json, heatmap_<layer>.f32,
ziva_playback/); PLAYBACK is the folder `asrp results export-playback` wrote from the same session state for the same
object, surface and layer (playback.json, playback.pc2). Both formats: docs/architecture/store-and-results-interface.md
sections 2.6 and 2.7. Without --frames the first and the last compared frame are drawn.

It runs in two halves. This half (plain Python) checks that the playback is the compared state, object, surface and
layer (the receipt's source manifest digest, absolute frames, object_id, surface_id, layer and vertex count against the
compare report and --layer), reads our PC2 cache and Ziva's cache of that layer (the file ziva_playback/playback.json
names for it), checks both and the heat map, and writes one temporary .npz. Then it starts Blender with `--background --factory-startup` (never a window) on
this same file, and that half renders one PNG per frame and picture with the Workbench engine, from an orthographic
camera that looks along -Y (the face looks down +Y), all three on our rest triangles (the compare pairs the rows, so
Ziva's rows are drawn on the same triangles):

    <layer>_f<frame>_ours.png    our surface        <layer>_f<frame>_ziva.png    Ziva's surface
    <layer>_f<frame>_heat.png    our surface coloured by the distance to Ziva's row (white 0 mm, red the largest
                                 distance on the drawn frames, written in the file name's sidecar heat_scale.json)
"""

import argparse
import json
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np

REPO = Path(__file__).resolve().parents[1]
PC2_HEADER = struct.Struct("<12siiffi")
SIZE = (600, 600)
COLOUR = (0.86, 0.36, 0.38, 1.0)


def read_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise SystemExit(f"cannot read {path}: {e}") from e


def read_pc2(path: Path) -> np.ndarray:
    """A PC2 cache as both writers here fix it: version 1, at least one point and sample, start 0.0, rate 1.0, the exact
    length, finite values."""
    try:
        data = path.read_bytes()
    except OSError as e:
        raise SystemExit(f"cannot read {path}: {e}") from e
    if len(data) < PC2_HEADER.size:
        raise SystemExit(f"{path}: shorter than a PC2 header")
    sig, version, points, start, rate, samples = PC2_HEADER.unpack_from(data)
    if (sig != b"POINTCACHE2\0" or version != 1 or points < 1 or samples < 1 or start != 0.0 or rate != 1.0
            or len(data) != PC2_HEADER.size + samples * points * 12):
        raise SystemExit(f"{path}: not a complete PC2 cache (version 1, start 0.0, rate 1.0, exact length)")
    values = np.frombuffer(data, dtype="<f4", offset=PC2_HEADER.size).reshape(samples, points, 3).astype(np.float64)
    if not np.isfinite(values).all():
        raise SystemExit(f"{path}: the cache holds a NaN or infinite coordinate")
    return values


def ziva_cache(ziva: dict, layer: str) -> str:
    """The file name of Ziva's cache of this layer in ziva_playback/playback.json: `versions` names each layer when the
    compare wrote a final one; without it the one cache is the physics layer."""
    versions = ziva.get("versions")
    name = versions.get(layer) if isinstance(versions, dict) else ziva.get("cache") if layer == "physics" else None
    if not isinstance(name, str) or not name or Path(name).name != name:
        raise SystemExit(f"ziva_playback/playback.json names no {layer} cache")
    return name


def triangles(faces, vertices: int) -> np.ndarray:
    """Each face fanned into triangles by its own corner count (a surface may mix triangles, quads and larger faces)."""
    if not isinstance(faces, list) or not faces:
        raise SystemExit("the playback receipt has no faces")
    out = []
    for face in faces:
        if (not isinstance(face, list) or len(face) < 3
                or any(type(i) is not int or not 0 <= i < vertices for i in face)):
            raise SystemExit(f"a face of the playback receipt is not three or more rows of the {vertices}: {face!r}")
        out += [(face[0], face[k], face[k + 1]) for k in range(1, len(face) - 1)]
    return np.asarray(out, dtype=np.int64)


def gather(compare_dir: Path, playback_dir: Path, layer: str, frames: list[int] | None) -> dict:
    report = read_json(compare_dir / "compare_report.json")
    heat_index = read_json(compare_dir / "heatmap.json")
    ours = read_json(playback_dir / "playback.json")
    ziva = read_json(compare_dir / "ziva_playback" / "playback.json")
    entry = heat_index.get("layers", {}).get(layer, {})
    if "file" not in entry:
        raise SystemExit(f"the compare has no {layer} layer: {entry.get('reason', 'not in heatmap.json')}")
    want = report["ours"]
    if ours.get("results_sha256") != want["results_sha256"] or ours.get("absolute_frames") != want["absolute_frames"]:
        raise SystemExit("the playback is not of the compared state (results_sha256 or absolute frames differ); export "
                         "it from the state the compare read")
    for key, value in (("object_id", want.get("object_id")), ("surface_id", want.get("surface_id")), ("layer", layer)):
        if value is None or ours.get(key) != value:
            raise SystemExit(f"the playback is of {key} {ours.get(key)!r}, the compare and --layer ask for {value!r}; "
                             "export the compared object, surface and layer")
    ours_points = read_pc2(playback_dir / ours["cache"]["path"])
    ziva_points = read_pc2(compare_dir / "ziva_playback" / ziva_cache(ziva, layer))
    count, vertices = len(want["absolute_frames"]), want["vertices"]
    heat = np.fromfile(compare_dir / entry["file"], dtype="<f4").astype(np.float64)
    if not np.isfinite(heat).all():
        raise SystemExit(f"{entry['file']}: the heat map holds a NaN or infinite distance")
    if len(ziva.get("vertices", [])) != vertices:
        raise SystemExit(f"ziva_playback has {len(ziva.get('vertices', []))} rest vertices, the compare paired {vertices}")
    if ours_points.shape != (count, vertices, 3) or ziva_points.shape != ours_points.shape or heat.size != count * vertices:
        raise SystemExit(f"shapes differ: ours {ours_points.shape}, ziva {ziva_points.shape}, heat {heat.size} values")
    absolute = want["absolute_frames"]
    frames = frames or [absolute[0], absolute[-1]]
    missing = [f for f in frames if f not in absolute]
    if missing:
        raise SystemExit(f"frame {missing[0]} was not compared; compared frames are {absolute[0]}..{absolute[-1]}")
    rows = [absolute.index(f) for f in frames]
    heat = heat.reshape(count, vertices)[rows]
    return {"frames": np.asarray(frames), "ours": ours_points[rows], "ziva": ziva_points[rows], "heat": heat,
            "faces": triangles(ours.get("faces"), vertices), "rest": ours_points[0], "layer": np.asarray(layer)}


def main_python() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("compare_out", type=Path, help="the folder `asrp compare --out` wrote")
    parser.add_argument("--playback", type=Path, required=True, help="the folder `asrp results export-playback` wrote")
    parser.add_argument("--out", type=Path, required=True, help="folder for the PNG files (made if missing)")
    parser.add_argument("--layer", default="physics", choices=("physics", "final"))
    parser.add_argument("--frames", help="absolute frames, comma separated (default: first and last compared)")
    args = parser.parse_args()
    from asrp_core.doctor import BLENDER_CANDIDATES, locate

    frames = [int(f) for f in args.frames.split(",")] if args.frames else None
    data = gather(args.compare_out, args.playback, args.layer, frames)
    blender = locate("ASRP_BLENDER", ["blender"], BLENDER_CANDIDATES)
    if getattr(blender, "path", None) is None:
        raise SystemExit("Blender not found (set ASRP_BLENDER)")
    args.out.mkdir(parents=True, exist_ok=True)
    scale = float(data["heat"].max())
    (args.out / "heat_scale.json").write_text(json.dumps({"layer": args.layer, "red_mm": scale}, allow_nan=False),
                                              encoding="utf-8")
    with tempfile.TemporaryDirectory(prefix="asrp-render-") as work:
        npz = Path(work) / "frames.npz"
        np.savez(npz, **data)
        done = subprocess.run([str(blender.path), "--background", "--factory-startup", "--python-exit-code", "1",
                               "--python", str(Path(__file__).resolve()), "--", str(npz), str(args.out.resolve())],
                              capture_output=True, text=True, encoding="utf-8", errors="replace")
    if done.returncode:
        raise SystemExit("Blender failed:\n" + "\n".join((done.stdout + done.stderr).splitlines()[-15:]))
    for f in data["frames"]:
        print(" ".join(f"{args.layer}_f{int(f)}_{who}.png" for who in ("ours", "ziva", "heat")))
    return 0


def main_blender() -> None:
    import bpy

    npz, out = sys.argv[sys.argv.index("--") + 1:][:2]
    data = np.load(npz)
    layer, faces = str(data["layer"]), data["faces"].tolist()
    scene = bpy.context.scene
    scene.render.engine = "BLENDER_WORKBENCH"
    scene.render.resolution_x, scene.render.resolution_y = SIZE
    scene.display.shading.light = "STUDIO"
    scene.world = scene.world or bpy.data.worlds.new("world")
    for obj in list(bpy.data.objects):
        bpy.data.objects.remove(obj)
    rest = data["rest"] * 0.001  # mm -> m
    low, high = rest.min(axis=0), rest.max(axis=0)
    centre = (low + high) / 2
    camera = bpy.data.objects.new("camera", bpy.data.cameras.new("camera"))
    camera.data.type, camera.data.ortho_scale = "ORTHO", float(max(high - low)) * 1.2 or 0.1
    camera.location = (float(centre[0]), float(high[1]) + 1.0, float(centre[2]))
    camera.rotation_euler = (np.pi / 2, 0.0, np.pi)  # looks along -Y, Z up
    scene.collection.objects.link(camera)
    scene.camera = camera
    red = float(data["heat"].max()) or 1.0
    for i, frame in enumerate(data["frames"].tolist()):
        for who in ("ours", "ziva", "heat"):
            points = (data["ziva"] if who == "ziva" else data["ours"])[i] * 0.001
            mesh = bpy.data.meshes.new(who)
            mesh.from_pydata([tuple(p) for p in points.tolist()], [], faces)
            obj = bpy.data.objects.new(who, mesh)
            scene.collection.objects.link(obj)
            shading = scene.display.shading
            if who == "heat":
                attr = mesh.color_attributes.new("distance", "FLOAT_COLOR", "POINT")
                for v, d in enumerate(data["heat"][i].tolist()):
                    t = min(max(d / red, 0.0), 1.0)
                    attr.data[v].color = (1.0, 1.0 - t, 1.0 - t, 1.0)
                shading.color_type = "VERTEX"
            else:
                shading.color_type, shading.single_color = "SINGLE", COLOUR[:3]
            scene.render.filepath = str(Path(out) / f"{layer}_f{frame}_{who}.png")
            bpy.ops.render.render(write_still=True)
            bpy.data.objects.remove(obj)
            bpy.data.meshes.remove(mesh)


if __name__ == "__main__":
    try:
        import bpy  # noqa: F401
    except ImportError:
        sys.path.insert(0, str(REPO / "src"))
        sys.exit(main_python())
    main_blender()
