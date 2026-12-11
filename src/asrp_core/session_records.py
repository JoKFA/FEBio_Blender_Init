"""Validate original FEBio text before making any array indexed by frame or node."""

import math
import re
from decimal import Decimal, InvalidOperation

import numpy as np

from asrp_core import checks, febio
from asrp_core.revision_store import RevisionError

NO_CONTACT = "No contact pairs found"


def solver_files(plan):
    files = {"model.feb": "febio/4.0", "model.log": "text", "positions.txt": "text"}
    if plan["kind"] == "comparison":
        files.update({"velocities.txt": "text", "stresses.txt": "text"})
    return files


def solve_log(path, code, end_frame, fps, archive):
    # `reasons`: the failures this reader recognises beyond FEBio's error box, each in plain words (G-43)
    converged, tokens, final_dump, normal, failed, reasons = [], [], False, False, False, []
    archive_steps = []
    if path.is_file():
        with path.open(encoding="ascii", errors="replace") as source:
            for line in source:
                match = re.match(r"^-+ converged at time\s*:\s*([^\s]+)", line)
                if match:
                    try:
                        time = float(match[1])
                    except ValueError:
                        time = math.nan
                    if math.isfinite(time):  # `nan` and `inf` are as unreadable as a non-number (G-50)
                        converged.append(time)
                        tokens.append(match[1])
                    else:
                        reasons.append(f"The log's converged time {match[1]!r} is not a finite number")
                    final_dump = False
                if f"Restart point created. Archive name is {archive}." in line:
                    archive_steps.append(len(converged))
                    final_dump = bool(converged)
                normal |= febio.NORMAL_TERMINATION in line
                failed |= febio.ERROR_TERMINATION in line
                if NO_CONTACT in line and NO_CONTACT not in reasons:
                    reasons.append(NO_CONTACT)
    planned = end_frame / fps
    if code or failed or reasons or not normal or not converged:
        # FEBio's own reason, read as the candidate run reads it (checks.solve_log), then every other one recognised
        failure = febio.read_failure(path)
        said = ([failure.message] if failure else []) + reasons
        message = "; ".join(said) or "FEBio did not finish normally or reported a solver error"
        raise RevisionError("solver_failed", message, path.name, actual=code)
    # FEBio prints these times with 6 significant digits, so healthy steps at a large absolute time print equal tokens
    # (measured: three steps at 10000 s all print `10000`): a tie is no fault, a time that goes back is (G-40)
    if any(b < a for a, b in zip(converged, converged[1:])):
        raise RevisionError("solver_failed", "The log's converged times go back", path.name)
    # the log prints times with 6 significant digits: the planned end as printed, within half a unit of its last digit
    if not _printed_as(tokens[-1], planned, 6) or not final_dump:
        raise RevisionError("solver_failed", "Expected final convergence at the planned time followed by a final dump",
                            path.name, planned, converged[-1])
    return converged, archive_steps


def _printed_as(token, expected, digits=9):
    """Whether a time token is the planned time as FEBio prints it: the planned time written with `digits`
    significant digits (9 in the records, 6 in the log), or within half a unit of that rendering's last digit."""
    wanted = Decimal(format(expected, f".{digits}g"))
    try:
        actual = Decimal(token)
    except InvalidOperation:
        return False
    if not actual.is_finite():
        return False
    unit = Decimal(1).scaleb(wanted.adjusted() - (digits - 1)) if wanted else Decimal(0)
    return abs(actual - wanted) * 2 <= unit


def _channel(path, frames, fps, ids, components, *, keep=False):
    name = path.stem
    expected_ids = set(ids)
    count = len(ids)
    values = np.empty((len(frames), count, components)) if keep else None
    steps, tokens = [], []
    previous = (frames.start - 1) / fps

    def reject(i, field, message):
        raise RevisionError("invalid", f"{name}: {message}", f"{path.name}#/records/{i}/{field}")

    i = 0
    try:
        with path.open(encoding="ascii") as source:
            for i, frame in enumerate(frames):
                step = checks.STEP.fullmatch(source.readline().strip())
                if step is None or int(step[1]) <= (steps[-1] if steps else 0):
                    reject(i, "rows", "Incomplete record or invalid step header")
                steps.append(int(step[1]))
                time = checks.TIME.fullmatch(source.readline().strip())
                expected = frame / fps
                actual = float(time[1]) if time else math.nan
                # %g suppresses trailing zeroes. '0.3' is valid for 9/30, but cannot also denote 10/30.
                if not math.isfinite(actual) or actual <= previous or (
                    format(expected, ".9g") == format((frame - 1) / fps, ".9g") or not _printed_as(time[1], expected)
                ):
                    reject(i, "time", f"Expected the absolute frame time {expected:.9g} as printed")
                previous = actual
                tokens.append(time[1])
                if not re.fullmatch(r"\*Data\s*=\s*" + re.escape(name), source.readline().strip()):
                    reject(i, "rows", "Missing data header")
                seen = {}
                for _ in range(count):
                    row = source.readline().strip().split(",")
                    if len(row) != 1 + components or not row[0].strip().isdigit():
                        reject(i, "rows", "Incomplete observation row")
                    identity = int(row[0])
                    numbers = tuple(map(float, row[1:]))
                    if identity <= 0 or identity in seen or not all(map(math.isfinite, numbers)):
                        reject(i, "rows", "Duplicate/invalid ID or non-finite observation")
                    seen[identity] = numbers
                if seen.keys() != expected_ids:
                    reject(i, "rows", "Observation IDs differ from the output plan")
                if keep:
                    values[i] = [seen[key] for key in ids]
            if any(line.strip() for line in source):
                reject(len(frames), "rows", "Extra record or trailing data")
    except (FileNotFoundError, UnicodeError, ValueError, OverflowError) as exc:
        reject(i, "rows", f"Unreadable record ({exc})")
    return values, dict(ids=ids, record_steps=steps, raw_times=tokens)


def observations(folder, plan, first, last, fps):
    frames = range(first + 1, last + 1)
    positions, pos = _channel(folder / "positions.txt", frames, fps, plan["positions"], 3, keep=True)
    facts = {"positions": pos}
    if plan["kind"] == "comparison":
        for key, file, ids, width in (("velocity", "velocities.txt", plan["velocities"], 3),
                                      ("stress", "stresses.txt", plan["stresses"], 6)):
            _, channel = _channel(folder / file, frames, fps, ids, width)
            for field, member in (("rows", "record_steps"), ("time", "raw_times")):
                if channel[member] != pos[member]:
                    i = next(i for i, (a, b) in enumerate(zip(channel[member], pos[member], strict=True)) if a != b)
                    raise RevisionError("invalid", f"{key} and position timelines differ",
                                        f"{file}#/records/{i}/{field}")
            facts[key] = channel
    return positions, facts
