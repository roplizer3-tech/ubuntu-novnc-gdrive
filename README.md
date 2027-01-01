# ubuntu-novnc-gdrive — Kali Linux Rolling XFCE cloud desktop with vdesk + Telegram persistence

Full **Kali Linux Rolling** cloud desktop for CranL apps, with the official **Kali XFCE desktop (original Kali theme, panel, menu and wallpapers)**, the **kali-linux-default** toolset, the in-house **vdesk** web desktop (H.264 over WebSocket + browser WebCodecs, no VNC), and full-system persistence stored in **Telegram** over MTProto (Telethon).

- **OS (v6.0.0-vdesk):** latest **Kali Linux Rolling** (`kalilinux/kali-rolling`, `apt full-upgrade` at build time), **Kali XFCE** desktop (`kali-desktop-xfce`, `kali-themes-common`, `kali-wallpapers-2026`, `kali-menu`, `kali-tweaks`) and the official **Kali default toolset** (`kali-linux-default`: nmap, Metasploit, sqlmap, hydra, john, hashcat, aircrack-ng, gobuster, dirb, nikto, wpscan, exploitdb/searchsploit, Burp Suite, Wireshark, zaproxy, etc.).
- **Web access (vdesk, protocol VDS1 — built in-house):** KasmVNC, TigerVNC and noVNC are gone. `Xvfb` renders the original Kali XFCE session at `VNC_RESOLUTION`; `vdesk-agent` (C, loopback-only on `127.0.0.1:6090`) captures the screen with **XShm + XDamage** (no work while the screen is static), converts BGRX→I420, encodes **H.264 Constrained Baseline with x264** (`zerolatency`, AVCC), and streams binary frames over a single **WebSocket** through the existing Nginx HTTPS port. The bundled dependency-free web client decodes with **WebCodecs `VideoDecoder`** onto a canvas, renders the real X cursor natively (XFixes), and sends pointer/keyboard input that the agent injects with **XTest** (shift-level aware, Unicode/Arabic characters work through a spare-keycode remap). No WebRTC/UDP/TURN, no external servers, no third-party JS.
- **Login:** opening the app URL redirects to `/desk/`; unauthenticated requests go to `/login` (password = `VNC_PASSWORD`). A signed 30-day HttpOnly cookie keeps you logged in; Nginx guards both `/desk/` and `/desk/ws` with `auth_request` (`desktop-auth` on `127.0.0.1:6084`). Old `/_kasm/...`, `/_novnc/...`, `/vnc.html` and `/websockify` links redirect to `/desk/`.
- **Runtimes:** **Node.js v26.15.1 LTS** (`node`, `npm`, `npx`) and Kali's latest **Python 3** with `pip`, `venv` and Telethon/cryptg preinstalled.
- **VPN:** userspace Tailscale client/daemon with optional Funnel.
- **System simulation:** fast custom `systemctl`/`systemctl --user` wrapper backed by `systemd_shim` (systemctl3-core is only a fallback), lightweight `journalctl`, `loginctl`/`busctl` shims, cgroup resource isolation, and a single-process service watchdog that restarts crashed units with backoff while honouring manual `systemctl stop`.
- **Persistence (full-system multipart Telegram backups, every 12 hours):** every `BACKUP_INTERVAL` seconds (default `43200` = 12 h) a full-system snapshot (`/usr`, `/root`, `/home`, `/opt`, `/etc`, `/srv`, `/boot`, `/var/lib`, `/var/log`, `/var/spool`, `/var/local`, `/var/opt`, `/var/mail`; excluding `resolv.conf`, `hostname`, `hosts`, root caches/trash and `/var/lib/apt/lists`; `/var/cache`, `/var/tmp`, `/run`, `/tmp`, `/system-init`, `/mnt`, `/media` mount points and pseudo filesystems are not archived) is packed (`tar` + `zstd`) with a `.backup_format=v2-full` marker and uploaded as **`<BACKUP_NAME>.tar.zst`**. Archives larger than `BACKUP_PART_BYTES` (default ~1.8 GiB, safely under Telegram's 2 GB per-file limit) are split into ordered `part001..partNNN` documents with a shared `gid` caption and reassembled on restore; `BACKUP_KEEP` keeps the newest complete backup groups. On boot the newest backup is downloaded and restored before desktop services start; pre-v2 archives (without the marker) are restored using the legacy directory layout.
- **Legacy snapshot migration:** snapshots from pre-v5 images (Ubuntu/Openbox/noVNC) keep `/root`, `/home`, `/opt` and Tailscale state while stale `/usr`, `/etc`, dpkg/apt and Openbox/noVNC configs are discarded. When a **v5 KasmVNC snapshot** is restored into the v6 image, boot-time cleanup (`fix-desktop-runtime.sh`) removes stale `kasmvnc.service`/`xvnc.service`/`novnc.service` units, KasmVNC credentials/nginx includes and `/usr/share/kasmvnc`, and regenerates the linker cache so the new `vdesk-agent` starts reliably. The XFCE UI stamp is bumped to `v6.0.0-vdesk`.
- **Commands inside the desktop terminal:** `backup-now`, `backup-status`, `sys-status`, or **Kali menu → Kali Linux → System Services → Backup Now** (CLI works regardless).
- **CI:** GitHub Actions builds the full Kali image (with Buildx GHA layer cache), compiles `vdesk-agent` in the builder stage, runs runtime/Kali XFCE/tool checks, an end-to-end **vdesk probe** (login gate, assets, `/desk/ws` → WELCOME, CONFIG with avcC, H.264 IDR keyframe, PING/PONG, unauthenticated and cross-origin rejection), multipart backup + restore round-trip (forced 32 MiB parts), and a legacy Ubuntu snapshot migration test, then pushes `ghcr.io/<owner>/ubuntu-novnc-gdrive:latest`. A fast `vdesk-check` workflow compiles the agent on Ubuntu and runs a real Xvfb protocol smoke test (`vdesk/tools/ws_smoke.py`).

## vdesk architecture (v6.0.0)

```
Browser (WebCodecs H.264) ── WSS /desk/ws ── Nginx (auth_request) ── 127.0.0.1:6090 vdesk-agent
     │  canvas + native cursor overlay                                       │  XShm capture + XDamage
     │  pointer / wheel / keyboard → INPUT frames                            │  BGRX → I420 → x264 (Baseline 60fps, AVCC)
     └─ /desk/ static client (index.html, app.js, style.css)                 │  XTest input injection; XFixes cursor
                                                                             ▼
                                                               Xvfb :1 (VNC_RESOLUTION, DAMAGE/SHM/XFIXES/XTEST)
                                                                             ▼
                                                               original Kali XFCE session (scripts/xstartup)
```

**VDS1 wire format** — every WebSocket binary message is one frame:
`[u8 type][u8 flags][u16 reserved][u32 payload_length][u32 seq]` (big-endian) + payload.

| Type | Dir | Payload |
|---|---|---|
| `0x01 WELCOME` | S→C | JSON `{"proto":1,"server":"vdesk","version":"6.0.0","session":"…","width":1280,"height":720,"fps":30}` |
| `0x02 CONFIG` | S→C | `[u16 w][u16 h][u8 fps][u8 codec=1(avc1)][u16 avcC_len][avcC description]` |
| `0x03 VIDEO` | S→C | raw AVCC (4-byte length-prefixed NAL units); flags `0x01 KEY` |
| `0x04 PONG` | S→C | echo of the 8-byte PING payload |
| `0x05 ERROR` | S→C | JSON `{"code":"…","message":"…"}` |
| `0x06 CURSOR` | S→C | `[u16 x][u16 y][u16 hot_x][u16 hot_y][u16 w][u16 h]` + optional premultiplied ARGB pixels; flag `0x01 HAS_IMAGE` |
| `0x07 PATCH` | S→C | `[u16 x][u16 y][u16 w][u16 h][u32 raw_len]` + `w*h` RGBA pixels (raw, or LZ4 block when flag `0x01 LZ4`); fast path for small XDamage regions, no H.264 involved |
| `0x10 HELLO` | C→S | JSON `{"proto":1,"name":"vdesk-web",…}` → server replies CONFIG + IDR |
| `0x11 INPUT` | C→S | kind 1 move `[u16 x][u16 y]`; kind 2 button `[u8 button][u8 down][u16 x][u16 y]`; kind 3 key `[u8 down][u16 rsv][u32 keysym]` |
| `0x12 KEYFRAME_REQ` | C→S | empty → next frame is IDR |
| `0x13 SET_QUALITY` | C→S | `[u8 crf]` (reserved) |
| `0x14 PING` | C→S | opaque 8 bytes → PONG |

**Agent behaviour ("Hybrid Smart" + "Turbo 60"):** event-driven `ppoll()` loop with up to 12 WebSocket clients (per-client keyframe resync when a slow client falls behind `HIGH_WATER`, hard drop at 4 MiB). XDamage **RawRectangles** are accumulated into a bounding box and total damaged area. While not in a video burst, a small change (bbox/area ≤ 24 Ki pixels) is captured with `XGetImage` only for that box, converted to RGBA, compressed with LZ4 (or sent raw if smaller; ≤ 32 KiB on the wire) and broadcast as `PATCH` — **no x264, no full-frame capture/convert**. Larger changes, new clients and `KEYFRAME_REQ` enter the **H.264 video burst** (forced IDR, discarding any pre-IDR pending frame) using the 60fps pipeline: `ultrafast` Baseline profile (`avc1.42…`, CAVLC, deblocking off), `zerolatency`, `bframes=0`, **frame threads=2** (one frame pipeline delay, drained by a duplicate P-frame when motion stops), CRF 22, VBV 6000 kbps, no periodic IDR (`VDESK_KEYINT=0`). After 200 ms without video frames the agent returns to patch mode; the next burst starts with a fresh IDR. Encoding/capturing is paced at sub-millisecond 60fps slots (`VNC_FPS=60`) and nothing runs while the screen is static. The loop drains Xlib-buffered events before `ppoll()`. BGRX→I420 uses an SSE2 path (BT.601 limited range, scalar tail); cursor motion is tracked from client input with a 2 Hz `XQueryPointer` resync instead of one synchronous query per frame. The 10s stats line reports video `frames/IDR`, `enc avg (cap/cvt/x264)`, and `patches` count/average ms. The browser client asks WebCodecs for hardware decoding (`prefer-hardware`, automatic software fallback, decode-queue limit of 8 frames), coalesces decoded video frames onto `requestAnimationFrame` (newest wins), and applies `PATCH` frames with a dependency-free LZ4 block decoder + `putImageData`, flushing any older pending `VideoFrame` first to preserve display order. Encoder tuning env vars: `VDESK_PRESET`, `VDESK_CRF`, `VDESK_MAXRATE_KBPS`, `VDESK_THREADS` (1 = synchronous, 2 = frame-threaded), `VDESK_KEYINT` (0 = on-demand IDR only).

**Nginx routes:** `/` → `/desk/`, `= /desk/ws` → `127.0.0.1:6090/ws` (WebSocket upgrade, buffering off, 86400 s timeouts, cookie auth), `/desk/` → static alias `/system-init/vdesk/web/`, legacy `/vnc.html`, `/_kasm/`, `/websockify`, `/_novnc/` → 302 `/desk/`, `/_proxy/` → port gateway (unchanged).

## Environment variables

| Variable | Required | Default | Meaning |
|---|---|---|---|
| `TELEGRAM_API_ID` | yes | — | Application `api_id` from https://my.telegram.org → API development tools |
| `TELEGRAM_API_HASH` | yes | — | `api_hash` from the same page |
| `TELEGRAM_SESSION` | yes | — | Telethon `StringSession` for the Telegram user account (one session per running app recommended) |
| `TELEGRAM_CHAT` | yes | `me` | Target chat: numeric id (e.g. `-1001234567890`), `@username`, `me` (Saved Messages), or exact dialog title |
| `BACKUP_NAME` | no | `default` | Logical backup name → stored as `<BACKUP_NAME>.tar.zst` (or `.partNNN` for multipart) |
| `BACKUP_INTERVAL` | no | `43200` | Seconds between automatic backups (default 12 hours) |
| `BACKUP_KEEP` | no | `1` | Number of newest complete backup groups kept per `BACKUP_NAME` |
| `BACKUP_PART_BYTES` | no | `1887436800` (1.8 GiB) | Max size per Telegram document before splitting into parts; keep below 2,000,000,000 for non-Premium accounts |
| `TELEGRAM_TEST_DIR` | CI only | — | Use a local directory instead of Telegram (local backend also supports multipart and restore) |
| `VNC_PASSWORD` | no | `ubuntu1234` (warned) | Web desktop login / Port Router / Port Gateway password |
| `VNC_RESOLUTION`, `VNC_FPS` | no | `1280x720`, `60` | Xvfb desktop size and max capture/encode rate (e.g. `1024x576`, `30` for slow links) |
| `PORT` | no | `6080` | Public web desktop port |
| `ISOLATE_RESOURCES` | no | `true` | Enable libcgroup LD_PRELOAD isolation |
| `TAILSCALE_API_KEY`, `TAILSCALE_AUTHKEY`, `TAILSCALE_HOSTNAME`, `TAILSCALE_FUNNEL` | no | - | Tailscale VPN: tailnet HTTPS via `tailscale serve` always configured; `TAILSCALE_FUNNEL=true` also exposes public Funnel HTTPS. With `TAILSCALE_API_KEY`, stale offline devices named `TAILSCALE_HOSTNAME` are removed on boot and the node is renamed to that bare hostname (stable `https://<TAILSCALE_HOSTNAME>.<tailnet>.ts.net/` URL). |
| `TZ` | no | — | Timezone (e.g. `Africa/Cairo`) |

Secrets are written once at boot to `/run/secrets/*` (mode `600`) and removed from the process environment before any desktop/service process starts. `/run/secrets/auth.json` holds the login password + cookie signing secret for `desktop-auth`. Unlike v5, there is **no** KasmVNC backend password or nginx BasicAuth include any more.

## Connecting

1. Open the app URL — primary is the Tailscale HTTPS URL `https://<TAILSCALE_HOSTNAME>.<tailnet>.ts.net/` (valid certificate via Tailscale Serve; direct WireGuard when your device is on the tailnet, otherwise public Funnel when enabled). The CranL URL (e.g. `https://my-deskitop-…cranl.net/`) remains available as a fallback.
2. You are redirected to `/desk/` and then `/login`. Enter `VNC_PASSWORD`.
3. The original Kali XFCE desktop opens in the vdesk canvas (Whisker menu with all Kali tools, Kali panel/theme/wallpaper). The cookie lasts 30 days per browser; `/logout` clears it.
4. Use the top bar to toggle **Stats** (fps, kbps, RTT, resolution), enter **Fullscreen** (also `F11`), or **Logout**.
5. Old `/_novnc/...` and `/_kasm/...` links automatically redirect to `/desk/`.

Requirements for the browser: WebCodecs H.264 decoding (`VideoDecoder`) plus WebSocket — current Chrome, Edge, Firefox and Safari. If WebCodecs is unavailable or the login cookie expires, the client shows a clear overlay or returns to `/login`.

## Kali desktop highlights

- Original **Kali XFCE** session (`startxfce4`, xfwm4, xfce4-panel, xfdesktop, xfsettingsd, Whisker menu, Thunar, QTerminal, xfce4-taskmanager, screenshooter, Kali themes and 2026 wallpapers). The Kali cubes wallpaper is applied for the Xvfb RandR output (`monitorscreen`) and also for `monitorVNC-0`/`monitor0`; screensaver/DPMS locking is disabled so remote sessions never blank or lock while away.
- **CPU-friendly by design:** static screens cost ~0% CPU (no capture/encode without XDamage), H.264 Baseline software encoding at 1280×720 uses a fraction of the 2 vCPUs, XFCE software compositing is disabled, and the browser only decodes a single H.264 stream instead of JPEG-tiling.
- Old Openbox/noVNC desktop launchers (pcmanfm/rofi/lxterminal) are removed on the first v5+ boot so desktop icons no longer open missing programs; Kali apps are in the Whisker menu.
- `kali-linux-default` security toolset installed from Kali Rolling; `kali-tweaks` available in terminal/menu.
- Keyboard input is character-based: the browser sends X11 keysyms from the user's own layout (English, Arabic, etc.); the agent presses the matching keycode (with shift-level handling) or types Unicode characters through a spare keycode, so Arabic text and symbols work without touching the server-side layout. `Ctrl+Alt+…` shortcuts and `Alt+Shift` layout toggling are delivered as real XTest key events.
- **Real Linux user session:** the desktop runs as unprivileged `vdesk` (uid 1000, `/home/vdesk`, `sudo` available) with a standard session D-Bus at `/run/user/1000/bus`; Chromium/Electron start without `--no-sandbox` (the sandbox is used when the kernel allows it, otherwise the launchers add the flag transparently).
- Unlocked default gnome-keyring for Secret Service apps; the vdesk agent owns the X11 CLIPBOARD/PRIMARY selections, so Ctrl+C/Ctrl+V sync directly between the browser and the desktop, and it keeps an 8-entry clipboard history (shown in the Clipboard panel with Copy / Paste).

## Troubleshooting a connection

Run the built-in end-to-end probe inside the container:

```bash
/usr/bin/python3 /system-init/scripts/desktop-probe.py \
  --base-url http://127.0.0.1:6080/ \
  --auth-json /run/secrets/auth.json
```

It checks redirects (`/` → `/desk/`, legacy → `/desk/`), 3 rejected wrong passwords, cookie login, the vdesk HTML + `app.js` + `style.css`, authenticated `/desk/ws` upgrade (101), the VDS1 handshake (WELCOME → HELLO/CONFIG with avcC → KEYFRAME_REQ → VIDEO IDR keyframe → PING/PONG), and unauthenticated + cross-origin WebSocket rejection. In CI the same probe runs before restore, after multipart restore, and after legacy Ubuntu snapshot migration.

On the container itself:

```bash
curl -s http://127.0.0.1:6090/healthz          # agent health: width/height/fps/clients/frames/shm/damage/cursor
tail -f /var/log/systemd-user/vdesk_2eservice.log
systemctl status vdesk
```

## Telegram setup (one-time)

1. Open https://my.telegram.org → **API development tools**, create an application, copy `api_id` / `api_hash`.
2. Create a **private channel** for backups and get its numeric chat id (`-100…`), or use Saved Messages with `TELEGRAM_CHAT=me`.
3. Generate a user session inside a container terminal:
   ```bash
   python3 /system-init/scripts/telegram-login.py send <api_id> <api_hash> +20xxxxxxxxxx
   python3 /system-init/scripts/telegram-login.py sign <code> ['<2fa-password>']
   ```
   Use the printed `SESSION=…` as `TELEGRAM_SESSION` (one session per running app).
4. Set the variables on the app and deploy/restart.

## Persistence lifecycle

1. **Boot:** `entrypoint.sh` writes `/run/secrets/telegram.env`, unsets secrets, runs `telegram-persist.sh restore` (downloads newest backup group, concatenates multipart parts, extracts to `/persist`), migrates legacy Ubuntu snapshots if needed, switches persistent dirs into place, runs `fix-desktop-runtime.sh` (linker cache + removal of retired KasmVNC/TigerVNC/noVNC units & files), regenerates auth secrets and starts services.
2. **Runtime:** `telegram-backup.service` runs `telegram-persist.sh daemon`; `backup` archives `/usr`, `/root`, `/home`, `/opt`, `/etc`, `/srv`, `/boot`, `/var/lib`, `/var/log`, `/var/spool`, `/var/local`, `/var/opt`, `/var/mail` (+ `.image_version` and `.backup_format=v2-full`), splits if larger than `BACKUP_PART_BYTES`, uploads all parts, and deletes older backup groups only after the new upload succeeds. Old backups without the marker still restore with the legacy `/var/lib/{apt,dpkg,tailscale}` layout.
3. **Shutdown:** entrypoint cleanup stops the watchdog, performs a final best-effort backup, and stops services.

Status files: `/run/last_restore`, `/run/last_backup`. Helpers: `/usr/local/bin/backup-now`, `/usr/local/bin/backup-status`.

## Files

| Path | Purpose |
|---|---|
| `Dockerfile` | Kali Rolling base: builder stage compiles `vdesk-agent` (gcc + libx264/X11 dev libs); final image has `kali-desktop-xfce`, `kali-linux-default`, `xvfb`, runtime X11/x264 libs, Node.js 26 LTS, Python 3 + Telethon/cryptg, Tailscale, systemd simulator, `/system-init/vdesk/web` client; version `v6.0.0-vdesk` |
| `vdesk/src/vdesk-agent.c` | In-house desktop agent: XShm+XDamage capture, BGRX→I420, x264 AVCC, WebSocket server, XFixes cursor, XTest input, `/healthz` |
| `vdesk/web/` | Dependency-free web client: `index.html`, `app.js` (VDS1, WebCodecs, canvas, native cursor overlay, input, reconnect, stats), `style.css` |
| `vdesk/tools/ws_smoke.py` | Fast protocol smoke test used by the `vdesk-check` workflow |
| `scripts/start-vdesk.sh` | `vdesk.service` launcher: sanitizes env, starts `Xvfb :1`, runs `/root/.vnc/xstartup` (Kali XFCE), then `vdesk-agent` on `127.0.0.1:6090`; tears everything down if the agent exits |
| `systemd/units/vdesk.service` | Simulated systemd unit for the desktop stack |
| `scripts/xstartup` | Original Kali XFCE session (`startxfce4`) with keyring unlock, clipboard ownership by the agent, keyboard layouts, wallpaper for Xvfb and first-boot cleanup of old overrides |
| `scripts/fix-desktop-runtime.sh` | Boot-time `ldconfig`, removal of legacy `kasmvnc`/`xvnc`/`novnc` units, KasmVNC credentials/nginx include and `/usr/share/kasmvnc` |
| `scripts/entrypoint.sh` | Secrets, restore, legacy Ubuntu→Kali migration, persistent-dir switch, auth generation, service startup, shutdown backup |
| `scripts/desktop_auth.py` | Cookie-session login gate (`/login`, `/verify`, `/logout`, `/healthz`) on `127.0.0.1:6084`; default redirect `/desk/` |
| `gateway/nginx.conf.template` | Nginx gateway: `/desk/` static + `/desk/ws` WebSocket proxy, legacy redirects, `/login`, `/_proxy/` port gateway |
| `scripts/telegram-persist.sh` / `scripts/telegram_persist.py` | tar+zstd backup, multipart upload/download/restore, group-aware retention, `TELEGRAM_TEST_DIR` backend |
| `scripts/service-watchdog.py`, `scripts/systemctl-wrapper`, `systemd/systemd_shim.py` | Watchdog and fast simulated systemd |
| `tools/desktop_probe.py` | End-to-end login + assets + VDS1 WebSocket protocol probe |
| `config/auth/login.html` | Dark Arabic/English login page |
| `.github/workflows/docker-publish.yml` | Build (GHA layer cache) + Kali/vdesk/multipart/legacy-migration smoke tests + push to GHCR |
| `.github/workflows/vdesk-check.yml` | Fast compile + Xvfb protocol smoke check on `vdesk-dev` pushes |
| `docs/ROADMAP_v4.x.md` | Development roadmap and operational notes (v6.0.0-vdesk section on top) |
