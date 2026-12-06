"""Run INSIDE Blender, headless (tests/test_c02_attach.py starts it): T-44 ticket 010 on the add-on itself.

    blender --background --factory-startup --python-exit-code 1 --python tests/blender_c02_attach.py -- <steps.json>

steps.json: {"result": <path>, "steps": [...]}. The steps run in order in one Blender session; each records what it
observed and the next step goes on whatever happened (an exception is recorded, never hidden). Every observation is
read back from Blender's own data (bpy.data meshes and objects, modifiers, the depsgraph's evaluated geometry) and
from the files a modifier points at, never from what the add-on says about itself. Steps:

    {"do": "open", "store", "revision", "store_id"}   bpy.ops.asrp.open_scene(store=, revision=, store_id=) (ticket 009)
    {"do": "attach", "results", "object_id", "surface_id", "layer", "fault"?}
                                                      bpy.ops.asrp.attach_result(results=, object_id=, surface_id=,
                                                      layer=); "fault" (optional) damages what the core's
                                                      `results export-playback` hands back (below)
    {"do": "frame", "frame"}                          scene.frame_set(frame)
    {"do": "save_playing"}                            checkpoint the current playing scene for this test session
    {"do": "restore_playing"}                         reload the checkpoint before the next isolated case
    {"do": "dump", "scene"?}                          the state of every object of the current (or named) scene
    {"do": "panel"}                                   draw every ASRP panel with a recording layout
    {"do": "bystander", "name"}                       an unrelated 3-vertex mesh object in the scene
    {"do": "swap_names", "a", "b"}                    swap the Blender names of the objects marked a and b
    {"do": "tamper", "object_id", "how", ...}         change the target mesh in one way (see TAMPER below)
    {"do": "move_to_scene", "object_id", "scene"}     move that object out of the current scene into another Blender
                                                      Scene (made if needed); the current scene keeps no instance
    {"do": "set_props", "values"}                     set these registered properties of the current scene (a starting
                                                      state another path of the add-on leaves, e.g. asrp_asset_run)
    {"do": "props", "names"}                          read these properties of the current scene
    {"do": "open_asset"}                              press Open asset (bpy.ops.asrp.open_asset)
    {"do": "run_motion"}                              press Run of step 3 (bpy.ops.asrp.run_motion), the picked motion
    {"do": "cancel_run"}                              press Cancel (bpy.ops.asrp.cancel_run)
    {"do": "cli", "args"}                             set-up: run this command line (not through the add-on); the word
                                                      <asset_scene> in it is replaced by scene.asrp_asset_scene
    {"do": "unregister"}                              asrp_blender.unregister(), as on quitting: no solver stays behind

An "attach" whose results is "only-child:<folder>" attaches the one sub-folder of <folder> (a run folder `asrp run`
named itself during this session).

Faults (spec section 6 step 1: the host checks what the core returns). While an "attach" with a fault runs, every
`results export-playback ... --out D` the add-on starts runs for real; when it has exited 0, D is damaged as named and,
where the fault says so, the stdout object's receipt_sha256 is recomputed so that only the deeper check can see it:

    other_layer        D and stdout replaced by a real export of the other layer (a whole, self-consistent export)
    frames             receipt absolute_frames shifted by one             (receipt_sha256 in stdout recomputed)
    seconds            receipt seconds doubled                            (recomputed)
    array_sha          receipt source_array_sha256 replaced               (recomputed)
    results_sha        receipt results_sha256 replaced                    (recomputed)
    receipt_digest     only stdout receipt_sha256 replaced
    pc2_start          PC2 header start 0.0 -> 1.0; receipt cache sha256 updated (recomputed)
    pc2_rate           PC2 header rate 1.0 -> 2.0; receipt cache sha256 updated (recomputed)
    pc2_counts_swapped PC2 header point count and sample count swapped (4 rows x 2 frames -> 2 x 4: same product,
                       same length); receipt cache sha256 updated (recomputed)
    pc2_version        PC2 header version 1 -> 2; receipt cache sha256 updated (recomputed)
    pc2_magic          PC2 header magic POINTCACHE2 -> POINTCACHE3; receipt cache sha256 updated (recomputed)
    pc2_length         PC2 loses its last row (12 bytes); receipt cache bytes and sha256 updated (recomputed)
    pc2_sha            one bit of the PC2's last float flipped; receipt untouched
    pc2_frames_swapped the PC2's two frames swapped (same header, same length); receipt untouched

"open" and "attach" also record every command line the add-on starts (subprocess.Popen) and how many faults hit.
"""

import json
import os
import struct
import subprocess
import sys
import tempfile
import traceback
import types
import uuid
from pathlib import Path

import bpy

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "blender_addon"))
import asrp_blender  # noqa: E402

spec = json.loads(Path(sys.argv[sys.argv.index("--") + 1]).read_text(encoding="utf-8"))
asrp_blender.register()

PC2_HEAD = "<12siiffi"


def sha(data: bytes) -> str:
    import hashlib
    return hashlib.sha256(data).hexdigest()


def canonical(value) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")


# --- watching what the add-on starts, and damaging what the core hands back --------------------------------------

_REAL_POPEN = subprocess.Popen
SPAWNED: list = []
FAULT = {"kind": None, "hits": 0, "damaged": []}


def _arg_after(args: list, flag: str):
    return args[args.index(flag) + 1] if flag in args and args.index(flag) + 1 < len(args) else None


def _patch_stdout(stdout, receipt_digest: str | None, replace: dict | None = None):
    """The stdout object with receipt_sha256 set to receipt_digest (or replaced wholesale by `replace`)."""
    if stdout is None:
        return stdout
    text = stdout.decode("utf-8") if isinstance(stdout, bytes) else stdout
    obj = replace if replace is not None else json.loads(text)
    if receipt_digest is not None:
        obj["receipt_sha256"] = receipt_digest
    new = json.dumps(obj) + "\n"
    return new.encode("utf-8") if isinstance(stdout, bytes) else new


def _damage(args: list, stdout):
    """Apply FAULT to the export folder of this finished `results export-playback`; return the stdout to hand on."""
    kind = FAULT["kind"]
    out = Path(_arg_after(args, "--out"))
    receipt_path, cache_path = out / "playback.json", out / "playback.pc2"
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    cache = bytearray(cache_path.read_bytes())
    FAULT["hits"] += 1
    FAULT["damaged"].append(out)

    def write_receipt():
        receipt_path.write_text(json.dumps(receipt), encoding="utf-8")
        return _patch_stdout(stdout, sha(canonical(receipt)))

    def write_cache_and_receipt():
        cache_path.write_bytes(bytes(cache))
        receipt["cache"] = dict(receipt["cache"], bytes=len(cache), sha256=sha(bytes(cache)))
        return write_receipt()

    if kind == "other_layer":
        layer = _arg_after(args, "--layer")
        other = "final" if layer == "physics" else "physics"
        tmp = Path(tempfile.mkdtemp(prefix="c02_fault_")) / "D"
        args2 = list(args)
        args2[args2.index("--layer") + 1] = other
        args2[args2.index("--out") + 1] = str(tmp)
        p = _REAL_POPEN(args2, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        so, se = p.communicate(timeout=600)
        if p.returncode != 0:
            raise RuntimeError(f"test fault set-up: the export of the other layer failed: {se!r}")
        receipt_path.write_bytes((tmp / "playback.json").read_bytes())
        cache_path.write_bytes((tmp / "playback.pc2").read_bytes())
        return _patch_stdout(stdout, None, replace=json.loads(so.decode("utf-8")))
    if kind == "frames":
        receipt["absolute_frames"] = [f + 1 for f in receipt["absolute_frames"]]
        return write_receipt()
    if kind == "seconds":
        receipt["seconds"] = [2.0 * s for s in receipt["seconds"]]
        return write_receipt()
    if kind == "array_sha":
        receipt["source_array_sha256"] = "f" * 64
        return write_receipt()
    if kind == "results_sha":
        receipt["results_sha256"] = "e" * 64
        return write_receipt()
    if kind == "receipt_digest":
        return _patch_stdout(stdout, "d" * 64)
    if kind in ("pc2_start", "pc2_rate"):
        magic, version, points, start, rate, samples = struct.unpack(PC2_HEAD, bytes(cache[:32]))
        if kind == "pc2_start":
            start = 1.0
        else:
            rate = 2.0
        cache[:32] = struct.pack(PC2_HEAD, magic, version, points, start, rate, samples)
        return write_cache_and_receipt()
    if kind in ("pc2_counts_swapped", "pc2_version", "pc2_magic"):
        magic, version, points, start, rate, samples = struct.unpack(PC2_HEAD, bytes(cache[:32]))
        if kind == "pc2_counts_swapped":
            if points == samples:
                raise RuntimeError(f"test fault set-up: {points} points and {samples} samples, a swap changes nothing")
            points, samples = samples, points
        elif kind == "pc2_version":
            version = 2
        else:
            magic = b"POINTCACHE3\0"
        size = len(cache)
        cache[:32] = struct.pack(PC2_HEAD, magic, version, points, start, rate, samples)
        assert len(cache) == size, (len(cache), size)
        return write_cache_and_receipt()
    if kind == "pc2_length":
        del cache[-12:]
        return write_cache_and_receipt()
    if kind == "pc2_sha":
        cache[-2] ^= 0x01
        cache_path.write_bytes(bytes(cache))
        return stdout
    if kind == "pc2_frames_swapped":
        points, samples = struct.unpack("<ii", bytes(cache[16:20]) + bytes(cache[28:32]))
        assert samples == 2, samples
        size = 12 * points
        cache[32:] = cache[32 + size:32 + 2 * size] + cache[32:32 + size]
        cache_path.write_bytes(bytes(cache))
        return stdout
    raise ValueError(f"unknown fault {kind!r}")


class _WatchedPopen(_REAL_POPEN):
    def __init__(self, args, *a, **k):
        self._asrp_args = [args] if isinstance(args, str) else [os.fsdecode(os.fspath(x)) for x in args]
        SPAWNED.append(list(self._asrp_args))
        self._asrp_done = False
        super().__init__(args, *a, **k)

    def _asrp_is_export(self) -> bool:
        a = self._asrp_args
        return "export-playback" in a and "--out" in a

    def _asrp_after(self, stdout):
        if self._asrp_done or FAULT["kind"] is None or not self._asrp_is_export() or self.returncode != 0:
            return stdout
        self._asrp_done = True
        return _damage(self._asrp_args, stdout)

    def communicate(self, *a, **k):
        self._asrp_in_communicate = True  # communicate() calls wait() itself: damage once, here, with the stdout
        try:
            out, err = super().communicate(*a, **k)
        finally:
            self._asrp_in_communicate = False
        return self._asrp_after(out), err

    def wait(self, *a, **k):
        code = super().wait(*a, **k)
        if not getattr(self, "_asrp_in_communicate", False):  # a caller that waits and reads the files itself
            self._asrp_after(None)
        return code


def press(call, fault=None) -> dict:
    """Run an operator with the watch on; FINISHED or the error it reported (bpy raises for a reported error).

    An export folder a fault damaged is renamed away afterwards (kept as <D>.damaged-<n>), so a later, fault-free
    request for the same stream finds its folder free; were it still in use by the scene, the dump would show it."""
    SPAWNED.clear()
    FAULT["kind"], FAULT["hits"], FAULT["damaged"] = fault, 0, []
    subprocess.Popen = _WatchedPopen
    try:
        state = call()
        out = {"finished": "FINISHED" in state, "state": sorted(state), "error": ""}
    except Exception as exc:  # noqa: BLE001  recorded, the test shows it
        out = {"finished": False, "state": [], "error": f"{type(exc).__name__}: {exc}"}
    finally:
        subprocess.Popen = _REAL_POPEN
        FAULT["kind"] = None
        for path in FAULT["damaged"]:
            if path.exists():
                path.rename(path.with_name(f"{path.name}.damaged-{uuid.uuid4().hex[:8]}"))
    out["spawned"], out["fault_hits"] = [list(x) for x in SPAWNED], FAULT["hits"]
    return out


# --- reading Blender's own data ----------------------------------------------------------------------------------


def plain(value):
    if hasattr(value, "to_dict"):
        return value.to_dict()
    if hasattr(value, "to_list"):
        return value.to_list()
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return repr(value)


def marks(idblock) -> dict:
    return {k: plain(idblock[k]) for k in idblock.keys() if k.startswith("asrp_")}


def f32_hex(values) -> str:
    return struct.pack(f"<{len(values)}f", *values).hex()


def file_state(path: str) -> dict:
    p = Path(bpy.path.abspath(path)) if path else None
    if p is None or not p.is_file():
        return {"path": str(p) if p else "", "exists": False}
    data = p.read_bytes()
    receipt = p.parent / "playback.json"
    out = {"path": str(p), "exists": True, "sha256": sha(data), "bytes": len(data),
           "hex": data.hex() if len(data) <= 4096 else None, "receipt": None, "receipt_raw_sha256": None}
    if receipt.is_file():
        raw = receipt.read_bytes()
        out["receipt_raw_sha256"] = sha(raw)
        try:
            out["receipt"] = json.loads(raw.decode("utf-8"))
        except ValueError:
            out["receipt"] = "<not json>"
    return out


MOD_PROPS = ("cache_format", "deform_mode", "time_mode", "play_mode", "frame_start", "frame_scale", "forward_axis",
             "up_axis", "interpolation", "show_viewport", "show_render", "factor")


def modifiers(obj) -> list:
    out = []
    for m in obj.modifiers:
        item = {"name": m.name, "type": m.type}
        if m.type == "MESH_CACHE":
            item.update({k: plain(getattr(m, k)) for k in MOD_PROPS if hasattr(m, k)})
            item["filepath"] = m.filepath
            item["file"] = file_state(m.filepath)
        out.append(item)
    return out


def animation(obj) -> list:
    ad = obj.animation_data
    if ad is None or ad.action is None:
        return []
    out = []
    fcurves = getattr(ad.action, "fcurves", None)
    if fcurves is None:  # layered actions (Blender 4.4+): walk layers / strips / channelbags
        fcurves = []
        for layer in getattr(ad.action, "layers", []):
            for strip in layer.strips:
                for bag in getattr(strip, "channelbags", []):
                    fcurves.extend(bag.fcurves)
    for fc in fcurves:
        out.append([fc.data_path, fc.array_index, [list(k.co) for k in fc.keyframe_points]])
    return sorted(out, key=lambda x: (x[0], x[1]))


def depsgraph():
    bpy.context.view_layer.update()
    return bpy.context.evaluated_depsgraph_get()


def mesh_state(obj, dg) -> dict:
    me = obj.data
    n = len(me.vertices)
    co = [0.0] * (3 * n)
    me.vertices.foreach_get("co", co)
    out = {"mesh_name": me.name, "marks": marks(me),
           "attributes": [{"name": a.name, "domain": a.domain, "data_type": a.data_type} for a in me.attributes],
           "vertex_count": n, "co_f32_hex": f32_hex(co), "polygons": [list(p.vertices) for p in me.polygons],
           "rows": None}
    attr = me.attributes.get("asrp_source_row")
    if attr is not None and attr.domain == "POINT" and attr.data_type == "INT":
        rows = [0] * n
        attr.data.foreach_get("value", rows)
        out["rows"] = rows
    ev = obj.evaluated_get(dg)
    em = ev.to_mesh()
    try:
        eco = [0.0] * (3 * len(em.vertices))
        em.vertices.foreach_get("co", eco)
        out["eval_local_f32_hex"] = f32_hex(eco)
        out["eval_polygons"] = [list(p.vertices) for p in em.polygons]
    finally:
        ev.to_mesh_clear()
    return out


def dump(scene_name=None) -> dict:
    """The current scene's state; for another scene, shown in the window for the read and switched back after."""
    current = bpy.context.scene
    if scene_name and bpy.data.scenes[scene_name] is not current:
        bpy.context.window.scene = bpy.data.scenes[scene_name]
        try:
            return dump()
        finally:
            bpy.context.window.scene = current
    scene = current
    dg = depsgraph()
    objects = []
    for obj in scene.objects:
        item = {"name": obj.name, "type": obj.type, "scenes": sorted(s.name for s in obj.users_scene),
                "matrix_world": [x for row in obj.matrix_world for x in row], "modifiers": modifiers(obj),
                "animation": animation(obj), "object_marks": marks(obj)}
        if obj.type == "MESH":
            item.update(mesh_state(obj, dg))
        objects.append(item)
    render = scene.render
    return {"scene": scene.name, "frame": scene.frame_current, "frame_start": scene.frame_start,
            "frame_end": scene.frame_end, "fps": render.fps, "fps_base": render.fps_base, "objects": objects}


def marked(object_id: str, scene=None) -> list:
    scene = scene or bpy.context.scene
    return [o for o in scene.objects if o.type == "MESH" and o.data.get("asrp_object_id") == object_id]


def the(object_id: str):
    found = marked(object_id)
    if len(found) != 1:
        raise RuntimeError(f"test set-up: {len(found)} objects of the scene are marked {object_id!r}")
    return found[0]


# --- the panels, drawn with a recording layout -------------------------------------------------------------------


class Rec:
    def __init__(self, log, parent=None):
        self.log, self.parent = log, parent
        self.enabled, self.alert, self.alignment, self.active, self.scale_y = True, False, "EXPAND", True, 1.0
        self.use_property_split = self.use_property_decorate = False

    def label(self, text="", **kw):
        self.log.append({"what": "label", "text": str(text)})

    def operator(self, idname, text="", **kw):
        op = types.SimpleNamespace()
        self.log.append({"what": "op", "idname": idname, "text": str(text or ""), "props": op,
                         "depress": bool(kw.get("depress", False))})
        return op

    def prop(self, data, name="", **kw):
        value = getattr(data, name, None) if name else None
        self.log.append({"what": "prop", "name": name, "text": str(kw.get("text") or ""),
                         "value": value if isinstance(value, (str, int, float, bool)) else None})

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


def panel() -> dict:
    out = {"texts": [], "ops": [], "props": [], "errors": {}}
    for name in sorted(n for n in dir(asrp_blender) if n.startswith("ASRP_PT_")):
        cls = getattr(asrp_blender, name)
        try:
            log = draw(cls)
        except Exception:  # noqa: BLE001
            out["errors"][name] = traceback.format_exc(limit=4)
            continue
        for r in log:
            if r["what"] in ("label", "op", "prop") and r["text"]:
                out["texts"].append({"panel": name, "text": r["text"]})
            if r["what"] == "op":
                out["ops"].append({"panel": name, "idname": r["idname"], "text": r["text"], "depress": r["depress"],
                                   "props": {k: plain(v) for k, v in vars(r["props"]).items()}})
            if r["what"] == "prop":
                out["props"].append({"panel": name, "name": r["name"], "text": r["text"], "value": r["value"]})
    return out


# --- changing the target mesh ------------------------------------------------------------------------------------


def rebuild(obj, faces) -> None:
    """Give the object a new mesh with the same rows (float32 coordinates, bit for bit), marks and asrp_source_row,
    but these polygons."""
    old = obj.data
    n = len(old.vertices)
    co = [0.0] * (3 * n)
    old.vertices.foreach_get("co", co)
    new = bpy.data.meshes.new(old.name + "_tampered")
    new.from_pydata([co[3 * i:3 * i + 3] for i in range(n)], [], faces)
    for k in old.keys():
        if k.startswith("asrp_"):
            new[k] = old[k]
    src = old.attributes.get("asrp_source_row")
    if src is not None:
        rows = [0] * n
        src.data.foreach_get("value", rows)
        attr = new.attributes.new("asrp_source_row", "INT", "POINT")
        attr.data.foreach_set("value", rows)
    obj.data = new


def tamper(step: dict) -> dict:
    obj = the(step["object_id"])
    me = obj.data
    how = step["how"]
    if how == "faces":
        rebuild(obj, step["faces"])
    elif how == "mark":
        me[step["key"]] = step["value"]
    elif how == "drop_rows":
        me.attributes.remove(me.attributes["asrp_source_row"])
    elif how == "rows_domain":
        n = len(me.polygons)
        me.attributes.remove(me.attributes["asrp_source_row"])
        attr = me.attributes.new("asrp_source_row", "INT", "FACE")
        attr.data.foreach_set("value", list(range(n)))
    elif how == "rows_values":
        me.attributes["asrp_source_row"].data.foreach_set("value", step["values"])
    elif how == "co":
        v = me.vertices[step["row"]]
        co = list(v.co)
        co[step["axis"]] = step["value"]
        v.co = co
    elif how == "swap_co":
        a, b = me.vertices[step["a"]], me.vertices[step["b"]]
        ca, cb = tuple(a.co), tuple(b.co)
        a.co, b.co = cb, ca
    else:
        raise ValueError(f"unknown tamper {how!r}")
    me.update()
    return {"object": obj.name}


# --- the steps ---------------------------------------------------------------------------------------------------


def playing_checkpoint(*, save: bool) -> dict:
    """Snapshot Blender's live state without the add-on's production save/load transformations."""
    path = Path(spec["result"]).with_name("playing.blend")
    handlers = bpy.app.handlers
    ref = asrp_blender.blend_ref
    asset = asrp_blender.asset
    if save:
        spec["playing_store"] = asset.open_store(bpy.context.scene)
        callbacks = [(handlers.save_pre, ref.save_pre), (handlers.save_post, ref.save_post),
                     (handlers.save_post_fail, ref.save_post_fail)]
    else:
        callbacks = [(handlers.load_post, asrp_blender.on_load_post)]
    positions = [registered.index(fn) for registered, fn in callbacks]
    for registered, fn in callbacks:
        registered.remove(fn)
    try:
        if save:
            result = bpy.ops.wm.save_as_mainfile(filepath=str(path), copy=True, relative_remap=False)
        else:
            result = bpy.ops.wm.open_mainfile(filepath=str(path), load_ui=False, use_scripts=False)
        assert result == {"FINISHED"}, result
    finally:
        for (registered, fn), index in zip(callbacks, positions, strict=True):
            registered.insert(index, fn)
    if not save:
        scene = bpy.context.scene
        # The store binding is session-local. A loaded file also has no evaluated transform for hidden landmarks yet.
        asset.set_open_store(scene, spec["playing_store"])
        landmarks = scene.asrp_asset_landmarks
        if landmarks is not None and landmarks.hide_viewport:
            landmarks.hide_viewport = False
            bpy.context.view_layer.update()
            landmarks.hide_viewport = True
            bpy.context.view_layer.update()
    return {}


def run(step: dict) -> dict:
    do = step["do"]
    scene = bpy.context.scene
    if do == "open":
        return press(lambda: bpy.ops.asrp.open_scene(store=step["store"], revision=step["revision"],
                                                     store_id=step["store_id"]))
    if do == "attach":
        results = step["results"]
        if results.startswith("only-child:"):
            [child] = [p for p in Path(results[len("only-child:"):]).iterdir() if p.is_dir()]
            results = str(child)
        return press(lambda: bpy.ops.asrp.attach_result(results=results, object_id=step["object_id"],
                                                        surface_id=step["surface_id"], layer=step["layer"]),
                     fault=step.get("fault"))
    if do == "open_asset":
        return press(lambda: bpy.ops.asrp.open_asset())
    if do == "run_motion":
        return press(lambda: bpy.ops.asrp.run_motion())
    if do == "cancel_run":
        return press(lambda: bpy.ops.asrp.cancel_run())
    if do == "cli":
        args = [a.replace("<asset_scene>", scene.asrp_asset_scene) for a in step["args"]]
        proc = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=1800)
        return {"args": args, "returncode": proc.returncode, "stdout": proc.stdout[-2000:], "stderr": proc.stderr[-2000:]}
    if do == "unregister":
        asrp_blender.unregister()
        return {}
    if do == "frame":
        scene.frame_set(int(step["frame"]))
        return {"frame": scene.frame_current}
    if do in ("save_playing", "restore_playing"):
        return playing_checkpoint(save=do == "save_playing")
    if do == "dump":
        return {"dump": dump(step.get("scene"))}
    if do == "panel":
        return panel()
    if do == "bystander":
        mesh = bpy.data.meshes.new(step["name"])
        mesh.from_pydata([(0.0, 0.0, 0.0), (0.25, 0.0, 0.0), (0.0, 0.25, 0.125)], [], [(0, 1, 2)])
        obj = bpy.data.objects.new(step["name"], mesh)
        bpy.context.collection.objects.link(obj)
        return {"name": obj.name}
    if do == "swap_names":
        a, b = the(step["a"]), the(step["b"])
        na, nb = a.name, b.name
        a.name = "__swap__"
        b.name = na
        a.name = nb
        return {"a": a.name, "b": b.name}
    if do == "tamper":
        return tamper(step)
    if do == "move_to_scene":
        obj = the(step["object_id"])
        other = bpy.data.scenes.get(step["scene"]) or bpy.data.scenes.new(step["scene"])
        other.collection.objects.link(obj)
        for col in list(obj.users_collection):
            if col is not other.collection:
                col.objects.unlink(obj)
        return {"object": obj.name, "scenes": sorted(s.name for s in obj.users_scene)}
    if do == "set_props":
        for name, value in step["values"].items():
            setattr(scene, name, value)
        return {"props": {name: plain(getattr(scene, name)) for name in step["values"]}}
    if do == "props":
        return {"props": {name: plain(getattr(scene, name)) for name in step["names"]}}
    raise ValueError(f"unknown step {do!r}")


results = []
for step in spec["steps"]:
    try:
        out = run(step)
    except Exception:  # noqa: BLE001  recorded, the test shows it
        out = {"exception": traceback.format_exc(limit=6)}
    out["do"] = step["do"]
    results.append(out)

Path(spec["result"]).write_text(json.dumps({"steps": results}, ensure_ascii=False), encoding="utf-8", newline="\n")
