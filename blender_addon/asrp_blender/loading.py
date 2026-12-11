"""The thin bridge to session results (ADR-66; DESIGN 4.6): standard library and bpy only, every check by the core.

The core verifies the manifest and writes a strict playback export into a private temporary folder; the preview is a
mesh of its own built from the receipt's rest rows and faces, never an existing object. The scene is changed only after
every check passed; a refusal leaves the scene and no temporary folder. A preview's folder is removed once its object
is gone (at the next load) and when Blender exits.
"""

import atexit
import json
import os
import shutil
import struct
import subprocess
import tempfile
from pathlib import Path

import bpy

from . import cache_binding
from .cache_binding import AttachRefused

PREVIEW_MARK = "asrp_preview"
PC2_HEAD = struct.Struct("<12siiffi")
FOLDERS: set[Path] = set()  # the temporary folders this Blender made, each kept while its preview object exists
atexit.register(lambda: [shutil.rmtree(folder, ignore_errors=True) for folder in FOLDERS])


def core_process(*args: str) -> subprocess.CompletedProcess:
    """One core command through the project's venv."""
    project = os.environ.get("ASRP_PROJECT") or str(Path(__file__).resolve().parents[2])
    uv = shutil.which("uv")
    if uv is None:
        raise AttachRefused("Cannot find uv on PATH")
    return subprocess.run([uv, "run", "--no-sync", "--project", project, "asrp", *args], capture_output=True,
                          text=True, encoding="utf-8", env={**os.environ, "PYTHONIOENCODING": "utf-8"}, timeout=3600)


def core_json(*args: str) -> dict:
    """One core command; its JSON answer, or AttachRefused with the core's own refusal."""
    proc = core_process(*args)
    if proc.returncode != 0:
        lines = [line for line in proc.stderr.splitlines() if line.strip()]
        try:
            err = json.loads(lines[-1])
            why = f"{err['code']}: {err['message']}" + (f" ({err['at']})" if err.get("at") else "")
        except (IndexError, ValueError, KeyError, TypeError):
            why = lines[-1] if lines else f"exit code {proc.returncode}"
        raise AttachRefused(f"The core refused `{' '.join(args[:2])}`: {why}")
    try:
        return json.loads(proc.stdout)
    except ValueError:
        raise AttachRefused(f"`{' '.join(args[:2])}` did not answer with JSON") from None


def checked_export(folder: Path, done: dict, want: dict) -> tuple[dict, Path]:
    """The receipt and cache the core wrote, checked against its answer and the request before anything is built."""
    raw = (folder / "playback.json").read_bytes()
    receipt = cache_binding.strict_loads(raw, "playback.json")
    if cache_binding.sha256(raw) != done.get("receipt_sha256") or receipt.get("results_sha256") != done.get("results_sha256"):
        raise AttachRefused("The playback receipt is not the one the core reported")
    for key, value in want.items():
        if receipt.get(key) != value:
            raise AttachRefused(f"The playback receipt is for another {key}: {receipt.get(key)!r}")
    frames = receipt.get("absolute_frames")
    if not isinstance(frames, list) or not frames:
        raise AttachRefused("The playback receipt lists no frames")
    path = (folder / receipt["cache"]["path"]).resolve()
    if not path.is_relative_to(folder.resolve()):
        raise AttachRefused("The playback cache lies outside the export folder")
    data = path.read_bytes()
    magic, version, points, _, _, samples = PC2_HEAD.unpack_from(data)
    if (cache_binding.sha256(data) != receipt["cache"]["sha256"] or magic != b"POINTCACHE2\0" or version != 1
            or points != len(receipt["vertices_mm"]) or samples != len(frames)
            or len(data) != PC2_HEAD.size + 12 * points * samples):
        raise AttachRefused("The playback cache does not match its receipt")
    return receipt, path


def preview(context, receipt: dict, cache: Path):
    """An independent mesh of the receipt's rest rows (row order kept), playing the cache from local frame 0, mm -> m."""
    rows = cache_binding.rows_of(receipt["vertices_mm"], "the receipt")
    faces = cache_binding.faces_of(receipt["faces"], len(rows), "the receipt")
    fps, base = cache_binding.display_rate(receipt["fps"])
    first = receipt["absolute_frames"][0]
    mesh = bpy.data.meshes.new(f"ASRP {receipt['layer']} preview")
    try:
        mesh.from_pydata(rows, [], faces)
        obj = bpy.data.objects.new(mesh.name, mesh)
    except BaseException:
        bpy.data.meshes.remove(mesh)
        raise
    obj.scale = (0.001, 0.001, 0.001)
    for key in ("results_sha256", "object_id", "surface_id", "layer"):
        obj[f"asrp_{key}"] = receipt[key]
    obj["asrp_first_frame"] = first
    obj[PREVIEW_MARK] = str(cache.parent)
    mod = obj.modifiers.new("ASRP result", "MESH_CACHE")
    mod.cache_format, mod.filepath, mod.deform_mode = "PC2", str(cache), "OVERWRITE"
    mod.time_mode, mod.play_mode, mod.frame_start, mod.frame_scale = "FRAME", "SCENE", 0.0, 1.0
    mod.forward_axis, mod.up_axis = "POS_Y", "POS_Z"
    scene = context.scene
    scene.collection.objects.link(obj)
    scene.frame_start, scene.frame_end = 0, len(receipt["absolute_frames"]) - 1
    scene.render.fps, scene.render.fps_base = fps, base
    context.view_layer.objects.active = obj
    return obj


def load_manifest(context, results: str, object_id: str, surface_id: str, layer: str, expect: str = "",
                  with_ancestors: bool = False):
    """`results inspect` and a strict `results export-playback` into a private temporary folder, then the preview."""
    pin = ["--expect-sha256", expect] if expect else []
    core_json("results", "inspect", results, *pin)
    kept = {str(Path(obj[PREVIEW_MARK]).parent) for obj in bpy.data.objects if PREVIEW_MARK in obj}
    for stale in [f for f in FOLDERS if str(f) not in kept]:
        shutil.rmtree(stale, ignore_errors=True)
        FOLDERS.discard(stale)
    folder = Path(tempfile.mkdtemp(prefix="asrp_preview_"))
    FOLDERS.add(folder)
    try:
        done = core_json("results", "export-playback", results, "--object", object_id, "--surface", surface_id,
                         "--layer", layer, "--out", str(folder / "export"), *pin,
                         *(["--with-ancestors"] if with_ancestors else []))
        receipt, cache = checked_export(folder / "export", done,
                                        {"object_id": object_id, "surface_id": surface_id, "layer": layer})
        return preview(context, receipt, cache)
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)
        FOLDERS.discard(folder)
        raise


class ASRP_OT_load_result_manifest(bpy.types.Operator):
    """Verify a results manifest through the core and preview one layer of one surface on a mesh of its own"""

    bl_idname = "asrp.load_result_manifest"
    bl_label = "Load result manifest"
    bl_options = {"REGISTER"}

    filepath: bpy.props.StringProperty(name="Results", subtype="FILE_PATH")
    object_id: bpy.props.StringProperty(name="Object")
    surface_id: bpy.props.StringProperty(name="Surface")
    layer: bpy.props.EnumProperty(name="Layer", items=[("physics", "Physics", ""), ("final", "Final", "")])
    expect_sha256: bpy.props.StringProperty(name="Expected manifest SHA-256")
    with_ancestors: bpy.props.BoolProperty(name="With ancestors", default=False)

    def execute(self, context):
        try:
            obj = load_manifest(context, self.filepath, self.object_id, self.surface_id, self.layer,
                                self.expect_sha256, self.with_ancestors)
        except (AttachRefused, OSError, KeyError, IndexError, TypeError, ValueError, struct.error) as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}
        self.report({"INFO"}, f"Loaded {obj.name}")
        return {"FINISHED"}


class ASRP_OT_check_backend(bpy.types.Operator):
    """Run `asrp doctor` in the solver core and show what it finds"""

    bl_idname = "asrp.check_backend"
    bl_label = "Check backend"

    def execute(self, context):
        try:
            proc = core_process("doctor", "--json")
            checks = json.loads(proc.stdout)
        except (AttachRefused, OSError, ValueError, subprocess.TimeoutExpired) as exc:
            self.report({"ERROR"}, f"`asrp doctor` did not answer: {exc}")
            return {"CANCELLED"}
        context.window_manager.asrp_status = proc.stdout
        problems = [c["name"] for c in checks if c["status"] != "ok"]
        self.report({"WARNING" if problems else "INFO"}, f"Backend checks not ok: {problems}" if problems else "Backend ready")
        return {"FINISHED"}
