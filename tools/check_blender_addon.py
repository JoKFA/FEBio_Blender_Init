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
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.dont_write_bytecode = True  # keep the repo clean when run from the verify gate
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "blender_addon"))

import addon_utils  # noqa: E402
import bpy  # noqa: E402
from asrp_blender import loading  # noqa: E402
from asrp_blender.cache_binding import AttachRefused  # noqa: E402

REPO = Path(__file__).resolve().parents[1]

addon_utils.enable("asrp_blender", default_set=True, handle_error=None)  # as Blender enables it, preferences too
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
    # installed from disk the add-on lives in Blender's extensions folder, not in the repo: the project comes from
    # its preferences, and without one it says where to choose it
    env, real = os.environ.pop("ASRP_PROJECT", None), loading.__file__
    installed = Path(tempfile.mkdtemp(prefix="asrp_ext_"))
    loading.__file__ = str(installed / "asrp_blender" / "loading.py")
    prefs = bpy.context.preferences.addons["asrp_blender"].preferences
    try:
        for chosen, says in (("", "none is chosen"), (str(installed), "holds no pyproject.toml")):
            prefs.project_dir = chosen
            try:
                loading.core_project()
            except AttachRefused as exc:
                assert says in str(exc) and "ASRP project folder" in str(exc), exc
            else:
                raise AssertionError(f"an installed add-on with project folder {chosen!r} found a project")
        prefs.project_dir = str(REPO)
        assert Path(loading.core_project()) == REPO, loading.core_project()
        assert bpy.ops.asrp.check_backend() == {"FINISHED"}
    finally:
        loading.__file__, prefs.project_dir = real, ""
        if env is not None:
            os.environ["ASRP_PROJECT"] = env
        shutil.rmtree(installed, ignore_errors=True)
    print("  installed add-on: no project folder chosen is refused with where to choose it; the chosen one runs")
    # a user reaches the operators by mouse: F3 does not list operators outside menus (no Developer Extras)
    assert loading.menu_import in bpy.types.TOPBAR_MT_file_import._dyn_ui_initialize(), "no File > Import entry"
    print("  File > Import lists the result loader")
    print("ADDON CHECK PASSED")
finally:
    addon_utils.disable("asrp_blender", default_set=True)
