"""Commands for the person who runs the server.

    python -m app.manage create-user NAME --role admin
    python -m app.manage verify-audit [--checkpoint NUMBER:HASH]
"""
import argparse
import getpass
import sys

from app.db import audit_chain
from app.db.session import SessionLocal
from app.domain.enums import Role
from app.services import auth


def _read_password() -> str:
    if not sys.stdin.isatty():
        return sys.stdin.readline().rstrip("\r\n")
    password = getpass.getpass("Password: ")
    if getpass.getpass("Again: ") != password:
        raise auth.AuthError("The two passwords are different")
    return password


def create_user(args) -> int:
    with SessionLocal() as db:
        try:
            # "system": it was done on the server, not by a signed-in user.
            auth.create_user(db, username=args.name, role=Role(args.role), password=_read_password(), actor="system")
        except auth.AuthError as exc:
            print(exc, file=sys.stderr)
            return 1
        db.commit()
    print(f"Created {args.name} ({args.role}).")
    return 0


def verify_audit(args) -> int:
    with SessionLocal() as db:
        try:
            report = audit_chain.verify(db, checkpoint=args.checkpoint)
        except ValueError as exc:
            print(exc, file=sys.stderr)
            return 2
    if not report.intact:
        print(f"NOT INTACT. {report.problem}. {report.checked} entries before that are fine.", file=sys.stderr)
        return 1
    print(f"Intact: {report.checked} entries.")
    if report.checkpoint:
        print(f"Checkpoint (keep it outside this database): {report.checkpoint}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.manage")
    commands = parser.add_subparsers(required=True)
    create = commands.add_parser("create-user", help="add an account; the password is asked for, or read from stdin")
    create.add_argument("name")
    create.add_argument("--role", required=True, choices=[r.value for r in Role])
    create.set_defaults(run=create_user)
    verify = commands.add_parser("verify-audit", help="check that no audit entry was changed or removed")
    verify.add_argument("--checkpoint", help="what an earlier run printed")
    verify.set_defaults(run=verify_audit)
    args = parser.parse_args(argv)
    return args.run(args)


if __name__ == "__main__":
    sys.exit(main())
