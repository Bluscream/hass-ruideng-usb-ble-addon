# Upstream rd-usb image (Debian 13, Python 3.11, PyBluez, bleak), pinned by the digest of its
# multi-arch index. Upstream only publishes "latest", so a digest is the only stable pin;
# reusing it avoids recompiling PyBluez and pendulum ourselves on every architecture.
FROM kolinger/rd-usb@sha256:e7b53b8501350524600486ea66011536014f2a5df1e7addc97af7979722ea881

# rd-usb has no runtime version; this is what the digest above was built from (tag 1.24.2 plus
# commit d4ee89e). It is advertised over mDNS, so update it together with the digest.
ENV RD_USB_VERSION=1.24.2+d4ee89e

ARG BASHIO_VERSION=0.20.0
ARG PAHO_MQTT_VERSION=2.1.0
ARG ZEROCONF_VERSION=0.154.1
ARG DEBIAN_FRONTEND=noninteractive

SHELL ["/bin/bash", "-o", "pipefail", "-c"]

# hadolint ignore=DL3008 # Debian package versions are pinned by the base image digest.
RUN apt-get update \
    && apt-get install -y --no-install-recommends jq nginx \
    && rm -rf /var/lib/apt/lists/* /etc/nginx/sites-enabled/default \
    && mkdir -p /usr/lib/bashio \
    && curl -fsSL "https://github.com/hassio-addons/bashio/archive/v${BASHIO_VERSION}.tar.gz" \
        | tar -xzf - --strip-components=2 -C /usr/lib/bashio "bashio-${BASHIO_VERSION}/lib" \
    && ln -s /usr/lib/bashio/bashio /usr/bin/bashio \
    && pip install --no-cache-dir "paho-mqtt==${PAHO_MQTT_VERSION}" "zeroconf==${ZEROCONF_VERSION}"

COPY rootfs /
RUN chmod a+x /usr/bin/rd-usb-run /usr/bin/rd-usb-on-receive /usr/bin/rd-usb-mqtt

# No s6-overlay here, so the Supervisor's default Docker init stays PID 1; this script supervises
# rd-usb and nginx under it.
ENTRYPOINT []
CMD ["/usr/bin/rd-usb-run"]
