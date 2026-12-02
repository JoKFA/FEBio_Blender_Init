"""A Run that belongs to the document and the Blender Scene that started it, and a result that is delivered only there (spec
sections 6 and 7, rulings 63 to 65, 68 to 71, 75, 89, 90 and 94 to 100).

Starting. A Run from a Blender Scene bound to a scene store fixes, before anything runs, the job of spec section 7: a new job
id, the document id, the resolved path of the file (None while the document was never saved), the Scene's binding id, the store
id, the revision, the motion's SHA-256 and the target. The request goes to the core as `--job <request.json>`; the core records
it in the store (`S/jobs/<job_id>.json`) and completes the record only with a verified results manifest. The add-on never reads
or writes that record: it asks `asrp jobs list` for the records of exactly one owner. A bound Scene never takes the old run path
(ruling 94); the old path is for a Scene with nothing open and delivers only into the Scene and file load it started from (95).
A run is refused at its start, and a delivery at its end, when an object the result goes onto is shared with another Blender
Scene or another object's mesh (96).

Delivering. Nothing else claims a result than this module's two entries. `on_load`: every bound Scene of the file just loaded
gathers the jobs of every owner it may collect for and delivers exactly one finished job of its revision that it has not received
(more than one: none, the panel says how many wait). `child_ended`: the job the add-on's own child was started for is looked for
in the listing, with the store, document, binding and owner bytes sealed at its start. Neither is asked while a run only ticks
(ruling 71). A delivery is `cache_binding.attach` on the bound instance, the one attach check of section 6: no new object, a
receipt beside the exported cache; the job is marked received and the notice shown only after that attach has committed. What
follows (timeline, playback) is a follow-up whose failure is a note and never an undone delivery (99). Nothing here writes the
.blend (ruling 89): `asrp_ref.selection` and the received ids reach the file at Blender's own Save.

The notice belongs to the Run panel of the Blender Scene that started the job and is built again from each load's own listing
(100): it is drawn nowhere else, and a byte copy of a file that received a job says nothing about it.
"""

import hashlib
import json
import os
import sys
import traceback
import uuid
from pathlib import Path

import bpy

from . import asset, blend_ref, cache_binding, loading, scene_view
from .session import RunJob

LIST_TIMEOUT_S = 60
RECEIVED_KEY = "asrp_jobs_received"  # on the Blender Scene: the job ids this binding has taken (lightweight UI metadata, never a path)
LOADS = [0]  # counts file loads: an old-style run is delivered only in the load it started in
NOTES: dict = {}  # scene.session_uid -> what the Run panel says about jobs of that Blender Scene; memory only, emptied on every load
REQUESTS: dict = {}  # job id -> the request file the add-on wrote for it, until its child has ended


def _entry():
    return sys.modules[__package__]


def loaded() -> None:
    """A file was loaded: what was said about jobs belongs to the file before it."""
    LOADS[0] += 1
    NOTES.clear()


def unregister() -> None:
    """The add-on goes away; its child has been closed first (the caller), so its request files can go with it."""
    NOTES.clear()
    forget_all()


def forget_all() -> None:
    for request in list(REQUESTS.values()):
        _remove(request)
    REQUESTS.clear()


# --- who a Blender Scene is ---------------------------------------------------------------------------------------------


def identity(scene) -> tuple[str, str] | None:
    """(document id, binding id) of a Blender Scene bound to a verified store in this session, else None."""
    ref = blend_ref.parse_ref(scene)
    doc = scene.get(blend_ref.PROP_DOC)
    if ref is None or not blend_ref.is_uuid4(doc) or not blend_ref.is_bound(scene):
        return None  # bound only by a verified view of this session (ruling 101): not through the store of Open asset's own folder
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
    """The running or ended Run belongs to this Blender Scene: a job to the Scene that started it, an old-style run to the Scene and
    file load it started in. Every other Scene and file draws nothing of it."""
    session = _entry().SESSION
    if session.job is not None:
        return session.job.scene_uid == scene.session_uid and owns(scene, session.job)
    return session.origin == (scene.session_uid, LOADS[0])


def busy_text(scene) -> str:
    """Why a Run is refused while another is going: the Run buttons of other Blender Scenes and files look as they would without it."""
    return "A run is already in progress" if session_here(scene) else "A run started elsewhere is still going."


def legacy_scene(session):
    """The Blender Scene an old-style run started from, when no file has been loaded since; else None (the result goes nowhere)."""
    origin = session.origin
    if origin is None or origin[1] != LOADS[0]:
        return None
    return next((s for s in bpy.data.scenes if s.session_uid == origin[0]), None)


# --- starting ---------------------------------------------------------------------------------------------------------


def run_kind(scene, typed_scene: bool) -> str:
    """"job" for a Blender Scene bound to a store, "legacy" for one with nothing open. ValueError (English text) when a Run is not
    possible here: a bound Scene never takes the old path (ruling 94)."""
    if blend_ref.is_bound(scene):
        if typed_scene:
            raise ValueError("This Blender Scene runs the scene that is open in it. Clear the Scene path in Run other files, "
                             "or use a Blender Scene that has nothing open.")
        return "job"
    if len(scene.asrp_asset_objects) or blend_ref.PROP_REF in scene.keys() or scene.asrp_asset_setup:  # any trace of an Open
        raise ValueError(asset.files_problem(scene) or "The scene open in this Blender Scene cannot be read. Press Open asset again.")
    return "legacy"


def touched(scene) -> list:
    """The objects of the open scene a result is put on (and the landmark dots a run clears)."""
    try:
        binding = asset.open_binding(scene)
    except ValueError:
        return []
    found = [o for oid in binding.get("objects", {}) for o in scene_view.instances(scene, oid)]
    if asset.is_live(scene.asrp_asset_landmarks):
        found.append(scene.asrp_asset_landmarks)
    return found


def shared_problem(scene) -> str | None:
    """Ruling 96: the one guard (`asset.shared_elsewhere`, with meshes): the sentence that says why, or None."""
    found = asset.shared_elsewhere(scene, touched(scene), meshes=True)
    if not found:
        return None
    return (f"These objects of the open scene are also used outside this Blender Scene: {'; '.join(found)}. A result would change "
            "them there too. Take them out of the other Scene, or make the mesh single-user. Nothing was changed.")


def seal(scene, motion, target: str) -> RunJob:
    """The job a Run of this Blender Scene fixes at its start. ValueError (English text) when the Scene cannot start one."""
    ref, live = blend_ref.parse_ref(scene), blend_ref.live_binding(scene)
    doc = scene.get(blend_ref.PROP_DOC)
    if ref is None or live is None or not blend_ref.is_bound(scene) or not blend_ref.is_uuid4(doc):
        raise ValueError("The scene open in this Blender Scene cannot be read. Press Open asset again.")
    problem = shared_problem(scene)
    if problem:
        raise ValueError(problem)
    binding, store = live
    try:
        data = Path(motion).read_bytes()
    except OSError as exc:
        raise ValueError(f"The motion file cannot be read ({exc.strerror or type(exc).__name__}).") from exc
    path = bpy.data.filepath
    try:
        return RunJob(job_id=str(uuid.uuid4()), document_id=doc, owner_file=os.path.realpath(path) if path else None,
                      binding_id=ref["binding_id"], store_id=binding["store_id"], revision=binding["revision"],
                      trajectory_sha256=hashlib.sha256(data).hexdigest(), target=target, store=str(store),
                      scene_uid=scene.session_uid)
    except (KeyError, TypeError) as exc:
        raise ValueError("The scene open in this Blender Scene lacks what a run needs. Press Open asset again.") from exc


def hand_over(job: RunJob, runs_dir) -> list[str]:
    """Write the request the core records and return the run command's arguments that name it and the store."""
    folder = Path(runs_dir) / "_jobs"
    folder.mkdir(parents=True, exist_ok=True)
    request = folder / f"{job.job_id}.json"
    REQUESTS[job.job_id] = request  # registered before it is written: a write that fails half way is still cleaned up
    request.write_text(json.dumps(job.request(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    return ["--store", job.store, "--expect-store-id", job.store_id, "--job", str(request)]


def forget_request(job: RunJob | None) -> None:
    """The child has ended (or never started): the request file the add-on wrote for it is not needed any more (ruling 100)."""
    request = REQUESTS.pop(job.job_id, None) if job is not None else None
    if request is not None:
        _remove(request)


def _remove(request) -> None:
    try:
        request.unlink(missing_ok=True)
    except OSError:
        pass


def started(scene) -> None:
    """A run is tried in this Blender Scene: what was said about the last one is old news. A new Open does the same."""
    NOTES.pop(scene.session_uid, None)


# --- notes ------------------------------------------------------------------------------------------------------------


def say(scene, **fields) -> None:
    NOTES.setdefault(scene.session_uid, {}).update(fields)


def unsay(scene, *keys) -> None:
    notes = NOTES.get(scene.session_uid, {})
    for key in keys:
        notes.pop(key, None)


def explain(exc: BaseException) -> str:
    return str(exc) if isinstance(exc, ValueError) else f"{type(exc).__name__}: {exc}"


# --- the mailbox ------------------------------------------------------------------------------------------------------


def received(scene) -> list[str]:
    try:
        ids = json.loads(scene.get(RECEIVED_KEY) or "[]")
    except (ValueError, TypeError):
        return []
    return [i for i in ids if isinstance(i, str)] if isinstance(ids, list) else []


def remember(scene, ids) -> None:
    kept = received(scene)
    scene[RECEIVED_KEY] = json.dumps(kept + [i for i in ids if i not in kept])


def forget_unlisted(scene, listed: set) -> None:
    """The ids a listing no longer holds are dropped (ruling 98)."""
    kept = [i for i in received(scene) if i in listed]
    if kept != received(scene):
        scene[RECEIVED_KEY] = json.dumps(kept)


def list_jobs(store, store_id: str, doc: str, binding_id: str, owner: str) -> tuple[list[dict], set]:
    """`asrp jobs list` for one owner of one binding, from the values it is given (the owner bytes are those the request carried,
    ruling 71): (the records, the ids of the records the core could not read)."""
    out = scene_view.run_core_json("jobs", "list", "--store", str(store), "--expect-store-id", store_id, "--document", doc,
                                   "--binding", binding_id, "--owner-file", owner, timeout=LIST_TIMEOUT_S)
    jobs, bad = out.get("jobs"), out.get("unreadable", [])
    if (not isinstance(jobs, list) or not all(isinstance(j, dict) and isinstance(j.get("request"), dict) for j in jobs)
            or not isinstance(bad, list)):
        raise ValueError("The job list is not shaped as this add-on reads it")
    return jobs, {b for b in bad if isinstance(b, str)}


def finished(record: dict, store_id: str, doc: str, binding_id: str) -> bool:
    """A record the core says is complete, of this binding (a cold start: no session, no parent)."""
    req = record["request"]
    return (record.get("status") == "complete" and cache_binding.is_hex64(record.get("results_sha256"))
            and isinstance(req.get("job_id"), str) and req.get("document_id") == doc and req.get("binding_id") == binding_id
            and req.get("store_id") == store_id and req.get("session_id") is None and req.get("parent_state_id") is None)


def run_folder(store, record: dict) -> Path:
    hint = record.get("run_hint")
    if not isinstance(hint, str) or not hint:
        raise ValueError("The job record names no run folder")
    path = Path(hint)
    return path if path.is_absolute() else Path(os.path.normpath(Path(store) / path))


def run_name(store, record: dict) -> str:
    try:
        return run_folder(store, record).name
    except ValueError:
        return "?"


def shows(scene, oid: str, sid: str, digest: str) -> bool:
    """What is really playing on the bound instance, proven again (the check the highlight uses), is this job's result."""
    playing = loading.verified_playing(scene, oid)
    return playing is not None and playing[2].get("results_sha256") == digest and playing[2].get("surface_id") == sid


def short(text: str, limit: int = 90) -> str:
    """An error text as the panel quotes it: at most about three lines."""
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[:limit - 3] + "..."


def deliver(scene, store, record: dict, follow: bool = False) -> bool:
    """The job's result onto the bound instance of its object: the attach is the delivery, one transaction. Only after it has
    committed is the job received and the notice set. When the attach raises after it committed, what is really playing decides
    (ruling 104). The follow-up (timeline, playback) is a note when it fails. True when a result was put on the Scene (False:
    refused, said in the Run panel, nothing changed; or it was already playing)."""
    job_id = record["request"]["job_id"]
    problem = shared_problem(scene)
    if problem:
        say(scene, refused=problem)
        return False
    plan = err = None
    try:
        results = str(run_folder(store, record))
        manifest, digest = cache_binding.results_manifest(results)
        if digest != record["results_sha256"]:
            raise cache_binding.AttachRefused("These results are not the ones the job recorded")
        oid, sid, layer = loading.pick(manifest, None)
        if not shows(scene, oid, sid, digest):
            try:
                with bpy.context.temp_override(scene=scene, view_layer=scene.view_layers[0]):
                    plan = cache_binding.attach(bpy.context, results, oid, sid, layer, read=(manifest, digest))
            except Exception as exc:  # noqa: BLE001
                err = exc
                if not shows(scene, oid, sid, digest):
                    raise  # nothing of it is playing: the attach check changed nothing and the Scene stays as it was (ruling 75)
    except Exception as exc:  # noqa: BLE001
        say(scene, refused=explain(exc))
        return False
    remember(scene, [job_id])
    unsay(scene, "refused", "follow", "unconfirmed")
    status = manifest.get("status")  # the verdict is the delivered job's own, read from the manifest the attach has just read
    passed = status.get("plausibility_passed") if isinstance(status, dict) else None
    say(scene, received={"job_id": job_id, "results_sha256": digest, "passed": passed})
    if err is not None:
        say(scene, follow=f"The attach ended with an error after it had finished: {explain(err)}")
    elif plan is not None and follow:
        try:
            with bpy.context.temp_override(scene=scene, view_layer=scene.view_layers[0]):
                started = asset.follow_up(bpy.context, plan, _entry().hide_object, _entry().show_entry)
            if started is None:
                say(scene, follow="Blender did not start the playback.")
        except Exception as exc:  # noqa: BLE001  the result is delivered; only its playback could not be set up
            say(scene, follow=explain(exc))
    return plan is not None or err is not None


def count_waiting(scene, records, binding, key) -> None:
    """Finished runs of this Scene's revision that it has not received: counted again from the listing in hand."""
    taken = set(received(scene))
    fresh = [r for r in records if finished(r, binding["store_id"], key[0], key[1]) and r["request"]["job_id"] not in taken
             and r["request"].get("revision") == binding["revision"]]
    if fresh:
        say(scene, waiting=len(fresh))
    else:
        unsay(scene, "waiting")


def child_ended(session) -> bool:
    """The add-on's own child has ended (its process is closed): the job it was started for is looked for in the listing, by its
    id, with the values sealed at its start, and delivered only when the listing says it is complete and the Blender Scene that
    sealed it still has that document, binding and revision. Then its request file goes. True when a result was put on the Scene."""
    job = session.job
    scene = next((s for s in bpy.data.scenes if s.session_uid == job.scene_uid and owns(s, job)), None)
    try:
        try:
            records, bad = list_jobs(job.store, job.store_id, job.document_id, job.binding_id, job.owner_arg)
        except Exception:  # noqa: BLE001  a failing, hanging or unreadable listing is told only for a process that ended well
            records, bad = None, set()
        if scene is None:  # the file or document moved on: its own load takes the result later
            return False
        mine = next((r for r in records or [] if r["request"].get("job_id") == job.job_id), None)
        if mine is None or not finished(mine, job.store_id, job.document_id, job.binding_id):
            if session.state == "complete":
                say(scene, unconfirmed=True)
            return False
        unsay(scene, "unconfirmed", "unlisted")
        if bad:
            say(scene, unreadable=len(bad))
        else:
            unsay(scene, "unreadable")
        binding = blend_ref.live_binding(scene)[0]
        if binding["revision"] != job.revision or mine["request"].get("revision") != job.revision:
            say(scene, other=[run_name(job.store, mine)])  # the Scene moved to another revision: opened by hand, never claimed
            return False
        if job.job_id in received(scene):
            return False
        delivered = deliver(scene, job.store, mine, follow=job.target == "asset")
        count_waiting(scene, records, binding, (job.document_id, job.binding_id))
        return delivered
    finally:
        forget_request(job)


def collect(scene) -> None:
    """One bound Scene of a file just loaded: the jobs of every owner it may collect for are gathered first and one choice is made
    over all of them (ruling 97)."""
    key = identity(scene)
    binding, store = blend_ref.live_binding(scene)
    records: dict = {}
    bad: set = set()
    try:
        for owner in owners(scene):
            jobs, unreadable = list_jobs(store, binding["store_id"], key[0], key[1], owner)
            records.update({r["request"]["job_id"]: r for r in jobs if isinstance(r["request"].get("job_id"), str)})
            bad |= unreadable
    except Exception as exc:  # noqa: BLE001
        say(scene, unlisted=explain(exc))
        return
    forget_unlisted(scene, set(records) | bad)
    if bad:
        say(scene, unreadable=len(bad))
    taken = set(received(scene))
    mine = [r for r in records.values() if finished(r, binding["store_id"], key[0], key[1]) and r["request"]["job_id"] not in taken]
    other = sorted(run_name(store, r) for r in mine if r["request"].get("revision") != binding["revision"])
    if other:
        say(scene, other=other)
    fresh = [r for r in mine if r["request"].get("revision") == binding["revision"]]
    if len(fresh) > 1:
        say(scene, waiting=len(fresh))
    elif fresh:
        deliver(scene, store, fresh[0])


def on_load() -> None:
    """A file was loaded and its Scenes verified: every bound Scene gathers its jobs. Built from this load's own listing only."""
    for scene in list(bpy.data.scenes):
        if identity(scene) is None:
            continue
        try:
            collect(scene)
        except Exception as exc:  # noqa: BLE001  a load handler that raises hides the load: say it in the panel
            traceback.print_exc()
            say(scene, unlisted=explain(exc))


# --- what the Run panel says -------------------------------------------------------------------------------------------


def shown_digest(scene):
    sel = loading.selection(scene)
    return sel.get("results_sha256") if sel else None


def received_shown(scene) -> bool:
    got = (NOTES.get(scene.session_uid) or {}).get("received")
    return bool(got) and shown_digest(scene) == got["results_sha256"]


def diagnostic(scene) -> str:
    """The process's own diagnostic of a job that was received although its process ended badly (killed after its results were
    committed): not the Run panel's business, Checks says it."""
    session = _entry().SESSION
    if session.job is not None and session.state in ("failed", "cancelled") and session_here(scene) and received_shown(scene):
        return session.error
    return ""


def draw_notice(context, layout, scene) -> None:
    notes = NOTES.get(scene.session_uid)
    if not notes:
        return
    wrapped = _entry().wrapped
    if received_shown(scene):
        got = notes["received"]
        wrapped(context, layout, "Complete", "CHECKMARK")
        wrapped(context, layout, "The result was received here.", small=True)
        if got.get("passed") is False:
            wrapped(context, layout, "A plausibility check failed (see Checks below). The results are loaded.", "ERROR", alert=True)
    if notes.get("follow"):
        wrapped(context, layout, "The playback could not be set up.", "INFO")
        wrapped(context, layout, short(notes["follow"]), small=True)
    if notes.get("refused"):
        wrapped(context, layout, "The run's result was not loaded.", "ERROR", alert=True)
        wrapped(context, layout, short(notes["refused"]), alert=True, small=True)
    if notes.get("unconfirmed"):
        wrapped(context, layout, "The run ended. Its result could not be confirmed.", "ERROR", alert=True)
        wrapped(context, layout, "Open this file again.", small=True)
    if notes.get("waiting"):
        wrapped(context, layout, f"{notes['waiting']} finished runs wait.", "INFO")
        wrapped(context, layout, "Load run folder opens one.", small=True)
    if notes.get("other"):
        wrapped(context, layout, "A run of another revision ended.", "INFO")
        for name in notes["other"][:3]:
            wrapped(context, layout, name, small=True)
        if len(notes["other"]) > 3:
            wrapped(context, layout, f"and {len(notes['other']) - 3} more", small=True)
        wrapped(context, layout, "Load run folder opens it.", small=True)
    if notes.get("unreadable"):
        wrapped(context, layout, f"{notes['unreadable']} job records could not be read.", "ERROR", alert=True)
    if notes.get("unlisted"):
        wrapped(context, layout, "The runs of this file could not be checked.", "ERROR", alert=True)
        wrapped(context, layout, short(notes["unlisted"]), alert=True, small=True)
