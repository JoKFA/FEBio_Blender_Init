"""Command-line interface for results: `asrp results inspect`."""

import argparse
import sys
import time
from pathlib import Path

from asrp_core import results
from asrp_core.cli_common import error_exit, write_json
from asrp_core.revision_store import HEX64, RevisionError


def _sha256_text(text: str) -> str:
    if not HEX64.fullmatch(text):
        raise argparse.ArgumentTypeError("expected 64 lowercase hexadecimal characters")
    return text


def _inspect(args: argparse.Namespace) -> int:
    try:
        started = time.monotonic() if args.deep else None
        read = results.inspect(Path(args.target))
        if args.expect_sha256 is not None and read.sha256 != args.expect_sha256:
            raise RevisionError("digest_mismatch", "The results manifest differs from the expected digest",
                                args.target, args.expect_sha256, read.sha256)
        if args.deep:
            from asrp_core import session_audit

            session_audit.verify(Path(args.target), read.manifest, started=started)
    except RevisionError as exc:
        return error_exit(exc)
    except KeyboardInterrupt:
        error_exit(RevisionError("cancelled", "Cancelled by the user"))
        return 2
    except OSError as exc:
        return error_exit(RevisionError("io", str(exc), exc.filename))
    except (ValueError, RuntimeError, ArithmeticError, TypeError, LookupError) as exc:  # never a traceback
        return error_exit(RevisionError("invalid", str(exc)))
    write_json(sys.stdout, read.manifest)
    return 0


def _export_playback(args: argparse.Namespace) -> int:
    from asrp_core import export_playback

    try:
        done = export_playback.export(Path(args.target), args.object, args.surface, args.layer, Path(args.out),
                                      args.expect_sha256, args.with_ancestors)
    except RevisionError as exc:
        return error_exit(exc)
    except OSError as exc:
        return error_exit(RevisionError("io", str(exc), exc.filename))
    except (ValueError, RuntimeError, ArithmeticError, TypeError, LookupError) as exc:  # never a traceback
        return error_exit(RevisionError("invalid", str(exc)))
    write_json(sys.stdout, done)
    return 0


def _export_state(args: argparse.Namespace) -> int:
    from asrp_core import session_results

    try:
        done = session_results.export_state(Path(args.target), Path(args.out), args.expect_sha256)
    except RevisionError as exc:
        return error_exit(exc)
    except OSError as exc:
        return error_exit(RevisionError("io", str(exc), exc.filename))
    except (ValueError, RuntimeError, ArithmeticError, TypeError, LookupError) as exc:  # never a traceback
        return error_exit(RevisionError("invalid", str(exc)))
    write_json(sys.stdout, done)
    return 0


def add_results_commands(sub) -> None:
    parser = sub.add_parser("results", help="read results manifests")
    commands = parser.add_subparsers(dest="results_command", required=True)
    export = commands.add_parser("export-playback", allow_abbrev=False,
                                 help="export one stream of results as a PC2 cache with a receipt")
    export.add_argument("target", metavar="results.json-or-folder")
    export.add_argument("--object", required=True, metavar="O")
    export.add_argument("--surface", required=True, metavar="F")
    export.add_argument("--layer", required=True, choices=["physics", "final"])
    export.add_argument("--out", required=True, metavar="D")
    export.add_argument("--expect-sha256", type=_sha256_text, metavar="H")
    export.add_argument("--with-ancestors", action="store_true",
                        help="join a live session state's parents, root first, into one cache")
    export.set_defaults(func=_export_playback)
    carry = commands.add_parser("export-state", allow_abbrev=False,
                                help="copy one session state into a folder that reads without its session")
    carry.add_argument("target", metavar="results.json-or-folder")
    carry.add_argument("--out", required=True, metavar="D")
    carry.add_argument("--expect-sha256", type=_sha256_text, metavar="H")
    carry.set_defaults(func=_export_state)
    command = commands.add_parser("inspect", help="print the results manifest of a results.json or an old package",
                                  allow_abbrev=False)
    command.add_argument("target", metavar="results.json-or-folder")
    command.add_argument("--expect-sha256", type=_sha256_text, metavar="H")
    command.add_argument("--deep", action="store_true", help="recompute a live session state's results from evidence")
    command.set_defaults(func=_inspect)
