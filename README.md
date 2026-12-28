# ubuntu-novnc-gdrive â€” Kali Linux Rolling XFCE cloud desktop with Telegram persistence

Full **Kali Linux Rolling** cloud desktop for CranL apps, with the official **Kali XFCE desktop (original Kali theme, panel, menu and wallpapers)**, the **kali-linux-default** toolset, KasmVNC web access with seamless clipboard, and full-system persistence stored in **Telegram** over MTProto (Telethon).

- **OS (v5.0.1-kali):** latest **Kali Linux Rolling** (`kalilinux/kali-rolling`, `apt full-upgrade` at build time), **Kali XFCE** desktop (`kali-desktop-xfce`, `kali-themes-common`, `kali-wallpapers-2026`, `kali-menu`, `kali-tweaks`) and the official **Kali default toolset** (`kali-linux-default`: nmap, Metasploit, sqlmap, hydra, john, hashcat, aircrack-ng, gobuster, dirb, nikto, wpscan, exploitdb/searchsploit, Burp Suite, Wireshark, zaproxy, etc.).
- **Web access (KasmVNC 1.5.2):** official Kali package of KasmVNC behind the Nginx gateway â€” WebP/JPEG dynamic encoding, video mode, mobile/touch support and **seamless clipboard** (text/HTML/images on Chromium) plus the clipboard panel. Opening the app URL redirects to `/_kasm/` and a dark login page (`/login`); enter `VNC_PASSWORD`. A signed 30-day HttpOnly cookie keeps you logged in; Nginx injects a random internal BasicAuth header for KasmVNC. Old `/_novnc/...` links redirect to `/_kasm/`.
- **Runtimes:** **Node.js v26.15.1 LTS** (`node`, `npm`, `npx`) and Kali's latest **Python 3** with `pip`, `venv` and Telethon/cryptg preinstalled.
- **VPN:** userspace Tailscale client/daemon with optional Funnel.
- **System simulation:** fast custom `systemctl`/`systemctl --user` wrapper backed by `systemd_shim` (systemctl3-core is only a fallback), lightweight `journalctl`, `loginctl`/`busctl` shims, cgroup resource isolation, and a single-process service watchdog that restarts crashed units with backoff while honouring manual `systemctl stop`.
- **Persistence (multipart Telegram backups):** every `BACKUP_INTERVAL` seconds the system snapshot (`/usr`, `/root`, `/home`, `/opt`, `/var/lib/apt`, `/var/lib/dpkg`, `/var/lib/tailscale`, `/etc`, excluding `resolv.conf`, `hostname`, `hosts`, caches, trash and apt lists) is packed (`tar` + `zstd`) and uploaded as **`<BACKUP_NAME>.tar.zst`**. Archives larger than `BACKUP_PART_BYTES` (default ~1.8 GiB, safely under Telegram's 2 GB per-file limit) are split into ordered `part001..partNNN` documents with a shared `gid` caption and reassembled on restore; `BACKUP_KEEP` keeps the newest complete backup groups. On boot the newest backup is downloaded and restored before desktop services start.
- **Legacy Ubuntu snapshot migration:** snapshots from pre-v5 images (v4.x Ubuntu/Openbox/noVNC) are detected automatically. On first Kali boot, `/root`, `/home`, `/opt` and the Tailscale node state are kept while the old Ubuntu `/usr`, `/etc`, dpkg/apt databases and Openbox/noVNC configs are discarded so Kali's clean base and XFCE defaults apply. Older backups remain in Telegram until a new Kali backup succeeds.
- **Commands inside the desktop terminal:** `backup-now`, `backup-status`, `sys-status`, or **Kali menu â†’ Kali Linux â†’ System Services â†’ Backup Now** (CLI works regardless).
- **CI:** GitHub Actions builds the full Kali image, runs runtime/Kali XFCE/tool checks, KasmVNC login + asset + WebSocket probe, multipart backup + restore round-trip (forced 32 MiB parts), and a legacy Ubuntu snapshot migration test, then pushes `ghcr.io/<owner>/ubuntu-novnc-gdrive:latest`.

## Environment variables

| Variable | Required | Default | Meaning |
|---|---|---|---|
| `TELEGRAM_API_ID` | yes | â€” | Application `api_id` from https://my.telegram.org â†’ API development tools |
| `TELEGRAM_API_HASH` | yes | â€” | `api_hash` from the same page |
| `TELEGRAM_SESSION` | yes | â€” | Telethon `StringSession` for the Telegram user account (one session per running app recommended) |
| `TELEGRAM_CHAT` | yes | `me` | Target chat: numeric id (e.g. `-1001234567890`), `@username`, `me` (Saved Messages), or exact dialog title |
| `BACKUP_NAME` | no | `default` | Logical backup name â†’ stored as `<BACKUP_NAME>.tar.zst` (or `.partNNN` for multipart) |
| `BACKUP_INTERVAL` | no | `10800` | Seconds between automatic backups |
| `BACKUP_KEEP` | no | `1` | Number of newest complete backup groups kept per `BACKUP_NAME` |
| `BACKUP_PART_BYTES` | no | `1887436800` (1.8 GiB) | Max size per Telegram document before splitting into parts; keep below 2,000,000,000 for non-Premium accounts |
| `TELEGRAM_TEST_DIR` | CI only | â€” | Use a local directory instead of Telegram (local backend also supports multipart and restore) |
| `VNC_PASSWORD` | no | `ubuntu1234` (warned) | KasmVNC web login / Port Router / Port Gateway password |
| `VNC_RESOLUTION`, `VNC_FPS` | no | `1280x720`, `30` | KasmVNC desktop size and max frame rate (use e.g. `1024x576`, `24` for slow links) |
| `PORT` | no | `6080` | Public web desktop port |
| `ISOLATE_RESOURCES` | no | `true` | Enable libcgroup LD_PRELOAD isolation |
| `TAILSCALE_API_KEY`, `TAILSCALE_AUTHKEY`, `TAILSCALE_HOSTNAME`, `TAILSCALE_FUNNEL` | no | â€” | Tailscale VPN / Funnel configuration |
| `TZ` | no | â€” | Timezone (e.g. `Africa/Cairo`) |

Secrets are written once at boot to `/run/secrets/*` (mode `600`) and removed from the process environment before any desktop/service process starts. `/run/secrets/auth.json` holds the login password + cookie signing secret for `desktop-auth`; `/run/secrets/kasmpasswd` holds KasmVNC's random internal backend credential.

## Connecting

1. Open the app URL (e.g. `https://my-deskitop-â€¦cranl.net/`).
2. You are redirected to `/_kasm/` and then `/login`. Enter `VNC_PASSWORD`.
3. The original Kali XFCE desktop opens (Whisker menu with all Kali tools, Kali panel/theme/wallpaper). The cookie lasts 30 days per browser; `/logout` clears it.
4. **Clipboard:** copy text on your device and paste inside the desktop (Ctrl+V), or copy inside the desktop and paste on your device. On Chromium browsers KasmVNC syncs clipboard directly (allow clipboard access when asked); otherwise open the KasmVNC **Clipboard** panel (Ø­Ø§ÙØ¸Ø©) to send/receive text manually. Clipboard modes are enabled in `config/kasmvnc/kasmvnc.yaml`.
5. Old `/_novnc/...` links automatically redirect to the new desktop.

## Kali desktop highlights

- Original **Kali XFCE** session (`startxfce4`, xfwm4, xfce4-panel, xfdesktop, xfsettingsd, Whisker menu, Thunar, QTerminal, xfce4-taskmanager, screenshooter, Kali themes and 2026 wallpapers). The Kali cubes wallpaper is applied explicitly for KasmVNC's `VNC-0` RandR monitor; screensaver/DPMS locking is disabled so KasmVNC sessions never blank or lock while away.
- **CPU-friendly encoding (v5.0.1):** KasmVNC software H.265/HEVC video streaming is disabled server-side (`encoding.video_streaming_mode.codec: none`) and the web client is pinned to the **JPEG/WEBP (Images)** stream mode with **WebP forced off** (JPEG only) via the browser bundle; KasmVNC also ignores client overrides of its server settings, so even a stale open tab cannot switch back to HEVC/WebP. Because Telegram snapshots persist `/usr`, the patched web bundle is refreshed and re-patched at boot/start as well. XFCE software compositing is disabled. This fixes the ~4 FPS stutter caused by software x265 encoding on the 2-vCPU container. Dynamic JPEG quality range is 4–7.
- Old Openbox/noVNC desktop launchers (pcmanfm/rofi/lxterminal) are removed on the first v5.0.1 boot so desktop icons no longer open missing programs; Kali apps are in the Whisker menu.
- `kali-linux-default` security toolset installed from Kali Rolling; `kali-tweaks` available in terminal/menu.
- English + Arabic keyboard layouts (`Alt+Shift` toggle), `autocutsel` clipboard bridge, unlocked default gnome-keyring for Secret Service apps.
- On first Kali boot, previous managed Openbox/noVNC/Adwaita overrides are removed so Kali's original XFCE look is not overridden; user files stay intact.

## Troubleshooting a connection

Run the built-in end-to-end probe inside the container:

```bash
/usr/bin/python3 /system-init/scripts/desktop-probe.py \
  --base-url http://127.0.0.1:6080/ \
  --auth-json /run/secrets/auth.json
```

It checks redirects, 3 rejected wrong passwords, cookie login, KasmVNC HTML + JS/CSS asset, authenticated `/websockify` upgrade (101) and unauthenticated WebSocket block. In CI the same probe runs before restore, after multipart restore, and after legacy Ubuntu snapshot migration.

## Telegram setup (one-time)

1. Open https://my.telegram.org â†’ **API development tools**, create an application, copy `api_id` / `api_hash`.
2. Create a **private channel** for backups and get its numeric chat id (`-100â€¦`), or use Saved Messages with `TELEGRAM_CHAT=me`.
3. Generate a user session inside a container terminal:
   ```bash
   python3 /system-init/scripts/telegram-login.py send <api_id> <api_hash> +20xxxxxxxxxx
   python3 /system-init/scripts/telegram-login.py sign <code> ['<2fa-password>']
   ```
   Use the printed `SESSION=â€¦` as `TELEGRAM_SESSION` (one session per running app).
4. Set the variables on the app and deploy/restart.

## Persistence lifecycle

1. **Boot:** `entrypoint.sh` writes `/run/secrets/telegram.env`, unsets secrets, runs `telegram-persist.sh restore` (downloads newest backup group, concatenates multipart parts, extracts to `/persist`), migrates legacy Ubuntu snapshots if needed, switches persistent dirs into place, regenerates auth secrets and starts services.
2. **Runtime:** `telegram-backup.service` runs `telegram-persist.sh daemon`; `backup` archives `/usr`, `/root`, `/home`, `/opt`, `/var/lib/apt`, `/var/lib/dpkg`, `/var/lib/tailscale`, `/etc` (+ `.image_version`), splits if larger than `BACKUP_PART_BYTES`, uploads all parts, and deletes older backup groups only after the new upload succeeds.
3. **Shutdown:** entrypoint cleanup stops the watchdog, performs a final best-effort backup, and stops services.

Status files: `/run/last_restore`, `/run/last_backup`. Helpers: `/usr/local/bin/backup-now`, `/usr/local/bin/backup-status`.

## Files

| Path | Purpose |
|---|---|
| `Dockerfile` | Kali Rolling base: `apt full-upgrade`, `kali-desktop-xfce`, `kali-linux-default`, KasmVNC 1.5.2 Kali deb, Node.js 26 LTS, Python 3 + Telethon/cryptg, Tailscale, systemd simulator |
| `docs/ROADMAP_v4.x.md` | Development roadmap and operational notes |
| `scripts/entrypoint.sh` | Secrets, restore, legacy Ubuntuâ†’Kali migration, persistent-dir switch, auth generation, service startup, shutdown backup |
| `scripts/xstartup` | Original Kali XFCE session (`startxfce4`) with keyring unlock, clipboard bridge, keyboard layouts and first-boot cleanup of old overrides |
| `scripts/start-kasmvnc.sh` | Renders managed KasmVNC config (resolution/FPS), copies xstartup/.kasmpasswd, launches KasmVNC on `:1` |
| `scripts/fix-desktop-runtime.sh` | Repairs stale TigerVNC `/usr/bin/Xvnc` / `vncpasswd` binaries and legacy units from old snapshots |
| `scripts/desktop_auth.py` | Cookie-session login gate (`/login`, `/verify`, `/logout`, `/healthz`) on `127.0.0.1:6084` |
| `scripts/telegram-persist.sh` / `scripts/telegram_persist.py` | tar+zstd backup, multipart upload/download/restore, group-aware retention, `TELEGRAM_TEST_DIR` backend |
| `scripts/service-watchdog.py`, `scripts/systemctl-wrapper`, `systemd/systemd_shim.py` | Watchdog and fast simulated systemd |
| `tools/desktop_probe.py` | End-to-end login + asset + WebSocket probe |
| `config/kasmvnc/kasmvnc.yaml` | KasmVNC config (encoding, video mode, clipboard, auth file, websocket port) |
| `config/auth/login.html` | Dark Arabic/English login page |
| `.github/workflows/docker-publish.yml` | Build + Kali/KasmVNC/multipart/legacy-migration smoke tests + push to GHCR |

