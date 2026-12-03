# The setup window's manager (simple install 3a), built from the repository's top folder. Its bases are Steward's own,
# pinned by the same digests, so a friend downloads those layers once; cosign and docker-compose are copied from their
# publishers' images by digest. tests/test_image_files.py checks all of this, and CI runs scripts/image_check.py manager
# inside the built image.
FROM node:26-alpine@sha256:6bd9ab43c0ec0190ca7b2d193906cb8b7edf6e7f4afa43ddeccd6452710bffb5 AS web
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN npm ci
COPY web/ ./
RUN npm run build:manager

FROM ghcr.io/sigstore/cosign/cosign:v3.1.4@sha256:0f06154836d2de34f887a5c273506d52ca43edaa1d9e53e6510fa78a48f69c2d AS cosign

# Sigstore's trust root, fetched at build time by cosign's TUF client, which checks it against the root cosign embeds.
# The manager then verifies with --offline and this file, so at run time cosign talks only to ghcr.io.
FROM cosign AS trust
ENV TUF_ROOT=/tmp/tuf
RUN ["/ko-app/cosign", "initialize"]

FROM docker/compose-bin:v2.40.3@sha256:e39da8206cc48c6e2c99ce371935eef9d7eff7db600a993fd357de8b75621edf AS compose

FROM python:3.12-slim@sha256:5e2bdb1b0d542d5039cffb8181c65930093949194a65c365dfb1b0fe13a4fa5b
COPY --from=ghcr.io/astral-sh/uv:0.9@sha256:538e0b39736e7feae937a65983e49d2ab75e1559d35041f9878b7b7e51de91e4 /uv /usr/local/bin/uv
WORKDIR /app
COPY pyproject.toml uv.lock README.md ./
# Only the manager's dependency group, and not Steward: steward_manager imports nothing of Steward's.
RUN uv sync --frozen --no-dev --only-group manager --no-install-project --no-cache
COPY src/steward_manager ./steward_manager
COPY deploy/compose.yml ./project/compose.yml
COPY deploy/tailscale/serve.json ./project/tailscale/serve.json
COPY --from=web /web/dist-manager ./web/dist-manager
COPY --from=cosign /ko-app/cosign /usr/local/bin/cosign
COPY --from=compose /docker-compose /usr/local/bin/docker-compose
COPY --from=trust /tmp/tuf/tuf-repo-cdn.sigstore.dev/targets/trusted_root.json /app/sigstore/trusted_root.json
# release.yml passes the release's own tag; a build without one (CI, a local build) refuses to download anything.
ARG STEWARD_RELEASE_TAG=
# Inside its own container the manager listens on every address only because the publish needs it; the pasted line
# publishes 127.0.0.1:8425 alone, and the code's own default is 127.0.0.1.
ENV STEWARD_RELEASE_TAG=$STEWARD_RELEASE_TAG STEWARD_MANAGER_LISTEN=0.0.0.0 HOME=/tmp PYTHONPATH=/app PATH="/app/.venv/bin:$PATH"
VOLUME ["/state"]
EXPOSE 8425
# No USER line: the manager runs as root inside its own container, because the Docker socket it is given belongs to
# root. The pasted line drops every capability, makes its filesystem read-only and sets no-new-privileges. Holding the
# socket is already control of Docker.
CMD ["python", "-m", "steward_manager"]
