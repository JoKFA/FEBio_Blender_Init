"""Session solver settings: the defaults, the `--settings` file, and the one function that resolves them.

Neither the build record nor the scene's `solver` table holds these settings (ADR-47 section 3; card T-47 change 7).
They are resolved once when a computation starts, by `session create` and by the candidate run, both through `resolve`:
the `--settings` file first, then the scene's `session_defaults`, then the default; the substeps have no default
(docs/architecture/store-and-results-interface.md section 2.4)."""

from asrp_core import revision_store as store
from asrp_core.revision_store import RevisionError

RHOI = 0.0
MAX_RETRIES = 8
OPT_ITER = 10
DTMIN_FRACTION = 1 / 256
ANALYSIS = "dynamic"
QN_METHOD = "BFGS"
SMOOTH_SAMPLES_PER_SUBSTEP = 4  # motion between frames "smooth": points of a curve per solver substep (T-33)
NEWMARK_RHOI = -2.0  # FEBio's rhoi value for its Newmark rule (beta 1/4, gamma 1/2), no numerical damping
MOTION_BETWEEN_FRAMES = ("linear", "smooth")  # absent means "linear" (T-33)

FILE_FORMAT = "asrp-session-settings/1"
FILE_NAME = "settings.json"  # the copy a session or a candidate run keeps, which the recorded sources point into
# The three that left the scene's `solver` table; a `--settings` file and `scene.json#/session_defaults` hold these keys.
MOVED = ("substeps_per_frame", "numerical_damping_rhoi", "motion_between_frames")

# key: the default, or None when it must be declared
_TABLE = {
    "analysis": ANALYSIS,
    "substeps_per_frame": None,
    "numerical_damping_rhoi": RHOI,
    "max_retries": MAX_RETRIES,
    "opt_iter": OPT_ITER,
    "dtmin_fraction": DTMIN_FRACTION,
    "qn_method": QN_METHOD,
}


def _number(value):
    return type(value) in (int, float) and abs(value) <= 1.7976931348623157e308


_FILE_CHECKS = {
    "substeps_per_frame": lambda v: type(v) is int and v > 0,
    "numerical_damping_rhoi": lambda v: _number(v) and (v == NEWMARK_RHOI or 0 <= v <= 1),
    "motion_between_frames": lambda v: v in MOTION_BETWEEN_FRAMES,
}


def read_file(path, *, interpolation):
    """A `--settings` file: (its bytes, the settings it declares). The bytes are kept as written; the file is strict
    JSON in any key order. `interpolation`: whether `motion_between_frames` may be given (a session takes it from each
    segment file, so there it is refused). Errors name the file as it was given, never an absolute path."""
    name = path.name
    try:
        raw = store.read_regular(path.parent, path)
    except RevisionError as exc:
        details = exc.details
        raise RevisionError(details["code"], details["message"], name, details["expected"], details["actual"]) from exc
    except OSError as exc:
        raise RevisionError("io", f"Cannot read the settings file: {exc.strerror or type(exc).__name__}", name) from exc
    return raw, parse(raw, name, interpolation=interpolation)


def parse(raw, name, *, interpolation):
    value = store.strict_json(raw, name)
    if not isinstance(value, dict):
        raise RevisionError("invalid", "A settings file is a JSON object", name)
    if value.get("format") != FILE_FORMAT:
        raise RevisionError("unsupported_format", "Unknown settings file format", name + "#/format", FILE_FORMAT,
                            value.get("format"))
    declared = {}
    for key, item in value.items():
        if key == "format":
            continue
        at = f"{name}#/{key}"
        if key not in MOVED:
            raise RevisionError("invalid", "Unknown setting", at)
        if key == "motion_between_frames" and not interpolation:
            raise RevisionError("invalid", "A session takes the interpolation from each segment file", at)
        if not _FILE_CHECKS[key](item):
            raise RevisionError("invalid", "Unsupported value", at, actual=item)
        declared[key] = item
    return declared


def _tables(manifest):
    """(solver, session_defaults) of a scene manifest. A revision that still keeps one of the three under `solver` was
    written before they left the scene and is refused (ADR-62: no compatibility path)."""
    solver = manifest.get("solver") if isinstance(manifest, dict) else None
    if not isinstance(solver, dict):
        raise RevisionError("invalid", "Expected the scene's solver table", "scene.json#/solver")
    for key in MOVED:
        if key in solver:
            raise RevisionError("invalid", "This session setting is no scene setting; the revision keeps it in the "
                                "old place", f"scene.json#/solver/{key}")
    defaults = manifest.get("session_defaults")
    if not isinstance(defaults, dict):
        raise RevisionError("invalid", "Expected the scene's session defaults", "scene.json#/session_defaults")
    return solver, defaults


def _scene_value(table, key, at):
    """(value, source) of a setting the scene declares, or None (a declared None counts as absent)."""
    from asrp_core import scene_v2 as v2  # scene_v2 imports this module's constants

    entry = table.get(key)
    value = entry.get("value") if isinstance(entry, dict) else None
    if value is None:
        return None
    pointer = f"{at}/{key}"
    # the scene's session defaults follow the settings file's rules (substeps of type int: 2.0 is refused, so the
    # solver is never given a float step count)
    v2.require(_FILE_CHECKS.get(key, v2.VALUE_CHECKS[key])(value), pointer, "Unsupported value", actual=value)
    return value, {"from": "scene", "pointer": pointer}


def resolve(manifest, declared, *, executable_name, executable_sha256, threads_requested, threads_effective, thread_env):
    """Resolve the session solver settings from what a `--settings` file declares (`declared`, {} without a file), the
    scene manifest and the facts of the run environment. Returns {values, sources, environment}."""
    solver, defaults = _tables(manifest)
    values, sources = {}, {}
    for key, default in _TABLE.items():
        # the scene's declaration is judged even where the settings file wins: an invalid one is refused (G-42)
        found = (_scene_value(defaults, key, "scene.json#/session_defaults") if key in MOVED else
                 _scene_value(solver, key, "scene.json#/solver") if key == "analysis" else None)
        if key in declared:
            found = declared[key], {"from": "settings", "pointer": f"{FILE_NAME}#/{key}"}
        if found is None:
            if default is None:
                raise RevisionError("invalid", f"Neither a settings file nor the scene's session defaults give {key}, "
                                    "which has no default", "--settings")
            found = default, {"from": "default"}
        values[key], sources[key] = found
    environment = dict(executable=dict(name=executable_name, sha256=executable_sha256),
                       threads_requested=threads_requested, threads_effective=threads_effective,
                       thread_env=dict(thread_env))
    return dict(values=values, sources=sources, environment=environment)


def segment_settings(manifest, declared):
    """Segment settings for a run that has no segment file (the candidate cold start): the motion between frames from
    the `--settings` file, else the scene's session defaults, else "linear". Sessions take it from the segment file."""
    _, defaults = _tables(manifest)
    key = "motion_between_frames"
    found = _scene_value(defaults, key, "scene.json#/session_defaults")  # judged even where the file wins (G-42)
    if key in declared:
        interpolation = declared[key]
    else:
        interpolation = MOTION_BETWEEN_FRAMES[0] if found is None else found[0]
    return dict(interpolation=interpolation, smooth_samples_per_substep=SMOOTH_SAMPLES_PER_SUBSTEP)
