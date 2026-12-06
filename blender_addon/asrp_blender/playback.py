import json
import struct
import subprocess
import sys
from pathlib import Path

import bpy

from . import asset, loading
from .scene_operators import asset_open

# The package exposes the playback builder for the panel's rollback check.
_package = sys.modules[__package__]


PLAYBACK_FORMAT = "asrp-playback/1"


MM_TO_BLENDER = 0.001  # bundles are in mm; Blender's default unit is 1 m


DOMAIN_COLORS = {"tissue": (0.8, 0.25, 0.2, 1.0), "jaw": (0.9, 0.88, 0.8, 1.0)}


VERSION_WORDS = {"physics": "physics only", "final": "final shape"}  # in the stored entry label


VERSION_BUTTONS = {"physics": "Physics only", "final": "Final shape"}  # on the version rows of the Results panel


def playback_cache(manifest: dict, version: str = "physics") -> str:
    """The point cache file of a version. A bundle with a landmark layer lists "physics" and "final" under
    "versions"; one without has only its "cache" (the physics version)."""
    versions = manifest.get("versions")
    if versions is None:
        if version != "physics":
            raise ValueError(f"This result has only the physics version, not {version!r} (no landmark layer in the run)")
        return manifest["cache"]
    if version not in versions:
        raise ValueError(f"This result has the versions {sorted(versions)}, not {version!r}")
    return versions[version]


def build_playback_object(context, manifest: dict, folder: Path, version: str = "physics"):
    cache_file = playback_cache(manifest, version)
    label = f" ({version})" if manifest.get("versions") else ""
    mesh = bpy.data.meshes.new(f"ASRP {Path(manifest['source']['feb']).stem}{label}")
    # from_pydata keeps vertex order, which the point cache relies on.
    mesh.from_pydata(manifest["vertices"], [], manifest["faces"])
    for name in manifest["materials"]:
        mat = bpy.data.materials.get(f"ASRP {name}") or bpy.data.materials.new(f"ASRP {name}")
        mat.diffuse_color = _package.DOMAIN_COLORS.get(name, (0.6, 0.6, 0.6, 1.0))
        mesh.materials.append(mat)
    mesh.polygons.foreach_set("material_index", manifest["face_materials"])
    mesh.update()

    obj = bpy.data.objects.new(mesh.name, mesh)
    context.collection.objects.link(obj)
    obj.scale = (MM_TO_BLENDER,) * 3  # mesh and cache stay in mm; only display is scaled

    try:
        asset.set_cache(obj, folder, manifest, cache_file)  # the one place a point cache is checked and attached
    except Exception:
        bpy.data.objects.remove(obj, do_unlink=True)
        bpy.data.meshes.remove(mesh)
        raise

    scene = context.scene
    scene.render.fps = int(manifest["fps"])
    scene.render.fps_base = 1.0
    scene.frame_start = 0
    scene.frame_end = manifest["frame_count"] - 1

    for other in context.selected_objects:
        other.select_set(False)
    obj.select_set(True)
    context.view_layer.objects.active = obj
    return obj


def read_manifest(folder: Path) -> dict:
    path = Path(folder) / "playback.json"
    if not path.is_file():
        raise ValueError(f"No playback.json in {folder}")
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
    except ValueError as exc:  # broken JSON, or bytes that are not UTF-8
        raise ValueError(f"playback.json in {folder} is damaged and cannot be read ({exc}). "
                         "Run the scene again to write the result anew") from None
    if not isinstance(manifest, dict):
        raise ValueError(f"playback.json in {folder} is damaged: it is not a JSON object")
    if manifest.get("format") != PLAYBACK_FORMAT:
        raise ValueError(f"Unsupported bundle format {manifest.get('format')!r}")
    missing = [key for key in ("source", "vertices", "faces", "materials", "face_materials", "fps", "frame_count")
               if key not in manifest]
    if "cache" not in manifest and "versions" not in manifest:
        missing.append("cache (or versions)")
    if missing:
        raise ValueError(f"playback.json in {folder} is damaged: it has no {', '.join(missing)}. "
                         "Run the scene again to write the result anew")

    def whole(x):
        return isinstance(x, int) and not isinstance(x, bool)

    wrong = [key for key, ok in (
        ("source", isinstance(manifest["source"], dict) and isinstance(manifest["source"].get("feb"), str)),
        ("vertices", isinstance(manifest["vertices"], list)), ("faces", isinstance(manifest["faces"], list)),
        ("materials", isinstance(manifest["materials"], list)),
        ("face_materials", isinstance(manifest["face_materials"], list)),
        ("fps", isinstance(manifest["fps"], (int, float)) and not isinstance(manifest["fps"], bool)
         and 0 < manifest["fps"] < float("inf")),
        ("frame_count", whole(manifest["frame_count"]) and manifest["frame_count"] >= 0),  # 0 is for the cache check to name
        ("cache", manifest.get("cache") is None or isinstance(manifest["cache"], str)),
        ("versions", manifest.get("versions") is None or (isinstance(manifest["versions"], dict) and all(
            isinstance(v, str) for v in manifest["versions"].values()))),
    ) if not ok]
    if manifest.get("versions") is None and not isinstance(manifest.get("cache"), str) and "cache" not in wrong:
        wrong.append("cache")  # neither a cache nor versions to play
    if wrong:
        raise ValueError(f"playback.json in {folder} is damaged: the value of {', '.join(wrong)} is of the wrong kind "
                         "or out of range. Run the scene again to write the result anew")
    return manifest


def check_point_cache(folder: Path, manifest: dict, cache_file: str) -> None:
    """Refuse a point cache that is cut off or does not belong to its manifest, before anything is built from it.
    Blender's Mesh Cache modifier plays a short file without a word, so the header (PC2: 12-byte magic, version, points,
    start, rate, samples) is read here and the file's length must be exactly header + samples * points * 12 bytes, with the
    manifest's number of vertices and frames. Pure Python: Blender's own numpy is not assumed."""
    path = Path(folder) / cache_file
    try:
        size = path.stat().st_size
        with path.open("rb") as handle:
            head = handle.read(struct.calcsize("<12siiffi"))
    except OSError as exc:
        raise ValueError(f"The point cache {cache_file} of {folder} cannot be read: {exc}") from None
    if len(head) < struct.calcsize("<12siiffi"):
        raise ValueError(f"The point cache {cache_file} is cut off: it is shorter than its header")
    magic, version, points, _start, _rate, samples = struct.unpack("<12siiffi", head)
    if magic != b"POINTCACHE2\0" or version != 1:
        raise ValueError(f"The point cache {cache_file} is not a version 1 PC2 file")
    if points <= 0 or samples <= 0:
        raise ValueError(f"The point cache {cache_file} is empty or damaged: its header says {samples} frames of "
                         f"{points} points")
    expected = len(head) + samples * points * 12
    if size != expected:
        raise ValueError(f"The point cache {cache_file} is cut off or damaged: its header says {samples} frames of "
                         f"{points} points ({expected} bytes) but the file has {size} bytes")
    if points != len(manifest["vertices"]) or samples != int(manifest["frame_count"]):
        raise ValueError(f"The point cache {cache_file} holds {samples} frames of {points} points; playback.json "
                         f"says {manifest['frame_count']} frames of {len(manifest['vertices'])} vertices")


def result_groups(scene) -> list[list[int]]:
    """Entry indexes grouped by run folder, the groups in the order their runs were loaded."""
    groups: dict = {}
    for i, entry in enumerate(scene.asrp_results):
        groups.setdefault(entry.run_dir, []).append(i)
    return list(groups.values())


def hide_object(obj, hidden: bool) -> None:
    """Hidden = disabled in viewports and in render. Shown also undoes a hide in the view layer (the eye icon), so
    that "shown" in the panel is true on screen."""
    obj.hide_viewport = hidden
    obj.hide_render = hidden
    try:
        if hidden:
            obj.select_set(False)
        else:
            obj.hide_set(False)
    except RuntimeError:
        pass  # not in this view layer


def is_live(obj) -> bool:
    """The entry's object exists and is in a collection. The viewport's X (object.delete) only unlinks an object that
    the list still points at, so it stays in bpy.data with no collection: that counts as deleted."""
    return obj is not None and len(obj.users_collection) > 0


def shown_entry(scene):
    """The entry whose object is on screen, or None (nothing shown, or its object was deleted)."""
    results = scene.asrp_results
    return results[scene.asrp_shown] if 0 <= scene.asrp_shown < len(results) and is_live(results[scene.asrp_shown].obj) else None


def current_run(scene):
    """(run name, run folder, layer on screen or None) of the result the panels talk about: the one shown from the
    results list, else the one on the asset. None when there is neither."""
    entry = shown_entry(scene)
    if entry is not None:
        return entry.run_name, entry.run_dir, None
    run = loading.selected_run(scene)
    if run is not None and asset_open(scene):
        return run[0].name, str(run[0]), run[1]
    return None


def show_entry(scene, index: int) -> None:
    """Exactly one loaded result is visible (viewport and render): the entry `index`, or none for -1."""
    results = scene.asrp_results
    if not (0 <= index < len(results)) or not is_live(results[index].obj):
        index = -1
    for i, entry in enumerate(results):
        if is_live(entry.obj):
            hide_object(entry.obj, i != index)
    scene.asrp_shown = index
    if index >= 0:
        scene.render.fps = results[index].fps
        scene.render.fps_base = 1.0
        scene.frame_start = 0
        scene.frame_end = results[index].frames - 1
        try:
            obj = results[index].obj
            obj.select_set(True)
            bpy.context.view_layer.objects.active = obj
        except (RuntimeError, ReferenceError):
            pass


def add_run_folder(context, folder, show: bool = True, versions=None) -> list[int]:
    """Load a run folder: one entry per version (physics, and final when the run has a landmark layer; `versions`
    picks some). The final version is shown if there is one, else the physics. Raises ValueError if it cannot be loaded;
    then nothing this call added is left behind."""
    folder = Path(folder)
    manifest = read_manifest(folder)
    scene = context.scene
    key = str(folder.resolve())
    if versions is None:
        versions = ["physics"] + (["final"] if "final" in (manifest.get("versions") or {}) else [])
    loaded = [v for v in versions if any(e.run_dir == key and e.version == v and is_live(e.obj) for e in scene.asrp_results)]
    versions = [v for v in versions if v not in loaded]  # what is already in the list stays; only the rest is added
    if not versions:
        raise ValueError(f"{folder.name} is already in the list")
    first = len(scene.asrp_results)
    names_before = {o.name for o in bpy.data.objects}
    timeline = (scene.render.fps, scene.render.fps_base, scene.frame_start, scene.frame_end)
    try:
        for version in versions:
            obj = _package.build_playback_object(context, manifest, folder, version)
            obj.name = f"ASRP {folder.name} {version}"
            entry = scene.asrp_results.add()
            entry.label = f"{folder.name} - {_package.VERSION_WORDS[version]}"
            entry.run_name, entry.run_dir, entry.version, entry.obj = folder.name, key, version, obj
            entry.frames, entry.fps = int(manifest["frame_count"]), int(manifest["fps"])
    except Exception:
        scene.render.fps, scene.render.fps_base, scene.frame_start, scene.frame_end = timeline  # the load changed them
        for index in reversed(range(first, len(scene.asrp_results))):  # roll back the entries (and objects) added so far
            remove_entry(scene, index)
        for obj in [o for o in bpy.data.objects if o.name not in names_before]:  # an object built but not yet listed
            mesh = obj.data
            bpy.data.objects.remove(obj, do_unlink=True)
            if mesh is not None and mesh.users == 0:
                bpy.data.meshes.remove(mesh)
        raise
    added = list(range(first, len(scene.asrp_results)))
    show_entry(scene, added[-1] if show else scene.asrp_shown)
    return added


def remove_entry(scene, index: int) -> None:
    entry = scene.asrp_results[index]
    obj = entry.obj
    if obj is not None:
        mesh = obj.data
        bpy.data.objects.remove(obj, do_unlink=True)
        if mesh is not None and mesh.users == 0:
            bpy.data.meshes.remove(mesh)
    shown = scene.asrp_shown
    scene.asrp_results.remove(index)
    scene.asrp_shown = -1 if shown == index else shown - 1 if shown > index else shown


class ASRP_OT_load_playback(bpy.types.Operator):
    bl_idname = "asrp.load_playback"
    bl_label = "Load result"
    bl_description = "Load a solved run (playback.json + playback.pc2) and play it on the timeline"
    bl_options = {"REGISTER", "UNDO"}

    directory: bpy.props.StringProperty(subtype="DIR_PATH")
    version: bpy.props.StringProperty(default="physics")  # "physics" or, when the run has a landmark layer, "final"

    def invoke(self, context, event):
        context.window_manager.fileselect_add(self)
        return {"RUNNING_MODAL"}

    def execute(self, context):
        # Through the attach check (spec section 6), like every other way a cache gets onto a mesh: a run goes onto the bound
        # instance of its object in the open scene, an old package onto its own preview mesh (loading.py).
        try:
            plan = loading.load_results(context, bpy.path.abspath(self.directory), self.version)
        except (ValueError, KeyError, OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}
        self.report({"INFO"}, f"Loaded the {plan.want['layer']} layer of {plan.want['object_id']}: "
                              f"{len(plan.want['frames'])} frames at {plan.want['fps']:g} fps")
        return {"FINISHED"}


class ASRP_OT_set_layer(bpy.types.Operator):
    bl_idname = "asrp.set_layer"
    bl_label = "Layer"
    bl_description = "Show this layer of the last run on the lips (the bones do not change)"

    layer: bpy.props.StringProperty()

    def execute(self, context):
        scene = context.scene
        if loading.selection(scene) is None and not scene.asrp_asset_run:
            self.report({"ERROR"}, "There is no result on the asset yet")
            return {"CANCELLED"}
        try:  # the same attach check as every other entry; the old layer stays when it refuses
            if loading.selection(scene) is not None:
                loading.switch_layer(context, self.layer)
            else:
                asset.show_layer(scene, Path(scene.asrp_asset_run), self.layer)
        except (ValueError, KeyError, OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}
        return {"FINISHED"}


class ASRP_OT_load_run_folder(bpy.types.Operator):
    bl_idname = "asrp.load_run_folder"
    bl_label = "Load run folder"
    bl_description = ("Play an earlier run on the open scene: its final shape when it has one, else its physics. "
                      "The cache and the mesh are checked first; when a check fails nothing changes")

    directory: bpy.props.StringProperty(subtype="DIR_PATH")

    def invoke(self, context, event):
        context.window_manager.fileselect_add(self)
        return {"RUNNING_MODAL"}

    def execute(self, context):
        try:
            plan = loading.load_results(context, bpy.path.abspath(self.directory))
        except (ValueError, KeyError, OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}
        self.report({"INFO"}, f"Loaded the {plan.want['layer']} layer of {plan.want['object_id']}")
        return {"FINISHED"}


class ASRP_OT_show_result(bpy.types.Operator):
    bl_idname = "asrp.show_result"
    bl_label = "Show"
    bl_description = "Show this result and hide the others"

    index: bpy.props.IntProperty()

    def execute(self, context):
        results = context.scene.asrp_results
        if not (0 <= self.index < len(results)) or not is_live(results[self.index].obj):
            self.report({"ERROR"}, "This result's object was deleted. Remove it from the list.")
            return {"CANCELLED"}
        show_entry(context.scene, self.index)
        return {"FINISHED"}


class ASRP_OT_remove_result(bpy.types.Operator):
    bl_idname = "asrp.remove_result"
    bl_label = "Remove"
    bl_description = "Remove this result from the list and delete its object"

    index: bpy.props.IntProperty()

    def execute(self, context):
        if not (0 <= self.index < len(context.scene.asrp_results)):
            return {"CANCELLED"}
        remove_entry(context.scene, self.index)
        return {"FINISHED"}
