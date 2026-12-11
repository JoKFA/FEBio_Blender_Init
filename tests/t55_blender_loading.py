"""Run by tests/test_t55_playback.py inside `blender --background --factory-startup` (never with a window).

The core is replaced by a fake `loading.core_json` that writes the export folder this script chooses, so each flaw of
the receipt or the PC2 file is made alone, with every other digest consistent. Expected values come from the page
(store-and-results-interface.md section 4 for the reference digest, 2.6 for the receipt) and from the input built here.
It prints one line `RESULT:<json>`; the pytest file judges it.
"""

import hashlib
import json
import math
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

import bpy

REPO = Path(sys.argv[sys.argv.index("--") + 1])
sys.path.insert(0, str(REPO / "blender_addon"))
import asrp_blender  # noqa: E402
from asrp_blender import cache_binding, loading  # noqa: E402

ROWS = [[0.0, 0.0, 0.0], [10.0, 0.0, 0.0], [0.0, 10.0, 0.0], [10.0, 10.0, 0.0]]
FACES = [[0, 1, 2], [1, 3, 2]]
INSPECTED = {"subject": {"kind": "session_state"}}
DIGEST = hashlib.sha256(json.dumps(INSPECTED, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def reference(rows, faces) -> str:
    """Section 4: ASRP-REST-1, NUL, u64 count, xyz as f64, u64 face count, per face u64 corners and u64 rows."""
    raw = b"ASRP-REST-1\0" + struct.pack("<Q", len(rows))
    for r in rows:
        raw += struct.pack("<3d", *r)
    raw += struct.pack("<Q", len(faces))
    for f in faces:
        raw += struct.pack(f"<{len(f) + 1}Q", len(f), *f)
    return sha(raw)


def pc2(points=4, samples=3, version=1, start=0.0, rate=1.0, nan=False) -> bytes:
    body = [float(i) for i in range(points * samples * 3)]
    if nan:
        body[5] = math.nan
    return struct.pack("<12siiffi", b"POINTCACHE2\0", version, points, start, rate, samples) + struct.pack(
        f"<{len(body)}f", *body)


def build(folder: Path, *, raw_receipt: bytes | None = None, receipt=None, cache=None, data=None, frames=(0, 1, 2)):
    """Write playback.json and its cache; every digest consistent unless a mutation says otherwise."""
    folder.mkdir(parents=True)
    data = pc2(samples=len(frames)) if data is None else data
    (folder / "playback_final.pc2").write_bytes(data)
    rec = {"format": "asrp-playback/2", "results_sha256": DIGEST, "object_id": "o", "surface_id": "s", "layer": "final",
           "fps": 30.0, "vertices_mm": ROWS, "faces": FACES, "reference_sha256": reference(ROWS, FACES),
           "absolute_frames": list(frames),
           "cache": {"format": "pc2/1", "path": "playback_final.pc2", "bytes": len(data), "sha256": sha(data)}}
    if cache:
        rec["cache"].update(cache)
    if receipt:
        rec.update(receipt)
    raw = raw_receipt if raw_receipt is not None else json.dumps(rec).encode()
    (folder / "playback.json").write_bytes(raw)
    return {"receipt_sha256": sha(raw), "results_sha256": DIGEST}, rec


PLAN = {"how": None}  # what the fake core writes for the next export
EXPORT_ARGS = []


def fake_core(*args):
    if args[:2] == ("results", "inspect"):
        return INSPECTED
    EXPORT_ARGS.append(list(args))
    done, _ = build(Path(args[args.index("--out") + 1]), **PLAN["how"])
    return done


def state():
    tmp = {p.name for p in Path(tempfile.gettempdir()).glob("asrp_preview_*")}
    return {"objects": sorted(bpy.data.objects.keys()), "meshes": sorted(bpy.data.meshes.keys()),
            "folders": sorted(str(f) for f in loading.FOLDERS), "tmp": sorted(tmp)}


def load():
    return loading.load_manifest(bpy.context, "results.json", "o", "s", "final")


def refuse(how) -> dict:
    PLAN["how"] = how
    before = state()
    try:
        load()
        return {"refused": False, "unchanged": state() == before, "error": ""}
    except Exception as exc:  # noqa: BLE001 - the verdict is which one, judged by the pytest file
        return {"refused": isinstance(exc, cache_binding.AttachRefused), "type": type(exc).__name__,
                "error": str(exc), "unchanged": state() == before}


def operator(name: str, **kw) -> str:
    try:
        return sorted(getattr(bpy.ops.asrp, name)(**kw))[0]
    except RuntimeError:  # an operator that reports an ERROR raises in a script: it was cancelled
        return "CANCELLED"


def main() -> dict:
    asrp_blender.register()
    loading.core_json = fake_core
    out = {}
    # S8: a second load must not delete the first preview's live cache
    PLAN["how"] = {}
    first = load()
    a_folder = Path(first[loading.PREVIEW_MARK])
    a_cache = a_folder / "playback_final.pc2"
    loading.FOLDERS.discard(a_folder.parent)
    loading.FOLDERS.add(Path(str(a_folder.parent).upper()))  # the same folder in another spelling (Windows is case blind)
    stray = bpy.data.objects.new("stray", None)
    stray[loading.PREVIEW_MARK] = 5  # a mark that is not a string must not break the load
    second = load()
    b_folder = Path(second[loading.PREVIEW_MARK])
    out["second_load"] = {"a_cache_survives": a_cache.is_file(), "a_folder_survives": a_folder.is_dir(),
                          "b_cache_survives": (b_folder / "playback_final.pc2").is_file(), "a_object_alive": first.name in bpy.data.objects,
                          "pin_args": [a[a.index("--expect-sha256") + 1] for a in EXPORT_ARGS if "--expect-sha256" in a],
                          "digest": DIGEST}
    bpy.data.objects.remove(first)  # the preview's object is gone: its folder goes at the next load
    third = load()
    out["after_delete"] = {"a_folder_removed": not a_folder.exists(), "b_folder_survives": b_folder.is_dir(),
                           "third_folder_exists": Path(third[loading.PREVIEW_MARK]).is_dir()}
    # S9: each flaw alone
    flawed = {
        "receipt_is_a_list": {"raw_receipt": b"[]"},
        "wrong_format": {"receipt": {"format": "asrp-playback/1"}},
        "vertices_changed_one_row": {"receipt": {"vertices_mm": [ROWS[0], [11.0, 0.0, 0.0], *ROWS[2:]]}},
        "frames_out_of_order": {"frames": (0, 2, 1)},
        "frames_is_true": {"frames": (True,), "data": pc2(samples=1)},
        "frames_is_none": {"frames": (None,), "data": pc2(samples=1)},
        "cache_format_other": {"cache": {"format": "pc2/2"}},
        "bytes_off_by_one": {"cache": {"bytes": len(pc2()) + 1}},
        "pc2_start_10": {"data": pc2(start=10.0)},
        "pc2_rate_2": {"data": pc2(rate=2.0)},
        "pc2_version_2": {"data": pc2(version=2)},
        "pc2_one_nan": {"data": pc2(nan=True)},
    }
    out["refused"] = {name: refuse(how) for name, how in flawed.items()}
    # S10
    rates = {}
    for label, value in (("0", 0), ("0.0", 0.0), ("-1", -1), ("inf", math.inf), ("nan", math.nan), ("True", True)):
        try:
            cache_binding.display_rate(value)
            rates[label] = "accepted"
        except cache_binding.AttachRefused:
            rates[label] = "refused"
    out["display_rate"] = rates
    _, good = build(Path(tempfile.mkdtemp(prefix="t55_keep_")) / "e")
    broken = {k: v for k, v in good.items() if k != "surface_id"}  # fails after the mesh and the object exist
    before = state()
    try:
        loading.preview(bpy.context, broken, Path("x.pc2"), Path("x"))
        raised = None
    except KeyError as exc:
        raised = type(exc).__name__
    out["preview_failure"] = {"raised": raised, "unchanged": state() == before}
    before = state()

    def timeout(*args):
        raise subprocess.TimeoutExpired("asrp", 7)

    # the operator's success: the user's selection gives way to the new preview alone, which is active
    PLAN["how"] = {}
    for obj in bpy.data.objects:
        if obj.name in bpy.context.view_layer.objects:
            obj.select_set(True)
    result = operator("load_result_manifest", filepath="results.json", object_id="o", surface_id="s",
                      layer="final")
    shown = [o for o in bpy.data.objects if o.get(loading.PREVIEW_MARK) and o.name not in before["objects"]]
    out["operator_load"] = {"result": result, "new": [o.name for o in shown],
                            "selected": sorted(o.name for o in bpy.context.view_layer.objects.selected),
                            "active": getattr(bpy.context.view_layer.objects.active, "name", None)}
    before = state()
    loading.core_json = timeout
    out["timeout"] = {"result": operator("load_result_manifest", filepath="results.json", object_id="o", surface_id="s",
                                         layer="final"), "unchanged": state() == before}
    doctor = {}
    for label, stdout in (("empty_object", "{}"), ("list_of_int", "[1]"), ("no_status", '[{"name": "x"}]')):
        loading.core_process = lambda *a, text=stdout: subprocess.CompletedProcess(a, 0, text, "")
        doctor[label] = operator("check_backend")
    out["doctor"] = doctor
    asrp_blender.unregister()
    return out


if __name__ == "__main__":
    print("RESULT:" + json.dumps(main()))
