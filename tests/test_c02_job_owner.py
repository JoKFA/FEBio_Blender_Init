"""C02 / T-44 ticket 016: the panel's Run seals the document and the Blender Scene that started a job, and the result is
delivered only to that file: while A's run goes the user opens B, B is untouched, and back in A the result is taken
once, also by a Blender process started later.

Spec: .local/scratch/t44/spec.md section 7 (RunJob: the request fixed at start, `run R <trajectory> --store S
--expect-store-id U --job <request.json> --runs-dir <dir>`, the record S/jobs/<job_id>.json; the timer polls only the
job; switching to B changes nothing of B; back in A an automatic claim only when document, file path, binding, U, R,
session and parent all match, once per job_id; a document that moved to another revision gets no automatic claim and
opens the old result explicitly; an unsaved document's first save keeps its id and may take its null-owner job, a Save
As / Save Copy may not; cancel, failure and a lost process give no success notice; the old RunSession's progress,
cancel and clean-up on exit stay), section 6 (a delivered job goes through the same attach check), section 8 (the
fifth row of the table: a real run held at a barrier while File > Open goes to B; and an independent reopen).
Rulings: 20 (open_scene), 26/27 (attach_result, "Result from earlier/another revision"), 29-33 (jobs), 54-56 (asrp_ref,
asrp_document_id, asrp_first_save_owner, a cache saved disabled), 60 (apply_edits), 25 (34 characters a line).

ASSUMED ENTRY POINTS (the spec names none for starting or claiming; each is one line in tests/blender_c02_job_owner.py,
so another choice is a one-line change request):
- Start: the panel's existing Run operator `bpy.ops.asrp.run()` on a Blender Scene bound by Open (ticket 009), with
  `scene.asrp_trajectory_path` = the motion file and `scene.asrp_runs_dir` = the runs folder; `asrp_scene_path` stays
  empty. A bound Scene runs its bound revision as a job; nothing new is added for starting.
- Claim: nothing new. The add-on's timer function `asrp_blender.tick()` (what its persistent timer calls; the test
  calls it from a loop because timers do not fire in --background, as tools/check_panel.py does) and its load_post
  handler (run by `bpy.ops.wm.open_mainfile`) are the only things that may claim. After a file is opened the test calls
  tick() until it returns None (at most 30 calls, 0.1 s apart): a claim done then, or synchronously in load_post, counts.
- A claimed result is a Mesh Cache modifier on the bound instance of the tissue in the owning Blender Scene, installed
  by the attach of section 6 (ticket 010): it points at an exported playback.pc2 with its receipt playback.json beside
  it. No new object is made for it. A claim does not write the .blend; the Scene's asrp_ref selection names the
  result in the file after Blender's Save (ruling 89), read by ticket 012's reader without the add-on.
- Ruling 71: the add-on starts `asrp jobs list` when a file is loaded and when its own child ends, never while a run
  merely ticks, and passes the request's owner_file byte for byte. Rulings 75 and 90: a Run's start hides the shown
  result; a refused delivery leaves the Scene as it was just before the attempt. Ruling 76: of a never-saved document only the
  real first save carries its id and owner; a Save Copy, before or after the first save, never does.
- Every Blender child gets ASRP_RUNS_DIR in the test's temporary folder.
- Explicit opening of an old result: `bpy.ops.asrp.attach_result(results=<run folder>, object_id=, surface_id=,
  layer=)` (ruling 26).
- The notice in the owning file: after the claim some text of a Run panel (ASRP_PT_run*) matches SUCCESS (below);
  after a cancel, a failure or a lost process no panel but Checks draws such a text (the Checks labels such as "(a)
  Motion completed" never count). In B every panel draws exactly what it drew before A's run started.
- The add-on starts the core through subprocess.Popen (as today). The driver puts tests/c02_job_hold.py in front of
  the run's command line to hold the real command at a barrier (the add-on gives its child no stdin and no handle, so
  the barrier's parent has to sit between them); the command itself is the add-on's, unchanged, through uv.

BARRIER: `run_started` of ticket 007 (tests/test_c02_run_revision.py): in on_start, the run folder exists with its
markers, FEBio has not started; the line's "path" is the run folder. Mechanism as tests/test_c02_publish_kill.py.

Set-up: a store of tests/fixtures/s1 written by hand in the formats of spec section 1 (as tickets 007 and 015's tests do);
A.blend = Open of R saved; A2.blend = the same with a second bound Blender Scene; B.blend = another Open of R with a
result layer attached and visible at frame 30 (an old v1 run of S1 under a still jaw, so its numbers differ from the
job's), saved. Each test works on its own byte copy of A (a system copy: same document id, its own path). Jobs run S1's
own trajectory (a few seconds of FEBio). Without Blender or FEBio the tests skip with NOT VERIFIED.

Where expected values come from: R from spec section 1 over the fixture's bytes (checked against the constant of section
8); the request's document/binding from the file's own properties read before Run; owner_file from os.path.realpath of
the file the test opened; trajectory_sha256 = SHA-256 of the motion file; H = SHA-256 of results.json in the run folder
the held command named at its barrier (not the job record's run_hint); the delivered positions = float32 of that run
folder's physics/display.npy; B's state = what B showed before A's run started, and B.blend's bytes hashed at set-up.
"""

import ctypes
import hashlib
import json
import ntpath
import os
import re
import shutil
import subprocess
import sys
import time
import uuid
from pathlib import Path

import numpy as np
import pytest
from c02_job_hold import command_index

from asrp_core import doctor

REPO = Path(__file__).resolve().parents[1]
S1 = REPO / "tests" / "fixtures" / "s1"
DRIVER = REPO / "tests" / "blender_c02_job_owner.py"
SHIM = REPO / "tests" / "c02_job_hold.py"
READER = REPO / "tests" / "blender_c02_blend_read.py"  # ticket 012's reader: a second Blender without the add-on
WINDOWS = sys.platform == "win32"
BLENDER_TIMEOUT_S = 1800

# spec section 8, pinned for tests/fixtures/s1
S1_R = "dc84936c4a28aeb2c76ffa4cbe7c0f23178764043ecc2915a94000ba60b35c8b"
S1_INVENTORY = {"jaw.obj": ("reference_mesh", "obj"), "skull.obj": ("reference_mesh", "obj"),
                "tissue.obj": ("reference_mesh", "obj"), "tissue_tet.json": ("preferred_tet_mesh", "asrp-tetmesh/1")}
GROUPS = (("tissue", "soft_tissues"), ("bone", "bones"), ("anchor", "anchors"), ("driver", "drivers"),
          ("attachment", "attachments"))
O_T, F_T = "tissue.tissue", "surface.tissue.tissue.rest"
LAYER = "physics"  # S1's trajectory has no landmarks section, so a run of it has no final layer (run report: "landmarks
#                   not applied"); physics is the only layer a job of it can deliver
B_FRAME = 30
CHECK_FRAME = 10
STAGE = "run_started"

# spec section 7
REQUEST_KEYS = {"job_id", "document_id", "owner_file", "binding_id", "store_id", "revision", "session_id",
                "parent_state_id", "trajectory_sha256", "target"}
REF_KEYS = {"format", "binding_id", "store_id", "revision", "store_hint", "session_id", "state_id", "selection"}
SELECTION_KEYS = {"results_hint", "results_sha256", "subject_kind", "subject_id", "revision", "object_id",
                  "surface_id", "layer", "absolute_frame"}
SUCCESS = re.compile(r"(?i)\b(complete|completed|received|delivered)\b")
NEGATED = re.compile(r"(?i)\b(not|no|cancel\w*|fail\w*|error|lost|incomplete)\b")
PROVENANCE_TEXTS = ("Result from earlier revision", "Result from another revision")  # ruling 27
LABEL_MAX = 34  # ruling 25
CHECK_LABEL = re.compile(r"\([a-z0-9]+\) ")  # the Checks panel's fixed labels, e.g. "(a) Motion completed"


# --- independent helpers (standard library) ------------------------------------------------------------------------


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def canonical(value) -> bytes:
    """C of spec section 1, word for word."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")


def manifest(folder: Path) -> bytes:
    """C(asrp-v1-revision/1) of a v1 folder over the judge's fixed S1 inventory (spec sections 1 and 8)."""
    def blob(data, purpose, fmt):
        return {"purpose": purpose, "format": fmt, "bytes": len(data), "sha256": sha(data)}

    scene = (folder / "scene.json").read_bytes()
    v1 = json.loads(scene)
    rows = [{"id": f"{kind}.{row['name']}", "kind": kind, "legacy_key": row["name"], "display_name": row["name"],
             "surface_id": f"surface.{kind}.{row['name']}.rest" if kind in ("tissue", "bone") else None}
            for kind, group in GROUPS for row in v1.get(group) or []]
    files = [{"path": p, "blob": blob((folder / p).read_bytes(), *S1_INVENTORY[p])} for p in sorted(S1_INVENTORY)]
    return canonical({"format": "asrp-v1-revision/1", "scene": blob(scene, "scene_declaration", "asrp-scene/1"),
                      "files": files, "entities": rows})


def write_store(store: Path) -> tuple[str, str]:
    """A store of S1 in the formats of spec sections 1-2: store.json, blobs, the version, its import event. (U, R)."""
    u = str(uuid.uuid4())
    (store / "blobs").mkdir(parents=True)
    (store / "history").mkdir()
    (store / "store.json").write_bytes(canonical({"format": "asrp-store/1", "store_id": u}))
    for p in [*S1_INVENTORY, "scene.json"]:
        data = (S1 / p).read_bytes()
        (store / "blobs" / sha(data)).write_bytes(data)
    data = manifest(S1)
    r = sha(data)
    (store / "scenes" / r).mkdir(parents=True)
    (store / "scenes" / r / "scene.json").write_bytes(data)
    event = str(uuid.uuid4())
    (store / "history" / f"{event}.json").write_bytes(canonical({
        "event_id": event, "action": "import_v1", "parent_revision": None, "revision": r,
        "time_utc": "2026-12-01T00:00:00Z", "actor": None, "note": None, "source_hint": "s1",
        "source_json_sha256": sha((S1 / "scene.json").read_bytes()), "warnings": []}))
    return u, r


def still_motion(path: Path) -> Path:
    """S1's trajectory with the jaw held still (every transform the identity): B's run, so B's numbers are not the job's."""
    t = json.loads((S1 / "trajectory.json").read_text(encoding="utf-8"))
    eye = [1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0]
    t["drivers"] = {name: [list(eye) for _ in frames] for name, frames in t["drivers"].items()}
    t["source"] = "tests/test_c02_job_owner.py: S1 with the jaw held still"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(t, indent=2) + "\n", encoding="utf-8", newline="\n")
    return path


def real(path) -> str:
    return os.path.normcase(os.path.realpath(os.fspath(path)))


def is_uuid4(text) -> bool:
    try:
        return isinstance(text, str) and str(uuid.UUID(text)) == text and uuid.UUID(text).version == 4
    except ValueError:
        return False


def resolve_run_hint(store: Path, hint: str) -> str:
    """Spec 7: relative to the store on the store's drive, an explicit absolute path otherwise."""
    p = Path(hint)
    return real(p if p.is_absolute() else store / p)


def alive(pid: int) -> bool:
    if not WINDOWS:
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.OpenProcess.restype = ctypes.c_void_p
    k.OpenProcess.argtypes = (ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32)
    k.WaitForSingleObject.argtypes = (ctypes.c_void_p, ctypes.c_uint32)
    k.CloseHandle.argtypes = (ctypes.c_void_p,)
    h = k.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
    if not h:
        return False
    try:
        return k.WaitForSingleObject(h, 0) == 0x102  # WAIT_TIMEOUT: still running
    finally:
        k.CloseHandle(h)


def kill(pid: int) -> None:
    if WINDOWS:
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True)
    else:
        try:
            os.kill(pid, 9)
        except OSError:
            pass


def success_texts(texts) -> list:
    return [t for t in texts if SUCCESS.search(t) and not NEGATED.search(t) and not CHECK_LABEL.match(t)]


# --- running Blender ------------------------------------------------------------------------------------------------


def blender_exe() -> Path:
    found = doctor.locate("ASRP_BLENDER", ["blender"], doctor.BLENDER_CANDIDATES)
    if found.path is None:
        pytest.skip(f"NOT VERIFIED: no Blender on this machine ({found.how})")
    return found.path


def child_env(tmp: Path) -> dict:
    """No ASRP_* of this shell, the repository as the project, and ASRP_RUNS_DIR in the test's temporary folder, so the
    add-on's own exports never land in <repo>/runs. Every Blender process of one scenario (its folders p1, p2, read
    are siblings) shares one runs folder, as a user's Blender sessions do."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("ASRP_")}
    env.update({"ASRP_PROJECT": str(REPO), "PYTHONIOENCODING": "utf-8", "ASRP_RUNS_DIR": str(tmp.parent / "asrp_runs")})
    return env


def start_blender(tmp: Path, steps: list[tuple[str, dict]]) -> tuple[subprocess.Popen, Path, list[str]]:
    tmp.mkdir(parents=True, exist_ok=True)
    spec, result = tmp / "steps.json", tmp / "result.json"
    result.unlink(missing_ok=True)
    spec.write_text(json.dumps({"result": str(result), "steps": [s for _, s in steps]}, ensure_ascii=False),
                    encoding="utf-8")
    argv = [str(blender_exe()), "--background", "--factory-startup", "--python-exit-code", "1", "--python",
            str(DRIVER), "--", str(spec)]
    log = open(tmp / "blender.log", "w", encoding="utf-8", errors="replace")  # noqa: SIM115  closed by finish_blender
    proc = subprocess.Popen(argv, stdout=log, stderr=subprocess.STDOUT, cwd=tmp, env=child_env(tmp))
    proc._log = log  # noqa: SLF001
    return proc, result, [k for k, _ in steps]


def finish_blender(proc, result: Path, keys: list[str]) -> dict:
    try:
        proc.wait(timeout=BLENDER_TIMEOUT_S)
    finally:
        if proc.poll() is None:
            kill(proc.pid)
        proc._log.close()  # noqa: SLF001
    text = Path(proc._log.name).read_text(encoding="utf-8", errors="replace")  # noqa: SLF001
    assert result.is_file(), f"Blender wrote no result (exit {proc.returncode}):\n{text[-4000:]}"
    out = json.loads(result.read_text(encoding="utf-8"))["steps"]
    assert proc.returncode == 0 and len(out) == len(keys), f"exit {proc.returncode}, {len(out)}/{len(keys)} steps:\n{text[-4000:]}"
    return dict(zip(keys, out))


def run_blender(tmp: Path, steps: list[tuple[str, dict]]) -> dict:
    return finish_blender(*start_blender(tmp, steps))


def ok(step: dict) -> dict:
    assert "exception" not in step, step["exception"]
    return step


def done(step: dict, what: str) -> dict:
    ok(step)
    assert step["finished"], f"{what} was refused or failed: {step['error']}"
    return step


class Box(dict):
    """Observations of a scenario. A step that fails is recorded; a test that needs it fails with that reason."""

    def __init__(self):
        super().__init__()
        self.errors = {}

    def step(self, name, fn):
        try:
            self[name] = fn()
        except (Exception, pytest.fail.Exception) as e:
            self.errors[name] = f"{type(e).__name__}: {e}"

    def need(self, name):
        if name not in self:
            pytest.fail(f"step {name} failed: {self.errors.get(name, 'not run (an earlier step failed)')}")
        return self[name]


# --- reading what the driver recorded -------------------------------------------------------------------------------


def scene_of(memory: dict, name: str) -> dict:
    [s] = [s for s in memory["scenes"] if s["name"] == name]
    return s


def prop(memory: dict, scene: str, key: str):
    v = scene_of(memory, scene)["props"].get(key)
    return None if v == "" else v


def ref_of(memory: dict, scene: str = "Scene") -> dict:
    raw = prop(memory, scene, "asrp_ref")
    assert isinstance(raw, str), f"scene {scene}: no asrp_ref string ({raw!r})"
    value = json.loads(raw)
    assert isinstance(value, dict) and set(value) == REF_KEYS, value
    return value


def caches(memory: dict) -> list:
    return memory["modifiers"]


def runs_spawned(run_step: dict) -> list:
    return [r for r in run_step.get("spawned", []) if r.get("run")]


def started_job(run_step: dict, what: str) -> dict:
    """The one run command the panel's Run started, held by the driver, with the request it handed over."""
    done(run_step, what)
    runs = runs_spawned(run_step)
    assert len(runs) == 1, f"{what}: the Run started {len(runs)} run commands: {[r['argv'] for r in runs]}"
    rec = runs[0]
    assert rec["held"], f"{what}: the run command was not the one held"
    argv = rec["argv"]
    args = argv[command_index(argv):]
    assert "--job" in args, f"{what}: the Run started a run without --job: {args}"
    assert "request_text" in rec, f"{what}: the --job file did not exist when the process started: {args}"
    return {"args": args, "request": json.loads(rec["request_text"])}


def flag(args: list, name: str):
    assert args.count(name) == 1, f"{name} appears {args.count(name)} times in {args}"
    return args[args.index(name) + 1]


def check_request(job: dict, base: dict, *, owner, document_id: str, binding_id: str) -> dict:
    """Spec 7: the argv of `run R <trajectory> --store S --expect-store-id U --job <request.json> --runs-dir <dir>`
    and the request fixed at start, against values the test knows independently."""
    args, req = job["args"], job["request"]
    assert args[0] == "run" and args[1] == base["R"], args
    assert real(args[2]) == real(base["motion"]), f"trajectory argument {args[2]!r}"
    assert real(flag(args, "--store")) == real(base["store"]), args
    assert flag(args, "--expect-store-id") == base["U"], args
    flag(args, "--job")
    flag(args, "--runs-dir")
    assert isinstance(req, dict) and set(req) == REQUEST_KEYS, f"request fields {sorted(req)}"
    assert is_uuid4(req["job_id"]), req
    assert req["document_id"] == document_id and is_uuid4(document_id), (req["document_id"], document_id)
    assert req["binding_id"] == binding_id and is_uuid4(binding_id), (req["binding_id"], binding_id)
    assert (req["store_id"], req["revision"]) == (base["U"], base["R"]), req
    assert req["session_id"] is None and req["parent_state_id"] is None, "a T-44 cold start: both explicitly null"
    assert req["trajectory_sha256"] == sha(base["motion"].read_bytes()), req
    assert req["target"] in ("asset", "files"), req
    if owner is None:
        assert req["owner_file"] is None, f"an unsaved document's job has owner_file null, not {req['owner_file']!r}"
    else:
        o = req["owner_file"]
        assert isinstance(o, str) and os.path.isabs(o), o
        assert o == os.path.realpath(o), f"owner_file {o!r} is not a resolved path"
        assert real(o) == real(owner), (o, str(owner))
    return req


def job_outcome(base: dict, req: dict, line: dict) -> dict:
    """The job's run folder (from the barrier line), its H, and the record S/jobs/<job_id>.json."""
    run_dir = Path(line["path"])
    rec_path = base["store"] / "jobs" / f"{req['job_id']}.json"
    record = json.loads(rec_path.read_bytes()) if rec_path.is_file() else None
    results = run_dir / "results.json"
    return {"run_dir": run_dir, "H": sha(results.read_bytes()) if results.is_file() else None, "record": record}


def check_record_complete(base: dict, req: dict, out: dict) -> None:
    rec = out["record"]
    assert rec is not None, f"no job record {req['job_id']}.json in the store"
    assert rec["request"] == req and rec["status"] == "complete", rec
    assert out["H"] is not None and rec["results_sha256"] == out["H"], (rec["results_sha256"], out["H"])
    assert resolve_run_hint(base["store"], rec["run_hint"]) == real(out["run_dir"]), rec["run_hint"]


def check_claimed(memory: dict, scene: str, H: str, r: str, where: str) -> dict:
    """Exactly one result in memory: a cache on the bound tissue of `scene`, whose receipt is this job's H and R (spec
    sections 6 and 7). The selection that names it is checked in the saved file (ruling 89: check_saved)."""
    mods = caches(memory)
    assert len(mods) == 1, f"{where}: {len(mods)} cache modifiers, not one: {[(m['object'], m['file']) for m in mods]}"
    m = mods[0]
    assert m["object_id"] == O_T and scene in m["scenes"], f"{where}: the cache is on {m['object']} ({m['object_id']})"
    assert m["show_viewport"], f"{where}: the delivered cache is not shown"
    rc = m["receipt"]
    assert isinstance(rc, dict), f"{where}: no receipt playback.json beside {m['file']}"
    assert (rc.get("results_sha256"), rc.get("revision")) == (H, r), f"{where}: receipt {rc.get('results_sha256')}"
    assert (rc.get("object_id"), rc.get("surface_id"), rc.get("layer")) == (O_T, F_T, LAYER), where
    assert isinstance(rc.get("cache"), dict) and rc["cache"].get("sha256") == m["file_sha256"], where
    return m


def read_files(tmp: Path, files: list[Path]) -> dict:
    """Saved files as a second Blender process WITHOUT the add-on reads them (tests/blender_c02_blend_read.py, ticket
    012's reader); keyed by real path."""
    tmp.mkdir(parents=True, exist_ok=True)
    job, result = tmp / "read.json", tmp / "read_result.json"
    result.unlink(missing_ok=True)
    job.write_text(json.dumps({"result": str(result), "files": [str(f) for f in files]}, ensure_ascii=False),
                   encoding="utf-8")
    argv = [str(blender_exe()), "--background", "--factory-startup", "--python-exit-code", "1", "--python",
            str(READER), "--", str(job)]
    done_ = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=900,
                           cwd=tmp, env=child_env(tmp))
    assert done_.returncode == 0 and result.is_file(), done_.stdout[-3000:] + done_.stderr[-3000:]
    return {real(f["path"]): f for f in json.loads(result.read_text(encoding="utf-8"))["files"]}


def file_props(entry: dict, scene: str = "Scene") -> dict:
    """A read Scene's custom properties, plus the three names when stored as bpy.props strings ("" = not set)."""
    assert entry["opened"], f"{entry['path']}: could not be opened by a second process: {entry['error']}"
    [s] = [s for s in entry["scenes"] if s["name"] == scene]
    out = dict(s["props"])
    for k, v in s.get("registered", {}).items():
        if out.get(k) is None and v != "":
            out[k] = v
    return out


def path_needles(folder: Path) -> list[bytes]:
    """The forms an absolute path of `folder` could take in a file: without its drive, either slash, case-folded,
    UTF-8 and UTF-16-LE (as tests/test_c02_blend_save.py searches)."""
    out = []
    for p in {str(folder), os.path.realpath(folder)}:
        tail = ntpath.splitdrive(p)[1]
        for t in {tail, tail.replace("\\", "/")}:
            out += [t.lower().encode("utf-8"), t.lower().encode("utf-16-le")]
    return out


def check_saved(entry: dict, H: str, r: str, run_dir: Path, where: str) -> None:
    """The saved file (ruling 89): the bound Scene's asrp_ref.selection names the delivered result; every cache is saved
    disabled (rulings 56, 79); no absolute path of the run folder is in the file's bytes (ruling 77)."""
    props = file_props(entry)
    raw = props.get("asrp_ref")
    assert isinstance(raw, str), f"{where}: no asrp_ref in the saved file"
    ref = json.loads(raw)
    assert isinstance(ref, dict) and set(ref) == REF_KEYS, f"{where}: {ref!r}"
    sel = ref["selection"]
    assert isinstance(sel, dict) and set(sel) == SELECTION_KEYS, f"{where}: selection {sel!r}"
    assert (sel["results_sha256"], sel["revision"], sel["object_id"], sel["surface_id"], sel["layer"]) == \
        (H, r, O_T, F_T, LAYER), f"{where}: selection {sel}"
    cached = [(o["name"], c) for o in entry["objects"] for c in o["caches"]]
    assert cached, f"{where}: the saved file holds no cache"
    assert all(not c["show_viewport"] and not c["show_render"] for _, c in cached), f"{where}: {cached}"
    data = Path(entry["raw"]).read_bytes().lower()
    assert not [n for n in path_needles(run_dir) if n in data], f"{where}: the run folder's absolute path is saved"


def check_unclaimed(memory: dict, H: str | None, where: str, before: list | None = None) -> None:
    mods = caches(memory)
    assert not [m for m in mods if isinstance(m["receipt"], dict) and m["receipt"].get("results_sha256") == H], \
        f"{where}: the job's result was delivered here"
    assert mods == (before or []), f"{where}: the caches changed: {[(m['object'], m['file']) for m in mods]}"


def texts(panel_step: dict) -> list:
    p = ok(panel_step)["panel"]
    assert not p["errors"], p["errors"]
    return [t for _, t in p["texts"]]


def run_texts(panel_step: dict) -> list:
    """What the Run panels (ASRP_PT_run*) draw: where the notice of a finished job belongs (spec 7)."""
    p = ok(panel_step)["panel"]
    assert not p["errors"], p["errors"]
    return [t for name, t in p["texts"] if name.startswith("ASRP_PT_run")]


def notice_texts(panel_step: dict) -> list:
    """Every panel but Checks, whose fixed label "(a) Motion completed" is not a notice."""
    p = ok(panel_step)["panel"]
    assert not p["errors"], p["errors"]
    return [t for name, t in p["texts"] if name != "ASRP_PT_checks"]


def too_long(steps: dict) -> list:
    out = []
    for key, s in steps.items():
        p = s.get("panel")
        if isinstance(p, dict):
            out += [(key, t) for t in p.get("too_long", [])]
        for t in s.get("seen", []) + s.get("wait", {}).get("seen", []):
            if len(t.rstrip()) > LABEL_MAX:
                out.append((key, t))
    return out


def tissue_f32_hex(dump: dict) -> str:
    [o] = [o for o in dump["objects"] if o["object_id"] == O_T]
    return o["eval_local_f32_hex"]


# --- set-up -----------------------------------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def base(tmp_path_factory):
    blender_exe()
    try:
        doctor.febio_exe()
    except FileNotFoundError:
        pytest.skip("NOT VERIFIED: FEBio is not installed")
    root = tmp_path_factory.mktemp("c02_job_owner")
    w = Box()
    store = root / "库 store"
    u, r = write_store(store)
    motion = root / "motion" / "trajectory.json"
    motion.parent.mkdir()
    shutil.copyfile(S1 / "trajectory.json", motion)
    files = root / "files 文件"
    files.mkdir()
    w.update(root=root, store=store, U=u, R=r, motion=motion, files=files, A=files / "A.blend", A2=files / "A2.blend",
             B=files / "B.blend")

    def b_run():
        """An old v1 run of S1 under a still jaw (the entry point that exists today), for B's visible layer."""
        runs = root / "runs_b"
        proc = subprocess.run([sys.executable, "-m", "asrp_core.cli", "run", str(S1 / "scene.json"),
                               str(still_motion(root / "motion_still" / "trajectory.json")), "--threads", "1",
                               "--runs-dir", str(runs)], cwd=root, capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=900)
        found = sorted(runs.iterdir()) if runs.is_dir() else []
        assert proc.returncode == 0 and len(found) == 1, f"`asrp run` for B:\n{proc.stdout[-2000:]}\n{proc.stderr[-2000:]}"
        return found[0]

    def prep_a():
        opened = {"do": "open", "store": str(store), "revision": r, "store_id": u}
        s = run_blender(root / "prep_a", [
            ("open", opened), ("save_a", {"do": "save", "how": "as", "filepath": str(w["A"])}),
            ("new", {"do": "new_scene", "name": "Second"}), ("open2", opened),
            ("back", {"do": "switch_scene", "name": "Scene"}),
            ("save_a2", {"do": "save", "how": "as", "filepath": str(w["A2"])})])
        done(s["open"], "Open of R")
        done(s["save_a"], "Save As A")
        done(s["open2"], "Open of R in a second Blender Scene")
        done(s["save_a2"], "Save As A2")
        return s

    def prep_b():
        s = run_blender(root / "prep_b", [
            ("open", {"do": "open", "store": str(store), "revision": r, "store_id": u}),
            ("attach", {"do": "attach", "results": str(w.need("b_run")), "object_id": O_T, "surface_id": F_T,
                        "layer": LAYER}),
            ("frame", {"do": "frame", "frame": B_FRAME}),
            ("save", {"do": "save", "how": "as", "filepath": str(w["B"])})])
        done(s["open"], "Open of R for B")
        done(s["attach"], "attaching B's own layer")
        done(s["save"], "Save As B")
        assert len(caches(s["save"]["memory"])) == 1, "B holds no visible layer"
        return sha(w["B"].read_bytes())

    w.step("b_run", b_run)
    w.step("prep_a", prep_a)
    w.step("prep_b", prep_b)
    return w


def copy_of(base: Box, name: str, source: str = "A") -> Path:
    """A system copy of A (or A2) in the same folder: the same bytes, so the same document id, and its own path."""
    base.need("prep_a")  # A.blend and A2.blend exist
    path = base["files"] / name
    shutil.copyfile(base[source], path)
    return path


def hold(tmp: Path, name: str, stage: str = STAGE) -> dict:
    return {"dir": str(tmp / f"hold_{name}"), "stage": stage}


def runner(base: Box, tmp: Path, name: str, h: dict) -> dict:
    return {"do": "run", "trajectory": str(base["motion"]), "runs_dir": str(tmp / f"runs_{name}"), "hold": h}


def held_line(step: dict, what: str, stage: str = STAGE) -> dict:
    ok(step)
    assert not step["timed_out"], f"{what}: the held run never reached {stage}"
    assert step["line"] is not None, f"{what}: the run ended without reaching {stage}: {step['exit']}"
    assert step["line"].get("stage") == stage and step["line"].get("path"), step["line"]
    return step["line"]


# --- guards: the helpers --------------------------------------------------------------------------------------------


def test_C02_job_owner_helpers_reproduce_the_pinned_s1_revision_and_tell_the_motions_apart(tmp_path):
    assert sha(manifest(S1)) == S1_R
    u, r = write_store(tmp_path / "s")
    assert is_uuid4(u) and r == S1_R
    for p in (tmp_path / "s" / "blobs").iterdir():
        assert sha(p.read_bytes()) == p.name
    still = json.loads(still_motion(tmp_path / "m" / "t.json").read_text(encoding="utf-8"))
    job = json.loads((S1 / "trajectory.json").read_text(encoding="utf-8"))
    assert still["frames"] == job["frames"] and still["drivers"].keys() == job["drivers"].keys()
    assert still["drivers"] != job["drivers"], "B's motion must differ from the job's, or B's numbers prove nothing"
    assert is_uuid4(str(uuid.uuid4())) and not is_uuid4(str(uuid.uuid1())) and not is_uuid4(str(uuid.uuid4()).upper())
    assert success_texts(["Job complete", "Run complete: result received"]) == ["Job complete",
                                                                               "Run complete: result received"]
    assert success_texts(["The run was cancelled", "Run failed", "Not complete", "Frame 3 / 46",
                          "(a) Motion completed"]) == []


def test_C02_job_owner_command_index_finds_the_command_word_not_a_folder_named_asrp():
    """The rule the driver and the tests use to find the core's command word in a command line the add-on built: a
    project folder named asrp (the main checkout is E:/.../asrp) must not be taken for the command."""
    uv = r"C:\Users\x\.local\bin\uv.exe"
    for project in (r"E:\Codebase\asrp", r"E:\Codebase\asrp\.claude\worktrees\agent-x", "/home/u/asrp"):
        argv = [uv, "run", "--no-sync", "--project", project, "asrp", "run", "R", "t.json", "--job", "q.json"]
        assert argv[command_index(argv)] == "run", (project, command_index(argv))
        argv = [uv, "run", "--no-sync", "--project", project, "asrp", "jobs", "list", "--store", r"E:\asrp\store"]
        assert argv[command_index(argv):command_index(argv) + 2] == ["jobs", "list"], project
    assert command_index([sys.executable, "-B", "-m", "asrp_core.cli", "run", "R"]) == 4
    assert command_index([r"E:\asrp\.venv\Scripts\asrp.exe", "scene", "inspect"]) == 1
    assert command_index([uv, "run", "python", "x.py"]) is None
    old = next(i for i, a in enumerate([uv, "run", "--project", r"E:\Codebase\asrp", "asrp", "run"])
               if Path(a).name.lower() == "asrp")
    assert old == 3, "the previous rule took the project folder: this test would prove nothing"


STAND_IN = """
import json, msvcrt, os, sys
fd = msvcrt.open_osfhandle(int(os.environ["ASRP_TEST_BARRIER_PIPE"]), os.O_WRONLY | os.O_BINARY)
with os.fdopen(fd, "wb") as s:
    s.write((json.dumps({"stage": os.environ["ASRP_TEST_BARRIER"], "pid": os.getpid(), "path": "x"}) + "\\n").encode())
if not sys.stdin.buffer.read(1):
    os._exit(1)
print("released", flush=True)
"""


@pytest.mark.skipif(not WINDOWS, reason="the stand-in child opens the pipe as a Windows handle")
@pytest.mark.parametrize("how", ["release", "kill"])
def test_C02_job_owner_hold_shim_holds_releases_and_kills_a_child_at_its_barrier(tmp_path, how):
    folder = tmp_path / "hold"
    proc = subprocess.Popen([sys.executable, "-B", str(SHIM), str(folder), "some_stage", "--", sys.executable, "-c",
                             STAND_IN], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    try:
        t0 = time.monotonic()
        while not (folder / "reached.json").is_file():
            assert proc.poll() is None and time.monotonic() - t0 < 60, "the barrier line never arrived"
            time.sleep(0.05)
        line = json.loads((folder / "reached.json").read_text(encoding="utf-8"))
        assert line["stage"] == "some_stage" and alive(line["pid"])
        time.sleep(0.5)
        assert proc.poll() is None and alive(line["pid"]), "the child did not wait at its barrier"
        (folder / how).write_bytes(b"")
        out, _ = proc.communicate(timeout=60)
    finally:
        if proc.poll() is None:
            proc.kill()
    result = json.loads((folder / "exit.json").read_text(encoding="utf-8"))
    assert result["code"] == proc.returncode
    if how == "release":
        assert proc.returncode == 0 and b"released" in out, out
    else:
        assert proc.returncode != 0 and b"released" not in out and not alive(line["pid"]), out


# --- check 1: A starts, B is opened while the job runs, B is untouched, A takes the result once ----------------------


@pytest.fixture(scope="module")
def main(base, tmp_path_factory):
    tmp = tmp_path_factory.mktemp("main")
    w = Box()

    def run():
        a1 = copy_of(base, "A1 文件.blend")
        a1_sha = sha(a1.read_bytes())
        b = str(base["B"])
        h = hold(tmp, "main")
        p1 = run_blender(tmp / "p1", [
            ("b_open", {"do": "open_file", "filepath": b}), ("b0_dump", {"do": "dump"}), ("b0_panel", {"do": "panel"}),
            ("a_open", {"do": "open_file", "filepath": str(a1)}),
            ("run", runner(base, tmp, "main", h)),
            ("held", {"do": "wait_hold", "dir": h["dir"]}), ("a_held_panel", {"do": "panel"}),
            ("b_open_held", {"do": "open_file", "filepath": b}), ("b_held_settle", {"do": "settle", "ticks": 10}),
            ("b_held_mem", {"do": "memory"}), ("b_held_dump", {"do": "dump"}), ("b_held_panel", {"do": "panel"}),
            ("release", {"do": "release", "dir": h["dir"]}),
            ("b_after_settle", {"do": "settle", "dir": h["dir"]}),
            ("b_after_mem", {"do": "memory"}), ("b_after_dump", {"do": "dump"}), ("b_after_panel", {"do": "panel"}),
            ("b_sha", {"do": "sha", "path": b}),
            ("a_back", {"do": "open_file", "filepath": str(a1)}), ("a_back_settle", {"do": "settle"}),
            ("a_claimed_mem", {"do": "memory"}), ("a_claimed_panel", {"do": "panel"}),
            ("a_claimed_sha", {"do": "sha", "path": str(a1)}),
            ("a_frame",{"do": "frame", "frame": CHECK_FRAME}), ("a_frame_dump", {"do": "dump"}),
            ("a_more", {"do": "settle"}), ("a_more_mem", {"do": "memory"}),
            ("a_save", {"do": "save", "how": "save"}),
            ("a_reload", {"do": "open_file", "filepath": str(a1)}), ("a_reload_settle", {"do": "settle"}),
            ("a_reload_mem", {"do": "memory"}),
            ("b_final", {"do": "open_file", "filepath": b}), ("b_final_settle", {"do": "settle"}),
            ("b_final_mem", {"do": "memory"}), ("b_final_dump", {"do": "dump"})])
        p2 = run_blender(tmp / "p2", [
            ("a_open", {"do": "open_file", "filepath": str(a1)}), ("a_settle", {"do": "settle"}),
            ("a_mem", {"do": "memory"}), ("a_panel", {"do": "panel"}),
            ("b_open", {"do": "open_file", "filepath": b}), ("b_settle", {"do": "settle"}),
            ("b_mem", {"do": "memory"}), ("b_dump", {"do": "dump"}), ("b_sha", {"do": "sha", "path": b})])
        saved = read_files(tmp / "read", [a1])[real(a1)]
        return {"a1": a1, "a1_sha": a1_sha, "p1": p1, "p2": p2, "hold": h, "saved": saved}

    w.step("run", run)
    return w


def main_job(base, main) -> tuple[dict, dict, dict]:
    m = main.need("run")
    p1 = m["p1"]
    a_mem = ok(p1["a_open"])["memory"]
    job = started_job(p1["run"], "Run in A")
    req = check_request(job, base, owner=m["a1"], document_id=prop(a_mem, "Scene", "asrp_document_id"),
                        binding_id=ref_of(a_mem)["binding_id"])
    line = held_line(p1["held"], "Run in A")
    return m, req, job_outcome(base, req, line)


def test_C02_job_owner_run_seals_the_starting_document_binding_and_revision(base, main):
    """The Run hands the core `run R <trajectory> --store S --expect-store-id U --job <request> --runs-dir D` with the
    request of spec 7 fixed at start; the record ends complete with this run's H."""
    m, req, out = main_job(base, main)
    check_record_complete(base, req, out)
    print("\nC02 job delivered:", json.dumps({
        "job_id": req["job_id"], "document_id": req["document_id"], "binding_id": req["binding_id"],
        "owner_file": req["owner_file"], "U": req["store_id"], "R": req["revision"], "session_id": req["session_id"],
        "parent_state_id": req["parent_state_id"], "H": out["H"], "run_dir": str(out["run_dir"]),
        "claimed_by": [c["file"] for c in caches(ok(m["p1"]["a_claimed_mem"])["memory"])]}, ensure_ascii=False))


def test_C02_job_owner_b_opened_mid_run_keeps_its_mesh_frame_layer_banner_and_bytes(base, main):
    """B, opened while A's job is held and while it finishes: its caches, marks, binding, frame, evaluated mesh and every
    panel text stay as they were before A's run started, and B.blend's bytes are those saved at set-up."""
    m, req, out = main_job(base, main)
    p1, p2 = m["p1"], m["p2"]
    b0 = ok(p1["b_open"])["memory"]
    assert len(caches(b0)) == 1 and caches(b0)[0]["show_viewport"], "B's own layer is not visible: this proves nothing"
    d0, t0 = ok(p1["b0_dump"])["dump"], texts(p1["b0_panel"])
    assert d0["frame"] == B_FRAME
    for when, mem, dump, panel in (("while held", "b_held_mem", "b_held_dump", "b_held_panel"),
                                   ("after the job ended", "b_after_mem", "b_after_dump", "b_after_panel"),
                                   ("after A took the result", "b_final_mem", "b_final_dump", None)):
        mm = ok(p1[mem])["memory"]
        assert caches(mm) == caches(b0), f"B {when}: its caches changed: {caches(mm)}"
        assert mm["meshes"] == b0["meshes"], f"B {when}: mesh marks changed"
        for key in ("asrp_ref", "asrp_document_id", "asrp_first_save_owner"):
            assert prop(mm, "Scene", key) == prop(b0, "Scene", key), f"B {when}: {key} changed"
        assert scene_of(mm, "Scene")["objects"] == scene_of(b0, "Scene")["objects"], f"B {when}: objects changed"
        assert ok(p1[dump])["dump"] == d0, f"B {when}: the frame or the evaluated mesh changed"
        if panel:
            assert texts(p1[panel]) == t0, f"B {when}: the panels draw {texts(p1[panel])}, before {t0}"
    settled = ok(p1["b_after_settle"])
    assert settled["exit"] is not None, "the job never ended while B was open"
    shown = settled["wait"]["seen"] + settled["seen"] + ok(p1["b_held_settle"])["seen"]
    assert all(t in t0 for t in shown), f"B showed something of A's job while it ran: {set(shown) - set(t0)}"
    assert p1["b_sha"]["sha256"] == base.need("prep_b"), "B.blend's bytes changed"
    pb = ok(p2["b_mem"])["memory"]
    assert caches(pb) == caches(b0) and ok(p2["b_dump"])["dump"] == d0, "B in a new process is not as saved"
    assert p2["b_sha"]["sha256"] == base["prep_b"]


def test_C02_job_owner_back_in_a_the_result_is_taken_once_with_this_jobs_numbers(base, main):
    m, req, out = main_job(base, main)
    p1 = m["p1"]
    a0 = ok(p1["a_open"])["memory"]
    assert caches(a0) == [], "A started with a cache: this proves nothing"
    done(p1["a_back"], "reopening A")
    mem = ok(p1["a_claimed_mem"])["memory"]
    check_claimed(mem, "Scene", out["H"], base["R"], "A after the job")
    assert scene_of(mem, "Scene")["objects"] == scene_of(a0, "Scene")["objects"], "the claim made new objects"
    assert ref_of(mem)["binding_id"] == req["binding_id"] and ref_of(mem)["revision"] == base["R"]
    # the delivered cache plays THIS job's array: float32 of the run folder's physics/display.npy at that frame
    array = np.load(out["run_dir"] / "physics" / "display.npy", allow_pickle=False)
    dump = ok(p1["a_frame_dump"])["dump"]
    assert dump["frame"] == CHECK_FRAME
    assert tissue_f32_hex(dump) == array[CHECK_FRAME].astype("<f4").tobytes().hex(), "A plays other numbers"
    assert success_texts(run_texts(p1["a_claimed_panel"])), \
        f"no notice in A's Run panel after the claim: {run_texts(p1['a_claimed_panel'])}"
    for key in ("a_more_mem", "a_reload_mem"):  # more polls, and File > Open of A again: still one
        check_claimed(ok(p1[key])["memory"], "Scene", out["H"], base["R"], f"A ({key})")
    assert not too_long(p1), too_long(p1)


def test_C02_job_owner_a_claim_does_not_write_the_file_and_the_save_names_the_result(base, main):
    """Ruling 89: a claim does not write the .blend (A's bytes right after it are those copied before the run); after
    Blender's Save the file's asrp_ref.selection names this job's result, its caches are saved disabled (rulings 56,
    79) and no absolute path of the run folder is in it (ruling 77). Read by a second Blender without the add-on."""
    m, req, out = main_job(base, main)
    p1 = m["p1"]
    check_claimed(ok(p1["a_claimed_mem"])["memory"], "Scene", out["H"], base["R"], "A after the job")
    assert ok(p1["a_claimed_sha"])["sha256"] == m["a1_sha"], "the claim wrote A.blend"
    done(p1["a_save"], "Save of A after the claim")
    check_saved(m["saved"], out["H"], base["R"], out["run_dir"], "A1 saved after the claim")


def _jobs_lists(argvs: list) -> list:
    out = []
    for argv in argvs:
        c = command_index(argv)
        if c is not None and argv[c:c + 2] == ["jobs", "list"]:
            out.append(argv[c + 2:])
    return out


def test_C02_job_owner_the_job_list_is_asked_on_load_and_child_end_never_per_tick_with_the_same_owner_bytes(
        base, main, save_copy):
    """Ruling 71: while a run merely ticks (held at its barrier: in A, and in B after B's load) the add-on starts no
    `asrp jobs list`; it asks when A is loaded and when its own child ends (A5 open at the end); every query for the
    document passes the request's owner_file byte for byte (ruling 30)."""
    m, req, out = main_job(base, main)
    p1 = m["p1"]
    for key in ("held", "b_held_settle"):
        assert not _jobs_lists(ok(p1[key])["spawned_during"]), f"{key}: a jobs list while the run only ticked"
    on_load = [a for a in _jobs_lists(ok(p1["a_back"])["spawned_during"] + p1["a_back_settle"]["spawned_during"])
               if flag(a, "--document") == req["document_id"]]
    assert on_load, "A was loaded and no jobs list was asked for its document"
    every = [a for s in p1.values() for a in _jobs_lists(s.get("spawned_during", []))
             if flag(a, "--document") == req["document_id"]]
    assert all(flag(a, "--owner-file") == req["owner_file"] and flag(a, "--binding") == req["binding_id"] and
               flag(a, "--expect-store-id") == base["U"] for a in every), every
    s = save_copy.need("run")["s"]
    req5 = started_job(s["run"], "Run in A5")["request"]
    assert not _jobs_lists(ok(s["held"])["spawned_during"]), "a jobs list while A5's run only ticked"
    at_end = [a for a in _jobs_lists(ok(s["settle"])["spawned_during"]) if flag(a, "--document") == req5["document_id"]]
    assert at_end and all(flag(a, "--owner-file") == req5["owner_file"] for a in at_end), \
        f"no jobs list (with the request's owner bytes) when A5's child ended: {at_end}"


def test_C02_job_owner_a_reopened_by_a_new_blender_process_gets_no_second_result(base, main):
    m, req, out = main_job(base, main)
    p2 = m["p2"]
    done(p2["a_open"], "opening A in a new process")
    mem = ok(p2["a_mem"])["memory"]
    check_claimed(mem, "Scene", out["H"], base["R"], "A in a new process")
    assert not too_long(p2), too_long(p2)


# --- check 2: under the same U and R, only the file and binding that started the job receive it ----------------------


@pytest.fixture(scope="module")
def other_scene(base, tmp_path_factory):
    tmp, w = tmp_path_factory.mktemp("other_scene"), Box()

    def run():
        a2 = copy_of(base, "A2 copy.blend", "A2")
        h = hold(tmp, "scene")
        s = run_blender(tmp / "p", [
            ("open", {"do": "open_file", "filepath": str(a2)}),
            ("run", runner(base, tmp, "scene", h)), ("held", {"do": "wait_hold", "dir": h["dir"]}),
            ("second", {"do": "switch_scene", "name": "Second"}),
            ("release", {"do": "release", "dir": h["dir"]}), ("settle", {"do": "settle", "dir": h["dir"]}),
            ("in_second", {"do": "memory"}),
            ("first", {"do": "switch_scene", "name": "Scene"}), ("settle2", {"do": "settle"}),
            ("in_first", {"do": "memory"})])
        return {"a2": a2, "s": s}

    w.step("run", run)
    return w


def test_C02_job_owner_another_bound_scene_of_the_same_file_does_not_receive(base, other_scene):
    o = other_scene.need("run")
    s = o["s"]
    opened = ok(s["open"])["memory"]
    job = started_job(s["run"], "Run in Scene")
    first, second = ref_of(opened, "Scene"), ref_of(opened, "Second")
    assert first["binding_id"] != second["binding_id"] and (second["store_id"], second["revision"]) == (base["U"], base["R"])
    req = check_request(job, base, owner=o["a2"], document_id=prop(opened, "Scene", "asrp_document_id"),
                        binding_id=first["binding_id"])
    out = job_outcome(base, req, held_line(s["held"], "Run in Scene"))
    check_record_complete(base, req, out)
    for key in ("in_second", "in_first"):
        mem = ok(s[key])["memory"]
        assert not [c for c in caches(mem) if "Second" in c["scenes"]], f"{key}: a cache reached the other Scene"
        assert ref_of(mem, "Second")["selection"] is None, f"{key}: the other Scene's selection changed"
    check_claimed(ok(s["in_first"])["memory"], "Scene", out["H"], base["R"], "the starting Scene")


@pytest.fixture(scope="module")
def copied(base, tmp_path_factory):
    tmp, w = tmp_path_factory.mktemp("copied"), Box()

    def run():
        a3, a3c = copy_of(base, "A3.blend"), copy_of(base, "A3 system copy.blend")
        h = hold(tmp, "copy")
        s = run_blender(tmp / "p", [
            ("open", {"do": "open_file", "filepath": str(a3)}),
            ("run", runner(base, tmp, "copy", h)), ("held", {"do": "wait_hold", "dir": h["dir"]}),
            ("copy_open", {"do": "open_file", "filepath": str(a3c)}),
            ("release", {"do": "release", "dir": h["dir"]}), ("settle", {"do": "settle", "dir": h["dir"]}),
            ("copy_mem", {"do": "memory"}),
            ("a_open", {"do": "open_file", "filepath": str(a3)}), ("a_settle", {"do": "settle"}),
            ("a_mem", {"do": "memory"}),
            ("copy_again", {"do": "open_file", "filepath": str(a3c)}), ("copy_settle", {"do": "settle"}),
            ("copy_mem2", {"do": "memory"})])
        return {"a3": a3, "a3c": a3c, "s": s}

    w.step("run", run)
    return w


def test_C02_job_owner_a_system_copy_with_the_same_document_id_on_another_path_does_not_receive(base, copied):
    c = copied.need("run")
    s = c["s"]
    opened = ok(s["open"])["memory"]
    copy_opened = ok(s["copy_open"])["memory"]
    assert prop(copy_opened, "Scene", "asrp_document_id") == prop(opened, "Scene", "asrp_document_id"), \
        "the byte copy should carry the same document id: this proves nothing"
    req = check_request(started_job(s["run"], "Run in A3"), base, owner=c["a3"],
                        document_id=prop(opened, "Scene", "asrp_document_id"), binding_id=ref_of(opened)["binding_id"])
    out = job_outcome(base, req, held_line(s["held"], "Run in A3"))
    check_record_complete(base, req, out)
    check_unclaimed(ok(s["copy_mem"])["memory"], out["H"], "the system copy while the job ended")
    check_claimed(ok(s["a_mem"])["memory"], "Scene", out["H"], base["R"], "A3")
    check_unclaimed(ok(s["copy_mem2"])["memory"], out["H"], "the system copy opened after A3 took it")


@pytest.fixture(scope="module")
def save_as(base, tmp_path_factory):
    tmp, w = tmp_path_factory.mktemp("save_as"), Box()

    def run():
        a4 = copy_of(base, "A4.blend")
        c4 = base["files"] / "C4 saved as.blend"
        h = hold(tmp, "as")
        s = run_blender(tmp / "p", [
            ("open", {"do": "open_file", "filepath": str(a4)}),
            ("run", runner(base, tmp, "as", h)), ("held", {"do": "wait_hold", "dir": h["dir"]}),
            ("save_as", {"do": "save", "how": "as", "filepath": str(c4)}),
            ("release", {"do": "release", "dir": h["dir"]}), ("settle", {"do": "settle", "dir": h["dir"]}),
            ("c_mem", {"do": "memory"}),
            ("a_open", {"do": "open_file", "filepath": str(a4)}), ("a_settle", {"do": "settle"}),
            ("a_mem", {"do": "memory"}),
            ("c_open", {"do": "open_file", "filepath": str(c4)}), ("c_settle", {"do": "settle"}),
            ("c_mem2", {"do": "memory"})])
        return {"a4": a4, "c4": c4, "s": s}

    w.step("run", run)
    return w


def test_C02_job_owner_save_as_during_the_run_leaves_the_result_to_the_original(base, save_as):
    c = save_as.need("run")
    s = c["s"]
    opened = ok(s["open"])["memory"]
    req = check_request(started_job(s["run"], "Run in A4"), base, owner=c["a4"],
                        document_id=prop(opened, "Scene", "asrp_document_id"), binding_id=ref_of(opened)["binding_id"])
    out = job_outcome(base, req, held_line(s["held"], "Run in A4"))
    after = done(s["save_as"], "Save As during the run")["memory"]
    assert real(after["filepath"]) == real(c["c4"])
    assert prop(after, "Scene", "asrp_document_id") != req["document_id"], "Save As kept the document id (ticket 012)"
    check_record_complete(base, req, out)
    check_unclaimed(ok(s["c_mem"])["memory"], out["H"], "the Save As file, current when the job ended")
    check_claimed(ok(s["a_mem"])["memory"], "Scene", out["H"], base["R"], "A4 reopened")
    check_unclaimed(ok(s["c_mem2"])["memory"], out["H"], "the Save As file reopened")


@pytest.fixture(scope="module")
def save_copy(base, tmp_path_factory):
    tmp, w = tmp_path_factory.mktemp("save_copy"), Box()

    def run():
        a5 = copy_of(base, "A5.blend")
        d5 = base["files"] / "D5 copy.blend"
        h = hold(tmp, "copy")
        s = run_blender(tmp / "p", [
            ("open", {"do": "open_file", "filepath": str(a5)}),
            ("run", runner(base, tmp, "copy", h)), ("held", {"do": "wait_hold", "dir": h["dir"]}),
            ("held_panel", {"do": "panel"}),
            ("save_copy", {"do": "save", "how": "copy", "filepath": str(d5)}),
            ("release", {"do": "release", "dir": h["dir"]}), ("settle", {"do": "settle", "dir": h["dir"]}),
            ("a_mem", {"do": "memory"}), ("a_panel", {"do": "panel"}),
            ("d_open", {"do": "open_file", "filepath": str(d5)}), ("d_settle", {"do": "settle"}),
            ("d_mem", {"do": "memory"})])
        return {"a5": a5, "d5": d5, "s": s}

    w.step("run", run)
    return w


def test_C02_job_owner_save_copy_during_the_run_the_open_original_receives_in_place_the_copy_never(base, save_copy):
    c = save_copy.need("run")
    s = c["s"]
    opened = ok(s["open"])["memory"]
    req = check_request(started_job(s["run"], "Run in A5"), base, owner=c["a5"],
                        document_id=prop(opened, "Scene", "asrp_document_id"), binding_id=ref_of(opened)["binding_id"])
    out = job_outcome(base, req, held_line(s["held"], "Run in A5"))
    after = done(s["save_copy"], "Save Copy during the run")["memory"]
    assert real(after["filepath"]) == real(c["a5"]) and prop(after, "Scene", "asrp_document_id") == req["document_id"]
    check_record_complete(base, req, out)
    check_claimed(ok(s["a_mem"])["memory"], "Scene", out["H"], base["R"], "A5, open when the job ended")
    assert success_texts(run_texts(s["a_panel"])), f"no notice in A5's Run panel: {run_texts(s['a_panel'])}"
    d = ok(s["d_mem"])["memory"]
    assert prop(d, "Scene", "asrp_document_id") != req["document_id"], "the Save Copy kept the document id"
    check_unclaimed(d, out["H"], "the Save Copy file")


def test_C02_job_owner_the_existing_progress_line_runs_in_the_starting_file(base, save_copy):
    """Regression (ticket check 2): while the job runs in the open starting file, the Run's progress shows real frames
    (the panel's existing "Frame N / M" line, fed by the command's progress lines) and no line exceeds 34 characters."""
    s = save_copy.need("run")["s"]
    started_job(s["run"], "Run in A5")
    held_line(s["held"], "Run in A5")
    seen =ok(s["settle"])["wait"]["seen"] + ok(s["settle"])["seen"]
    frames = [t for t in seen if re.search(r"\bFrame [1-9]\d* / \d+", t)]
    assert frames, f"no progress line with a frame above 0 while the job ran: {seen}"
    assert not too_long(s), too_long(s)


@pytest.fixture(scope="module")
def unnamed(base, tmp_path_factory):
    tmp, w = tmp_path_factory.mktemp("unnamed"), Box()

    def run():
        base.need("prep_a")
        n6, n6c = base["files"] / "N6 first save.blend", base["files"] / "N6 copy.blend"
        n6p = base["files"] / "N6 copy before the first save.blend"
        h = hold(tmp, "unnamed")
        s = run_blender(tmp / "p1", [
            ("open", {"do": "open", "store": str(base["store"]), "revision": base["R"], "store_id": base["U"]}),
            ("mem0", {"do": "memory"}),
            ("run", runner(base, tmp, "unnamed", h)), ("held", {"do": "wait_hold", "dir": h["dir"]}),
            ("pre_copy", {"do": "save", "how": "copy", "filepath": str(n6p)}),
            ("first_save", {"do": "save", "how": "as", "filepath": str(n6)}),
            ("save_copy", {"do": "save", "how": "copy", "filepath": str(n6c)}),
            ("release", {"do": "release", "dir": h["dir"]}), ("settle", {"do": "settle", "dir": h["dir"]}),
            ("n_mem", {"do": "memory"}), ("n_save", {"do": "save", "how": "save"}),
            ("p_open", {"do": "open_file", "filepath": str(n6p)}), ("p_settle", {"do": "settle"}),
            ("p_mem", {"do": "memory"}),
            ("c_open", {"do": "open_file", "filepath": str(n6c)}), ("c_settle", {"do": "settle"}),
            ("c_mem", {"do": "memory"})])
        files = read_files(tmp / "read", [n6, n6p, n6c])
        p2 = run_blender(tmp / "p2", [
            ("n_open", {"do": "open_file", "filepath": str(n6)}), ("n_settle", {"do": "settle"}),
            ("n_mem", {"do": "memory"}),
            ("p_open", {"do": "open_file", "filepath": str(n6p)}), ("p_settle", {"do": "settle"}),
            ("p_mem", {"do": "memory"}),
            ("c_open", {"do": "open_file", "filepath": str(n6c)}), ("c_settle", {"do": "settle"}),
            ("c_mem", {"do": "memory"})])
        return {"n6": n6, "n6p": n6p, "n6c": n6c, "s": s, "p2": p2, "files": files}

    w.step("run", run)
    return w


def test_C02_job_owner_an_unnamed_document_first_saved_mid_run_receives_its_copy_does_not(base, unnamed):
    c = unnamed.need("run")
    s, p2 = c["s"], c["p2"]
    done(s["open"], "Open of R in an unsaved file")
    m0 = ok(s["mem0"])["memory"]
    assert m0["filepath"] == ""
    doc = prop(m0, "Scene", "asrp_document_id")
    req = check_request(started_job(s["run"], "Run in the unsaved file"), base, owner=None, document_id=doc,
                        binding_id=ref_of(m0)["binding_id"])
    out = job_outcome(base, req, held_line(s["held"], "Run in the unsaved file"))
    pre = done(s["pre_copy"], "Save Copy of the never-saved document")["memory"]
    assert pre["filepath"] == "" and prop(pre, "Scene", "asrp_document_id") == doc, "a copy must put memory back"
    first = done(s["first_save"], "the first save")["memory"]
    assert prop(first, "Scene", "asrp_document_id") == doc, "the first save must keep the unsaved document's id"
    done(s["save_copy"], "Save Copy of the first-saved file")
    check_record_complete(base, req, out)
    check_claimed(ok(s["n_mem"])["memory"], "Scene", out["H"], base["R"], "the first-saved file")
    for key in ("p_mem", "c_mem"):
        check_unclaimed(ok(s[key])["memory"], out["H"], f"a Save Copy ({key})")
    check_claimed(ok(p2["n_mem"])["memory"], "Scene", out["H"], base["R"], "the first-saved file in a new process")
    for key in ("p_mem", "c_mem"):
        check_unclaimed(ok(p2[key])["memory"], out["H"], f"a Save Copy in a new process ({key})")
    # ruling 76, on the files themselves (a second Blender without the add-on): only the real first save carries the
    # document's id and its owner; neither copy does
    files = c["files"]
    n = file_props(files[real(c["n6"])])
    assert n.get("asrp_document_id") == doc and real(n.get("asrp_first_save_owner") or "?") == real(c["n6"]), n
    for path in (c["n6p"], c["n6c"]):
        p = file_props(files[real(path)])
        assert p.get("asrp_document_id") != doc and not p.get("asrp_first_save_owner"), (path.name, p)
    check_saved(files[real(c["n6"])], out["H"], base["R"], out["run_dir"], "N6 saved after the claim")


@pytest.fixture(scope="module")
def edited(base, tmp_path_factory):
    """A starts a job at R; while it is held, A is edited to R' in a second Blender process (Physics setup, Apply,
    Save, ticket 013); the job then ends and A at R' is opened."""
    tmp, w = tmp_path_factory.mktemp("edited"), Box()

    def run():
        a7 = copy_of(base, "A7.blend")
        h = hold(tmp, "edit")
        held_flag, edited_flag = tmp / "held.flag", tmp / "edited.flag"
        proc, result, keys = start_blender(tmp / "p1", [
            ("open", {"do": "open_file", "filepath": str(a7)}),
            ("run", runner(base, tmp, "edit", h)), ("held", {"do": "wait_hold", "dir": h["dir"]}),
            ("signal", {"do": "touch", "path": str(held_flag)}),
            ("wait_edit", {"do": "wait_file", "path": str(edited_flag)}),
            ("release", {"do": "release", "dir": h["dir"]}), ("settle", {"do": "settle", "dir": h["dir"]}),
            ("a_open", {"do": "open_file", "filepath": str(a7)}), ("a_settle", {"do": "settle"}),
            ("a_mem", {"do": "memory"}), ("a_panel", {"do": "panel"}),
            ("attach", {"do": "attach", "results_from_hold": h["dir"], "object_id": O_T, "surface_id": F_T,
                        "layer": LAYER}),
            ("attached_mem", {"do": "memory"}), ("attached_panel", {"do": "panel"})])
        try:
            t0 = time.monotonic()
            while not held_flag.is_file() and proc.poll() is None and time.monotonic() - t0 < 600:
                time.sleep(0.2)
            edit = None
            if held_flag.is_file():
                edit = run_blender(tmp / "p2", [
                    ("open", {"do": "open_file", "filepath": str(a7)}),
                    ("set", {"do": "set", "owner_id": O_T, "field": "material.E_mpa", "value": 0.03}),
                    ("apply", {"do": "apply"}), ("save", {"do": "save", "how": "save"})])
        finally:
            edited_flag.write_bytes(b"")
            p1 = finish_blender(proc, result, keys)
        return {"a7": a7, "p1": p1, "p2": edit}

    w.step("run", run)
    return w


def test_C02_job_owner_a_document_edited_to_another_revision_gets_no_automatic_claim_but_can_open_it(base, edited):
    c = edited.need("run")
    p1, p2 = c["p1"], c["p2"]
    opened = ok(p1["open"])["memory"]
    req = check_request(started_job(p1["run"], "Run in A7"), base, owner=c["a7"],
                        document_id=prop(opened, "Scene", "asrp_document_id"), binding_id=ref_of(opened)["binding_id"])
    out = job_outcome(base, req, held_line(p1["held"], "Run in A7"))
    assert p2 is not None, "the edit process never started"
    ok(p2["set"])
    done(p2["apply"], "Apply of an E edit in A7")
    r2 = ref_of(done(p2["save"], "saving A7 at R'")["memory"])["revision"]
    assert r2 != base["R"], "the edit did not move A7 to another revision: this proves nothing"
    check_record_complete(base, req, out)
    mem = ok(p1["a_mem"])["memory"]
    assert ref_of(mem)["revision"] == r2
    check_unclaimed(mem, out["H"], "A7 at R' (no automatic claim of the R job)")
    texts(p1["a_panel"])  # drawn without error; a line saying an old-revision job has finished is allowed
    # opening the old result explicitly goes through the cross-revision check of spec 6 onto the same surface
    done(p1["attach"], "explicitly opening the R job's result in A7 at R'")
    att = ok(p1["attached_mem"])["memory"]
    mods = caches(att)
    assert len(mods) == 1 and mods[0]["receipt"]["results_sha256"] == out["H"], mods
    assert mods[0]["receipt"]["revision"] == base["R"] and ref_of(att)["revision"] == r2
    tissue = [marks for marks in att["meshes"].values() if marks.get("asrp_object_id") == O_T]
    assert tissue and all(t.get("asrp_revision") == r2 for t in tissue), "the mesh must keep R'"
    shown = " ".join(texts(p1["attached_panel"]))
    assert any(t in shown for t in PROVENANCE_TEXTS) and base["R"][:7] in shown, shown


# --- a Run's start hides the shown result; a delivery the attach check refuses (rulings 75, 90) ------------------------


@pytest.fixture(scope="module")
def refused(base, tmp_path_factory):
    """A11 is a byte copy of B (a layer shown at frame 30) and stays open for the whole job. The job is held at
    `results_committed` (ruling 33: results.json installed, record not yet complete); one byte of the run's
    physics/display.npy is flipped (same size), which the job list does not hash again (ruling 69) but the attach check
    of spec 6 does; then the job ends and the add-on attempts the delivery in A11, which must refuse it. An explicit
    attach while a run goes is refused today ("A run is in progress"), so the state compared is the one just before the
    attempt (ruling 90)."""
    tmp, w = tmp_path_factory.mktemp("refused"), Box()

    def run():
        base.need("prep_b")
        a11 = base["files"] / "A11 shows a layer.blend"
        shutil.copyfile(base["B"], a11)
        h = hold(tmp, "refused", "results_committed")
        s = run_blender(tmp / "p", [
            ("open", {"do": "open_file", "filepath": str(a11)}),
            ("run", runner(base, tmp, "refused", h)), ("started_mem", {"do": "memory"}),
            ("held", {"do": "wait_hold", "dir": h["dir"]}),
            ("flip", {"do": "flip", "from_hold": h["dir"], "rel": "physics/display.npy"}),
            ("before_mem", {"do": "memory"}), ("before_dump", {"do": "dump"}), ("before_panel", {"do": "panel"}),
            ("release", {"do": "release", "dir": h["dir"]}), ("settle", {"do": "settle", "dir": h["dir"]}),
            ("mem", {"do": "memory"}), ("dump", {"do": "dump"}), ("panel", {"do": "panel"})])
        return {"a11": a11, "s": s}

    w.step("run", run)
    return w


def test_C02_job_owner_the_runs_start_hides_the_result_that_was_shown(base, refused):
    """Kept behaviour (ruling 90; `start_run` today): when the Run starts, the result the Scene showed is no longer shown."""
    c = refused.need("run")
    s = c["s"]
    opened = ok(s["open"])["memory"]
    assert len(caches(opened)) == 1 and caches(opened)[0]["show_viewport"], "A11 shows no layer: this proves nothing"
    started_job(s["run"], "Run in A11")
    shown = [m for m in caches(ok(s["started_mem"])["memory"]) if m["show_viewport"]]
    assert not shown, f"the Run started and the old result is still shown: {shown}"


def test_C02_job_owner_a_refused_delivery_keeps_the_scene_as_it_was_just_before_the_attempt(base, refused):
    """Rulings 75 and 90: the delivery of a job whose array no longer matches its manifest is refused; the Scene stays
    exactly as it was just before the attempt (caches, objects, frame, evaluated mesh), a Run panel line says why, and
    no panel says the result arrived."""
    c = refused.need("run")
    s = c["s"]
    opened = ok(s["open"])["memory"]
    req = check_request(started_job(s["run"], "Run in A11"), base, owner=c["a11"],
                        document_id=prop(opened, "Scene", "asrp_document_id"), binding_id=ref_of(opened)["binding_id"])
    out = job_outcome(base, req, held_line(s["held"], "Run in A11", "results_committed"))
    ok(s["flip"])
    assert ok(s["settle"])["exit"] is not None and s["settle"]["exit"]["code"] == 0, s["settle"]["exit"]
    check_record_complete(base, req, out)  # the record is complete: only the attach check can catch the flipped byte
    before, after = ok(s["before_mem"])["memory"], ok(s["mem"])["memory"]
    assert caches(after) == caches(before), f"the refused delivery changed the caches: {caches(after)}"
    assert scene_of(after, "Scene")["objects"] == scene_of(before, "Scene")["objects"], "objects changed"
    assert ok(s["dump"])["dump"] == ok(s["before_dump"])["dump"], "the frame or the evaluated mesh changed"
    assert not success_texts(notice_texts(s["panel"])), notice_texts(s["panel"])
    new = [t for t in run_texts(s["panel"]) if t not in run_texts(s["before_panel"])]
    assert new, f"no Run panel line says why the result was not delivered: {run_texts(s['panel'])}"


# --- cancel, failure, a lost process, and Blender quitting: no success, no delivery, no process left -----------------


@pytest.fixture(scope="module")
def cancelled(base, tmp_path_factory):
    tmp, w = tmp_path_factory.mktemp("cancelled"), Box()

    def run():
        a8 = copy_of(base, "A8.blend")
        h = hold(tmp, "cancel")
        s = run_blender(tmp / "p", [
            ("open", {"do": "open_file", "filepath": str(a8)}),
            ("run", runner(base, tmp, "cancel", h)), ("held", {"do": "wait_hold", "dir": h["dir"]}),
            ("cancel", {"do": "cancel"}),
            ("release", {"do": "release", "dir": h["dir"]}), ("settle", {"do": "settle", "dir": h["dir"]}),
            ("mem", {"do": "memory"}), ("panel", {"do": "panel"}),
            ("reopen", {"do": "open_file", "filepath": str(a8)}), ("settle2", {"do": "settle"}),
            ("mem2", {"do": "memory"}), ("panel2", {"do": "panel"})])
        return {"a8": a8, "s": s}

    w.step("run", run)
    return w


def test_C02_job_owner_a_cancelled_job_delivers_nothing_and_says_no_success(base, cancelled):
    c = cancelled.need("run")
    s = c["s"]
    opened = ok(s["open"])["memory"]
    req = check_request(started_job(s["run"], "Run in A8"), base, owner=c["a8"],
                        document_id=prop(opened, "Scene", "asrp_document_id"), binding_id=ref_of(opened)["binding_id"])
    out = job_outcome(base, req, held_line(s["held"], "Run in A8"))
    done(s["cancel"], "Cancel")
    assert ok(s["settle"])["exit"] is not None, "the cancelled command never ended"
    assert out["record"] is not None and out["record"]["status"] != "complete", out["record"]
    assert out["record"]["results_sha256"] is None and not (out["run_dir"] / "results.json").exists()
    for mem, panel in (("mem", "panel"), ("mem2", "panel2")):
        check_unclaimed(ok(s[mem])["memory"], None, f"A8 after the cancel ({mem})")
        assert ref_of(ok(s[mem])["memory"])["selection"] is None
        assert not success_texts(notice_texts(s[panel])), notice_texts(s[panel])
    assert not success_texts(s["settle"]["seen"]), s["settle"]["seen"]


@pytest.fixture(scope="module")
def lost(base, tmp_path_factory):
    tmp, w = tmp_path_factory.mktemp("lost"), Box()

    def run():
        a9 = copy_of(base, "A9.blend")
        h = hold(tmp, "lost")
        s = run_blender(tmp / "p1", [
            ("open", {"do": "open_file", "filepath": str(a9)}),
            ("run", runner(base, tmp, "lost", h)), ("held", {"do": "wait_hold", "dir": h["dir"]}),
            ("kill", {"do": "kill", "dir": h["dir"]}), ("settle", {"do": "settle", "dir": h["dir"]}),
            ("mem", {"do": "memory"}), ("panel", {"do": "panel"})])
        p2 = run_blender(tmp / "p2", [
            ("open", {"do": "open_file", "filepath": str(a9)}), ("settle", {"do": "settle"}),
            ("mem", {"do": "memory"}), ("panel", {"do": "panel"})])
        return {"a9": a9, "s": s, "p2": p2}

    w.step("run", run)
    return w


def test_C02_job_owner_a_job_whose_process_is_lost_delivers_nothing_now_or_after_a_restart(base, lost):
    c = lost.need("run")
    s, p2 = c["s"], c["p2"]
    opened = ok(s["open"])["memory"]
    req = check_request(started_job(s["run"], "Run in A9"), base, owner=c["a9"],
                        document_id=prop(opened, "Scene", "asrp_document_id"), binding_id=ref_of(opened)["binding_id"])
    out = job_outcome(base, req, held_line(s["held"], "Run in A9"))
    ex = ok(s["settle"])["exit"]
    assert ex is not None and ex["killed"] and ex["code"] != 0, ex
    assert out["record"] is not None and out["record"]["status"] in ("starting", "running"), out["record"]
    for proc in (s, p2):
        check_unclaimed(ok(proc["mem"])["memory"], None, "A9 after its job's process was lost")
        assert not success_texts(notice_texts(proc["panel"])), notice_texts(proc["panel"])
    assert not success_texts(s["settle"]["wait"]["seen"] + s["settle"]["seen"])


@pytest.fixture(scope="module")
def exited(base, tmp_path_factory):
    tmp, w = tmp_path_factory.mktemp("exited"), Box()

    def run():
        a10 = copy_of(base, "A10.blend")
        h = hold(tmp, "exit")
        s = run_blender(tmp / "p", [
            ("open", {"do": "open_file", "filepath": str(a10)}),
            ("run", runner(base, tmp, "exit", h)), ("held", {"do": "wait_hold", "dir": h["dir"]})])
        folder = Path(h["dir"])
        pids = {name: json.loads((folder / f"{name}.json").read_text(encoding="utf-8"))["pid"]
                for name in ("shim", "child") if (folder / f"{name}.json").is_file()}
        if (folder / "reached.json").is_file():
            pids["command"] = json.loads((folder / "reached.json").read_text(encoding="utf-8"))["pid"]
        t0 = time.monotonic()
        while any(alive(p) for p in pids.values()) and time.monotonic() - t0 < 20:
            time.sleep(0.25)
        left = {n: p for n, p in pids.items() if alive(p)}
        for p in left.values():
            kill(p)
        return {"a10": a10, "s": s, "pids": pids, "left": left}

    w.step("run", run)
    return w


def test_C02_job_owner_blender_quitting_mid_job_leaves_no_process_running(base, exited):
    """Regression (ticket check 2): Blender ends while its job is held at the barrier; within 20 s nothing of the job's
    process tree (the holder, uv, the core) is still running, and the record does not claim completion."""
    c = exited.need("run")
    s = c["s"]
    opened = ok(s["open"])["memory"]
    req = check_request(started_job(s["run"], "Run in A10"), base, owner=c["a10"],
                        document_id=prop(opened, "Scene", "asrp_document_id"), binding_id=ref_of(opened)["binding_id"])
    out = job_outcome(base, req, held_line(s["held"], "Run in A10"))
    assert set(c["pids"]) == {"shim", "child", "command"}, c["pids"]
    assert not c["left"], f"still running 20 s after Blender quit: {c['left']}"
    assert out["record"] is None or out["record"]["status"] != "complete", out["record"]


# --- review of ticket 016: rulings 94 to 100 -------------------------------------------------------------------------
#
# Finished jobs that need no real run of their own are planted from the main scenario's real job run folder (tests/
# c02_job_hold.plant_job: the folder copied, its job-binding.json rewritten for the new request, the manifest's evidence
# entry re-digested, the record written complete in the mailbox's own format), so the core's `asrp jobs list` verifies them
# as it verifies any job, and their attach goes through `asrp results inspect` like a real run's.


def source_run(base, main) -> str:
    """The main scenario's real job run folder: the source every planted job is copied from."""
    return str(main_job(base, main)[2]["run_dir"])


def receipt_hs(memory: dict) -> list:
    return [m["receipt"].get("results_sha256") if isinstance(m["receipt"], dict) else None for m in caches(memory)]


def plays(memory: dict, H: str, where: str) -> None:
    """Exactly one cache, shown, whose receipt is H."""
    mods = caches(memory)
    assert len(mods) == 1 and mods[0]["show_viewport"] and receipt_hs(memory) == [H], \
        f"{where}: caches {[(m['object'], m['show_viewport'], h) for m, h in zip(mods, receipt_hs(memory))]}, expected H {H}"


def plant_step(base, src, dest, **more) -> dict:
    return {"do": "plant", "store": str(base["store"]), "source": src, "dest": str(dest), **more}


def waiting_text(panel_step: dict, count: int) -> list:
    """Ruling 97: the Run panel says how many finished runs wait and names "Load run folder"."""
    lines = run_texts(panel_step)
    joined = " ".join(lines)
    return [t for t in lines if re.search(rf"\b{count}\b", t)] if "Load run folder" in joined else []


def saved_ok(step: dict, what: str) -> dict:
    return done(step, what)["memory"]


# ruling 94 (and the request file of a start that fails, ruling 100)


@pytest.fixture(scope="module")
def r94(base, tmp_path_factory):
    tmp, w = tmp_path_factory.mktemp("r94"), Box()

    def run():
        base.need("prep_b")
        a = base["files"] / "R94 bound with a typed scene.blend"
        shutil.copyfile(base["B"], a)
        s = run_blender(tmp / "p", [
            ("open", {"do": "open_file", "filepath": str(a)}),
            ("run", {"do": "run", "scene": str(S1 / "scene.json"), "trajectory": str(base["motion"]),
                     "runs_dir": str(tmp / "runs")}),
            ("mem", {"do": "memory"}),
            ("end_any", {"do": "settle", "ticks": 600}),  # a run the refusal let through ends before the next start
            ("clear", {"do": "set_prop", "name": "asrp_scene_path", "value": ""}),
            ("fail", {"do": "run", "trajectory": str(base["motion"]), "runs_dir": str(tmp / "runs_fail"),
                      "hold": {"fail_start": True}}),
            ("after_fail", {"do": "memory"})])
        return {"a": a, "s": s}

    w.step("run", run)
    return w


def test_C02_job_owner_r94_a_bound_scene_with_a_typed_scene_path_is_refused_and_nothing_changes(base, r94):
    s = r94.need("run")["s"]
    before = ok(s["open"])["memory"]
    assert len(caches(before)) == 1 and caches(before)[0]["show_viewport"], "nothing shown: this proves nothing"
    run = ok(s["run"])
    assert not run["finished"], "the Run of a bound Scene with a typed scene path was not refused"
    assert not runs_spawned(run) and not run["spawned_during"], f"a process started: {run['spawned_during']}"
    assert re.search(r"(?i)scene path", run["error"]) and re.search(r"(?i)clear", run["error"]), run["error"]
    after = ok(s["mem"])["memory"]
    assert caches(after) == caches(before), "the refused Run changed the shown result"
    assert scene_of(after, "Scene")["objects"] == scene_of(before, "Scene")["objects"]


def test_C02_job_owner_r100_the_request_file_of_a_start_that_failed_is_removed(base, r94):
    s = r94.need("run")["s"]
    fail = ok(s["fail"])
    recs = runs_spawned(fail)
    assert len(recs) == 1 and recs[0].get("job_file"), f"the failing start handed over no request: {fail['spawned_during']}"
    assert not fail["finished"], "a start whose process could not be created reported FINISHED"
    assert not Path(recs[0]["job_file"]).exists(), f"the request file stayed after the start failed: {recs[0]['job_file']}"


def test_C02_job_owner_r100_the_request_file_is_removed_once_the_child_ended(base, main, lost):
    for fixture, key in ((main, "p1"), (lost, "s")):
        run = ok(fixture.need("run")[key]["run"])
        job = runs_spawned(run)[0]["job_file"]
        assert job and not Path(job).exists(), f"the request file stayed after the child ended: {job}"


# ruling 95: the old path delivers nowhere once another file was loaded


@pytest.fixture(scope="module")
def r95(base, tmp_path_factory):
    tmp, w = tmp_path_factory.mktemp("r95"), Box()

    def run():
        base.need("prep_b")
        b, empty = str(base["B"]), base["files"] / "R95 nothing open.blend"
        h = hold(tmp, "old")
        s = run_blender(tmp / "p", [
            ("save_empty", {"do": "save", "how": "as", "filepath": str(empty)}),
            ("b_open", {"do": "open_file", "filepath": b}), ("b0_dump", {"do": "dump"}), ("b0_panel", {"do": "panel"}),
            ("e_open", {"do": "open_file", "filepath": str(empty)}),
            ("run", {"do": "run", "scene": str(S1 / "scene.json"), "trajectory": str(base["motion"]),
                     "runs_dir": str(tmp / "runs"), "hold": h}),
            ("held", {"do": "wait_hold", "dir": h["dir"]}),
            ("b_held", {"do": "open_file", "filepath": b}), ("b_held_settle", {"do": "settle", "ticks": 10}),
            ("b_held_dump", {"do": "dump"}), ("b_held_panel", {"do": "panel"}),
            ("release", {"do": "release", "dir": h["dir"]}), ("settle", {"do": "settle", "dir": h["dir"]}),
            ("b_mem", {"do": "memory"}), ("b_dump", {"do": "dump"}), ("b_panel", {"do": "panel"}),
            ("b_sha", {"do": "sha", "path": b})])
        return {"s": s}

    w.step("run", run)
    return w


def test_C02_job_owner_r95_an_old_path_run_delivers_nothing_into_a_file_opened_while_it_ran(base, r95):
    s = r95.need("run")["s"]
    run = done(s["run"], "the old-path Run in a Blender Scene with nothing open")
    assert runs_spawned(run) and "--job" not in runs_spawned(run)[0]["argv"], "the old path started a job"
    line = held_line(s["held"], "the old-path run")
    b0 = ok(s["b_open"])["memory"]
    d0, t0 = ok(s["b0_dump"])["dump"], run_texts(s["b0_panel"])
    assert len(caches(b0)) == 1, "B shows no layer: this proves nothing"
    assert ok(s["settle"])["exit"] is not None, "the old-path run never ended"
    for when, dump, panel in (("while it ran", "b_held_dump", "b_held_panel"), ("after it ended", "b_dump", "b_panel")):
        assert ok(s[dump])["dump"] == d0, f"B {when}: the frame or the evaluated mesh changed"
        assert run_texts(s[panel]) == t0, f"B {when}: B's Run panel draws {run_texts(s[panel])}, before {t0}"
    mem = ok(s["b_mem"])["memory"]
    assert caches(mem) == caches(b0) and scene_of(mem, "Scene")["objects"] == scene_of(b0, "Scene")["objects"], \
        "the old-path result was put into B"
    assert s["b_sha"]["sha256"] == base["prep_b"], "B's bytes changed"
    assert Path(line["path"]).is_dir() and (Path(line["path"]) / "results.json").is_file(), "the run folder is gone"


# ruling 96: shared objects refuse the start, and a delivery onto objects that became shared


@pytest.fixture(scope="module")
def r96(base, tmp_path_factory):
    tmp, w = tmp_path_factory.mktemp("r96"), Box()

    def run():
        base.need("prep_b")
        shown = base["files"] / "R96 shows a layer.blend"
        shutil.copyfile(base["B"], shown)
        plain_a = copy_of(base, "R96 held.blend")
        h = hold(tmp, "copy")
        runner_ = {"do": "run", "trajectory": str(base["motion"]), "runs_dir": str(tmp / "runs")}
        s = run_blender(tmp / "p", [
            ("open", {"do": "open_file", "filepath": str(shown)}), ("link", {"do": "link_copy"}),
            ("l_before", {"do": "memory"}), ("l_run", dict(runner_)), ("l_after", {"do": "memory"}),
            ("l_end", {"do": "settle", "ticks": 600}),  # a start the guard let through ends before the next case
            ("reopen", {"do": "open_file", "filepath": str(shown)}),
            ("share", {"do": "share_mesh", "object_id": O_T}),
            ("s_before", {"do": "memory"}), ("s_run", dict(runner_)), ("s_after", {"do": "memory"}),
            ("s_end", {"do": "settle", "ticks": 600}),
            ("a_open", {"do": "open_file", "filepath": str(plain_a)}),
            ("h_run", runner(base, tmp, "copy", h)), ("held", {"do": "wait_hold", "dir": h["dir"]}),
            ("h_link", {"do": "link_copy"}), ("h_before", {"do": "memory"}), ("h_dump0", {"do": "dump"}),
            ("release", {"do": "release", "dir": h["dir"]}), ("settle", {"do": "settle", "dir": h["dir"]}),
            ("h_after", {"do": "memory"}), ("h_dump", {"do": "dump"}), ("h_panel", {"do": "panel"}),
            ("a_reload", {"do": "open_file", "filepath": str(plain_a)}), ("a_settle", {"do": "settle"}),
            ("a_mem", {"do": "memory"})])
        return {"a": plain_a, "s": s}

    w.step("run", run)
    return w


@pytest.mark.parametrize("case", ["l", "s"])
def test_C02_job_owner_r96_a_run_onto_shared_objects_is_refused_at_start_and_the_result_stays_shown(base, r96, case):
    """l: a linked copy of the bound Scene; s: another object uses the tissue's mesh."""
    s = r96.need("run")["s"]
    ok(s["link"] if case == "l" else s["share"])
    before = ok(s[f"{case}_before"])["memory"]
    assert [m for m in caches(before) if m["show_viewport"]], "nothing shown before the Run: this proves nothing"
    run = ok(s[f"{case}_run"])
    assert not run["finished"], "a Run onto shared objects was not refused at its start"
    assert "in progress" not in run["error"], f"refused for another reason (an earlier run still going): {run['error']}"
    assert not runs_spawned(run), "a run process started"
    assert caches(ok(s[f"{case}_after"])["memory"]) == caches(before), "the refused start changed the shown result"


def test_C02_job_owner_r96_a_delivery_onto_objects_shared_during_the_run_is_refused_and_not_received(base, r96):
    c = r96.need("run")
    s = c["s"]
    opened = ok(s["a_open"])["memory"]
    req = check_request(started_job(s["h_run"], "Run in R96"), base, owner=c["a"],
                        document_id=prop(opened, "Scene", "asrp_document_id"), binding_id=ref_of(opened)["binding_id"])
    out = job_outcome(base, req, held_line(s["held"], "Run in R96"))
    done(s["h_link"], "the linked copy made while the job was held")
    check_record_complete(base, req, out)
    before, after = ok(s["h_before"])["memory"], ok(s["h_after"])["memory"]
    assert caches(after) == caches(before), f"a delivery onto shared objects changed the Scene: {caches(after)}"
    assert ok(s["h_dump"])["dump"] == ok(s["h_dump0"])["dump"]
    assert not success_texts(run_texts(s["h_panel"])), run_texts(s["h_panel"])
    # the copy is gone with the reload (the file never held it): the job was not received, so it is delivered now
    plays(ok(s["a_mem"])["memory"], out["H"], "R96 reloaded without the copy")


# ruling 97: which job is delivered


@pytest.fixture(scope="module")
def r97a(base, main, tmp_path_factory):
    tmp, w = tmp_path_factory.mktemp("r97a"), Box()

    def run():
        src = source_run(base, main)
        a = copy_of(base, "R97a.blend")
        h1, h2 = hold(tmp, "first"), hold(tmp, "second")
        s = run_blender(tmp / "p", [
            ("open", {"do": "open_file", "filepath": str(a)}),
            ("run1", runner(base, tmp, "first", h1)), ("held1", {"do": "wait_hold", "dir": h1["dir"]}),
            ("release1", {"do": "release", "dir": h1["dir"]}), ("settle1", {"do": "settle", "dir": h1["dir"]}),
            ("old", plant_step(base, src, tmp / "older job", future=True)),
            ("run2", runner(base, tmp, "second", h2)), ("held2", {"do": "wait_hold", "dir": h2["dir"]}),
            ("release2", {"do": "release", "dir": h2["dir"]}), ("settle2", {"do": "settle", "dir": h2["dir"]}),
            ("mem", {"do": "memory"})])
        return {"s": s}

    w.step("run", run)
    return w


def test_C02_job_owner_r97_the_child_delivers_its_own_job_not_a_newer_dated_older_job(base, r97a):
    s = r97a.need("run")["s"]
    old = ok(s["old"])
    assert Path(old["run_dir"], "results.json").stat().st_mtime > time.time(), "the older job is not dated ahead"
    second = held_line(s["held2"], "the second Run")
    assert ok(s["settle2"])["exit"] is not None
    H2 = sha((Path(second["path"]) / "results.json").read_bytes())
    assert old["H"] != H2
    plays(ok(s["mem"])["memory"], H2, "after the second job's child ended")


@pytest.fixture(scope="module")
def r97b(base, main, tmp_path_factory):
    tmp, w = tmp_path_factory.mktemp("r97b"), Box()

    def run():
        src = source_run(base, main)
        two, one = copy_of(base, "R97b two waiting.blend"), copy_of(base, "R97b one waiting.blend")
        s = run_blender(tmp / "p", [
            ("open2", {"do": "open_file", "filepath": str(two)}),
            ("j1", plant_step(base, src, tmp / "two_1")), ("j2", plant_step(base, src, tmp / "two_2", future=True)),
            ("load2", {"do": "open_file", "filepath": str(two)}), ("settle2", {"do": "settle"}),
            ("mem2", {"do": "memory"}), ("panel2", {"do": "panel"}),
            ("open1", {"do": "open_file", "filepath": str(one)}),
            ("j3", plant_step(base, src, tmp / "one_1")),
            ("load1", {"do": "open_file", "filepath": str(one)}), ("settle1", {"do": "settle"}),
            ("mem1", {"do": "memory"})])
        return {"s": s}

    w.step("run", run)
    return w


def test_C02_job_owner_r97_two_finished_unreceived_jobs_at_load_deliver_none_and_say_two_wait(base, r97b):
    s = r97b.need("run")["s"]
    ok(s["j1"]), ok(s["j2"])
    assert caches(ok(s["mem2"])["memory"]) == [], "a job was delivered although two finished runs wait"
    assert waiting_text(s["panel2"], 2), f"no 'two runs wait' with Load run folder: {run_texts(s['panel2'])}"


def test_C02_job_owner_r97_exactly_one_finished_unreceived_job_at_load_is_delivered(base, r97b):
    s = r97b.need("run")["s"]
    plays(ok(s["mem1"])["memory"], ok(s["j3"])["H"], "one finished job waiting at load")


@pytest.fixture(scope="module")
def r97c(base, main, tmp_path_factory):
    tmp, w = tmp_path_factory.mktemp("r97c"), Box()

    def run():
        src = source_run(base, main)
        n = base["files"] / "R97c first saved.blend"
        s = run_blender(tmp / "p", [
            ("open", {"do": "open", "store": str(base["store"]), "revision": base["R"], "store_id": base["U"]}),
            ("first", {"do": "save", "how": "as", "filepath": str(n)}),
            ("j_path", plant_step(base, src, tmp / "under the path")),
            ("j_none", plant_step(base, src, tmp / "under the unnamed starter", owner="none")),
            ("load", {"do": "open_file", "filepath": str(n)}), ("settle", {"do": "settle"}),
            ("mem", {"do": "memory"}), ("panel", {"do": "panel"})])
        return {"s": s}

    w.step("run", run)
    return w


def test_C02_job_owner_r97_a_first_saved_file_makes_one_choice_over_its_path_and_the_unnamed_starter(base, r97c):
    s = r97c.need("run")["s"]
    done(s["first"], "the first save")
    assert ok(s["j_none"])["request"]["owner_file"] is None and ok(s["j_path"])["request"]["owner_file"]
    assert caches(ok(s["mem"])["memory"]) == [], f"delivered with two waiting: {receipt_hs(s['mem']['memory'])}"
    assert waiting_text(s["panel"], 2), run_texts(s["panel"])


@pytest.fixture(scope="module")
def r97d(base, tmp_path_factory):
    tmp, w = tmp_path_factory.mktemp("r97d"), Box()

    def run():
        a = copy_of(base, "R97d.blend")
        h = hold(tmp, "moved")
        s = run_blender(tmp / "p", [
            ("open", {"do": "open_file", "filepath": str(a)}),
            ("run", runner(base, tmp, "moved", h)), ("held", {"do": "wait_hold", "dir": h["dir"]}),
            ("change", {"do": "set_prop", "name": "asrp_document_id", "value": str(uuid.uuid4())}),
            ("release", {"do": "release", "dir": h["dir"]}), ("settle", {"do": "settle", "dir": h["dir"]}),
            ("mem", {"do": "memory"})])
        return {"a": a, "s": s}

    w.step("run", run)
    return w


def test_C02_job_owner_r97_the_query_at_child_end_carries_the_sealed_identity_and_delivers_nothing_if_it_moved(base, r97d):
    c = r97d.need("run")
    s = c["s"]
    opened = ok(s["open"])["memory"]
    req = check_request(started_job(s["run"], "Run in R97d"), base, owner=c["a"],
                        document_id=prop(opened, "Scene", "asrp_document_id"), binding_id=ref_of(opened)["binding_id"])
    ok(s["change"])
    assert ok(s["settle"])["exit"] is not None
    queries = _jobs_lists(s["settle"]["spawned_during"])
    assert queries, "no jobs list when the child ended"
    for q in queries:
        assert (flag(q, "--document"), flag(q, "--binding"), flag(q, "--owner-file"), flag(q, "--expect-store-id")) == \
            (req["document_id"], req["binding_id"], req["owner_file"], base["U"]), q
        assert real(flag(q, "--store")) == real(base["store"]), q
    assert caches(ok(s["mem"])["memory"]) == [], "delivered into a Scene whose document changed during the run"


# ruling 98: what "received" means


R98_COUNT = 65  # more than the 64 the first implementation kept


@pytest.fixture(scope="module")
def r98_many(base, main, tmp_path_factory):
    tmp, w = tmp_path_factory.mktemp("r98_many"), Box()

    def run():
        src = source_run(base, main)
        a = copy_of(base, "R98 many.blend")
        steps = [("open", {"do": "open_file", "filepath": str(a)})]
        for k in range(R98_COUNT):
            steps += [(f"plant{k}", plant_step(base, src, tmp / f"job{k:03d}")),
                      (f"load{k}", {"do": "open_file", "filepath": str(a)}), (f"settle{k}", {"do": "settle", "ticks": 5}),
                      (f"save{k}", {"do": "save", "how": "save"})]
        steps += [("final", {"do": "open_file", "filepath": str(a)}), ("final_settle", {"do": "settle"}),
                  ("final_mem", {"do": "memory"})]
        return {"s": run_blender(tmp / "p", steps)}

    w.step("run", run)
    return w


def test_C02_job_owner_r98_more_than_64_received_jobs_are_all_kept(base, r98_many):
    s = r98_many.need("run")["s"]
    for k in (0, R98_COUNT - 1):
        plays(saved_ok(s[f"save{k}"], f"save {k}"), ok(s[f"plant{k}"])["H"], f"after receiving job {k}")
    plays(ok(s["final_mem"])["memory"], ok(s[f"plant{R98_COUNT - 1}"])["H"],
          f"reopened after {R98_COUNT} received jobs (an early one came back)")


@pytest.fixture(scope="module")
def r98(base, main, tmp_path_factory):
    tmp, w = tmp_path_factory.mktemp("r98"), Box()

    def run():
        src = source_run(base, main)
        a = copy_of(base, "R98.blend")
        x, z = str(uuid.uuid4()), str(uuid.uuid4())
        jobs = base["store"] / "jobs"
        aside = tmp / f"{x}.json.aside"
        load = {"do": "open_file", "filepath": str(a)}
        npy = str(tmp / "job z" / "physics" / "display.npy")
        s = run_blender(tmp / "p", [
            ("open", dict(load)),
            ("x", plant_step(base, src, tmp / "job x", job_id=x)), ("lx", dict(load)), ("sx", {"do": "settle"}),
            ("mx", {"do": "memory"}),
            ("lx2", dict(load)), ("sx2", {"do": "settle"}), ("mx2", {"do": "memory"}),  # reopened unsaved: claims again
            ("save_x", {"do": "save", "how": "save"}),
            ("y", plant_step(base, src, tmp / "job y")), ("ly", dict(load)), ("sy", {"do": "settle"}),
            ("save_y", {"do": "save", "how": "save"}),
            ("hide_x", {"do": "rename", "src": str(jobs / f"{x}.json"), "dst": str(aside)}),
            ("lgone", dict(load)), ("sgone", {"do": "settle"}), ("save_gone", {"do": "save", "how": "save"}),
            ("back_x", {"do": "rename", "src": str(aside), "dst": str(jobs / f"{x}.json")}),
            ("lback", dict(load)), ("sback", {"do": "settle"}), ("mback", {"do": "memory"}),
            ("save_back", {"do": "save", "how": "save"}),
            ("z", plant_step(base, src, tmp / "job z", job_id=z)), ("flip", {"do": "flip_file", "path": npy}),
            ("lz", dict(load)), ("sz", {"do": "settle"}), ("mz", {"do": "memory"}),
            ("save_z", {"do": "save", "how": "save"}),
            ("unflip", {"do": "flip_file", "path": npy}),
            ("lz2", dict(load)), ("sz2", {"do": "settle"}), ("mz2", {"do": "memory"})])
        return {"s": s}

    w.step("run", run)
    return w


def test_C02_job_owner_r98_a_file_reopened_unsaved_after_a_claim_claims_again_once(base, r98):
    s = r98.need("run")["s"]
    H = ok(s["x"])["H"]
    first, again = ok(s["mx"])["memory"], ok(s["mx2"])["memory"]
    plays(first, H, "after the claim")
    plays(again, H, "reopened without a save")
    assert scene_of(again, "Scene")["objects"] == scene_of(first, "Scene")["objects"], "a second object appeared"


def test_C02_job_owner_r98_an_id_whose_record_left_the_mailbox_is_dropped_at_the_next_listing(base, r98):
    s = r98.need("run")["s"]
    ok(s["hide_x"]), ok(s["back_x"])
    plays(ok(s["mback"])["memory"], ok(s["x"])["H"], "x's record came back after a listing without it")


def test_C02_job_owner_r98_a_job_whose_attach_was_refused_is_not_received(base, r98):
    s = r98.need("run")["s"]
    shown_before = receipt_hs(ok(s["mback"])["memory"])
    assert len(shown_before) == 1, shown_before
    plays(ok(s["mz"])["memory"], shown_before[0], "while z's array was damaged (the result shown before stays)")
    plays(ok(s["mz2"])["memory"], ok(s["z"])["H"], "z repaired: refused before, so not received, so delivered now")


# ruling 99: "already shown" is what really plays


@pytest.fixture(scope="module")
def r99(base, main, tmp_path_factory):
    tmp, w = tmp_path_factory.mktemp("r99"), Box()

    def run():
        src = source_run(base, main)
        a = copy_of(base, "R99.blend")
        first, moved, req = tmp / "run here", tmp / "run moved", tmp / "request.json"
        s = run_blender(tmp / "p", [
            ("open", {"do": "open_file", "filepath": str(a)}),
            ("plant", plant_step(base, src, first, record=False, request_file=str(req))),
            ("attach", {"do": "attach", "results": str(first), "object_id": O_T, "surface_id": F_T, "layer": LAYER}),
            ("save", {"do": "save", "how": "save"}),
            ("move", {"do": "rename", "src": str(first), "dst": str(moved)}),
            ("record", {"do": "record", "store": str(base["store"]), "request_file": str(req), "run_dir": str(moved)}),
            ("load", {"do": "open_file", "filepath": str(a)}), ("settle", {"do": "settle"}),
            ("mem", {"do": "memory"}), ("panel", {"do": "panel"}),
            ("frame", {"do": "frame", "frame": CHECK_FRAME}), ("dump", {"do": "dump"})])
        return {"s": s, "moved": moved}

    w.step("run", run)
    return w


def test_C02_job_owner_r99_a_stale_saved_hint_with_the_jobs_digest_is_really_attached_on_load(base, r99):
    c = r99.need("run")
    s = c["s"]
    H = ok(s["plant"])["H"]
    done(s["attach"], "the explicit attach of the run before the save")
    ok(s["move"]), ok(s["record"])
    mem = ok(s["mem"])["memory"]
    if not [m for m in caches(mem) if m["show_viewport"] and m["file_sha256"]]:
        assert not success_texts(run_texts(s["panel"])), f"'Complete' while no verified cache plays: {run_texts(s['panel'])}"
    plays(mem, H, "loaded with a stale saved hint, the job's run fine in the mailbox")
    array = np.load(c["moved"] / "physics" / "display.npy", allow_pickle=False)
    assert tissue_f32_hex(ok(s["dump"])["dump"]) == array[CHECK_FRAME].astype("<f4").tobytes().hex(), "the cache does not play"


# ruling 100: what the Run panel says, per Scene of the open file


@pytest.fixture(scope="module")
def r100(base, main, tmp_path_factory):
    tmp, w = tmp_path_factory.mktemp("r100"), Box()

    def run():
        src = source_run(base, main)
        a = copy_of(base, "R100.blend")
        dup = base["files"] / "R100 byte copy.blend"
        s = run_blender(tmp / "p", [
            ("open", {"do": "open_file", "filepath": str(a)}),
            ("x", plant_step(base, src, tmp / "job x")),
            ("load", {"do": "open_file", "filepath": str(a)}), ("settle", {"do": "settle"}), ("p_claim", {"do": "panel"}),
            ("save", {"do": "save", "how": "save"}),
            ("copy", {"do": "copy_file", "src": str(a), "dst": str(dup)}),
            ("dup", {"do": "open_file", "filepath": str(dup)}), ("dup_settle", {"do": "settle"}), ("p_dup", {"do": "panel"}),
            ("back", {"do": "open_file", "filepath": str(a)}), ("back_settle", {"do": "settle"}),
            ("unreg", {"do": "unregister"}), ("reg", {"do": "register"}), ("p_rereg", {"do": "panel"})])
        return {"s": s}

    w.step("run", run)
    return w


def test_C02_job_owner_r100_a_byte_copy_and_a_re_registered_add_on_say_nothing_of_a_received_job(base, r100):
    s = r100.need("run")["s"]
    assert success_texts(run_texts(s["p_claim"])), f"no notice after the claim: this proves nothing {run_texts(s['p_claim'])}"
    assert not success_texts(run_texts(s["p_dup"])), f"the byte copy speaks of A's job: {run_texts(s['p_dup'])}"
    ok(s["unreg"]), ok(s["reg"])
    assert not success_texts(run_texts(s["p_rereg"])), f"after unregister and register: {run_texts(s['p_rereg'])}"


def test_C02_job_owner_r100_a_finished_job_of_another_revision_is_told_with_its_run_folder(base, edited):
    c = edited.need("run")
    p1 = c["p1"]
    opened = ok(p1["open"])["memory"]
    req = check_request(started_job(p1["run"], "Run in A7"), base, owner=c["a7"],
                        document_id=prop(opened, "Scene", "asrp_document_id"), binding_id=ref_of(opened)["binding_id"])
    out = job_outcome(base, req, held_line(p1["held"], "Run in A7"))
    joined = " ".join(run_texts(p1["a_panel"]))
    assert "A run of another revision ended." in joined, joined
    assert out["run_dir"].name in joined and "Load run folder" in joined, joined


def test_C02_job_owner_r100_the_list_is_asked_when_the_child_ends_with_a_failing_exit_and_delivers_nothing(
        base, lost, cancelled):
    for fixture, name in ((lost, "lost"), (cancelled, "cancelled")):
        s = fixture.need("run")["s"]
        req = started_job(s["run"], name)["request"]
        ex = ok(s["settle"])["exit"]
        assert ex is not None and ex["code"] != 0, ex
        asked = [q for q in _jobs_lists(s["settle"]["spawned_during"]) if flag(q, "--document") == req["document_id"]]
        assert asked, f"{name}: no jobs list when the child ended with exit {ex['code']}"
        assert caches(ok(s["mem"])["memory"]) == [], f"{name}: something was delivered"


@pytest.fixture(scope="module")
def r100_unreadable(base, tmp_path_factory):
    """Last in the file: two unreadable records go into the shared mailbox for one listing, then come out again."""
    tmp, w = tmp_path_factory.mktemp("r100u"), Box()

    def run():
        a = copy_of(base, "R100 unreadable.blend")
        bad = [base["store"] / "jobs" / f"{uuid.uuid4()}.json" for _ in range(2)]
        try:
            s = run_blender(tmp / "p", [
                ("open", {"do": "open_file", "filepath": str(a)}), ("settle0", {"do": "settle"}), ("p0", {"do": "panel"}),
                *[(f"bad{i}", {"do": "write_file", "path": str(p), "text": "not a job record"}) for i, p in enumerate(bad)],
                ("load", {"do": "open_file", "filepath": str(a)}), ("settle", {"do": "settle"}), ("p1", {"do": "panel"})])
        finally:
            for p in bad:
                p.unlink(missing_ok=True)
        return {"s": s}

    w.step("run", run)
    return w


def test_C02_job_owner_r100_unreadable_records_are_told_as_a_count(base, r100_unreadable):
    s = r100_unreadable.need("run")["s"]
    new = [t for t in run_texts(s["p1"]) if t not in run_texts(s["p0"])]
    assert [t for t in new if re.search(r"\b2\b", t)], f"no count of the 2 unreadable records: {run_texts(s['p1'])}"


# --- second review of ticket 016: rulings 101 to 105 ------------------------------------------------------------------


def caches_in(memory: dict, scene: str) -> list:
    return [m for m in caches(memory) if scene in m["scenes"]]


def run_ops(panel_step: dict) -> list:
    """The operators the Run panels draw, with whether each is enabled."""
    p = ok(panel_step)["panel"]
    return [o for o in p["ops"] if o[0].startswith("ASRP_PT_run")]


ELSEWHERE = re.compile(r"(?i)(elsewhere|another|other)\b.*\b(still|going|running)")  # ruling 105's refusal


# ruling 101: a Blender copy of a bound Scene neither starts nor receives a job


@pytest.fixture(scope="module")
def r101(base, main, tmp_path_factory):
    tmp, w = tmp_path_factory.mktemp("r101"), Box()

    def run():
        src = source_run(base, main)
        a = copy_of(base, "R101.blend")
        saved = base["files"] / "R101 with a copy.blend"
        h = hold(tmp, "copy")
        s = run_blender(tmp / "p", [
            ("open", {"do": "open_file", "filepath": str(a)}),
            ("copy1", {"do": "scene_copy", "type": "FULL_COPY", "rename": "AA copy", "stay": True}),
            ("c_run", {"do": "run", "trajectory": str(base["motion"]), "runs_dir": str(tmp / "runs")}),
            ("c_end", {"do": "settle", "ticks": 600}),
            ("reopen", {"do": "open_file", "filepath": str(a)}),
            ("h_run", runner(base, tmp, "copy", h)), ("held", {"do": "wait_hold", "dir": h["dir"]}),
            ("copy2", {"do": "scene_copy", "type": "FULL_COPY", "rename": "AA copy", "stay": True}),
            ("c_mem0", {"do": "memory"}), ("c_panel0", {"do": "panel"}),
            ("release", {"do": "release", "dir": h["dir"]}), ("settle", {"do": "settle", "dir": h["dir"]}),
            ("c_mem1", {"do": "memory"}), ("c_panel1", {"do": "panel"}),
            ("save", {"do": "save", "how": "as", "filepath": str(saved)}),
            ("to_source", {"do": "switch_scene", "name": "Scene"}),
            ("p", plant_step(base, src, tmp / "planted for the source")),
            ("load", {"do": "open_file", "filepath": str(saved)}), ("load_settle", {"do": "settle"}),
            ("l_mem", {"do": "memory"})])
        return {"s": s}

    w.step("run", run)
    return w


def test_C02_job_owner_r101_a_full_copy_of_the_bound_scene_cannot_start_a_job(base, r101):
    s = r101.need("run")["s"]
    copy = done(s["copy1"], "Blender's Full Copy of the Scene")
    assert copy["order"][0] == "AA copy", copy["order"]
    run = ok(s["c_run"])
    assert not run["finished"] and not runs_spawned(run), f"the copy started a job: {run['spawned_during']} {run['error']}"


def test_C02_job_owner_r101_the_job_of_the_source_reaches_the_source_only_not_a_copy_listed_first(base, r101):
    s = r101.need("run")["s"]
    line = held_line(s["held"], "Run in the source")
    copy = done(s["copy2"], "the copy made while the job was held")
    assert copy["order"][0] == "AA copy", copy["order"]
    H = sha((Path(line["path"]) / "results.json").read_bytes())
    before, after = ok(s["c_mem0"])["memory"], ok(s["c_mem1"])["memory"]
    assert caches_in(after, "AA copy") == caches_in(before, "AA copy"), f"the copy's caches changed: {caches_in(after, 'AA copy')}"
    assert scene_of(after, "AA copy")["objects"] == scene_of(before, "AA copy")["objects"]
    assert run_texts(s["c_panel1"]) == run_texts(s["c_panel0"]), "the copy's Run panel changed"
    src = caches_in(after, "Scene")
    assert len(src) == 1 and src[0]["receipt"]["results_sha256"] == H, f"the source did not receive its job: {src}"


def test_C02_job_owner_r101_at_load_a_saved_copy_does_not_take_the_sources_job(base, r101):
    s = r101.need("run")["s"]
    done(s["save"], "saving the file with the copy")
    P = ok(s["p"])["H"]
    mem = ok(s["l_mem"])["memory"]
    src = caches_in(mem, "Scene")
    assert len(src) == 1 and src[0]["receipt"]["results_sha256"] == P, f"the source: {src}"
    assert not [m for m in caches_in(mem, "AA copy") if (m["receipt"] or {}).get("results_sha256") == P], \
        "the saved copy received the source's job"


# ruling 102: the old path and run sessions


@pytest.fixture(scope="module")
def r102(base, main, tmp_path_factory):
    tmp, w = tmp_path_factory.mktemp("r102"), Box()

    def run():
        src = source_run(base, main)
        a2 = copy_of(base, "R102 two scenes.blend", "A2")
        out = {}
        out["a"] = run_blender(tmp / "a", [
            ("open", {"do": "open_file", "filepath": str(a2)}),
            ("p", plant_step(base, src, tmp / "earlier job")),
            ("load", {"do": "open_file", "filepath": str(a2)}), ("settle", {"do": "settle"}),
            ("p_scene0", {"do": "panel"}),
            ("second", {"do": "switch_scene", "name": "Second"}), ("p_second0", {"do": "panel"}),
            ("first", {"do": "switch_scene", "name": "Scene"}),
            ("fail", {"do": "run", "trajectory": str(base["motion"]), "runs_dir": str(tmp / "runs_a"),
                      "hold": {"fail_start": True}}),
            ("second2", {"do": "switch_scene", "name": "Second"}), ("p_second1", {"do": "panel"}),
            ("first2", {"do": "switch_scene", "name": "Scene"}), ("p_scene1", {"do": "panel"})])
        out["b"] = run_blender(tmp / "b", [
            ("mem0", {"do": "memory"}), ("panel0", {"do": "panel"}),
            ("raw", {"do": "raw_start", "scene": str(S1 / "scene.json"), "trajectory": str(base["motion"]),
                     "runs_dir": str(tmp / "runs_b")}),
            ("settle", {"do": "settle", "ticks": 600}), ("mem1", {"do": "memory"}), ("panel1", {"do": "panel"})])
        e1, e2 = base["files"] / "R102c first.blend", base["files"] / "R102c saved as.blend"
        h = hold(tmp, "old")
        out["c"] = run_blender(tmp / "c", [
            ("save1", {"do": "save", "how": "as", "filepath": str(e1)}), ("mem0", {"do": "memory"}),
            ("run", {"do": "run", "scene": str(S1 / "scene.json"), "trajectory": str(base["motion"]),
                     "runs_dir": str(tmp / "runs_c"), "hold": h}),
            ("held", {"do": "wait_hold", "dir": h["dir"]}),
            ("save2", {"do": "save", "how": "as", "filepath": str(e2)}),
            ("release", {"do": "release", "dir": h["dir"]}), ("settle", {"do": "settle", "dir": h["dir"]}),
            ("mem1", {"do": "memory"})])
        out["d"] = run_blender(tmp / "d", [
            ("damaged", {"do": "set_custom", "name": "asrp_ref", "value": "{not json"}),
            ("d_run", {"do": "run", "scene": str(S1 / "scene.json"), "trajectory": str(base["motion"]),
                       "runs_dir": str(tmp / "runs_d")}),
            ("d_end", {"do": "settle", "ticks": 600}),
            ("setup_scene", {"do": "new_scene", "name": "Setup only"}),
            ("rows", {"do": "set_prop", "name": "asrp_asset_setup", "value": json.dumps({"rows": [["tissue", "x"]]})}),
            ("s_run", {"do": "run", "scene": str(S1 / "scene.json"), "trajectory": str(base["motion"]),
                       "runs_dir": str(tmp / "runs_d2")}),
            ("s_end", {"do": "settle", "ticks": 600})])
        a = copy_of(base, "R102d field removed.blend")
        out["e"] = run_blender(tmp / "e", [
            ("open", {"do": "open_file", "filepath": str(a)}),
            ("drop", {"do": "drop_ref_field", "field": "binding_id"}),
            ("run", {"do": "run", "trajectory": str(base["motion"]), "runs_dir": str(tmp / "runs_e")}),
            ("end", {"do": "settle", "ticks": 600})])
        out["e_log"] = (tmp / "e" / "blender.log").read_text(encoding="utf-8", errors="replace")
        return out

    w.step("run", run)
    return w


def test_C02_job_owner_r102_a_failed_start_is_told_only_in_its_scene_and_clears_its_earlier_notes(base, r102):
    s = r102.need("run")["a"]
    assert success_texts(run_texts(s["p_scene0"])), f"no earlier job note in Scene: this proves nothing {run_texts(s['p_scene0'])}"
    fail = ok(s["fail"])
    assert not fail["finished"] and runs_spawned(fail), f"the start did not fail at the process: {fail}"
    assert run_texts(s["p_second1"]) == run_texts(s["p_second0"]), \
        f"the other Scene draws the failure: {run_texts(s['p_second1'])} (before {run_texts(s['p_second0'])})"
    now = run_texts(s["p_scene1"])
    assert not success_texts(now), f"Scene still shows the earlier job's notes: {now}"
    assert [t for t in now if t not in run_texts(s["p_scene0"])], f"Scene does not say its start failed: {now}"


def test_C02_job_owner_r102_a_run_session_started_without_the_product_delivers_and_draws_nothing(base, r102):
    s = r102.need("run")["b"]
    raw = ok(s["raw"])
    assert raw["started"] and raw["spawned"], f"the session did not start: {raw}"
    before, after = ok(s["mem0"])["memory"], ok(s["mem1"])["memory"]
    assert scene_of(after, "Scene")["objects"] == scene_of(before, "Scene")["objects"] and caches(after) == caches(before), \
        f"a session with no recorded origin delivered: {scene_of(after, 'Scene')['objects']}"
    assert run_texts(s["panel1"]) == run_texts(s["panel0"]), f"it is drawn: {run_texts(s['panel1'])}"


def test_C02_job_owner_r102_an_old_path_run_still_goes_to_its_scene_after_a_save_as(base, r102):
    s = r102.need("run")["c"]
    done(s["run"], "the old-path Run")
    held_line(s["held"], "the old-path run")
    done(s["save2"], "Save As while the run was held")
    assert ok(s["settle"])["exit"] is not None
    before, after = ok(s["mem0"])["memory"], ok(s["mem1"])["memory"]
    new = sorted(set(scene_of(after, "Scene")["objects"]) - set(scene_of(before, "Scene")["objects"]))
    assert real(after["filepath"]) == real(base["files"] / "R102c saved as.blend")
    assert [n for n in new if n.startswith("ASRP")], f"the result did not reach the Scene saved under the new path: {new}"


@pytest.mark.parametrize("key", ["d_run", "s_run"])
def test_C02_job_owner_r102_a_scene_with_a_trace_of_an_open_never_takes_the_old_path(base, r102, key):
    """d_run: an asrp_ref property that cannot be read, no asset objects; s_run: setup rows, no reference."""
    s = r102.need("run")["d"]
    run = ok(s[key])
    assert not run["finished"] and not runs_spawned(run), f"{key}: the old path ran: {run['spawned_during']}"


def test_C02_job_owner_r102_a_binding_missing_a_field_refuses_in_english_without_a_traceback(base, r102):
    out = r102.need("run")
    s = out["e"]
    ok(s["drop"])
    run = ok(s["run"])
    assert not run["finished"] and not runs_spawned(run), f"a job started from a binding without binding_id: {run}"
    assert run["error"].isascii() and re.search(r"[A-Za-z]{3,}", run["error"]), run["error"]
    assert "Traceback" not in out["e_log"], out["e_log"][-3000:]


# ruling 103: the end of a child


@pytest.fixture(scope="module")
def r103(base, main, tmp_path_factory):
    tmp, w = tmp_path_factory.mktemp("r103"), Box()

    def run():
        src = source_run(base, main)
        out = {}
        a = copy_of(base, "R103 unconfirmed.blend")
        runs = {"do": "run", "trajectory": str(base["motion"])}
        out["a"] = run_blender(tmp / "a", [
            ("open", {"do": "open_file", "filepath": str(a)}),
            ("fail", {"do": "fault", "jobs_list": "fail"}), ("run_i", dict(runs, runs_dir=str(tmp / "runs_i"))),
            ("end_i", {"do": "settle", "ticks": 600}), ("panel_i", {"do": "panel"}), ("mem_i", {"do": "memory"}),
            ("empty", {"do": "fault", "jobs_list": "empty"}), ("run_ii", dict(runs, runs_dir=str(tmp / "runs_ii"))),
            ("end_ii", {"do": "settle", "ticks": 600}), ("panel_ii", {"do": "panel"}), ("mem_ii", {"do": "memory"}),
            ("clear", {"do": "fault", "jobs_list": None})])
        k = copy_of(base, "R103 killed.blend")
        h = hold(tmp, "killed", "results_committed")
        out["k"] = run_blender(tmp / "k", [
            ("open", {"do": "open_file", "filepath": str(k)}),
            ("run", runner(base, tmp, "killed", h)), ("held", {"do": "wait_hold", "dir": h["dir"]}),
            ("kill", {"do": "kill", "dir": h["dir"]}), ("settle", {"do": "settle", "dir": h["dir"]}),
            ("mem", {"do": "memory"}), ("panel", {"do": "panel"})])
        wfile = copy_of(base, "R103 waiting.blend")
        x1, x2 = str(uuid.uuid4()), str(uuid.uuid4())
        aside = tmp / f"{x2}.json.aside"
        out["w"] = run_blender(tmp / "w", [
            ("open", {"do": "open_file", "filepath": str(wfile)}),
            ("p1", plant_step(base, src, tmp / "waiting 1", job_id=x1)),
            ("p2", plant_step(base, src, tmp / "waiting 2", job_id=x2)),
            ("load", {"do": "open_file", "filepath": str(wfile)}), ("settle0", {"do": "settle"}), ("panel0", {"do": "panel"}),
            ("hide", {"do": "rename", "src": str(base["store"] / "jobs" / f"{x2}.json"), "dst": str(aside)}),
            ("run", dict(runs, runs_dir=str(tmp / "runs_w"))), ("end", {"do": "settle", "ticks": 600}),
            ("panel1", {"do": "panel"}), ("mem1", {"do": "memory"}),
            ("back", {"do": "rename", "src": str(aside), "dst": str(base["store"] / "jobs" / f"{x2}.json")})])
        n = base["files"] / "R103 first saved.blend"
        out["n"] = run_blender(tmp / "n", [
            ("open", {"do": "open", "store": str(base["store"]), "revision": base["R"], "store_id": base["U"]}),
            ("first", {"do": "save", "how": "as", "filepath": str(n)}),
            ("u", plant_step(base, src, tmp / "unnamed starter's", owner="none")),
            ("load", {"do": "open_file", "filepath": str(n)}), ("settle0", {"do": "settle"}), ("mem0", {"do": "memory"}),
            ("save0", {"do": "save", "how": "save"}),
            ("run", dict(runs, runs_dir=str(tmp / "runs_n"))), ("end", {"do": "settle", "ticks": 600}),
            ("mem1", {"do": "memory"}), ("save1", {"do": "save", "how": "save"}),
            ("reload", {"do": "open_file", "filepath": str(n)}), ("settle2", {"do": "settle"}), ("mem2", {"do": "memory"})])
        return out

    w.step("run", run)
    return w


UNCONFIRMED = re.compile(r"(?i)could not be confirmed|not confirmed|cannot be confirmed")
AGAIN = re.compile(r"(?i)open .*again|again")


@pytest.mark.parametrize("case", ["i", "ii"])
def test_C02_job_owner_r103_a_successful_child_whose_job_is_not_confirmed_says_so_and_no_success(base, r103, case):
    """i: the listing fails; ii: the listing holds no complete record of the job (the child exited 0 in both)."""
    s = r103.need("run")["a"]
    run = done(s[f"run_{case}"], f"Run ({case})")
    texts_ = run_texts(s[f"panel_{case}"])
    joined = " ".join(texts_)
    assert UNCONFIRMED.search(joined) and AGAIN.search(joined), f"the Run panel does not say the result was not confirmed: {texts_}"
    assert not success_texts(texts_), texts_
    assert caches(ok(s[f"mem_{case}"])["memory"]) == []
    job = runs_spawned(run)[0]["job_file"]
    assert job and not Path(job).exists(), f"the request file stayed: {job}"


def test_C02_job_owner_r103_a_job_killed_after_its_results_were_committed_shows_received_only(base, r103):
    s = r103.need("run")["k"]
    line = held_line(s["held"], "Run killed after results_committed", "results_committed")
    ex = ok(s["settle"])["exit"]
    assert ex is not None and ex["killed"] and ex["code"] != 0, ex
    plays(ok(s["mem"])["memory"], sha((Path(line["path"]) / "results.json").read_bytes()), "the recovered job")
    texts_ = run_texts(s["panel"])
    assert success_texts(texts_) and not [t for t in texts_ if re.search(r"(?i)not loaded|failed|error", t)], texts_
    checks = [t for name, t in ok(s["panel"])["panel"]["texts"] if name.startswith("ASRP_PT_checks")]
    assert [t for t in checks if re.search(r"(?i)exit|ended|stopped|killed|terminated", t)], \
        f"Checks does not carry the process's diagnostic: {checks}"


def test_C02_job_owner_r103_the_waiting_count_is_made_again_from_the_child_end_listing(base, r103):
    s = r103.need("run")["w"]
    assert waiting_text(s["panel0"], 2), f"the load did not see two waiting: {run_texts(s['panel0'])}"
    ok(s["hide"])
    done(s["run"], "the Run after the load")
    mem = ok(s["mem1"])["memory"]
    assert len(caches(mem)) == 1, "the child's own job was not delivered"
    assert waiting_text(s["panel1"], 1) and not waiting_text(s["panel1"], 2), \
        f"the waiting count is not the child-end listing's (one): {run_texts(s['panel1'])}"


def test_C02_job_owner_r103_received_ids_of_the_unnamed_starter_survive_a_child_end_listing(base, r103):
    s = r103.need("run")["n"]
    plays(ok(s["mem0"])["memory"], ok(s["u"])["H"], "the unnamed starter's job at load")
    mem1 = ok(s["mem1"])["memory"]
    assert len(caches(mem1)) == 1
    J = receipt_hs(mem1)[0]
    assert J != ok(s["u"])["H"], "the child's own job was not delivered"
    plays(ok(s["mem2"])["memory"], J, "reloaded: the unnamed starter's job must still count as received")


# ruling 104: an exception after the attach committed


@pytest.fixture(scope="module")
def r104(base, main, tmp_path_factory):
    tmp, w = tmp_path_factory.mktemp("r104"), Box()

    def run():
        src = source_run(base, main)
        a = copy_of(base, "R104.blend")
        h = hold(tmp, "eq")
        s = run_blender(tmp / "p", [
            ("open", {"do": "open_file", "filepath": str(a)}),
            ("run", runner(base, tmp, "eq", h)), ("held", {"do": "wait_hold", "dir": h["dir"]}),
            ("arm", {"do": "arm_eq"}),
            ("release", {"do": "release", "dir": h["dir"]}), ("settle", {"do": "settle", "dir": h["dir"]}),
            ("mem", {"do": "memory"}), ("panel", {"do": "panel"}), ("disarm", {"do": "disarm_eq"}),
            ("save", {"do": "save", "how": "save"}),
            ("p", plant_step(base, src, tmp / "after the job")),
            ("load", {"do": "open_file", "filepath": str(a)}), ("settle2", {"do": "settle"}), ("mem2", {"do": "memory"})])
        return {"s": s}

    w.step("run", run)
    return w


def test_C02_job_owner_r104_an_exception_after_the_attach_committed_is_a_note_and_the_job_is_received(base, r104):
    """Injection: a handler appended to Blender's own `bpy.app.handlers.frame_change_post` that raises TypeError when it is
    compared; the attach's last step after its commit tests that list for its own handler."""
    s = r104.need("run")["s"]
    line = held_line(s["held"], "Run in R104")
    ok(s["arm"]), ok(s["disarm"])
    H = sha((Path(line["path"]) / "results.json").read_bytes())
    plays(ok(s["mem"])["memory"], H, "after the attach raised past its commit")
    texts_ = run_texts(s["panel"])
    assert success_texts(texts_) and not [t for t in texts_ if "not loaded" in t.lower()], texts_
    # received: with one more finished job planted, the reload delivers that one (two unreceived would deliver none)
    plays(ok(s["mem2"])["memory"], ok(s["p"])["H"], "reloaded after one more job")


# ruling 105: small things of the Run panel


def make_revision(base, tmp: Path) -> str:
    """A second revision of the store through the core's own `scene edit` (a rename), for jobs of another revision."""
    patch = tmp / "patch.json"
    patch.write_text(json.dumps({"format": "asrp-scene-patch/1", "ops": [
        {"op": "rename", "id": "tissue.tissue", "display_name": "tissue R2"}]}), encoding="utf-8")
    proc = subprocess.run([sys.executable, "-m", "asrp_core.cli", "scene", "edit", base["R"], "--store", str(base["store"]),
                           "--expect-store-id", base["U"], "--patch", str(patch)], capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=300, cwd=tmp)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    return json.loads(proc.stdout)["revision"]


@pytest.fixture(scope="module")
def r105(base, main, tmp_path_factory):
    tmp, w = tmp_path_factory.mktemp("r105"), Box()

    def run():
        src = source_run(base, main)
        r2 = make_revision(base, tmp)
        out = {"R2": r2}
        a = copy_of(base, "R105 others.blend")
        names = [f"other run {i}" for i in range(1, 5)]
        out["names"] = names
        out["a"] = run_blender(tmp / "a", [
            ("open", {"do": "open_file", "filepath": str(a)}),
            *[(f"o{i}", plant_step(base, src, tmp / n, revision=r2)) for i, n in enumerate(names)],
            ("load", {"do": "open_file", "filepath": str(a)}), ("settle", {"do": "settle"}), ("panel", {"do": "panel"}),
            ("long", {"do": "fault", "jobs_list": "long"}),
            ("load2", {"do": "open_file", "filepath": str(a)}), ("settle2", {"do": "settle"}), ("panel2", {"do": "panel"}),
            ("clear", {"do": "fault", "jobs_list": None})])
        c = copy_of(base, "R105 new open.blend")
        out["c"] = run_blender(tmp / "c", [
            ("open", {"do": "open_file", "filepath": str(c)}),
            ("p", plant_step(base, src, tmp / "for the notes")),
            ("load", {"do": "open_file", "filepath": str(c)}), ("settle", {"do": "settle"}), ("panel0", {"do": "panel"}),
            ("reopen", {"do": "open", "store": str(base["store"]), "revision": base["R"], "store_id": base["U"]}),
            ("panel1", {"do": "panel"})])
        base.need("prep_b")
        two = copy_of(base, "R105 two scenes.blend", "A2")
        h = hold(tmp, "elsewhere")
        press = {"do": "run", "trajectory": str(base["motion"]), "runs_dir": str(tmp / "runs_press")}
        out["d"] = run_blender(tmp / "d", [
            ("b_open", {"do": "open_file", "filepath": str(base["B"])}), ("b_panel0", {"do": "panel"}),
            ("open", {"do": "open_file", "filepath": str(two)}),
            ("second", {"do": "switch_scene", "name": "Second"}), ("s_panel0", {"do": "panel"}),
            ("first", {"do": "switch_scene", "name": "Scene"}),
            ("run", runner(base, tmp, "elsewhere", h)), ("held", {"do": "wait_hold", "dir": h["dir"]}),
            ("second2", {"do": "switch_scene", "name": "Second"}), ("s_panel1", {"do": "panel"}),
            ("s_press", dict(press)),
            ("b_open2", {"do": "open_file", "filepath": str(base["B"])}), ("b_panel1", {"do": "panel"}),
            ("b_press", dict(press)),
            ("release", {"do": "release", "dir": h["dir"]}), ("settle", {"do": "settle", "dir": h["dir"]})])
        return out

    w.step("run", run)
    return w


def test_C02_job_owner_r105_four_runs_of_another_revision_are_told_as_three_names_and_one_more(base, r105):
    out = r105.need("run")
    s = out["a"]
    joined = " ".join(run_texts(s["panel"]))
    shown = [n for n in out["names"] if n in joined]
    assert "A run of another revision ended." in joined or "another revision" in joined, joined
    assert len(shown) == 3 and "and 1 more" in joined, f"names shown {shown}: {joined}"


def test_C02_job_owner_r105_a_note_quoting_a_long_error_draws_at_most_three_lines_of_it(base, r105):
    s = r105.need("run")["a"]
    lines = [t for t in run_texts(s["panel2"]) if "QQQ" in t]
    assert 1 <= len(lines) <= 3, f"{len(lines)} lines of the long error are drawn: {lines}"


def test_C02_job_owner_r105_a_new_open_clears_the_scenes_job_notes(base, r105):
    s = r105.need("run")["c"]
    assert success_texts(run_texts(s["panel0"])), f"no job note before the Open: this proves nothing {run_texts(s['panel0'])}"
    done(s["reopen"], "Open of R again in the Scene")
    assert not success_texts(run_texts(s["panel1"])), f"the job notes stayed after a new Open: {run_texts(s['panel1'])}"


@pytest.mark.parametrize("where", ["s", "b"])
def test_C02_job_owner_r105_while_a_run_goes_other_scenes_and_files_keep_their_run_buttons_and_refuse_it(base, r105, where):
    """s: another Blender Scene of the file; b: a file opened while the run is held."""
    s = r105.need("run")["d"]
    held_line(s["held"], "Run in Scene")
    assert run_ops(s[f"{where}_panel1"]) == run_ops(s[f"{where}_panel0"]), \
        f"the Run buttons changed: {run_ops(s[f'{where}_panel1'])} (before {run_ops(s[f'{where}_panel0'])})"
    press = ok(s[f"{where}_press"])
    assert not press["finished"] and not runs_spawned(press), f"a second run started: {press['spawned_during']}"
    assert ELSEWHERE.search(press["error"]), f"the refusal does not say a run started elsewhere is going: {press['error']!r}"
