"""Default solver settings and supported scene values for the new build path."""

RHOI = 0.0
MAX_RETRIES = 8
OPT_ITER = 10
DTMIN_FRACTION = 1 / 256
SMOOTH_SAMPLES_PER_SUBSTEP = 4  # solver.motion_between_frames "smooth": points of a curve per solver substep (T-33)
NEWMARK_RHOI = -2.0  # FEBio's rhoi value for its Newmark rule (beta 1/4, gamma 1/2), no numerical damping
MOTION_BETWEEN_FRAMES = ("linear", "smooth")  # solver.motion_between_frames; absent means "linear" (T-33)
