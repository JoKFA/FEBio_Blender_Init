"""What the command groups with a JSON error object share: output, the error exit, and the usage parser."""

import argparse
import sys

from asrp_core.revision_store import RevisionError, canonical


def write_json(stream, value) -> None:
    stream.buffer.write(canonical(value) + b"\n")
    stream.buffer.flush()


def _encodable(value):
    """The value itself when canonical JSON can hold it, else its ASCII repr (a NaN, a lone surrogate, an object)."""
    try:
        canonical(value)
    except (ValueError, TypeError, RecursionError):
        return ascii(value)
    return value


def error_exit(error: RevisionError) -> int:
    """Print the error object on stderr; 2 for a usage error, 1 for any other. No details value can make this
    raise: a value that canonical JSON cannot hold is printed as text."""
    details = {key: _encodable(value) for key, value in error.details.items()}
    write_json(sys.stderr, details)
    return 2 if details["code"] == "usage" else 1


class JsonArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise SystemExit(error_exit(RevisionError("usage", message)))
