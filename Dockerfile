FROM kalilinux/kali-rolling AS builder

ENV DEBIAN_FRONTEND=noninteractive

RUN apt-get update && apt-get install -y --no-install-recommends \
    gcc \
    libc6-dev \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /build
COPY isolation/libcgroup_proc.c /build/libcgroup_proc.c
RUN gcc -shared -fPIC -O2 -Wall -o /build/libcgroup_proc.so /build/libcgroup_proc.c -ldl

# Latest Kali Linux Rolling with the official Kali XFCE desktop and
# kali-linux-default toolset (+ KasmVNC web desktop, Node.js LTS, Tailscale).
FROM kalilinux/kali-rolling

ARG NODE_VERSION=26.15.1
ARG NODE_SHA256_X64=382e7f8a496c242fcfa2063d23d7904cb5b0629a6cb059e26548f047511e41ae
ARG NODE_SHA256_ARM64=47740c479c839dec174bfffccda8207540211c4d33031759fa168472f2fa6420

ENV DEBIAN_FRONTEND=noninteractive \
    LANG=en_US.UTF-8 \
    LC_ALL=en_US.UTF-8

# Strip docs/manpages/extra locales to keep image and Telegram backups smaller
RUN printf '%s\n' \
    'path-exclude /usr/share/doc/*' \
    'path-exclude /usr/share/man/*' \
    'path-exclude /usr/share/info/*' \
    'path-exclude /usr/share/lintian/*' \
    'path-exclude /usr/share/locale/*' \
    'path-include /usr/share/locale/en*' \
    'path-include /usr/share/locale/ar*' \
    > /etc/dpkg/dpkg.cfg.d/01_nodoc

# Never auto-start services inside the image build container
RUN printf '#!/bin/sh\nexit 101\n' > /usr/sbin/policy-rc.d && chmod +x /usr/sbin/policy-rc.d

# Full upgrade to the latest Kali Rolling packages currently published
RUN apt-get update \
    && apt-get -y full-upgrade \
    && rm -rf /var/lib/apt/lists/*

# Kali original XFCE desktop + Kali default toolset + container/gateway tooling
RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates \
    curl \
    wget \
    gnupg \
    unzip \
    zip \
    xz-utils \
    bzip2 \
    libatomic1 \
    tini \
    zstd \
    tar \
    less \
    locales \
    git \
    jq \
    bash-completion \
    file \
    sudo \
    nano \
    htop \
    tree \
    vim-tiny \
    procps \
    iproute2 \
    net-tools \
    iputils-ping \
    bind9-dnsutils \
    openssh-client \
    nginx-light \
    python3 \
    python3-pip \
    python3-venv \
    python3-numpy \
    dbus-x11 \
    x11-xkb-utils \
    x11-xserver-utils \
    x11-utils \
    xclip \
    autocutsel \
    scrot \
    gnome-keyring \
    libsecret-1-0 \
    libsecret-tools \
    fonts-dejavu-core \
    fonts-noto-core \
    kali-desktop-xfce \
    kali-linux-default \
    kali-tweaks \
    kali-wallpapers-2026 \
    xfce4-clipman-plugin \
    xfce4-panel-profiles \
    && sed -i 's/# en_US.UTF-8 UTF-8/en_US.UTF-8 UTF-8/; s/# ar_EG.UTF-8 UTF-8/ar_EG.UTF-8 UTF-8/' /etc/locale.gen \
    && locale-gen \
    && rm -rf /var/lib/apt/lists/*

# KasmVNC v1.5.2 (official Kali Rolling package, pinned + checksum-verified).
# Modern web desktop server: WebP/JPEG dynamic encoding, video mode, seamless
# clipboard, built-in WebSocket.
RUN curl -fsSL --retry 5 --retry-delay 3 --retry-all-errors \
      https://github.com/kasmtech/KasmVNC/releases/download/v1.5.2/kasmvncserver_kali_kali-rolling_1.5.2_amd64.deb \
      -o /tmp/kasmvnc.deb \
    && echo "f57bba80fe7f0ca95e598c395a6a5292d16e04be1e09949410415492ead62fba  /tmp/kasmvnc.deb" | sha256sum -c - \
    && apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends /tmp/kasmvnc.deb \
    && rm -f /tmp/kasmvnc.deb \
    && rm -rf /var/lib/apt/lists/* \
    && (/usr/bin/kasmvncserver -h >/dev/null 2>&1 || true)

# Force the lightweight image path for CPU-only 2-vCPU containers:
# - software H.265/HEVC video streaming caused ~4 FPS stutter; pin stream mode
#   to JPEG/WEBP in the browser bundle as well (server config sets codec: none)
# - disable client WebP encoding by default/forced so the server uses JPEG
#   instead of expensive software WebP on every changed rectangle
RUN UIJS="$(ls /usr/share/kasmvnc/www/assets/ui-*.js | head -n1)" \
    && sed -i \
      -e 's|o\.initSetting("enable_webp",!0)|o.forceSetting("enable_webp",!1)|g' \
      -e 's|o\.initSetting("enable_webp",!1)|o.forceSetting("enable_webp",!1)|g' \
      -e 's|o\.initSetting(_t\.STREAM_MODE,Ee\.pseudoEncodingStreamingModeJpegWebp)|o.forceSetting(_t.STREAM_MODE,Ee.pseudoEncodingStreamingModeJpegWebp)|g' \
      "$UIJS" \
    && grep -q 'forceSetting("enable_webp",!1)' "$UIJS" \
    && grep -q 'forceSetting(_t.STREAM_MODE,Ee.pseudoEncodingStreamingModeJpegWebp)' "$UIJS"

# Latest Node.js LTS (pinned + checksum-verified)
RUN set -eux; \
    arch="$(dpkg --print-architecture)"; \
    case "$arch" in \
      amd64) node_arch=x64;   node_sha="$NODE_SHA256_X64" ;; \
      arm64) node_arch=arm64; node_sha="$NODE_SHA256_ARM64" ;; \
      *) echo "Unsupported architecture for Node.js: $arch" >&2; exit 1 ;; \
    esac; \
    node_dir="node-v${NODE_VERSION}-linux-${node_arch}"; \
    curl -fsSL "https://nodejs.org/dist/v${NODE_VERSION}/${node_dir}.tar.xz" -o /tmp/node.tar.xz; \
    echo "${node_sha}  /tmp/node.tar.xz" | sha256sum -c -; \
    mkdir -p /usr/local/lib/nodejs; \
    tar -xJf /tmp/node.tar.xz -C /usr/local/lib/nodejs; \
    rm -f /tmp/node.tar.xz; \
    for bin in node npm npx corepack; do \
      ln -sfn "/usr/local/lib/nodejs/${node_dir}/bin/${bin}" "/usr/local/bin/${bin}"; \
    done; \
    node --version; \
    npm --version

RUN mkdir -p /system-init/bin /system-init/lib /system-init/scripts /system-init/units /system-init/gateway \
    /system-init/config/kasmvnc /system-init/config/auth \
    && cp /etc/nginx/mime.types /system-init/gateway/mime.types

# Telethon (Telegram MTProto client) + cryptg for the system Python (Kali 3.14)
RUN python3 -m pip install --no-cache-dir --break-system-packages \
      telethon==1.46.0 cryptg==0.6.1 \
    && python3 -c "import telethon, cryptg; print('telethon', telethon.__version__)" \
    && python3 --version

# Install latest static Tailscale client & daemon (userspace-networking + Funnel)
RUN TS_TARBALL="$(curl -fsSL 'https://pkgs.tailscale.com/stable/?mode=json' | jq -r '.Tarballs.amd64')" \
    && curl -fsSL "https://pkgs.tailscale.com/stable/${TS_TARBALL}" -o /tmp/tailscale.tgz \
    && tar -xzf /tmp/tailscale.tgz -C /tmp \
    && cp /tmp/tailscale_*_amd64/tailscale /system-init/bin/tailscale \
    && cp /tmp/tailscale_*_amd64/tailscaled /system-init/bin/tailscaled \
    && chmod +x /system-init/bin/tailscale /system-init/bin/tailscaled \
    && ln -sfn /system-init/bin/tailscale /usr/bin/tailscale \
    && ln -sfn /system-init/bin/tailscaled /usr/sbin/tailscaled \
    && rm -rf /tmp/tailscale.tgz /tmp/tailscale_*_amd64

# Install docker-systemctl-replacement core as a fallback (pinned to last known-good commit)
RUN DSCT=7dcf94d769a17edb2a5a0e4642e4c4276cb0476a \
    && (curl -fsSL --retry 5 --retry-delay 3 --retry-all-errors "https://raw.githubusercontent.com/gdraheim/docker-systemctl-replacement/${DSCT}/files/docker/systemctl3.py" -o /system-init/bin/systemctl3-core.py \
        || curl -fsSL --retry 5 --retry-delay 3 --retry-all-errors "https://cdn.jsdelivr.net/gh/gdraheim/docker-systemctl-replacement@${DSCT}/files/docker/systemctl3.py" -o /system-init/bin/systemctl3-core.py) \
    && printf '#!/bin/sh\nexit 0\n' > /system-init/bin/systemd-tmpfiles \
    && printf '#!/bin/sh\nexit 0\n' > /system-init/bin/systemd-sysusers \
    && chmod +x /system-init/bin/systemctl3-core.py /system-init/bin/systemd-tmpfiles /system-init/bin/systemd-sysusers \
    && ln -sfn /system-init/bin/systemctl3-core.py /system-init/bin/systemctl3.py \
    && ln -sfn /system-init/bin/systemctl3-core.py /usr/bin/systemctl3.py \
    && ln -sfn /system-init/bin/systemd-tmpfiles /usr/bin/systemd-tmpfiles \
    && ln -sfn /system-init/bin/systemd-sysusers /usr/bin/systemd-sysusers

COPY --from=builder /build/libcgroup_proc.so /system-init/lib/libcgroup_proc.so
COPY systemd/systemd_shim.py /system-init/lib/systemd_shim.py
COPY scripts/systemctl-wrapper /system-init/bin/systemctl
COPY scripts/busctl /system-init/bin/busctl
COPY scripts/loginctl /system-init/bin/loginctl
COPY scripts/journalctl /system-init/bin/journalctl
COPY isolation/cproc-sync.py /system-init/scripts/cproc-sync.py
COPY scripts/service-watchdog.py /system-init/scripts/service-watchdog.py
COPY scripts/telegram-persist.sh /system-init/scripts/telegram-persist.sh
COPY scripts/telegram_persist.py /system-init/scripts/telegram_persist.py
COPY tools/telegram-login.py /system-init/scripts/telegram-login.py
COPY tools/desktop_probe.py /system-init/scripts/desktop-probe.py
COPY scripts/xstartup /system-init/scripts/xstartup
COPY scripts/start-kasmvnc.sh /system-init/scripts/start-kasmvnc.sh
COPY scripts/fix-desktop-runtime.sh /system-init/scripts/fix-desktop-runtime.sh
COPY scripts/desktop_auth.py /system-init/scripts/desktop_auth.py
COPY scripts/start-desktop-auth.sh /system-init/scripts/start-desktop-auth.sh
COPY scripts/start-gateway-nginx.sh /system-init/scripts/start-gateway-nginx.sh
COPY scripts/start-tailscale.sh /system-init/scripts/start-tailscale.sh
COPY scripts/entrypoint.sh /system-init/scripts/entrypoint.sh
COPY scripts/hostnamectl /system-init/bin/hostnamectl
COPY scripts/timedatectl /system-init/bin/timedatectl
COPY scripts/sys-status /system-init/bin/sys-status
COPY gateway/nginx.conf.template /system-init/gateway/nginx.conf.template
COPY gateway/port_gateway.py /system-init/gateway/port_gateway.py
COPY gateway/route /system-init/bin/route
COPY config/kasmvnc/kasmvnc.yaml /system-init/config/kasmvnc/kasmvnc.yaml
COPY config/auth/login.html /system-init/config/auth/login.html
COPY systemd/units/*.service /system-init/units/

RUN rm -f /etc/xdg/autostart/xfce4-screensaver.desktop \
    && rm -rf /etc/systemd/system/multi-user.target.wants /etc/systemd/system/graphical.target.wants \
        /etc/systemd/system/sockets.target.wants /etc/systemd/system/timers.target.wants \
        /etc/systemd/system/sysinit.target.wants /etc/systemd/system/local-fs.target.wants \
        /etc/systemd/system/display-manager.service \
    && echo "v5.0.1-kali" > /system-init/.image_version \
    && chmod +x /system-init/scripts/* /system-init/bin/* /system-init/gateway/port_gateway.py \
    && ln -sfn /system-init/bin/systemctl /usr/bin/systemctl \
    && ln -sfn /system-init/bin/busctl /usr/bin/busctl \
    && ln -sfn /system-init/bin/loginctl /usr/bin/loginctl \
    && ln -sfn /system-init/bin/journalctl /usr/bin/journalctl \
    && ln -sfn /system-init/bin/tailscale /usr/bin/tailscale \
    && ln -sfn /system-init/bin/tailscaled /usr/sbin/tailscaled

EXPOSE 6080

ENTRYPOINT ["/usr/bin/tini", "--", "/system-init/scripts/entrypoint.sh"]
