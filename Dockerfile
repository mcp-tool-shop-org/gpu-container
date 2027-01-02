# gpu-container profiler — runs INSIDE the container, the only honest measurement vantage
# (docker-knowledge wave-2 hw-measurement). Base = CUDA 12.8 *runtime*: it ships libcudart
# for the ctypes PCIe bench and targets sm_120 (RTX 5090 / Blackwell). No nvcc needed —
# cudaMemcpy/cudaHostAlloc are copy-engine ops, not compiled device kernels.
#
# Build:  docker build -t gpu-container .
# Run:    docker run --rm --gpus all -v gpc-bench:/bench gpu-container            # full profile
#         docker run --rm --gpus all gpu-container --no-bench                     # identity only
#         docker run --rm --gpus all -v gpc-bench:/bench -v "$PWD":/out \
#                    gpu-container -o /out/profile.json
FROM nvidia/cuda:12.8.1-runtime-ubuntu24.04@sha256:ebef3c171eeef0298e4eb2e4be843105edf3b8b0ac45e0b43acee358e8046867

LABEL org.opencontainers.image.title="gpu-container" \
      org.opencontainers.image.description="Model-aware inference memory-placement planner for single-GPU rigs — profile, plan, prove." \
      org.opencontainers.image.source="https://github.com/mcp-tool-shop-org/gpu-container" \
      org.opencontainers.image.url="https://mcp-tool-shop-org.github.io/gpu-container/" \
      org.opencontainers.image.licenses="MIT"

# fio = NVMe seq + random-QD1 (pulls libaio); python3/pip = the profiler itself.
RUN apt-get update && apt-get install -y --no-install-recommends \
        python3 python3-pip fio \
    && rm -rf /var/lib/apt/lists/*

COPY --from=ghcr.io/astral-sh/uv:0.13.7@sha256:96f40d3904aad8d0bd010539001d36c8e2188b981e1334471a90c4a1d93bb490 /uv /tmp/uv

WORKDIR /app
COPY pyproject.toml uv.lock README.md LICENSE ./
COPY gpu_container ./gpu_container

# Export hash-pinned [gpu,host] deps from uv.lock and install with --require-hashes,
# then install the local package with --no-deps so every transitive dep is hash-verified.
RUN /tmp/uv export --frozen --no-dev --extra gpu --extra host --no-emit-project --output-file /tmp/requirements.txt \
    && pip3 install --no-cache-dir --break-system-packages --require-hashes -r /tmp/requirements.txt \
    && /tmp/uv pip install --system --break-system-packages --no-cache --no-deps . \
    && rm -f /tmp/uv /tmp/requirements.txt \
    && groupadd --system --gid 10001 appuser \
    && useradd --system --uid 10001 --gid appuser --home-dir /nonexistent --shell /usr/sbin/nologin appuser \
    && mkdir -p /bench \
    && chown -R appuser:appuser /app /bench

# The NVMe bench writes here. Mount an ext4-backed volume (named volumes live on the WSL2
# ext4 vdisk — fast); NEVER a /mnt/<letter> drvfs bind (9p, ~5-10x slower) or the overlay
# layer (breaks O_DIRECT). The profiler refuses the wrong filesystem rather than mismeasure.
ENV GPU_CONTAINER_BENCH_DIR=/bench
VOLUME ["/bench"]

USER appuser

ENTRYPOINT ["python3", "-m", "gpu_container.profiler.cli"]
