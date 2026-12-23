import json
import logging
import sys

import pytest

from receptionist.core.logging import (
    ConsoleFormatter,
    JsonFormatter,
    current_log_context,
    log_context,
)


def _record(msg: str = "hello", **extra: object) -> logging.LogRecord:
    record = logging.LogRecord("test.logger", logging.INFO, __file__, 1, msg, None, None)
    record.__dict__.update(extra)
    return record


def test_json_formatter_includes_context_and_extras() -> None:
    with log_context(request_id="req-1"):
        line = JsonFormatter().format(_record(duration_ms=12.5))

    payload = json.loads(line)
    assert payload["msg"] == "hello"
    assert payload["level"] == "INFO"
    assert payload["logger"] == "test.logger"
    assert payload["request_id"] == "req-1"
    assert payload["duration_ms"] == 12.5
    assert payload["ts"].endswith("+00:00")


def test_json_formatter_serialises_exceptions() -> None:
    try:
        raise ValueError("boom")
    except ValueError:
        record = logging.LogRecord("x", logging.ERROR, __file__, 1, "failed", None, sys.exc_info())

    payload = json.loads(JsonFormatter().format(record))

    assert "ValueError: boom" in payload["exc_info"]


def test_console_formatter_appends_fields() -> None:
    with log_context(request_id="req-2"):
        line = ConsoleFormatter().format(_record(status_code=200))

    assert line.endswith("test.logger: hello request_id=req-2 status_code=200")


def test_log_context_nests_and_restores() -> None:
    with log_context(request_id="outer"):
        with log_context(call_id="c1"):
            assert current_log_context() == {"request_id": "outer", "call_id": "c1"}
        assert current_log_context() == {"request_id": "outer"}
    assert current_log_context() == {}


@pytest.mark.parametrize("fields", [{"request_id": "a"}, {}])
def test_log_context_is_read_only(fields: dict[str, str]) -> None:
    with log_context(**fields), pytest.raises(TypeError):
        current_log_context()["tenant_id"] = "x"  # type: ignore[index]
