"""A driven bone moving as a smooth curve between frames (T-33): solver.motion_between_frames "smooth" in the scene,
`smooth_samples` / `hermite_tangents` in the FEBio writer (asrp_core.backends.febio). The default stays the straight pieces."""

import math
from pathlib import Path

import numpy as np

from asrp_core.backends import febio as backend

REPO = Path(__file__).resolve().parents[1]
S1 = REPO / "tests" / "fixtures" / "s1"


# --- the curve against a function we know -----------------------------------------------------------------------


def sampled_sine(frames_per_period: int, n_per_frame: int, periods: int = 3):
    """x(t) = sin(2 pi t) sampled at `frames_per_period` frames per period, then the smooth curve through them. Returns
    the curve's points and the exact value and exact slope (per unit time) of the sine at each point."""
    frames = frames_per_period * periods + 1
    times = [f / frames_per_period for f in range(frames)]
    values = [math.sin(2 * math.pi * t) for t in times]
    pts = backend.smooth_samples(times, values, n_per_frame)
    t = np.array([p[0] for p in pts])
    return t, np.array([p[1] for p in pts]), np.sin(2 * np.pi * t), 2 * np.pi * np.cos(2 * np.pi * t)


def errors_of(frames_per_period: int, n: int = 8):
    t, v, exact, slope = sampled_sine(frames_per_period, n)
    # the curve's own velocity: the slope of the straight piece between two neighbouring samples, at its middle
    mid = (t[1:] + t[:-1]) / 2
    vel = np.diff(v) / np.diff(t)
    keep = (mid > 0.25) & (mid < 2.75)  # away from the two ends, where the curve has the one-sided slope
    exact_vel = 2 * np.pi * np.cos(2 * np.pi * mid)
    return float(np.abs(v - exact)[(t > 0.25) & (t < 2.75)].max()), float(np.abs(vel - exact_vel)[keep].max())


def test_the_curve_reaches_the_sine_and_its_velocity_as_the_frames_get_closer():
    # position and velocity of the smooth curve go to the analytic sine as the frame spacing shrinks (the plain
    # straight pieces have the right positions only at the frames and a velocity that is a step per frame)
    pos = [errors_of(f)[0] for f in (10, 20, 40)]
    vel = [errors_of(f)[1] for f in (10, 20, 40)]
    assert pos[0] > pos[1] > pos[2] and vel[0] > vel[1] > vel[2]
    assert pos[0] / pos[1] > 3.5 and pos[1] / pos[2] > 3.5  # at least about second order
    assert vel[0] / vel[1] > 3.0 and vel[1] / vel[2] > 3.0
    assert pos[2] < 1e-3 and vel[2] < 0.05  # (the sine's own top speed is 6.28)


def test_velocity_jump_at_a_frame_is_removed():
    # the straight pieces' velocity jumps at every frame by about (frame spacing) x (acceleration); the smooth curve's
    # velocity does not jump there
    f = 10
    times = [i / f for i in range(f * 3 + 1)]
    values = [math.sin(2 * math.pi * t) for t in times]
    lin_v = np.diff(values) / np.diff(times)
    lin_jump = np.abs(np.diff(lin_v))
    pts = backend.smooth_samples(times, values, 16)
    t = np.array([p[0] for p in pts])
    v = np.array([p[1] for p in pts])
    vel = np.diff(v) / np.diff(t)  # 16 pieces per frame: the frame i sits between piece 16 i - 1 and piece 16 i
    smooth_jump = np.abs(vel[16::16] - vel[15:-1:16])[2:-2]
    assert lin_jump[2:-2].max() > 0.5  # the straight pieces really jump (top speed 6.28, jump about 0.6 at 10 frames)
    assert smooth_jump.max() < lin_jump[2:-2].max() / 8


def test_the_curve_goes_through_every_frame_value_and_never_leaves_the_band_between_neighbours():
    times = [i / 30 for i in range(12)]
    # a held bone, a ramp up to a strict peak, a ramp down, a plateau, held again
    values = [0.0, 0.0, 0.0, 0.0, 0.5, 2.0, 3.0, 2.9, 1.0, 1.0, 0.0, 0.0]
    pts = backend.smooth_samples(times, values, 8)
    assert [p for i, p in enumerate(pts) if i % 8 == 0] == list(zip(times, values))  # bit for bit
    for i in range(len(values) - 1):
        lo, hi = sorted((values[i], values[i + 1]))
        inside = [p[1] for p in pts[8 * i:8 * i + 9]]
        assert min(inside) >= lo - 1e-12 and max(inside) <= hi + 1e-12, (i, inside)
    assert all(p[1] == 0.0 for p in pts[:8 * 3 + 1])  # held at rest stays exactly at rest: no ringing before it moves


def test_two_frames_is_a_straight_line_and_one_frame_is_a_point():
    assert backend.smooth_samples([0.0, 1.0], [0.0, 1.0], 4) == [(0.0, 0.0), (0.25, 0.25), (0.5, 0.5), (0.75, 0.75), (1.0, 1.0)]
    assert backend.hermite_tangents([3.0]) == [0.0]


# --- the scene option ----------------------------------------------------------------------------------------------
















