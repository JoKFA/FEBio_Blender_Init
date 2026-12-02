"""Compare with Ziva: the panel side of `asrp compare` (T-11). Still no computation (ADR-03).

`asrp compare <run folder> <Ziva export folder> --out <run folder>/compare` is a subprocess, started and followed like a run
(session.CompareSession). What it wrote is only shown here:
- compare_report.json: the numbers of the layer on display (last frame's mean / 95 % / max, the worst frame), read as they are;
- ziva_playback/: Ziva's lips as a playback package, loaded as a second object "Ziva lips" with the add-on's own playback loader;
- heatmap_physics.f32 / heatmap_final.f32 (format in heatmap.json): per frame and vertex, the distance in mm to Ziva's vertex.
  The current frame's block is picked and each value is mapped to a colour on a fixed scale (0 mm blue, 5 mm or more red).
The Ziva reference folder is the lab's data, outside the project: it is chosen once and kept in the add-on preferences only.
"""

import array
import json
import math
import struct
from pathlib import Path

import bpy
from bpy.app.handlers import persistent

from . import asset, loading
from .session import CompareSession

ZIVA_NAME = "Ziva lips"
ZIVA_ROLE = "ziva_lips"
ZIVA_COLOR = (0.45, 0.55, 0.78, 1.0)  # grey-blue: ours is red
HEAT_ATTR = "ASRP difference"
HEAT_MAX_MM = 5.0
SCALE_LINE = "Blue 0 mm, red 5 mm or more"
REPORT_NOTE = "Reported only. There is no pass line."
GREY = (0.5, 0.5, 0.5, 1.0)  # a frame the result does not have: no distance to show
HEAT_TOLERANCE_MM = 1e-3  # Ziva's float32 points against the float64 distances the comparison wrote
SESSION = CompareSession()
_REPORTS: dict = {}
_HEAT: dict = {}  # (file, modified) -> (values, vertex count, frames)
_NOTES: dict = {}  # scene.session_uid -> why Ziva's lips are hidden (a line of the Compare panel), "" when they are not
_AGREE: dict = {}  # (our cache, Ziva's cache, the heat file: path, size, modified) -> the answer of `ziva_problem`'s last check


def out_folder(scene) -> Path | None:
    """Where the comparison of the selected result is: the compare folder of its run."""
    run = loading.selected_run(scene)
    return run[0] / "compare" if run is not None else None


def read_report(scene) -> dict | None:
    out = out_folder(scene)
    path = out / "compare_report.json" if out is not None else None
    try:
        stamp = path.stat().st_mtime
    except (OSError, AttributeError):
        return None
    cached = _REPORTS.get(str(path))
    if cached and cached[0] == stamp:
        return cached[1]
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = None
    data = data if isinstance(data, dict) and isinstance(data.get("layers"), dict) else None
    _REPORTS[str(path)] = (stamp, data)
    return data


def layer_name(scene) -> str:
    run = loading.selected_run(scene)
    return (run[1] if run is not None else None) or "physics"


def summary_lines(scene) -> list[str]:
    """The section's numbers for the layer on display, read from compare_report.json: the last frame's mean / 95 % / max
    distance and the worst frame. [] when there is no report; one line saying so when the layer has no numbers."""
    report = read_report(scene)
    if report is None:
        return []
    layer = layer_name(scene)
    block = report["layers"].get(layer)
    word = asset.LAYER_WORDS.get(layer, layer)
    try:
        if not isinstance(block, dict) or block.get("available") is False:
            return [f"{word}: no numbers. {(block or {}).get('reason', 'The report has no such layer.')}"]
        last = int(report["frames"]["last"])
        return [f"{word}, frame {last}:", f"mean {block['mean_mm'][last]:.2f} mm, 95% {block['p95_mm'][last]:.2f} mm, "
                f"max {block['max_mm'][last]:.2f} mm",
                f"Worst frame: {block['worst']['mean_mm']['frame']} (mean {block['worst']['mean_mm']['value']:.2f} mm)"]
    except (KeyError, TypeError, ValueError, IndexError):
        return [f"{word}: the comparison report could not be read."]


def ready(scene) -> bool:
    return read_report(scene) is not None


# --- Ziva's lips ----------------------------------------------------------------------------------------------------------


def ziva_live(scene) -> bool:
    return asset.is_live(scene.asrp_ziva_object)


def remove_ziva(scene) -> None:
    obj = scene.asrp_ziva_object
    if obj is not None:
        asset.remove_objects([obj])
    scene.asrp_ziva_object = None


def stat_key(path: Path) -> tuple:
    stat = path.stat()
    return str(path), stat.st_size, stat.st_mtime_ns


def read_pc2_rows(path: Path, vertices: int, frames: int) -> array.array:
    """The float32 rows of a point cache, frames x vertices x 3, after its header was checked against what the caller expects."""
    data = path.read_bytes()
    head = struct.calcsize("<12siiffi")
    magic, version, points, _start, _rate, samples = struct.unpack("<12siiffi", data[:head])
    if magic != b"POINTCACHE2\0" or version != 1 or (points, samples) != (vertices, frames) or len(data) != head + 12 * points * samples:
        raise ValueError(f"{path.name} is not a point cache of {frames} frames of {vertices} points")
    rows = array.array("f")
    rows.frombytes(data[head:])
    return rows


def ziva_problem(scene, package: Path, layer: str) -> str:
    """"" when Ziva's lips of this layer may be shown with the selected result, else the line that says why not. The package is
    held against the comparison that made it: Ziva's points of every frame are exactly as far from the points of our checked cache
    as the comparison's heat file says (so a file of the package that was replaced since is found)."""
    from . import playback_cache, read_manifest

    word = asset.LAYER_WORDS.get(layer, layer).lower()
    try:
        manifest = read_manifest(package)
        cache_file = playback_cache(manifest, layer)
    except ValueError:
        return f"Ziva has no {word} in this export, so its lips are hidden."
    try:
        _entry().check_point_cache(package, manifest, cache_file)
    except ValueError:
        return f"Ziva's {word} file is cut off or damaged. Its lips are hidden."
    sel, data = loading.selection(scene), heat_values(scene)
    found = loading.verified_playing(scene, sel["object_id"]) if sel is not None else None
    if found is None or data is None:
        return f"The {word} of the comparison cannot be checked. Ziva's lips are hidden."
    values, vertices, frames = data
    try:
        ours, theirs = Path(bpy.path.abspath(found[1].filepath)), package / cache_file
        key = (stat_key(ours), stat_key(theirs), stat_key(out_folder(scene) / json.loads(
            (out_folder(scene) / "heatmap.json").read_text(encoding="utf-8"))["layers"][layer]["file"]))
        if key not in _AGREE:
            a, b = read_pc2_rows(ours, vertices, frames), read_pc2_rows(theirs, vertices, frames)
            _AGREE.clear()
            _AGREE[key] = all(abs(math.dist(a[3 * i:3 * i + 3], b[3 * i:3 * i + 3]) - values[i]) <= HEAT_TOLERANCE_MM
                              for i in range(vertices * frames))
        agrees = _AGREE[key]
    except (OSError, ValueError, KeyError, TypeError):
        agrees = False
    return "" if agrees else f"Ziva's {word} is not the one the comparison used. Ziva's lips are hidden. Compare again."


def overlay_notes(scene) -> list[str]:
    """The line of the Compare panel about Ziva's lips, when they are switched on and hidden for a reason."""
    note = _NOTES.get(scene.session_uid, "")
    return [note] if note and scene.asrp_show_ziva else []


def sync_ziva(context) -> None:
    """Show or hide Ziva's lips; the object follows the layer on display (playback.pc2 for physics, playback_final.pc2 for final).
    A layer Ziva's export does not have, or a package that is not the one the comparison used, hides them with a line that says
    so: another layer is never shown in its place."""
    from . import build_playback_object, playback_cache, read_manifest

    scene = context.scene
    package = out_folder(scene) / "ziva_playback" if loading.selected_run(scene) is not None else None
    want = bool(scene.asrp_show_ziva and package is not None and ready(scene) and (package / "playback.json").is_file())
    note = ""
    if want:
        note = ziva_problem(scene, package, layer_name(scene))
        want = not note
    _NOTES[scene.session_uid] = note
    if not want:
        if ziva_live(scene):
            scene.asrp_ziva_object.hide_viewport = scene.asrp_ziva_object.hide_render = True
        return
    manifest = read_manifest(package)
    obj = scene.asrp_ziva_object
    if not asset.is_live(obj):
        timeline = (scene.render.fps, scene.render.fps_base, scene.frame_start, scene.frame_end)
        selected, active = [o for o in context.view_layer.objects if o.select_get()], context.view_layer.objects.active
        obj = build_playback_object(context, manifest, package, "physics")
        obj.name = ZIVA_NAME
        obj.data.name = ZIVA_NAME
        obj[asset.ROLE_KEY] = ZIVA_ROLE
        mat = bpy.data.materials.get(ZIVA_NAME) or bpy.data.materials.new(ZIVA_NAME)
        mat.diffuse_color = ZIVA_COLOR
        for i in range(len(obj.data.materials)):
            obj.data.materials[i] = mat
        scene.render.fps, scene.render.fps_base, scene.frame_start, scene.frame_end = timeline  # the same timeline as ours
        for other in context.view_layer.objects:
            other.select_set(False)
        for other in selected:
            other.select_set(True)
        context.view_layer.objects.active = active
        scene.asrp_ziva_object = obj
    sel = loading.selection(scene)
    asset.set_cache(obj, package, manifest, playback_cache(manifest, layer_name(scene)),  # the layer on display, checked above
                    first=float(sel["first"]) if sel is not None else 0.0)  # starting where our lips start
    obj.hide_viewport = obj.hide_render = False
    install_handler()  # a frame change checks that the lips are still compared with the verified cache


def _entry():
    import sys

    return sys.modules[__package__]


# --- the difference colours -------------------------------------------------------------------------------------------------


def heat_source(scene):
    """(file, vertices, frames, size) of the layer on display's heat file as heatmap.json names it; None when the comparison has no
    such layer, or its frames are not those of the selected result. `size` is the file's size on disk, not yet checked."""
    out, sel = out_folder(scene), loading.selection(scene)
    if out is None or sel is None:
        return None
    try:
        header = json.loads((out / "heatmap.json").read_text(encoding="utf-8"))
        info = header["layers"][layer_name(scene)]
        path = out / info["file"]
        size = path.stat().st_size
        vertices, frames = int(header["vertex_count"]), int(header["frames"])
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if frames != sel["count"] or vertices < 0:
        return None  # not a comparison of this result's frames
    return path, vertices, frames, size


def heat_values(scene):
    """(values, vertices, frames) of the layer on display, from heatmap_<layer>.f32 as written (raw float32, frame-major); None when
    the comparison has no such layer, its frames and vertices are not those of the selected result, or the file is not exactly
    the size its frames need (cut off, or too long): there is then no heat map."""
    source = heat_source(scene)
    if source is None:
        return None
    path, vertices, frames, size = source
    if size != 4 * vertices * frames:
        return None
    try:
        key = (str(path), path.stat().st_mtime)
    except OSError:
        return None
    if key not in _HEAT:
        values = array.array("f")
        try:
            with open(path, "rb") as f:
                values.fromfile(f, vertices * frames)
        except (OSError, EOFError):  # the file changed between the size check and the read
            return None
        _HEAT.clear()
        _HEAT[key] = (values, vertices, frames)
    return _HEAT[key]


def heat_notes(scene) -> list[str]:
    """The line of the Compare panel when the difference colours are switched on and there is no heat map to show for a file that
    is the wrong size."""
    if not scene.asrp_show_heat or not ready(scene):
        return []
    if heat_lips(scene) is None and loading.selection(scene) is not None:
        return ["The tissue does not show the checked cache. There are no colours."]
    source = heat_source(scene)
    if source is None or source[3] == 4 * source[1] * source[2]:
        return []
    return ["The difference file is cut off or damaged. There are no colours. Compare again."]


def heat_colour(mm: float) -> tuple:
    t = min(max(mm / HEAT_MAX_MM, 0.0), 1.0)  # the fixed scale: 0 mm blue, 5 mm or more red
    return (t, 0.0, 1.0 - t, 1.0)


def heat_lips(scene):
    """The tissue the difference colours go on: the instance of the selected result's object, found by its marks, with the cache
    and the mesh of its attach still verified (never an object found by name, nor another tissue of the same size)."""
    sel = loading.selection(scene)
    found = loading.verified_playing(scene, sel["object_id"], fast=True) if sel is not None else None
    return found[0] if found is not None else None


def vertices_differ(obj, data) -> bool:
    return data[1] != len(obj.data.vertices)


def update_heat(scene) -> None:
    """Colour the selected result's tissue by the difference of the current frame. A frame the result does not have gets no
    distance (grey): the last frame is not borrowed; a target that is no longer the checked mesh is not coloured at all."""
    obj, data = heat_lips(scene), heat_values(scene)
    if obj is None or data is None:
        drop_colours(scene)  # the colours of an earlier, verified moment are not left on a mesh that does not show the cache
        return
    if vertices_differ(obj, data):
        return
    if HEAT_ATTR not in obj.data.color_attributes:
        asset.new_colour_attribute(obj.data, HEAT_ATTR)  # the colours were taken off while the cache was not shown: back again
    values, vertices, frames = data
    if vertices != len(obj.data.vertices):
        return
    sel = loading.selection(scene)
    j = scene.frame_current - sel["first"]  # the row of the comparison for this absolute frame
    if 0 <= j < frames:
        colours = []
        for mm in values[j * vertices:(j + 1) * vertices]:
            colours.extend(heat_colour(mm))
    else:
        colours = list(GREY) * vertices
    obj.data.color_attributes[HEAT_ATTR].data.foreach_set("color", colours)
    obj.data.update()


def drop_colours(scene) -> None:
    for item in scene.asrp_asset_objects:
        if asset.is_live(item.obj):
            asset.drop_colour_attribute(item.obj.data, HEAT_ATTR)


def watch_ziva(scene) -> None:
    """Ziva's lips are shown only while the mesh they are compared with really shows the verified cache: when it stops, they are
    hidden with the line that says why (the same check `sync_ziva` makes)."""
    if not (scene.asrp_show_ziva and ziva_live(scene)) or scene.asrp_ziva_object.hide_viewport:
        return
    sel = loading.selection(scene)
    if sel is None or loading.verified_playing(scene, sel["object_id"], fast=True) is None:
        scene.asrp_ziva_object.hide_viewport = scene.asrp_ziva_object.hide_render = True
        _NOTES[scene.session_uid] = "The cache is not shown by the tissue any more. Ziva's lips are hidden."


@persistent
def heat_handler(scene, depsgraph=None) -> None:
    if scene.asrp_show_heat:
        update_heat(scene)
    watch_ziva(scene)


def install_handler() -> None:
    if heat_handler not in bpy.app.handlers.frame_change_post:
        bpy.app.handlers.frame_change_post.append(heat_handler)


def remove_handler() -> None:
    if heat_handler in bpy.app.handlers.frame_change_post:
        bpy.app.handlers.frame_change_post.remove(heat_handler)


def disable_heat(context) -> None:
    """Put the display back exactly as it was: the colour attribute removed, the active one and the views restored."""
    scene = context.scene
    if not (scene.asrp_show_ziva and ziva_live(scene)):
        remove_handler()  # the same handler watches Ziva's lips
    drop_colours(scene)
    asset.restore_views(context)


def enable_heat(context) -> bool:
    scene = context.scene
    obj = heat_lips(scene)
    if obj is None or heat_values(scene) is None:
        return False
    if HEAT_ATTR not in obj.data.color_attributes:
        asset.new_colour_attribute(obj.data, HEAT_ATTR)
    asset.show_vertex_colours(context)
    install_handler()
    update_heat(scene)
    return True


def sync_heat(context) -> None:
    scene = context.scene
    if scene.asrp_show_heat and ready(scene):
        if not enable_heat(context):
            disable_heat(context)
    else:
        disable_heat(context)


def sync(context) -> None:
    """After a result, a layer switch or a file load: Ziva's lips and the difference colours match the checkboxes and the files."""
    sync_ziva(context)
    sync_heat(context)


def drop(scene) -> None:
    """The result the comparison belongs to is going away: no colours, no Ziva object (the checkboxes stay as they are)."""
    remove_ziva(scene)
    if scene.asrp_show_heat:
        disable_heat(bpy.context)  # after Ziva's object is gone: the handler then has nothing left to watch
    elif not ziva_live(scene):
        remove_handler()
    _REPORTS.clear()


def unregister_handlers() -> None:
    remove_handler()
