# syntax=docker/dockerfile:1
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# The libraries, in a step of their own that depends only on pyproject.toml, so changing the
# code never reinstalls them. An empty stand-in package lets pip read the project's list of
# libraries without the real code. pip keeps its downloads in a build cache outside the image,
# so when the list does change, only new or updated libraries are downloaded.
COPY pyproject.toml ./
RUN --mount=type=cache,target=/root/.cache/pip \
    mkdir -p src/receptionist \
    && touch src/receptionist/__init__.py \
    && pip install ".[voice]" \
    && rm -rf src

# The code itself: seconds to install, since every library is already in place.
COPY src ./src
RUN --mount=type=cache,target=/root/.cache/pip \
    pip install --no-deps --force-reinstall .

COPY alembic.ini ./
COPY migrations ./migrations

RUN useradd --create-home --uid 10001 app && mkdir /models && chown app /models
USER app

EXPOSE 8000
CMD ["uvicorn", "receptionist.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]
