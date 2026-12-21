# Isolated MuseScore exporter: GPL code stays in its own container,
# never bundled with the worker. Recipe proven in M0-G.
FROM debian:bookworm-slim

RUN apt-get update -qq \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq musescore3 xvfb \
    && rm -rf /var/lib/apt/lists/*

RUN useradd -m exporter
USER exporter
WORKDIR /work
