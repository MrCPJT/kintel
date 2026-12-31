import argparse
import logging
import re
import sqlite3
import sys
from collections.abc import Callable
from contextlib import closing
from pathlib import Path

from kintel import claims, collect, report
from kintel.client import sign_in
from kintel.store import close_window, connect, counted, data_folder, open_window, pending_window

SLUG = "the part of the competition's URL after /competitions/"


def cmd_collect(db: sqlite3.Connection, args: argparse.Namespace) -> None:
    collect.run(db, sign_in(), args.comp)
    window = open_window(db, args.comp)
    print(f"covers {window.since} to {window.until} UTC")
    print(f"{counted(len(claims.queue(db, args.comp, window)), 'message')} awaiting claim extraction")


def cmd_extract_queue(db: sqlite3.Connection, args: argparse.Namespace) -> None:
    messages = claims.queue(db, args.comp, pending_window(db, args.comp))
    for path in claims.write_batches(messages, data_folder() / "extract" / args.comp):
        print(path)


def cmd_claims_add(db: sqlite3.Connection, args: argparse.Namespace) -> None:
    n_messages, n_claims = claims.add(db, args.comp, args.path)
    args.path.unlink()
    args.path.with_name(args.path.name.replace(".result.json", ".json")).unlink(missing_ok=True)
    print(f"{counted(n_claims, 'claim')} from {counted(n_messages, 'message')} stored")


def cmd_report(db: sqlite3.Connection, args: argparse.Namespace) -> None:
    print(report.write(db, args.comp))


def cmd_caught_up(db: sqlite3.Connection, args: argparse.Namespace) -> None:
    print(f"caught up to {close_window(db, args.comp).until} UTC")


def slug(text: str) -> str:
    if not re.fullmatch(r"[\w-]+", text, re.ASCII):
        raise argparse.ArgumentTypeError(f"use {SLUG}")
    return text


def parser() -> argparse.ArgumentParser:
    top = argparse.ArgumentParser(prog="kintel", description="Catch up on a Kaggle competition you have joined.")
    commands = top.add_subparsers(dest="command", required=True)

    def command(name: str, run: Callable, text: str) -> argparse.ArgumentParser:
        sub = commands.add_parser(name, help=text, description=text)
        sub.set_defaults(run=run)
        sub.add_argument("comp", type=slug, metavar="slug", help=SLUG)
        return sub

    command("collect", cmd_collect, "read what is recent from Kaggle, and open a session")
    command("extract-queue", cmd_extract_queue, "write the session's unread messages to JSON files")
    add = command(
        "claims-add", cmd_claims_add, "store the claims in a JSON file if they all pass, and delete it with its batch"
    )
    add.add_argument("path", type=Path)
    command("report", cmd_report, "write the session's report")
    command("caught-up", cmd_caught_up, "mark the session as finished")
    return top


def main() -> None:
    args = parser().parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        with closing(connect()) as db:
            args.run(db, args)
    except (OSError, ValueError, sqlite3.Error) as err:
        sys.exit(f"kintel: {(str(err) or type(err).__name__).splitlines()[0]}")
