FROM python:3.12-slim

RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    git \
    curl \
  && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY pyproject.toml README.md LICENSE /app/
COPY src/ /app/src/
COPY examples/ /app/examples/
COPY alembic/ /app/alembic/
COPY alembic.ini /app/

RUN pip install --no-cache-dir -e ".[live]"

RUN mkdir -p /runs_logs /runners_workspace

ENV PYTHONUNBUFFERED=1
