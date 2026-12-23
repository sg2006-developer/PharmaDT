# syntax=docker/dockerfile:1
#
# PharmaDT API + dashboard. Two stages: the builder resolves every pinned
# wheel into a virtualenv; the runtime stage copies only that venv and the
# source, so no compiler, pip cache or build tooling ships in the image.

# ── Stage 1: dependencies ─────────────────────────────────────────────
FROM python:3.12-slim AS builder

ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1

RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"

COPY requirements.txt .
# The CPU index keeps torch at ~200 MB instead of ~2.5 GB of CUDA wheels; the
# simulation never touches a GPU.
RUN pip install -r requirements.txt \
        --extra-index-url https://download.pytorch.org/whl/cpu

# ── Stage 2: runtime ──────────────────────────────────────────────────
FROM python:3.12-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/opt/venv/bin:$PATH"

# libgomp: OpenMP runtime that the xgboost and torch wheels link against.
RUN apt-get update \
    && apt-get install -y --no-install-recommends libgomp1 \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --uid 1000 pharmadt

WORKDIR /app
COPY --from=builder /opt/venv /opt/venv

COPY pyproject.toml README.md alembic.ini ./
COPY alembic/ ./alembic/
COPY data/scenarios/ ./data/scenarios/
COPY data/orders.json ./data/orders.json
COPY experiments/ ./experiments/
COPY pharmadt/ ./pharmadt/
COPY docker/entrypoint.sh /usr/local/bin/entrypoint.sh

# Signing keys and the event log are written at runtime; data/keys is a volume
# in compose so private keys survive a container rebuild alongside the
# public keys stored in Postgres.
RUN mkdir -p data/keys data/processed data/raw \
    && chmod +x /usr/local/bin/entrypoint.sh \
    && chown -R pharmadt:pharmadt /app
USER pharmadt

EXPOSE 8000

HEALTHCHECK --interval=15s --timeout=5s --start-period=60s --retries=5 \
    CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=4).status == 200 else 1)"

ENTRYPOINT ["entrypoint.sh"]
CMD ["uvicorn", "pharmadt.api.main:app", "--host", "0.0.0.0", "--port", "8000"]
