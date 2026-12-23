"""Foreign keys are declared by table name, so every model must be loaded before use.

This runs in a fresh interpreter on purpose. Inside the test suite other modules
have already imported all the models, which hid this bug: the API and the CLI
crashed on their first write while every test passed.
"""

import subprocess
import sys

from receptionist.core.db import Base, import_all_models

_SNIPPET = """
from sqlalchemy.ext.asyncio import create_async_engine
from receptionist.core.db import Base, create_session_factory

create_session_factory(create_async_engine("postgresql+asyncpg://user:pw@localhost/db"))
print(len(Base.metadata.sorted_tables))
"""


def test_a_session_factory_loads_every_model() -> None:
    import_all_models()

    result = subprocess.run(  # noqa: S603  # fixed arguments
        [sys.executable, "-c", _SNIPPET], capture_output=True, text=True, check=False
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == str(len(Base.metadata.tables))
