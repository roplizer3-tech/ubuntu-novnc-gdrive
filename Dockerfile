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

RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates \
    curl \
    wget \
    gnupg \
    unzip \
    zip \
    xz-utils \
    bzip2 \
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
    python3-websockify \
    python3-numpy \
    tigervnc-standalone-server \
    tigervnc-common \
    tigervnc-tools \
    autocutsel \
    x11-xkb-utils \
    x11-xserver-utils \
    xclip \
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
    gnome-icon-theme \
    tango-icon-theme \
    adwaita-icon-theme \
    hicolor-icon-theme \
    gnome-themes-extra \
    gtk2-engines-murrine \
    fonts-dejavu-core \
    && sed -i 's/# en_US.UTF-8 UTF-8/en_US.UTF-8 UTF-8/; s/# ar_EG.UTF-8 UTF-8/ar_EG.UTF-8 UTF-8/' /etc/locale.gen \
    && locale-gen \
    && curl -fsSL "https://keyserver.ubuntu.com/pks/lookup?op=get&search=0x82BB6851C64F6880" \
       | gpg --dearmor -o /usr/share/keyrings/xtradeb.gpg \
    && echo "deb [signed-by=/usr/share/keyrings/xtradeb.gpg] https://ppa.launchpadcontent.net/xtradeb/apps/ubuntu noble main" \
       > /etc/apt/sources.list.d/xtradeb-apps.list \
    && rm -rf /var/lib/apt/lists/*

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

RUN mkdir -p /system-init/bin /system-init/lib /system-init/novnc /system-init/scripts /system-init/units /system-init/gateway \
    /system-init/config/openbox /system-init/config/tint2 /system-init/config/pcmanfm \
    /system-init/config/libfm /system-init/config/gtk /system-init/config/rofi /system-init/config/desktop \
    && cp /etc/nginx/mime.types /system-init/gateway/mime.types

# Install Telethon (Telegram MTProto client) + cryptg for fast AES-IGE uploads
RUN python3 -m pip install --no-cache-dir --break-system-packages \
      telethon==1.46.0 cryptg==0.6.1 \
    && python3 -c "import telethon, cryptg"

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

# Install rock-solid noVNC v1.5.0
RUN curl -fsSL https://github.com/novnc/noVNC/archive/refs/tags/v1.5.0.tar.gz -o /tmp/novnc.tar.gz \
    && tar -xzf /tmp/novnc.tar.gz -C /tmp \
    && cp -a /tmp/noVNC-1.5.0/* /system-init/novnc/ \
    && find /system-init/novnc -exec touch {} + \
    && rm -rf /tmp/novnc.tar.gz /tmp/noVNC-1.5.0

# Install full docker-systemctl-replacement (systemctl + journalctl) and tmpfiles/sysusers shims
# Pin to the last known-good commit 7dcf94d (upstream master has a syntax error in 2026-12 commits)
RUN DSCT=7dcf94d769a17edb2a5a0e4642e4c4276cb0476a \
    && curl -fsSL "https://raw.githubusercontent.com/gdraheim/docker-systemctl-replacement/${DSCT}/files/docker/systemctl3.py" -o /system-init/bin/systemctl3-core.py \
    && curl -fsSL "https://raw.githubusercontent.com/gdraheim/docker-systemctl-replacement/${DSCT}/files/docker/journalctl3.py" -o /system-init/bin/journalctl \
    && printf '#!/bin/sh\nexit 0\n' > /system-init/bin/systemd-tmpfiles \
    && printf '#!/bin/sh\nexit 0\n' > /system-init/bin/systemd-sysusers \
    && chmod +x /system-init/bin/systemctl3-core.py /system-init/bin/journalctl /system-init/bin/systemd-tmpfiles /system-init/bin/systemd-sysusers \
    && ln -sfn /system-init/bin/systemctl3-core.py /system-init/bin/systemctl3.py \
    && ln -sfn /system-init/bin/systemctl3-core.py /usr/bin/systemctl3.py \
    && ln -sfn /system-init/bin/journalctl /usr/bin/journalctl \
    && ln -sfn /system-init/bin/systemd-tmpfiles /usr/bin/systemd-tmpfiles \
    && ln -sfn /system-init/bin/systemd-sysusers /usr/bin/systemd-sysusers

COPY --from=builder /build/libcgroup_proc.so /system-init/lib/libcgroup_proc.so
COPY systemd/systemd_shim.py /system-init/lib/systemd_shim.py
COPY scripts/systemctl-wrapper /system-init/bin/systemctl
COPY scripts/busctl /system-init/bin/busctl
COPY scripts/loginctl /system-init/bin/loginctl
COPY isolation/cproc-sync.py /system-init/scripts/cproc-sync.py
COPY scripts/telegram-persist.sh /system-init/scripts/telegram-persist.sh
COPY scripts/telegram_persist.py /system-init/scripts/telegram_persist.py
COPY tools/telegram-login.py /system-init/scripts/telegram-login.py
COPY scripts/xstartup /system-init/scripts/xstartup
COPY scripts/start-xvnc.sh /system-init/scripts/start-xvnc.sh
COPY scripts/start-novnc.sh /system-init/scripts/start-novnc.sh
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
COPY config/desktop/*.desktop /system-init/config/desktop/
COPY config/applications/rofi-apps.desktop /usr/share/applications/rofi-apps.desktop
COPY novnc/index.html /system-init/novnc/index.html
COPY systemd/units/*.service /system-init/units/

RUN echo "v3.0" > /system-init/.image_version \
    && chmod +x /system-init/scripts/* /system-init/bin/* /system-init/gateway/port_gateway.py /system-init/config/desktop/*.desktop \
    && ln -sfn /system-init/bin/systemctl /usr/bin/systemctl \
    && ln -sfn /system-init/bin/busctl /usr/bin/busctl \
    && ln -sfn /system-init/bin/loginctl /usr/bin/loginctl \
    && ln -sfn /system-init/bin/tailscale /usr/bin/tailscale \
    && ln -sfn /system-init/bin/tailscaled /usr/sbin/tailscaled

EXPOSE 6080

ENTRYPOINT ["/usr/bin/tini", "--", "/system-init/scripts/entrypoint.sh"]
