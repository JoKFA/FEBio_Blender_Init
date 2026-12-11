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
    if args.feb is None:
        return plain_run(args)

    from pathlib import Path

    from asrp_core import run
    from asrp_core.cli_common import error_exit
    from asrp_core.doctor import febio_exe
    from asrp_core.revision_store import RevisionError

    def show(p: run.Progress) -> None:
        print(f"progress   frame {p.done} / {p.total if p.total is not None else '?'}", flush=True)

    def usage(message: str, at: str) -> int:  # one JSON error on stderr, exit 2, as every other usage refusal
        return error_exit(RevisionError("usage", message, at))

    if any(value is not None for value in (args.revision, args.segment, args.store, args.profile,
                                           args.expect_store_id, args.settings)):
        return usage("--feb is exclusive with a revision, a segment and the store arguments", "--feb")
    if not (math.isfinite(args.timeout) and args.timeout > 0):
        return usage("--timeout must be a positive number of seconds", "--timeout")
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


SESSION_LEAF_TRIES = 16


def plain_run(args: argparse.Namespace) -> int:
    """`asrp run REVISION SEGMENT` (ADR-66 point 1): `session create` into a new short folder under --runs-dir,
    `session advance --parent root`, then `results export-state` into the session's export/. One JSON on stdout."""
    import os
    import secrets
    import shutil
    from pathlib import Path
    from types import SimpleNamespace

    from asrp_core import results, segment, session_results, sessions
    from asrp_core import scene_v2 as v2
    from asrp_core.backends import session_febio
    from asrp_core.cli_common import error_exit, write_json
    from asrp_core.revision_store import RevisionError

    def phase(text: str) -> None:
        print(f"progress   {text}", file=sys.stderr, flush=True)

    started = False  # whether the solver was reached; a refusal before it leaves no session behind

    def report(step: str, frame, end) -> None:  # the attempt's own phases (work/active.json), forwarded
        nonlocal started
        if step == "solving":
            started = True
            if frame is not None:
                phase(f"solving frame {frame} / {end}")
        elif step in ("checking", "publishing"):
            phase(step)

    given = (("REVISION", args.revision), ("SEGMENT", args.segment), ("--store", args.store), ("--profile", args.profile))
    if missing := [name for name, value in given if value is None]:
        return error_exit(RevisionError("usage", f"Plain run needs {', '.join(missing)}; or give --feb FILE to run a "
                                                 "ready FEBio input"))
    if args.name is not None:
        return error_exit(RevisionError("usage", "--name names a --feb run folder only"))
    done = made = None
    try:
        v2.require(math.isfinite(args.timeout) and args.timeout > 0, "--timeout", "Expected a positive number of seconds")
        runs = Path(args.runs_dir).resolve()
        v2.require(str(runs).isascii(), "--runs-dir", "FEBio needs an ASCII path: give a folder of English letters "
                                                      "and digits only")
        v2.require(not runs.is_relative_to(Path(args.store).resolve()), "--runs-dir",
                   "The runs folder must be outside the scene store")
        longest = len(str(runs / "s00000"))
        v2.require(longest <= sessions.MAX_OUT_PATH, "--runs-dir",
                   f"A session folder here takes {longest} characters, more than {sessions.MAX_OUT_PATH}; give a runs "
                   f"folder at most {sessions.MAX_OUT_PATH - longest + len(str(runs))} characters long", actual=longest)
        named = Path(args.segment)
        target = named.resolve()
        try:
            raw = results.read_member(target.parent, target.name)
        except RevisionError as exc:
            exc.details["at"] = named.name
            raise
        first = segment.outline(raw, named.name)["start_frame"]
        v2.require(first == 0, named.name + "#/start_frame",
                   "Plain run takes a root segment (start_frame 0); continue a state with `asrp session advance`")
        phase("creating the session")
        for _ in range(SESSION_LEAF_TRIES):
            session = runs / f"s{secrets.randbelow(16 ** 5):05x}"
            if os.path.lexists(session):
                continue
            try:
                sessions.create(SimpleNamespace(store=Path(args.store), revision=args.revision, profile=args.profile,
                                                out=session, expect_store_id=args.expect_store_id, threads=args.threads,
                                                comparison=False,
                                                settings=None if args.settings is None else Path(args.settings)))
                made = session
                break
            except RevisionError as exc:
                if exc.details["code"] != "conflict":
                    raise
        else:
            raise RevisionError("conflict", f"No free session folder after {SESSION_LEAF_TRIES} names", "--runs-dir")
        phase(f"solving the root segment in {session}")
        done = sessions.advance(SimpleNamespace(session=session, parent="root", segment=named, timeout=args.timeout,
                                                report=report))
        live = session / done["results"]
        phase("exporting the state")
        exported = session_results.export_state(live, session / "export", done["results_sha256"])
    except KeyboardInterrupt:
        if done is None:
            if made is not None and not started:  # nothing solved yet: leave nothing behind
                shutil.rmtree(made, ignore_errors=True)
            error_exit(RevisionError("cancelled", "Cancelled by the user"))
            return 2
        live = session / done["results"]  # published (ADR-66): name it and how to finish the export (2.10)
        error_exit(RevisionError("cancelled", f"Cancelled by the user after state {done['state_id']} was published "
                                              f"in session {session} at {live}. Export it with `asrp results "
                                              f"export-state {live} --out {session / 'export'}`",
                                 str(live), actual=done["state_id"]))
        return 2
    except Exception as exc:
        if isinstance(exc, RevisionError):
            details = exc.details
        elif isinstance(exc, OSError):
            details = RevisionError("io", str(exc), exc.filename).details
        elif isinstance(exc, (KeyError, TypeError, ValueError, OverflowError, ArithmeticError, LookupError)):
            details = RevisionError("invalid", str(exc)).details
        else:
            raise
        if done is None and made is not None and not started:  # refused before the solver: leave nothing behind
            shutil.rmtree(made, ignore_errors=True)
        if done is not None:  # published: say so, and how to export it again (2.10)
            details = details | {"message": f"State {done['state_id']} is published at {live}, but exporting it "
                                            f"failed: {details['message']}. Export it with `asrp results export-state "
                                            f"{live} --out {session / 'export'}`"}
        return error_exit(RevisionError(**details))
    receipt = dict(session=str(session), session_id=done["session_id"], state_id=done["state_id"], results=str(live),
                   results_sha256=done["results_sha256"], export=str(session / "export" / exported["manifest"]),
                   export_sha256=exported["results_sha256"], warnings=done["warnings"])
    if args.keep_xplt:  # the live state's native plot; the exported package never holds one
        receipt["xplt"] = str(live.parent / "cache" / session_febio.PLOT)
    write_json(sys.stdout, receipt)
    return 0


def main(argv: list[str] | None = None) -> int:
    from asrp_core.cli_common import JsonArgumentParser

    argv = sys.argv[1:] if argv is None else argv
    group = argv[:1]
    option_end = argv.index("--") if "--" in argv else len(argv)
    plain_run_call = group == ["run"] and not any(arg.split("=", 1)[0] == "--feb" for arg in argv[1:option_end])
    parser_class = (JsonArgumentParser if group in (["scene"], ["results"], ["import-bundle"], ["build"], ["session"],
                                                  ["convert-motion"], ["list-motions"], ["set-motion-title"], ["compare"]) or plain_run_call
                    else argparse.ArgumentParser)
    parser = parser_class(prog="asrp")
    parser.add_argument("--version", action="version", version=f"asrp {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    doctor = sub.add_parser("doctor", help="check that FEBio, Blender and Python are usable")
    doctor.add_argument("--json", action="store_true", help="machine-readable output")
    doctor.set_defaults(func=cmd_doctor)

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
                       help="run a root segment on a scene revision as a new session and export its state; or run a "
                            "ready .feb with --feb")
    r.add_argument("revision", nargs="?", help="the scene revision (SHA-256) in --store")
    r.add_argument("segment", nargs="?", help="a root segment (asrp-segment/1 starting at frame 0)")
    r.add_argument("--store", help="the scene store")
    r.add_argument("--profile", help="the build profile: a named profile or a profile file")
    r.add_argument("--expect-store-id", help="require this scene store identity")
    r.add_argument("--settings", metavar="FILE", help="a session settings file (asrp-session-settings/1)")
    r.add_argument("--feb", help="run this existing .feb as is (no session)")
    r.add_argument("--runs-dir", default="runs",
                   help="where the session folder goes (default: runs; outside the store, English-only path)")
    r.add_argument("--name", help="with --feb: name for the run folder (default: the .feb's name)")
    r.add_argument("--timeout", type=float, default=3600, help="stop FEBio after this many seconds")
    r.add_argument("--threads", type=thread_count, default=febio.DEFAULT_THREADS,
                   help=f"FEBio threads (default {febio.DEFAULT_THREADS}, never more than this machine's CPUs); "
                        "1 gives bit-identical results, more gives results within 1e-9 mm")
    r.add_argument("--keep-xplt", action="store_true",
                   help="name the native FEBio plot of the run (with --feb: keep it in the run folder)")
    r.set_defaults(func=cmd_run)
    b = sub.add_parser("build", allow_abbrev=False, help="seal a v2 scene revision as a reusable solver build")
    b.add_argument("revision")
    b.add_argument("--store", required=True)
    b.add_argument("--profile", required=True)
    b.add_argument("--out", required=True)
    b.add_argument("--expect-store-id")
    b.set_defaults(func=cmd_build)

    cmp = sub.add_parser("compare", allow_abbrev=False, help="compare one surface of a results manifest with a Ziva export: report, "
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
