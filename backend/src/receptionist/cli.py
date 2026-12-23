"""Operator commands. The API has no public sign-up, so tenants start here.

    python -m receptionist.cli create-tenant --name "Sunrise Clinic" \
        --timezone Asia/Kolkata --owner-email owner@sunrise.example
    python -m receptionist.cli create-user --tenant-id <uuid> --email a@b.example \
        --role manager
    python -m receptionist.cli reset-password --email a@b.example

The password is read from a prompt, or from stdin when piped. It is never a
command-line argument, which would leave it in shell history and process lists.
"""

import argparse
import asyncio
import getpass
import sys
import uuid
from collections.abc import Sequence

from pydantic import TypeAdapter, ValidationError

from receptionist.core.config import get_settings
from receptionist.core.db import create_engine, create_session_factory
from receptionist.core.errors import AppError
from receptionist.core.security import Role
from receptionist.modules.tenancy.schemas import TimeZoneName
from receptionist.modules.tenancy.service import (
    provision_tenant,
    provision_user,
    reset_password,
)

MIN_PASSWORD_LENGTH = 12


def _read_password() -> str:
    if sys.stdin.isatty():
        password = getpass.getpass("Password: ")
    else:
        password = sys.stdin.readline().rstrip("\r\n")
    if len(password) < MIN_PASSWORD_LENGTH:
        raise SystemExit(f"Password must be at least {MIN_PASSWORD_LENGTH} characters.")
    return password


def _timezone(value: str) -> str:
    try:
        return TypeAdapter(TimeZoneName).validate_python(value)
    except ValidationError as exc:
        raise argparse.ArgumentTypeError(f"unknown IANA time zone: {value}") from exc


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="receptionist", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)

    tenant = commands.add_parser("create-tenant", help="Create a tenant and its first owner.")
    tenant.add_argument("--name", required=True)
    tenant.add_argument("--timezone", required=True, type=_timezone)
    tenant.add_argument("--owner-email", required=True)

    user = commands.add_parser("create-user", help="Add a dashboard login to a tenant.")
    user.add_argument("--tenant-id", required=True, type=uuid.UUID)
    user.add_argument("--email", required=True)
    user.add_argument("--role", required=True, type=Role, choices=list(Role))
    user.add_argument("--staff-id", type=uuid.UUID, help="Required for --role staff.")

    reset = commands.add_parser("reset-password", help="Set a new password for a login.")
    reset.add_argument("--email", required=True)
    return parser


async def _run(args: argparse.Namespace, password: str) -> uuid.UUID:
    engine = create_engine(get_settings())
    sessions = create_session_factory(engine)
    try:
        if args.command == "create-tenant":
            return await provision_tenant(
                sessions,
                name=args.name,
                timezone=args.timezone,
                owner_email=args.owner_email,
                owner_password=password,
            )
        if args.command == "reset-password":
            return await reset_password(sessions, email=args.email, password=password)
        return await provision_user(
            sessions,
            tenant_id=args.tenant_id,
            email=args.email,
            password=password,
            role=args.role,
            staff_id=args.staff_id,
        )
    finally:
        await engine.dispose()


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if args.command == "create-user" and args.role is Role.STAFF and args.staff_id is None:
        raise SystemExit("--staff-id is required for --role staff.")
    try:
        created_id = asyncio.run(_run(args, _read_password()))
    except AppError as exc:
        raise SystemExit(exc.message) from exc
    sys.stdout.write(f"{created_id}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
