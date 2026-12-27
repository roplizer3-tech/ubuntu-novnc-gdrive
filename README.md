# ubuntu-novnc-gdrive — Ubuntu 24.04 KasmVNC cloud desktop with Telegram persistence

Lightweight **Ubuntu 24.04 Minimal** cloud desktop for CranL apps, with full-system persistence stored in **Telegram** over MTProto (Telethon).

- **Desktop (v4.2.0):** **KasmVNC 1.5.2** web desktop behind the Nginx gateway, Openbox with a custom **Novnc-Dark** theme, tint2 top panel, pcmanfm desktop with a lightweight generated wallpaper, rofi launcher, lxterminal (Catppuccin palette), Breeze Dark icons, Inter UI font, scrot screenshots.
- **Faster web desktop + direct clipboard (v4.2.0):** KasmVNC replaces TigerVNC + noVNC + websockify with a single modern web desktop server: dynamic WebP/JPEG encoding, video mode, client-side quality settings, built-in WebSocket, mobile/touch support, and **seamless clipboard** (text, HTML and images on Chromium-based browsers) plus a clipboard panel on every browser. **Browser login:** opening the app URL redirects to `/_kasm/` and a dark login page; enter the same `VNC_PASSWORD` used for Port Router. A signed HttpOnly cookie (`desktop_session`, 30 days) keeps you logged in. The password is verified by `desktop-auth`; Nginx injects a random internal BasicAuth header for KasmVNC so KasmVNC's own 6+ character prompt is never shown. Old `/_novnc/...` links redirect to `/_kasm/`.
- **Runtimes:** **Node.js v26.15.1 LTS** (`node`, `npm`, `npx`) and **Python 3.15** as the default user-facing `python3`/`pip3`; the system `/usr/bin/python3` (3.12) is kept for apt packages and the persistence helper. Telethon is available for both interpreters, and `python3 -m venv` works.
- **VPN:** userspace Tailscale client/daemon with optional Funnel.
- **System simulation:** fast custom `systemctl`/`systemctl --user` wrapper backed by `systemd_shim` (systemctl3-core is only used as a fallback for rare subcommands), lightweight `journalctl`, `loginctl`/`busctl` shims, cgroup resource isolation, and a single-process service watchdog that restarts crashed units with backoff while honouring manual `systemctl stop`.
- **Persistence:** every `BACKUP_INTERVAL` seconds the system snapshot (`/usr`, `/root`, `/home`, `/opt`, `/var/lib/apt`, `/var/lib/dpkg`, `/var/lib/tailscale`, `/etc`, excluding `resolv.conf`, `hostname`, `hosts` and regenerable caches such as `/root/.cache`, `/root/.npm`, trash, and `apt` lists) is packed (`tar` + `zstd`) and uploaded as **`<BACKUP_NAME>.tar.zst`** to a Telegram chat (private channel, group or Saved Messages). On boot the newest matching archive is downloaded from Telegram and restored before desktop services start — backups up to **2 GB per archive** (4 GB with Telegram Premium).
- **Backup retention:** `BACKUP_KEEP` (default `1`) controls how many newest archives are kept per `BACKUP_NAME`; older messages are deleted only after a new upload succeeds.
- **Commands inside the desktop terminal:** `backup-now`, `backup-status`, `sys-status`, or Openbox menu → **Backup Now (Telegram)**.
- **CI:** GitHub Actions builds the image, simulates Telegram storage with a local directory (`TELEGRAM_TEST_DIR`), runs runtime/UI/systemd/watchdog checks, KasmVNC login + asset + WebSocket probe, and a backup/restore round-trip, then pushes `ghcr.io/<owner>/ubuntu-novnc-gdrive:latest`.

## Environment variables

| Variable | Required | Default | Meaning |
|---|---|---|---|
| `TELEGRAM_API_ID` | yes | — | Application `api_id` from https://my.telegram.org → API development tools |
| `TELEGRAM_API_HASH` | yes | — | `api_hash` from the same page |
| `TELEGRAM_SESSION` | yes | — | Telethon `StringSession` for the Telegram user account (one session per running app recommended) |
| `TELEGRAM_CHAT` | yes | `me` | Target chat: numeric id (e.g. `-1001234567890`), `@username`, `me` (Saved Messages), or exact dialog title |
| `BACKUP_NAME` | no | `default` | Logical backup name → stored as `<BACKUP_NAME>.tar.zst` |
| `BACKUP_INTERVAL` | no | `10800` | Seconds between automatic backups |
| `BACKUP_KEEP` | no | `1` | Number of newest backups kept per `BACKUP_NAME` |
| `TELEGRAM_TEST_DIR` | CI only | — | Use a local directory instead of Telegram (simulates the chat) |
| `VNC_PASSWORD` | no | `ubuntu1234` (warned) | KasmVNC web login / Port Router / Port Gateway password |
| `VNC_RESOLUTION`, `VNC_FPS` | no | `1280x720`, `30` | KasmVNC desktop size and max frame rate (use e.g. `1024x576`, `24` for slow links) |
| `PORT` | no | `6080` | Public web desktop port |
| `ISOLATE_RESOURCES` | no | `true` | Enable libcgroup LD_PRELOAD isolation |
| `TAILSCALE_API_KEY`, `TAILSCALE_AUTHKEY`, `TAILSCALE_HOSTNAME`, `TAILSCALE_FUNNEL` | no | — | Tailscale VPN / Funnel configuration |
| `TZ` | no | — | Timezone (e.g. `Africa/Cairo`) |

Secrets are written once at boot to `/run/secrets/*` (mode `600`) and removed from the process environment before any desktop/service process starts. `/run/secrets/auth.json` holds the login password + cookie signing secret for `desktop-auth`; `/run/secrets/kasmpasswd` holds KasmVNC's random internal backend credential.

## Connecting

1. Open the app URL (e.g. `https://my-deskitop-…cranl.net/`).
2. You are redirected to `/_kasm/` and then `/login`. Enter `VNC_PASSWORD`.
3. The KasmVNC desktop opens. The cookie lasts 30 days per browser; `/logout` clears it.
4. **Clipboard:** copy text on your device and paste into the desktop (Ctrl+V) and copy inside the desktop to paste on your device. On Chromium browsers KasmVNC syncs clipboard directly (allow clipboard access when the browser asks), otherwise open the KasmVNC **Clipboard** panel (حافظة) to paste/send text manually. Clipboard modes are enabled in `config/kasmvnc/kasmvnc.yaml` (`data_loss_prevention.clipboard`).
5. If you still have an old `/_novnc/...` bookmark or tab, it redirects to the new desktop.

## Desktop shortcuts

| Shortcut | Action |
|---|---|
| `Alt+Space` / `Super+Space` | rofi application launcher |
| `Super+D` | rofi run dialog |
| `Ctrl+Alt+T` / `Super+Enter` | Terminal |
| `Super+E` | Files |
| `Print` | Screenshot to `~/Desktop` |
| `Super+1` / `Super+2` | Switch desktop (Main / Work) |
| `Super+Left/Right/Up/Down` | Snap left/right, maximize, unmaximize |
| `Alt+Tab`, `Alt+F4` | Window switcher, close window |

Managed desktop configs are versioned (`/root/.config/.novnc-ui-version`, currently `v4.2.0`) and refreshed automatically when the config schema changes while keeping user files in `/root` intact. Image releases use `/system-init/.image_version` independently.

## Troubleshooting a connection

Run the built-in end-to-end probe inside the container (real redirect, login gate, wrong-password rejections, cookie login, KasmVNC HTML + static asset, authenticated `/websockify` upgrade, unauthenticated WebSocket block):

```bash
/usr/bin/python3 /system-init/scripts/desktop-probe.py \
  --base-url http://127.0.0.1:6080/ \
  --auth-json /run/secrets/auth.json
```


It prints a JSON object with `"ok": true` (plus `ws_upgrade: 101`, `unauth_ws_blocked: true`). In CI the same probe runs with `--password citestpass --bad-attempts 3` before and after the Telegram restore round-trip.

## Performance and clipboard notes

- KasmVNC serves its own web client at `/_kasm/` and its WebSocket at `/websockify`; Nginx runs a single worker (`worker_processes 1`) and proxies both with cookie auth + internal BasicAuth injection.
- Defaults: `VNC_FPS=30`, dynamic WebP/JPEG quality with video mode enabled for fast-changing regions, clipboard client→server and server→client enabled with text/HTML/PNG mimetypes.
- Through the CranL HTTPS proxy only the WebSocket transport is used (not KasmVNC's optional WebRTC UDP); on slow links lower the desktop size (`VNC_RESOLUTION=1024x576` or `960x540`) and/or frame rate (`VNC_FPS=20`) in the app env and rebuild/restart.
- The old TigerVNC/noVNC units, scripts and routes are removed at boot (`entrypoint.sh`) so restored snapshots from v4.1.x cannot conflict with KasmVNC.

## Telegram setup (one-time)

1. Open https://my.telegram.org → **API development tools**, create an application, and copy its `api_id` / `api_hash`.
2. Create a **private channel** for backups (e.g. `ubuntu-desktop-backups`) and get its numeric chat id (`-100…`). You can also use `Saved Messages` with `TELEGRAM_CHAT=me`.
3. Inside a container/desktop terminal, generate a user session:
   ```bash
   python3 /system-init/scripts/telegram-login.py send <api_id> <api_hash> +20xxxxxxxxxx
   # read the login code inside the Telegram app, then:
   python3 /system-init/scripts/telegram-login.py sign <code> ['<2fa-password>']
   ```
   The second command prints `SESSION=…`; use it as `TELEGRAM_SESSION`.
   Run this once per app (each app gets its own session/auth key).
4. Set the variables on the app and deploy/restart.

## Persistence lifecycle

1. **Boot:** `entrypoint.sh` writes `/run/secrets/telegram.env`, unsets the secrets, then runs `telegram-persist.sh restore`:
   - downloads `<BACKUP_NAME>.tar.zst` (newest message with the `tgbackup <BACKUP_NAME>` caption marker or matching filename) to `/tmp`,
   - extracts it into `/persist`,
   - then moves/symlinks `/persist/*` into place (`SAME_FS=true` on plain containers → real directories; separate `/persist` volume → symlinked).
   - If no backup exists (exit code 3) or Telegram is unreachable, the container continues with a fresh state.
2. **Runtime:** `telegram-backup.service` runs `telegram-persist.sh daemon`; every `BACKUP_INTERVAL` seconds `backup` archives the system to `/tmp` and uploads it through Telethon, then updates `/run/last_backup`.
3. **Shutdown:** entrypoint cleanup stops the watchdog, performs a final best-effort backup, and stops services.

Status files: `/run/last_restore`, `/run/last_backup`. Helper commands: `/usr/local/bin/backup-now`, `/usr/local/bin/backup-status`.

## Files

| Path | Purpose |
|---|---|
| `Dockerfile` | Ubuntu 24.04 image: desktop stack, KasmVNC 1.5.2, Node.js 26 LTS, Python 3.15, Telethon, Tailscale, theme assets, systemd simulator |
| `docs/ROADMAP_v4.x.md` | v4.x development roadmap: baseline, metrics, fast restore/backup v2, security/observability |
| `scripts/entrypoint.sh` | Secret isolation, restore, persistent-dir migration, login/KasmVNC auth generation, service startup, shutdown backup |
| `scripts/start-kasmvnc.sh` | Renders managed KasmVNC config + xstartup, launches KasmVNC on display `:1` (websocket `127.0.0.1:6801`) |
| `scripts/desktop_auth.py` | Cookie-session login gate (`/login`, `/verify`, `/logout`, `/healthz`) on `127.0.0.1:6084` |
| `scripts/start-desktop-auth.sh` | Launches `desktop_auth.py` without app secrets in its environment |
| `scripts/xstartup` | Openbox session, versioned config migration, keyring unlock, autocutsel, auto-respawning pcmanfm/tint2 |
| `scripts/systemctl-wrapper` | Fast system + user `systemctl` implementation over `systemd_shim` (with core fallback) |
| `scripts/service-watchdog.py` | Single-process supervisor restarting crashed units with backoff, respecting manual stops |
| `scripts/journalctl` | Lightweight log viewer for simulated service logs |
| `systemd/systemd_shim.py` | Unit state, process supervision state, D-Bus property simulator |
| `scripts/telegram-persist.sh` | Backup/restore/daemon/status shell orchestration (tar+zstd, flock, excludes, retention) |
| `scripts/telegram_persist.py` | Telethon backend: upload/download/info, chat resolution, retention cleanup, `TELEGRAM_TEST_DIR` mode |
| `tools/telegram-login.py` | Interactive two-step StringSession generator |
| `tools/desktop_probe.py` | End-to-end login + asset + WebSocket probe (CI and live diagnostics) |
| `config/kasmvnc/kasmvnc.yaml` | Managed KasmVNC config (resolution, FPS, encoding, clipboard, auth file, HTTP dir) |
| `config/auth/login.html` | Dark Arabic/English login page |
| `config/themes/Novnc-Dark/` | Custom Openbox theme |
| `config/openbox/`, `config/tint2/`, `config/rofi/`, `config/gtk/`, `config/pcmanfm/`, `config/lxterminal/` | Managed desktop configuration |
| `config/wallpaper/novnc-dark.png` | Lightweight generated wallpaper (~52 KB) |
| `.github/workflows/docker-publish.yml` | Build + CI smoke tests (runtimes, UI, KasmVNC probe, systemd/watchdog, backup/restore round-trip) + push to GHCR |
