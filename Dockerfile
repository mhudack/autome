# Stage 1: Build frontend
FROM node:20-slim AS frontend-builder
WORKDIR /app/frontend

ARG VITE_API_ORIGIN=""
ARG VITE_CONTACT_EMAIL=""
ARG VITE_POSTHOG_KEY=""

ENV VITE_API_ORIGIN=$VITE_API_ORIGIN
ENV VITE_CONTACT_EMAIL=$VITE_CONTACT_EMAIL
ENV VITE_POSTHOG_KEY=$VITE_POSTHOG_KEY

COPY frontend/package*.json ./
RUN npm ci
COPY frontend/ ./
# Demo landing-page figures are computed from synthetic fixtures at build time.
COPY backend/data/demo/ /app/backend/data/demo/
RUN npm run build

# Stage 2: Build Python virtualenv with hash-verified PDF parser dependencies
FROM python:3.12-slim AS python-builder
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1
WORKDIR /app

RUN python -m venv .venv
COPY requirements.txt requirements-hashed.txt constraints.txt ./
RUN .venv/bin/pip install --no-cache-dir --require-hashes --no-deps -r requirements-hashed.txt
RUN .venv/bin/pip install --no-cache-dir -r requirements.txt -c constraints.txt \
    && .venv/bin/pip check

# Stage 3: Runtime image
FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PATH="/app/.venv/bin:$PATH"
WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates \
    curl \
    default-jre-headless \
    tabix \
    samtools \
    bcftools \
    ffmpeg \
    postgresql \
    postgresql-contrib \
    tzdata \
    && rm -rf /var/lib/apt/lists/*

RUN useradd -m -u 1000 -s /bin/bash autome \
    && mkdir -p /data \
    && chown -R autome:autome /app /data

COPY --from=python-builder --chown=autome:autome /app/.venv /app/.venv
COPY --from=frontend-builder --chown=autome:autome /app/frontend/dist /app/frontend/dist

COPY --chown=autome:autome backend/ backend/
COPY --chown=autome:autome mcp_server/ mcp_server/
COPY --chown=autome:autome pipeline/ pipeline/
COPY --chown=autome:autome scripts/ scripts/
COPY --chown=autome:autome LICENSE NOTICE DATA_LICENSES.md ./

RUN chmod +x /app/scripts/start.sh

USER autome
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=45s --retries=3 \
    CMD curl -fsS http://127.0.0.1:8000/health || exit 1

CMD ["/app/scripts/start.sh"]
