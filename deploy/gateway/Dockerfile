# The gateway for Docker Compose (docs/guides/gateway.md): CPU only, so no NVIDIA wheel is in the image. Its bases are
# the app image's, pinned by digest; tests/test_gateway_image.py checks them, the CPU torch and the user.
FROM python:3.12-slim@sha256:5e2bdb1b0d542d5039cffb8181c65930093949194a65c365dfb1b0fe13a4fa5b AS base
RUN useradd -u 1000 -m steward-gw \
 && install -d -m 700 -o steward-gw -g steward-gw /etc/steward-gateway /var/lib/steward-gateway /var/cache/steward-gateway
COPY --from=ghcr.io/astral-sh/uv:0.9@sha256:538e0b39736e7feae937a65983e49d2ab75e1559d35041f9878b7b7e51de91e4 /uv /usr/local/bin/uv
WORKDIR /app
COPY pyproject.toml uv.lock ./
COPY deploy/gateway/torch-cpu.txt ./torch-cpu.txt
COPY src ./src
# Everything uv.lock pins for the gateway and its models but torch and the CUDA wheels PyPI's torch brings, then torch's
# CPU build from PyTorch's own index, pinned by hash. The last checks fail the build if CUDA got in anyway.
# No arm64 wheel of sqlcipher3-binary exists; on arm64 uv builds sqlcipher3 from its sdist, which carries the same
# SQLCipher, so this step adds the compiler first and removes it after, in the one layer. amd64 runs only the uv commands.
RUN if [ "$(uname -m)" = aarch64 ]; then apt-get update && apt-get install -y --no-install-recommends gcc=4:14.2.0-1 libc6-dev=2.41-12+deb13u5 libssl-dev=3.5.10-1~deb13u1; fi \
 && uv sync --frozen --no-dev --group gateway --group models --no-cache \
      --no-install-package torch --no-install-package triton \
      --no-install-package cuda-bindings --no-install-package cuda-pathfinder --no-install-package cuda-toolkit \
      --no-install-package nvidia-cublas --no-install-package nvidia-cuda-cupti --no-install-package nvidia-cuda-nvrtc \
      --no-install-package nvidia-cuda-runtime --no-install-package nvidia-cudnn-cu13 --no-install-package nvidia-cufft \
      --no-install-package nvidia-cufile --no-install-package nvidia-curand --no-install-package nvidia-cusolver \
      --no-install-package nvidia-cusparse --no-install-package nvidia-cusparselt-cu13 \
      --no-install-package nvidia-nccl-cu13 --no-install-package nvidia-nvjitlink \
      --no-install-package nvidia-nvshmem-cu13 --no-install-package nvidia-nvtx \
 && uv pip install --python /app/.venv/bin/python --index-url https://download.pytorch.org/whl/cpu \
      --no-deps --require-hashes -r torch-cpu.txt --no-cache \
 && if [ "$(uname -m)" = aarch64 ]; then strip --strip-debug .venv/lib/python3.12/site-packages/sqlcipher3/_sqlite3*.so && apt-get purge -y --auto-remove gcc libc6-dev libssl-dev && rm -rf /var/lib/apt/lists/*; fi \
 && .venv/bin/python -c "import sqlcipher3.dbapi2" \
 && /app/.venv/bin/python -c "import sys, torch; sys.exit(torch.version.cuda is not None)" \
 && ! uv pip list --python /app/.venv/bin/python --no-cache | grep -Eiq '^(nvidia|cuda|triton)' \
 && /app/.venv/bin/python -c "import gliner, presidio_analyzer, anthropic, steward_gateway.app"
COPY --chown=steward-gw:steward-gw deploy/gateway/gateway.toml /etc/steward-gateway/gateway.toml
ENV STEWARD_GATEWAY_CONFIG_DIR=/etc/steward-gateway STEWARD_GATEWAY_STATE_DIR=/var/lib/steward-gateway HF_HOME=/var/cache/steward-gateway XDG_CACHE_HOME=/var/cache/steward-gateway HF_HUB_DISABLE_TELEMETRY=1 PATH="/app/.venv/bin:$PATH"
USER steward-gw
WORKDIR /var/lib/steward-gateway
VOLUME ["/etc/steward-gateway", "/var/lib/steward-gateway", "/var/cache/steward-gateway"]
EXPOSE 8430
CMD ["steward-gateway", "serve"]
