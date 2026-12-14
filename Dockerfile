# Multi-stage Docker image for PixelPage (Lean on Lanes) — ready for Railway deployment.
#
# Local build & run:
#   docker build -t pixelpage .
#   docker run -p 8080:8080 -e LANES_ORIGIN=http://localhost:8080 pixelpage /usr/local/bin/pixelpage --memory 8080
#
# Railway deployment:
#   - Attach a Railway PostgreSQL service (provides DATABASE_URL)
#   - Set LANES_ORIGIN=https://<your-domain>.up.railway.app
#   - Set LANES_LIVE_KEY=$(openssl rand -hex 32)
#   - Set PIXELPAGE_TRUSTED_CIDRS=10.0.0.0/8,100.64.0.0/10,172.16.0.0/12,192.168.0.0/16

FROM debian:bookworm-slim AS builder

RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates curl git build-essential \
    && rm -rf /var/lib/apt/lists/*

ENV ELAN_HOME=/usr/local/elan
ENV PATH="/usr/local/elan/bin:${PATH}"

WORKDIR /app
COPY lean-toolchain ./
RUN curl -sSf https://raw.githubusercontent.com/leanprover/elan/master/elan-init.sh \
    | sh -s -- -y --default-toolchain "$(cat lean-toolchain)"

# Build Lanes dependencies in a cached layer before copying app source.
COPY lakefile.toml lake-manifest.json ./
RUN lake build lanes/Lanes:static lanes/LanesLib:static lanes/LanesRuntime:static \
    lanes/LanesDb:static lanes/LanesWeb:static lanes/LanesServices:static lanes/LanesSqlite:static

COPY . .
RUN lake build pixelpage

FROM debian:bookworm-slim

RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates curl \
    && rm -rf /var/lib/apt/lists/* \
    && useradd -r -s /usr/sbin/nologin app \
    && install -d -o app -g app /var/lib/pixelpage

WORKDIR /app
COPY --from=builder /app/.lake/build/bin/pixelpage /usr/local/bin/pixelpage

USER app
ENV LANES_HOST=0.0.0.0
ENV LANES_ORIGIN=http://localhost:8080
ENV LEAN_NUM_THREADS=2
ENV PORT=8080
EXPOSE 8080

HEALTHCHECK --interval=15s --timeout=3s --start-period=5s --retries=3 \
  CMD sh -c 'curl -fsS "http://127.0.0.1:${PORT:-8080}/readyz" || exit 1'

CMD ["sh", "-c", "exec /usr/local/bin/pixelpage \"${PORT:-8080}\""]
