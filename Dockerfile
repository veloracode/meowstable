# MeowStable — Lane A image.
# Deliberately thin: the Telemt binary is NOT baked in. entrypoint.sh
# downloads the pinned, checksum-verified Telemt release at container start,
# so bumping the version never requires rebuilding this image.
FROM debian:bookworm-slim

RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      bash ca-certificates curl python3 tar gzip \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY entrypoint.sh panel.py /app/
COPY decoy/ /app/decoy/
RUN chmod +x /app/entrypoint.sh \
 && mkdir -p /data

# Telemt native MTProxy port (point the Railway TCP proxy here).
EXPOSE 3128

ENTRYPOINT ["/app/entrypoint.sh"]
