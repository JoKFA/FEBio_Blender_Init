"""The preview of an old stand-alone playback package (spec section 5.2 item 3 and section 6): the one place a package's cache gets
onto a mesh, after the same checks as every other attach (`cache_binding.expectation`, `export_checked`, `check_mesh`).

A package has no scene behind it, so it never goes onto a mesh of the open scene, whatever its rest rows are. It plays on a
mesh of its own, built here from the rest surface of the checked receipt and marked with the package's bundle id (`asrp_bundle_id`)
and the same row attribute as a scene mesh, but with no store and no revision (a made-up value would be worse than none).
`cache_binding.attach` hands a package here; the preview is only made when the caller says so (Load result): Attach result
acts on an existing preview of that very package, and refuses a mesh that carries another package's bundle id or other rest rows.
"""

import os
import sys
from pathlib import Path

import bpy

from . import asset, cache_binding, previews, scene_view
from .cache_binding import AttachRefused

LAYER_WORDS = {"physics": "physics only", "final": "final shape"}  # in the label of the entry in the Results list
UNVERIFIED_LINE = "Bundle only — original scene point order unverified"


def _entry():
    return sys.modules[__package__]  # the add-on's entry module: loaded by the time anything here runs


def verified_preview(obj, want: dict) -> None:
    """The marks, the mode and the row attribute of an existing preview of this package: the same things
    `scene_view.verified_instance` asks of a scene mesh, with the bundle id in place of the store and revision."""
    mesh = obj.data
    marks = {scene_view.MARK_OBJECT: want["object_id"], scene_view.MARK_SURFACE: want["surface_id"],
             scene_view.MARK_REFERENCE: want["reference_sha256"], previews.MARK_BUNDLE: want["subject_id"]}
    wrong = [k for k, v in marks.items() if mesh.get(k) != v]
    if wrong:
        raise AttachRefused(f"{obj.name} is marked for another package or surface ({', '.join(wrong)}). Press Load result in Advanced again.")
    if obj.mode != "OBJECT":
        raise AttachRefused(f"{obj.name} is in {obj.mode.lower()} mode: its points are not final. Leave it first.")
    n = len(mesh.vertices)
    attr = mesh.attributes.get(scene_view.ROW_ATTR)
    if attr is None or attr.domain != "POINT" or attr.data_type != "INT":
        raise AttachRefused(f"{obj.name} has no marked rows. Press Load result in Advanced again.")
    rows = [0] * n
    attr.data.foreach_get("value", rows)
    if rows != list(range(n)):
        raise AttachRefused(f"The row numbers of {obj.name} are not the package's rows. Press Load result in Advanced again.")


def build(context, plan) -> object:
    """The preview mesh of a package: its rest rows and faces from the receipt (`from_pydata`, like a scene mesh), the marks, the
    row attribute, scale 0.001, linked into the collection of the context."""
    receipt, want, info = plan.receipt, plan.want, plan.info
    name = f"ASRP {info.get('name') or 'package'} {plan.layer}"
    mesh = bpy.data.meshes.new(name)
    try:
        mesh.from_pydata(receipt["vertices_mm"], [], receipt["faces"])
        mesh[scene_view.MARK_OBJECT], mesh[scene_view.MARK_SURFACE] = want["object_id"], want["surface_id"]
        mesh[scene_view.MARK_REFERENCE], mesh[previews.MARK_BUNDLE] = want["reference_sha256"], want["subject_id"]
        mesh.attributes.new(scene_view.ROW_ATTR, "INT", "POINT").data.foreach_set("value", list(range(len(mesh.vertices))))
        names, per_face = info.get("materials"), info.get("face_materials")
        if isinstance(names, list) and isinstance(per_face, list) and len(per_face) == len(mesh.polygons):
            entry = _entry()
            for item in names:
                mat = bpy.data.materials.get(f"ASRP {item}") or bpy.data.materials.new(f"ASRP {item}")
                mat.diffuse_color = entry.DOMAIN_COLORS.get(item, (0.6, 0.6, 0.6, 1.0))
                mesh.materials.append(mat)
            mesh.polygons.foreach_set("material_index", per_face)
        mesh.update()
        obj = bpy.data.objects.new(name, mesh)
    except Exception:
        bpy.data.meshes.remove(mesh)
        raise
    context.collection.objects.link(obj)
    obj.scale = (asset.MM_TO_BLENDER,) * 3  # mesh and cache stay in mm; only the display is scaled
    return obj


def attach(context, results: str, read: tuple, object_id: str, surface_id: str, layer: str, info: dict | None):
    """Check a package's stream and play it on its preview. Raises AttachRefused with nothing changed."""
    scene = context.scene
    if layer not in cache_binding.LAYERS:
        raise AttachRefused(f"The layer must be physics or final, not {layer!r}")
    manifest, digest = read
    want = cache_binding.expectation(manifest, digest, object_id, surface_id, layer)
    runs = Path(os.path.abspath(asset.runs_folder()))
    folder = cache_binding.export_folder(runs, digest, object_id, surface_id, layer)
    _returned, receipt, cache_path = cache_binding.export_checked(results, digest, want, folder)
    found = previews.previews_of(scene, want["subject_id"])
    if len(found) > 1:
        raise AttachRefused(f"{len(found)} objects of this scene are the preview of this package: "
                            f"{', '.join(o.name for o in found)}. Delete the copies.")
    obj = found[0] if found else None
    if obj is None and info is None:
        raise AttachRefused("This package has no preview in this scene. Press Load result in Advanced to make it.")
    if obj is not None:
        verified_preview(obj, want)
        cache_binding.check_mesh(obj, obj.name, [("the package", receipt["vertices_mm"])], [("the package", receipt["faces"])])
    fps, base = cache_binding.display_rate(want["fps"])
    frames = want["frames"]
    plan = cache_binding.Plan(obj=obj, want=want, receipt=receipt, cache_path=cache_path, fps=fps, fps_base=base, first=frames[0],
                              last=frames[-1], layer=layer, results=results, info=info or {}, notes=[])
    commit(context, plan)
    return plan


def results_entry(scene, obj):
    """The Results list entry whose object is this preview, or None."""
    return next((e for e in scene.asrp_results if e.obj is obj), None)


def commit(context, plan) -> None:
    """Install what `attach` proved: the mesh (made now, when there is none), the modifier, the timeline and the Results list
    entry. A failure removes what this call made and puts back what it changed."""
    scene = context.scene
    obj, created = plan.obj, plan.obj is None
    before = {"frame": (scene.frame_current, scene.frame_start, scene.frame_end), "rate": (scene.render.fps, scene.render.fps_base),
              "selected": [o for o in context.view_layer.objects if o.select_get()], "active": context.view_layer.objects.active,
              "count": len(scene.asrp_results), "shown": scene.asrp_shown}
    if not created:
        before.update(modifiers=[{p: getattr(m, p) for p in cache_binding.MODIFIER_PROPS} for m in cache_binding.cache_modifiers(obj)],
                      scope=obj.data.get(scene_view.MARK_SCOPE), name=obj.name, entry=None)
        entry = results_entry(scene, obj)
        if entry is not None:
            before["entry"] = (entry.label, entry.version, entry.frames, entry.fps)
    try:
        if created:
            obj = plan.obj = build(context, plan)
            cache_binding.check_mesh(obj, obj.name, [("the package", plan.receipt["vertices_mm"])],  # as for an existing preview
                                     [("the package", plan.receipt["faces"])])
        cache_binding.install_modifier(obj, plan)
        obj.data[scene_view.MARK_SCOPE] = plan.want["order_scope"]
        cache_binding.read_cache(plan.cache_path, plan.receipt, plan.want)  # the file the modifier now reads, read again
        scene.render.fps, scene.render.fps_base = plan.fps, plan.fps_base
        scene.frame_start, scene.frame_end = plan.first, plan.last
        scene.frame_set(min(max(before["frame"][0], plan.first), plan.last))
        show(context, plan)
    except Exception as exc:
        try:
            undo(context, plan, before, created)
        except Exception as undo_exc:  # noqa: BLE001  say so: the scene could not be put back whole
            raise AttachRefused(f"The preview failed ({exc}) and could not be undone ({undo_exc}).") from exc
        if isinstance(exc, AttachRefused):
            raise
        raise AttachRefused(f"The preview failed and was undone ({type(exc).__name__}: {exc})") from exc


def show(context, plan) -> None:
    """The preview is the one shown result: in the Results list (one entry per package, its layer changes), every other entry of
    the list hidden, the preview selected and active."""
    scene, obj, entry_module = context.scene, plan.obj, _entry()
    entry = results_entry(scene, obj)
    if entry is None:
        entry = scene.asrp_results.add()
        entry.run_name = plan.info.get("name") or obj.name
        entry.run_dir = plan.info.get("key") or plan.results
        entry.obj = obj
    entry.version = plan.layer
    entry.label = f"{entry.run_name} - {entry_module.VERSION_WORDS[plan.layer]}"
    entry.frames, entry.fps = len(plan.want["frames"]), round(plan.want["fps"])
    obj.name = obj.data.name = f"ASRP {entry.run_name} {plan.layer}"
    index = next(i for i, e in enumerate(scene.asrp_results) if e.obj is obj)
    for i, other in enumerate(scene.asrp_results):
        if entry_module.is_live(other.obj):
            entry_module.hide_object(other.obj, i != index)
    scene.asrp_shown = index
    obj.select_set(True)
    context.view_layer.objects.active = obj


def undo(context, plan, before: dict, created: bool) -> None:
    scene = context.scene
    obj = plan.obj
    if created:
        if obj is not None:
            asset.remove_objects([obj])
        for index in reversed(range(before["count"], len(scene.asrp_results))):
            scene.asrp_results.remove(index)
    else:
        for m in cache_binding.cache_modifiers(obj):
            obj.modifiers.remove(m)
        for props in before["modifiers"]:
            m = obj.modifiers.new(cache_binding.MODIFIER_NAME, "MESH_CACHE")
            for key, value in props.items():
                setattr(m, key, value)
        if before["scope"] is None:
            if scene_view.MARK_SCOPE in obj.data:
                del obj.data[scene_view.MARK_SCOPE]
        else:
            obj.data[scene_view.MARK_SCOPE] = before["scope"]
        obj.name = obj.data.name = before["name"]
        entry = results_entry(scene, obj)
        if entry is not None and before["entry"] is not None:
            entry.label, entry.version, entry.frames, entry.fps = before["entry"]
    scene.asrp_shown = before["shown"]
    scene.render.fps, scene.render.fps_base = before["rate"]
    _current, scene.frame_start, scene.frame_end = before["frame"]
    scene.frame_set(before["frame"][0])
    for other in context.view_layer.objects:
        if other.select_get() and other not in before["selected"]:
            other.select_set(False)
    context.view_layer.objects.active = before["active"]


def lines(scene) -> list[str]:
    """What the Results panel says about the shown result when it is a package preview."""
    entry = _entry().shown_entry(scene)
    return [UNVERIFIED_LINE] if entry is not None and previews.is_preview(entry.obj) else []
