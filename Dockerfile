FROM ubuntu:24.04 AS builder

ENV DEBIAN_FRONTEND=noninteractive

RUN apt-get update && apt-get install -y --no-install-recommends \
    gcc \
    libc6-dev \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /build
COPY isolation/libcgroup_proc.c /build/libcgroup_proc.c
RUN gcc -shared -fPIC -O2 -Wall -o /build/libcgroup_proc.so /build/libcgroup_proc.c -ldl

FROM ubuntu:24.04

ARG NODE_VERSION=26.15.1
ARG NODE_SHA256_X64=382e7f8a496c242fcfa2063d23d7904cb5b0629a6cb059e26548f047511e41ae
ARG NODE_SHA256_ARM64=47740c479c839dec174bfffccda8207540211c4d33031759fa168472f2fa6420

ENV DEBIAN_FRONTEND=noninteractive \
    LANG=en_US.UTF-8 \
    LC_ALL=en_US.UTF-8

# Strip docs/manpages/extra locales to keep the image minimal
RUN printf '%s\n' \
    'path-exclude /usr/share/doc/*' \
    'path-exclude /usr/share/man/*' \
    'path-exclude /usr/share/info/*' \
    'path-exclude /usr/share/lintian/*' \
    'path-exclude /usr/share/locale/*' \
    'path-include /usr/share/locale/en*' \
    'path-include /usr/share/locale/ar*' \
    > /etc/dpkg/dpkg.cfg.d/01_nodoc

# Block snapd in container and enable xtradeb PPA for native non-Snap Chromium/Firefox
RUN printf 'Package: snapd\nPin: release a=*\nPin-Priority: -10\n' > /etc/apt/preferences.d/nosnap.pref

# Third-party APT repositories:
#   - xtradeb/apps: native Chromium/Firefox for the desktop
#   - deadsnakes:   latest stable Python alongside the system interpreter
RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates \
    curl \
    gnupg \
    && mkdir -p /usr/share/keyrings \
    && curl -fsSL "https://keyserver.ubuntu.com/pks/lookup?op=get&search=0x82BB6851C64F6880" \
       | gpg --dearmor --yes -o /usr/share/keyrings/xtradeb.gpg \
    && echo "deb [signed-by=/usr/share/keyrings/xtradeb.gpg] https://ppa.launchpadcontent.net/xtradeb/apps/ubuntu noble main" \
       > /etc/apt/sources.list.d/xtradeb-apps.list \
    && curl -fsSL "https://keyserver.ubuntu.com/pks/lookup?op=get&search=0xF23C5A6CF475977595C89F51BA6932366A755776" \
       | gpg --dearmor --yes -o /usr/share/keyrings/deadsnakes.gpg \
    && echo "deb [signed-by=/usr/share/keyrings/deadsnakes.gpg] https://ppa.launchpadcontent.net/deadsnakes/ppa/ubuntu noble main" \
       > /etc/apt/sources.list.d/deadsnakes.list \
    && rm -rf /var/lib/apt/lists/*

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
    procps \
    iproute2 \
    net-tools \
    iputils-ping \
    dnsutils \
    openssh-client \
    nginx-light \
    python3 \
    python3-pip \
    python3.15 \
    python3.15-venv \
    python3-numpy \
    autocutsel \
    x11-xkb-utils \
    x11-xserver-utils \
    x11-utils \
    xclip \
    scrot \
    dbus-x11 \
    gnome-keyring \
    libsecret-1-0 \
    libsecret-tools \
    openbox \
    tint2 \
    pcmanfm \
    gvfs \
    rofi \
    lxterminal \
    mousepad \
    gpicview \
    xarchiver \
    librsvg2-common \
    adwaita-icon-theme \
    hicolor-icon-theme \
    breeze-icon-theme \
    gnome-themes-extra \
    gtk2-engines-murrine \
    fonts-dejavu-core \
    fonts-inter \
    fonts-noto-mono \
    && sed -i 's/# en_US.UTF-8 UTF-8/en_US.UTF-8 UTF-8/; s/# ar_EG.UTF-8 UTF-8/ar_EG.UTF-8 UTF-8/' /etc/locale.gen \
    && locale-gen \
    && rm -rf /var/lib/apt/lists/*

# KasmVNC v1.5.2 (Ubuntu 24.04 Noble package, pinned + checksum-verified).
# Replaces TigerVNC + noVNC/websockify with one modern web desktop server:
# WebP/JPEG dynamic encoding, video mode, seamless clipboard, built-in WebSocket.
RUN curl -fsSL --retry 5 --retry-delay 3 --retry-all-errors \
      https://github.com/kasmtech/KasmVNC/releases/download/v1.5.2/kasmvncserver_ubuntu_noble_1.5.2_amd64.deb \
      -o /tmp/kasmvnc.deb \
    && echo "89a5d1fbe9e032b122202be158a2b25f15c97e0a5b8dcf92a5e6835c7b7b2acd  /tmp/kasmvnc.deb" | sha256sum -c - \
    && apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends /tmp/kasmvnc.deb \
    && rm -f /tmp/kasmvnc.deb \
    && rm -rf /var/lib/apt/lists/* \
    && (/usr/bin/kasmvncserver -h >/dev/null 2>&1 || true)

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

# Auto-configure Chromium --no-sandbox when user installs it via apt
RUN mkdir -p /etc/chromium.d && printf 'export CHROMIUM_FLAGS="$CHROMIUM_FLAGS --no-sandbox --disable-dev-shm-usage"\n' > /etc/chromium.d/00-container-nosandbox

# Register a dummy systemd package so apt dependencies on systemd/udev never fail or overwrite our systemctl simulator
RUN mkdir -p /tmp/dummy-systemd/DEBIAN && printf '%s\n' \
    'Package: systemd' \
    'Version: 255.4-99container' \
    'Section: admin' \
    'Priority: optional' \
    'Architecture: all' \
    'Provides: systemd-sysv, systemd-timesyncd, systemd-resolved, udev' \
    'Maintainer: container@local' \
    'Description: Simulated systemd package for container' \
    > /tmp/dummy-systemd/DEBIAN/control \
    && dpkg-deb --build /tmp/dummy-systemd /tmp/dummy-systemd.deb \
    && dpkg -i /tmp/dummy-systemd.deb \
    && rm -rf /tmp/dummy-systemd /tmp/dummy-systemd.deb

RUN mkdir -p /system-init/bin /system-init/lib /system-init/scripts /system-init/units /system-init/gateway \
    /system-init/config/openbox /system-init/config/tint2 /system-init/config/pcmanfm \
    /system-init/config/libfm /system-init/config/gtk /system-init/config/rofi /system-init/config/desktop \
    /system-init/config/lxterminal /system-init/config/wallpaper \
    /system-init/config/kasmvnc /system-init/config/auth \
    /usr/share/themes/Novnc-Dark/openbox-3 \
    && cp /etc/nginx/mime.types /system-init/gateway/mime.types

# Telethon (Telegram MTProto client) + cryptg for the system interpreter used by persistence
RUN /usr/bin/python3 -m pip install --no-cache-dir --break-system-packages \
      telethon==1.46.0 cryptg==0.6.1 \
    && /usr/bin/python3 -c "import telethon, cryptg"

# Make the latest stable Python the default user-facing python3/pip3 (system /usr/bin/python3 stays 3.12)
RUN curl -fsSL https://bootstrap.pypa.io/get-pip.py -o /tmp/get-pip.py \
    && /usr/bin/python3.15 /tmp/get-pip.py --no-cache-dir --break-system-packages --ignore-installed \
    && rm -f /tmp/get-pip.py \
    && ln -sfn /usr/bin/python3.15 /usr/local/bin/python3 \
    && ln -sfn /usr/bin/python3.15 /usr/local/bin/python \
    && /usr/local/bin/pip3 install --no-cache-dir telethon==1.46.0 cryptg==0.6.1 \
    && python3 --version \
    && pip3 --version \
    && python3 -c "import telethon, cryptg; print('python3 telethon', telethon.__version__)" \
    && /usr/bin/python3 --version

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
COPY config/openbox/menu.xml /system-init/config/openbox/menu.xml
COPY config/openbox/rc.xml /system-init/config/openbox/rc.xml
COPY config/tint2/tint2rc /system-init/config/tint2/tint2rc
COPY config/pcmanfm/desktop-items-0.conf /system-init/config/pcmanfm/desktop-items-0.conf
COPY config/libfm/libfm.conf /system-init/config/libfm/libfm.conf
COPY config/gtk/settings.ini /system-init/config/gtk/settings.ini
COPY config/gtk/gtkrc-2.0 /system-init/config/gtk/gtkrc-2.0
COPY config/rofi/config.rasi /system-init/config/rofi/config.rasi
COPY config/lxterminal/lxterminal.conf /system-init/config/lxterminal/lxterminal.conf
COPY config/wallpaper/novnc-dark.png /system-init/config/wallpaper/novnc-dark.png
COPY config/kasmvnc/kasmvnc.yaml /system-init/config/kasmvnc/kasmvnc.yaml
COPY config/auth/login.html /system-init/config/auth/login.html
COPY config/themes/Novnc-Dark/openbox-3/themerc /usr/share/themes/Novnc-Dark/openbox-3/themerc
COPY config/desktop/*.desktop /system-init/config/desktop/
COPY config/applications/rofi-apps.desktop /usr/share/applications/rofi-apps.desktop
COPY systemd/units/*.service /system-init/units/

RUN cp /usr/share/themes/Breeze-ob/openbox-3/*.xbm /usr/share/themes/Novnc-Dark/openbox-3/ \
    && { command -v gtk-update-icon-cache >/dev/null 2>&1 && gtk-update-icon-cache -f /usr/share/icons/breeze-dark >/dev/null 2>&1 || true; } \
    && rm -f /etc/systemd/system/multi-user.target.wants/nginx.service /etc/systemd/system/multi-user.target.wants/e2scrub_reap.service \
    && echo "v4.2.0" > /system-init/.image_version \
    && chmod +x /system-init/scripts/* /system-init/bin/* /system-init/gateway/port_gateway.py /system-init/config/desktop/*.desktop \
    && ln -sfn /system-init/bin/systemctl /usr/bin/systemctl \
    && ln -sfn /system-init/bin/busctl /usr/bin/busctl \
    && ln -sfn /system-init/bin/loginctl /usr/bin/loginctl \
    && ln -sfn /system-init/bin/journalctl /usr/bin/journalctl \
    && ln -sfn /system-init/bin/tailscale /usr/bin/tailscale \
    && ln -sfn /system-init/bin/tailscaled /usr/sbin/tailscaled

EXPOSE 6080

ENTRYPOINT ["/usr/bin/tini", "--", "/system-init/scripts/entrypoint.sh"]
