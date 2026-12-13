# Upstream rd-usb image (Debian 13, Python 3.11, PyBluez, bleak), pinned by the digest of its
# multi-arch index. Upstream only publishes "latest", so a digest is the only stable pin;
# reusing it avoids recompiling PyBluez and pendulum ourselves on every architecture.
FROM kolinger/rd-usb@sha256:e7b53b8501350524600486ea66011536014f2a5df1e7addc97af7979722ea881

# rd-usb has no runtime version; this is what the digest above was built from (tag 1.24.2 plus
# commit d4ee89e). It is advertised over mDNS, so update it together with the digest.
ENV RD_USB_VERSION=1.24.2+d4ee89e

ARG BASHIO_VERSION=0.20.0
# sha256 of the v${BASHIO_VERSION} source tarball; update together with the version.
ARG BASHIO_SHA256=af6247350f91753442a28b7f678bf05445b92fd7bd904941cbf7c3246e96d80b
ARG PAHO_MQTT_VERSION=2.1.0
ARG ZEROCONF_VERSION=0.154.1
ARG DEBIAN_FRONTEND=noninteractive

SHELL ["/bin/bash", "-o", "pipefail", "-c"]

# hadolint ignore=DL3008 # Debian package versions are pinned by the base image digest.
RUN apt-get update \
    && apt-get install -y --no-install-recommends jq nginx \
    && rm -rf /var/lib/apt/lists/* /etc/nginx/sites-enabled/default \
    && mkdir -p /usr/lib/bashio \
    && curl -fsSL -o /tmp/bashio.tar.gz "https://github.com/hassio-addons/bashio/archive/v${BASHIO_VERSION}.tar.gz" \
    && echo "${BASHIO_SHA256}  /tmp/bashio.tar.gz" | sha256sum -c - \
    && tar -xzf /tmp/bashio.tar.gz --strip-components=2 -C /usr/lib/bashio "bashio-${BASHIO_VERSION}/lib" \
    && rm /tmp/bashio.tar.gz \
    && ln -s /usr/lib/bashio/bashio /usr/bin/bashio \
    && pip install --no-cache-dir "paho-mqtt==${PAHO_MQTT_VERSION}" "zeroconf==${ZEROCONF_VERSION}"

COPY rootfs /

# With the Watchdog toggle on, the Supervisor restarts the add-on when this fails or the run
# script exits (it does when rd-usb or nginx dies). rd-usb answers "/" itself (its --prefix
# fallback), so this checks rd-usb rather than nginx. 45010 is BACKEND_PORT in rd-usb-run.
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s --retries=3 \
    CMD ["curl", "-fsS", "-o", "/dev/null", "http://127.0.0.1:45010/"]
RUN chmod a+x /usr/bin/rd-usb-run /usr/bin/rd-usb-on-receive /usr/bin/rd-usb-mqtt /usr/bin/rd-usb-rfcomm-bind

# No s6-overlay here, so the Supervisor's default Docker init stays PID 1; this script supervises
# rd-usb and nginx under it.
ENTRYPOINT []
CMD ["/usr/bin/rd-usb-run"]
