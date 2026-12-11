"""`asrp results export-playback`: one stream of a verified results manifest as a PC2 cache with a receipt
(SPEC section 6, first part).

The manifest is the one `results.inspect` returns, for a results.json, a live session state or an exported one;
nothing here derives a manifest of its own. The receipt carries what that manifest says about the selection; the
source array and the rest surface are read once from the root, checked against their File entries, and the PC2 is
the float32 rounding of the array (a float32 source is copied value for value). Both files are built in memory,
written to a private sibling of the output folder, read back and checked, and installed by one exclusive rename:
at every moment the output folder is absent or complete, and an existing one is only ever reused when its bytes
are exactly the ones this request produces.
"""

from __future__ import annotations

import math
import os
import shutil
import stat
from contextlib import suppress
from io import BytesIO
from pathlib import Path
from uuid import uuid4

import numpy as np

from asrp_core import playback, results, revision_store, scene_view
from asrp_core.playback import PC2_HEAD, PC2_MAGIC
from asrp_core.revision_store import RevisionError, canonical, sha256, strict_json

RECEIPT_FORMAT = "asrp-playback/2"
RECEIPT_NAME = "playback.json"
CACHE_NAME = "playback.pc2"
LAYERS = ("physics", "final")
# evenly spaced seconds: each stays within this fraction of a frame of frame/fps
SECONDS_TOLERANCE = 1e-6


def finite_number(value) -> bool:
    """A JSON number that is a finite float; a huge integer that no float can hold is not one."""
    if not isinstance(value, int | float) or isinstance(value, bool):
        return False
    try:
        return math.isfinite(float(value))
    except OverflowError:
        return False


def read_npy(data: bytes, at: str, shape: tuple[int, int, int]) -> np.ndarray:
    """A .npy file strictly: the npy format only, no pickle, no trailing bytes, little-endian float64 of the given
    shape, finite."""
    stream = BytesIO(data)
    try:
        array = np.lib.format.read_array(stream, allow_pickle=False)
    except (ValueError, EOFError) as exc:
        raise RevisionError("invalid", f"Not a readable .npy array: {exc}", at) from exc
    if stream.read(1):
        raise RevisionError("invalid", "Bytes follow the array", at)
    if array.dtype != np.dtype("<f8"):
        raise RevisionError("invalid", "The array is not float64", at, "float64", str(array.dtype))
    if array.shape != shape:
        raise RevisionError("invalid", "The array's shape differs from the trajectory and the display mesh", at, list(shape),
                       list(array.shape))
    if not np.isfinite(array).all():
        raise RevisionError("invalid", "The array holds a NaN or infinite value", at)
    return array


def read_pc2(data: bytes, name: str) -> np.ndarray:
    """The one strict, read-only PC2 check: magic, version 1, positive counts, start 0, rate 1, exact length, finite
    values. Returns the float32 values (samples, points, 3)."""
    if len(data) < PC2_HEAD.size:
        raise RevisionError("invalid", "Shorter than a PC2 header", name, actual=len(data))
    magic, version, points, start, rate, samples = PC2_HEAD.unpack_from(data)
    if magic != PC2_MAGIC:
        raise RevisionError("invalid", "Not a PC2 file", name)
    if version != 1:
        raise RevisionError("invalid", "Unknown PC2 version", name, 1, version)
    if points <= 0 or samples <= 0:
        raise RevisionError("invalid", "A PC2 file holds at least one point and one sample", name,
                            actual={"points": points, "samples": samples})
    if not start == 0.0 or not rate == 1.0:
        # a NaN or infinite header value is reported as text: a JSON error object cannot hold it as a number
        found = {key: value if math.isfinite(value) else repr(value) for key, value in (("start", start), ("rate", rate))}
        raise RevisionError("invalid", "A cache starts at 0.0 with sample rate 1.0", name, {"start": 0.0, "rate": 1.0},
                            found)
    length = PC2_HEAD.size + 12 * points * samples
    if len(data) != length:
        raise RevisionError("invalid", "The length does not fit the header", name, length, len(data))
    values = np.frombuffer(data, dtype="<f4", offset=PC2_HEAD.size).reshape(samples, points, 3)
    if not np.isfinite(values).all():
        raise RevisionError("invalid", "The cache holds a NaN or infinite value", name)
    return values


def _invalid(message: str, at=None, expected=None, actual=None) -> RevisionError:
    return RevisionError("invalid", message, at, expected, actual)


def _select(manifest: dict, object_id: str, surface_id: str, layer: str) -> tuple[dict, dict]:
    """(surface, stream) of the request. The object, the surface and the layer are taken literally: no prefix, key
    or file name stands in for an id, and a missing layer is never answered with another one."""
    surface = next((s for s in manifest["surfaces"]
                    if s["object_id"] == object_id and s["surface_id"] == surface_id), None)
    if surface is None:
        known = sorted(s["surface_id"] for s in manifest["surfaces"] if s["object_id"] == object_id)
        raise RevisionError("selection_mismatch",
                            f"Surface {surface_id!r} is not a surface of object {object_id!r} in these results",
                            "surfaces", known, surface_id)
    stream = next((s for s in manifest["streams"] if (s["object_id"], s["surface_id"], s["layer"])
                   == (object_id, surface_id, layer)), None)
    if stream is None:
        raise RevisionError("selection_mismatch", f"These results have no {layer!r} stream for object {object_id!r}",
                            "streams", None, layer)
    if not stream["available"]:
        raise RevisionError("layer_unavailable",
                            f"The {layer!r} layer of object {object_id!r} is not available: {stream['reason']}",
                            "streams", None, stream["reason"])
    return surface, stream


def _timeline(manifest: dict) -> tuple[float, list[int], list[float]]:
    """fps, absolute frames and seconds, when one PC2 can carry them: contiguous frames and evenly spaced seconds.
    Nothing is filled in or shifted."""
    timeline = manifest["timeline"]
    fps, frames, seconds = timeline["fps"], timeline["absolute_frames"], timeline["seconds"]
    at = "timeline"
    if not finite_number(fps) or fps <= 0:
        raise _invalid("fps must be finite and above zero", f"{at}/fps", actual=fps)
    if not frames or len(frames) != len(seconds):
        raise _invalid("The timeline has no frames or its seconds do not match its frames", at)
    if any(frame != frames[0] + i for i, frame in enumerate(frames)):
        raise _invalid("The absolute frames are not consecutive, which one PC2 cannot carry", f"{at}/absolute_frames")
    if any(abs(second - (seconds[0] + i / fps)) > SECONDS_TOLERANCE / fps for i, second in enumerate(seconds)):
        raise _invalid("The seconds are not evenly spaced at 1/fps, which one PC2 cannot carry", f"{at}/seconds")
    return fps, frames, seconds


def _file(root: Path, ref: dict) -> bytes:
    """The bytes of a File entry, read once under the root and checked against its digest and length."""
    data = results.read_member(root, ref["path"])
    if sha256(data) != ref["sha256"]:
        raise RevisionError("digest_mismatch", "The file differs from the results manifest", ref["path"],
                            ref["sha256"], sha256(data))
    if len(data) != ref["bytes"]:
        raise _invalid("The file length differs from the results manifest", ref["path"], ref["bytes"], len(data))
    return data


def _rest(root: Path, surface: dict) -> tuple[list, list]:
    """The rest rows and polygons of the selected surface, from the file the manifest names, and equal to its
    reference fingerprint."""
    ref = surface["rest"]
    data = _file(root, ref)
    if ref["format"] == "obj":
        vertices, faces = scene_view.read_obj(data, ref["path"])
    elif ref["format"] == "asrp-rest-mesh/1":
        data = strict_json(data, ref["path"])
        vertices, faces = data["vertices_mm"], data["faces"]
    else:
        raise RevisionError("unsupported_format", "The rest surface is in a format this export does not read",
                            ref["path"], ["obj", "asrp-rest-mesh/1"], ref["format"])
    actual = scene_view.reference_sha256(vertices, faces)
    if actual != surface["reference_sha256"]:
        raise RevisionError("digest_mismatch", "The rest surface differs from its reference fingerprint", ref["path"],
                            surface["reference_sha256"], actual)
    return vertices, faces


def _pc2(root: Path, stream: dict, points: int, frames: int) -> bytes:
    """The PC2 file bytes of the source array: rounded to float32 from float64, or the package's own float32 file."""
    ref = stream["array"]
    if stream["first_row"] != 0:
        raise _invalid("The stream does not start at row 0 of its array, which this export does not read",
                       ref["path"], 0, stream["first_row"])
    data = _file(root, ref)
    shape = (frames, points, 3)
    if stream["shape"] != list(shape):
        raise _invalid("The stream's shape does not fit the timeline and the rest surface", ref["path"], list(shape),
                       stream["shape"])
    if stream["dtype"] == "float32":
        values = read_pc2(data, ref["path"])
        if values.shape != shape:
            raise _invalid("The cache does not fit the timeline and the rest surface", ref["path"], list(shape),
                           list(values.shape))
        return data
    if stream["dtype"] != "float64":
        raise _invalid("The stream is neither float32 nor float64", ref["path"], ["float32", "float64"], stream["dtype"])
    array = read_npy(data, ref["path"], shape)
    with np.errstate(over="ignore"):
        rounded = array.astype("<f4")
    if not np.isfinite(rounded).all():
        raise _invalid("A value is beyond the float32 range and would become infinite", ref["path"])
    return playback.pack_pc2(rounded)


def _lineage(root: Path, manifest: dict, digest: str, selection: tuple, surface: dict, stream: dict, fps: float,
             timeline: tuple, cache: bytes, points: int) -> tuple:
    """(frames, seconds, cache, lineage) of a live state joined with its parents, root first (2.6 --with-ancestors).
    Each state keeps only the frames it publishes, so a seam frame is the parent's, once. Every parent is read through
    `results.inspect` like the leaf; a parent that is gone is named, never skipped."""
    from asrp_core import session_results, session_store  # session_results imports this module

    if manifest["subject"]["kind"] != "session_state" or root.parent.name != "states":
        raise RevisionError("unsupported", "--with-ancestors joins a live session state with its parents",
                            "--with-ancestors", "session_state", manifest["subject"]["kind"])
    session = root.parent.parent

    def entry(state_id, sha, array_stream, frames):
        return dict(state_id=state_id, results_sha256=sha, source_array_sha256=array_stream["array"]["sha256"],
                    start_frame=frames[0], end_frame=frames[-1])

    chain = [(entry(root.name, digest, stream, timeline[0]), *timeline, cache)]
    identity = session_results.read_identity(root)
    seen, child = {root.name}, root.name
    while (parent := identity["parent_state_id"]) is not None:
        if not (isinstance(parent, str) and revision_store.HEX64.fullmatch(parent)):  # before it names a folder
            raise _invalid("A parent state id is not 64 hex digits", f"states/{child}/state.json#/identity/"
                           "parent_state_id", None, parent if isinstance(parent, str) else repr(parent))
        if parent in seen:
            raise _invalid("The states' parents form a cycle", f"states/{parent}")
        seen.add(parent)
        folder = session_store.state_folder(session, parent)
        if not os.path.lexists(folder / results.RESULTS_NAME):
            raise RevisionError("missing", f"Parent state {parent} is not in the session", f"states/{parent}")
        def named(call, *args):  # every ancestor error names the ancestor, not the leaf
            try:
                return call(*args)
            except RevisionError as exc:
                exc.details["at"] = f"states/{parent}/" + (exc.details.get("at") or "")
                raise

        read = named(results.inspect, folder / results.RESULTS_NAME)
        parent_surface, parent_stream = named(_select, read.manifest, *selection)
        parent_fps, frames, seconds = named(_timeline, read.manifest)
        if parent_surface["reference_sha256"] != surface["reference_sha256"] or abs(parent_fps - fps) > 1e-9:
            raise _invalid("A parent state's surface or frame rate differs from the child's", f"states/{parent}")
        chain.append((entry(parent, read.sha256, parent_stream, frames), frames, seconds,
                      named(_pc2, folder, parent_stream, points, len(frames))))
        parent_identity = session_results.read_identity(folder)
        if parent_identity["session_id"] != identity["session_id"]:
            raise _invalid("A parent state belongs to another session", f"states/{parent}")
        identity, child = parent_identity, parent
    chain.reverse()
    frames = [f for _, fr, _, _ in chain for f in fr]
    if any(frame != frames[0] + i for i, frame in enumerate(frames)):
        raise _invalid("The lineage's frames are not consecutive", "lineage")
    values = np.concatenate([np.frombuffer(data[playback.PC2_HEAD.size:], "<f4") for *_, data in chain])
    return (frames, [s for _, _, sec, _ in chain for s in sec],
            playback.pack_pc2(values.reshape(len(frames), points, 3)), [e for e, *_ in chain])


def _build(src: Path, object_id: str, surface_id: str, layer: str, expect_sha256: str | None,
           with_ancestors: bool = False) -> tuple[bytes, bytes]:
    """(receipt bytes, cache bytes) of the request, or the error that refuses it."""
    read = results.inspect(src)
    if expect_sha256 is not None and read.sha256 != expect_sha256:
        raise RevisionError("digest_mismatch", "The results manifest differs from the expected digest", str(src),
                            expect_sha256, read.sha256)
    manifest = read.manifest
    root = (src.parent if src.is_file() else src).resolve()
    surface, stream = _select(manifest, object_id, surface_id, layer)
    fps, frames, seconds = _timeline(manifest)
    vertices, faces = _rest(results.rest_root(root, surface), surface)
    cache = _pc2(root, stream, len(vertices), len(frames))
    shape, extra = stream["shape"], {}
    if with_ancestors:
        frames, seconds, cache, lineage = _lineage(root, manifest, read.sha256, (object_id, surface_id, layer), surface,
                                                   stream, fps, (frames, seconds), cache, len(vertices))
        shape, extra = [len(frames), len(vertices), 3], {"lineage": lineage}
    receipt = {
        "format": RECEIPT_FORMAT, "results_sha256": read.sha256, "subject_kind": manifest["subject"]["kind"],
        "subject_id": manifest["subject"]["id"], "store_id": manifest["scene"]["store_id"],
        "revision": manifest["scene"]["revision"], "object_id": object_id, "surface_id": surface_id, "layer": layer,
        "producer": stream["producer"], "order_scope": surface["order_scope"],
        "reference_sha256": surface["reference_sha256"], "vertices_mm": vertices, "faces": faces,
        "coordinates": manifest["coordinates"], "fps": fps, "absolute_frames": frames, "seconds": seconds,
        "source_array_sha256": stream["array"]["sha256"], "shape": shape,
        "cache": {"path": CACHE_NAME, "format": "pc2/1", "bytes": len(cache), "sha256": sha256(cache)}, **extra,
    }
    return canonical(receipt), cache


def _result(receipt: bytes) -> dict:
    parsed = strict_json(receipt, RECEIPT_NAME)
    return {"manifest": RECEIPT_NAME, "receipt_sha256": sha256(receipt), "results_sha256": parsed["results_sha256"]}


def _existing(out: Path, receipt: bytes, cache: bytes) -> dict:
    """The output folder is there: reuse it when it holds exactly this export, otherwise refuse and change nothing."""
    if os.path.islink(out) or os.path.isjunction(out) or not out.is_dir():
        raise RevisionError("conflict", "The output path exists and is not a real folder", out)
    names = sorted(entry.name for entry in out.iterdir())
    if names != sorted([RECEIPT_NAME, CACHE_NAME]):
        raise RevisionError("conflict", "The output folder exists and does not hold exactly one export", out,
                            sorted([RECEIPT_NAME, CACHE_NAME]), names)
    for name in (RECEIPT_NAME, CACHE_NAME):  # lstat: a link or reparse point is not a file of this export
        info = os.lstat(out / name)
        if not stat.S_ISREG(info.st_mode) or getattr(info, "st_reparse_tag", 0):
            raise RevisionError("conflict", "A name in the output folder is not a regular file", out / name)
    have_receipt = revision_store.read_regular(out, out / RECEIPT_NAME)
    have_cache = revision_store.read_regular(out, out / CACHE_NAME)
    if have_receipt == receipt and have_cache == cache:
        return _result(receipt)
    # A damaged folder disagrees with itself, and the error names the file whose bytes are not the expected ones.
    try:
        recorded = strict_json(have_receipt, out / RECEIPT_NAME)
        recorded_cache = recorded["cache"]["sha256"]
        readable = canonical(recorded) == have_receipt
    except (RevisionError, KeyError, TypeError):
        readable = False
    if not readable:
        raise RevisionError("digest_mismatch", "The receipt of the existing export is damaged", out / RECEIPT_NAME,
                            sha256(receipt), sha256(have_receipt))
    if recorded_cache != sha256(have_cache):
        raise RevisionError("digest_mismatch", "The cache of the existing export is not the one its receipt records",
                            out / CACHE_NAME, recorded_cache, sha256(have_cache))
    raise RevisionError("conflict", "The output folder holds an export of another request", out)


def export(src: Path, object_id: str, surface_id: str, layer: str, out: Path,
           expect_sha256: str | None = None, with_ancestors: bool = False) -> dict:
    """Export one stream; returns {manifest, receipt_sha256, results_sha256}. D is created by one rename, or an
    identical one is reused."""
    receipt, cache = _build(src, object_id, surface_id, layer, expect_sha256, with_ancestors)
    if os.path.lexists(out):
        return _existing(out, receipt, cache)
    revision_store.logical_path(out.name)  # D itself must be a plain name (no stream or device name)
    created = _make_parents(out.parent)
    try:
        stage = out.parent / f".partial-{uuid4().hex}"
        stage.mkdir()
        try:
            revision_store.write_new(stage / CACHE_NAME, cache)
            revision_store.write_new(stage / RECEIPT_NAME, receipt)
            if revision_store.install_new(stage, out):
                return _result(receipt)
        finally:
            with suppress(OSError):
                shutil.rmtree(stage)
        return _existing(out, receipt, cache)  # another request, or the same one, got there first
    except BaseException:
        for folder in reversed(created):  # a refusal leaves no folder this call made
            with suppress(OSError):
                folder.rmdir()
        raise


def _make_parents(parent: Path) -> list[Path]:
    """Create the missing folders above D, returning those this call made (outermost first)."""
    missing = []
    for folder in (parent, *parent.parents):
        if os.path.lexists(folder):
            break
        missing.append(folder)
    created = []
    try:
        for folder in reversed(missing):
            folder.mkdir()
            created.append(folder)
    except BaseException:
        for folder in reversed(created):
            with suppress(OSError):
                folder.rmdir()
        raise
    return created
