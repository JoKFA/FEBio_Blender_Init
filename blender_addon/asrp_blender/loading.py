"""Every hand-driven way of getting a result onto the scene: Advanced "Load result" and "Load run folder", a finished run, the layer
buttons. Each is one call of `cache_binding.attach` (the one attach check of spec section 6) with the object and the layer chosen
here from the results manifest; nothing in this module puts a cache on a mesh itself.

It also holds the re-check the later users of an attached cache make before they touch anything that follows it (the highlight,
the heat map, Ziva's lips): `verified_playing` finds the attached instance again and proves, from the receipt whose digest the
attach recorded, that the cache the modifier reads and the mesh under it are still the ones that were checked.
"""

import array
import json
import os
from pathlib import Path

import bpy

from . import asset, attach_panel, cache_binding, scene_view
from .cache_binding import AttachRefused

RECORDS = ("provenance.json", "run_report.json", "results.json", "results-required.json", "scene-binding.json")


# --- what is selected ----------------------------------------------------------------------------------------------------


def selection(scene):
    """The result attached through the attach check (the dict `cache_binding.prepare` made), or None."""
    return attach_panel.attached_selection(scene)


def results_folder(results: str) -> Path:
    path = Path(results)
    return path.parent if path.name.casefold() == "results.json" else path


def selected_run(scene):
    """(folder, layer) of the result the panels talk about: the attached one, else the one the old path left on the asset (its
    run folder and layer), else None."""
    sel = selection(scene)
    if sel is not None:
        return results_folder(sel["results"]), sel["layer"]
    run = scene.asrp_asset_run
    if run and _entry().asset_open(scene):
        return Path(run), scene.asrp_asset_layer or None
    return None


def _entry():
    import sys

    return sys.modules[__package__]


# --- choosing what to attach ---------------------------------------------------------------------------------------------


def pick(manifest: dict, layer: str | None) -> tuple[str, str, str]:
    """(object id, surface id, layer) of the one surface of these results that has something to show; the layer asked for, else
    the final shape when there is one. ValueError that says why when there is none, or more than one."""
    try:
        streams = [s for s in manifest["streams"] if s["available"]]
        surfaces = list(dict.fromkeys((s["object_id"], s["surface_id"]) for s in streams))
        why = sorted({str(s["reason"]) for s in manifest["streams"] if not s["available"]})
    except (KeyError, TypeError):
        raise AttachRefused("The results manifest is not shaped as this add-on reads it") from None
    if not surfaces:
        raise AttachRefused("These results have no layer that can be shown" + (f" ({', '.join(why)})" if why else ""))
    if len(surfaces) > 1:
        raise AttachRefused(f"These results hold {len(surfaces)} surfaces with a layer to show; choose one with Attach result")
    oid, sid = surfaces[0]
    have = [s["layer"] for s in streams]
    return oid, sid, layer or ("final" if "final" in have else "physics")


def package_like(folder: Path) -> bool:
    """A folder with a playback.json and none of the records a run leaves: what the old package reader was meant for."""
    return (folder / "playback.json").is_file() and not any((folder / name).exists() for name in RECORDS)


def check_package(folder: Path, layer: str | None) -> dict:
    """The add-on's own reading of an old package before the core is asked: the readable error of a damaged playback.json or a
    cut-off cache. Returns what the preview needs of it (name, materials)."""
    from . import playback_cache, read_manifest

    manifest = read_manifest(folder)  # ValueError: "playback.json in ... is damaged ..."
    versions = [layer] if layer else (["physics"] + (["final"] if "final" in (manifest.get("versions") or {}) else []))
    for version in versions:
        cache_file = playback_cache(manifest, version)  # ValueError: the package has no such version
        _entry().check_point_cache(folder, manifest, cache_file)
    return {"name": folder.name, "key": str(folder.resolve()), "materials": manifest["materials"],
            "face_materials": manifest["face_materials"], "reference": "topology" in manifest,
            "layers": list(manifest.get("versions") or ["physics"]), "frames": manifest["frame_count"], "fps": manifest["fps"]}


def load_reference(context, info: dict, layer: str | None):
    """An external reference package (Ziva's lips, written by `asrp compare`): it is not an ASRP result and has no scene behind
    it, so it plays on a private mesh of its own with its own point cache check (spec section 5.2: its identity domain is apart
    from ASRP results)."""
    chosen = layer or ("final" if "final" in info["layers"] else "physics")
    _entry().add_run_folder(context, Path(info["key"]), versions=[chosen])
    return cache_binding.Plan(want={"layer": chosen, "object_id": "reference package", "frames": list(range(info["frames"])),
                                    "fps": info["fps"]})


def load_results(context, directory: str, layer: str | None = None):
    """Advanced "Load result" / "Load run folder": a run goes onto the bound instance of its object in the open scene, a package
    onto its own preview. `layer` None: the final shape when there is one. Returns the plan; AttachRefused (a ValueError) says
    why not, and nothing changed."""
    folder = results_folder(directory)
    if not folder.is_dir():
        raise AttachRefused(f"{directory} is not a folder of results")
    info = check_package(folder, layer) if package_like(folder) else {"name": folder.name, "key": str(folder.resolve())}
    if info.get("reference"):
        return load_reference(context, info, layer)
    results = str(Path(directory))
    manifest, digest = cache_binding.results_manifest(results)
    oid, sid, chosen = pick(manifest, layer)
    return cache_binding.attach(context, results, oid, sid, chosen, read=(manifest, digest), preview=info)


def deliver_run(context, run_dir) -> cache_binding.Plan:
    """A finished run onto the asset (step 3's result): its default layer on the bound instance of its object. A folder that holds
    only an old package is not a run: it is refused here and is loaded with Load result."""
    results = str(run_dir)
    manifest, digest = cache_binding.results_manifest(results)
    if manifest.get("subject", {}).get("kind") == "legacy_bundle":
        raise AttachRefused("This folder holds a playback package, not a finished run. Use Load result in Advanced to preview it.")
    oid, sid, layer = pick(manifest, None)
    return cache_binding.attach(context, results, oid, sid, layer, read=(manifest, digest))


def switch_layer(context, layer: str) -> None:
    """The layer buttons: the selected result again, in the other layer, through every check; the old layer stays when one fails."""
    sel = selection(context.scene)
    if sel is None:
        raise AttachRefused("There is no result on the asset yet")
    cache_binding.attach(context, sel["results"], sel["object_id"], sel["surface_id"], layer)


# --- the re-check -------------------------------------------------------------------------------------------------------

_FILES: dict = {}  # (cache path, size, modified) -> receipt digest it was verified for: the last cache the fast re-check read in full
_EXPECTED: dict = {}  # receipt digest -> the mesh signature the receipt's rest surface should give (the last two)


def signature(mesh) -> tuple:
    """The rows (float32 bytes), the corner counts, the first corner of each face and the corners of a mesh, read in a few bulk calls."""
    n, polygons, loops = len(mesh.vertices), len(mesh.polygons), len(mesh.loops)
    co, starts, totals, corners = (array.array("f", bytes(12 * n)), array.array("i", bytes(4 * polygons)),
                                   array.array("i", bytes(4 * polygons)), array.array("i", bytes(4 * loops)))
    mesh.vertices.foreach_get("co", co)
    mesh.polygons.foreach_get("loop_start", starts)
    mesh.polygons.foreach_get("loop_total", totals)
    mesh.loops.foreach_get("vertex_index", corners)
    return co.tobytes(), starts.tobytes(), totals.tobytes(), corners.tobytes()


def expected_signature(receipt: dict, digest: str) -> tuple:
    if digest not in _EXPECTED:
        faces = receipt["faces"]
        totals, starts, run = [len(f) for f in faces], [], 0
        for t in totals:
            starts.append(run)
            run += t
        pack = lambda values: array.array("i", values).tobytes()  # noqa: E731
        if len(_EXPECTED) >= 2:
            _EXPECTED.pop(next(iter(_EXPECTED)))
        _EXPECTED[digest] = (cache_binding.f32_bytes(receipt["vertices_mm"], "the receipt"), pack(starts), pack(totals),
                             pack([c for f in faces for c in f]))
    return _EXPECTED[digest]


def verified_playing(scene, object_id: str, fast: bool = False):
    """(object, its cache modifier, what its attach recorded) when `object_id` is an instance an attach put a result on and
    everything it plays is still what that attach checked: the object found by its marks and the record the attach left on its
    mesh, the one modifier on the cache file of the attach's export, that file whole (its bytes against the receipt), the receipt
    against the digest the attach recorded, the mesh against the receipt's rest surface (bit for bit, faces with their first
    corner and winding). None otherwise: a hand-made modifier, a file pointed at by hand, a mesh changed since. `fast`: a cache
    file already read in full whose size and time have not changed is not read again (the frame-change handler)."""
    try:
        obj = scene_view.verified_instance(scene, object_id, asset.open_binding(scene))
        sel = json.loads(obj.data.get(cache_binding.MARK_ATTACH) or "null")
        if not isinstance(sel, dict) or sel["object_id"] != object_id:
            return None  # nothing was attached to this instance
        mods = cache_binding.cache_modifiers(obj)
        folder = cache_binding.export_folder(Path(os.path.abspath(asset.runs_folder())), sel["results_sha256"], object_id,
                                             sel["surface_id"], sel["layer"])
        path = folder / cache_binding.CACHE_NAME
        if len(mods) != 1 or not mods[0].show_viewport or (os.path.normcase(os.path.abspath(bpy.path.abspath(mods[0].filepath)))
                                                           != os.path.normcase(str(path))):
            return None
        receipt = cache_binding.strict_loads((folder / cache_binding.RECEIPT_NAME).read_bytes(), cache_binding.RECEIPT_NAME)
        if cache_binding.sha256(cache_binding.canonical(receipt)) != sel["receipt_sha256"]:
            return None
        stat = path.stat()
        key = (str(path), stat.st_size, stat.st_mtime_ns)
        if not (fast and _FILES.get(key) == sel["receipt_sha256"]):
            cache_binding.read_cache(path, receipt, {"shape": receipt["shape"], "frames": receipt["absolute_frames"]})
            _FILES.clear()
            _FILES[key] = sel["receipt_sha256"]
        if signature(obj.data) != expected_signature(receipt, sel["receipt_sha256"]):
            return None
    except (ValueError, TypeError, KeyError, OSError, RuntimeError, ReferenceError, AttributeError):
        return None  # fail closed: whatever could not be proven is not followed
    return obj, mods[0], sel
