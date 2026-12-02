"""Run INSIDE Blender, headless, WITHOUT the add-on (tests/test_c02_edit_document.py starts it): read saved .blend files
the way a second, independent process sees them.

    blender --background --factory-startup --python-exit-code 1 --python tests/blender_c02_edit_read.py -- <job.json>

job.json: {"result": <path>, "files": [<.blend path>, ...]}. The add-on is never imported here. Per file: whether it
opened; per Blender Scene its custom properties, and asrp_ref / asrp_document_id when stored as bpy.props-defined
string properties ("" when not; Blender 5 keeps those apart and a reader sees them only after defining the name); per
mesh object its name, Blender Scenes, asrp_* marks and Mesh Cache modifiers (switches and the file resolved).
"""

import json
import os
import sys
import traceback
from pathlib import Path

import bpy

job = json.loads(Path(sys.argv[sys.argv.index("--") + 1]).read_text(encoding="utf-8"))
REGISTERED = ("asrp_ref", "asrp_document_id", "asrp_first_save_owner")
for _name in REGISTERED:
    setattr(bpy.types.Scene, _name, bpy.props.StringProperty())


def plain(value):
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    if hasattr(value, "to_dict"):
        return {k: plain(v) for k, v in value.to_dict().items()}
    if hasattr(value, "to_list"):
        return [plain(v) for v in value.to_list()]
    return repr(value)


def read(path: str) -> dict:
    out = {"path": path, "opened": False, "error": ""}
    try:
        bpy.ops.wm.open_mainfile(filepath=path, load_ui=False)
    except Exception as exc:  # noqa: BLE001
        out["error"] = f"{type(exc).__name__}: {exc}"
        return out
    out["opened"] = True
    out["scenes"] = [{"name": s.name, "props": {k: plain(s[k]) for k in s.keys()},
                      "registered": {k: getattr(s, k) for k in REGISTERED}} for s in bpy.data.scenes]
    objects = []
    for obj in sorted(bpy.data.objects, key=lambda o: o.name):
        if obj.type != "MESH":
            continue
        me = obj.data
        objects.append({"name": obj.name, "scenes": sorted(s.name for s in obj.users_scene),
                        "marks": {k: plain(me[k]) for k in me.keys() if k.startswith("asrp_")},
                        "caches": [{"show_viewport": m.show_viewport, "show_render": m.show_render,
                                    "resolved": os.path.normcase(os.path.realpath(bpy.path.abspath(m.filepath)))
                                    if m.filepath else ""} for m in obj.modifiers if m.type == "MESH_CACHE"]})
    out["objects"] = objects
    return out


results = []
for f in job["files"]:
    try:
        results.append(read(f))
    except Exception:  # noqa: BLE001
        results.append({"path": f, "opened": False, "error": traceback.format_exc(limit=6)})
assert "asrp_blender" not in sys.modules, "the add-on was loaded into the reading process"
Path(job["result"]).write_text(json.dumps({"files": results}, ensure_ascii=False), encoding="utf-8")
