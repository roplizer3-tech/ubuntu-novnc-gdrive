# ubuntu-novnc-gdrive — Ubuntu 24.04 noVNC desktop with Telegram persistence

Lightweight **Ubuntu 24.04 Minimal** cloud desktop for CranL apps, with full-system persistence stored in a **private Telegram channel** over MTProto (Telethon).

- **Desktop:** TigerVNC + noVNC behind Nginx with HTTP Basic Auth, Openbox, tint2, pcmanfm, rofi, lxterminal
- **VPN:** userspace Tailscale client/daemon with optional Funnel
- **System simulation:** docker-systemctl-replacement + custom shims for systemctl/loginctl/busctl/journalctl and cgroup resource isolation
- **Persistence:** every `BACKUP_INTERVAL` seconds the system snapshot (`/usr`, `/root`, `/home`, `/opt`, `/var/lib/apt`, `/var/lib/dpkg`, `/var/lib/tailscale`, `/etc`, excluding `resolv.conf`, `hostname`, `hosts`) is packed (`tar` + `zstd`) and uploaded as **`<BACKUP_NAME>.tar.zst`** to a Telegram chat (private channel, group or Saved Messages). On boot the newest matching archive is downloaded from Telegram and restored before desktop services start — reaching up to **2 GB per archive** (4 GB with Telegram Premium) on a normal user account.
- **One active backup per app:** after a new upload succeeds, older backup messages for the same `BACKUP_NAME` in the target chat are deleted.
- **Commands inside the desktop terminal:** `backup-now`, `backup-status`, `sys-status`, or Openbox menu → **Backup Now (Telegram)**.
- **CI:** GitHub Actions builds the image, simulates Telegram storage with a local directory (`TELEGRAM_TEST_DIR`), runs backup/restore round-trip smoke tests, then pushes `ghcr.io/<owner>/ubuntu-novnc-gdrive:latest`.

## Environment variables

| Variable | Required | Default | Meaning |
|---|---|---|---|
| `TELEGRAM_API_ID` | yes | — | Application `api_id` from https://my.telegram.org → API development tools |
| `TELEGRAM_API_HASH` | yes | — | Application `api_hash` from the same page |
| `TELEGRAM_SESSION` | yes | — | Telethon `StringSession` for the Telegram user account (one session per running app recommended) |
| `TELEGRAM_CHAT` | yes | `me` | Target chat: numeric id (e.g. `-1001234567890`), `@username`, `me` (Saved Messages), or exact dialog title |
| `BACKUP_NAME` | no | `default` | Logical backup name → stored as `<BACKUP_NAME>.tar.zst` |
| `BACKUP_INTERVAL` | no | `10800` | Seconds between automatic backups |
| `TELEGRAM_TEST_DIR` | CI only | — | Use a local directory instead of Telegram (simulates the chat) |
| `VNC_PASSWORD` | no | `ubuntu1234` (warned) | noVNC / Port Gateway password |
| `VNC_RESOLUTION`, `VNC_FPS`, `VNC_QUALITY`, `VNC_COMPRESSION`, `VNC_RESIZE` | no | `1280x720`, `30`, `6`, `2`, `scale` | VNC tuning |
| `PORT` | no | `6080` | Public noVNC port |
| `ISOLATE_RESOURCES` | no | `true` | Enable libcgroup LD_PRELOAD isolation |
| `TAILSCALE_API_KEY`, `TAILSCALE_AUTHKEY`, `TAILSCALE_HOSTNAME`, `TAILSCALE_FUNNEL` | no | — | Tailscale VPN / Funnel configuration |
| `TZ` | no | — | Timezone (e.g. `Africa/Cairo`) |

Secrets are written once at boot to `/run/secrets/telegram.env` (mode `600`) and removed from the process environment before any desktop/service process starts.

## Telegram setup (one-time)

1. Open https://my.telegram.org → **API development tools**, create an application, and copy its `api_id` / `api_hash`.
2. Create a **private channel** for backups (e.g. `ubuntu-desktop-backups`) and get its numeric chat id (`-100…`). You can also use `Saved Messages` with `TELEGRAM_CHAT=me`.
3. Inside a container/desktop terminal with Telethon installed, generate a user session:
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
   - then the existing entrypoint logic moves/symlinks `/persist/*` into place (`SAME_FS=true` on plain containers → real directories; separate `/persist` volume → symlinked).
   - If no backup exists (exit code 3) or Telegram is unreachable, the container continues with a fresh state.
2. **Runtime:** `telegram-backup.service` runs `telegram-persist.sh daemon`; every `BACKUP_INTERVAL` seconds `backup` archives the system to `/tmp` and uploads it through Telethon, then updates `/run/last_backup`.
3. **Shutdown:** entrypoint cleanup performs a final best-effort backup.

Status files: `/run/last_restore`, `/run/last_backup`. Helper commands: `/usr/local/bin/backup-now`, `/usr/local/bin/backup-status`.

## Files

| Path | Purpose |
|---|---|
| `scripts/telegram-persist.sh` | backup/restore/daemon/status shell orchestration (tar+zstd, flock, status files) |
| `scripts/telegram_persist.py` | Telethon backend: upload/download/info, chat resolution, old-backup cleanup, `TELEGRAM_TEST_DIR` mode |
| `tools/telegram-login.py` | Interactive two-step StringSession generator (also installed at `/system-init/scripts/telegram-login.py`) |
| `systemd/units/telegram-backup.service` | Simulated systemd unit running the daemon |
| `scripts/entrypoint.sh` | Secret isolation, restore, startup and watchdog |
| `.github/workflows/docker-publish.yml` | Build + CI smoke tests (including backup/restore round-trip) + push to GHCR |
