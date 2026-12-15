# The scheduler and the dream worker. zenocode itself runs on the host.
FROM python:3.12-slim

# tzdata so TZ (your timezone) makes 0 3 * * * mean 3 AM where you are.
# No git or curl: the dream worker has no bash tool, only memory-file tools.
# The slim base already carries ca-certificates for HTTPS to the model API.
RUN apt-get update && apt-get install -y --no-install-recommends tzdata \
    && rm -rf /var/lib/apt/lists/*
COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv

RUN useradd --create-home --uid 1000 zeno \
    && mkdir -p /app \
    && chown zeno:zeno /app

USER zeno
WORKDIR /app

# Dependencies first, so editing source does not reinstall them.
COPY --chown=zeno:zeno pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --no-install-project

COPY --chown=zeno:zeno . .
RUN uv sync --frozen --no-dev

ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

CMD ["zeno-scheduler"]
