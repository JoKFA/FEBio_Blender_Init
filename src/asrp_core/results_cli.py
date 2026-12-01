"""Command-line interface for results: `asrp results inspect`."""

import argparse
import sys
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
        read = results.inspect(Path(args.target))
        if args.expect_sha256 is not None and read.sha256 != args.expect_sha256:
            raise RevisionError("digest_mismatch", "The results manifest differs from the expected digest",
                                args.target, args.expect_sha256, read.sha256)
    except RevisionError as exc:
        return error_exit(exc)
    except OSError as exc:
        return error_exit(RevisionError("io", str(exc), exc.filename))
    except (ValueError, RuntimeError, ArithmeticError, TypeError, LookupError) as exc:  # never a traceback
        return error_exit(RevisionError("invalid", str(exc)))
    write_json(sys.stdout, read.manifest)
    return 0


def add_results_commands(sub) -> None:
    parser = sub.add_parser("results", help="read results manifests")
    commands = parser.add_subparsers(dest="results_command", required=True)
    command = commands.add_parser("inspect", help="print the results manifest of a results.json or an old package",
                                  allow_abbrev=False)
    command.add_argument("target", metavar="results.json-or-folder")
    command.add_argument("--expect-sha256", type=_sha256_text, metavar="H")
    command.set_defaults(func=_inspect)
