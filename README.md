# ubuntu-novnc-gdrive — Ubuntu 24.04 noVNC desktop with Telegram persistence

Lightweight **Ubuntu 24.04 Minimal** cloud desktop for CranL apps, with full-system persistence stored in **Telegram** over MTProto (Telethon).

- **Desktop (v4.1.3):** TigerVNC + noVNC **v1.7.0** behind Nginx gateway, Openbox with a custom **Novnc-Dark** theme, tint2 top panel, pcmanfm desktop with a lightweight generated wallpaper, rofi launcher, lxterminal (Catppuccin palette), Breeze Dark icons, Inter UI font, scrot screenshots.
- **VNC performance & reliability (v4.1.3):** noVNC static assets are served directly by Nginx with **gzip + 24h browser cache** (websockify only relays the WebSocket), single Nginx worker matching container limits, **TigerVNC blacklisting disabled** (`-UseBlacklist=0`) so the localhost websockify proxy can never lock out clients after failed/aborted logins, **shared sessions** (`-AlwaysShared=1`) so phone + desktop clients do not kick each other, framebuffer comparison enabled (`-CompareFB=2`), and tuned defaults (30 FPS, quality 5, compression 5). **Browser connection fix (v4.1.2+):** noVNC 1.7 resolves the `path` query relative to `/_novnc/v17/vnc.html`, so links now use `path=../websockify` to reach `/_novnc/websockify` (the older `path=_novnc/websockify` resolved to a 404 `/_novnc/v17/_novnc/websockify`); `/_novnc/v17/websockify` is proxied as a fallback, and the legacy `/_novnc/v17/_novnc/websockify` path is also relayed so stale tabs or bookmarks recover. `package.json` is retained so the UI version fetch does not 404. The conflicting distro `nginx.service` and host-only `e2scrub_reap.service` are disabled on boot, so no bind errors or pointless units run. Desktop shell stderr goes to `/var/log/desktop-shell.log`, with AT-SPI warnings suppressed via `NO_AT_BRIDGE=1`.
- **Runtimes:** **Node.js v26.15.1 LTS** (`node`, `npm`, `npx`) and **Python 3.15** as the default user-facing `python3`/`pip3`; the system `/usr/bin/python3` (3.12) is kept for apt packages and the persistence helper. Telethon is available for both interpreters, and `python3 -m venv` works.
- **VPN:** userspace Tailscale client/daemon with optional Funnel.
- **System simulation:** fast custom `systemctl`/`systemctl --user` wrapper backed by `systemd_shim` (systemctl3-core is only used as a fallback for rare subcommands), lightweight `journalctl`, `loginctl`/`busctl` shims, cgroup resource isolation, and a single-process service watchdog that restarts crashed units with backoff while honouring manual `systemctl stop`.
- **Persistence:** every `BACKUP_INTERVAL` seconds the system snapshot (`/usr`, `/root`, `/home`, `/opt`, `/var/lib/apt`, `/var/lib/dpkg`, `/var/lib/tailscale`, `/etc`, excluding `resolv.conf`, `hostname`, `hosts` and regenerable caches such as `/root/.cache`, `/root/.npm`, trash, and `apt` lists) is packed (`tar` + `zstd`) and uploaded as **`<BACKUP_NAME>.tar.zst`** to a Telegram chat (private channel, group or Saved Messages). On boot the newest matching archive is downloaded from Telegram and restored before desktop services start — backups up to **2 GB per archive** (4 GB with Telegram Premium).
- **Backup retention:** `BACKUP_KEEP` (default `1`) controls how many newest archives are kept per `BACKUP_NAME`; older messages are deleted only after a new upload succeeds.
- **Commands inside the desktop terminal:** `backup-now`, `backup-status`, `sys-status`, or Openbox menu → **Backup Now (Telegram)**.
- **CI:** GitHub Actions builds the image, simulates Telegram storage with a local directory (`TELEGRAM_TEST_DIR`), runs runtime/UI/systemd/watchdog checks plus a backup/restore round-trip smoke test, then pushes `ghcr.io/<owner>/ubuntu-novnc-gdrive:latest`.

## Environment variables

| Variable | Required | Default | Meaning |
|---|---|---|---|
| `TELEGRAM_API_ID` | yes | — | Application `api_id` from https://my.telegram.org → API development tools |
| `TELEGRAM_API_HASH` | yes | — | Application `api_hash` from the same page |
| `TELEGRAM_SESSION` | yes | — | Telethon `StringSession` for the Telegram user account (one session per running app recommended) |
| `TELEGRAM_CHAT` | yes | `me` | Target chat: numeric id (e.g. `-1001234567890`), `@username`, `me` (Saved Messages), or exact dialog title |
| `BACKUP_NAME` | no | `default` | Logical backup name → stored as `<BACKUP_NAME>.tar.zst` |
| `BACKUP_INTERVAL` | no | `10800` | Seconds between automatic backups |
| `BACKUP_KEEP` | no | `1` | Number of newest backups kept per `BACKUP_NAME` |
| `TELEGRAM_TEST_DIR` | CI only | — | Use a local directory instead of Telegram (simulates the chat) |
| `VNC_PASSWORD` | no | `ubuntu1234` (warned) | noVNC / Port Gateway password |
| `VNC_RESOLUTION`, `VNC_FPS`, `VNC_QUALITY`, `VNC_COMPRESSION`, `VNC_RESIZE` | no | `1280x720`, `30`, `5`, `5`, `scale` | VNC tuning (lower quality/compression = less bandwidth; raise `VNC_COMPRESSION` for slow mobile links) |
| `PORT` | no | `6080` | Public noVNC port |
| `ISOLATE_RESOURCES` | no | `true` | Enable libcgroup LD_PRELOAD isolation |
| `TAILSCALE_API_KEY`, `TAILSCALE_AUTHKEY`, `TAILSCALE_HOSTNAME`, `TAILSCALE_FUNNEL` | no | — | Tailscale VPN / Funnel configuration |
| `TZ` | no | — | Timezone (e.g. `Africa/Cairo`) |

Secrets are written once at boot to `/run/secrets/telegram.env` (mode `600`) and removed from the process environment before any desktop/service process starts.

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

Managed desktop configs are versioned (`/root/.config/.novnc-ui-version`, currently `v4.1.1`) and refreshed automatically when the config schema changes while keeping user files in `/root` intact. Image releases use `/system-init/.image_version` independently.

## Troubleshooting a connection

Run the built-in end-to-end probe inside the container (works with the real redirect, WebSocket, VncAuth, wrong-password attempts, and two shared clients):

```bash
/usr/bin/python3 /system-init/scripts/rfb-ws-probe.py \
  --root-url http://127.0.0.1:6080/ \
  --vncpasswd-file /run/secrets/vncpasswd
```

It prints a JSON object with `"ok": true`, framebuffer size, rejected bad attempts, and shared client count. In CI the same probe runs with `--password citestpass --bad-attempts 5 --clients 2` before and after the Telegram restore round-trip.

## VNC performance notes

- noVNC is served from `/_novnc/v17/` directly by Nginx (`alias /system-init/novnc/`) with gzip and `Cache-Control: public, max-age=86400`; websockify (`127.0.0.1:6081`) only handles the WebSocket relay. Nginx runs a single worker (`worker_processes 1`) to match the 1–2 vCPU container quota instead of spawning one per host CPU.
- TigerVNC runs shared (`-AlwaysShared=1`), with pixel comparison (`-CompareFB=2`) and without IP blacklisting (`-UseBlacklist=0`). Blacklisting is intentionally disabled because every client reaches Xvnc through the local websockify proxy (source `127.0.0.1`), so a few aborted/unauthenticated attempts — e.g. closing the page before entering the password — would otherwise lock out every device for 10+ minutes.
- Defaults are `VNC_FPS=30`, `VNC_QUALITY=5`, `VNC_COMPRESSION=5`. On very slow mobile links you can lower quality to 4–5 or raise compression to 6–7 per app.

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
| `Dockerfile` | Ubuntu 24.04 image: desktop stack, Node.js 26 LTS, Python 3.15, Telethon, Tailscale, noVNC 1.7.0, `rfb-ws-probe.py`, theme assets, systemd simulator |
| `docs/ROADMAP_v4.x.md` | v4.x development roadmap: verified baseline, metrics, v4.2 fast restore/backup v2, v4.3 Control Center/security, v4.4 CI/observability |
| `scripts/entrypoint.sh` | Secret isolation, restore, persistent-dir migration, service startup, shutdown backup |
| `scripts/xstartup` | Openbox session, versioned config migration, keyring unlock, auto-respawning pcmanfm/tint2 |
| `scripts/systemctl-wrapper` | Fast system + user `systemctl` implementation over `systemd_shim` (with core fallback) |
| `scripts/service-watchdog.py` | Single-process supervisor restarting crashed units with backoff, respecting manual stops |
| `scripts/journalctl` | Lightweight log viewer for simulated service logs |
| `systemd/systemd_shim.py` | Unit state, process supervision state, D-Bus property simulator |
| `scripts/telegram-persist.sh` | Backup/restore/daemon/status shell orchestration (tar+zstd, flock, excludes, retention) |
| `scripts/telegram_persist.py` | Telethon backend: upload/download/info, chat resolution, retention cleanup, `TELEGRAM_TEST_DIR` mode |
| `tools/telegram-login.py` | Interactive two-step StringSession generator |
| `config/themes/Novnc-Dark/` | Custom Openbox theme |
| `config/openbox/`, `config/tint2/`, `config/rofi/`, `config/gtk/`, `config/pcmanfm/`, `config/lxterminal/` | Managed desktop configuration |
| `config/wallpaper/novnc-dark.png` | Lightweight generated wallpaper (~52 KB) |
| `.github/workflows/docker-publish.yml` | Build + CI smoke tests (runtimes, UI, systemd/watchdog, backup/restore round-trip) + push to GHCR |
