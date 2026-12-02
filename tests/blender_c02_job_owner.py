"""Run INSIDE Blender, headless (tests/test_c02_job_owner.py starts it): T-44 ticket 016 on the add-on itself, a Run
whose result goes only to the file and binding that started it.

    blender --background --factory-startup --python-exit-code 1 --python tests/blender_c02_job_owner.py -- <steps.json>

steps.json: {"result": <path>, "steps": [...]}. The steps run in order in one Blender session; each records what it
observed and the next step goes on whatever happened (an exception is recorded, never hidden). The result file is
written again after every step, so a test that runs this script in the background can read how far it got. The add-on
is the repo's, registered before anything else (its handlers and its persistent timer function are those of a user's
Blender). Steps:

    {"do": "open", "store", "revision", "store_id"}   bpy.ops.asrp.open_scene(store=, revision=, store_id=) (ticket 009)
    {"do": "attach", "results", "object_id", "surface_id", "layer"}
                                                      bpy.ops.asrp.attach_result(...)                      (ticket 010)
                                                      ("results_from_hold": <dir> instead of "results": the run folder
                                                      the held command named in its barrier line)
    {"do": "new_scene", "name"} / {"do": "switch_scene", "name"}   make / show another Blender Scene in the window
    {"do": "frame", "frame"}                          scene.frame_set(frame)
    {"do": "save", "how", "filepath"?}                Blender's own save: "as" save_as_mainfile(filepath=), "save"
                                                      save_mainfile(), "copy" save_as_mainfile(filepath=, copy=True)
    {"do": "open_file", "filepath"}                   bpy.ops.wm.open_mainfile(filepath=, load_ui=False): the add-on's
                                                      load handlers run, as on File > Open
    {"do": "run", "trajectory", "runs_dir", "hold"?}  the panel's Run: scene.asrp_trajectory_path and asrp_runs_dir set,
                                                      asrp_scene_path left as it is (empty on a scene opened from a
                                                      store), then bpy.ops.asrp.run(). With "hold": {"dir", "stage"} the
                                                      next run command the add-on starts is held at that barrier stage
                                                      (below)
    {"do": "cancel"}                                  bpy.ops.asrp.cancel_run()
    {"do": "wait_hold", "dir"}                        call the timer function until the held command has written its
                                                      barrier line (or has ended); the line
    {"do": "release", "dir"} / {"do": "kill", "dir"}  let the held command go on / terminate it at the barrier
    {"do": "settle", "dir"?, "ticks"?}                with "dir": call the timer function until the held command has
                                                      ended; then up to "ticks" (default 30) more calls, 0.1 s apart,
                                                      stopping early when it returns None
    {"do": "wait_file", "path"} / {"do": "touch", "path"}   call the timer function until a file exists / create one
    {"do": "flip", "from_hold", "rel"}                flip the last byte of <run folder of the held command>/<rel>
    {"do": "plant", "store", "source", "dest", "owner"?, "job_id"?, "future"?, "record"?, "request_file"?}
                                                      a finished job of the current Scene (c02_job_hold.plant_job)
    {"do": "record", "store", "request_file", "run_dir"}   its complete record, naming run_dir
    {"do": "rename" | "flip_file" | "write_file" | "copy_file", ...}   plain file operations
    {"do": "link_copy"} / {"do": "share_mesh", "object_id"} / {"do": "remove_scene", "name"}   Blender's linked copy
                                                      of the Scene / another object using a marked mesh / remove a Scene
    {"do": "set_prop", "name", "value"} / {"do": "unregister"} / {"do": "register"}
    A "run" step's "hold" may be {"fail_start": true}: the run command's process cannot be created (FileNotFoundError).
    {"do": "set", "owner_id", "field", "value"}       the Physics setup's edit control of that parameter (as ticket
                                                      013's tests find it), then
    {"do": "apply"}                                   bpy.ops.asrp.apply_edits()                          (ticket 013)
    {"do": "memory"} / {"do": "dump"} / {"do": "panel"} / {"do": "sha", "path"} / {"do": "spawned"}   (below)

THE POLL. `bpy.app.timers` do not fire in --background, so the timer function of the add-on, `asrp_blender.tick()`, is
called from a loop here, as tools/check_panel.py does: it is what the persistent timer calls in a user's Blender. Every
call is followed by a "panel" record when it drew something new (the distinct texts seen while waiting are kept).

HOLDING A RUN. Every command line the add-on hands to subprocess.Popen is recorded (argv; for a run with --job, the
request file's bytes at the moment the process starts); each step's result lists the argvs started during it
("spawned_during"). The first run command after a "run" step with "hold" is
started as `<this Python> tests/c02_job_hold.py <dir> <stage> -- <the add-on's command line>`, with the add-on's own
pipes, so the real command runs unchanged under a parent that holds it at the stage (see that file).

"memory": bpy.data.filepath, is_dirty; per Blender Scene its custom properties and its bpy.props-defined properties
named asrp* and the names of its objects; per mesh its asrp_* marks; per Mesh Cache modifier its object, the object's
asrp_object_id, show_viewport, show_render, the file it points at (real path, case-folded), that file's sha256 and the
receipt playback.json beside it. "dump": the current scene's frame and, per mesh object, the float32 bytes of its
evaluated local coordinates. "panel": every ASRP_PT_* panel drawn with a recording layout: its texts, and the texts
longer than 34 characters.
"""

import hashlib
import json
import os
import struct
import subprocess
import sys
import time
import traceback
import types
from pathlib import Path

import bpy

REPO = Path(__file__).resolve().parents[1]
SHIM = REPO / "tests" / "c02_job_hold.py"
sys.path.insert(0, str(REPO / "blender_addon"))
import asrp_blender  # noqa: E402

spec = json.loads(Path(sys.argv[sys.argv.index("--") + 1]).read_text(encoding="utf-8"))
asrp_blender.register()

LABEL_MAX = 34
TICK_S = 0.1
WAIT_S = 600.0
NOT_A_CONTROL = {"owner_id", "field", "entity_id", "unit", "source", "note", "editable", "kind"}


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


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


def marks(idblock) -> dict:
    return {k: plain(idblock[k]) for k in idblock.keys() if k.startswith("asrp_")}


def real(path: str) -> str:
    return os.path.normcase(os.path.realpath(bpy.path.abspath(path))) if path else ""


# --- watching what the add-on starts --------------------------------------------------------------------------------

_REAL_POPEN = subprocess.Popen
SPAWNED: list = []
HOLD: dict = {"armed": None}
HELD: set = set()  # hold folders a run command was actually started under; waiting on any other ends at once


sys.path.insert(0, str(REPO / "tests"))
import c02_job_hold as hold_tools  # noqa: E402
from c02_job_hold import command_index  # noqa: E402  the one rule for where the core's command word is


def _arg_after(argv: list, flag: str):
    return argv[argv.index(flag) + 1] if flag in argv and argv.index(flag) + 1 < len(argv) else None


class Watched(_REAL_POPEN):
    def __init__(self, args, *a, **k):
        argv = [os.fspath(x) for x in args] if isinstance(args, (list, tuple)) else [os.fspath(args)]
        c = command_index(argv)
        rec = {"argv": argv, "run": c is not None and argv[c] == "run", "held": None}
        if rec["run"]:
            job = _arg_after(argv, "--job")
            rec["job_file"] = job
            if job and job != "-" and Path(job).is_file():
                rec["request_text"] = Path(job).read_bytes().decode("utf-8", "replace")
            if HOLD["armed"] and HOLD["armed"].get("fail_start"):  # the process cannot be started (as a missing uv)
                HOLD["armed"] = None
                SPAWNED.append(rec)
                raise FileNotFoundError(2, "stand-in: the run command cannot be started")
            if HOLD["armed"]:
                hold, HOLD["armed"] = HOLD["armed"], None
                rec["held"] = hold["dir"]
                HELD.add(hold["dir"])
                args = [sys.executable, "-B", str(SHIM), hold["dir"], hold["stage"], "--", *argv]
        if c is not None and argv[c:c + 2] == ["jobs", "list"] and FAULT["jobs_list"]:
            rec["faulted"] = FAULT["jobs_list"]
            args = [sys.executable, "-c", JOBS_LIST_STAND_IN[FAULT["jobs_list"]]]  # the core is not asked
        SPAWNED.append(rec)
        super().__init__(args, *a, **k)


FAULT: dict = {"jobs_list": None}
LONG_WORDS = " ".join(f"QQQ{i:02d}" for i in range(60))  # a long error text whose drawn lines can be counted
JOBS_LIST_STAND_IN = {
    # the listing fails: one JSON error object on stderr, exit 1 (spec section 2's error shape)
    "fail": "import sys; sys.stderr.write('{\"code\":\"io\",\"message\":\"stand-in: the job list failed\",\"at\":null,"
            "\"expected\":null,\"actual\":null}\\n'); sys.exit(1)",
    # the listing answers, but holds no job at all
    "empty": "import sys; sys.stdout.write('{\"jobs\":[],\"unreadable\":[]}\\n')",
    # the listing fails with a long message
    "long": "import sys; sys.stderr.write('{\"code\":\"io\",\"message\":\"" + LONG_WORDS + "\",\"at\":null,"
            "\"expected\":null,\"actual\":null}\\n'); sys.exit(1)",
}


class EqRaises:
    """A frame_change_post handler that does nothing when called but raises when compared: any membership test on Blender's
    handler list made after it was appended raises TypeError (an injection through Blender's own handler list)."""

    def __call__(self, *args):
        return None

    def __eq__(self, other):
        raise TypeError("stand-in: a handler that cannot be compared")

    __hash__ = object.__hash__


subprocess.Popen = Watched


# --- the panels, drawn with a recording layout ---------------------------------------------------------------------


class Rec:
    def __init__(self, log, parent=None):
        self.log, self.parent = log, parent
        self.enabled, self.alert, self.alignment, self.active, self.scale_y = True, False, "EXPAND", True, 1.0
        self.use_property_split = self.use_property_decorate = False

    def label(self, text="", **kw):
        self.log.append({"what": "label", "text": str(text)})

    def operator(self, idname, text="", **kw):
        op = types.SimpleNamespace()
        self.log.append({"what": "op", "idname": idname, "text": str(text or ""), "props": op, "rec": self})
        return op

    def drawn_enabled(self) -> bool:
        """The layout and every layout it sits in are enabled (read after the panel has drawn)."""
        node = self
        while node is not None:
            if not node.enabled:
                return False
            node = node.parent
        return True

    def prop(self, data, name="", **kw):
        self.log.append({"what": "prop", "data": data, "name": name, "text": str(kw.get("text") or "")})

    def progress(self, factor=0.0, text="", **kw):
        self.log.append({"what": "label", "text": str(text)})

    def row(self, **kw):
        return Rec(self.log, self)

    split = column = box = row

    def __getattr__(self, name):  # separator, template_*, ...: draws no row
        def make(*args, **kw):
            return Rec(self.log, self)
        return make


def draw(cls) -> list:
    log = []
    me = types.SimpleNamespace(layout=Rec(log), bl_label=getattr(cls, "bl_label", ""))
    for name, fn in vars(cls).items():
        if callable(fn) and name not in ("draw", "poll", "draw_header"):
            setattr(me, name, types.MethodType(fn, me))
    cls.draw(me, bpy.context)
    return log


def panel_classes() -> dict:
    return {n: getattr(asrp_blender, n) for n in sorted(dir(asrp_blender)) if n.startswith("ASRP_PT_")}


def panel() -> dict:
    out = {"texts": [], "too_long": [], "errors": {}, "ops": []}
    for name, cls in panel_classes().items():
        try:
            log = draw(cls)
        except Exception:  # noqa: BLE001
            out["errors"][name] = traceback.format_exc(limit=4)
            continue
        for r in log:
            if r["what"] == "op":
                out["ops"].append([name, r["idname"], r["text"], r["rec"].drawn_enabled()])
            if r["what"] in ("label", "op", "prop") and r["text"].strip():
                out["texts"].append([name, r["text"]])
                if len(r["text"].rstrip()) > LABEL_MAX:
                    out["too_long"].append([name, r["text"]])
    return out


# --- Physics setup's edit controls (as tests/blender_c02_edit_document.py, ticket 013, finds them) ----------------


def under_setup(name: str, classes: dict) -> bool:
    seen = set()
    while name and name not in seen:
        if name == "ASRP_PT_setup":
            return True
        seen.add(name)
        cls = classes.get(name)
        name = getattr(cls, "bl_parent_id", "") if cls is not None else ""
    return False


def _str_attr(data, key):
    try:
        value = getattr(data, key)
    except Exception:  # noqa: BLE001
        return None
    return value if isinstance(value, str) else None


def set_control(step: dict) -> dict:
    classes, hits = panel_classes(), []
    for name, cls in classes.items():
        if not under_setup(name, classes):
            continue
        for r in draw(cls):
            if r["what"] != "prop" or r["name"] in NOT_A_CONTROL or r["data"] is None:
                continue
            if (_str_attr(r["data"], "owner_id"), _str_attr(r["data"], "field")) == (step["owner_id"], step["field"]):
                hits.append((r["data"], r["name"]))
    if len(hits) != 1:
        raise RuntimeError(f"Physics setup draws {len(hits)} edit controls of {step['owner_id']} {step['field']}, not one")
    data, name = hits[0]
    prop = data.bl_rna.properties[name]
    value = step["value"]
    if prop.type == "FLOAT":
        setattr(data, name, float(value))
    elif prop.type == "STRING":
        setattr(data, name, repr(value))
    else:
        raise TypeError(f"the control {name} is a {prop.type} property")
    return {"now": plain(getattr(data, name))}


# --- reading Blender's own data -------------------------------------------------------------------------------------


def receipt_of(path: str):
    if not path:
        return None
    pb = Path(bpy.path.abspath(path)).parent / "playback.json"
    if not pb.is_file():
        return None
    try:
        return json.loads(pb.read_bytes().decode("utf-8"))
    except ValueError:
        return "<not json>"


def cache_modifiers() -> list:
    out = []
    for obj in sorted(bpy.data.objects, key=lambda o: o.name):
        for m in obj.modifiers:
            if m.type == "MESH_CACHE":
                file = real(m.filepath)
                data = Path(file).read_bytes() if file and Path(file).is_file() else None
                out.append({"object": obj.name, "scenes": sorted(s.name for s in obj.users_scene),
                            "object_id": obj.data.get("asrp_object_id") if obj.type == "MESH" else None,
                            "name": m.name, "show_viewport": m.show_viewport, "show_render": m.show_render,
                            "file": file, "file_sha256": sha(data) if data is not None else None,
                            "receipt": receipt_of(m.filepath)})
    return out


def rna_value(value):
    if isinstance(value, bpy.types.bpy_prop_collection):
        return [{p.identifier: rna_value(getattr(item, p.identifier)) for p in item.bl_rna.properties
                 if p.identifier != "rna_type"} for item in value]
    return plain(value)


def scene_props(s) -> dict:
    out = {k: plain(s[k]) for k in s.keys() if k.startswith("asrp")}
    for p in s.bl_rna.properties:
        if p.identifier.startswith("asrp") and p.identifier not in out:
            try:
                out[p.identifier] = rna_value(getattr(s, p.identifier))
            except Exception:  # noqa: BLE001
                out[p.identifier] = "<unreadable>"
    return out


def memory() -> dict:
    return {"filepath": bpy.data.filepath, "dirty": bool(bpy.data.is_dirty), "current_scene": bpy.context.scene.name,
            "scenes": [{"name": s.name, "props": scene_props(s), "objects": sorted(o.name for o in s.objects)}
                       for s in sorted(bpy.data.scenes, key=lambda s: s.name)],
            "meshes": {m.name: marks(m) for m in sorted(bpy.data.meshes, key=lambda m: m.name)
                       if any(k.startswith("asrp_") for k in m.keys())},
            "modifiers": cache_modifiers()}


def dump() -> dict:
    scene = bpy.context.scene
    bpy.context.view_layer.update()
    dg = bpy.context.evaluated_depsgraph_get()
    objects = []
    for obj in sorted(scene.objects, key=lambda o: o.name):
        if obj.type != "MESH":
            continue
        ev = obj.evaluated_get(dg)
        em = ev.to_mesh()
        try:
            co = [0.0] * (3 * len(em.vertices))
            em.vertices.foreach_get("co", co)
        finally:
            ev.to_mesh_clear()
        objects.append({"name": obj.name, "object_id": obj.data.get("asrp_object_id"),
                        "eval_local_f32_hex": struct.pack(f"<{len(co)}f", *co).hex()})
    return {"scene": scene.name, "frame": scene.frame_current, "objects": objects}


# --- steps ----------------------------------------------------------------------------------------------------------


def press(call) -> dict:
    try:
        state = call()
        return {"finished": "FINISHED" in state, "state": sorted(state), "error": ""}
    except Exception as exc:  # noqa: BLE001  recorded, the test shows it
        return {"finished": False, "state": [], "error": f"{type(exc).__name__}: {exc}"}


def poll_until(done, limit=WAIT_S, after=None) -> dict:
    """Call the timer function until done() is true; the distinct panel texts seen on the way, the last return."""
    seen, t0, last = [], time.monotonic(), "not called"
    while True:
        try:
            last = repr(asrp_blender.tick())
        except Exception:  # noqa: BLE001
            last = "raised: " + traceback.format_exc(limit=3)
        texts = [t for _, t in panel()["texts"]]
        for t in texts:
            if t not in seen:
                seen.append(t)
        if done() or (after and after()):
            return {"seen": seen, "last_tick": last, "timed_out": False}
        if time.monotonic() - t0 > limit:
            return {"seen": seen, "last_tick": last, "timed_out": True}
        time.sleep(TICK_S)


def settle(step: dict) -> dict:
    out = {}
    if step.get("dir") and step["dir"] not in HELD:
        out.update(wait={"seen": [], "last_tick": "no run was held", "timed_out": False}, exit=None)
    elif step.get("dir"):
        exit_file = Path(step["dir"]) / "exit.json"
        out["wait"] = poll_until(exit_file.is_file)
        out["exit"] = json.loads(exit_file.read_text(encoding="utf-8")) if exit_file.is_file() else None
    seen, calls, last = [], 0, None
    for _ in range(int(step.get("ticks", 30))):
        calls += 1
        try:
            last = asrp_blender.tick()
        except Exception:  # noqa: BLE001
            last = "raised: " + traceback.format_exc(limit=3)
        for _, t in panel()["texts"]:
            if t not in seen:
                seen.append(t)
        if last is None:
            break
        time.sleep(TICK_S)
    out.update(calls=calls, last_tick=repr(last), seen=seen)
    return out


def scene_value(scene, name):
    if name in scene.keys():
        return plain(scene[name])
    value = getattr(scene, name, None)
    return value if value not in ("", None) else None


def plant(step: dict) -> dict:
    """A finished job of the CURRENT Blender Scene (its document, binding, U, R; owner the open file's resolved path, or
    null with "owner": "none"), built from a real run folder by tests/c02_job_hold.plant_job."""
    import uuid

    scene = bpy.context.scene
    ref = json.loads(scene_value(scene, "asrp_ref"))
    source = Path(step["source"])
    owner = None if step.get("owner") == "none" else os.path.realpath(bpy.data.filepath)
    request = {"job_id": step.get("job_id") or str(uuid.uuid4()), "document_id": scene_value(scene, "asrp_document_id"),
               "owner_file": owner, "binding_id": ref["binding_id"], "store_id": ref["store_id"],
               "revision": step.get("revision") or ref["revision"], "session_id": None, "parent_state_id": None,
               "trajectory_sha256": hold_tools.sha((source / "trajectory.json").read_bytes()), "target": "files"}
    out = hold_tools.plant_job(Path(step["store"]), source, Path(step["dest"]), request, future=bool(step.get("future")),
                               record=step.get("record", True))
    if step.get("request_file"):
        Path(step["request_file"]).write_text(json.dumps(request), encoding="utf-8")
    out["request"] = request
    return out


def run_step(step: dict) -> dict:
    sc = bpy.context.scene
    sc.asrp_trajectory_path = step["trajectory"]
    sc.asrp_runs_dir = step["runs_dir"]
    if "scene" in step:  # only the stand-in check of this script's own mechanism sets a typed scene file
        sc.asrp_scene_path = step["scene"]
    HOLD["armed"] = step.get("hold")
    before = len(SPAWNED)
    out = press(lambda: bpy.ops.asrp.run())
    out["spawned"] = [r for r in SPAWNED[before:]]
    out["hold_used"] = HOLD["armed"] is None and step.get("hold") is not None
    HOLD["armed"] = None
    return out


def save(step: dict) -> dict:
    how = step["how"]
    if how == "as":
        out = press(lambda: bpy.ops.wm.save_as_mainfile(filepath=step["filepath"]))
    elif how == "save":
        out = press(lambda: bpy.ops.wm.save_mainfile())
    elif how == "copy":
        out = press(lambda: bpy.ops.wm.save_as_mainfile(filepath=step["filepath"], copy=True))
    else:
        raise ValueError(f"unknown save {how!r}")
    out["memory"] = memory()
    return out


def run(step: dict) -> dict:
    do = step["do"]
    if do == "open":
        return press(lambda: bpy.ops.asrp.open_scene(store=step["store"], revision=step["revision"],
                                                     store_id=step["store_id"]))
    if do == "attach":
        results = step.get("results")
        if step.get("results_from_hold"):  # the run folder the held command named at its barrier (run_started)
            line = Path(step["results_from_hold"]) / "reached.json"
            results = json.loads(line.read_text(encoding="utf-8"))["path"] if line.is_file() else ""
        out = press(lambda: bpy.ops.asrp.attach_result(results=results, object_id=step["object_id"],
                                                       surface_id=step["surface_id"], layer=step["layer"]))
        out["results"] = results
        return out
    if do == "new_scene":
        bpy.context.window.scene = bpy.data.scenes.new(step["name"])
        return {"scene": bpy.context.scene.name}
    if do == "switch_scene":
        bpy.context.window.scene = bpy.data.scenes[step["name"]]
        return {"scene": bpy.context.scene.name}
    if do == "frame":
        bpy.context.scene.frame_set(int(step["frame"]))
        return {"frame": bpy.context.scene.frame_current}
    if do == "save":
        return save(step)
    if do == "open_file":
        out = press(lambda: bpy.ops.wm.open_mainfile(filepath=step["filepath"], load_ui=False))
        out["memory"] = memory()
        return out
    if do == "run":
        return run_step(step)
    if do == "cancel":
        return press(lambda: bpy.ops.asrp.cancel_run())
    if do == "wait_hold":
        folder = Path(step["dir"])
        if step["dir"] not in HELD:
            return {"seen": [], "last_tick": "no run was held", "timed_out": False, "line": None, "exit": None,
                    "not_held": True}
        out = poll_until(lambda: (folder / "reached.json").is_file(), after=lambda: (folder / "exit.json").is_file())
        out["line"] = json.loads((folder / "reached.json").read_text(encoding="utf-8")) \
            if (folder / "reached.json").is_file() else None
        out["exit"] = json.loads((folder / "exit.json").read_text(encoding="utf-8")) \
            if (folder / "exit.json").is_file() else None
        return out
    if do in ("release", "kill"):
        (Path(step["dir"]) / do).write_bytes(b"")
        return {}
    if do == "settle":
        return settle(step)
    if do == "wait_file":
        return poll_until(Path(step["path"]).is_file)
    if do == "touch":
        Path(step["path"]).write_bytes(b"")
        return {}
    if do == "flip":  # damage one byte (same size) of a file in the run folder the held command named
        line = json.loads((Path(step["from_hold"]) / "reached.json").read_text(encoding="utf-8"))
        target = Path(line["path"]) / step["rel"]
        data = bytearray(target.read_bytes())
        data[-1] ^= 0x01
        target.write_bytes(bytes(data))
        return {"flipped": str(target)}
    if do == "plant":
        return plant(step)
    if do == "record":  # a complete record naming a run folder planted earlier (moved: "run_dir")
        req = json.loads(Path(step["request_file"]).read_text(encoding="utf-8"))
        data = (Path(step["run_dir"]) / "results.json").read_bytes()
        return {"record": str(hold_tools.write_record(Path(step["store"]), req, Path(step["run_dir"]),
                                                       hold_tools.sha(data)))}
    if do == "rename":
        os.replace(step["src"], step["dst"])
        return {}
    if do == "flip_file":
        target = Path(step["path"])
        data = bytearray(target.read_bytes())
        data[-1] ^= 0x01
        target.write_bytes(bytes(data))
        return {}
    if do == "write_file":
        Path(step["path"]).parent.mkdir(parents=True, exist_ok=True)
        Path(step["path"]).write_bytes(step["text"].encode("utf-8"))
        return {}
    if do == "copy_file":
        import shutil
        shutil.copyfile(step["src"], step["dst"])
        return {}
    if do == "link_copy":  # Blender's own linked copy of the current Scene; the window goes back to the original
        original = bpy.context.window.scene
        out = press(lambda: bpy.ops.scene.new(type="LINK_COPY"))
        out["copy"] = bpy.context.window.scene.name
        bpy.context.window.scene = original
        return out
    if do == "scene_copy":  # Blender's own copy of the current Scene ("FULL_COPY" / "LINK_COPY"), optionally renamed
        original = bpy.context.window.scene
        out = press(lambda: bpy.ops.scene.new(type=step.get("type", "FULL_COPY")))
        copy = bpy.context.window.scene
        if step.get("rename"):
            copy.name = step["rename"]
        out.update(copy=copy.name, order=[s.name for s in bpy.data.scenes])
        if not step.get("stay"):
            bpy.context.window.scene = original
        return out
    if do == "drop_ref_field":  # the current Scene's asrp_ref with one field removed, written back where it is kept
        scene = bpy.context.scene
        ref = json.loads(scene_value(scene, "asrp_ref"))
        ref.pop(step["field"], None)
        text = json.dumps(ref)
        if "asrp_ref" in scene.keys():
            scene["asrp_ref"] = text
        else:
            scene.asrp_ref = text
        return {"ref": ref}
    if do == "set_custom":  # a custom property of the current Scene, whatever the add-on registers
        bpy.context.scene[step["name"]] = step["value"]
        return {}
    if do == "fault":
        FAULT["jobs_list"] = step.get("jobs_list")
        return {}
    if do == "arm_eq":
        bpy.app.handlers.frame_change_post.append(EqRaises())
        return {}
    if do == "disarm_eq":
        handlers = bpy.app.handlers.frame_change_post
        for h in [h for h in list(handlers) if type(h) is EqRaises]:
            for i in range(len(handlers)):
                if handlers[i] is h:
                    del handlers[i]
                    break
        return {}
    if do == "raw_start":  # a run session started WITHOUT the product's Run (ruling 102b): the session object directly
        sess = asrp_blender.SESSION
        Path(step["runs_dir"]).mkdir(parents=True, exist_ok=True)
        HOLD["armed"] = step.get("hold")
        before = len(SPAWNED)
        try:
            sess.start(step["scene"], step["trajectory"], step["runs_dir"], "raw")
            out = {"started": True}
        except Exception as exc:  # noqa: BLE001
            out = {"started": False, "error": f"{type(exc).__name__}: {exc}"}
        HOLD["armed"] = None
        out["spawned"] = SPAWNED[before:]
        return out
    if do == "share_mesh":  # another object in the Scene that uses the mesh of the object marked object_id
        scene = bpy.context.scene
        [obj] = [o for o in scene.objects if o.type == "MESH" and o.data.get("asrp_object_id") == step["object_id"]]
        other = bpy.data.objects.new("shares " + obj.name, obj.data)
        scene.collection.objects.link(other)
        return {"object": other.name, "users": obj.data.users}
    if do == "remove_scene":
        bpy.data.scenes.remove(bpy.data.scenes[step["name"]])
        return {}
    if do == "set_prop":  # a Scene property, custom or bpy.props-defined
        scene = bpy.context.scene
        if step["name"] in scene.keys():
            scene[step["name"]] = step["value"]
        else:
            setattr(scene, step["name"], step["value"])
        return {}
    if do == "unregister":
        asrp_blender.unregister()
        return {}
    if do == "register":
        asrp_blender.register()
        return {}
    if do == "set":
        return set_control(step)
    if do == "apply":
        return press(lambda: bpy.ops.asrp.apply_edits())
    if do == "memory":
        return {"memory": memory()}
    if do == "dump":
        return {"dump": dump()}
    if do == "panel":
        return {"panel": panel()}
    if do == "sha":
        p = Path(step["path"])
        return {"exists": p.is_file(), "sha256": sha(p.read_bytes()) if p.is_file() else None}
    if do == "spawned":
        return {"spawned": SPAWNED}
    raise ValueError(f"unknown step {do!r}")


results = []
for step in spec["steps"]:
    first = len(SPAWNED)
    try:
        out = run(step)
    except Exception:  # noqa: BLE001  recorded, the test shows it
        out = {"exception": traceback.format_exc(limit=6)}
    out["do"] = step["do"]
    out["spawned_during"] = [r["argv"] for r in SPAWNED[first:]]  # every command the add-on started in this step
    results.append(out)
    Path(spec["result"]).write_text(json.dumps({"steps": results}, ensure_ascii=False, default=repr), encoding="utf-8")
