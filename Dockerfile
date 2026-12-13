# Bases pinned by digest (release spec 2026-11-05, section 6); a digest bump changes them here, tests/test_image_files.py checks their shape.
FROM node:26-alpine@sha256:6bd9ab43c0ec0190ca7b2d193906cb8b7edf6e7f4afa43ddeccd6452710bffb5 AS web
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN npm ci
COPY web/ ./
RUN npm run build

FROM python:3.13-slim@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7 AS base
RUN useradd -u 1000 -m steward
COPY --from=ghcr.io/astral-sh/uv:0.9@sha256:538e0b39736e7feae937a65983e49d2ab75e1559d35041f9878b7b7e51de91e4 /uv /usr/local/bin/uv
WORKDIR /app
COPY pyproject.toml uv.lock alembic.ini README.md ./
COPY src ./src
# No arm64 wheel of sqlcipher3-binary exists; on arm64 uv builds sqlcipher3 from its sdist, which carries the same
# SQLCipher, so this step adds the compiler first and removes it after, in the one layer. amd64 runs only the uv line.
RUN if [ "$(uname -m)" = aarch64 ]; then apt-get update && apt-get install -y --no-install-recommends gcc=4:14.2.0-1 libc6-dev=2.41-12+deb13u6 libssl-dev=3.5.10-1~deb13u1; fi \
 && uv sync --frozen --no-dev --no-cache \
 && if [ "$(uname -m)" = aarch64 ]; then strip --strip-debug .venv/lib/python3.12/site-packages/sqlcipher3/_sqlite3*.so && apt-get purge -y --auto-remove gcc libc6-dev libssl-dev && rm -rf /var/lib/apt/lists/*; fi \
 && .venv/bin/python -c "import sqlcipher3.dbapi2"
COPY --from=web /web/dist ./web/dist
ENV STEWARD_DATA_DIR=/data STEWARD_HOST=0.0.0.0 STEWARD_PORT=8420 PATH="/app/.venv/bin:$PATH"
RUN mkdir -p /data && chown steward:steward /data
USER steward
VOLUME ["/data"]
EXPOSE 8420
CMD ["steward", "serve"]
