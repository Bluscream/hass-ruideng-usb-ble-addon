# Upstream rd-usb image (Debian 13, Python 3.11, PyBluez, bleak), pinned by the digest of its
# multi-arch index. Upstream only publishes "latest", so a digest is the only stable pin;
# reusing it avoids recompiling PyBluez and pendulum ourselves on every architecture. The image
# names its own version in /opt/rd-usb/version.txt, which rd-usb-run reads.
FROM kolinger/rd-usb@sha256:e7b53b8501350524600486ea66011536014f2a5df1e7addc97af7979722ea881

ARG BASHIO_VERSION=0.20.0
# sha256 of the v${BASHIO_VERSION} source tarball; update together with the version.
ARG BASHIO_SHA256=af6247350f91753442a28b7f678bf05445b92fd7bd904941cbf7c3246e96d80b
ARG DEBIAN_FRONTEND=noninteractive

SHELL ["/bin/bash", "-o", "pipefail", "-c"]

COPY --chmod=755 rootfs /

# Debian package versions are pinned by the base image digest; Python packages by hash in
# requirements.txt (shared with the Unraid/compose launcher).
# hadolint ignore=DL3008
RUN apt-get update \
    && apt-get install -y --no-install-recommends jq nginx \
    && rm -rf /var/lib/apt/lists/* /etc/nginx/sites-enabled/default \
    && mkdir -p /usr/lib/bashio \
    && curl -fsSL -o /tmp/bashio.tar.gz "https://github.com/hassio-addons/bashio/archive/v${BASHIO_VERSION}.tar.gz" \
    && echo "${BASHIO_SHA256}  /tmp/bashio.tar.gz" | sha256sum -c - \
    && tar -xzf /tmp/bashio.tar.gz --strip-components=2 -C /usr/lib/bashio "bashio-${BASHIO_VERSION}/lib" \
    && rm /tmp/bashio.tar.gz \
    && ln -s /usr/lib/bashio/bashio /usr/bin/bashio \
    && pip install --no-cache-dir --require-hashes -r /usr/lib/rd-usb/requirements.txt

# With the Watchdog toggle on, the Supervisor restarts the add-on when this fails or the run
# script exits (it does when nginx, rd-usb, the bridge or the watchdog dies). A static file, not
# the index page: every index GET makes rd-usb trim its log, which the reconnect watchdog reads.
# 45010 is DISCOVERY_PORT in rd-usb-run; the request passes nginx and rd-usb.
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s --retries=3 \
    CMD ["curl", "-fsS", "-o", "/dev/null", "http://127.0.0.1:45010/static/css/styles.css"]

# No s6-overlay here, so the Supervisor's default Docker init stays PID 1; rd-usb-run supervises
# everything under it.
ENTRYPOINT []
CMD ["/usr/bin/rd-usb-run"]
