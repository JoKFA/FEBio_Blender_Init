"""The lip shape for one training step, without Maya (T-31; docs/04 section 12.4).

The lab's training environment, every step, (1) turns the jaw joint, (2) moves the 300 landmarks to
absolute world positions, (3) reads the lip mesh's world vertices, without advancing time. `final_shape`
is those three things as one stateless function: numpy only, no FEBio, no Blender, no files written,
no global state, the same inputs always give the same output.

The convention is the lab's, on the way in and on the way out: scene units, Y up, world coordinates.
The conversion to mm, Z up happens inside, once, through asrp_core.asset.coords.

    from asrp_core import final_shape

    model = ...                                                   # a LipModel; see "Where the model comes from"
    jaw = np.eye(3)
    for step in range(n_steps):
        jaw = relative_rotation(step) @ jaw      # the caller composes the per-step rotations; a turn about
                                                 # WORLD axes multiplies on the left (column vectors)
        positions = landmark_positions_after_step(step)           # (300, 3), absolute, oor_01..oor_300
        lips = final_shape.final_shape(model, jaw, positions)     # (10240, 3), the mesh's vertex order
        objective = ...

Where the model comes from. The v1 builders `rest_model(scene.json)` and `load(run_dir)` were retired with T-55
(ADR-61); the lab's entry `rest_model(static_path)` over `asrp query export` comes with T-52 (ADR-62). Until then a
LipModel is built from a build's skin binding, as `ziva_compare.training_shape` and `tests/lab_v2.py` do.

Two bases. The v1 `rest_model` took the rest (bind) lips from the scene's mesh (base "rest"). This is the
entry for the lab's existing training: the 145 training results the lab saved (`deltaB_temp.pkl`,
`s_next`) all sit on the rest shape, with no gravity settle, and this function reproduces them to
0.000007 mm (measured 2026-11-13, docs/13 E-13). `load` takes the shape after the gravity-only settle
from a completed run (base "settled"); it is for new experiments that ask for it, NOT for the lab's
existing training: with it the AA result crosses the lab's lip convergence threshold.

Measured on the Ziva machine (Q20, docs/13 E-11): Ziva does not re-solve within the same frame when
the jaw turns. So the base does not depend on the jaw rotation; the jaw input is validated and then
has no effect on the result. `jaw_changes_base` accepts only "no"; there is no re-solve mode.
"""

import json
from pathlib import Path

from asrp_core.landmark_geometry import (  # noqa: E402,F401  the geometry lives there
    JAW_CHANGES_BASE,
    ROTATION_TOLERANCE,
    FinalShapeError,
    LipModel,
    _check_rotation,
    final_shape,
)

SETTLED_FORMAT = "asrp-settled/1"
REPORT = "run_report.json"  # simulate.REPORT; not imported so this module stays light


class SettledBaseWarning(UserWarning):
    """`load` was used: its base is the settled shape, which is NOT the base of the lab's existing training."""


# --- loading ---------------------------------------------------------------------------------------


def _read_json(path: Path, what: str, hint: str) -> dict:
    if not path.is_file():
        raise FinalShapeError(f"{what} {path} does not exist; {hint}")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        raise FinalShapeError(f"{what} {path} is not valid JSON (line {e.lineno}: {e.msg}); {hint}") from None
    if not isinstance(data, dict):
        raise FinalShapeError(f"{what} {path} is not a JSON object; {hint}")
    return data

