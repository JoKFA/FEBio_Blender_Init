"""C02 / T-44 ticket 015: a caller starts a run from a published version with a job request, and finds the job
again afterwards with `asrp jobs list`, without Blender.

Spec: .local/scratch/t44/spec.md section 7 (RunJob: the request's fields, `run R <trajectory> --store S
--expect-store-id U --job <request.json> --runs-dir <dir>`, the record S/jobs/<job_id>.json, its states, run_hint,
`asrp jobs list`, recovery of a completion from job-binding.json and the results manifest), section 2 (exit codes
and the error object), section 5 (results.json, scene-binding.json, the evidence closure) and section 8 (named
barriers, a real process killed at a stage, no sleeps).

The store is written here with the standard library in the formats of spec section 1 (as ticket 007's tests do),
so this ticket does not depend on `scene import-v1`. Its R for S1 is checked against the R the spec pins. Runs use
tests/fixtures/s1 and its own trajectory (a few seconds of real FEBio each); without FEBio the run tests skip, the
refusals and the hand-written-record tests run anyway.

How a run is held at a stage: the test-only entry point of tests/test_c02_publish_kill.py (ticket 002) and
tests/test_c02_run_revision.py (ticket 007), ASRP_TEST_BARRIER=<stage> and ASRP_TEST_BARRIER_PIPE=<inherited pipe:
the OS handle value on Windows, else the fd>. At the stage the child writes ONE line, JSON and a LF, at least
{"stage", "pid", "path"}, then blocks reading one byte from stdin (one byte: carry on; end of file: exit at once).
The test may instead kill `pid` (TerminateProcess / SIGKILL: no finally block runs). Stages used here:

    job_recorded       NEW (this ticket). S/jobs/<job_id>.json has just been created exclusively, with status
                       "starting", run_hint, results_sha256 and diagnostic null; no run folder is allocated yet.
                       path = the absolute path of that job record.
    run_started        (ticket 007) in on_start: the run folder exists with results-required.json and
                       scene-binding.json, and, for a job, job-binding.json; FEBio has not started.
                       path = the run folder.
    results_pending    (ticket 007) the run report and the final provenance.json are on disk; results.json does
                       not exist yet. path = the run folder.
    results_committed  NEW (this ticket). results.json is installed in the run folder; the job record has not been
                       updated (it does not say complete). path = the run folder.

Where expected values come from (never from the product's output): R, entity rows and blobs from spec section 1's
formulas over the fixture's bytes (checked against the constants of section 8); request_sha256 = SHA-256 of C(the
request this test wrote); results_sha256 = SHA-256 of the results.json bytes found through the run folder; the
evidence closure by spec 5.2 plus job-binding.json by section 7, from the run folder's own provenance.json.
"""

import ctypes
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

import pytest

from asrp_core.doctor import febio_exe

REPO = Path(__file__).resolve().parents[1]
S1 = REPO / "tests" / "fixtures" / "s1"
WINDOWS = sys.platform == "win32"
WAIT_S = 300

try:
    febio_exe()
    HAVE_FEBIO = True
except FileNotFoundError:
    HAVE_FEBIO = False

# --- constants pinned by the spec (section 8), recomputed from the fixture in the first test ---------------------
S1_SCENE_SHA = "f690fbe755c9a566179f260fa1f053806faea12d5e7222b093e68230958e00c3"
S1_REVISION = "dc84936c4a28aeb2c76ffa4cbe7c0f23178764043ecc2915a94000ba60b35c8b"
CANONICAL_SAMPLE_HEX = "7b2261223a5b312e302c2d302e302c31652d30375d2c227a223a22e59487227d"
S1_INVENTORY = {"jaw.obj": ("reference_mesh", "obj"), "skull.obj": ("reference_mesh", "obj"),
                "tissue.obj": ("reference_mesh", "obj"), "tissue_tet.json": ("preferred_tet_mesh", "asrp-tetmesh/1")}

REQUEST_KEYS = {"job_id", "document_id", "owner_file", "binding_id", "store_id", "revision", "session_id",
                "parent_state_id", "trajectory_sha256", "target"}  # spec 7, RunJob
JOB_KEYS = {"format", "request", "status", "run_hint", "results_sha256", "diagnostic"}  # spec 7, S/jobs/<id>.json
STATES = {"starting", "running", "complete", "failed", "cancelled"}
UNCONFIRMED = {"starting", "running"}  # a state a list may show when a completion is not proven
ERROR_KEYS = {"code", "message", "at", "expected", "actual"}
ERROR_CODES = {"usage", "unsupported_format", "invalid", "missing", "digest_mismatch", "store_mismatch",
               "selection_mismatch", "layer_unavailable", "order_unverified", "conflict", "io"}
RESULTS, JOB_BINDING, SCENE_BINDING = "results.json", "job-binding.json", "scene-binding.json"
GROUPS = (("tissue", "soft_tissues"), ("bone", "bones"), ("anchor", "anchors"), ("driver", "drivers"),
          ("attachment", "attachments"))


# --- independent helpers ----------------------------------------------------------------------------------------


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def canonical(value) -> bytes:
    """C of spec section 1, word for word."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False).encode("utf-8")


def _pairs(pairs):
    keys = [k for k, _ in pairs]
    if len(keys) != len(set(keys)):
        raise ValueError(f"duplicate key in {keys}")
    return dict(pairs)


def _constant(name):
    raise ValueError(f"non-finite number {name}")


def _finite(text):
    f = float(text)
    if f in (float("inf"), float("-inf")):
        raise ValueError(f"{text} overflows")
    return f


def strict_loads(data: bytes):
    """Bytes the product wrote: UTF-8 without BOM, no duplicate key, no NaN/Infinity, no overflowing number."""
    assert not data.startswith(b"\xef\xbb\xbf"), "a BOM"
    return json.loads(data.decode("utf-8"), object_pairs_hook=_pairs, parse_constant=_constant, parse_float=_finite)


def blob(data: bytes, purpose: str, fmt: str) -> dict:
    return {"purpose": purpose, "format": fmt, "bytes": len(data), "sha256": sha(data)}


def manifest(folder: Path, labels: dict | None = None) -> dict:
    """asrp-v1-revision/1 of a v1 scene folder whose closure is the judge's fixed S1 inventory (spec 1 and 8)."""
    scene = (folder / "scene.json").read_bytes()
    v1 = json.loads(scene)
    rows = []
    for kind, group in GROUPS:
        for row in v1.get(group) or []:
            oid = kind + "." + row["name"]
            rows.append({"id": oid, "kind": kind, "legacy_key": row["name"],
                         "display_name": (labels or {}).get(oid, row["name"]),
                         "surface_id": f"surface.{oid}.rest" if kind in ("tissue", "bone") else None})
    files = [{"path": p, "blob": blob((folder / p).read_bytes(), *S1_INVENTORY[p])} for p in sorted(S1_INVENTORY)]
    return {"format": "asrp-v1-revision/1", "scene": blob(scene, "scene_declaration", "asrp-scene/1"),
            "files": files, "entities": rows}


def write_store(store: Path, labels: dict | None = None) -> tuple[str, str, str | None]:
    """A store of S1 written by hand in the formats of spec sections 1-2 (store.json, blobs, the unedited version
    with its import event and, labels given, a renamed version with an edit event). Returns (U, R, R2 or None)."""
    u = str(uuid.uuid4())
    (store / "blobs").mkdir(parents=True)
    (store / "history").mkdir()
    (store / "store.json").write_bytes(canonical({"format": "asrp-store/1", "store_id": u}))
    for p in [*S1_INVENTORY, "scene.json"]:
        data = (S1 / p).read_bytes()
        (store / "blobs" / sha(data)).write_bytes(data)

    def publish(names, parent):
        data = canonical(manifest(S1, names))
        r = sha(data)
        (store / "scenes" / r).mkdir(parents=True)
        (store / "scenes" / r / "scene.json").write_bytes(data)
        event = str(uuid.uuid4())
        (store / "history" / f"{event}.json").write_bytes(canonical({
            "event_id": event, "action": "edit" if parent else "import_v1", "parent_revision": parent,
            "revision": r, "time_utc": "2026-12-01T00:00:00Z", "actor": None, "note": None,
            "source_hint": None if parent else "s1",
            "source_json_sha256": None if parent else sha((S1 / "scene.json").read_bytes()), "warnings": []}))
        return r

    r = publish(None, None)
    return u, r, (publish(labels, r) if labels else None)


def is_uuid4(text) -> bool:
    try:
        u = uuid.UUID(text)
    except (ValueError, TypeError, AttributeError):
        return False
    return u.version == 4 and str(u) == text


def uuid4_starting(first: str) -> str:
    """A UUIDv4 whose first hex digit is `first`, so the order of job ids is fixed by the test."""
    return first + str(uuid.uuid4())[1:]


def make_request(job_id, document_id, binding_id, owner_file, u, r, motion: Path, target="files") -> dict:
    """The request a host fixes at start (spec 7); session_id and parent_state_id explicitly null (cold start)."""
    return {"job_id": job_id, "document_id": document_id, "owner_file": owner_file, "binding_id": binding_id,
            "store_id": u, "revision": r, "session_id": None, "parent_state_id": None,
            "trajectory_sha256": sha(motion.read_bytes()), "target": target}


def write_request(path: Path, request) -> Path:
    """Written indented, not in C: request_sha256 is the SHA-256 of C(request), not of the file's bytes."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes((json.dumps(request, indent=2, ensure_ascii=False) + "\n").encode("utf-8"))
    return path


def job_record_path(store: Path, job_id: str) -> Path:
    return store / "jobs" / f"{job_id}.json"


def write_record(store: Path, request: dict, status: str, run_hint=None, results_sha256=None, diagnostic=None):
    """A job record written by hand in the format of spec 7."""
    path = job_record_path(store, request["job_id"])
    path.parent.mkdir(parents=True, exist_ok=True)
    rec = {"format": "asrp-job/1", "request": request, "status": status, "run_hint": run_hint,
           "results_sha256": results_sha256, "diagnostic": diagnostic}
    path.write_bytes(canonical(rec))
    return rec


def read_record(store: Path, job_id: str) -> dict | None:
    path = job_record_path(store, job_id)
    return strict_loads(path.read_bytes()) if path.is_file() else None


def resolve_hint(store: Path, hint: str) -> Path:
    """Spec 7: run_hint is relative to the store on the store's drive, an explicit absolute path otherwise."""
    p = Path(hint)
    return (p if p.is_absolute() else store / p).resolve()


def file_entry(root: Path, rel: str, fmt: str) -> dict:
    data = (root / rel).read_bytes()
    return {"path": rel, "format": fmt, "bytes": len(data), "sha256": sha(data)}


def tree(root: Path) -> dict:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


def folders(runs: Path) -> list[Path]:
    return sorted(p for p in runs.iterdir() if p.is_dir()) if runs.is_dir() else []


# --- running things ---------------------------------------------------------------------------------------------


def env(extra: dict | None = None) -> dict:
    out = {k: v for k, v in os.environ.items() if not k.startswith("ASRP_TEST_")}
    out.update(extra or {})
    return out


def argv(*args) -> list[str]:
    return [sys.executable, "-B", "-m", "asrp_core.cli", *map(str, args)]


def asrp(*args, cwd: Path, timeout: float = 900) -> subprocess.CompletedProcess:
    cwd.mkdir(parents=True, exist_ok=True)
    return subprocess.run(argv(*args), cwd=cwd, env=env(), capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=timeout)


def said(proc) -> str:
    return f"exit {proc.returncode}\nstdout: {proc.stdout[-3000:]}\nstderr: {proc.stderr[-3000:]}"


def job_args(r, motion, store, u, request_path, runs, *more) -> list:
    """Spec 7: `run R <trajectory> --store S --expect-store-id U --job <request.json> --runs-dir <dir>`."""
    return ["run", r, motion, "--store", store, "--expect-store-id", u, "--job", request_path, "--runs-dir", runs,
            "--threads", "1", *more]


def jobs_list(store: Path, u: str, document: str, binding: str, owner, cwd: Path) -> subprocess.CompletedProcess:
    return asrp("jobs", "list", "--store", store, "--expect-store-id", u, "--document", document,
                "--binding", binding, "--owner-file", "-" if owner is None else owner, cwd=cwd, timeout=600)


def _answer_object(proc) -> dict:
    """A successful `jobs list`: exit 0, one JSON object {jobs:[record...], unreadable:[...]} and a LF, records
    sorted by job_id (ruling 68 adds `unreadable`; no other key)."""
    assert proc.returncode == 0, said(proc)
    assert proc.stdout.endswith("\n") and proc.stdout.count("\n") == 1, said(proc)
    out = strict_loads(proc.stdout.encode("utf-8"))
    assert isinstance(out, dict) and set(out) in ({"jobs"}, {"jobs", "unreadable"}), out
    assert isinstance(out["jobs"], list), out
    for rec in out["jobs"]:
        assert isinstance(rec, dict) and set(rec) == JOB_KEYS, rec
        assert rec["format"] == "asrp-job/1" and rec["status"] in STATES, rec
        assert set(rec["request"]) == REQUEST_KEYS, rec
    ids = [rec["request"]["job_id"] for rec in out["jobs"]]
    assert ids == sorted(ids), f"jobs not sorted by job_id: {ids}"
    return out


def listed(proc) -> list[dict]:
    """The records of a successful `jobs list` over a store whose records are all readable."""
    out = _answer_object(proc)
    assert out.get("unreadable", []) == [], out
    return out["jobs"]


def answer(proc) -> tuple[list[dict], list[str]]:
    """Ruling 68: (jobs, unreadable); `unreadable` is always present, a sorted list of job ids."""
    out = _answer_object(proc)
    assert "unreadable" in out, f"no unreadable key: {out}"
    bad = out["unreadable"]
    assert isinstance(bad, list) and all(isinstance(i, str) for i in bad) and bad == sorted(bad), out
    return out["jobs"], bad


def failed_json(proc, exit_code: int = 1) -> dict:
    """Spec section 2: no success output, stderr exactly one JSON object {code,message,at,expected,actual} + LF."""
    assert proc.returncode == exit_code, said(proc)
    assert proc.stdout == "", f"a refused command printed on stdout:\n{said(proc)}"
    assert proc.stderr.endswith("\n") and proc.stderr.count("\n") == 1, said(proc)
    try:
        err = json.loads(proc.stderr)
    except json.JSONDecodeError as e:
        raise AssertionError(f"stderr is not one JSON object ({e}):\n{said(proc)}") from None
    assert isinstance(err, dict) and set(err) == ERROR_KEYS, err
    assert err["code"] in ERROR_CODES, err
    return err


class Held:
    """`asrp ...` started as a real process, held at `stage` (see the module docstring)."""

    def __init__(self, args: list, stage: str, cwd: Path):
        self.stage = stage
        self.read_end, write_end = os.pipe()
        if WINDOWS:
            import msvcrt
            handle = msvcrt.get_osfhandle(write_end)
            os.set_handle_inheritable(handle, True)
            value = str(handle)
            extra = {"startupinfo": subprocess.STARTUPINFO(lpAttributeList={"handle_list": [handle]})}
        else:
            os.set_inheritable(write_end, True)
            value = str(write_end)
            extra = {"pass_fds": (write_end,)}
        cwd.mkdir(parents=True, exist_ok=True)
        self.proc = subprocess.Popen(argv(*args), cwd=cwd,
                                     env=env({"ASRP_TEST_BARRIER": stage, "ASRP_TEST_BARRIER_PIPE": value}),
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, **extra)
        os.close(write_end)

    def report(self) -> dict:
        box = {}

        def read():
            buf = b""
            while not buf.endswith(b"\n"):
                c = os.read(self.read_end, 1)
                if not c:
                    break
                buf += c
            box["line"] = buf

        t = threading.Thread(target=read, daemon=True)
        t.start()
        t.join(WAIT_S)
        if t.is_alive():
            self.proc.kill()
            raise AssertionError(f"the child did not reach stage {self.stage} within {WAIT_S} s")
        if not box["line"].endswith(b"\n"):
            out, err = self.proc.communicate(timeout=WAIT_S)
            raise AssertionError(
                f"the child ended without reaching stage {self.stage} (exit {self.proc.returncode})\n"
                f"stdout: {out.decode('utf-8', 'replace')[-3000:]}\nstderr: {err.decode('utf-8', 'replace')[-3000:]}")
        line = json.loads(box["line"])
        assert line.get("stage") == self.stage and isinstance(line.get("pid"), int) and line.get("path"), line
        return line

    def release(self) -> subprocess.CompletedProcess:
        out, err = self.proc.communicate(input=b"x", timeout=WAIT_S)
        return subprocess.CompletedProcess(self.proc.args, self.proc.returncode, out.decode("utf-8", "replace"),
                                           err.decode("utf-8", "replace"))

    def kill(self, pid: int) -> None:
        if WINDOWS:
            k = ctypes.WinDLL("kernel32", use_last_error=True)
            k.OpenProcess.restype = ctypes.c_void_p
            k.OpenProcess.argtypes = (ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32)
            k.TerminateProcess.argtypes = (ctypes.c_void_p, ctypes.c_uint)
            k.WaitForSingleObject.argtypes = (ctypes.c_void_p, ctypes.c_uint32)
            k.CloseHandle.argtypes = (ctypes.c_void_p,)
            h = k.OpenProcess(0x0001 | 0x00100000, False, pid)  # PROCESS_TERMINATE | SYNCHRONIZE
            assert h, f"cannot open process {pid}"
            assert k.TerminateProcess(h, 9)
            k.WaitForSingleObject(h, WAIT_S * 1000)
            k.CloseHandle(h)
        else:
            os.kill(pid, signal.SIGKILL)
        try:
            self.proc.communicate(timeout=WAIT_S)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.communicate()

    def close(self) -> None:
        if self.proc.poll() is None:
            self.proc.kill()
            self.proc.communicate()


def need_febio():
    if not HAVE_FEBIO:
        pytest.skip("FEBio not installed")


def other_drive_runs() -> Path | None:
    """A runs folder on another drive than the temporary folder (the store's drive), for the absolute run_hint:
    under the repository's git-ignored runs/ when the repository sits on another drive. None if there is none."""
    if not WINDOWS:
        return None
    import tempfile
    if Path(tempfile.gettempdir()).resolve().drive.lower() == REPO.drive.lower():
        return None
    return REPO / "runs" / f"c02_jobs_{uuid.uuid4().hex[:12]}"


# --- the real runs ----------------------------------------------------------------------------------------------


class Steps(dict):
    """Observations of the module's runs. A step that fails is recorded; a test that needs it fails with that
    reason (on today's code: the command does not exist), not with an error in the fixture."""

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


@pytest.fixture(scope="module")
def jobs(tmp_path_factory):
    """One store of S1 (a space and Chinese in its path) and these jobs, all on the same R and the same motion:

    j1  document dA, binding bA, owner file A: held at job_recorded (record, list, and a second start of the same
        job id while it is held), then released to complete; then started a third time after completing.
    j4  dA/bA/A: fails (an original run option stops FEBio at its first poll).
    j5  dA/bA/A: held at run_started, cancelled through the run folder's cancel file.
    j2  document dB, binding bB, unnamed owner (null): held at results_pending, then completes; its runs folder is
        on another drive than the store when this machine has one.
    j6  document dC, binding bC, owner file B: killed at results_committed.
    j8  dC/bC/B: killed at job_recorded (no run_hint); then a run that claims to be j8's is planted in its runs
        folder (j1's run with its job-binding rewritten for j8 and the manifest re-digested).

    Job ids are chosen so that the listing order (by job_id) differs from the order they were started in:
    j4 < j5 < j1 and j6 < j8."""
    need_febio()
    root = tmp_path_factory.mktemp("c02_jobs")
    w = Steps()
    store = root / "store 作业库"
    u, r, _ = write_store(store)
    motion = root / "motion" / "trajectory.json"
    motion.parent.mkdir()
    shutil.copyfile(S1 / "trajectory.json", motion)
    files = root / "files 文件"
    files.mkdir()
    owner_a, owner_b = files / "A 文件.blend", files / "B.blend"
    owner_a.write_bytes(b"")
    owner_b.write_bytes(b"")
    other = other_drive_runs()
    ids = {"j1": uuid4_starting("f"), "j4": uuid4_starting("0"), "j5": uuid4_starting("8"),
           "j2": uuid4_starting("5"), "j6": uuid4_starting("1"), "j8": uuid4_starting("e")}
    docs = {"A": str(uuid.uuid4()), "B": str(uuid.uuid4()), "C": str(uuid.uuid4())}
    binds = {"A": str(uuid.uuid4()), "B": str(uuid.uuid4()), "C": str(uuid.uuid4())}
    who = {"j1": ("A", str(owner_a.resolve())), "j4": ("A", str(owner_a.resolve())),
           "j5": ("A", str(owner_a.resolve())), "j2": ("B", None), "j6": ("C", str(owner_b.resolve())),
           "j8": ("C", str(owner_b.resolve()))}
    req, req_path, runs = {}, {}, {}
    for name, job_id in ids.items():
        g, owner = who[name]
        req[name] = make_request(job_id, docs[g], binds[g], owner, u, r, motion,
                                 target="asset" if name in ("j1", "j6") else "files")
        req_path[name] = write_request(root / "requests 请求" / f"{name}.json", req[name])
        runs[name] = (other / name) if (name == "j2" and other is not None) else root / "runs" / name
    w.update(root=root, store=store, U=u, R=r, motion=motion, ids=ids, docs=docs, binds=binds, who=who, req=req,
             req_path=req_path, runs=runs, other=other)

    def args(name, *more, runs_dir=None):
        return job_args(r, motion, store, u, req_path[name], runs_dir or runs[name], *more)

    def j1():
        h = Held(args("j1"), "job_recorded", root)
        try:
            at = {"line": h.report()}
            at["record"] = read_record(store, ids["j1"])
            at["runs"] = [p.name for p in folders(runs["j1"])]
            g, owner = who["j1"]
            at["list"] = jobs_list(store, u, docs[g], binds[g], owner, root)
            at["dup"] = asrp(*args("j1", runs_dir=root / "runs" / "j1_dup"), cwd=root)
            at["record_after_dup"] = read_record(store, ids["j1"])
            at["proc"] = h.release()
            return at
        finally:
            h.close()

    def j1_again():
        before = job_record_path(store, ids["j1"]).read_bytes()
        proc = asrp(*args("j1", runs_dir=root / "runs" / "j1_again"), cwd=root)
        return {"proc": proc, "before": before, "after": job_record_path(store, ids["j1"]).read_bytes()}

    def j4():
        return {"proc": asrp(*args("j4", "--timeout", "0.000001"), cwd=root)}

    def j5():
        h = Held(args("j5"), "run_started", root)
        try:
            line = h.report()
            run_dir = Path(line["path"])
            at = {"line": line, "record": read_record(store, ids["j5"]),
                  "job_binding": (run_dir / JOB_BINDING).read_bytes() if (run_dir / JOB_BINDING).is_file() else None}
            (run_dir / "cancel").write_bytes(b"")  # run.CANCEL_FILE: cancel from another process
            at["proc"] = h.release()
            return at
        finally:
            h.close()

    def j2():
        h = Held(args("j2"), "results_pending", root)
        try:
            at = {"line": h.report(), "record": read_record(store, ids["j2"])}
            at["results_exists"] = (Path(at["line"]["path"]) / RESULTS).exists()  # while held, not after release
            g, owner = who["j2"]
            at["list"] = jobs_list(store, u, docs[g], binds[g], owner, root)
            at["proc"] = h.release()
            return at
        finally:
            h.close()

    def j6():
        h = Held(args("j6"), "results_committed", root)
        try:
            line = h.report()
            run_dir = Path(line["path"])
            at = {"line": line, "record": read_record(store, ids["j6"]),
                  "results": (run_dir / RESULTS).read_bytes() if (run_dir / RESULTS).is_file() else None}
            h.kill(line["pid"])
            return at
        finally:
            h.close()

    def j8():
        h = Held(args("j8"), "job_recorded", root)
        try:
            line = h.report()
            h.kill(line["pid"])
            return {"line": line, "record": read_record(store, ids["j8"]),
                    "runs": [p.name for p in folders(runs["j8"])]}
        finally:
            h.close()

    def plant():
        j1_run = resolve_hint(store, read_record(store, ids["j1"])["run_hint"])
        fake = runs["j8"] / j1_run.name
        runs["j8"].mkdir(parents=True, exist_ok=True)
        shutil.copytree(j1_run, fake)
        (fake / JOB_BINDING).write_bytes(canonical({"format": "asrp-run-job/1", "job_id": ids["j8"],
                                                    "request_sha256": sha(canonical(req["j8"]))}))
        m = strict_loads((fake / RESULTS).read_bytes())
        m["evidence"] = [file_entry(fake, JOB_BINDING, "asrp-run-job/1") if f["path"] == JOB_BINDING else f
                         for f in m["evidence"]]
        (fake / RESULTS).write_bytes(canonical(m))
        return fake

    w.step("j1", j1)
    w.step("j1_again", j1_again)
    w.step("j4", j4)
    w.step("j5", j5)
    w.step("j2", j2)
    w.step("j6", j6)
    w.step("j8", j8)
    w.step("plant", plant)
    yield w
    if other is not None:
        shutil.rmtree(other, ignore_errors=True)


def lst(w, group: str, owner="same", cwd: Path | None = None, store: Path | None = None) -> subprocess.CompletedProcess:
    """jobs list for one document/binding group; owner "same" means that group's own owner file."""
    name = {"A": "j1", "B": "j2", "C": "j6"}[group]
    own = w["who"][name][1] if owner == "same" else owner
    return jobs_list(store or w["store"], w["U"], w["docs"][group], w["binds"][group], own, cwd or w["root"])


def by_id(records: list[dict]) -> dict:
    return {rec["request"]["job_id"]: rec for rec in records}


def check_complete(rec: dict, request: dict, store: Path, u: str, r: str) -> Path:
    """A complete record (spec 7) checked against the run it names: the request as started, the full results H,
    and the run's own job-binding, scene-binding, motion and manifest evidence. Returns the run folder."""
    assert rec["request"] == request, (rec["request"], request)
    assert rec["status"] == "complete", rec
    assert isinstance(rec["run_hint"], str) and rec["run_hint"], rec
    run_dir = resolve_hint(store, rec["run_hint"])
    data = (run_dir / RESULTS).read_bytes()
    assert rec["results_sha256"] == sha(data), (rec["results_sha256"], sha(data))
    m = strict_loads(data)
    assert m["scene"] == {"store_id": u, "revision": r, "verification": "bound_revision"}, m["scene"]
    assert m["status"]["execution"] == "complete", m["status"]
    jb = strict_loads((run_dir / JOB_BINDING).read_bytes())
    assert jb == {"format": "asrp-run-job/1", "job_id": request["job_id"],
                  "request_sha256": sha(canonical(request))}, jb
    sb = strict_loads((run_dir / SCENE_BINDING).read_bytes())
    assert (sb["store_id"], sb["revision"]) == (u, r), sb
    assert sha((run_dir / "trajectory.json").read_bytes()) == request["trajectory_sha256"]
    prov = strict_loads((run_dir / "provenance.json").read_bytes())
    # spec 5.2 closure plus job-binding.json (spec 7: "加入该清单的 evidence"); neither binding is a v1 input
    closure = set(prov["inputs"]) | set(prov["outputs"]) | {"provenance.json", SCENE_BINDING, JOB_BINDING}
    assert [f["path"] for f in m["evidence"]] == sorted(closure), [f["path"] for f in m["evidence"]]
    assert file_entry(run_dir, JOB_BINDING, "asrp-run-job/1") in m["evidence"]
    assert not {JOB_BINDING, SCENE_BINDING, RESULTS} & (set(prov["inputs"]) | set(prov["outputs"]))
    return run_dir


# --- the helpers themselves --------------------------------------------------------------------------------------


def test_C02_job_helpers_reproduce_the_spec_constants_and_write_records_in_the_spec_format(tmp_path):
    assert sha((S1 / "scene.json").read_bytes()) == S1_SCENE_SHA
    assert sha(canonical(manifest(S1))) == S1_REVISION
    assert canonical(json.loads('{"z":"\\u5507","a":[1.0,-0.0,1e-7]}')).hex() == CANONICAL_SAMPLE_HEX
    store = tmp_path / "s"
    u, r, r2 = write_store(store, {"bone.jaw": "下颌"})
    assert is_uuid4(u) and r == S1_REVISION and r2 not in (None, r)
    for p in (store / "blobs").iterdir():
        assert sha(p.read_bytes()) == p.name
    ids = [uuid4_starting(c) for c in "f08"]
    assert all(is_uuid4(i) for i in ids) and sorted(ids) == [ids[1], ids[2], ids[0]]
    assert not is_uuid4(str(uuid.uuid1())) and not is_uuid4("../x") and not is_uuid4(str(uuid.uuid4()).upper())
    motion = tmp_path / "t.json"
    motion.write_bytes(b'{"x": 1}\n')
    req = make_request(ids[0], ids[1], ids[2], None, u, r, motion)
    assert set(req) == REQUEST_KEYS and req["trajectory_sha256"] == sha(b'{"x": 1}\n')
    path = write_request(tmp_path / "r.json", req)
    assert path.read_bytes() != canonical(req) and json.loads(path.read_bytes()) == req
    rec = write_record(store, req, "starting")
    assert set(rec) == JOB_KEYS and read_record(store, ids[0]) == rec
    assert resolve_hint(store, "../runs/x") == (tmp_path / "runs" / "x").resolve()
    assert resolve_hint(store, str(tmp_path / "abs")) == (tmp_path / "abs").resolve()
    for bad in (b'{"a":1,"a":2}', b'{"a":NaN}', b'{"a":1e999}', b"\xef\xbb\xbf{}"):
        with pytest.raises((ValueError, AssertionError)):
            strict_loads(bad)


# --- jobs list over hand-written records (no solver run) ------------------------------------------------------------


@pytest.fixture
def mailbox(tmp_path) -> dict:
    """A store of S1 holding hand-written job records (spec 7 format); none has a run_hint, so none can be complete."""
    store = tmp_path / "store 收件"
    u, r, _ = write_store(store)
    motion = tmp_path / "trajectory.json"
    shutil.copyfile(S1 / "trajectory.json", motion)
    a, other = str((tmp_path / "A.blend").resolve()), str((tmp_path / "other" / "A.blend").resolve())
    dA, bA, dX, bX = (str(uuid.uuid4()) for _ in range(4))
    recs = {
        "a_f": write_record(store, make_request(uuid4_starting("f"), dA, bA, a, u, r, motion), "starting"),
        "a_0": write_record(store, make_request(uuid4_starting("0"), dA, bA, a, u, r, motion, "asset"), "failed",
                            diagnostic="FEBio stopped: Error Termination"),
        "a_8": write_record(store, make_request(uuid4_starting("8"), dA, bA, a, u, r, motion), "cancelled",
                            diagnostic="cancelled by the user"),
        "unnamed": write_record(store, make_request(uuid4_starting("3"), dA, bA, None, u, r, motion), "starting"),
        "other_path": write_record(store, make_request(uuid4_starting("4"), dA, bA, other, u, r, motion), "starting"),
        "other_doc": write_record(store, make_request(uuid4_starting("5"), dX, bA, a, u, r, motion), "starting"),
        "other_binding": write_record(store, make_request(uuid4_starting("6"), dA, bX, a, u, r, motion), "running"),
    }
    # a run folder beside the store; a record without run_hint is listed as recorded whatever lies around it
    (tmp_path / "runs" / "2026-12-01_trajectory_001").mkdir(parents=True)
    return {"store": store, "U": u, "R": r, "a": a, "other": other, "dA": dA, "bA": bA, "dX": dX, "bX": bX,
            "recs": recs, "tmp": tmp_path}


def test_C02_jobs_list_returns_only_this_files_and_bindings_records_sorted_by_job_id(mailbox):
    m = mailbox
    before = tree(m["store"])

    def ask(doc, bind, owner):
        return listed(jobs_list(m["store"], m["U"], doc, bind, owner, m["tmp"]))

    # the three records of (dA, bA, A), in job_id order (0..., 8..., f...), each exactly as recorded: a record
    # without run_hint stays as it is ("unconfirmed"), failed/cancelled keep their diagnostic and no result
    assert ask(m["dA"], m["bA"], m["a"]) == [m["recs"]["a_0"], m["recs"]["a_8"], m["recs"]["a_f"]]
    assert ask(m["dA"], m["bA"], None) == [m["recs"]["unnamed"]]  # "-" means the unnamed originator
    assert ask(m["dA"], m["bA"], m["other"]) == [m["recs"]["other_path"]]
    assert ask(m["dX"], m["bA"], m["a"]) == [m["recs"]["other_doc"]]
    assert ask(m["dA"], m["bX"], m["a"]) == [m["recs"]["other_binding"]]
    assert ask(str(uuid.uuid4()), m["bA"], m["a"]) == []  # another document: nothing of anyone else
    assert ask(m["dA"], str(uuid.uuid4()), m["a"]) == []  # another binding
    assert ask(m["dX"], m["bX"], m["a"]) == []
    assert tree(m["store"]) == before  # listing is read-only


def test_C02_jobs_list_on_a_store_without_jobs_is_empty(tmp_path):
    store = tmp_path / "store"
    u, _, _ = write_store(store)
    assert listed(jobs_list(store, u, str(uuid.uuid4()), str(uuid.uuid4()), None, tmp_path)) == []
    assert not (store / "jobs").exists() or not any((store / "jobs").iterdir())


LIST_REFUSALS = {
    # name: (argv builder, exit code, code)
    "wrong_store_id": (lambda m: ["jobs", "list", "--store", m["store"], "--expect-store-id", str(uuid.uuid4()),
                                  "--document", m["dA"], "--binding", m["bA"], "--owner-file", m["a"]], 1,
                       "store_mismatch"),
    "missing_store": (lambda m: ["jobs", "list", "--store", m["tmp"] / "no store", "--expect-store-id", m["U"],
                                 "--document", m["dA"], "--binding", m["bA"], "--owner-file", m["a"]], 1, "missing"),
    "no_owner_file": (lambda m: ["jobs", "list", "--store", m["store"], "--expect-store-id", m["U"],
                                 "--document", m["dA"], "--binding", m["bA"]], 2, "usage"),
    "no_document": (lambda m: ["jobs", "list", "--store", m["store"], "--expect-store-id", m["U"],
                               "--binding", m["bA"], "--owner-file", m["a"]], 2, "usage"),
    "no_expect_store_id": (lambda m: ["jobs", "list", "--store", m["store"], "--document", m["dA"],
                                      "--binding", m["bA"], "--owner-file", m["a"]], 2, "usage"),
}


@pytest.mark.parametrize("case", sorted(LIST_REFUSALS))
def test_C02_jobs_list_refuses_a_wrong_store_or_missing_filter(mailbox, case):
    make, exit_code, code = LIST_REFUSALS[case]
    before = tree(mailbox["store"])
    err = failed_json(asrp(*make(mailbox), cwd=mailbox["tmp"]), exit_code)
    assert err["code"] == code, err
    assert tree(mailbox["store"]) == before
    assert not (mailbox["tmp"] / "no store").exists()


# --- a bad request is refused before anything runs (no solver run) ------------------------------------------------


def _set(key, value):
    return lambda q, s: q.update({key: value})


def _drop(key):
    return lambda q, s: q.pop(key)


REQUEST_REFUSALS = {
    "store_id_differs_from_argv": _set("store_id", str(uuid.uuid4())),
    # a real version of the same store, so only the agreement with argv is wrong
    "revision_differs_from_argv": lambda q, s: q.update(revision=s["R2"]),
    "trajectory_digest_differs": lambda q, s: q.update(trajectory_sha256=sha(s["motion"].read_bytes() + b" ")),
    "fake_parent_state": _set("parent_state_id", str(uuid.uuid4())),
    "session_given": _set("session_id", str(uuid.uuid4())),
    "session_not_explicit": _drop("session_id"),
    "parent_not_explicit": _drop("parent_state_id"),
    "job_id_uuid1": _set("job_id", str(uuid.uuid1())),
    "job_id_not_a_uuid": _set("job_id", "job-1"),
    "job_id_escapes_the_store": _set("job_id", "../../escape"),
    "document_id_uuid1": _set("document_id", str(uuid.uuid1())),
    "binding_id_not_a_uuid": _set("binding_id", "binding"),
    "owner_file_relative": _set("owner_file", "A.blend"),
    "owner_file_not_a_string": _set("owner_file", 7),
    "target_unknown": _set("target", "scene"),
    "request_not_json": None,
}


@pytest.fixture
def start(tmp_path) -> dict:
    store = tmp_path / "store 起"
    u, r, r2 = write_store(store, {"bone.jaw": "下颌"})
    motion = tmp_path / "motion" / "trajectory.json"
    motion.parent.mkdir()
    shutil.copyfile(S1 / "trajectory.json", motion)
    owner = tmp_path / "A.blend"
    owner.write_bytes(b"")
    q = make_request(str(uuid.uuid4()), str(uuid.uuid4()), str(uuid.uuid4()), str(owner.resolve()), u, r, motion)
    return {"store": store, "U": u, "R": r, "R2": r2, "motion": motion, "request": q, "runs": tmp_path / "runs",
            "tmp": tmp_path}


@pytest.mark.parametrize("case", sorted(REQUEST_REFUSALS))
def test_C02_a_job_request_that_does_not_match_argv_or_the_rules_is_refused_before_anything_runs(start, case):
    s = start
    q = dict(s["request"])
    change = REQUEST_REFUSALS[case]
    path = s["tmp"] / "请求 request.json"
    if change is None:
        path.write_bytes(b'{"job_id": "not json')
    else:
        change(q, s)
        write_request(path, q)
    before = tree(s["tmp"] / "store 起")
    err = failed_json(asrp(*job_args(s["R"], s["motion"], s["store"], s["U"], path, s["runs"]), cwd=s["tmp"]))
    assert err["code"] != "usage", err  # a data error (exit 1), not an argument error
    assert tree(s["store"]) == before  # no job record, nothing else written
    assert not s["runs"].exists() or not any(s["runs"].iterdir()), sorted(p.name for p in s["runs"].iterdir())
    assert not any(p.name.startswith("escape") for p in s["tmp"].rglob("*")), "a job id wrote outside the store"


def test_C02_a_job_request_with_an_overflowing_integer_records_nothing(start):
    """Ruling 92: refuse the integer even in a request field that requires null."""
    s = start
    path = write_request(s["tmp"] / "request.json", s["request"] | {"session_id": 10**400})
    before = tree(s["tmp"])
    proc = asrp(*job_args(s["R"], s["motion"], s["store"], s["U"], path, s["runs"]), cwd=s["tmp"])
    err = failed_json(proc)
    assert err["code"] == "invalid", err
    assert tree(s["tmp"]) == before
    assert not s["runs"].exists()


def test_C02_a_job_id_already_recorded_is_not_started_again(start):
    s = start
    rec = write_record(s["store"], s["request"], "failed", diagnostic="an earlier attempt")
    before = tree(s["store"])
    path = write_request(s["tmp"] / "request.json", s["request"])
    err = failed_json(asrp(*job_args(s["R"], s["motion"], s["store"], s["U"], path, s["runs"]), cwd=s["tmp"]))
    assert err["code"] == "conflict", err
    assert tree(s["store"]) == before and read_record(s["store"], s["request"]["job_id"]) == rec
    assert not s["runs"].exists() or not any(s["runs"].iterdir())


# --- the real runs: states, hints, digests -----------------------------------------------------------------------


def test_C02_a_job_is_recorded_starting_before_its_run_folder_and_one_job_id_starts_one_run(jobs):
    w = jobs
    at = w.need("j1")
    store, j1 = w["store"], w["ids"]["j1"]
    assert Path(at["line"]["path"]).resolve() == job_record_path(store, j1).resolve()
    assert at["record"] == {"format": "asrp-job/1", "request": w["req"]["j1"], "status": "starting",
                            "run_hint": None, "results_sha256": None, "diagnostic": None}
    assert at["runs"] == []  # the record exists before any run folder
    assert by_id(listed(at["list"]))[j1] == at["record"]
    # the same job id started while the first is held: refused, nothing started, the record untouched
    err = failed_json(at["dup"])
    assert err["code"] == "conflict", err
    assert folders(w["root"] / "runs" / "j1_dup") == []
    assert at["record_after_dup"] == at["record"]
    assert at["proc"].returncode == 0 and "run COMPLETE" in at["proc"].stdout, said(at["proc"])
    assert len(folders(w["runs"]["j1"])) == 1
    # and started again after it completed: refused too, the complete record untouched
    again = w.need("j1_again")
    assert failed_json(again["proc"])["code"] == "conflict"
    assert again["after"] == again["before"]
    assert folders(w["root"] / "runs" / "j1_again") == []


def test_C02_a_running_job_names_its_run_folder_and_has_no_result_before_results_json(jobs):
    w = jobs
    at = w.need("j2")
    run_dir = Path(at["line"]["path"]).resolve()
    assert at["results_exists"] is False  # observed while held at results_pending
    rec = at["record"]
    assert rec["request"] == w["req"]["j2"] and rec["status"] == "running", rec
    assert rec["results_sha256"] is None and rec["diagnostic"] is None, rec
    assert resolve_hint(w["store"], rec["run_hint"]) == run_dir
    assert strict_loads((run_dir / JOB_BINDING).read_bytes()) == {
        "format": "asrp-run-job/1", "job_id": w["ids"]["j2"], "request_sha256": sha(canonical(w["req"]["j2"]))}
    shown = listed(at["list"])
    assert [x["request"]["job_id"] for x in shown] == [w["ids"]["j2"]]
    assert shown[0]["status"] == "running" and shown[0]["results_sha256"] is None, shown
    assert at["proc"].returncode == 0 and "run COMPLETE" in at["proc"].stdout, said(at["proc"])


def test_C02_two_jobs_on_one_version_and_motion_complete_with_their_own_run_and_full_results_digest(jobs):
    w = jobs
    w.need("j1")
    w.need("j2")
    store, u, r = w["store"], w["U"], w["R"]
    a = listed(lst(w, "A"))
    b = listed(lst(w, "B", owner=None))  # j2's owner is unnamed: "-"
    rec1, rec2 = by_id(a)[w["ids"]["j1"]], by_id(b)[w["ids"]["j2"]]
    assert [x["request"]["job_id"] for x in b] == [w["ids"]["j2"]]
    run1 = check_complete(rec1, w["req"]["j1"], store, u, r)
    run2 = check_complete(rec2, w["req"]["j2"], store, u, r)
    assert run1 != run2 and rec1["results_sha256"] != rec2["results_sha256"]
    for rec in (rec1, rec2):  # a cold start: session and parent explicitly null
        assert "session_id" in rec["request"] and rec["request"]["session_id"] is None
        assert "parent_state_id" in rec["request"] and rec["request"]["parent_state_id"] is None
    # the record on disk says the same
    for name, rec in (("j1", rec1), ("j2", rec2)):
        assert read_record(store, w["ids"][name]) == rec
    # nobody else's: another document, binding or owner file does not find these jobs
    assert w["ids"]["j1"] not in by_id(listed(lst(w, "B", owner=w["who"]["j1"][1])))
    assert w["ids"]["j2"] not in by_id(listed(lst(w, "A", owner=None)))
    assert w["ids"]["j1"] not in by_id(listed(lst(w, "C", owner=w["who"]["j1"][1])))
    assert listed(jobs_list(store, u, w["docs"]["A"], w["binds"]["B"], w["who"]["j1"][1], w["root"])) == []
    assert listed(jobs_list(store, u, w["docs"]["B"], w["binds"]["A"], None, w["root"])) == []
    assert listed(lst(w, "A", owner=w["who"]["j6"][1])) == []
    print(f"j1 {w['ids']['j1']} -> {rec1['run_hint']} H {rec1['results_sha256']}\n"
          f"j2 {w['ids']['j2']} -> {rec2['run_hint']} H {rec2['results_sha256']}")


def test_C02_run_hint_on_the_stores_drive_is_relative_to_the_store(jobs):
    w = jobs
    w.need("j1")
    rec = read_record(w["store"], w["ids"]["j1"])
    assert not Path(rec["run_hint"]).is_absolute() and not Path(rec["run_hint"]).drive, rec["run_hint"]
    assert resolve_hint(w["store"], rec["run_hint"]) == folders(w["runs"]["j1"])[0].resolve()


def test_C02_run_hint_on_another_drive_is_absolute(jobs):
    w = jobs
    if w["other"] is None:
        pytest.skip("NOT VERIFIED: this machine has no second drive for the runs folder")
    w.need("j2")
    rec = read_record(w["store"], w["ids"]["j2"])
    assert Path(rec["run_hint"]).is_absolute(), rec["run_hint"]
    assert Path(rec["run_hint"]).resolve() == folders(w["runs"]["j2"])[0].resolve()


def test_C02_failed_and_cancelled_jobs_keep_a_diagnostic_and_offer_no_result(jobs):
    w = jobs
    j4, j5 = w.need("j4"), w.need("j5")
    assert j4["proc"].returncode == 1 and "run FAILED" in j4["proc"].stdout, said(j4["proc"])
    assert j5["proc"].returncode == 2 and "run CANCELLED" in j5["proc"].stdout, said(j5["proc"])
    # at run_started the job's run folder is named and already holds its job binding
    run5 = Path(j5["line"]["path"]).resolve()
    assert resolve_hint(w["store"], j5["record"]["run_hint"]) == run5
    assert j5["record"]["status"] in UNCONFIRMED and j5["record"]["results_sha256"] is None
    assert j5["job_binding"] is not None and strict_loads(j5["job_binding"]) == {
        "format": "asrp-run-job/1", "job_id": w["ids"]["j5"], "request_sha256": sha(canonical(w["req"]["j5"]))}
    shown = listed(lst(w, "A"))
    assert [x["request"]["job_id"] for x in shown] == [w["ids"][n] for n in ("j4", "j5", "j1")]
    got = by_id(shown)
    for name, state in (("j4", "failed"), ("j5", "cancelled")):
        rec = got[w["ids"][name]]
        assert rec["request"] == w["req"][name] and rec["status"] == state, rec
        assert rec["results_sha256"] is None, rec
        assert rec["diagnostic"] not in (None, "", {}, []), rec
        run_dir = resolve_hint(w["store"], rec["run_hint"])
        assert run_dir == folders(w["runs"][name])[0].resolve() and not (run_dir / RESULTS).exists()
        assert read_record(w["store"], w["ids"][name]) == rec


# --- recovery of a completion interrupted between results.json and the complete record ----------------------------


def test_C02_a_job_killed_after_results_json_is_listed_complete_from_its_own_evidence_only(jobs):
    w = jobs
    at = w.need("j6")
    store, j6 = w["store"], w["ids"]["j6"]
    run_dir = Path(at["line"]["path"]).resolve()
    assert at["results"] is not None, "results.json was not on disk at results_committed"
    assert at["record"]["status"] == "running" and at["record"]["results_sha256"] is None, at["record"]
    assert resolve_hint(store, at["record"]["run_hint"]) == run_dir
    on_disk = job_record_path(store, j6).read_bytes()
    assert strict_loads(on_disk) == at["record"]  # the killed process wrote nothing more
    rec = by_id(listed(lst(w, "C")))[j6]
    assert check_complete(rec, w["req"]["j6"], store, w["U"], w["R"]) == run_dir
    assert rec["results_sha256"] == sha(at["results"]) and rec["run_hint"] == at["record"]["run_hint"]
    assert job_record_path(store, j6).read_bytes() == on_disk  # a completion is recovered by a read-only list


def _copy_world(w, dest: Path) -> Path:
    """The store and the store-drive runs folder copied with their relative layout, so relative hints still work."""
    shutil.copytree(w["store"], dest / w["store"].name)
    shutil.copytree(w["root"] / "runs", dest / "runs")
    return dest / w["store"].name


def _rewrite_record(store: Path, job_id: str, change) -> None:
    rec = strict_loads(job_record_path(store, job_id).read_bytes())
    change(rec)
    job_record_path(store, job_id).write_bytes(canonical(rec))


def _redigest(run_dir: Path, rel: str, fmt: str) -> None:
    m = strict_loads((run_dir / RESULTS).read_bytes())
    m["evidence"] = [file_entry(run_dir, rel, fmt) if f["path"] == rel else f for f in m["evidence"]]
    (run_dir / RESULTS).write_bytes(canonical(m))


def _sibling_hint(w, store, run6, run1):
    _rewrite_record(store, w["ids"]["j6"], lambda rec: rec.update(
        run_hint=os.path.relpath(run1, store.resolve()).replace("\\", "/")))


def _damaged_results(w, store, run6, run1):
    data = bytearray((run6 / RESULTS).read_bytes())
    i = data.index(b'"sha256":"') + len(b'"sha256":"')
    data[i] = ord("0") if data[i] != ord("0") else ord("1")  # same length, one digit of one evidence digest
    (run6 / RESULTS).write_bytes(bytes(data))


def _job_binding_of_another_job(w, store, run6, run1):
    (run6 / JOB_BINDING).write_bytes(canonical({"format": "asrp-run-job/1", "job_id": w["ids"]["j8"],
                                                "request_sha256": sha(canonical(w["req"]["j8"]))}))
    _redigest(run6, JOB_BINDING, "asrp-run-job/1")  # the manifest alone would now check out


def _request_motion_changed(w, store, run6, run1):
    _rewrite_record(store, w["ids"]["j6"], lambda rec: rec["request"].update(trajectory_sha256=sha(b"other motion")))


def _scene_binding_of_another_revision(w, store, run6, run1):
    b = strict_loads((run6 / SCENE_BINDING).read_bytes())
    b["revision"] = "0" * 64
    (run6 / SCENE_BINDING).write_bytes(json.dumps(b, ensure_ascii=False).encode("utf-8"))
    _redigest(run6, SCENE_BINDING, "asrp-run-binding/1")


def _no_run_hint(w, store, run6, run1):
    _rewrite_record(store, w["ids"]["j6"], lambda rec: rec.update(run_hint=None))


RECOVERY_TAMPER = {
    "untampered_copy": None,  # guard: the copy itself recovers j6, so each refusal below is about its one change
    "sibling_run_hint": _sibling_hint,  # another successful run of the same R and motion (j1's)
    "damaged_results": _damaged_results,
    "job_binding_of_another_job": _job_binding_of_another_job,
    "request_motion_changed": _request_motion_changed,
    "scene_binding_of_another_revision": _scene_binding_of_another_revision,
    "no_run_hint": _no_run_hint,
}


@pytest.mark.parametrize("case", sorted(RECOVERY_TAMPER))
def test_C02_recovery_refuses_evidence_that_is_not_this_jobs_own(jobs, tmp_path, case):
    w = jobs
    w.need("j6")
    w.need("j1")
    store = _copy_world(w, tmp_path)
    j1, j6 = w["ids"]["j1"], w["ids"]["j6"]
    run6 = resolve_hint(store, read_record(store, j6)["run_hint"])
    run1 = resolve_hint(store, read_record(store, j1)["run_hint"])
    assert tmp_path.resolve() in run6.parents and tmp_path.resolve() in run1.parents  # the copies, not the originals
    change = RECOVERY_TAMPER[case]
    if change is not None:
        change(w, store, run6, run1)
    disk = read_record(store, j6)
    before = tree(store)
    rec = by_id(listed(lst(w, "C", store=store, cwd=tmp_path)))[j6]
    if change is None:
        check_complete(rec, w["req"]["j6"], store, w["U"], w["R"])
    else:
        # not proven: shown as its last evidenced state, with no result to claim
        assert rec["status"] in UNCONFIRMED and rec["status"] == disk["status"], rec
        assert rec["results_sha256"] is None, rec
        assert rec["run_hint"] == disk["run_hint"], rec
    assert tree(store) == before  # nothing repaired, nothing written
    # j1 is untouched by any of this
    check_complete(by_id(listed(lst(w, "A", store=store, cwd=tmp_path)))[j1], w["req"]["j1"], store, w["U"], w["R"])


def test_C02_a_job_without_run_hint_stays_unconfirmed_even_beside_a_run_that_claims_it(jobs):
    w = jobs
    at, fake = w.need("j8"), w.need("plant")
    store, j8 = w["store"], w["ids"]["j8"]
    assert Path(at["line"]["path"]).resolve() == job_record_path(store, j8).resolve()
    assert at["runs"] == []
    assert at["record"]["status"] == "starting" and at["record"]["run_hint"] is None, at["record"]
    # the planted run names j8 in its job binding and its manifest checks out; only the record knows it is not j8's
    assert strict_loads((fake / JOB_BINDING).read_bytes())["job_id"] == j8
    shown = listed(lst(w, "C"))
    assert [x["request"]["job_id"] for x in shown] == [w["ids"]["j6"], j8]
    rec = by_id(shown)[j8]
    assert rec == at["record"], rec  # no run folder is scanned to guess the owner


# --- rulings 68-70 (after the review of ticket 015) --------------------------------------------------------------


def test_C02_jobs_list_on_a_healthy_store_answers_an_empty_unreadable_list(mailbox):
    m = mailbox
    got, bad = answer(jobs_list(m["store"], m["U"], m["dA"], m["bA"], m["a"], m["tmp"]))
    assert bad == []
    assert got == [m["recs"]["a_0"], m["recs"]["a_8"], m["recs"]["a_f"]]


def test_C02_jobs_list_puts_invalid_record_fields_in_unreadable(mailbox):
    """Rulings 92 and 93: use the file name to report a record whose fields cannot be trusted."""
    m = mailbox
    base = m["recs"]["a_f"]
    request = base["request"]
    cases = {
        "status": {"status": "done"},
        "run_hint": {"run_hint": []},
        "results_sha256_type": {"results_sha256": 1},
        "results_sha256_length": {"results_sha256": "0" * 63},
        "results_sha256_uppercase": {"results_sha256": "A" * 64},
        "results_sha256_non_hex": {"results_sha256": "g" * 64},
        "diagnostic": {"diagnostic": {"message": "failed"}},
        "request_not_object": {"request": []},
        "request_missing_field": {"request": {k: v for k, v in request.items() if k != "target"}},
        "request_extra_field": {"request": request | {"extra": None}},
        "integer_overflow": {"diagnostic": 10**400},
    }
    expected_bad = {}
    for case, fields in cases.items():
        job_id = str(uuid.uuid4())
        record = base | fields
        if isinstance(record["request"], dict):
            record["request"] = record["request"] | {"job_id": job_id}
        job_record_path(m["store"], job_id).write_bytes(canonical(record))
        expected_bad[job_id] = case

    before = tree(m["tmp"])
    got, bad = answer(jobs_list(m["store"], m["U"], m["dA"], m["bA"], m["a"], m["tmp"]))
    assert tree(m["tmp"]) == before
    assert bad == sorted(expected_bad), {case: job_id in bad for job_id, case in expected_bad.items()}
    assert got == [m["recs"]["a_0"], m["recs"]["a_8"], base], got


def _newer_format(w):
    def make(p: Path):
        p.write_bytes(canonical({"format": "asrp-job/2", "request": w["req"]["j1"] | {"job_id": p.stem},
                                 "status": "starting", "run_hint": None, "results_sha256": None, "diagnostic": None}))
    return make


# each makes S/jobs/<uuid4>.json unreadable; ids chosen so that the order they are added in is not their sorted order
UNREADABLE = {
    "not_json": ("c", lambda w: lambda p: p.write_bytes(b'{"format": "asrp-job/1", "request": ')),
    "folder": ("2", lambda w: lambda p: p.mkdir()),
    "newer_format": ("9", _newer_format),
}


@pytest.mark.parametrize("case", [*sorted(UNREADABLE), "all_three"])
def test_C02_one_unreadable_job_record_does_not_fail_the_listing_for_everyone(jobs, tmp_path, case):
    """Ruling 68: a record that is not JSON, a folder in a record's place and a record of a newer format are each
    named in `unreadable` (ids from the file names, sorted); A's own jobs are listed as before."""
    w = jobs
    w.need("j1")
    w.need("j4")
    w.need("j5")
    store = _copy_world(w, tmp_path)
    # expected: A's records as they lie on disk (j1 complete with its own run's digest, j4 failed, j5 cancelled)
    expected = [read_record(store, w["ids"][n]) for n in ("j4", "j5", "j1")]
    check_complete(expected[2], w["req"]["j1"], store, w["U"], w["R"])
    assert listed(lst(w, "A", store=store, cwd=tmp_path)) == expected  # the copy before any damage
    names = list(UNREADABLE) if case == "all_three" else [case]  # added c..., 2..., 9...
    steps = [(uuid4_starting(UNREADABLE[n][0]), UNREADABLE[n][1](w)) for n in names]
    added = []
    for job_id, make in steps:
        make(job_record_path(store, job_id))
        added.append(job_id)
        before = tree(store)
        got, bad = answer(lst(w, "A", store=store, cwd=tmp_path))
        assert got == expected, (job_id, got)
        assert bad == sorted(added), (bad, sorted(added))
        assert tree(store) == before


def _not_this_jobs_sibling(w, store, run1):
    """(a) j1's record names j2's run and j2's digest (both real, complete, same revision and motion)."""
    hint2 = read_record(store, w["ids"]["j2"])["run_hint"]
    digest2 = sha((resolve_hint(store, hint2) / RESULTS).read_bytes())
    assert digest2 == read_record(store, w["ids"]["j2"])["results_sha256"]
    _rewrite_record(store, w["ids"]["j1"], lambda rec: rec.update(run_hint=hint2, results_sha256=digest2))
    return w["docs"]["A"], digest2


def _not_this_jobs_document(w, store, run1):
    """(b) the stored request's document_id edited; the record is asked for by that other document."""
    other = str(uuid.uuid4())
    _rewrite_record(store, w["ids"]["j1"], lambda rec: rec["request"].update(document_id=other))
    return other, None


def _not_this_jobs_results(w, store, run1):
    """(c) the results.json at the run_hint replaced by different valid bytes (same content, other spelling)."""
    data = (run1 / RESULTS).read_bytes()
    new = (json.dumps(strict_loads(data), indent=1, ensure_ascii=False) + "\n").encode("utf-8")
    assert new != data and strict_loads(new) == strict_loads(data)
    (run1 / RESULTS).write_bytes(new)
    return w["docs"]["A"], None


NOT_THIS_JOBS = {
    "untouched": None,  # positive control
    "sibling_run_and_digest": _not_this_jobs_sibling,
    "document_id_edited": _not_this_jobs_document,
    "results_json_replaced": _not_this_jobs_results,
}


@pytest.mark.parametrize("case", sorted(NOT_THIS_JOBS))
def test_C02_a_record_that_says_complete_is_shown_complete_only_when_it_is_this_jobs(jobs, tmp_path, case):
    """Ruling 69 (with ruling 32): otherwise the stored state with results_sha256 null, never another digest."""
    w = jobs
    w.need("j1")
    w.need("j2")
    store = _copy_world(w, tmp_path)
    j1 = w["ids"]["j1"]
    run1 = resolve_hint(store, read_record(store, j1)["run_hint"])
    assert tmp_path.resolve() in run1.parents
    own_digest = sha((run1 / RESULTS).read_bytes())
    change = NOT_THIS_JOBS[case]
    document, foreign = (w["docs"]["A"], None) if change is None else change(w, store, run1)
    disk = read_record(store, j1)
    assert disk["status"] == "complete" and disk["results_sha256"] is not None, disk
    before = tree(store)
    got = by_id(listed(jobs_list(store, w["U"], document, w["binds"]["A"], w["who"]["j1"][1], tmp_path)))
    rec = got[j1]
    if change is None:
        check_complete(rec, w["req"]["j1"], store, w["U"], w["R"])
        assert rec["results_sha256"] == own_digest == disk["results_sha256"]
    else:
        assert rec["results_sha256"] is None, rec
        assert foreign is None or rec["results_sha256"] != foreign
        assert rec == disk | {"results_sha256": None}, (rec, disk)
    assert tree(store) == before


UNC_HINTS = {"forward": "//server/share/run", "backslash": "\\\\server\\share\\run"}


@pytest.mark.parametrize("status", ["complete", "running"])
@pytest.mark.parametrize("form", sorted(UNC_HINTS))
def test_C02_a_network_run_hint_is_not_followed(mailbox, form, status):
    """Ruling 70: a UNC run_hint is refused: shown in its stored state, results_sha256 null, and quickly (a network
    lookup would be noticed by the time bound)."""
    m = mailbox
    motion = m["tmp"] / "trajectory.json"
    req = make_request(uuid4_starting("9"), m["dA"], m["bA"], m["a"], m["U"], m["R"], motion)
    stored = write_record(m["store"], req, status, run_hint=UNC_HINTS[form],
                          results_sha256=sha(b"not this job's results") if status == "complete" else None)
    t0 = time.monotonic()
    proc = jobs_list(m["store"], m["U"], m["dA"], m["bA"], m["a"], m["tmp"])
    took = time.monotonic() - t0
    rec = by_id(listed(proc))[req["job_id"]]
    assert rec == stored | {"results_sha256": None}, rec
    assert took < 10, f"jobs list took {took:.1f} s: the network path was looked up"


def test_C02_the_diagnostic_of_a_job_that_failed_before_its_run_folder_names_no_absolute_path(start):
    """Ruling 70: the diagnostic is English (ASCII here), non-empty, with no absolute path of this machine."""
    s = start
    runs_file = s["tmp"] / "runs is a file"
    runs_file.write_bytes(b"")
    path = write_request(s["tmp"] / "请求 request.json", s["request"])
    proc = asrp(*job_args(s["R"], s["motion"], s["store"], s["U"], path, runs_file), cwd=s["tmp"])
    assert proc.returncode != 0, said(proc)
    rec = read_record(s["store"], s["request"]["job_id"])
    assert rec is not None and rec["status"] == "failed", (rec, said(proc))
    diag = rec["diagnostic"]
    assert isinstance(diag, str) and diag.strip(), rec
    assert diag.isascii(), diag
    root = str(s["tmp"].resolve())
    for spelling in {root, root.replace("\\", "/"), str(s["tmp"]), str(s["tmp"]).replace("\\", "/")}:
        assert spelling.lower() not in diag.lower(), diag
    assert not re.search(r"(?<![A-Za-z])[A-Za-z]:[\\/]", diag), diag


# --- two checks the verifier found unwatched ---------------------------------------------------------------------


def _append_newline_to_archived_motion(run_dir: Path) -> None:
    """The archived trajectory changed (a newline appended, still the same valid trajectory) and its record in the
    run folder's provenance.json updated, so the run folder agrees with itself but not with the job's request."""
    traj = run_dir / "trajectory.json"
    data = traj.read_bytes() + b"\n"
    traj.write_bytes(data)
    prov = strict_loads((run_dir / "provenance.json").read_bytes())
    assert "trajectory.json" in prov["inputs"], sorted(prov["inputs"])
    prov["inputs"]["trajectory.json"] = {"sha256": sha(data), "bytes": len(data)}
    (run_dir / "provenance.json").write_bytes((json.dumps(prov, indent=2) + "\n").encode("utf-8"))


ARCHIVED_MOTION = {"untouched": None, "changed_and_reprovenanced": _append_newline_to_archived_motion}


@pytest.mark.parametrize("case", sorted(ARCHIVED_MOTION))
def test_C02_a_job_completes_only_when_its_archived_trajectory_is_the_one_it_asked_for(tmp_path, case):
    """Spec 7: the archived trajectory must be the request's trajectory_sha256, not only agree with the run folder's
    own provenance. Held at results_pending (report and final provenance on disk, results.json not yet)."""
    need_febio()
    store = tmp_path / "store 轨迹"
    u, r, _ = write_store(store)
    motion = tmp_path / "motion" / "trajectory.json"
    motion.parent.mkdir()
    shutil.copyfile(S1 / "trajectory.json", motion)
    doc, bind = str(uuid.uuid4()), str(uuid.uuid4())
    req = make_request(str(uuid.uuid4()), doc, bind, None, u, r, motion)
    req_path = write_request(tmp_path / "request.json", req)
    change = ARCHIVED_MOTION[case]
    h = Held(job_args(r, motion, store, u, req_path, tmp_path / "runs"), "results_pending", tmp_path)
    try:
        run_dir = Path(h.report()["path"]).resolve()
        assert not (run_dir / RESULTS).exists()
        if change is not None:
            change(run_dir)
            # the run folder's own reader accepts the changed folder: only the request can tell
            from asrp_core import legacy_results
            read = legacy_results.read_run_folder(run_dir, allow_binding=True)
            got = {f["path"]: f["sha256"] for f in read.manifest["evidence"]}["trajectory.json"]
            assert got == sha((run_dir / "trajectory.json").read_bytes()) != req["trajectory_sha256"]
        proc = h.release()
    finally:
        h.close()
    shown = by_id(listed(jobs_list(store, u, doc, bind, None, tmp_path)))[req["job_id"]]
    if change is None:
        assert proc.returncode == 0 and "run COMPLETE" in proc.stdout, said(proc)
        check_complete(shown, req, store, u, r)
        return
    assert proc.returncode != 0 and "run COMPLETE" not in proc.stdout, said(proc)
    assert not (run_dir / RESULTS).exists(), "a results.json for this job was handed out"
    for p in tmp_path.rglob(RESULTS):  # nor anywhere else under this test's folder
        jb = p.parent / JOB_BINDING
        assert not jb.is_file() or strict_loads(jb.read_bytes())["job_id"] != req["job_id"], p
    assert shown["status"] != "complete" and shown["results_sha256"] is None, shown
    assert read_record(store, req["job_id"])["status"] != "complete"


def test_C02_a_record_under_another_job_ids_file_name_is_not_a_second_job(jobs, tmp_path):
    """Spec 7: S/jobs/<job_id>.json holds that job only. A good complete record copied unchanged under another
    UUIDv4 file name is named in `unreadable`; the job it describes is listed once."""
    w = jobs
    w.need("j1")
    w.need("j4")
    w.need("j5")
    store = _copy_world(w, tmp_path)
    expected = [read_record(store, w["ids"][n]) for n in ("j4", "j5", "j1")]
    check_complete(expected[2], w["req"]["j1"], store, w["U"], w["R"])
    copy_id = uuid4_starting("a")  # sorts between j5 (8...) and j1 (f...)
    shutil.copyfile(job_record_path(store, w["ids"]["j1"]), job_record_path(store, copy_id))
    assert read_record(store, copy_id)["request"]["job_id"] == w["ids"]["j1"]
    before = tree(store)
    got, bad = answer(lst(w, "A", store=store, cwd=tmp_path))
    assert [x["request"]["job_id"] for x in got].count(w["ids"]["j1"]) == 1, got
    assert got == expected, got
    assert bad == [copy_id], bad
    assert tree(store) == before
