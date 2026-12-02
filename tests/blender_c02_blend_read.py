"""Run INSIDE Blender, headless, WITHOUT the add-on (tests/test_c02_blend_save.py starts it): read saved .blend files
the way a second, independent process sees them.

    blender --background --factory-startup --python-exit-code 1 --python tests/blender_c02_blend_read.py -- <job.json>

job.json: {"result": <path>, "files": [<.blend path>, ...], "edits"?: [{"src", "dst", "scene", "prop", "value"}]}.
Each edit first opens src, sets that custom property of that Blender Scene and saves as dst, as a user without the
add-on could (the result lists each edit as {dst, finished, error}). Each file is opened with bpy.ops.wm.open_mainfile
(load_ui=False); the add-on is never imported or registered here, so nothing of it can repair or fill in what the file
holds. Per file: whether it opened (and the error if not), its first 12 bytes, the path of its uncompressed bytes
(<index>.raw beside the result; Blender 5.2 compresses with zstd by default) and their first 12 bytes, and
    per Blender Scene: every custom property (name -> value as JSON), and the values of asrp_ref, asrp_document_id,
        asrp_first_save_owner and the other names in REGISTERED when they are stored as bpy.props-defined string
        properties ("" when not);
    per mesh object: the mesh's asrp_* marks, its attributes, the asrp_source_row values when that is a POINT/INT
        attribute, the float32 bytes of its coordinates, its polygons, and its Mesh Cache modifiers (show_viewport,
        show_render, the stored file path and that path resolved against the opened file).
"""

import json
import os
import struct
import sys
import traceback
from pathlib import Path

import bpy

job = json.loads(Path(sys.argv[sys.argv.index("--") + 1]).read_text(encoding="utf-8"))

# Since Blender 5.0 a property defined with bpy.props is stored apart from custom properties: scene.keys() does not
# list it, and a process reads it only after defining a property of that name (measured on 5.2.1). So the reader
# defines the three names spec section 7 gives, as plain strings, to read them whichever way the add-on stores them,
# and the add-on's string properties that may hold a path (the record an attach leaves, the run and runs folders), so
# that a search for absolute paths (ruling 77) sees them too.
REGISTERED = ("asrp_ref", "asrp_document_id", "asrp_first_save_owner", "asrp_attached", "asrp_source_result",
              "asrp_source_open", "asrp_asset_run", "asrp_runs_dir", "asrp_asset_export", "asrp_asset_scene",
              "asrp_scene_path", "asrp_trajectory_path", "asrp_asset_setup")
for _name in REGISTERED:
    setattr(bpy.types.Scene, _name, bpy.props.StringProperty())


def plain(value):
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    if isinstance(value, bpy.types.ID):
        return f"<ID {type(value).__name__} {value.name}>"
    if hasattr(value, "to_dict"):
        return {k: plain(v) for k, v in value.to_dict().items()}
    if isinstance(value, dict):
        return {str(k): plain(v) for k, v in value.items()}
    if hasattr(value, "to_list"):
        return [plain(v) for v in value.to_list()]
    if isinstance(value, (list, tuple)):
        return [plain(v) for v in value]
    return repr(value)


ZSTD_MAGIC = bytes.fromhex("28b52ffd")


def raw_bytes(path: str, index: int) -> tuple[str, str]:
    """The file's bytes as Blender wrote them before compression (Blender 5.2 saves zstd-compressed by default; the
    zstandard module ships with Blender), written next to the result as <index>.raw; (that path, its first 12 bytes)."""
    data = Path(path).read_bytes() if Path(path).is_file() else b""
    if data.startswith(ZSTD_MAGIC):
        import io

        import zstandard
        data = zstandard.ZstdDecompressor().stream_reader(io.BytesIO(data), read_across_frames=True).read()
    out = Path(job["result"]).with_name(f"{index}.raw")
    out.write_bytes(data)
    return str(out), data[:12].hex()


def read(path: str, index: int) -> dict:
    head = Path(path).read_bytes()[:12] if Path(path).is_file() else b""
    raw, raw_head = raw_bytes(path, index)
    out = {"path": path, "head": head.hex(), "raw": raw, "raw_head": raw_head, "opened": False, "error": ""}
    try:
        bpy.ops.wm.open_mainfile(filepath=path, load_ui=False)
    except Exception as exc:  # noqa: BLE001
        out["error"] = f"{type(exc).__name__}: {exc}"
        return out
    out["opened"] = True
    out["filepath"] = bpy.data.filepath
    out["scenes"] = [{"name": s.name, "props": {k: plain(s[k]) for k in s.keys()},
                      "registered": {k: getattr(s, k) for k in REGISTERED}}
                     for s in sorted(bpy.data.scenes, key=lambda s: s.name)]
    objects = []
    for obj in sorted(bpy.data.objects, key=lambda o: o.name):
        if obj.type != "MESH":
            continue
        me = obj.data
        n = len(me.vertices)
        co = [0.0] * (3 * n)
        me.vertices.foreach_get("co", co)
        item = {"name": obj.name, "scenes": sorted(s.name for s in obj.users_scene),
                "marks": {k: plain(me[k]) for k in me.keys() if k.startswith("asrp_")},
                "attributes": [{"name": a.name, "domain": a.domain, "data_type": a.data_type} for a in me.attributes],
                "rows": None, "co_f32_hex": struct.pack(f"<{3 * n}f", *co).hex(),
                "polygons": [list(p.vertices) for p in me.polygons], "caches": []}
        attr = me.attributes.get("asrp_source_row")
        if attr is not None and attr.domain == "POINT" and attr.data_type == "INT":
            rows = [0] * n
            attr.data.foreach_get("value", rows)
            item["rows"] = rows
        for m in obj.modifiers:
            if m.type == "MESH_CACHE":
                item["caches"].append({"show_viewport": m.show_viewport, "show_render": m.show_render,
                                       "filepath": m.filepath,
                                       "resolved": os.path.normcase(os.path.realpath(bpy.path.abspath(m.filepath)))
                                       if m.filepath else ""})
        objects.append(item)
    out["objects"] = objects
    return out


def edit(change: dict) -> dict:
    """What a user can do without the add-on: open `src`, set one custom property of one Blender Scene, save as `dst`."""
    try:
        bpy.ops.wm.open_mainfile(filepath=change["src"], load_ui=False)
        bpy.data.scenes[change["scene"]][change["prop"]] = change["value"]
        state = bpy.ops.wm.save_as_mainfile(filepath=change["dst"])
        return {"dst": change["dst"], "finished": "FINISHED" in state, "error": ""}
    except Exception:  # noqa: BLE001
        return {"dst": change["dst"], "finished": False, "error": traceback.format_exc(limit=6)}


edits = [edit(c) for c in job.get("edits", [])]
results = []
for i, f in enumerate(job["files"]):
    try:
        results.append(read(f, i))
    except Exception:  # noqa: BLE001
        results.append({"path": f, "opened": False, "error": traceback.format_exc(limit=6)})
assert "asrp_blender" not in sys.modules, "the add-on was loaded into the reading process"
Path(job["result"]).write_text(json.dumps({"files": results, "edits": edits}, ensure_ascii=False), encoding="utf-8")
