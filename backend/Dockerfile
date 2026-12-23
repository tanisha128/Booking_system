# syntax=docker/dockerfile:1
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

COPY pyproject.toml ./
COPY src ./src
RUN pip install ".[voice]"

COPY alembic.ini ./
COPY migrations ./migrations

RUN useradd --create-home --uid 10001 app && mkdir /models && chown app /models
USER app

EXPOSE 8000
CMD ["uvicorn", "receptionist.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]
