"""Session solver settings: the defaults, the supported scene values, and the one function that resolves them.

The build record does not hold these settings (ADR-47 section 3). They are resolved once when a computation starts:
the candidate run today, `session create` later, both through `resolve` (docs/architecture/store-and-results-interface.md
section 2.4)."""

RHOI = 0.0
MAX_RETRIES = 8
OPT_ITER = 10
DTMIN_FRACTION = 1 / 256
ANALYSIS = "dynamic"
QN_METHOD = "BFGS"
SMOOTH_SAMPLES_PER_SUBSTEP = 4  # solver.motion_between_frames "smooth": points of a curve per solver substep (T-33)
NEWMARK_RHOI = -2.0  # FEBio's rhoi value for its Newmark rule (beta 1/4, gamma 1/2), no numerical damping
MOTION_BETWEEN_FRAMES = ("linear", "smooth")  # solver.motion_between_frames; absent means "linear" (T-33)

# key: (scene field or None, code default or None when the scene must declare it)
_TABLE = {
    "analysis": ("analysis", ANALYSIS),
    "substeps_per_frame": ("substeps_per_frame", None),
    "numerical_damping_rhoi": ("numerical_damping_rhoi", RHOI),
    "max_retries": (None, MAX_RETRIES),
    "opt_iter": (None, OPT_ITER),
    "dtmin_fraction": (None, DTMIN_FRACTION),
    "qn_method": (None, QN_METHOD),
}


def _declared(solver, field):
    """The scene's value of `field`, or None when the scene does not declare it (a declared None counts as absent)."""
    entry = solver.get(field)
    return entry.get("value") if isinstance(entry, dict) else None


def _at(field):
    return f"scene.json#/solver/{field}"


def resolve(solver, *, executable_name, executable_sha256, threads_requested, threads_effective, thread_env):
    """Resolve the session solver settings from a scene's `solver` table and the facts of the run environment.

    Returns {values, sources, environment}. A value the scene declares wins, otherwise the code default; the substeps
    have no default. Raises RevisionError `invalid` naming the scene field when a value is missing or unsupported."""
    from asrp_core import scene_v2 as v2

    v2.require(isinstance(solver, dict), "scene.json#/solver", "Expected the scene's solver table")
    values, sources = {}, {}
    for key, (field, default) in _TABLE.items():
        value = None if field is None else _declared(solver, field)
        if value is None:
            v2.require(default is not None, _at(field), f"The scene does not declare solver.{field}, which has no default")
            values[key], sources[key] = default, {"from": "default"}
        else:
            v2.require(v2.VALUE_CHECKS[field](value), _at(field), f"Unsupported solver.{field}", actual=value)
            values[key], sources[key] = value, {"from": "scene", "pointer": _at(field)}
    environment = dict(executable=dict(name=executable_name, sha256=executable_sha256),
                       threads_requested=threads_requested, threads_effective=threads_effective,
                       thread_env=dict(thread_env))
    return dict(values=values, sources=sources, environment=environment)


def scene_segment_settings(solver):
    """Segment settings for a run that has no segment file (the candidate cold start): the scene's motion between
    frames, else "linear". Sessions take the interpolation from the segment file instead."""
    from asrp_core import scene_v2 as v2

    interpolation = _declared(solver, "motion_between_frames")
    if interpolation is None:
        interpolation = MOTION_BETWEEN_FRAMES[0]
    v2.require(interpolation in MOTION_BETWEEN_FRAMES, _at("motion_between_frames"),
               "Unsupported solver.motion_between_frames", actual=interpolation)
    return dict(interpolation=interpolation, smooth_samples_per_substep=SMOOTH_SAMPLES_PER_SUBSTEP)
