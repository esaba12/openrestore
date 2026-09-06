# docs/12-packaging-deployment.md "Distribution channels": multi-arch
# (arm64, armv7, amd64) Docker image for Tier 2 hosts, NAS, x86 dev.
# Build: docker buildx build --platform linux/amd64,linux/arm64,linux/arm/v7 -t openrestore .
# Run:   docker run --net=host -v openrestore-data:/var/lib/openrestore openrestore
#        --net=host is required — LIFX/WiZ discovery is a UDP broadcast
#        (docs/11-config-and-onboarding.md), which a bridged network can't see.
#
# Not verified against a real multi-arch build (see PROGRESS.md) — written
# directly from spec 12.

# --- web UI build stage ------------------------------------------------
FROM node:20-slim AS web-build
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN npm ci
COPY web/ ./
RUN npm run build

# --- python runtime ------------------------------------------------------
FROM python:3.11-slim AS runtime

# mpv: the audio driver's supervised child process (docs/04, task 06) — a
# system binary, never a Python dependency, so it's installed here rather
# than via pip. No compiler needed for anything else (docs/00-overview.md).
RUN apt-get update \
    && apt-get install -y --no-install-recommends mpv \
    && rm -rf /var/lib/apt/lists/*

RUN useradd --system --create-home --shell /usr/sbin/nologin openrestore

WORKDIR /opt/openrestore
COPY pyproject.toml README.md ./
COPY src/ ./src/
COPY routines/ ./routines/
COPY curves/ ./curves/
COPY sounds/ ./sounds/
COPY --from=web-build /web/dist/ ./web/dist/

RUN pip install --no-cache-dir .

VOLUME ["/var/lib/openrestore", "/etc/openrestore"]
USER openrestore
EXPOSE 8080

ENTRYPOINT ["openrestore", "serve", "--mock-audio"]
# --mock-audio: no real audio driver is wired into the CLI yet (see
# PROGRESS.md) — a container has no ALSA device to open anyway without
# extra --device/--group-add flags a Tier-2/NAS host would need to supply.
