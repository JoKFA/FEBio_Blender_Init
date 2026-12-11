import argparse
import json
import math
import sys
from dataclasses import asdict

from asrp_core import __version__, febio
from asrp_core.doctor import run_checks


def thread_count(text: str) -> int:
    try:
        n = int(text)
    except ValueError:
        n = 0
    if n < 1:
        raise argparse.ArgumentTypeError(f"{text!r} is not a thread count; give a whole number, 1 or more")
    return n


def cmd_doctor(args: argparse.Namespace) -> int:
    checks = run_checks()
    if args.json:
        print(json.dumps([asdict(c) for c in checks], indent=2))
    else:
        for c in checks:
            print(f"[{c.status:5}] {c.name:12} {c.detail}")
    return 1 if any(c.status == "error" for c in checks) else 0


def print_check(report) -> None:
    for e in report.errors:
        print(f"ERROR  {e}")
    for w in report.warnings:
        print(f"WARNING  {w}")


def cmd_check(args: argparse.Namespace) -> int:
    from asrp_core import scene

    report = scene.check(args.scene, args.trajectory)
    s = report.scene
    if s is not None:
        k = s.units.physics_length_scale
        print(f"scene      {args.scene} ({scene.FORMAT_VERSION})")
        print(f"units      mm_per_scene_unit {s.units.mm_per_scene_unit.value} ({s.units.mm_per_scene_unit.source}), "
              f"physics_length_scale {k.value} ({k.source}{', default' if s.units.physics_length_scale_defaulted else ''}), "
              f"axes {s.units.axes_from_source}")
        print(f"objects    {len(s.soft_tissues)} soft tissue, {len(s.bones)} bones "
              f"({sum(b.motion == 'fixed' for b in s.bones)} fixed, {sum(b.motion == 'prescribed' for b in s.bones)} "
              f"prescribed), {len(s.drivers)} drivers, {len(s.attachments)} attachments, "
              f"{0 if s.landmarks is None else len(s.landmarks.names)} landmarks")
    if report.trajectory is not None:
        t = report.trajectory
        print(f"trajectory {args.trajectory}: {t.frames} frames at {t.fps} fps, drivers {', '.join(t.drivers)}")
    print_check(report)
    verdict = "PASSED" if report.ok else "FAILED"
    print(f"check {verdict}: {len(report.errors)} errors, {len(report.warnings)} warnings")
    return 0 if report.ok else 1


def cmd_import_asset(args: argparse.Namespace) -> int:
    from pathlib import Path

    from asrp_core.asset import lab

    tet = Path(args.tetmesh) if args.tetmesh else Path(args.export) / ".." / "tetmesh" / "lips.json"
    try:
        result = lab.import_asset(Path(args.export), Path(args.out), tet, args.mm_per_scene_unit,
                                  tissue_settings=args.tissue_settings, attachment_rule=args.attachments)
    except lab.AssetError as e:
        print(f"ERROR  {e}")
        print("import FAILED")
        return 1
    r = result.report
    u = r["units"]
    print(f"scene      {r['scene']}")
    print(f"units      {u['mm_per_scene_unit']} mm per scene unit ({u['mm_per_scene_unit_source']}: {u['note']}), "
          f"axes {u['axes']}, physics_length_scale {u['physics_length_scale']}")
    for m in r["meshes"]:
        size = " x ".join(f"{v:.1f}" for v in m["size_mm"])
        print(f"mesh       {m['name']:12} {m['vertices']:6d} vertices  {size} mm  ({m['role']})")
    for name, d in r["drivers"].items():
        if "pivot_mm" not in d:  # no hinge (the head, T-28)
            rest = ", at rest when a motion leaves it out" if d.get("absent_means_rest") else ""
            print(f"driver     {name}: no hinge{rest}, moves {', '.join(d['moves'])}")
            continue
        pivot = ", ".join(f"{v:.2f}" for v in d["pivot_mm"])
        axis = ", ".join(f"{v:.3f}" for v in d["axis"])
        print(f"driver     {name}: pivot ({pivot}) mm, axis ({axis}), moves {', '.join(d['moves'])}")
    print(f"landmarks  {r['landmarks']}")
    by_source = {}
    for p in r["parameters"]:
        by_source.setdefault(p["source"], []).append(p["where"])
    for source, where in sorted(by_source.items()):
        print(f"params     {source}: {', '.join(where)}")
    for m in r["missing"]:
        print(f"missing    {m}")
    print_check(result.check)
    print(f"report     {Path(args.out) / 'import_report.json'}")
    verdict = "PASSED" if result.check.ok else "FAILED"
    print(f"import {verdict}: scene check {len(result.check.errors)} errors, {len(result.check.warnings)} warnings")
    return 0 if result.check.ok else 1


def cmd_motion(args: argparse.Namespace) -> int:
    """convert-motion, list-motions and set-motion-title (2.1): one JSON object, or a JSON refusal."""
    from pathlib import Path

    from asrp_core import lab_motion, motions
    from asrp_core.cli_common import error_exit, write_json
    from asrp_core.revision_store import RevisionError

    try:
        if args.command == "convert-motion":
            done = lab_motion.convert(Path(args.motion), args.revision, Path(args.out), store_root=Path(args.store),
                                      transitions=args.transitions, starts_at_rest=args.starts_at_rest,
                                      expect_store_id=args.expect_store_id, driver=args.driver,
                                      hold_frames=args.hold_frames, title=args.title)
        elif args.command == "list-motions":
            done = motions.list_motions(args.directory)
        else:
            done = motions.set_title(args.segment, args.title)
    except RevisionError as exc:
        return error_exit(exc)
    except OSError as exc:
        return error_exit(RevisionError("io", str(exc), exc.filename))
    except (ValueError, ArithmeticError, TypeError, LookupError) as exc:  # never a traceback
        return error_exit(RevisionError("invalid", str(exc)))
    write_json(sys.stdout, done)
    return 0


def cmd_compare(args: argparse.Namespace) -> int:
    """One surface of a results manifest against a Ziva export (2.7): one JSON object, or a JSON refusal."""
    from pathlib import Path

    from asrp_core import compare, ziva_compare
    from asrp_core.cli_common import error_exit, write_json
    from asrp_core.revision_store import RevisionError

    try:
        report = ziva_compare.compare_results(Path(args.results), Path(args.ziva), Path(args.out), args.object,
                                              args.surface, physics=args.ziva_physics, final=args.ziva_final,
                                              driver=args.ziva_driver, target=args.target)
    except RevisionError as exc:
        return error_exit(exc)
    except OSError as exc:
        return error_exit(RevisionError("io", str(exc), exc.filename))
    except (ziva_compare.CompareRunError, compare.CompareError, ValueError, ArithmeticError, LookupError) as exc:
        return error_exit(RevisionError("invalid", str(exc)))
    layers = {name: ({"max_mm": max(layer["max_mm"]), "mean_mm": max(layer["mean_mm"])} if "max_mm" in layer
                     else {"available": False, "reason": layer["reason"]}) for name, layer in report["layers"].items()}
    write_json(sys.stdout, dict(out=str(Path(args.out).resolve()), report=ziva_compare.REPORT,
                                pairing=report["pairing"], layers=layers))
    return 0


def cmd_build(args: argparse.Namespace) -> int:
    from asrp_core import build
    from asrp_core.cli_common import error_exit, write_json
    from asrp_core.revision_store import RevisionError

    try:
        result = build.create(args.store, args.revision, args.profile, args.out, args.expect_store_id)
    except RevisionError as exc:
        return error_exit(exc)
    except OSError as exc:
        return error_exit(RevisionError("io", exc.strerror, exc.filename))
    write_json(sys.stdout, result)
    return 0


def cmd_run(args: argparse.Namespace) -> int:
    if args.candidate_build:
        from asrp_core import candidate_run

        return candidate_run.command(args)

    from pathlib import Path

    from asrp_core import run
    from asrp_core.cli_common import error_exit
    from asrp_core.doctor import febio_exe
    from asrp_core.revision_store import HEX64, RevisionError

    def show(p: run.Progress) -> None:
        print(f"progress   frame {p.done} / {p.total if p.total is not None else '?'}", flush=True)

    def usage(message: str) -> int:
        if args.store is not None or args.expect_store_id is not None or args.job is not None:
            return error_exit(RevisionError("usage", message))
        print(f"ERROR  {message}")
        return 2

    if getattr(args, "settings", None) is not None:
        return usage("--settings needs --candidate-build")
    if not (args.store is not None or args.expect_store_id is not None or args.job is not None):
        # the plain form refuses exactly as it did before the store form existed
        if args.scene or args.trajectory:
            if args.feb or not (args.scene and args.trajectory):
                return usage("Give either <scene.json> <trajectory.json>, or --feb <existing .feb>.")
        elif not args.feb:
            return usage("Give <scene.json> <trajectory.json>, or --feb <existing .feb>.")
    if (args.feb is not None
            and any(value is not None for value in (args.scene, args.trajectory, args.store, args.expect_store_id,
                                                    args.job))):
        return usage("--feb is exclusive with scene, trajectory and store arguments")
    if args.job is not None and (args.store is None or args.expect_store_id is None):
        return usage("--job requires --store and --expect-store-id")
    if args.store is None and (args.expect_store_id is not None
                               or (args.scene and HEX64.fullmatch(args.scene))):
        return usage("A scene revision or --expect-store-id requires --store")
    if not math.isfinite(args.timeout):
        return usage("--timeout must be finite")
    if args.feb is None:
        if not (args.scene and args.trajectory):
            return usage("Give a scene and trajectory, or --feb <existing .feb>")
        return run_scene(args, show)

    try:
        prepared = run.standin(Path(args.feb))
        result = run.execute(prepared, Path(args.runs_dir), febio_exe(), args.name, show, None, args.timeout, args.threads,
                             **({"keep_xplt": True} if args.keep_xplt else {}))
    except (run.RunError, OSError, ValueError) as e:
        print(f"ERROR  {e}")
        return 1
    print(f"run folder {result.run_dir}")
    if result.status == "complete":
        print(f"run COMPLETE: {result.frames} frames")
        return 0
    if result.status == "cancelled":
        print(f"run CANCELLED after {result.frames} frames; FEBio stopped, no results written")
        return 2
    f = result.failure
    print(f"ERROR  {f'frame {f.frame}' if f.frame is not None else 'before the first frame'}: {f.message}")
    print("run FAILED: no results written")
    return 1


def surface_text(h: dict) -> str:
    return (f"{h['flipped_faces']} flipped faces of {h['faces']}, {h['edges_shorter_than_half']} edges < 0.5x, "
            f"{h['edges_longer_than_double']} edges > 2x, edge ratio {h['edge_ratio_min']:.3f}..{h['edge_ratio_max']:.3f}")


def run_scene(args: argparse.Namespace, show) -> int:
    from pathlib import Path

    from asrp_core import jobs, results, run, run_revision, scene, simulate
    from asrp_core.cli_common import error_exit
    from asrp_core.doctor import febio_exe
    from asrp_core.revision_store import RevisionError

    store = Path(args.store) if args.store is not None else None
    scene_path = Path(args.scene)
    motion = Path(args.trajectory)
    job = None

    def not_started(message: str) -> int:
        text = run.scrub_paths(message, scene_path.parent.resolve())
        print(f"ERROR  {' '.join(text.splitlines())}")
        print("run NOT STARTED")
        return 1

    def fail_job(error: RevisionError) -> int:
        if job is not None:
            try:
                job.fail(error)
            except RevisionError as exc:
                error = RevisionError(**(error.details | {"message": f"{error}. Job record update failed: {exc}"}))
        return error_exit(error)

    try:
        with run_revision.scene_source(
            args.scene, motion, store, args.expect_store_id
        ) as (scene_path, motion, revision_inputs, binding, store_root):
            if args.job is not None:
                job = jobs.record_job(store_root, Path(args.job), binding, motion, args.trajectory)
            archive = run_revision.RunArchive(binding, job)
            if job is not None:
                archive.barrier.reach("job_recorded", job.path)

            def on_start(directory: Path) -> None:
                archive.start(directory)
                print(f"run folder {directory}", flush=True)

            result = simulate.run_scene(scene_path, motion, Path(args.runs_dir), febio_exe(),
                                        args.name, show, None, args.timeout, args.threads, on_start,
                                        revision_inputs=revision_inputs,
                                        **({"keep_xplt": True} if args.keep_xplt else {}))
    except RevisionError as exc:
        if store is not None:
            return fail_job(exc)
        try:  # the old wording of a scene or trajectory that cannot be read, when the checker still names it
            errors = scene.check(Path(args.scene), Path(args.trajectory)).errors
        except (OSError, ValueError):
            errors = []
        if errors:
            return not_started("the scene or trajectory has errors (see `asrp check`): " + "; ".join(errors))
        at = exc.details["at"] or Path(args.scene).name
        return not_started(f"{at}: {exc}")
    except simulate.SceneRunError as exc:
        folder = motion.parent if exc.at else scene_path.parent
        message = run.scrub_paths(str(exc), folder.resolve())
        if store is not None:
            return fail_job(RevisionError("invalid", message, exc.at or args.scene))
        return not_started(message)
    except (run.RunError, OSError, ValueError, RuntimeError, ArithmeticError, TypeError,
            LookupError) as e:
        if store is not None:
            code = "missing" if isinstance(e, FileNotFoundError) else "io" if isinstance(e, OSError) else "invalid"
            return fail_job(RevisionError(code, str(e), getattr(e, "filename", None) or args.scene))
        return not_started(str(e))
    digest = None
    if result.status == "complete":
        try:
            digest = archive.publish(result.run_dir).sha256
        except RevisionError as exc:
            details = exc.details
            return fail_job(RevisionError(**(details | {"message": f"Results packaging failed: {exc}"})))
        except OSError as exc:
            message = run.scrub_paths(str(exc), result.run_dir)
            at = run.scrub_paths(exc.filename, result.run_dir) if exc.filename else results.RESULTS_NAME
            return fail_job(RevisionError("io", f"Results packaging failed: {message}", at))
        except (ValueError, RuntimeError, ArithmeticError, TypeError, LookupError) as exc:
            message = run.scrub_paths(str(exc), result.run_dir)
            return fail_job(RevisionError("invalid", f"Results packaging failed: {message}", results.RESULTS_NAME))
    r = result.report
    if job is not None:
        try:
            if result.status == "failed":
                job.fail()
            else:
                diagnostic = None if result.status == "complete" else r["checks"]["a"]["message"]
                job.finish(result.status, digest=digest, diagnostic=diagnostic)
        except RevisionError as exc:
            return error_exit(RevisionError(**(exc.details | {"message": f"Job record update failed: {exc}"})))
    g = r["generator"]
    print(f"run folder {result.run_dir}")
    print(f"generator  k {g['physics_length_scale_k']}, {g['febio_nodes']['tissue']} tet nodes, {g['tets']} tets, "
          f"{g['hard_nodes']} hard nodes, {g['springs']} springs, display max distance {g['display_max_distance_mm']:.3f} mm "
          f"(limit {g['max_distance_limit_mm']:.3f})")
    for grp in g["groups"]:
        extra = (f", {grp['spring_nodes']} spring nodes, {grp['level_count']} levels (max error {grp['max_level_error']:.2%}), shared {grp['nodes_shared_with_other_spring_groups']}"
                 if grp["kind"] == "spring" else "")
        print(f"group      {grp['name']} ({grp['kind']} -> {grp['to']}): {grp['display_vertices']} vertices, {grp['nodes']} nodes, "
              f"{grp['clipped_coordinates']} clipped, {grp['conflicts']} conflicts, max distance {grp['max_distance_mm']:.3f} mm{extra}")
    for w in r.get("warnings", []):
        print(f"WARNING  {w}")
    for name, s in r.get("spring_slip", {}).items():
        print(f"slip       {name}: max|u|/delta = {s['ratio']:.2e}{'  FLAG: above 0.1, raise delta' if s['flag'] else ''}")
    for key, c in r["checks"].items():
        verdict = {True: "PASS", False: "FAIL", None: "NOT RUN"}[c["passed"]]
        print(f"check {key}    [{verdict}] {c['name']}: {c['message']}")
    layer = r.get("landmark_layer")
    if layer and layer["applied"]:
        print(f"landmarks  applied: {layer['landmarks_moved']} moved, largest translation {layer['max_translation_mm']:.3g} mm, "
              f"final differs from physics by at most {layer['max_final_minus_physics_mm']:.3g} mm (frame {layer['frame']})")
    elif layer:
        print(f"landmarks  not applied: {layer['reason']}")
    back = r.get("return_to_settled")
    if back and back["frames"]:
        print(f"returns    drivers back at rest on frame(s) {', '.join(map(str, back['frames']))}: nodes are at most "
              f"{back['max_mm']:.2e} mm (mean {back['mean_mm']:.2e} mm) from the settled shape (reported only)")
    health = r.get("surface_health")
    for version in ("physics", "final"):
        h = (health or {}).get(version)
        if h:
            worst = h["worst"]
            more = f"; worst frame {worst['frame']}: {surface_text(worst)}" if worst["frame"] != r["frames"] - 1 else ""
            print(f"surface    {version}, last frame: {surface_text(h['last'])}{more} (reported only)")
    settled = r.get("settled_shape") or {}
    if "tissue_step_max_mm" in settled:
        before, now = settled["tissue_step_frames"]
        still = settled.get("tissue_settled")
        verdict = "" if still is None else (f"; settled (limit {settled['tissue_settled_limit_mm']:g} mm)" if still else
                                            f"; NOT SETTLED: above the {settled['tissue_settled_limit_mm']:g} mm limit, the "
                                            "settled shape is still moving (give the motion a longer settle)")
        print(f"settle     frame {now}: the tissue moved at most {settled['tissue_step_max_mm']:.2e} mm since frame {before}"
              f"{verdict} (reported only)")
    t = r["timing"]
    if t.get("febio_s_per_frame") is not None:
        print(f"timing     FEBio {t['febio_s']} s, {t['febio_s_per_frame']} s per frame; "
              f"generate {t['generate_s']} s, post {t['post_s']} s")
    print(f"report     {result.run_dir / simulate.REPORT}")
    if result.status == "complete":
        skipped = r.get("not_run", {})
        note = f" ({len(skipped)} not run: {'; '.join(f'{k}: {m}' for k, m in skipped.items())})" if skipped else ""
        print(f"run COMPLETE: {r['frames']} frames; plausibility {'PASSED' if result.passed else 'FAILED'}{note}")
        return 0 if result.passed else 1
    if result.status == "cancelled":
        print("run CANCELLED; FEBio stopped, no results written")
        return 2
    print(f"ERROR  {r['checks']['a']['message']}")
    print("run FAILED: no results written")
    return 1


def cmd_list_jobs(args: argparse.Namespace) -> int:
    from pathlib import Path

    from asrp_core.cli_common import error_exit, write_json
    from asrp_core.jobs import list_jobs
    from asrp_core.revision_store import RevisionError

    try:
        found = list_jobs(Path(args.store), args.expect_store_id, args.document, args.binding, args.owner_file)
    except RevisionError as exc:
        return error_exit(exc)
    write_json(sys.stdout, found)
    return 0


def main(argv: list[str] | None = None) -> int:
    from asrp_core.cli_common import JsonArgumentParser

    argv = sys.argv[1:] if argv is None else argv
    group = argv[:1]
    option_end = argv.index("--") if "--" in argv else len(argv)
    store_run = group == ["run"] and any(
        arg.split("=", 1)[0] in ("--store", "--expect-store-id", "--job", "--candidate-build") for arg in argv[1:option_end]
    )
    parser_class = (JsonArgumentParser if group in (["scene"], ["results"], ["jobs"], ["import-bundle"], ["build"], ["session"],
                                                  ["convert-motion"], ["list-motions"], ["set-motion-title"], ["compare"]) or store_run
                    else argparse.ArgumentParser)
    parser = parser_class(prog="asrp")
    parser.add_argument("--version", action="version", version=f"asrp {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    doctor = sub.add_parser("doctor", help="check that FEBio, Blender and Python are usable")
    doctor.add_argument("--json", action="store_true", help="machine-readable output")
    doctor.set_defaults(func=cmd_doctor)

    check = sub.add_parser("check", help="check a scene.json, and optionally a trajectory.json against it")
    check.add_argument("scene", help="path of scene.json")
    check.add_argument("trajectory", nargs="?", help="path of trajectory.json (optional)")
    check.set_defaults(func=cmd_check)

    imp = sub.add_parser("import-asset", help="turn a Maya export (data/lab_export) into a scene.json")
    imp.add_argument("export", help="the export folder from tools/maya_export.py")
    imp.add_argument("out", help="an empty or new folder for scene.json, meshes/ and the report")
    imp.add_argument("--mm-per-scene-unit", type=float, default=0.962,
                     help="geometry scale, mm per scene unit (default 0.962, the lab controller's conversion, ADR-31)")
    imp.add_argument("--tetmesh", help="the lip tet mesh (default: <export>/../tetmesh/lips.json)")
    imp.add_argument("--tissue-settings", choices=("ours", "lab"), default="lab",
                     help="lab (default): the Young's modulus (12 kPa), Poisson's ratio (0.4), density and substeps "
                          "measured in the lab's Ziva scene (docs/03 section 5). ours: our earlier material (15 kPa, "
                          "0.45). In both, the material model, damping, gravity and physical scale stay ours")
    imp.add_argument("--attachments", choices=("ours", "ziva-soft"), default="ours",
                     help="ours (default): upper lip hard, the others springs of 100 x E x h. ziva-soft: all four "
                          "groups springs of Ziva's 0.1 N/mm3 x the group's mean lip-surface area per vertex x k^2 "
                          "(docs/05 section 3); for tet meshes so coarse that the lips share tet nodes")
    imp.set_defaults(func=cmd_import_asset)

    conv = sub.add_parser("convert-motion", allow_abbrev=False,
                          help="turn a lab motion file that the lab's transition table says starts at rest into a "
                               "formal segment (asrp-segment/1)")
    conv.add_argument("motion", help="the lab's motion file, as fetched (read as data; nothing in it is run)")
    conv.add_argument("revision", help="the scene revision (SHA-256) whose drivers, bindings and units the segment uses")
    conv.add_argument("out", help="where to write the segment (never over an existing file)")
    conv.add_argument("--store", required=True, help="the scene store")
    conv.add_argument("--expect-store-id")
    conv.add_argument("--starts-at-rest", action="store_true",
                      help="confirms that this segment starts at the rest pose (the file does not say); refused without it")
    conv.add_argument("--transitions", metavar="TABLE",
                      help="the lab's transition table (deformation_paths, state_map); refused without it, never looked for")
    conv.add_argument("--driver", metavar="CHANNEL",
                      help="the hinge driver the jaw column turns; without it the scene's one hinge driver")
    conv.add_argument("--hold-frames", type=int, default=10, help="frames the last pose is held (default 10)")
    conv.add_argument("--title", help="one line, at most 34 characters")
    conv.set_defaults(func=cmd_motion)

    st = sub.add_parser("set-motion-title", allow_abbrev=False, help="put a title into a segment file")
    st.add_argument("segment", help="the user's segment file (a published state's evidence is refused)")
    st.add_argument("title", help="one line, at most 34 characters")
    st.set_defaults(func=cmd_motion)

    lm = sub.add_parser("list-motions", allow_abbrev=False, help="list the segment files of a folder")
    lm.add_argument("directory", help="a folder of asrp-segment/1 files")
    lm.set_defaults(func=cmd_motion)

    r = sub.add_parser("run", allow_abbrev=False,
                       help="run a scene with a motion (or a ready .feb) once, everything in a run folder")
    r.add_argument("scene", nargs="?", help="path of scene.json, or a published revision SHA-256 with --store")
    r.add_argument("trajectory", nargs="?", help="path of trajectory.json")
    r.add_argument("--feb", help="stand-in mode: run this existing .feb as is")
    r.add_argument("--store", metavar="S", help="scene store for a published revision")
    r.add_argument("--expect-store-id", metavar="U", help="require this scene store identity")
    r.add_argument("--job", metavar="REQUEST", help="record a cold-start job request JSON in the store")
    r.add_argument("--runs-dir", default="runs", help="where run folders go (default: runs; English-only path)")
    r.add_argument("--name", help="name for the run folder (default: the trajectory's or the .feb's name)")
    r.add_argument("--timeout", type=float, default=3600, help="stop FEBio after this many seconds")
    r.add_argument("--threads", type=thread_count, default=febio.DEFAULT_THREADS,
                   help=f"FEBio threads (default {febio.DEFAULT_THREADS}, never more than this machine's CPUs); "
                        "1 gives bit-identical results, more gives results within 1e-9 mm")
    r.add_argument("--candidate-build", action="store_true", help="cold start from a sealed build and trajectory")
    r.add_argument("--keep-xplt", action="store_true", help="retain the native FEBio plot from a successful run")
    r.add_argument("--settings", metavar="FILE", help="with --candidate-build: a session settings file (substeps, "
                                                      "rhoi, motion between frames); it comes before the scene's defaults")
    r.set_defaults(func=cmd_run)

    b = sub.add_parser("build", allow_abbrev=False, help="seal a v2 scene revision as a reusable solver build")
    b.add_argument("revision")
    b.add_argument("--store", required=True)
    b.add_argument("--profile", required=True)
    b.add_argument("--out", required=True)
    b.add_argument("--expect-store-id")
    b.set_defaults(func=cmd_build)

    jobs = sub.add_parser("jobs", help="find persisted jobs for a document and binding")
    mailbox = jobs.add_subparsers(dest="jobs_command", required=True)
    listing = mailbox.add_parser("list", allow_abbrev=False, help="list the jobs of one owner")
    listing.add_argument("--store", required=True, metavar="S")
    listing.add_argument("--expect-store-id", required=True, metavar="U")
    listing.add_argument("--document", required=True, metavar="UUID")
    listing.add_argument("--binding", required=True, metavar="UUID")
    listing.add_argument("--owner-file", required=True, metavar="PATH", help="resolved absolute path or - if unnamed")
    listing.set_defaults(func=cmd_list_jobs)

    cmp = sub.add_parser("compare", help="compare one surface of a results manifest with a Ziva export: report, "
                                         "heat maps, Ziva's surface as a playback package")
    cmp.add_argument("results", help="a results manifest (a session state's results.json) or its folder")
    cmp.add_argument("ziva", help="a Ziva export folder (the lab's data, outside the repository)")
    cmp.add_argument("--object", required=True, help="the object ID of the compared surface")
    cmp.add_argument("--surface", required=True, help="the surface ID; results are keyed by (object, surface)")
    cmp.add_argument("--ziva-physics", help="the Ziva stream paired with the physics layer")
    cmp.add_argument("--ziva-final", help="the Ziva stream paired with the final layer")
    cmp.add_argument("--ziva-driver", help="the Ziva joint whose motion must equal the scene's driver frame by frame")
    cmp.add_argument("--out", required=True,
                     help="where to write the report, the heat-map data and Ziva's playback package. It holds Ziva's "
                          "shapes, so it must be outside the repository, or under its git-ignored runs/")
    cmp.add_argument("--target", help="the lab's target-pose file (dataV22_phoneme_AA_for_d2.py), for the distance "
                                      "to the artist's target pose; without it that number is reported as not available")
    cmp.set_defaults(func=cmd_compare)

    # a scene or results call loads only its own group; every other call (and --help) lists both
    if group in ([], ["session"], ["-h"], ["--help"]):
        from asrp_core.sessions import add_commands

        add_commands(sub)
    if group not in (["session"], ["results"]):
        from asrp_core.scene_cli import add_scene_commands

        add_scene_commands(sub)
    if group not in (["session"], ["scene"]):
        from asrp_core.results_cli import add_results_commands

        add_results_commands(sub)
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
