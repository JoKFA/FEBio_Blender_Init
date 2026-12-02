"""A Run that belongs to the document and the Blender Scene that started it, and a result that is delivered only there (spec
sections 6 and 7, rulings 63 to 65, 68 to 71, 75, 89 and 90).

Starting. A Run from a Blender Scene bound to a scene store fixes, before anything runs, the job of spec section 7: a new job
id, the document id, the resolved path of the file (None while the document was never saved), the Scene's binding id, the store
id, the revision, the motion's SHA-256 and the target. The request goes to the core as `--job <request.json>`; the core
records it in the store (`S/jobs/<job_id>.json`) and completes the record only with a verified results manifest. The add-on
never reads or writes that record: it asks `asrp jobs list` for the records of exactly one owner.

Delivering. Nothing else claims a result than this module's two entries: `on_load` (the load handler: every bound Scene of the file
just loaded) and `child_ended` (the timer, when the add-on's own child process has ended). Both ask the core for the jobs of one
owner (never on a timer tick of a running process: a listing verifies every complete run again, ruling 71) and deliver the newest
job whose document, file, binding, store and revision all are this Scene's, once per job id. A delivery is `cache_binding.attach`
on the bound instance, the one attach check of section 6: no new object, a receipt beside the exported cache. A refused delivery
leaves the Scene exactly as it was (ruling 75): the attach check changes nothing when it refuses. A job of another revision is
never claimed; it is listed and opened by hand. Nothing here writes the .blend (ruling 89): `asrp_ref.selection` is written by
Blender's own Save.

The notice ("Run complete: result received", or why not) belongs to the Run panel of the Scene that started the job, and is drawn
nowhere else: the Run panels of every other Blender Scene and file draw what they drew before the run started.
"""

import hashlib
import json
import os
import sys
import traceback
import uuid
from pathlib import Path

import bpy

from . import asset, attach_panel, blend_ref, cache_binding, loading, scene_view
from .session import RunJob

LIST_TIMEOUT_S = 300
RECEIVED_KEY = "asrp_jobs_received"  # on the Blender Scene: the job ids this binding has taken (lightweight UI metadata, never a path)
RECEIVED_MAX = 64
NOTES: dict = {}  # (document id, binding id) -> {"received": {...}, "refused": text, "older": [job ids], "unlisted": text}; memory only


def _entry():
    return sys.modules[__package__]


# --- who a Blender Scene is ---------------------------------------------------------------------------------------------


def identity(scene) -> tuple[str, str] | None:
    """(document id, binding id) of a Blender Scene bound to a verified store in this session, else None."""
    ref = blend_ref.parse_ref(scene)
    doc = scene.get(blend_ref.PROP_DOC)
    if ref is None or not blend_ref.is_uuid4(doc) or blend_ref.live_binding(scene) is None:
        return None
    return doc, ref["binding_id"]


def owners(scene) -> list[str]:
    """The owners this Scene may collect for, as `--owner-file` spells them: the file's resolved path when it is saved, and `-`
    (the unnamed starter) when it is the file a never-saved document was first saved to (ruling 76), or has no file yet."""
    path = bpy.data.filepath
    if not path:
        return ["-"]
    first = scene.get(blend_ref.PROP_OWNER)
    found = [os.path.realpath(path)]
    if isinstance(first, str) and blend_ref.same_file(first, path):
        found.append("-")
    return found


def owns(scene, job: RunJob) -> bool:
    return identity(scene) == (job.document_id, job.binding_id) and job.owner_arg in owners(scene)


def session_here(scene) -> bool:
    """The running or ended Run belongs to this Blender Scene (an old-style run, which has no owner, belongs to every Scene)."""
    job = _entry().SESSION.job
    return job is None or owns(scene, job)


# --- starting ---------------------------------------------------------------------------------------------------------


def seal(scene, motion, target: str) -> RunJob:
    """The job a Run of this Blender Scene fixes at its start. ValueError (English text) when the Scene cannot start one."""
    ref, live = blend_ref.parse_ref(scene), blend_ref.live_binding(scene)
    doc = scene.get(blend_ref.PROP_DOC)
    if ref is None or live is None or not blend_ref.is_uuid4(doc):
        raise ValueError("This Blender Scene is not bound to a scene store. Press Open asset first.")
    binding, store = live
    try:
        data = Path(motion).read_bytes()
    except OSError as exc:
        raise ValueError(f"The motion file cannot be read ({exc.strerror or type(exc).__name__}).") from exc
    path = bpy.data.filepath
    return RunJob(job_id=str(uuid.uuid4()), document_id=doc, owner_file=os.path.realpath(path) if path else None,
                  binding_id=ref["binding_id"], store_id=binding["store_id"], revision=binding["revision"],
                  trajectory_sha256=hashlib.sha256(data).hexdigest(), target=target, store=str(store))


def hand_over(job: RunJob, runs_dir) -> list[str]:
    """Write the request the core records and return the run command's arguments that name it and the store."""
    folder = Path(runs_dir) / "_jobs"
    folder.mkdir(parents=True, exist_ok=True)
    request = folder / f"{job.job_id}.json"
    request.write_text(json.dumps(job.request(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    return ["--store", job.store, "--expect-store-id", job.store_id, "--job", str(request)]


def started(job: RunJob) -> None:
    """A new run of a binding: what was said about the last one is old news."""
    NOTES.pop((job.document_id, job.binding_id), None)


# --- the mailbox ------------------------------------------------------------------------------------------------------


def received(scene) -> list[str]:
    try:
        ids = json.loads(scene.get(RECEIVED_KEY) or "[]")
    except (ValueError, TypeError):
        return []
    return [i for i in ids if isinstance(i, str)] if isinstance(ids, list) else []


def remember(scene, ids) -> None:
    kept = received(scene)
    kept += [i for i in ids if i not in kept]
    scene[RECEIVED_KEY] = json.dumps(kept[-RECEIVED_MAX:])


def list_jobs(scene, owner: str) -> list[dict]:
    """`asrp jobs list` for one owner of this Scene's binding (the owner bytes are those the request carried, ruling 71)."""
    doc, binding_id = identity(scene)
    binding, store = blend_ref.live_binding(scene)
    out = scene_view.run_core_json("jobs", "list", "--store", str(store), "--expect-store-id", binding["store_id"], "--document", doc,
                                   "--binding", binding_id, "--owner-file", owner, timeout=LIST_TIMEOUT_S)
    jobs = out.get("jobs")
    if not isinstance(jobs, list) or not all(isinstance(j, dict) and isinstance(j.get("request"), dict) for j in jobs):
        raise ValueError("The job list is not shaped as this add-on reads it")
    return jobs


def run_folder(store, record: dict) -> Path:
    hint = record.get("run_hint")
    if not isinstance(hint, str) or not hint:
        raise ValueError("The job record names no run folder")
    path = Path(hint)
    return path if path.is_absolute() else Path(os.path.normpath(Path(store) / path))


def finished_at(store, record: dict) -> int:
    """When the run's results were written (the newest of several jobs is the one to show); 0 when that cannot be told."""
    try:
        return (run_folder(store, record) / "results.json").stat().st_mtime_ns
    except (OSError, ValueError):
        return 0


def shown_digest(scene):
    try:
        sel = attach_panel.attached_selection(scene)
    except Exception:  # noqa: BLE001  a panel's question is never fatal
        return None
    return sel.get("results_sha256") if sel else None


def deliver(scene, store, record: dict):
    """The job's result onto the bound instance of its object, through the one attach check. Raises (ValueError and the like)
    with nothing changed when the check refuses."""
    results = str(run_folder(store, record))
    manifest, digest = cache_binding.results_manifest(results)
    if digest != record["results_sha256"]:
        raise cache_binding.AttachRefused("These results are not the ones the job recorded")
    oid, sid, layer = loading.pick(manifest, None)
    with bpy.context.temp_override(scene=scene, view_layer=scene.view_layers[0]):
        return cache_binding.attach(bpy.context, results, oid, sid, layer, read=(manifest, digest))


def play_from_start(scene, plan) -> None:
    """What a finished run of the asset did before jobs existed: the timeline on the motion, landmarks, playback, the asset visible."""
    entry = _entry()
    with bpy.context.temp_override(scene=scene, view_layer=scene.view_layers[0]):
        asset.sync_landmarks(scene)
        scene.frame_set(plan.first)
        asset.show_playback(bpy.context, len(plan.want["frames"]), plan.first)
        entry.show_entry(scene, -1)  # an older result of the results list is not shown with this one
        for obj in asset.asset_objects(scene).values():
            entry.hide_object(obj, False)


def say(key, **fields) -> None:
    NOTES.setdefault(key, {}).update(fields)


def explain(exc: BaseException) -> str:
    return str(exc) if isinstance(exc, ValueError) else f"{type(exc).__name__}: {exc}"


def claim(scene, owner: str, in_process: bool = False, passed=None) -> bool:
    """Ask for the jobs of `owner` and deliver the newest one of this Scene's binding that this Scene has not taken. True when a
    result was put on the Scene. Never raises: what cannot be done is said in the Scene's Run panel."""
    key = identity(scene)
    if key is None:
        return False
    try:
        binding, store = blend_ref.live_binding(scene)
        try:
            records = list_jobs(scene, owner)
        except Exception as exc:  # noqa: BLE001
            say(key, unlisted=explain(exc))
            return False
        NOTES.get(key, {}).pop("unlisted", None)
        taken = set(received(scene))
        mine = [r for r in records if r.get("status") == "complete" and cache_binding.is_hex64(r.get("results_sha256"))
                and r["request"].get("job_id") not in taken and r["request"].get("document_id") == key[0]
                and r["request"].get("binding_id") == key[1] and r["request"].get("store_id") == binding["store_id"]
                and r["request"].get("session_id") is None and r["request"].get("parent_state_id") is None]
        older = [r["request"]["job_id"] for r in mine if r["request"].get("revision") != binding["revision"]]
        if older:
            say(key, older=older)
        else:
            NOTES.get(key, {}).pop("older", None)
        fresh = [r for r in mine if r["request"].get("revision") == binding["revision"]]
        if not fresh:
            return False
        newest = max(fresh, key=lambda r: (finished_at(store, r), r["request"]["job_id"]))
        showing = shown_digest(scene) == newest["results_sha256"]  # the saved file already shows it: it is not attached twice
        plan = None
        try:
            if not showing:
                plan = deliver(scene, store, newest)
        except Exception as exc:  # noqa: BLE001  the attach check changed nothing; the Scene stays as it was (ruling 75)
            say(key, refused=explain(exc))
            return False
        remember(scene, [r["request"]["job_id"] for r in fresh])
        NOTES.get(key, {}).pop("refused", None)
        say(key, received={"job_id": newest["request"]["job_id"], "results_sha256": newest["results_sha256"], "passed": passed})
        if plan is not None and in_process and newest["request"].get("target") == "asset" and scene == bpy.context.scene:
            play_from_start(scene, plan)
        return plan is not None
    except Exception as exc:  # noqa: BLE001  a handler or a timer that raises hides the load: say it in the panel
        traceback.print_exc()
        say(key, refused=explain(exc))
        return False


def child_ended(session) -> bool:
    """The add-on's own child has ended complete: the job list is asked once, for the Blender Scene that started it, and only if
    that Scene is in the file open now (else the file's own load takes the result later)."""
    job = session.job
    for scene in bpy.data.scenes:
        if owns(scene, job):
            return claim(scene, job.owner_arg, in_process=True, passed=session.passed)
    return False


def on_load() -> None:
    """A file was loaded and its Scenes verified: every bound Scene asks for the jobs of the owners it may collect for."""
    for scene in list(bpy.data.scenes):
        if identity(scene) is None:
            continue
        for owner in owners(scene):
            claim(scene, owner)


# --- what the Run panel says -------------------------------------------------------------------------------------------


def draw_notice(context, layout, scene) -> None:
    key = identity(scene)
    notes = NOTES.get(key) if key is not None else None
    if not notes:
        return
    wrapped = _entry().wrapped
    got = notes.get("received")
    if got and shown_digest(scene) == got["results_sha256"]:
        wrapped(context, layout, "Complete", "CHECKMARK")
        wrapped(context, layout, "The result was received here.", small=True)
        if got.get("passed") is False:
            wrapped(context, layout, "A plausibility check failed (see Checks below). The results are loaded.", "ERROR", alert=True)
    if notes.get("refused"):
        wrapped(context, layout, "The run's result was not loaded.", "ERROR", alert=True)
        wrapped(context, layout, notes["refused"], alert=True, small=True)
    if notes.get("older"):
        wrapped(context, layout, "A run of an earlier revision ended.", "INFO")
        wrapped(context, layout, "Load run folder opens its result.", small=True)
    if notes.get("unlisted"):
        wrapped(context, layout, "The runs of this file could not be checked.", "ERROR", alert=True)
        wrapped(context, layout, notes["unlisted"], alert=True, small=True)
