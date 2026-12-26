"""The kintel command. `collect` calls Kaggle, and every other command runs offline."""

import argparse
import logging
import re
import sqlite3
import sys
from pathlib import Path

from kintel import claims, collect, report
from kintel.client import sign_in
from kintel.store import DATA, connect, counted, finish, open_window, pending_window

SLUG = "the part of the competition's URL after /competitions/"
COMMANDS = {
    "collect": "read what is recent from Kaggle, and open a session for the time since the last finished one",
    "extract-queue": "write the session's messages that no model has read to JSON files, and print their paths",
    "claims-add": "check the claims in a JSON file and store them",
    "report": "write the session's report",
    "caught-up": "mark the session as finished",
}


def _slug(text: str) -> str:
    if not re.fullmatch(r"[\w-]+", text, re.ASCII):
        raise argparse.ArgumentTypeError(f"use {SLUG}")
    return text


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="kintel", description="Catch up on a Kaggle competition you have joined.")
    sub = parser.add_subparsers(dest="command", required=True)
    for name, text in COMMANDS.items():
        command = sub.add_parser(name, help=text, description=text)
        command.add_argument("comp", type=_slug, help=f"competition slug, {SLUG}")
        if name == "claims-add":
            command.add_argument("path", type=Path, help="JSON file of message results")
    return parser


def main(argv: list[str] | None = None) -> None:
    """Run one command. An expected failure, such as a missing file or no network, ends in one line on stderr."""
    args = _parser().parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        _run(args)
    except (OSError, ValueError, sqlite3.Error) as exc:
        sys.exit(f"kintel: {(str(exc) or type(exc).__name__).splitlines()[0]}")


def _run(args: argparse.Namespace) -> None:
    con, comp = connect(), args.comp
    if args.command == "collect":
        collect.run(con, sign_in(), comp)
        window = open_window(con, comp)
        print(f"covers {window.since} to {window.until} UTC")
        print(f"{counted(claims.waiting(con, comp, window), 'message')} awaiting claim extraction")
    elif args.command == "extract-queue":
        for path in claims.write_batches(claims.queue(con, comp, pending_window(con, comp)), DATA / "extract" / comp):
            print(path)
    elif args.command == "claims-add":
        n_messages, n_claims = claims.add(con, comp, args.path)
        print(f"{counted(n_claims, 'claim')} from {counted(n_messages, 'message')} stored")
    elif args.command == "report":
        print(report.write(con, comp))
    else:
        print(f"caught up to {finish(con, comp)} UTC")
