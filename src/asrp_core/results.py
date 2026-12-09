"""Read-only access to a results manifest (SPEC section 5): the single dispatch behind `asrp results inspect`.

`inspect` takes what the user gave (a results.json, or a folder) and decides which reader owns it. Nothing here
writes: no store, no results.json, no cache. This module also holds the small helpers every reader shares (safe
member names, files read under the root, the File entry); readers for complete run folders and for results.json
files plug into `read_results_file` and `_read_run_folder` below.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import NamedTuple

from asrp_core import revision_store
from asrp_core.revision_store import RevisionError, canonical, logical_path, sha256, strict_json

FORMAT = "asrp-results/1"
RESULTS_NAME = "results.json"
STATE_NAME = "state.json"
REQUIRED_NAME = "results-required.json"
REQUIRED_FORMAT = "asrp-results-required/1"
BINDING_NAME = "scene-binding.json"
BINDING_FORMAT = "asrp-run-binding/1"
JOB_BINDING_NAME = "job-binding.json"
JOB_BINDING_FORMAT = "asrp-run-job/1"
PLAYBACK_NAME = "playback.json"
RUN_RECORDS = ("provenance.json", "run_report.json")
MANIFEST_FIELDS = {"format", "subject", "scene", "coordinates", "producer", "evidence", "status", "timeline",
                   "surfaces", "streams", "rigid_tracks"}
COORDINATES = {"length_unit": "mm", "up": "Z", "space": "world", "vertex_order": "source_rows_0_based"}
ADAPTER = "asrp-legacy-results/1"
SESSION_KINDS = ("session_state", "session_state_export")
SESSION_EVIDENCE = (STATE_NAME, "segment.json")  # files only a session state or its exported package holds


class ResultsRead(NamedTuple):
    """What `inspect` returns: the manifest and the digest `--expect-sha256` is checked against."""

    manifest: dict
    sha256: str


def manifest_digest(manifest: dict) -> str:
    """H of a virtual manifest: SHA-256 of its canonical encoding."""
    return sha256(canonical(manifest))


def file_ref(path: str, fmt: str, data: bytes) -> dict:
    """File={path,format,bytes,sha256} over the whole original file (SPEC 5.1)."""
    return {"path": path, "format": fmt, "bytes": len(data), "sha256": sha256(data)}


def check_member_name(name, at) -> str:
    """A name from a results record, as a safe relative path inside the root: the shared rule
    `revision_store.logical_path`, and in a results record no backslash (ruling 35)."""
    if not isinstance(name, str) or not name:
        raise RevisionError("invalid", "Expected a file name", at)
    if "\\" in name:
        raise RevisionError("invalid", "A file name in a results record uses forward slashes only", at, actual=name)
    try:
        return logical_path(name)
    except RevisionError as exc:
        raise RevisionError("invalid", "File name is not a plain relative path inside the folder", at,
                            actual=name) from exc


def read_member(root: Path, name: str) -> bytes:
    """The bytes of one regular file under root, opened so that a link cannot lead out of it. Errors point at
    the relative name, never at an absolute path."""
    try:
        return revision_store.read_regular(root, revision_store.resolved_under(root, name))
    except RevisionError as exc:
        details = exc.details
        raise RevisionError(details["code"], details["message"], name, details["expected"], details["actual"]) from exc
    except OSError as exc:  # e.g. held open exclusively by another process; strerror carries no path
        raise RevisionError("io", f"Cannot read the file: {exc.strerror or type(exc).__name__}", name) from exc


def read_json_member(root: Path, name: str) -> object:
    return strict_json(read_member(root, name), name)


def check_required_marker(root: Path) -> None:
    marker = read_json_member(root, REQUIRED_NAME)
    if marker != {"format": REQUIRED_FORMAT}:
        raise RevisionError("invalid", "Unreadable results-required marker", REQUIRED_NAME,
                            REQUIRED_FORMAT, marker.get("format") if isinstance(marker, dict) else None)


def rest_root(root: Path, surface: dict) -> Path:
    """The folder a surface's rest file is read from: the results' own folder, or the session's sealed build for a
    live session state (`rest.base` is `session_build`; the state folder is SESSION/states/<id>)."""
    return root.parent.parent / "build" if surface["rest"].get("base") == "session_build" else root


def inspect(target: Path) -> ResultsRead:
    """Dispatch on the kind of input. An explicit results.json that is absent is `missing`; a folder with a
    results.json is read strictly and never falls back; without one the order is: results-required marker, run
    records, and only then a stand-alone playback package."""
    if target.name.casefold() == RESULTS_NAME and (target.is_symlink() or target.is_junction() or not target.is_dir()):
        if not os.path.lexists(target):
            raise RevisionError("missing", "Nothing to read at this path", target)
        # Keep the root at the supplied name's parent even when the file is a link.
        return read_results_file(target.parent.resolve(), target.name)
    if not target.exists():
        raise RevisionError("missing", "Nothing to read at this path", target)
    if target.is_file():
        raise RevisionError("unsupported_format", "Give a results.json or a results folder", target)
    root = target.resolve()
    if os.path.lexists(root / RESULTS_NAME):
        return read_results_file(root)
    if (root.parent.name == "states" and revision_store.HEX64.fullmatch(root.name)) or os.path.lexists(root / STATE_NAME):
        # a session state, live or exported: never handed to the readers of older run folders
        raise RevisionError("missing", "A session state requires results.json", RESULTS_NAME)
    if os.path.lexists(root / REQUIRED_NAME):
        check_required_marker(root)
        raise RevisionError("missing", "The run requires results.json, which has not been published (absent)",
                            REQUIRED_NAME)
    if any(os.path.lexists(root / record) for record in (*RUN_RECORDS, BINDING_NAME)):
        return _read_run_folder(root)
    if os.path.lexists(root / PLAYBACK_NAME):
        from asrp_core import results_bundle

        return results_bundle.read_bundle(root)
    raise RevisionError("missing", "No results manifest, run records or playback package in this folder", target)


def read_results_manifest(root: Path, name: str = RESULTS_NAME) -> ResultsRead:
    """Read the canonical manifest and its digest without opening any referenced file."""
    raw = read_member(root, name)
    value = strict_json(raw, name)
    if not isinstance(value, dict) or not isinstance(value.get("format"), str):
        raise RevisionError("invalid", "A results file is a JSON object with a format", name)
    if value["format"] != FORMAT:
        raise RevisionError("unsupported_format", "Unknown results format", name, FORMAT, value["format"])
    absent = sorted(MANIFEST_FIELDS - set(value))
    if absent:
        raise RevisionError("invalid", f"Results file lacks {', '.join(absent)}", name)
    if set(value) != MANIFEST_FIELDS or raw != canonical(value):
        raise RevisionError("invalid", "Expected the canonical results object with exactly its declared fields", name)
    return ResultsRead(value, sha256(raw))


def read_results_file(root: Path, name: str = RESULTS_NAME) -> ResultsRead:
    """Verify the published bytes, then derive the manifest again from the same evidence bytes."""
    read = read_results_manifest(root, name)
    value = read.manifest
    subject = value["subject"]
    kind = subject.get("kind") if isinstance(subject, dict) else None
    if not isinstance(kind, str):
        raise RevisionError("invalid", "Expected a subject kind", f"{name}#/subject/kind")
    marked = os.path.lexists(root / REQUIRED_NAME)
    if marked:
        check_required_marker(root)
    if root.parent.name == "states" and revision_store.HEX64.fullmatch(root.name) and kind != "session_state":
        raise RevisionError("invalid", "Expected a session state manifest", f"{name}#/subject/kind")
    if kind not in SESSION_KINDS and any(os.path.lexists(root / member) for member in SESSION_EVIDENCE):
        # a session state is known by its evidence before its kind is believed: a kind that contradicts it is
        # refused here and never handed to the reader of older runs
        raise RevisionError("invalid", "The folder holds a session state, which its subject kind contradicts",
                            f"{name}#/subject/kind", list(SESSION_KINDS), kind)
    if kind in SESSION_KINDS:
        from asrp_core import session_results  # it imports this module

        (session_results.verify_live if kind == "session_state" else session_results.verify_package)(root, value)
        return read
    if kind == "candidate_cold_start":
        from asrp_core import results_candidate

        files = _check_file_references(root, value, name, legacy=False)
        formats = {ref["path"]: ref["format"] for ref in value["evidence"]}
        if len(formats) != len(value["evidence"]):
            raise RevisionError("invalid", "Duplicate evidence path", f"{name}#/evidence")
        actual = results_candidate.derive(root, files, formats)
        status = value["status"]
        if isinstance(status, dict) and canonical(status.get("warnings")) != canonical(actual["status"]["warnings"]):
            raise RevisionError("invalid", "The manifest warnings differ from the verified checks",
                                results_candidate.CHECKS + "#/warnings")
    elif kind == "legacy_run":
        from asrp_core import legacy_results

        files = _check_file_references(root, value, name)
        actual = legacy_results.read_run_folder(root, allow_binding=marked, sealed_files=files).manifest
    else:
        raise RevisionError("unsupported_format", "Unknown results subject", f"{name}#/subject/kind", actual=kind)
    for key, expected in actual.items():
        if canonical(value[key]) != canonical(expected):
            raise RevisionError("invalid", "The results field differs from the verified run", f"{name}#/{key}")
    return read


def _check_file_references(root: Path, manifest: dict, name: str, *, legacy=True) -> dict[str, bytes]:
    """Check each File against disk. Shared references reuse the bytes supplied to the run reader."""
    if legacy:
        from asrp_core.legacy_results import check_display_format, display_header_first

    by_path: dict[str, list[dict]] = {}
    for section, fields in (("evidence", ()), ("surfaces", ("rest",)), ("streams", ("header", "array"))):
        rows = manifest[section]
        if not isinstance(rows, list):
            raise RevisionError("invalid", "Expected an array", f"{name}#/{section}")
        for index, row in enumerate(rows):
            at = f"{name}#/{section}/{index}"
            if not isinstance(row, dict):
                raise RevisionError("invalid", "Expected an object", at)
            refs = [(row, at)] if not fields else [
                (row[field], f"{at}/{field}") for field in fields if row.get(field) is not None
            ]
            for ref, location in refs:
                path = _file_path(ref, location, name)
                by_path.setdefault(path, []).append(ref)
    files: dict[str, bytes] = {}
    for path in sorted(by_path, key=display_header_first if legacy else None):
        data = read_member(root, path)
        digest = sha256(data)
        for ref in by_path[path]:
            if ref["sha256"] != digest:
                raise RevisionError("digest_mismatch", "The file differs from its results reference",
                                    path, ref["sha256"], digest)
            if ref["bytes"] != len(data):
                raise RevisionError("invalid", "The file length differs from its results reference",
                                    path, ref["bytes"], len(data))
        if legacy:
            check_display_format(path, data)
        files[path] = data
    return files


def _file_path(ref, at: str, name: str) -> str:
    if (not isinstance(ref, dict) or set(ref) != {"path", "format", "bytes", "sha256"}
            or not isinstance(ref["format"], str) or type(ref["bytes"]) is not int or ref["bytes"] < 0
            or not isinstance(ref["sha256"], str) or not revision_store.HEX64.fullmatch(ref["sha256"])):
        raise RevisionError("invalid", "Expected File with path, format, bytes and SHA-256", at)
    path = check_member_name(ref["path"], at)
    if path.casefold() in {name.casefold(), RESULTS_NAME, REQUIRED_NAME}:
        raise RevisionError("invalid", "Results metadata is outside the evidence closure", at, actual=path)
    return path


def _read_run_folder(root: Path) -> ResultsRead:
    """A folder with run records: read by the legacy-run reader, never as a stand-alone package."""
    from asrp_core import legacy_results

    return legacy_results.read_run_folder(root)
