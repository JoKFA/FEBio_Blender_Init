import json
import sys
from pathlib import Path

# Keep the package's report cache and check ordering visible to callers.
_package = sys.modules[__package__]


CHECK_KEYS = ("a", "b", "b2", "c", "d")


CHECK_LABELS = {"a": "Motion completed", "b": "Hard attachments", "b2": "Spring anchors",
                "c": "Gravity sag", "d": "Tet mesh valid"}


_REPORTS: dict = {}


def run_time_line(report) -> str:
    """How long the run took, as the run report measured it: generate_s + febio_s + post_s (the whole `asrp run`).
    Empty when the report does not carry the three numbers (an older report, or a FEBio run that gave no time)."""
    timing = report.get("timing") if isinstance(report, dict) else None
    if not isinstance(timing, dict):
        return ""
    parts = [timing.get(key) for key in ("generate_s", "febio_s", "post_s")]
    if not all(isinstance(p, (int, float)) and not isinstance(p, bool) and 0 <= p < float("inf") for p in parts):  # NaN fails too
        return ""
    return f"Run time: {sum(parts):.1f} s"


def read_report(run_dir) -> dict | None:
    """run_report.json of a run folder (re-read only when the file changed), or None."""
    path = Path(run_dir) / "run_report.json"
    try:
        stamp = path.stat().st_mtime
    except OSError:
        return None
    cached = _package._REPORTS.get(str(path))
    if cached and cached[0] == stamp:
        return cached[1]
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = None
    if not isinstance(data, dict):  # valid JSON of the wrong shape is as unreadable as broken JSON
        data = None
    _package._REPORTS[str(path)] = (stamp, data)
    return data


def check_rows(report) -> list[tuple[str, str, str, str]] | None:
    """(key, name, PASS | FAIL | NOT RUN, message) for the five checks, in the order a, b, b2, c, d.
    None if the report is not shaped like a run report (the panel then says the report is unreadable)."""
    if not isinstance(report, dict) or not isinstance(report.get("checks"), dict):
        return None
    checks = report["checks"]
    rows = []
    for key in (*_package.CHECK_KEYS, *[k for k in checks if k not in _package.CHECK_KEYS]):  # an unknown key is listed after the five
        c = checks.get(key)
        if c is None:
            rows.append((key, key, "NOT RUN", "The report has no entry for this check"))
            continue
        if not isinstance(c, dict) or c.get("passed") not in (True, False, None):
            if key not in _package.CHECK_KEYS:  # an extra entry this panel does not know and cannot read: leave it out
                continue
            return None
        verdict = {True: "PASS", False: "FAIL"}.get(c.get("passed"), "NOT RUN")
        rows.append((key, str(c.get("name") or key), verdict, str(c.get("message") or "")))
    return rows


def report_warnings(report) -> list[str]:
    """The run's warning lines (for example flipped faces of the display surface): reported, they are not checks. Each is cut
    after its first sentence; the full text is in run_report.json."""
    out = []
    for w in (report.get("warnings") if isinstance(report, dict) else None) or []:
        if isinstance(w, str) and w.strip():
            out.append(w.split(". ")[0].rstrip(".") + ".")
    return out


def check_label(key: str, name: str) -> str:
    """The row text of a check: "(b) Hard attachments". An unknown key shows the report's own name."""
    return f"({key}) {CHECK_LABELS.get(key, name)}"


def _count(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


SURFACE_KEYS = ("flipped_faces", "edges_shorter_than_half", "edges_longer_than_double")


def _surface_part(report, which=None):
    """(version, surface_health entry) of the version asked for; without one, the final version if the report has it,
    else physics. (None, None) when the report has no usable surface_health (an older run)."""
    health = report.get("surface_health") if isinstance(report, dict) else None
    if not isinstance(health, dict):
        return None, None
    for name in ((which,) if which else ("final", "physics")):
        part = health.get(name)
        last = part.get("last") if isinstance(part, dict) else None
        if isinstance(last, dict) and all(_count(last.get(k)) for k in SURFACE_KEYS):
            return name, part
    return None, None


def surface_line(report, which=None) -> str | None:
    """Reported only (not a check): the display surface at the last frame, of the version `which` (default: the final
    version if the report has one, else physics). None when the report has no usable surface_health (an older run)."""
    name, part = _surface_part(report, which)
    if part is None:
        return None
    last = part["last"]
    return (f"Surface ({name}): {last['flipped_faces']} flipped faces, {last['edges_shorter_than_half']} edges < 0.5x, "
            f"{last['edges_longer_than_double']} edges > 2x")


def worst_surface_line(report, which=None) -> str | None:
    """Reported only: the frame with the most flipped faces (which frame, how many), next to the last frame's line."""
    name, part = _surface_part(report, which)
    worst = part.get("worst") if part is not None else None
    if not (isinstance(worst, dict) and _count(worst.get("frame")) and all(_count(worst.get(k)) for k in SURFACE_KEYS)):
        return None
    return (f"Worst frame ({name}): frame {worst['frame']}, {worst['flipped_faces']} flipped faces, "
            f"{worst['edges_shorter_than_half']} edges < 0.5x, {worst['edges_longer_than_double']} edges > 2x")


ALL_PASS_NOTE = ("All five checks passed. That does not say the surface is fine: the surface lines below are only "
                 "reported, not checked.")


def all_passed(rows) -> bool:
    five = [r for r in rows if r[0] in _package.CHECK_KEYS]
    return len(five) == len(_package.CHECK_KEYS) and all(r[2] == "PASS" for r in five)


def settle_line(report) -> str | None:
    """Reported only: how far the tissue moved in the last frame of the settle. None for a report without it."""
    settled = report.get("settled_shape") if isinstance(report, dict) else None
    step = settled.get("tissue_step_max_mm") if isinstance(settled, dict) else None
    if not isinstance(step, (int, float)) or isinstance(step, bool):
        return None
    return f"Settle: tissue moved {_mm(step)} in the last settle frame"


def not_settled(report) -> bool:
    settled = report.get("settled_shape") if isinstance(report, dict) else None
    return isinstance(settled, dict) and settled.get("tissue_settled") is False


def _mm(value) -> str:
    return f"{value:.3g} mm" if isinstance(value, (int, float)) and not isinstance(value, bool) else "?"


def landmark_summary(report) -> str:
    layer = report.get("landmark_layer") if isinstance(report, dict) else None
    if not layer:
        return "Landmark layer: not recorded in the report"
    if not isinstance(layer, dict):
        return "Landmark layer: the report entry is unreadable"
    if layer.get("applied"):
        moved = layer.get("landmarks_moved")
        return (f"Landmark layer: applied ({moved if isinstance(moved, int) else '?'} landmarks moved, "
                f"largest translation {_mm(layer.get('max_translation_mm'))})")
    return f"Landmark layer: not applied. {layer.get('reason') or ''}".strip()
