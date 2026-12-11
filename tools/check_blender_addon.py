"""Load the add-on in a real Blender and run its backend check end to end.

    blender --background --factory-startup --python-exit-code 1 --python tools/check_blender_addon.py

Proves the Blender -> uv subprocess -> asrp_core -> JSON round trip works on this machine, then the thin bridge's
core path (T-55, DESIGN 4.6): a v2 results manifest made by the core's venv (the synthetic scene of
tests/t47_session.py, one state on the T-47 stand-in solver: no FEBio) goes through the real `results inspect` from
Blender, which must answer with the manifest's own identity, refuse another expected digest, and refuse a missing path
without touching the scene.
"""

import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.dont_write_bytecode = True  # keep the repo clean when run from the verify gate
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "blender_addon"))

import asrp_blender  # noqa: E402
import bpy  # noqa: E402
from asrp_blender import loading  # noqa: E402
from asrp_blender.cache_binding import AttachRefused  # noqa: E402

REPO = Path(__file__).resolve().parents[1]

asrp_blender.register()
try:
    result = bpy.ops.asrp.check_backend()
    assert result == {"FINISHED"}, f"operator returned {result}"
    checks = json.loads(bpy.context.window_manager.asrp_status)
    names = [c["name"] for c in checks]
    assert names == ["python", "uv", "febio", "blender", "ascii path"], names
    print(f"blender {bpy.app.version_string}, python {sys.version.split()[0]}")
    for c in checks:
        print(f"  [{c['status']:5}] {c['name']:12} {c['detail']}")
    # the thin bridge asks the real core: a results path with nothing there is refused and the scene is left alone
    before = set(bpy.data.objects.keys())
    missing = Path(__file__).resolve().parent / "no-such-results" / "results.json"
    try:
        loaded = bpy.ops.asrp.load_result_manifest(filepath=str(missing), object_id="o", surface_id="s") == {"FINISHED"}
        why = ""
    except RuntimeError as exc:  # an operator that reports an ERROR raises in a script
        loaded, why = False, str(exc)
    assert not loaded and "missing" in why and set(bpy.data.objects.keys()) == before, why
    print(f"  load_result_manifest refuses a missing manifest: {why.strip().splitlines()[-1]}")
    out = Path(tempfile.mkdtemp(prefix="asrp_ab_"))
    made = subprocess.run([shutil.which("uv"), "run", "--project", str(REPO), "python", str(REPO / "tools" / "check_playback.py"),
                           "--make", str(out), "--standin"], capture_output=True, text=True, encoding="utf-8")
    assert made.returncode == 0, f"making the manifest failed:\n{made.stdout[-2000:]}\n{made.stderr[-2000:]}"
    root = Path(json.loads(made.stdout.strip().splitlines()[-1])["root"])
    raw = root.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    answer = loading.core_json("results", "inspect", str(root), "--expect-sha256", digest)
    assert answer == json.loads(raw) and answer["subject"]["kind"] == "session_state", sorted(answer)
    try:
        loading.core_json("results", "inspect", str(root), "--expect-sha256", "0" * 64)
    except AttachRefused as exc:
        assert "digest_mismatch" in str(exc), exc
    else:
        raise AssertionError("another expected digest was accepted")
    print(f"  results inspect from Blender: {answer['subject']['kind']} {digest[:12]}, another digest refused")
    shutil.rmtree(out, ignore_errors=True)
    print("ADDON CHECK PASSED")
finally:
    asrp_blender.unregister()
