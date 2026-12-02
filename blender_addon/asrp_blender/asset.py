"""The three-step flow of the panel: Open asset, pick a motion, Run, and the result plays on the same five objects.

Still no computation (ADR-03): the asset is made by `asrp import-asset`, the list of motions by `asrp list-motions`,
the result by `asrp run`. This module never opens a scene file: it asks the core for the scene view and the results manifest
and puts what comes back on Blender objects:
- Open asset: builds one mesh object per surface of the scene view (the soft tissue and the bones; mm, Z up: the same numbers
  the solver reads), keyed by object id;
- a finished run: the lips object gets a Mesh Cache modifier on the exported cache of the layer asked for, each bone object
  keys from the results' rigid tracks; the timeline gets the result's frames and fps. Both go through `cache_binding.attach`.
Objects keep their identity: a second run replaces the modifier and the keyframes, never the objects.
"""

import json
import os
import subprocess
from datetime import datetime
from pathlib import Path

import bpy
from mathutils import Matrix, Vector

from . import edit_fields, previews, scene_view
from .session import NO_PROJECT, core_command, core_project

MM_TO_BLENDER = 0.001  # the meshes stay in mm; only the objects' scale shows them in metres
ASSET_PREFIX = "ASRP "
LANDMARKS_NAME = "ASRP landmarks"  # the sixth object of Open asset: not one of the five (asrp_asset_objects does not list it)
LANDMARK_RADIUS_MM = 0.8  # each landmark is a small octahedron of this radius (1.6 mm across) around its rest position
HIGHLIGHT_ATTR = "ASRP highlight"  # the colour attribute an attachment row puts on the lips
HIGHLIGHT_ON = (1.0, 0.85, 0.0, 1.0)
HIGHLIGHT_OFF = (0.55, 0.55, 0.55, 1.0)
ROLE_KEY = "asrp_role"  # custom property on each of the five objects
LAYER_WORDS = {"physics": "Physics only", "final": "Final shape"}
TET_FILES = {"coarse": "lips_lattice.json", "fine": "lips.json"}  # data/tetmesh/ of the project
TET_CHOICES = (("coarse", "Coarse lattice (Ziva's tet size)", "Imports with the regular lattice and Ziva's soft attachments"),
               ("fine", "Fine (lips move separately)", "Imports with the fine tet mesh and our attachments"))
TET_LINES = {"coarse": "Moves the lips as one body, like Ziva.",
             "fine": "Upper and lower lip move separately."}  # how long a run takes is shown after it, measured (Checks)
TISSUE_SETTINGS = "lab"  # Open asset imports with Ziva's measured material values (the T-34 report used them)
IMPORT_TIMEOUT_S = 900  # a generous limit: the import reads the lab export. The core runs with `uv run --no-sync`, so the Python environment is not built here: `uv sync` in the project folder comes first
# After Open asset every 3D view looks at the asset straight from the front (a mouth is judged from the front; the asset's
# face looks along +Y), from this many times the asset's radius: the head then fills most of the view.
VIEW_FROM = (0.0, 1.0, 0.0)
VIEW_DISTANCE_OVER_RADIUS = 2.6


def export_folder() -> Path:
    """The lab export the asset is imported from: $ASRP_EXPORT, else data/lab_export of the project."""
    override = os.environ.get("ASRP_EXPORT")
    if override:
        return Path(override)
    project = core_project()
    if project is None:
        raise ValueError(NO_PROJECT)
    return project / "data" / "lab_export"


_TET_COUNTS: dict = {}  # (path, modified) -> number of tets: the fine mesh is a 1 MB file, read once


def tet_file(choice: str) -> Path:
    project = core_project()
    if project is None:
        raise ValueError(NO_PROJECT)
    return project / "data" / "tetmesh" / TET_FILES[choice]


def tet_count(choice: str):
    """The number of tets of the mesh a choice imports with, read from the tet mesh file (None when it cannot be read)."""
    try:
        path = tet_file(choice)
        key = (str(path), path.stat().st_mtime)
    except (ValueError, OSError):
        return None
    if key not in _TET_COUNTS:
        _TET_COUNTS[key] = read_tet_summary(path)[0]
    return _TET_COUNTS[key]


def tet_line(choice: str) -> str:
    n = tet_count(choice)
    return (f"{n:,} tets. " if n is not None else "") + TET_LINES[choice]  # no count until it is known


def import_arguments(choice: str) -> list[str]:
    """The options `asrp import-asset` gets for a tet mesh choice (paths from the project folder)."""
    if choice == "fine":
        return ["--tissue-settings", TISSUE_SETTINGS, "--attachments", "ours"]
    path = tet_file("coarse")
    if not path.is_file():
        raise ValueError(f"The coarse lattice tet mesh {path} is missing. Choose Fine, or update the project folder.")
    return ["--tetmesh", str(path), "--tissue-settings", TISSUE_SETTINGS, "--attachments", "ziva-soft"]


def runs_folder() -> Path:
    """Where run folders go: $ASRP_RUNS_DIR, else the runs folder of the project."""
    override = os.environ.get("ASRP_RUNS_DIR")
    if override:
        return Path(override)
    project = core_project()
    if project is None:
        raise ValueError(NO_PROJECT)
    return project / "runs"


def scenes_folder() -> Path:
    return runs_folder() / "_asset"


def run_core_quiet(*args: str, timeout: float = 120) -> subprocess.CompletedProcess:
    env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
    return scene_view.run_tree(core_command(*args), timeout, env)  # a timeout stops the whole tree, not only `uv`


def last_error(proc: subprocess.CompletedProcess) -> str:
    """The text a failed command printed for the researcher: its ERROR lines, else the last line it printed."""
    lines = [x.strip() for x in (proc.stdout + "\n" + proc.stderr).splitlines() if x.strip()]
    errors = [x[len("ERROR"):].strip() for x in lines if x.startswith("ERROR")]
    return " ".join(errors) if errors else (lines[-1] if lines else f"the command ended with exit code {proc.returncode} and printed nothing")


# --- the motion list ----------------------------------------------------------------------------------------------------


def read_motions(export: Path) -> list[dict]:
    """The motions of an export folder, from `asrp list-motions` (one JSON object per line). Raises ValueError."""
    proc = run_core_quiet("list-motions", str(export))
    if proc.returncode != 0:
        raise ValueError(f"The list of motions could not be read: {last_error(proc)}")
    out = []
    for line in proc.stdout.splitlines():
        line = line.strip()
        if line.startswith("{"):
            out.append(json.loads(line))
    if not out:
        raise ValueError(f"No motion files were found in {export / 'trajectories'}")
    return out


def fill_motions(scene, motions: list[dict]) -> None:
    scene.asrp_motions.clear()
    for m in motions:
        item = scene.asrp_motions.add()
        item.file = m["file"]
        item.title = str(m.get("title") or m["file"])
        item.error = str(m.get("error") or "")
        item.frames = int(m.get("frames") or 0)
        item.fps = float(m.get("fps") or 0.0)
        item.source_tag = str(m.get("source_tag") or "")
        item.has_landmarks = bool(m.get("landmarks"))
    usable = [i for i, m in enumerate(scene.asrp_motions) if not m.error]
    lab = [i for i in usable if scene.asrp_motions[i].source_tag == "lab_setting"]  # the lab's own motion first, else the first usable
    scene.asrp_motion_index = (lab or usable or [-1])[0]


SOURCE_WORDS = {"lab_setting": "lab motion", "ours": "test motion", "ziva_default": "Ziva default", "unstated": "source not stated"}


def motion_label(item) -> str:
    """The first line of a motion in the list: its title (the file name when the file has none)."""
    return f"{item.file} (cannot be used)" if item.error else item.title or item.file


def motion_details(item) -> str:
    """The second, smaller line: "47 frames, 30 fps, lab motion"."""
    return f"{item.frames} frames, {item.fps:g} fps, {SOURCE_WORDS.get(item.source_tag, item.source_tag)}"


def picked_motion(scene):
    index = scene.asrp_motion_index
    return scene.asrp_motions[index] if 0 <= index < len(scene.asrp_motions) else None


# --- the five objects ----------------------------------------------------------------------------------------------------


def relative_to_project(folder) -> str:
    """A folder as a path relative to the project folder, with forward slashes ("runs/_asset/<stamp>"); the whole path when
    the folder is not inside the project."""
    folder = Path(folder)
    project = core_project()
    try:
        return folder.resolve().relative_to(project.resolve()).as_posix() if project is not None else folder.as_posix()
    except ValueError:
        return folder.as_posix()


def report_lines(report_path: Path) -> list[str]:
    """What the import wrote about itself (import_report.json), as short lines for the panel."""
    try:
        r = json.loads(Path(report_path).read_text(encoding="utf-8"))
        meshes = r["meshes"]
        lips = next((m for m in meshes if m.get("role") == "soft tissue"), None)
        problems = r["check"]
        out = [f"Imported: {len(meshes)} meshes, {int(r['landmarks'])} landmarks"]
        if lips is not None:
            out.append(f"{str(lips['name']).capitalize()}: {int(lips['vertices'])} vertices")
        out.append(f"Problems found: {len(problems['errors'])} errors, {len(problems['warnings'])} warnings")
        return out
    except (OSError, ValueError, KeyError, TypeError, StopIteration):
        return ["The import report could not be read"]


def read_tet_summary(path: Path) -> tuple:
    """(number of tets, kind) of a tet mesh file; the kind is its "kind" field, "fine" when it has none."""
    try:
        tet = json.loads(Path(path).read_text(encoding="utf-8"))
        kind = tet.get("kind")
        return len(tet["tets"]), kind if isinstance(kind, str) and kind else "fine"
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None, "unreadable"


def create_landmarks(context, points: list):
    """One small octahedron per lip landmark, centred on its rest position (mm, from the scene view: nothing is computed here),
    in one object with the same scale as the five. None when the scene has no landmarks."""
    if not points:
        return None
    r = LANDMARK_RADIUS_MM
    corners = ((r, 0, 0), (-r, 0, 0), (0, r, 0), (0, -r, 0), (0, 0, r), (0, 0, -r))
    faces = ((0, 2, 4), (2, 1, 4), (1, 3, 4), (3, 0, 4), (2, 0, 5), (1, 2, 5), (3, 1, 5), (0, 3, 5))
    vertices, polygons = [], []
    for x, y, z in points:
        base = len(vertices)
        vertices += [(x + cx, y + cy, z + cz) for cx, cy, cz in corners]
        polygons += [tuple(base + i for i in f) for f in faces]
    mesh = bpy.data.meshes.new(LANDMARKS_NAME)
    mesh.from_pydata(vertices, [], polygons)
    mat = bpy.data.materials.get(LANDMARKS_NAME) or bpy.data.materials.new(LANDMARKS_NAME)
    mat.diffuse_color = (1.0, 0.9, 0.1, 1.0)
    mesh.materials.append(mat)
    mesh.update()
    obj = bpy.data.objects.new(LANDMARKS_NAME, mesh)
    obj[ROLE_KEY] = "landmarks"
    context.collection.objects.link(obj)
    obj.scale = (MM_TO_BLENDER,) * 3
    obj.hide_select = True  # a click in the viewport picks the lips, not a dot
    return obj


def sync_landmarks(scene) -> None:
    """The dots show the rest positions: visible when "Show landmarks" is on and no result is on the asset."""
    obj = scene.asrp_asset_landmarks
    if not is_live(obj):
        return
    hidden = (not scene.asrp_show_landmarks) or bool(scene.asrp_asset_run) or bool(scene.asrp_attached)
    obj.hide_viewport = obj.hide_render = hidden


def remove_landmarks(scene) -> None:
    obj = scene.asrp_asset_landmarks
    if obj is not None:
        remove_objects([obj])
    scene.asrp_asset_landmarks = None


def files_problem(scene) -> str | None:
    """A plain sentence when the scene folder or the run folder this .blend points to is gone, else None."""
    from . import loading

    sc, run = scene.asrp_asset_scene, loading.selected_run(scene)
    if sc and not Path(sc).is_file():
        return f"The scene files of this asset are gone ({Path(sc).parent}). Press Open asset again."
    if run is not None and not run[0].is_dir():
        return f"The files of the last result are gone ({run[0]}). Run the motion again, or press Open asset again."
    return None


# --- the highlight of the Physics setup section -----------------------------------------------------------------------------

_SAVED_SHADING: dict = {}  # (window index, area index) -> (shading type, colour type) before the highlight
_SAVED_ACTIVE: dict = {}  # mesh name -> the colour attribute that was active before the highlight (or None)


def view3d_spaces(context):
    for wi, window in enumerate(windows(context)):
        for ai, area in enumerate(window.screen.areas):
            if area.type == "VIEW_3D":
                yield (wi, ai), area.spaces[0]


def select_part(context, obj) -> None:
    """Select this object and make it active (and nothing else)."""
    for other in context.view_layer.objects:
        if other.select_get():
            other.select_set(False)
    obj.select_set(True)
    context.view_layer.objects.active = obj


def show_vertex_colours(context) -> None:
    """Every 3D view shows vertex colours (solid, colour type "vertex"); what each showed before is kept for restore_views."""
    for key, space in view3d_spaces(context):
        before = (space.shading.type, space.shading.color_type)
        if before[1] == "VERTEX":  # a .blend saved with the colours on: what the view showed before them is material colours
            before = (before[0], "MATERIAL")
        _SAVED_SHADING.setdefault(key, before)
        space.shading.type, space.shading.color_type = "SOLID", "VERTEX"


def restore_views(context) -> None:
    if not _SAVED_SHADING:
        return  # nothing was changed by us: leave the views alone
    for key, space in view3d_spaces(context):
        saved = _SAVED_SHADING.get(key)
        space.shading.type, space.shading.color_type = saved if saved else (space.shading.type, "MATERIAL")
    _SAVED_SHADING.clear()


def new_colour_attribute(mesh, name: str):
    """A point colour attribute that is the active one; what was active before is kept for drop_colour_attribute."""
    active = mesh.color_attributes.active_color
    _SAVED_ACTIVE.setdefault(mesh.name, active.name if active is not None else None)
    attr = mesh.color_attributes.new(name, "FLOAT_COLOR", "POINT")
    mesh.color_attributes.active_color = attr
    return attr


def drop_colour_attribute(mesh, name: str) -> None:
    if name in mesh.color_attributes:
        mesh.color_attributes.remove(mesh.color_attributes[name])
        prev = _SAVED_ACTIVE.pop(mesh.name, None)
        if prev and prev in mesh.color_attributes:
            mesh.color_attributes.active_color = mesh.color_attributes[prev]


HIGHLIGHT_NAME = "ASRP highlight points"
HIGHLIGHT_ROLE = "highlight_points"
HIGHLIGHT_SOURCE_KEY = "asrp_highlight_source"  # custom property of the highlight object: the id of the object it was made on
HIGHLIGHT_RADIUS_MM = 0.9
CACHE_PROPS = ("cache_format", "filepath", "deform_mode", "time_mode", "play_mode", "frame_start", "frame_scale", "forward_axis", "up_axis")


def highlight_tree(material):
    """A small geometry nodes group: the mesh's vertices that are marked in the boolean attribute become points (shown in front)."""
    tree = bpy.data.node_groups.new(HIGHLIGHT_NAME, "GeometryNodeTree")
    tree.interface.new_socket("Geometry", in_out="INPUT", socket_type="NodeSocketGeometry")
    tree.interface.new_socket("Geometry", in_out="OUTPUT", socket_type="NodeSocketGeometry")
    nodes, links = tree.nodes, tree.links
    n_in, n_out = nodes.new("NodeGroupInput"), nodes.new("NodeGroupOutput")
    named = nodes.new("GeometryNodeInputNamedAttribute")
    named.data_type = "BOOLEAN"
    named.inputs["Name"].default_value = HIGHLIGHT_ATTR
    points = nodes.new("GeometryNodeMeshToPoints")
    points.mode = "VERTICES"
    points.inputs["Radius"].default_value = HIGHLIGHT_RADIUS_MM
    paint = nodes.new("GeometryNodeSetMaterial")
    paint.inputs["Material"].default_value = material
    links.new(n_in.outputs["Geometry"], points.inputs["Mesh"])
    links.new(named.outputs["Attribute"], points.inputs["Selection"])
    links.new(points.outputs["Points"], paint.inputs["Geometry"])
    links.new(paint.outputs["Geometry"], n_out.inputs["Geometry"])
    return tree


def follow_lips(scene) -> None:
    """The highlight points use the same point cache as the surface they were made on, so they sit on the same vertices while a
    result plays. That surface is the one object of this Scene marked with the object id the highlight remembers (not an object
    found by its name, its place in a list or its number of vertices); with none or two such objects the points stay at rest.
    Only a cache that went through the attach check is followed (spec section 6 step 4): `loading.verified_playing` proves, each
    time, that the source plays the file of its attach and that the mesh under it is the one that was checked. Whatever cannot be
    proven, for whatever reason, leaves the points at rest."""
    from . import loading

    hobj = scene.asrp_highlight_object
    if not is_live(hobj):
        return
    for mod in [m for m in hobj.modifiers if m.type == "MESH_CACHE"]:
        hobj.modifiers.remove(mod)
    try:
        found = loading.verified_playing(scene, hobj.get(HIGHLIGHT_SOURCE_KEY) or "")
        cache = found[1] if found is not None and len(found[0].data.vertices) == len(hobj.data.vertices) else None
    except Exception:  # noqa: BLE001  fail closed: a mesh in edit mode, a deleted object, anything unforeseen: the points stay at rest
        cache = None
    if cache is not None:
        mod = hobj.modifiers.new("ASRP result", "MESH_CACHE")
        for prop in CACHE_PROPS:
            setattr(mod, prop, getattr(cache, prop))
        hobj.modifiers.move(len(hobj.modifiers) - 1, 0)  # before the nodes: the points are made from the deformed lips


def clear_highlight(context) -> None:
    """Remove the highlight points (object, mesh, node group). The lips are never changed by a highlight."""
    scene = context.scene
    obj = scene.asrp_highlight_object
    if obj is not None:
        tree = next((m.node_group for m in obj.modifiers if m.type == "NODES"), None)
        remove_objects([obj])
        if tree is not None and tree.users == 0:
            bpy.data.node_groups.remove(tree)
    scene.asrp_highlight_object = None
    scene.asrp_highlight = ""


def open_binding(scene) -> dict:
    """What the scene remembers of the revision it was opened from (store, revision, the marks of each object, each attachment's
    rows). ValueError when no scene was opened through the scene view (an old .blend): it is opened again, not patched."""
    try:
        rows = json.loads(scene.asrp_asset_setup or "{}")
    except ValueError:
        rows = None
    binding = rows.get("binding") if isinstance(rows, dict) else None
    if not isinstance(binding, dict):
        if any(True for _ in scene.asrp_asset_objects):
            raise ValueError("This scene was opened by an older version and its objects carry no marks. Press Open asset again.")
        raise ValueError("No scene is open. Press Open asset first.")
    return binding


def part_object(scene, object_id: str):
    """The one object of this Blender Scene that is `object_id` of the open scene (found by its marks), else ValueError."""
    return scene_view.verified_instance(scene, object_id, open_binding(scene))


def highlight_attachment(context, attachment_id: str) -> int:
    """Show the vertices of an attachment as points in front of the surface it starts on (the attached vertices are on the bone
    side, behind the surface): exactly the rows of the source surface whose weight is above zero, found by the attachment's id
    and the object marks. The surface's own display is not touched, a result on it is not disturbed. Everything is checked
    before the highlight that is on screen is replaced. Returns the number of points."""
    scene = context.scene
    binding = open_binding(scene)
    edge = (binding.get("attachments") or {}).get(attachment_id)
    if edge is None:
        raise ValueError(f"The open scene has no attachment {attachment_id!r}")
    obj = scene_view.verified_instance(scene, edge["source_object_id"], binding)
    vertices = set(edge["rows"])
    if not vertices or max(vertices) >= len(obj.data.vertices):
        raise ValueError(f"The attachment {attachment_id!r} has no rows on {edge['source_object_id']}. Press Open asset again.")
    clear_highlight(context)
    mesh = obj.data.copy()  # same vertices in the same order, so the surface's point cache fits it
    scene_view.strip_marks(mesh)  # the copy is not an instance of the object
    mesh.name = HIGHLIGHT_NAME
    flags = [i in vertices for i in range(len(mesh.vertices))]
    mesh.attributes.new(HIGHLIGHT_ATTR, "BOOLEAN", "POINT").data.foreach_set("value", flags)
    hobj = bpy.data.objects.new(HIGHLIGHT_NAME, mesh)
    hobj[ROLE_KEY] = HIGHLIGHT_ROLE
    hobj[HIGHLIGHT_SOURCE_KEY] = edge["source_object_id"]
    hobj.scale = obj.scale
    hobj.hide_select = True
    hobj.show_in_front = True  # seen through the lips
    context.collection.objects.link(hobj)
    mat = bpy.data.materials.get(HIGHLIGHT_NAME) or bpy.data.materials.new(HIGHLIGHT_NAME)
    mat.diffuse_color = HIGHLIGHT_ON
    gn = hobj.modifiers.new(HIGHLIGHT_NAME, "NODES")
    gn.node_group = highlight_tree(mat)
    scene.asrp_highlight_object = hobj
    scene.asrp_highlight = attachment_id
    follow_lips(scene)
    return len(vertices)


def run_setup_check(scene) -> str:
    """`asrp check scene.json` in plain English: the number of problems, then each message on its own line."""
    proc = run_core_quiet("check", scene.asrp_asset_scene)
    errors = [x[len("ERROR"):].strip() for x in proc.stdout.splitlines() if x.startswith("ERROR")]
    warnings = [x[len("WARNING"):].strip() for x in proc.stdout.splitlines() if x.startswith("WARNING")]
    if proc.returncode not in (0, 1) or not any(x.startswith("check ") for x in proc.stdout.splitlines()):
        raise ValueError(f"The check could not be run: {last_error(proc)}")
    head = "No problems found." if not errors and not warnings else f"{len(errors)} errors, {len(warnings)} warnings."
    return "\n".join([f"Setup check: {head}", *[f"Error: {m}" for m in errors], *[f"Warning: {m}" for m in warnings]])


def material(kind: str):
    name = "ASRP " + ("lips" if kind == "tissue" else "bone")
    mat = bpy.data.materials.get(name) or bpy.data.materials.new(name)
    mat.diffuse_color = (0.8, 0.25, 0.2, 1.0) if kind == "tissue" else (0.9, 0.88, 0.8, 1.0)
    return mat


class Built(dict):
    """{object id: object} of meshes made from one view, with the view and the store it came from (what `register_objects` binds)."""
    view: dict
    store: Path


def create_objects(context, scene_json: Path) -> Built:
    """One marked mesh object per surface of a v1 scene folder, in the collection of the context, as {object id: object}. The
    folder is imported into the scene store and the meshes are built from the view the core prints, like Open asset's: nothing
    here reads a scene file. `register_objects` takes the result."""
    store = store_folder()
    try:
        done = scene_view.import_v1(str(Path(scene_json).parent), str(store))
        view = scene_view.inspect(str(store), done["revision"], done["store_id"])
    except scene_view.CoreError as exc:
        raise ValueError(f"The scene folder could not be put into the scene store ({exc.code or 'error'})") from exc
    made, dots = build_objects(context, view)
    if dots is not None:
        remove_objects([dots])  # the dots belong to Open asset's own objects
    built = Built(made)
    built.view, built.store = view, store
    return built


def remove_objects(objects) -> None:
    for obj in objects:
        mesh = obj.data
        bpy.data.objects.remove(obj, do_unlink=True)
        if mesh is not None and mesh.users == 0:
            bpy.data.meshes.remove(mesh)


def read_view(view: dict) -> dict:
    """Everything `bind_view` writes, read from the view before anything of the Scene is changed: the Physics setup rows with the
    binding, the lines of the Asset section and the edit fields. ValueError when the view is not what the core promises."""
    try:
        return {"rows": scene_view.setup_rows(view), "material": scene_view.material_line(view), "units": scene_view.units_line(view),
                "fields": edit_fields.read(view)}
    except (KeyError, TypeError, ValueError, IndexError, AttributeError) as exc:
        raise ValueError(f"The scene view cannot be read: {type(exc).__name__}: {exc}") from exc


def bind_view(scene, view: dict, store, read: dict | None = None) -> None:
    """The one place that binds a verified view to a Blender Scene: the Physics setup rows with the binding, the lines of the
    Asset section, the store it came from (in memory only) and the edit fields. The view is read first (`read_view`, or what the
    caller already read before it changed anything else): a view that cannot be read raises ValueError and nothing is written."""
    read = read or read_view(view)
    scene.asrp_asset_material, scene.asrp_asset_units = read["material"], read["units"]
    scene.asrp_asset_setup = json.dumps(read["rows"])
    edit_fields.make(scene, read["fields"])
    set_open_store(scene, store)


def set_open_store(scene, store) -> None:
    """Remember (in memory only) the store folder of a Scene whose view is bound."""
    _OPEN_STORES[scene.session_uid] = os.path.abspath(store)


def register_objects(scene, made: dict, scene_json: Path | None) -> None:
    """The objects Open made are the scene's asset, keyed by object id; meshes from `create_objects` also bind their view."""
    scene.asrp_asset_objects.clear()
    for oid, obj in made.items():
        item = scene.asrp_asset_objects.add()
        item.role, item.obj = oid, obj
    scene.asrp_asset_scene = str(scene_json) if scene_json else ""  # none for a scene opened from a store: nothing to Run yet
    scene.asrp_asset_run = ""
    scene.asrp_asset_layer = ""
    if getattr(made, "view", None) is not None:
        bind_view(scene, made.view, made.store)


def is_live(obj) -> bool:
    return obj is not None and len(obj.users_collection) > 0


def in_scene(scene, obj) -> bool:
    """The object is live and is in this Blender Scene: one that was moved into another Scene is that Scene's now."""
    return is_live(obj) and scene in obj.users_scene


def asset_objects(scene) -> dict:
    """{role: object} of the five objects Open asset made; ValueError when there are none or one was deleted."""
    items = list(scene.asrp_asset_objects)
    if not items:
        raise ValueError("No asset is open. Press Open asset first.")
    gone = [i.role for i in items if not is_live(i.obj)]
    if gone:
        raise ValueError(f"The asset object(s) {', '.join(gone)} were deleted. Press Open asset again.")
    return {i.role: i.obj for i in items}


def open_asset(context) -> dict:
    """Step 1: import the lab export into a new scene folder (`asrp import-asset`), read the motion list
    (`asrp list-motions`), build the objects. Replaces the objects of an asset opened before. Raises ValueError."""
    scene = context.scene
    export = export_folder()
    if not export.is_dir():
        raise ValueError(f"The export folder {export} does not exist")
    out = scenes_folder() / datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    out.parent.mkdir(parents=True, exist_ok=True)
    try:
        choice = scene.asrp_tet_choice or "coarse"
        proc = run_core_quiet("import-asset", str(export), str(out), *import_arguments(choice), timeout=IMPORT_TIMEOUT_S)
    except (RuntimeError, OSError, subprocess.TimeoutExpired) as exc:
        raise ValueError(f"The asset could not be imported: {exc}") from exc
    except ValueError:
        raise
    if proc.returncode != 0:
        raise ValueError(f"The asset could not be imported: {last_error(proc)}")
    scene_json = out / "scene.json"
    motions = read_motions(export)
    # The imported folder goes into the scene store and is opened from its view, like any other revision. scene.json stays
    # on disk for the Run of the three steps (the run of a store revision comes with the Run tickets), and nothing here reads it.
    store = store_folder()
    try:
        if os.path.lexists(store) and not store.is_dir():
            raise scene_view.CoreError("a file is in the way", "io")
        done = scene_view.import_v1(str(out), str(store))
        view = scene_view.inspect(str(store), done["revision"], done["store_id"])
    except scene_view.CoreError as exc:  # only the core's English code is shown: the text under it may be the system's own
        raise ValueError(f"The asset could not be put into the scene store {store} ({exc.code or 'error'}). If that folder holds "
                         "anything but a scene store, move it away; then press Open asset again. The scene is unchanged.") from exc
    made = install_view(context, view, store, scene_json)
    scene.asrp_asset_report = "\n".join(report_lines(out / "import_report.json"))
    scene.asrp_asset_tet = choice
    fill_motions(scene, motions)
    return made


def store_folder() -> Path:
    """The scene store of Open asset: beside the scene folders it imports from the lab export."""
    return runs_folder() / "_store"


_OPEN_STORES: dict = {}  # scene.session_uid -> the store folder it was opened from. Memory only: no machine path goes into the .blend


def open_store(scene) -> str:
    """The store folder this Blender Scene was opened from, in this session. ValueError when it is not known (a .blend that was
    loaded: Open asset or Open scene finds it again)."""
    store = _OPEN_STORES.get(scene.session_uid)
    if not store and scene.asrp_asset_scene and store_folder().is_dir():
        store = str(store_folder())  # Open asset's own store (ruling 45) is found again by where it always is; the core checks its id
    if not store:
        raise ValueError("The scene store of this scene is not known in this session. Press Open asset again.")
    return store


def open_scene(context, store: str, revision: str = "", store_id: str = "", source: str = "") -> dict:
    """Open a published revision of a scene store: `source` (a v1 scene folder) is imported first (`asrp scene import-v1`), then
    the view of the revision is printed by the core (`asrp scene inspect`) and every mesh, the landmark dots and the Physics
    setup are built from it. Replaces the objects of an earlier Open in this Blender Scene and leaves every other object alone.
    Nothing of the scene is touched unless the whole view was read and built. Raises ValueError."""
    if not store:
        raise ValueError("Choose the scene store folder first")
    if source:
        done = scene_view.import_v1(source, store, store_id or None)
        store_id, revision = done["store_id"], done["revision"]
    elif not revision or not store_id:
        raise ValueError("Opening a revision needs its revision and the id of its store, or a scene folder to import")
    view = scene_view.inspect(store, revision, store_id)
    return install_view(context, view, Path(store), None)


def build_objects(context, view: dict) -> tuple[dict, object]:
    """One mesh object per surface of the view (soft tissues, then bones; Open asset's `from_pydata` call, scale 0.001, marks and
    row attribute written) and the landmark dots, as ({object id: object}, dots or None). Nothing is replaced yet: whatever went
    wrong, whatever was built here is gone again, and ValueError says what in the view was not as the core promises."""
    made: dict = {}
    landmarks = None
    mesh = None
    try:
        surfaces = {s["object_id"]: s for s in view["surfaces"]}
        for item in view["objects"]:
            if item["role"] not in ("tissue", "bone"):
                continue  # an anchor has no surface and no mesh
            key = item["id"]
            if key in made:
                raise ValueError(f"two objects are called {key!r}")
            surface = surfaces[item["id"]]
            vertices, faces = scene_view.checked_surface(surface)
            name = f"{ASSET_PREFIX}{item['display_name']}"
            mesh = bpy.data.meshes.new(name)
            mesh.from_pydata(vertices, [], faces)  # keeps the vertex order, the first corner and the winding of every face
            scene_view.mark_mesh(mesh, view, surface)
            mesh.materials.append(material(item["role"]))
            obj = bpy.data.objects.new(name, mesh)
            mesh = None
            obj[ROLE_KEY] = key
            context.collection.objects.link(obj)
            obj.scale = (MM_TO_BLENDER,) * 3
            made[key] = obj
        groups = view["landmark_groups"]
        landmarks = create_landmarks(context, groups[0]["rest_positions_mm"]) if groups else None
    except (KeyError, TypeError, ValueError, IndexError, AttributeError) as exc:
        remove_objects(list(made.values()))
        if mesh is not None:
            bpy.data.meshes.remove(mesh)
        raise ValueError(f"The scene view cannot be drawn: {type(exc).__name__}: {exc}") from exc
    return made, landmarks


def shared_elsewhere(scene, objects, meshes: bool = False) -> list:
    """The one guard of Open and of an edit: the objects (of this Blender Scene) that another Blender Scene also holds, as
    "name (also in Scene, Scene)", sorted. With `meshes`, also an object whose mesh has another user (a linked duplicate), as
    "name (its mesh is also used by other, in Scene)". Empty when nothing is shared."""
    found = []
    for o in objects:
        others = sorted(s.name for s in o.users_scene if s != scene)
        twins = [t for t in bpy.data.objects if t is not o and o.data is not None and t.data is o.data] if meshes else []
        if others:
            found.append(f"{o.name} (also in {', '.join(others)})")
        elif twins:
            where = sorted({s.name for t in twins for s in t.users_scene}) or ["no Scene"]
            found.append(f"{o.name} (its mesh is also used by {', '.join(sorted(t.name for t in twins))}, in {', '.join(where)})")
    return sorted(found)


def install_view(context, view: dict, store, scene_json) -> dict:
    """Build the view's objects, and only then replace the earlier Open of this Blender Scene by them."""
    scene = context.scene
    earlier = {}
    for obj in [i.obj for i in scene.asrp_asset_objects if in_scene(scene, i.obj)] + previews.scene_meshes(scene) + (
            [scene.asrp_asset_landmarks] if is_live(scene.asrp_asset_landmarks) else []):  # the earlier Open of this Scene
        earlier[obj.session_uid] = obj
    shared = shared_elsewhere(scene, earlier.values())
    if shared:  # a Blender Scene made as a linked copy holds the very same objects: replacing them here would delete them there
        raise ValueError(f"These objects of the earlier Open are also in another Blender Scene: {'; '.join(shared)}. "
                         "Take them out of that Scene first. Nothing was changed.")
    made, landmarks = build_objects(context, view)
    try:
        read = read_view(view)
    except ValueError:
        remove_objects(list(made.values()) + ([landmarks] if landmarks is not None else []))
        raise
    if scene.asrp_highlight:
        clear_highlight(context)
    # The result of the asset opened before goes with it: Ziva's lips, the difference colours (their handler and the
    # views' vertex-colour shading) and the cache would otherwise stay on screen until the next Run.
    clear_result(scene)
    ours = {o.session_uid for o in made.values()}
    stale = {}
    for obj in [i.obj for i in scene.asrp_asset_objects if in_scene(scene, i.obj)] + previews.scene_meshes(scene):  # the earlier Open
        if obj.session_uid not in ours:
            stale[obj.session_uid] = obj
    remove_objects(list(stale.values()))
    remove_landmarks(scene)
    # The new objects were made while the old ones still held the names, so Blender called them "ASRP jaw.001".
    # The old ones are gone now: give the new ones the plain names the user saw the first time.
    for obj, item in zip(made.values(), [o for o in view["objects"] if o["role"] in ("tissue", "bone")]):
        obj.name = f"{ASSET_PREFIX}{item['display_name']}"
        obj.data.name = obj.name
    if landmarks is not None:
        landmarks.name = LANDMARKS_NAME
        landmarks.data.name = LANDMARKS_NAME
    register_objects(scene, made, scene_json)
    scene.asrp_asset_landmarks = landmarks
    scene.asrp_asset_report = ""
    bind_view(scene, view, store, read)
    scene.asrp_setup_check = ""
    scene.asrp_asset_tet = ""
    fill_motions(scene, [])  # the motions belong to an export folder: Open asset fills them
    sync_landmarks(scene)
    for other in context.selected_objects:
        other.select_set(False)
    scene.asrp_asset_hidden = ", ".join(hide_what_encloses(context, made))
    frame_views(context, made)
    return made


# --- making the opened asset visible ----------------------------------------------------------------------------------------
#
# The asset is shown at its real size (a head, about a quarter of a metre). Blender's own start-up scene has a 2 m cube
# at the origin, so a freshly opened asset sits INSIDE that cube and the researcher sees a cube and nothing else
# (seen in the windowed walk-through, 2026-11-15). Open asset therefore hides whatever encloses the asset (hidden, not
# deleted: the eye icon in the outliner shows it again) and points the 3D views at the asset.


def world_box(obj) -> tuple[Vector, Vector]:
    """The lowest and highest corner of an object's bounding box in world coordinates."""
    corners = [obj.matrix_world @ Vector(c) for c in obj.bound_box]
    return (Vector(min(c[i] for c in corners) for i in range(3)), Vector(max(c[i] for c in corners) for i in range(3)))


def asset_box(objects) -> tuple[Vector, Vector]:
    boxes = [world_box(o) for o in objects]
    return (Vector(min(b[0][i] for b in boxes) for i in range(3)), Vector(max(b[1][i] for b in boxes) for i in range(3)))


def hide_what_encloses(context, made: dict) -> list[str]:
    """Hide every visible mesh object that is not the asset's and whose bounding box holds the whole asset: the asset
    would be inside it and could not be seen. Returns the names of the objects hidden."""
    context.view_layer.update()  # the new objects' world matrices
    low, high = asset_box(made.values())
    ours = {o.session_uid for o in made.values()}
    hidden = []
    for obj in context.view_layer.objects:
        if obj.type != "MESH" or obj.session_uid in ours or obj.hide_get():
            continue
        a, b = world_box(obj)
        if all(a[i] <= low[i] and high[i] <= b[i] for i in range(3)):
            obj.hide_set(True)
            hidden.append(obj.name)
    return hidden


def frame_views(context, made: dict) -> int:
    """Point every 3D view of every window at the asset. Returns how many views were set (none in a Blender without a
    window, where there is nothing to look at)."""
    context.view_layer.update()
    low, high = asset_box(made.values())
    centre, radius = (low + high) / 2, (high - low).length / 2
    count = 0
    for window in context.window_manager.windows:
        for area in window.screen.areas:
            if area.type != "VIEW_3D":
                continue
            view = area.spaces[0].region_3d
            if view.view_perspective == "CAMERA":  # looking through the scene camera: that camera is not on the asset
                view.view_perspective = "PERSP"
            view.view_location = centre
            view.view_distance = VIEW_DISTANCE_OVER_RADIUS * radius
            view.view_rotation = Vector(VIEW_FROM).normalized().to_track_quat("Z", "Y")
            area.tag_redraw()
            count += 1
    return count


# --- putting a finished run on the objects --------------------------------------------------------------------------------


def clear_motion(obj) -> None:
    if obj.animation_data is not None:
        obj.animation_data_clear()
    obj.location = (0.0, 0.0, 0.0)
    obj.rotation_mode = "QUATERNION"
    obj.rotation_quaternion = (1.0, 0.0, 0.0, 0.0)
    obj.scale = (MM_TO_BLENDER,) * 3


def clear_result(scene) -> None:
    """The asset back at rest: no point cache on the lips, no keyframes on the bones. Done when a new run starts, so
    the previous result does not stay on screen as if it were this run's."""
    for item in scene.asrp_asset_objects:
        obj = item.obj
        if not in_scene(scene, obj):
            continue
        for mod in [m for m in obj.modifiers if m.name == "ASRP result"]:
            obj.modifiers.remove(mod)
        clear_motion(obj)
    for obj in previews.scene_meshes(scene):  # the marks of an attached result go with it (ruling 46)
        for key in (scene_view.MARK_SCOPE, "asrp_attached"):  # the order scope, and the record of what the attach checked
            if key in obj.data:
                del obj.data[key]
    scene.asrp_asset_run = ""
    scene.asrp_asset_layer = ""
    scene.asrp_attached = scene.asrp_source_result = scene.asrp_source_open = ""  # an attached result goes with the scene it was on
    follow_lips(scene)
    from . import compare

    compare.drop(scene)  # the comparison belongs to the result that is going away
    sync_landmarks(scene)


def set_cache(obj, folder: Path, manifest: dict, cache_file: str, first: float = 0.0) -> None:
    """Put the point cache `cache_file` of a playback package on an object it made itself: the results the Advanced Run loads as new
    objects, and Ziva's lips. Nothing of the open scene gets a cache here (that is `cache_binding.attach`'s). It is checked first
    (`check_point_cache`); a cache that is cut off or does not fit its manifest is refused and the object is left as it was."""
    from . import check_point_cache

    check_point_cache(folder, manifest, cache_file)
    cache_file = Path(folder) / cache_file
    old = [m for m in obj.modifiers if m.name == "ASRP result" and m.type == "MESH_CACHE"]
    for mod in old[1:]:
        obj.modifiers.remove(mod)
    cache = old[0] if old else obj.modifiers.new("ASRP result", "MESH_CACHE")  # the modifier stays: its place in the stack too
    cache.cache_format = "PC2"
    cache.filepath = str(cache_file)
    cache.deform_mode = "OVERWRITE"
    cache.time_mode = "FRAME"
    cache.play_mode = "SCENE"
    cache.frame_start = float(first)  # `first` = the scene frame of the package's first frame (0: scene frame 0 = solver frame 0)
    cache.frame_scale = 1.0
    cache.forward_axis = "POS_Y"  # solver and Blender are both Z-up
    cache.up_axis = "POS_Z"
    cache.show_viewport = cache.show_render = True  # on only after the checks above (a saved file holds it off)


def show_layer(scene, run_dir: Path, layer: str) -> None:
    """Point the lips at the cache of `layer` ("physics" or "final") of the run folder: the attach check of spec section 6, on the
    object the run's results name."""
    from . import cache_binding, loading

    manifest, digest = cache_binding.results_manifest(str(run_dir))
    oid, sid, _layer = loading.pick(manifest, layer)
    cache_binding.attach(bpy.context, str(run_dir), oid, sid, layer, read=(manifest, digest))


def key_bone(obj, rows: list, frames: list | None = None) -> None:
    """One keyframe per frame (location, rotation) from the 16-number transforms of the motion file, linear in between; at the
    given absolute frames (a result's timeline), else at 0, 1, 2, ..."""
    clear_motion(obj)
    edit = bpy.context.preferences.edit
    before = edit.keyframe_new_interpolation_type
    edit.keyframe_new_interpolation_type = "LINEAR"
    try:
        previous = None
        for frame, m in zip(frames if frames is not None else range(len(rows)), rows, strict=True):
            mat = Matrix(((m[0], m[1], m[2], m[3]), (m[4], m[5], m[6], m[7]), (m[8], m[9], m[10], m[11]), (0.0, 0.0, 0.0, 1.0)))
            quat = mat.to_3x3().to_quaternion()
            if previous is not None:
                quat.make_compatible(previous)  # q and -q are the same turn; keep the keys on one side
            previous = quat
            obj.location = mat.translation * MM_TO_BLENDER
            obj.rotation_quaternion = quat
            obj.keyframe_insert("location", frame=frame)
            obj.keyframe_insert("rotation_quaternion", frame=frame)
    finally:
        edit.keyframe_new_interpolation_type = before


# --- showing the finished result: first frame, the motion's range, the timeline zoomed, playing -------------------------------

PLAY_REQUESTS: list = []  # one entry per play request (what a check without a window can look at): (first frame, last frame, started)
RANGE_AREAS = ("DOPESHEET_EDITOR", "TIMELINE")  # the Timeline is a Dope Sheet mode; both are zoomed to the scene's range


def windows(context, scene=None) -> list:
    """The windows; with `scene`, only those that show that Blender Scene."""
    try:
        found = list(context.window_manager.windows)
    except AttributeError:
        return []
    return [w for w in found if scene is None or w.scene == scene]


def zoom_timelines(context) -> int:
    """Zoom every timeline / dope sheet area to the scene's frame range (View All). Returns how many were zoomed."""
    count = 0
    for window in windows(context, context.scene):
        for area in window.screen.areas:
            if area.type not in RANGE_AREAS:
                continue
            region = next((r for r in area.regions if r.type == "WINDOW"), None)
            if region is None:
                continue
            try:
                with context.temp_override(window=window, area=area, region=region):
                    bpy.ops.action.view_all()
                count += 1
            except RuntimeError:
                pass  # this area cannot be zoomed right now; the others still are
    return count


def start_playback(context):
    """Start the animation playing (once: a second call does not pause it). True when it plays, False when there is no window that
    shows this Blender Scene, None when there is one and Blender refused or cancelled the playback."""
    tried = False
    for window in windows(context, context.scene):
        screen = window.screen
        if screen.is_animation_playing:
            return True
        tried = True
        try:
            with context.temp_override(window=window, screen=screen):
                if "FINISHED" in bpy.ops.screen.animation_play():
                    return True
        except RuntimeError:
            continue
    return None if tried else False


def show_playback(context, frames: int, first: int = 0):
    """After a run: the timeline is on the motion's first frame with the motion's range, the timelines are zoomed to it, and
    playback starts by itself. In a Blender without a window the play request is only recorded."""
    scene = context.scene
    scene.frame_start, scene.frame_end = first, first + frames - 1
    scene.frame_current = first
    zoom_timelines(context)
    started = start_playback(context)
    PLAY_REQUESTS.append((scene.frame_start, scene.frame_end, bool(started)))
    return started


def apply_result(context, run_dir) -> str:
    """A finished run onto the asset's objects (step 3's result): its default layer through the attach check (the lips' point
    cache, the bones' keyframes from the results' rigid tracks), the timeline, playback. Returns the layer shown. Raises ValueError
    and leaves the asset at rest: a run that does not fit the open asset, or a folder that holds only an old package."""
    from . import hide_object, loading, show_entry

    scene = context.scene
    asset_objects(scene)
    try:
        plan = loading.deliver_run(context, run_dir)
    except Exception:
        clear_result(scene)
        raise
    follow_up(context, plan, hide_object, show_entry)
    return plan.selection["layer"]


def follow_up(context, plan, hide_object, show_entry):
    """What a delivered run does after the attach has committed: landmarks, the timeline on the motion, playback (in the windows that
    show this Blender Scene only), the results list hidden, the asset visible. Not part of the attach: a failure here is the caller's
    note, never an undone delivery. `hide_object` and `show_entry` are the entry module's. Returns what `start_playback` says."""
    scene = context.scene
    objs = asset_objects(scene)
    sync_landmarks(scene)
    scene.frame_set(plan.first)
    started = show_playback(context, len(plan.want["frames"]), plan.first)
    show_entry(scene, -1)  # an older result of the results list is not shown with this one
    for obj in objs.values():
        hide_object(obj, False)
    return started
