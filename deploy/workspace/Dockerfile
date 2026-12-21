FROM node:22-bookworm-slim AS web
WORKDIR /web
COPY mobile/package*.json ./
RUN npm ci
COPY mobile/index.html mobile/vite.config.js ./
COPY mobile/src src
RUN npm run build

FROM ghcr.io/astral-sh/uv:python3.12-bookworm-slim
WORKDIR /app
COPY backend/pyproject.toml backend/uv.lock backend/
RUN uv sync --project backend --frozen --no-dev --no-install-project --no-cache
COPY backend/app backend/app
COPY backend/scripts backend/scripts
COPY backend/run.py backend/
COPY local_studio local_studio
COPY --chmod=644 record_backup.py ./
COPY locales locales
COPY --from=web /web/dist ui
RUN useradd -u 10001 -d /state studio && mkdir -p /app/web && chown studio /app/web && mkdir -p /state/data /state/vault && chown -R studio /state
RUN chmod -R a+rX local_studio locales backend/app backend/scripts backend/run.py ui
USER studio
ENV HOME=/state MIROFISH_REMOTE=1 MIROFISH_DATA_ROOT=/state/data MIROFISH_VAULT_KEY_FILE=/state/vault/vault.key PYTHONPATH=/app
ENTRYPOINT ["/app/backend/.venv/bin/python","-m"]
CMD ["local_studio.workspace"]
