"""The thin bridge to session results (ADR-66; DESIGN 4.6): standard library and bpy only, every check by the core.

The core verifies the manifest and writes a strict playback export into a private temporary folder; the preview is a
mesh of its own built from the receipt's rest rows and faces, never an existing object. The scene is changed only after
every check passed; a refusal leaves the scene and no temporary folder. A preview's folder is removed once its object
is gone (at the next load) and when Blender exits.
"""

import atexit
import json
import math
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
RECEIPT_FORMAT = "asrp-playback/2"
CACHE_FORMAT = "pc2/1"
PC2_MAGIC = b"POINTCACHE2\0"
PC2_HEAD = struct.Struct("<12siiffi")
FOLDERS: set[Path] = set()  # the temporary folders this Blender made (resolved), each kept while its preview exists
atexit.register(lambda: [shutil.rmtree(folder, ignore_errors=True) for folder in FOLDERS])


def core_project() -> str:
    """The asrp repository whose venv runs the core: $ASRP_PROJECT, else the folder chosen in the add-on's
    preferences, else the repository this add-on was loaded from. An add-on installed from disk lives in Blender's
    extensions folder, so without a choice it has no project: say where to choose one."""
    override = os.environ.get("ASRP_PROJECT")
    if override:
        return override
    addon = bpy.context.preferences.addons.get(__package__)
    chosen = bpy.path.abspath(addon.preferences.project_dir) if addon is not None else ""
    for folder in [chosen] if chosen else [str(Path(__file__).resolve().parents[2])]:
        if (Path(folder) / "pyproject.toml").is_file():
            return folder
    where = f"{chosen!r} holds no pyproject.toml" if chosen else "none is chosen"
    raise AttachRefused(f"Cannot find the ASRP project ({where}): choose the asrp repository folder in "
                        "Edit > Preferences > Add-ons > ASRP > ASRP project folder")


class ASRP_Preferences(bpy.types.AddonPreferences):
    bl_idname = __package__

    project_dir: bpy.props.StringProperty(
        name="ASRP project folder", subtype="DIR_PATH",
        description="The asrp repository (the folder with pyproject.toml) whose environment runs the core")

    def draw(self, context):
        self.layout.prop(self, "project_dir")
        self.layout.operator("asrp.check_backend")


def core_process(*args: str) -> subprocess.CompletedProcess:
    """One core command through the project's venv."""
    project = core_project()
    uv = shutil.which("uv")
    if uv is None:
        raise AttachRefused("Cannot find uv on PATH")
    return subprocess.run([uv, "run", "--no-sync", "--project", project, "asrp", *args], capture_output=True,
                          text=True, encoding="utf-8", env={**os.environ, "PYTHONIOENCODING": "utf-8"}, timeout=3600)


def core_json(*args: str) -> dict:
    """One core command; its JSON object, or AttachRefused with the core's own refusal."""
    proc = core_process(*args)
    if proc.returncode != 0:
        lines = [line for line in proc.stderr.splitlines() if line.strip()]
        try:
            err = json.loads(lines[-1])
            why = f"{err['code']}: {err['message']}" + (f" ({err['at']})" if err.get("at") else "")
        except (IndexError, ValueError, KeyError, TypeError, AttributeError):
            why = lines[-1] if lines else f"exit code {proc.returncode}"
        raise AttachRefused(f"The core refused `{' '.join(args[:2])}`: {why}")
    try:
        answer = json.loads(proc.stdout)
    except ValueError:
        answer = None
    if not isinstance(answer, dict):
        raise AttachRefused(f"`{' '.join(args[:2])}` did not answer with a JSON object")
    return answer


def checked_export(folder: Path, done: dict, want: dict) -> tuple[dict, Path]:
    """The receipt and cache the core wrote, checked against its answer, the request and each other (docs/06-ui.md
    section 1; store-and-results-interface.md 2.6) before anything is built. Every file here is untrusted."""
    raw = (folder / "playback.json").read_bytes()
    receipt = cache_binding.strict_loads(raw, "playback.json")
    if not isinstance(receipt, dict) or receipt.get("format") != RECEIPT_FORMAT:
        raise AttachRefused(f"playback.json is not an {RECEIPT_FORMAT} receipt")
    if cache_binding.sha256(raw) != done.get("receipt_sha256") or receipt.get("results_sha256") != done.get("results_sha256"):
        raise AttachRefused("The playback receipt is not the one the core reported")
    for key, value in want.items():
        if receipt.get(key) != value:
            raise AttachRefused(f"The playback receipt is for another {key}: {receipt.get(key)!r}")
    rows = cache_binding.rows_of(receipt.get("vertices_mm"), "the receipt")
    faces = cache_binding.faces_of(receipt.get("faces"), len(rows), "the receipt")
    if cache_binding.reference_sha256(rows, faces) != receipt.get("reference_sha256"):
        raise AttachRefused("The receipt's rest rows and faces are not the reference surface it names")
    frames = receipt.get("absolute_frames")
    if (not isinstance(frames, list) or not frames or any(type(f) is not int for f in frames)
            or frames != list(range(frames[0], frames[0] + len(frames)))):
        raise AttachRefused("The playback receipt's absolute frames are not consecutive whole numbers")
    cache = receipt.get("cache")
    if not isinstance(cache, dict) or cache.get("format") != CACHE_FORMAT or not isinstance(cache.get("path"), str):
        raise AttachRefused(f"The playback receipt names no {CACHE_FORMAT} cache")
    path = (folder / cache["path"]).resolve()
    if not path.is_relative_to(folder.resolve()):
        raise AttachRefused("The playback cache lies outside the export folder")
    data = path.read_bytes()
    if len(data) < PC2_HEAD.size or cache.get("bytes") != len(data) or cache_binding.sha256(data) != cache.get("sha256"):
        raise AttachRefused("The playback cache is not the file its receipt records")
    magic, version, points, start, rate, samples = PC2_HEAD.unpack_from(data)
    if (magic != PC2_MAGIC or version != 1 or points != len(rows) or samples != len(frames)
            or start != 0.0 or rate != 1.0 or len(data) != PC2_HEAD.size + 12 * points * samples):
        raise AttachRefused("The playback cache's header does not match its receipt (PC2 version 1, start 0.0, "
                            "rate 1.0, one point per rest row, one sample per frame)")
    if not all(map(math.isfinite, memoryview(data)[PC2_HEAD.size:].cast("f"))):
        raise AttachRefused("The playback cache holds a NaN or infinite coordinate")
    return receipt, path


def preview(context, receipt: dict, cache: Path, folder: Path):
    """An independent mesh of the receipt's rest rows (row order kept), playing the cache from local frame 0, mm -> m.
    It is marked with `folder`, the export folder this load made; any failure removes both the mesh and the object."""
    rows = cache_binding.rows_of(receipt["vertices_mm"], "the receipt")
    faces = cache_binding.faces_of(receipt["faces"], len(rows), "the receipt")
    fps, base = cache_binding.display_rate(receipt.get("fps"))
    frames = receipt["absolute_frames"]
    mesh = bpy.data.meshes.new(f"ASRP {receipt['layer']} preview")
    obj = None
    try:
        mesh.from_pydata(rows, [], faces)
        obj = bpy.data.objects.new(mesh.name, mesh)
        obj.scale = (0.001, 0.001, 0.001)
        for key in ("results_sha256", "object_id", "surface_id", "layer"):
            obj[f"asrp_{key}"] = receipt[key]
        obj["asrp_first_frame"] = frames[0]
        obj[PREVIEW_MARK] = str(folder)
        mod = obj.modifiers.new("ASRP result", "MESH_CACHE")
        mod.cache_format, mod.filepath, mod.deform_mode = "PC2", str(cache), "OVERWRITE"
        mod.time_mode, mod.play_mode, mod.frame_start, mod.frame_scale = "FRAME", "SCENE", 0.0, 1.0
        mod.forward_axis, mod.up_axis = "POS_Y", "POS_Z"
        scene = context.scene
        scene.collection.objects.link(obj)
        context.view_layer.objects.active = obj
        scene.frame_start, scene.frame_end = 0, len(frames) - 1
        scene.render.fps, scene.render.fps_base = fps, base
    except BaseException:
        if obj is not None:
            bpy.data.objects.remove(obj)
        bpy.data.meshes.remove(mesh)
        raise
    return obj


def _same_path(path) -> str | None:
    """One spelling of a folder for comparison (long names, case), or None when it is no usable path."""
    try:
        return os.path.normcase(str(Path(path).resolve()))
    except (OSError, ValueError, RuntimeError):
        return None


def _sweep() -> None:
    """Remove this Blender's temporary folders whose preview object is gone: an object marks the export folder made in
    its temporary folder, compared in one spelling. A mark that is not a string is ignored."""
    kept = {_same_path(mark) for obj in bpy.data.objects if isinstance(mark := obj.get(PREVIEW_MARK), str)}
    for stale in [f for f in FOLDERS if _same_path(f / "export") not in kept]:
        shutil.rmtree(stale, ignore_errors=True)
        FOLDERS.discard(stale)


def load_manifest(context, results: str, object_id: str, surface_id: str, layer: str, expect: str = "",
                  with_ancestors: bool = False):
    """`results inspect`, then a strict `results export-playback` pinned to the manifest just inspected, into a
    private temporary folder, then the preview."""
    inspected = core_json("results", "inspect", results, *(["--expect-sha256", expect] if expect else []))
    digest = cache_binding.sha256(cache_binding.canonical(inspected))  # the digest `--expect-sha256` checks
    _sweep()
    folder = Path(tempfile.mkdtemp(prefix="asrp_preview_")).resolve()
    FOLDERS.add(folder)
    try:
        done = core_json("results", "export-playback", results, "--object", object_id, "--surface", surface_id,
                         "--layer", layer, "--out", str(folder / "export"), "--expect-sha256", digest,
                         *(["--with-ancestors"] if with_ancestors else []))
        receipt, cache = checked_export(folder / "export", done, {"results_sha256": digest, "object_id": object_id,
                                                                  "surface_id": surface_id, "layer": layer})
        return preview(context, receipt, cache, folder / "export")  # the mark: the export folder this load made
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
    filter_glob: bpy.props.StringProperty(default="*.json", options={"HIDDEN"})
    object_id: bpy.props.StringProperty(name="Object")
    surface_id: bpy.props.StringProperty(name="Surface")
    layer: bpy.props.EnumProperty(name="Layer", items=[("physics", "Physics", ""), ("final", "Final", "")])
    expect_sha256: bpy.props.StringProperty(name="Expected manifest SHA-256")
    with_ancestors: bpy.props.BoolProperty(name="With ancestors", default=False)

    def invoke(self, context, event):  # File > Import: pick results.json, fill the rest beside the file list
        context.window_manager.fileselect_add(self)
        return {"RUNNING_MODAL"}

    def execute(self, context):
        try:
            obj = load_manifest(context, self.filepath, self.object_id, self.surface_id, self.layer,
                                self.expect_sha256, self.with_ancestors)
        except subprocess.TimeoutExpired as exc:
            self.report({"ERROR"}, f"The core did not answer within {exc.timeout:g} s")
            return {"CANCELLED"}
        except (AttachRefused, OSError, KeyError, IndexError, TypeError, ValueError, struct.error,
                subprocess.SubprocessError) as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}
        # the preview alone is selected and framed: lips a few cm across sit unseen inside Blender's 2 m start-up cube
        for other in context.view_layer.objects.selected:
            other.select_set(False)
        obj.select_set(True)
        for area in context.screen.areas if context.screen is not None else ():
            region = next((r for r in area.regions if r.type == "WINDOW"), None)
            if area.type == "VIEW_3D" and region is not None:
                with context.temp_override(area=area, region=region):
                    bpy.ops.view3d.view_selected()
        self.report({"INFO"}, f"Loaded {obj.name}: press Space in the 3D view to play")
        return {"FINISHED"}


class ASRP_OT_check_backend(bpy.types.Operator):
    """Run `asrp doctor` in the solver core and show what it finds"""

    bl_idname = "asrp.check_backend"
    bl_label = "Check backend"

    def execute(self, context):
        try:
            proc = core_process("doctor", "--json")
            checks = json.loads(proc.stdout)
            if not isinstance(checks, list) or not checks or not all(isinstance(c, dict) for c in checks):
                raise ValueError(f"expected a non-empty list of checks, got {proc.stdout[:80]!r}")
            problems = [c["name"] for c in checks if c["status"] != "ok"]
        except subprocess.TimeoutExpired as exc:
            self.report({"ERROR"}, f"`asrp doctor` did not answer within {exc.timeout:g} s")
            return {"CANCELLED"}
        except AttachRefused as exc:  # no project or no uv: the bridge's own words, not "doctor did not answer"
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}
        except (OSError, ValueError, subprocess.SubprocessError, TypeError, KeyError) as exc:
            self.report({"ERROR"}, f"`asrp doctor` did not answer with its list of checks: {exc!r}")
            return {"CANCELLED"}
        context.window_manager.asrp_status = proc.stdout
        self.report({"WARNING" if problems else "INFO"}, f"Backend checks not ok: {problems}" if problems else "Backend ready")
        return {"FINISHED"}


def menu_import(self, context):
    self.layout.operator(ASRP_OT_load_result_manifest.bl_idname, text="ASRP result manifest (results.json)")
