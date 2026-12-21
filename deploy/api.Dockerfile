# sheethappens backend image: API + worker share one base.
# ffmpeg for probe/normalise; uv for fast pinned installs.
# Multi-stage: node stage builds the web static so the API
# container serves the UI too — no separate web image/service.

FROM node:22-slim AS web-build

WORKDIR /build
COPY package.json package-lock.json ./
COPY apps/web/package.json apps/web/package.json
RUN npm ci
COPY apps/web/index.html apps/web/vite.config.ts apps/web/tsconfig.json apps/web/
COPY apps/web/src apps/web/src
COPY apps/web/public apps/web/public
RUN npm run build --workspace @sheethappens/web

FROM python:3.12-slim

RUN apt-get update -qq \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq ffmpeg curl \
    && rm -rf /var/lib/apt/lists/*

COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv

WORKDIR /app
COPY pyproject.toml uv.lock ./
COPY services/ services/
COPY engines/ engines/
COPY exporters/ exporters/
COPY contracts/ contracts/
COPY scripts/ scripts/
# built web static; SHEETRIGHT_WEB_DIST default (apps/web/dist) finds it here
COPY --from=web-build /build/apps/web/dist apps/web/dist

# install the project (runtime deps only)
RUN uv sync --frozen --no-dev --no-install-project

ENV PATH="/app/.venv/bin:$PATH"
ENV SHEETRIGHT_DATA_DIR=/app/data

# non-root; data dir writable
RUN useradd -m sheethappens && mkdir -p /app/data && chown -R sheethappens /app
USER sheethappens

EXPOSE 8000
CMD ["uvicorn", "services.api.app:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000"]
