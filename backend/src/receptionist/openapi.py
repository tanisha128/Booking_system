"""Write the API's OpenAPI schema to a file, for the dashboard's generated types.

    python -m receptionist.openapi ../frontend/src/api/openapi.json
    python -m receptionist.openapi --check ../frontend/src/api/openapi.json

Builds the app without starting it, so no database or secrets are needed. The placeholder
settings below never reach a connection.
"""

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from pydantic import SecretStr

from receptionist.core.config import Settings
from receptionist.main import create_app

_PLACEHOLDER = SecretStr("placeholder-only-used-to-build-the-schema")


def schema() -> dict[str, Any]:
    settings = Settings(
        _env_file=None,  # only what is passed here, never the developer's .env
        postgres_user="schema",
        postgres_password=_PLACEHOLDER,
        app_db_user="schema",
        app_db_password=_PLACEHOLDER,
        redis_url=_PLACEHOLDER,
        jwt_secret=_PLACEHOLDER,
        log_json=False,
        log_level="WARNING",
    )
    return create_app(settings).openapi()


def render() -> str:
    return json.dumps(schema(), indent=2, ensure_ascii=False) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("path", type=Path)
    parser.add_argument(
        "--check", action="store_true", help="fail if the file is not up to date, change nothing"
    )
    args = parser.parse_args(argv)
    current = render()
    if args.check:
        if not args.path.exists() or args.path.read_text(encoding="utf-8") != current:
            sys.stderr.write(f"{args.path} is out of date. Run: python -m receptionist.openapi\n")
            return 1
        return 0
    args.path.write_text(current, encoding="utf-8", newline="\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
