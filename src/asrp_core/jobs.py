"""The store-backed mailbox for cold runs."""

import os
import time
from contextlib import suppress
from pathlib import Path
from uuid import uuid4

from asrp_core import results, revision_store
from asrp_core.revision_store import RevisionError, canonical, sha256, strict_json, verify_digest

FORMAT = "asrp-job/1"
REQUEST_FIELDS = {"job_id", "document_id", "owner_file", "binding_id", "store_id", "revision", "session_id",
                  "parent_state_id", "trajectory_sha256", "target"}
RECORD_FIELDS = {"format", "request", "status", "run_hint", "results_sha256", "diagnostic"}
STATES = ("starting", "running", "complete", "failed", "cancelled")
TRAJECTORY = "trajectory.json"


def _is_digest(value) -> bool:
    return isinstance(value, str) and revision_store.HEX64.fullmatch(value) is not None


def _owner_path(value, at) -> Path | None:
    if value is None:
        return None
    if isinstance(value, str):
        path = Path(value)
        spelling = value.replace(os.sep, "/")
        reserved = os.name == "nt" and any(os.path.isreserved(part) for part in path.parts[1:])
        if (path.is_absolute() and path.as_posix() == spelling and ".." not in path.parts
                and "\0" not in value and not reserved):
            return path
    raise RevisionError("invalid", "owner_file must be a resolved absolute path or null", at)


def _check_request(request, at) -> Path | None:
    if not isinstance(request, dict) or set(request) != REQUEST_FIELDS:
        raise RevisionError("invalid", "Expected exactly the cold-start job request fields", at)
    for key in ("job_id", "document_id", "binding_id", "store_id"):
        if not revision_store.is_uuid4(request[key]):
            raise RevisionError("invalid", f"{key} must be a UUIDv4", at)
    for key in ("revision", "trajectory_sha256"):
        if not _is_digest(request[key]):
            raise RevisionError("invalid", f"{key} must be a lowercase SHA-256 digest", at)
    if request["session_id"] is not None or request["parent_state_id"] is not None:
        raise RevisionError("invalid", "Cold-start session_id and parent_state_id must be null", at)
    if request["target"] not in ("asset", "files"):
        raise RevisionError("invalid", "target must be asset or files", at)
    return _owner_path(request["owner_file"], at)


def _mailbox_path(root: Path, relative: str) -> Path:
    path = root / relative
    if not revision_store.same_path(path, revision_store.resolved_under(root, relative)):
        raise RevisionError("invalid", "Mailbox paths must not redirect", path)
    return path


def _write_record(path: Path, record: dict, *, create: bool = False) -> None:
    candidate = path.with_name(f".{uuid4()}.tmp")
    try:
        revision_store.write_new(candidate, canonical(record))
        if create:
            if not revision_store.install_new(candidate, path):
                raise RevisionError("conflict", "This job ID is already recorded", path)
        else:
            # Windows can refuse a replace while another process has the old record open.
            for attempt in range(revision_store.INSTALL_ATTEMPTS):
                try:
                    candidate.replace(path)
                    break
                except PermissionError as exc:
                    if (getattr(exc, "winerror", None) not in (5, revision_store.SHARING_VIOLATION)
                            or attempt == revision_store.INSTALL_ATTEMPTS - 1):
                        raise
                    time.sleep(revision_store.INSTALL_RETRY_DELAY)
    except OSError as exc:
        raise RevisionError("io", f"Cannot write job record: {exc.strerror or type(exc).__name__}", path) from exc
    finally:
        with suppress(OSError):
            candidate.unlink(missing_ok=True)


def _binding(request: dict) -> dict:
    return {"format": results.JOB_BINDING_FORMAT, "job_id": request["job_id"],
            "request_sha256": sha256(canonical(request))}


def _run_hint(store: Path, run_dir: Path) -> str:
    try:
        return Path(os.path.relpath(run_dir, store)).as_posix()
    except ValueError:  # Windows paths on different drives or shares
        return run_dir.as_posix()


class Job:
    def __init__(self, path: Path, request: dict):
        self.path = path
        self.binding = canonical(_binding(request))
        self.record = {"format": FORMAT, "request": request, "status": "starting", "run_hint": None,
                       "results_sha256": None, "diagnostic": None}

    def start_run(self, run_dir: Path) -> None:
        self._update(status="running", run_hint=_run_hint(self.path.parent.parent, run_dir))

    def finish(self, status: str, *, digest: str | None = None, diagnostic: str | None = None) -> None:
        self._update(status=status, results_sha256=digest, diagnostic=diagnostic)

    def fail(self, error: RevisionError | None = None) -> None:
        diagnostic = "The simulation failed. See the run report for details."
        if error is not None:
            diagnostic = {
                "io": "A file operation for the job failed.",
                "missing": "A file or program required by the job was missing.",
                "digest_mismatch": "Run evidence did not match its expected digest.",
            }.get(error.details["code"], "The job could not be completed.")
        self.finish("failed", diagnostic=diagnostic)

    def check_motion(self, manifest: dict) -> None:
        # The reader checks against provenance. Both archived files can agree and still differ from the request.
        actual = next(ref["sha256"] for ref in manifest["evidence"] if ref["path"] == TRAJECTORY)
        expected = self.record["request"]["trajectory_sha256"]
        if actual != expected:
            raise RevisionError("digest_mismatch", "Archived trajectory differs from the job request",
                                TRAJECTORY, expected, actual)

    def _update(self, **fields) -> None:
        record = self.record | fields
        _write_record(self.path, record)
        self.record = record


def record_job(root: Path, request_path: Path, binding: dict, motion: Path, motion_arg: str) -> Job:
    try:
        source = request_path.resolve()
        request = strict_json(revision_store.read_regular(source.parent, source), request_path)
    except RevisionError as exc:
        raise RevisionError(exc.details["code"], str(exc), request_path) from exc
    except OSError as exc:
        code = "missing" if isinstance(exc, FileNotFoundError) else "io"
        raise RevisionError(code, f"Cannot read job request: {exc.strerror or type(exc).__name__}", request_path) from exc
    except (ValueError, RuntimeError) as exc:
        raise RevisionError("invalid", f"Cannot resolve job request: {exc}", request_path) from exc
    owner = _check_request(request, request_path)
    if owner is not None:
        try:
            resolved = owner.resolve()
        except (OSError, ValueError, RuntimeError) as exc:
            raise RevisionError("invalid", "owner_file cannot be resolved", request_path) from exc
        if resolved != owner:
            raise RevisionError("invalid", "owner_file must be resolved", request_path)
    for key, code in (("store_id", "store_mismatch"), ("revision", "invalid")):
        if request[key] != binding[key]:
            raise RevisionError(code, f"Job request {key} differs from the run", request_path,
                                binding[key], request[key])
    path = _mailbox_path(root, f"jobs/{request['job_id']}.json")
    if os.path.lexists(path):
        raise RevisionError("conflict", "This job ID is already recorded", path)
    verify_digest(motion.read_bytes(), request["trajectory_sha256"], motion_arg)
    path.parent.mkdir(exist_ok=True)
    job = Job(path, request)
    _write_record(path, job.record, create=True)
    return job


def _matches_completed_run(run_dir: Path, record: dict) -> bool:
    read = results.read_results_manifest(run_dir)
    if read.sha256 != record["results_sha256"]:
        return False
    binding = canonical(_binding(record["request"]))
    digests = [ref["sha256"] for ref in read.manifest["evidence"] if ref["path"] == results.JOB_BINDING_NAME]
    return digests == [sha256(binding)] and results.read_member(run_dir, results.JOB_BINDING_NAME) == binding


def _confirm_result(root: Path, record: dict) -> dict:
    unconfirmed = record | {"results_sha256": None}
    hint = record["run_hint"]
    request = record["request"]
    try:
        if not isinstance(hint, str) or not hint or hint.replace("\\", "/").startswith("//"):
            return unconfirmed
        path = Path(hint)
        if path.anchor and not path.is_absolute():
            return unconfirmed  # A drive-relative or rooted Windows path depends on ambient state.
        run_dir = (root / path).resolve()
        if record["status"] == "complete":
            return record if _matches_completed_run(run_dir, record) else unconfirmed
        read = results.read_results_file(run_dir)
        scene = read.manifest["scene"]
        if scene["store_id"] != request["store_id"] or scene["revision"] != request["revision"]:
            return unconfirmed
        evidence = {ref["path"]: ref["sha256"] for ref in read.manifest["evidence"]}
        if evidence[TRAJECTORY] != request["trajectory_sha256"] or results.JOB_BINDING_NAME not in evidence:
            return unconfirmed
        binding = results.read_member(run_dir, results.JOB_BINDING_NAME)
        # Check that the association was read from the same evidence snapshot as the results digest.
        if (sha256(binding) == evidence[results.JOB_BINDING_NAME]
                and strict_json(binding, results.JOB_BINDING_NAME) == _binding(request)):
            return record | {"status": "complete", "results_sha256": read.sha256, "diagnostic": None}
    except (RevisionError, OSError, ValueError, RuntimeError, ArithmeticError, TypeError, LookupError):
        pass  # An incomplete or damaged run contributes no completion evidence.
    return unconfirmed


def _read_record(root: Path, path: Path, store_id: str) -> dict:
    safe_path = _mailbox_path(root, f"jobs/{path.name}")
    raw = revision_store.read_regular(root, safe_path)
    record = strict_json(raw, path)
    if not isinstance(record, dict) or set(record) != RECORD_FIELDS:
        raise RevisionError("invalid", "Invalid job record fields", path)
    if record["format"] != FORMAT:
        raise RevisionError("unsupported_format", "Unknown job record format", path, FORMAT, record["format"])
    request = record["request"]
    _check_request(request, path)
    if request["job_id"] != path.stem or request["store_id"] != store_id or record["status"] not in STATES:
        raise RevisionError("invalid", "Job record identity or status differs from its mailbox", path)
    if record["run_hint"] is not None and not isinstance(record["run_hint"], str):
        raise RevisionError("invalid", "run_hint must be a string or null", path)
    if record["results_sha256"] is not None and not _is_digest(record["results_sha256"]):
        raise RevisionError("invalid", "results_sha256 must be a lowercase SHA-256 digest or null", path)
    if record["diagnostic"] is not None and not isinstance(record["diagnostic"], str):
        raise RevisionError("invalid", "diagnostic must be a string or null", path)
    return record


def list_jobs(store: Path, expected_store_id: str, document: str, binding: str, owner: str) -> dict:
    for option, value in (("--document", document), ("--binding", binding)):
        if not revision_store.is_uuid4(value):
            raise RevisionError("invalid", f"{option} must be a UUIDv4", option)
    owner = None if owner == "-" else owner
    _owner_path(owner, "--owner-file")

    found = []
    unreadable = []
    try:
        root = store.resolve()
        if not root.exists():
            raise RevisionError("missing", "Scene store is missing", store)
        store_id = revision_store.open_store(root, expected_store_id)
        directory = _mailbox_path(root, "jobs")
        try:
            paths = sorted(directory.iterdir())
        except FileNotFoundError:
            paths = []
        except NotADirectoryError as exc:
            raise RevisionError("invalid", "The job mailbox must be a directory", directory) from exc

        for path in paths:
            job_id = path.stem
            if path.suffix != ".json" or not revision_store.is_uuid4(job_id):
                continue
            try:
                record = _read_record(root, path, store_id)
            except (RevisionError, OSError):
                unreadable.append(job_id)
                continue
            request = record["request"]
            if (request["document_id"], request["binding_id"], request["owner_file"]) == (document, binding, owner):
                if record["status"] in ("starting", "running", "complete"):
                    record = _confirm_result(root, record)
                else:
                    record["results_sha256"] = None
                found.append(record)
    except OSError as exc:
        raise RevisionError("io", f"Cannot read job mailbox: {exc.strerror or type(exc).__name__}",
                            exc.filename or store) from exc
    except (ValueError, RuntimeError) as exc:
        raise RevisionError("invalid", f"Cannot resolve job mailbox: {exc}", store) from exc
    return {"jobs": found, "unreadable": unreadable}
