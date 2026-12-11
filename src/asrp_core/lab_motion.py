"""The lab's motion files as formal segments: `asrp convert-motion` (ADR-66 point 2; store-and-results-interface.md 2.1,
3.1; docs/03 section 3).

A lab motion file (combined_checkpoints.pkl) holds offsets from the start of its segment, not the start itself. What
says where a segment starts is the lab's own transition table (the controller's deformation_path_db.json:
{"deformation_paths": {name: path string}, "state_map": {nick: pose}}), which the caller gives; the core never looks
for it. The motion's columns are matched to the scene by identity: each group of the file (lips, left eye, right eye,
forehead) by the landmark name prefix the lab gives it, then name by name in the order of the skin's `names`; the jaw
column goes to the one hinge driver named or found. Nothing is written when anything does not match.
"""

import hashlib
import io
import json
import math
import os
import pickle
import re
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np

from asrp_core import revision_store as store
from asrp_core import scene_v2 as v2
from asrp_core import segment, skinning
from asrp_core.asset import coords
from asrp_core.revision_store import RevisionError
from asrp_core.trajectory import hinge_transforms


class LabMotionError(ValueError):
    """The file cannot be read as lab data; the message says what is wrong and what to do."""


# --- the lab's motion files (T-34; docs/03 section 7) ----------------------------------------------------------
#
# A lab motion file (combined_checkpoints.pkl) is a list of steps. Each step is 3603 numbers: the translations of
# the 300 lip landmarks (900), the jaw joint's Euler angles in degrees (3), then 900 each for the left eye, the
# right eye and the forehead. The numbers are offsets from the START of that segment; the file does not hold the
# starting pose. Only a segment that starts at rest can therefore be turned into a trajectory on its own.

LAB_STEP_NUMBERS = 3603
LAB_LIP_LANDMARKS = 300
LAB_FIRST_MOTION_FRAME = 15  # frames 0-14 are the gravity-only settle; step i falls on frame 15 + i
LAB_HOLD_FRAMES = 10  # the last pose is held this long, as in the Ziva reference runs (frames 37-46 for 22 steps)
LAB_WORLD_AXIS = (1.0, 0.0, 0.0)  # the lab's interface turns the jaw about world X by the file's pitch
# A pickle can name any callable and Python would call it on load. Letting numpy's own names through is not enough
# either: with numpy.dtype and numpy's _reconstruct a file can build an array whose bytes numpy then treats as
# pointers to Python objects, and reading it crashes the process (found by an outside review, 2026-11-13). So
# NOTHING of numpy runs while the file is unpickled. The five names an array or a number in a pickle needs are
# answered by the small stand-ins below, which only record what the file says; the arrays are then built here, from
# the file's raw bytes, and only for plain number types.
_NUMBER_TYPES = frozenset({"f2", "f4", "f8", "i1", "i2", "i4", "i8", "u1", "u2", "u4", "u8", "b1"})
_BYTE_ORDERS = frozenset({"<", ">", "=", "|"})
_MAX_ARRAY_BYTES = 1 << 30


class _NotData(pickle.UnpicklingError):
    """The file holds something other than plain containers and arrays of numbers."""


class _DtypeNote:
    """What the file says where a numpy.dtype would be: a number type and a byte order, nothing else."""

    def __init__(self, code=None, *_):
        if not isinstance(code, str) or code not in _NUMBER_TYPES:
            raise _NotData(f"an array of type {code!r}; only plain number types are read")
        self.code, self.order = code, "="

    def __setstate__(self, state):
        # numpy's dtype state: (version, byte order, subarray, names, fields, item size, alignment, flags[, metadata])
        if (not isinstance(state, tuple) or len(state) < 8 or state[1] not in _BYTE_ORDERS
                or any(part is not None for part in state[2:5])):
            raise _NotData("an array type with fields, a subarray or an unknown byte order; only plain numbers are read")
        self.order = state[1]

    def numpy(self) -> np.dtype:
        return np.dtype(self.code).newbyteorder(self.order)


def _array_from(raw, dtype, shape, fortran=False) -> np.ndarray:
    """A numeric array from the file's own bytes; every size is checked before numpy touches them."""
    if not isinstance(dtype, _DtypeNote):
        raise _NotData("an array without a plain number type")
    if not isinstance(raw, (bytes, bytearray, memoryview, pickle.PickleBuffer)):
        raise _NotData(f"an array whose content is a {type(raw).__name__}, not bytes")
    if (not isinstance(shape, tuple) or len(shape) > 8
            or not all(isinstance(n, int) and not isinstance(n, bool) and n >= 0 for n in shape)):
        raise _NotData(f"an array of shape {shape!r}")
    raw, kind = bytes(raw), dtype.numpy()
    count = math.prod(shape)
    if len(raw) > _MAX_ARRAY_BYTES or count * kind.itemsize != len(raw):
        raise _NotData(f"an array that says shape {shape} of {kind} but holds {len(raw)} bytes")
    return np.frombuffer(raw, dtype=kind).reshape(shape, order="F" if fortran else "C").astype(kind.newbyteorder("="))


class _ArrayNote:
    """What the file says where a numpy.ndarray would be; `value` is the array once its state has been read."""

    value = None

    def __setstate__(self, state):
        # numpy's array state: (version, shape, dtype, is Fortran order, raw bytes)
        if not isinstance(state, tuple) or len(state) != 5:
            raise _NotData("an array in a form this reader does not know")
        _, shape, dtype, fortran, raw = state
        self.value = _array_from(raw, dtype, shape, bool(fortran))


def _note_reconstruct(cls=None, *_):  # stands in for numpy's _reconstruct(ndarray, (0,), b"b")
    if cls is not _ArrayNote:
        raise _NotData("a numpy object that is not a plain array")
    return _ArrayNote()


def _note_frombuffer(raw=None, dtype=None, shape=None, order="C", *_):  # numpy's _frombuffer (pickle protocol 5)
    note = _ArrayNote()
    note.value = _array_from(raw, dtype, tuple(shape) if isinstance(shape, (tuple, list)) else shape, order == "F")
    return note


def _note_scalar(dtype=None, raw=None, *_):  # numpy's scalar(dtype, bytes): one number
    return _array_from(raw, dtype, (1,))[0].item()


def _note_latin1(text=None, encoding="latin1", *_):  # _codecs.encode: how pickle protocol 2 writes an array's bytes
    if not isinstance(text, str) or encoding not in ("latin1", "latin-1"):
        raise _NotData("bytes written in a form this reader does not know")
    return text.encode("latin1")


def _note_empty_bytes(*args):  # bytes(): how pickle protocol 2 writes an empty array's bytes
    if args:
        raise _NotData("bytes written in a form this reader does not know")
    return b""


_PICKLE_STAND_INS = {
    ("_codecs", "encode"): _note_latin1,
    ("__builtin__", "bytes"): _note_empty_bytes,
    ("builtins", "bytes"): _note_empty_bytes,
    **{(m, "_reconstruct"): _note_reconstruct for m in ("numpy.core.multiarray", "numpy._core.multiarray")},
    **{(m, "scalar"): _note_scalar for m in ("numpy.core.multiarray", "numpy._core.multiarray")},
    **{(m, "_frombuffer"): _note_frombuffer for m in ("numpy.core.numeric", "numpy._core.numeric")},
    ("numpy", "ndarray"): _ArrayNote,
    ("numpy", "dtype"): _DtypeNote,
}


class _DataOnlyUnpickler(pickle.Unpickler):
    """Lists, tuples, dicts, numbers, strings and arrays of numbers; anything else in the file is refused. No
    name in the file is ever looked up in a module: the few numpy names get the stand-ins above."""

    def find_class(self, module, name):
        try:
            return _PICKLE_STAND_INS[(module, name)]
        except KeyError:
            raise _NotData(f"the file asks Python to load {module}.{name}") from None


def _plain(value, depth: int = 0):
    """The unpickled structure with every array note replaced by its array."""
    if depth > 16:
        raise _NotData("containers nested deeper than any lab file")
    if isinstance(value, _ArrayNote):
        if value.value is None:
            raise _NotData("an array without content")
        return value.value
    if isinstance(value, (_DtypeNote, type)) or callable(value):
        raise _NotData("a type or a function where data should be")
    if isinstance(value, (list, tuple)):
        return type(value)(_plain(v, depth + 1) for v in value)
    if isinstance(value, dict):
        return {_plain(k, depth + 1): _plain(v, depth + 1) for k, v in value.items()}
    if value is None or isinstance(value, (bool, int, float, complex, str, bytes)):
        return value
    raise _NotData(f"a {type(value).__name__} where data should be")


def read_lab_data(path, what: str = "lab data file"):
    """One of the lab's pickle files as plain Python data: lists, tuples, dicts, numbers, strings and numeric
    numpy arrays. The file is read as DATA: nothing it names is imported or called, numpy does not take part in
    unpickling it, and an array is built only from a plain number type and bytes of exactly the right length.
    Anything else in the file is refused with a LabMotionError. Use it only on files that come straight from the
    lab."""
    path = Path(path)
    if not path.is_file():
        raise LabMotionError(f"{path} does not exist; give the path of a {what}")
    return lab_data_from_bytes(path.read_bytes(), path, what)


def lab_data_from_bytes(data: bytes, path="the file", what: str = "lab data file"):
    """`read_lab_data` for bytes already in memory (for a caller that hashes the bytes it reads); `path` is only
    used in the error message."""
    try:
        return _plain(_DataOnlyUnpickler(io.BytesIO(data)).load())
    except _NotData as e:
        raise LabMotionError(
            f"{path} is not a plain {what} ({e}); only lists and numpy arrays of numbers are read. "
            "Nothing from the file was run. If the lab changed the file's format, the reader has to be extended "
            "on purpose (src/asrp_core/lab_motion.py)") from None
    except Exception as e:  # a damaged or truncated file: EOFError, ValueError, ... depending on where it breaks
        raise LabMotionError(f"{path} cannot be read as a {what} ({type(e).__name__}: {e}); "
                              "fetch the file again") from None


def starts_at_neutral(transition_name: str) -> bool:
    """A transition is named "<from> to <to>" (or "<from>_to_<to>"); it starts at the rest pose when <from> is neutral."""
    parts = re.split(r"\s+to\s+|_to_", transition_name, maxsplit=1, flags=re.IGNORECASE)
    if len(parts) != 2 or not parts[0].strip() or not parts[1].strip():
        return False  # not "<from> to <to>": not understood, so not neutral (fails closed)
    words = [w for w in re.split(r"[\s_]+", parts[0].lower()) if w]
    return "neutral" in words and not {"non", "not", "un"} & set(words)  # a whole word, and not negated


def read_lab_motion(path, raw: bytes | None = None) -> np.ndarray:
    """A lab motion file as a (steps, 3603) float64 array, read as data through `read_lab_data` (or from `raw`, the
    file's bytes already read and hashed). Once a motion is written as a segment nothing reads the pickle again."""
    path = Path(path)
    what = "lab motion file (combined_checkpoints.pkl)"
    data = read_lab_data(path, what) if raw is None else lab_data_from_bytes(raw, path, what)
    if not isinstance(data, (list, tuple)) or not data:
        raise LabMotionError(f"{path} holds a {type(data).__name__}, not a list of steps; a lab motion file is a "
                              "list with one vector per step")
    try:
        steps = np.stack([np.asarray(step, dtype=np.float64).ravel() for step in data])
    except (ValueError, TypeError):
        raise LabMotionError(f"{path}: the steps are not vectors of numbers of one length; a lab motion file has "
                              f"{LAB_STEP_NUMBERS} numbers per step") from None
    if steps.shape[1] != LAB_STEP_NUMBERS:
        raise LabMotionError(
            f"{path}: each step has {steps.shape[1]} numbers, a lab motion file has {LAB_STEP_NUMBERS} "
            "(300 lip landmarks x 3, 3 jaw angles, then 900 each for the two eyes and the forehead)")
    if not np.isfinite(steps).all():
        raise LabMotionError(f"{path} holds a number that is not finite; fetch the file again")
    return steps


# --- the conversion -----------------------------------------------------------------------------------------------

JAW_COLUMN = 3 * LAB_LIP_LANDMARKS  # the pitch; the next two angles must stay 0 (T-10)
GROUP_SIZE = 3 * LAB_LIP_LANDMARKS
GROUPS = (("oor", 0), ("ooc_l", 903), ("ooc_r", 1803), ("frontalis", 2703))  # landmark name prefix -> first column


def transitions_of(raw: bytes, table_path, motion_path) -> list[str]:
    """The names the lab's transition table gives the motion file, matched by its job and run folders (R-3: only the
    lab's own shape; our probe's wrapped copy is not read)."""
    table = store.strict_json(raw, str(table_path))
    paths = table.get("deformation_paths") if isinstance(table, dict) else None
    if (set(table) if isinstance(table, dict) else None) != {"deformation_paths", "state_map"} or not all(
            isinstance(part, dict) and all(isinstance(k, str) and isinstance(v, str) for k, v in part.items())
            for part in (paths, table.get("state_map"))):
        raise RevisionError("invalid", "Not the lab's transition table: expected deformation_paths and state_map, each "
                            "mapping names to strings", str(table_path))
    job_run = Path(motion_path).resolve().parts[-3:-1]
    names = []
    for name, text in paths.items():
        text = text.replace("\\", "/")
        parts = (text[:-1] if text.endswith("/") else text).split("/")  # one trailing slash, no other empty segment
        if len(parts) >= 2 and tuple(parts[-2:]) == tuple(job_run):
            names.append(name)
    if not names:
        raise RevisionError("invalid", f"The transition table does not list this motion file (job and run folder "
                            f"{'/'.join(job_run)}); where its segment starts is not known", str(table_path),
                            actual="/".join(job_run))
    return names


def _value(field):
    return field["value"] if isinstance(field, dict) else field


def _driver(manifest, name):
    """(channel, pivot) of the hinge driver the jaw column turns (R-4: no default name)."""
    rows = manifest["drivers"]
    hinges = [d for d in rows if d.get("hinge") is not None]
    if name is None:
        if len(hinges) != 1:
            raise RevisionError("usage", f"The scene has {len(hinges)} hinge drivers; give --driver CHANNEL", "--driver",
                                [d["channel"] for d in hinges])
        row = hinges[0]
    else:
        row = next((d for d in rows if d["channel"] == name), None)
        if row is None:
            raise RevisionError("invalid", f"The scene has no driver {name!r}", "--driver",
                                [d["channel"] for d in rows], name)
        if row.get("hinge") is None:
            raise RevisionError("invalid", f"Driver {name!r} is not a hinge; the lab's jaw column turns a hinge",
                                "--driver", [d["channel"] for d in hinges], name)
    axis = [float(a) for a in _value(row["hinge"]["axis"])]
    pivot = [float(p) for p in _value(row["hinge"]["pivot_mm"])]
    if len(axis) != 3 or len(pivot) != 3:
        raise RevisionError("invalid", f"Driver {row['channel']!r} needs a 3-vector axis and pivot_mm", "--driver",
                            [3, 3], [len(axis), len(pivot)])
    if max(abs(a - b) for a, b in zip(axis, LAB_WORLD_AXIS, strict=True)) > 1e-6:
        raise RevisionError("unsupported", f"Driver {row['channel']!r} turns about {axis}; the lab's jaw turns about "
                            "world X", "--driver", list(LAB_WORLD_AXIS), axis)
    return row["channel"], pivot


def _unit(manifest):
    coord = manifest["coordinates"]
    if coord.get("axes_from_source") != coords.AXES:
        raise RevisionError("invalid", "The scene does not record the lab's source axes; the motion's units cannot be "
                            "converted", "scene.json#/coordinates/axes_from_source", coords.AXES,
                            coord.get("axes_from_source"))
    mm = _value(coord["mm_per_scene_unit"])
    v2.require(v2.number(mm) and mm > 0, "scene.json#/coordinates/mm_per_scene_unit", "Unknown source unit")
    return dict(mm_per_scene_unit=float(mm), axes_from_source=coords.AXES)


def _bound_groups(root, manifest) -> dict:
    """{group prefix: the skin's names in column order} for every display binding of a lab group."""
    out = {}
    for i, binding in enumerate(manifest["display_bindings"]):
        at = f"scene.json#/display_bindings/{i}/blob"
        names = skinning.from_document(store.strict_json(store._read_blob(root, binding["blob"]), at), at).names
        prefixes = {next((p for p, _ in GROUPS if n.startswith(p + "_")), None) for n in names}
        if prefixes == {None}:
            continue  # not landmarks of the lab's file: this motion does not move them
        if len(prefixes) != 1 or None in prefixes or len(set(names)) != LAB_LIP_LANDMARKS or len(names) != LAB_LIP_LANDMARKS:
            raise RevisionError("invalid", "A binding's landmarks do not match one column group of the lab's file "
                                f"({LAB_LIP_LANDMARKS} names of one prefix)", at, actual=sorted(map(str, prefixes)))
        group = prefixes.pop()
        if group in out:
            raise RevisionError("invalid", f"Two bindings claim the lab's {group} columns", at, actual=group)
        out[group] = _by_number(names, group, at)
    return out


def _by_number(names, group, at) -> list:
    """The names in the order of the number each carries (`oor_7` is the 7th landmark of the lab's group), never in
    the binding's list order: the numbers must run without a gap or a repeat from 0 or from 1 (the lab's are 01..300)."""
    numbers = [n[len(group) + 1:] for n in names]
    bad = next((n for n, digits in zip(names, numbers, strict=True) if not (digits.isascii() and digits.isdigit())),
               None)
    if bad is not None:
        raise RevisionError("invalid", f"Landmark {bad!r} carries no number after {group}_: its column is not known",
                            at, actual=bad)
    order = sorted(zip((int(d) for d in numbers), names))
    first = order[0][0]
    wrong = next((name for k, (number, name) in enumerate(order) if number != first + k), None)
    if first not in (0, 1) or wrong is not None:
        raise RevisionError("invalid", f"The {group} landmarks are not numbered {first}..{first + len(order) - 1} "
                            "without a gap or a repeat: their columns are not known", at, actual=wrong or order[0][1])
    return [name for _, name in order]


def _steps(data: bytes, path) -> np.ndarray:
    try:
        return read_lab_motion(path, data)
    except LabMotionError as exc:
        raise RevisionError("invalid", str(exc), str(path)) from None


def segment_of(steps, *, fps, channel, pivot_mm, groups, unit, hold_frames=LAB_HOLD_FRAMES):
    """(segment document without title and source, bound columns, unused columns) of one lab segment that starts at rest:
    frames 0-14 still, step i on frame 15 + i, the last pose held `hold_frames` frames. The jaw turns `channel` about
    world X through `pivot_mm` by the file's pitch; each bound group's offsets become mm, Z up once, through coords."""
    jaw = steps[:, JAW_COLUMN:JAW_COLUMN + 3]
    if np.abs(jaw[:, 1:]).max() != 0.0:
        raise RevisionError("unsupported", "This lab motion turns the jaw about more than its pitch (the second or third "
                            "jaw angle is not 0); only the pitch about world X is converted (docs/09 T-10)",
                            "columns 901-902")
    hold = [steps[-1]] * hold_frames
    angles = [0.0] * LAB_FIRST_MOTION_FRAME + [math.radians(a) for a in [*jaw[:, 0], *[jaw[-1, 0]] * hold_frames]]
    landmarks, bound, unused = {}, [dict(channel=channel, columns=[JAW_COLUMN])], []
    rest = [[0.0, 0.0, 0.0]] * LAB_FIRST_MOTION_FRAME
    for group, first in GROUPS:
        block = np.stack([*steps, *hold])[:, first:first + GROUP_SIZE]
        if group not in groups:
            unused.append(dict(group=group, columns=[first, first + GROUP_SIZE - 1]))
            continue
        moved = [coords.to_mm_zup(row.reshape(LAB_LIP_LANDMARKS, 3), unit["mm_per_scene_unit"]) + 0.0 for row in block]
        for k, name in enumerate(groups[group]):
            landmarks[name] = rest + [m[k].tolist() for m in moved]
            bound.append(dict(channel=name, columns=[first + 3 * k, first + 3 * k + 1, first + 3 * k + 2]))
    moving = lambda cols: bool(np.abs(steps[:, cols[0]:cols[-1] + 1]).max() != 0.0)  # noqa: E731
    if not any(moving(b["columns"]) for b in bound) and any(moving(u["columns"]) for u in unused):
        groups_moved = [u["group"] for u in unused if moving(u["columns"])]
        raise RevisionError("invalid", f"The motion file is readable, but it moves only {', '.join(groups_moved)}, and "
                            "this scene has no landmark binding for them (the lab's eye and forehead skin weights are "
                            "not exported yet); convert it against a scene that binds them",
                            "scene.json#/display_bindings", actual=groups_moved)
    last = len(angles) - 1
    doc = dict(format=segment.FORMAT, fps=fps, start_frame=0, end_frame=last,
               initialization=dict(kind="gravity", settle_until_frame=LAB_FIRST_MOTION_FRAME - 1),
               drivers={channel: hinge_transforms(pivot_mm, LAB_WORLD_AXIS, angles)}, landmarks=landmarks)
    return doc, bound, unused


def _read(path, what):
    try:
        return Path(path).read_bytes()
    except FileNotFoundError:
        raise RevisionError("missing", f"The {what} does not exist", str(path)) from None
    except OSError as exc:
        raise RevisionError("invalid", f"The {what} cannot be read ({exc.strerror})", str(path)) from None


def convert(motion, revision, out, *, store_root, transitions, starts_at_rest, expect_store_id=None, driver=None,
            hold_frames=LAB_HOLD_FRAMES, title=None) -> dict:
    """Write the formal segment of one lab motion to `out` (never over an existing file); returns the receipt."""
    if not starts_at_rest:
        raise RevisionError("invalid", "Say that the segment starts at rest: --starts-at-rest (the file does not say "
                            "where it starts; a segment that starts elsewhere is docs/09 T-10)", "--starts-at-rest")
    if transitions is None:
        raise RevisionError("invalid", "Give the lab's transition table: --transitions TABLE; it says where the "
                            "segment starts and is never looked for", "--transitions")
    v2.require(hold_frames >= 0, "--hold-frames", "Hold frames are 0 or more", actual=hold_frames)
    v2.require(title is None or segment.valid_title(title), "--title", "A title is one line of at most 34 characters")
    out = Path(out).absolute()
    if os.path.lexists(out):
        raise RevisionError("conflict", "The output already exists", str(out))
    data = _read(motion, "motion file")  # a motion file that is not there is `missing`, before the table is asked
    table_raw = _read(transitions, "transition table")
    names = transitions_of(table_raw, transitions, motion)
    elsewhere = [n for n in names if not starts_at_neutral(n)]
    if elsewhere:
        raise RevisionError("invalid", f"The table says this segment starts elsewhere: {'; '.join(elsewhere)}",
                            str(transitions), "a start at neutral", elsewhere)
    root = Path(store_root)
    store_id = store.open_store(root, expect_store_id)
    v2.require(v2.digest(revision), "REVISION", "Expected a revision SHA-256")
    manifest = store.read_manifest(root, revision)
    if manifest.get("format_version") != v2.FORMAT:
        raise RevisionError("unsupported_format", "Expected a v2 scene", "scene.json#/format_version", v2.FORMAT,
                            manifest.get("format_version"))
    v2.validate(manifest, admit=False)
    channel, pivot = _driver(manifest, driver)
    unit = _unit(manifest)
    doc, bound, unused = segment_of(_steps(data, motion), fps=_value(manifest["solver"]["fps"]), channel=channel,
                                    pivot_mm=pivot, groups=_bound_groups(root, manifest), unit=unit,
                                    hold_frames=hold_frames)
    if title is not None:
        doc["title"] = title
    doc["source"] = dict(motion_sha256=hashlib.sha256(data).hexdigest(),
                         table_sha256=hashlib.sha256(table_raw).hexdigest(),
                         motion_hint="/".join(Path(motion).resolve().parts[-3:]), transitions=names, source_unit=unit,
                         bound_columns=bound, unused_columns=unused)
    raw = json.dumps(doc, ensure_ascii=False, allow_nan=False).encode("utf-8")
    segment.outline(raw, out.name)
    out.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".asrp-motion-", dir=out.parent) as temporary:
        staged = Path(temporary) / out.name
        store.write_new(staged, raw)
        if not store.install_new(staged, out):
            raise RevisionError("conflict", "The output already exists", str(out))
    return dict(segment=str(out), store_id=store_id, revision=revision, motion_sha256=doc["source"]["motion_sha256"],
                table_sha256=doc["source"]["table_sha256"], transitions=names, start_frame=0,
                end_frame=doc["end_frame"], drivers=[channel], landmarks=len(doc["landmarks"]),
                unused_columns=unused)
