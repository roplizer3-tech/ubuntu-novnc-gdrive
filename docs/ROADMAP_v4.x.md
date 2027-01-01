# ubuntu-novnc-gdrive — Development Roadmap (v4.x)

Current release: **v6.0.0-vdesk** (December 2026)
Scope: the three apps `ubuntu-desk-3`, `ubuntu-desk-4`, `ubuntu-desk-5` in project `roplizerdarkll` (image `ghcr.io/roplizer3-tech/ubuntu-novnc-gdrive`). The standalone fourth app is out of scope.

## 0. v10.3.0-light — Shim S1: systemd timers, journal filters, multi-user units, daily backup timer (delivered)

- **Timer units (`systemd/timers.py`):** parses `[Timer]` (`OnCalendar`, `OnBootSec`, `OnActiveSec`, `OnUnitActiveSec`, `Unit=`, `Persistent=`, `AccuracySec=`); calendar subset covers `minutely/hourly/daily/weekly/monthly/yearly`, `*-*-* HH:MM[:SS]`, weekday specs (`Mon..Fri`), ranges and steps (`*:0/15`). The watchdog arms enabled timers at boot, fires the target unit in a worker thread when due, records last/next/count in `/run/vdesk-timers.json` and never blocks supervision.
- **systemctl surface:** `systemctl list-timers` (NEXT / LEFT / LAST / UNIT / ACTIVATES), timer `status` shows `active (waiting)`, `is-active`/`start`/`stop`/`enable --now` work for `.timer` units; `list-unit-files` includes timers and targets.
- **Daily backup timer:** `vdesk-backup.service` (oneshot `vdesk backup create`) + `vdesk-backup.timer` (`OnCalendar=*-*-* 03:30:00`), enabled at boot and shipped in the image.
- **journalctl:** `--since/-S`, `--until/-U` (absolute timestamps, `today`, `yesterday`, `5 min ago`, `-1h`), `-b/--boot`, `-o cat`, chronological merge across multiple `-u` units, and `-f` now tracks file offsets instead of re-printing the tail.
- **User units:** the watchdog discovers services in every user's `~/.config/systemd/user/*.wants` (root + `/home/*`), not just root, and launches them with the right home.
- **Tests/CI:** 53 pytest (calendar parser, timer firing/reschedule, stopped timers, list-timers output, journalctl filters/merge/cat); CI step creates a live `OnActiveSec=1` timer inside the container and verifies it fires, checks `list-timers`, `is-active`, `status (waiting)` and journalctl filters.

## 0. v10.2.0-light — VDS3 C2: GCC-like congestion control, adaptive FPS, NACK recovery (delivered)

- **GCC-like controller (client, Auto mode):** samples RTT (10 s windowed minimum + gradient), decoder queue depth, flow level and the agent's ack lag every 500 ms; multiplicative decrease on overuse, additive increase after two clean samples; target bitrate clamped to 1–8 Mbps with hysteresis on fps changes. The target maps to CRF (22–38) and an fps target (15/20/24/30/60, capped at 15–20 when RTT > 120–180 ms).
- **Runtime fps target on the agent:** `SET_QUALITY [crf][maxrate_mbps][fps]` now also paces the capture/encode loop (10–60 fps) besides reconfiguring x264 CRF/VBV; `STATS` reports `tfps`, `crf`, `mbps` and the client dashboard shows a **Target** cell (e.g. `Auto · 7 Mbps · 60 fps`) and an **Ack lag** cell.
- **Manual presets** carry fps too (High 60, Balanced 30, Low 15) and skip the controller.
- **NACK recovery:** a NACK for a cached keyframe is answered with that exact IDR; unknown/lost deltas still resync from the cached IDR (or force a fresh one).
- **Tests/CI:** `vds3_smoke.py` now verifies `SET_QUALITY` reaches `/healthz` (crf/fps), the new STATS fields and NACK→IDR resend; the Chromium test checks the dashboard target cell and the agent log shows the controller adapting live (`fps target changed`, `quality changed`).

## 0. v10.1.0-light — VDS3 C1: 16-byte framing, channels, ACK/NACK, keyframe cache, session resume (delivered)

- **VDS3 framing (negotiated):** `[u8 ver=3][u8 type][u8 flags][u8 channel][u32 seq][u32 ts_ms][u32 len]`; the client picks VDS3 when WELCOME advertises `proto: 3` and sends HELLO in the legacy frame, the agent switches the connection right after reading it. Legacy VDS1/VDS2 clients keep working unchanged (HELLO proto 1/2).
- **Channels:** 0 control, 1 video (VIDEO/PATCH), 2 input, 3 clipboard — asserted by both smoke tests.
- **Keyframe cache:** the agent keeps the last IDR (up to 4 MiB) and a 6 MiB ring of recent VIDEO/PATCH frames with a shared stream seq. A new VDS3 client gets the cached IDR + GOP replayed immediately (`SESSION {"idr":true}`) with no encoder wait and no keyframe request; the client skips `KEYFRAME_REQ` when the cache is offered.
- **Session resume:** on disconnect the browser keeps its WebCodecs decoder alive and reconnects with `HELLO {"resume":{"session","seq"}}`. If the agent still has every frame after `seq` (contiguous, <= 2 MiB / 180 frames) it answers `SESSION {"resumed":true}`, skips the keyframe and replays exactly the missed frames; the decoder continues without a flicker. Otherwise it falls back to CONFIG + fresh IDR transparently. Agent restarts (new session id) also fall back cleanly.
- **ACK/NACK:** the client ACKs the highest VIDEO/PATCH seq every 250 ms (`0x1E ACK`) and NACKs the first missing seq (`0x1F NACK`); the agent tracks ack lag (reported in `STATS` as `ack`, `seq`, `resumes`) and answers a NACK by replaying the cached patch, resending an IDR, or resending the cached IDR / forcing a fresh one for lost delta frames.
- **Tests/CI:** new `vdesk/tools/vds3_smoke.py` (framing, channels, cached IDR for a second client, ACK in STATS, abrupt-disconnect resume with contiguous replay, NACK + PING) runs in both workflows; Chromium test drops the WebSocket under the page and verifies the agent logs `proto 3, vds3, resumed` and frames keep rendering; `ws_smoke`/`clip_smoke` still pass for legacy clients.

## 0. v10.0.0-light — Arabic RTL interface, first-run setup wizard, app launcher, `vdesk` CLI, home backups (delivered)

- **Arabic + RTL (i18n):** new `vdesk/web/i18n.js` with an English→Arabic dictionary (~180 strings); `t()` wraps every dynamic message in `app.js`, `data-i18n*` attributes cover the static HTML, `<html lang/dir>` flips the whole layout (panel docks left, paths/stats stay LTR, mobile bottom-sheet mirrored). Language picker in Settings and in the wizard, persisted in `localStorage`; switching re-renders files, clipboard history, apps, dashboard, backups and palette instantly.
- **First-run setup wizard:** a 4-step modal (language → timezone/keyboard/device name → optional password change → summary) backed by the bridge: `GET /setup/status`, `POST /setup/apply` (writes `/etc/timezone` + `/etc/localtime` symlink, `/etc/default/keyboard` + live `setxkbmap`, `/etc/hostname`, stores language in `/persist/vdesk/setup.json`), `POST /setup/password` (PBKDF2-SHA256, stored in `/persist/vdesk/auth.json`; `desktop-auth` now hot-reloads `auth.json` on mtime change and accepts hashed passwords, the entrypoint merges the override at boot). Shown automatically on a fresh install, re-runnable from Settings and the command palette.
- **Application launcher:** bridge `GET /apps` parses `.desktop` entries (user + system + Flatpak export dirs, `NoDisplay`/`Hidden` filtered, localized `Name[ar]`/`Comment[ar]`), `GET /apps/icon` resolves icons from the installed themes/pixmaps with caching, `POST /apps/launch` parses `Exec` (field codes stripped, `env` prefixes, `Terminal=true` → xfce4-terminal) and starts the app as the unprivileged `vdesk` user with the session bus/display environment. New Apps dock tab with search, icons, Arabic names, and palette entries.
- **System dashboard + backups:** bridge `GET /system/info` (OS, user, hostname, timezone, keyboard, sandbox mode, disk, memory, uptime, image, Flatpak) rendered in Settings; `GET /backup`, `POST /backup` (background `tar --zstd` of `/home` excluding caches/Trash, keeps the newest 5), `POST /backup/delete`. New `vdesk` CLI (`/usr/local/bin/vdesk`): `info`, `apps`, `launch`, `install/search/remove/update` (apt without recommends), `sandbox`, `backup list|create|restore`, `setup`, `version`.
- **Distro identity:** `/etc/os-release` now reports "vdesk OS 10.0 (Debian 13 base)".
- **Tests/CI:** 44 pytest (apps parsing/icon/launch, setup status/apply/password hashing, system info, backup create/rotate/delete, auth hot reload); Chromium E2E covers the wizard in Arabic (RTL), apps grid with Arabic names + icon + launch, RTL panel side, backups, language persistence; CI bridge step checks `/apps`, `/setup/*` (apply + password change + wrong-password 403), `/system/info`, `/backup` through Nginx auth; smoke checks the `vdesk` CLI.

## 0. v9.0.0-light — Real Linux desktop user (vdesk OS), sandbox fix without --no-sandbox, distro identity (delivered)

- **Unprivileged desktop user (uid 1000):** the XFCE session, apps and browsers now run as `vdesk` (home `/home/vdesk`, persisted) with `sudo` (NOPASSWD), a standard session D-Bus at `/run/user/1000/bus` and root kept only for system services (Xvfb, agent, nginx, bridge, keeper). Existing `/root` desktop files and configs are copied once on first boot (`migrate-v9.sh`); the Files panel now opens `/home/vdesk/Desktop` (bridge default dir).
- **Sandbox without `--no-sandbox`:** at login the session probes whether the kernel can sandbox (`unshare --user` or `CAP_SYS_ADMIN` for the SUID helper) and writes `$XDG_RUNTIME_DIR/sandbox-mode`. `vdesk-sandbox.service` keeps every `chrome-sandbox` helper root:root 4755, ships `/etc/chromium.d/50-vdesk-sandbox`, wraps Chrome/Edge/Brave launchers (`<bin>.vdesk-real`) and Electron gets `ELECTRON_DISABLE_SANDBOX=1` only when sandboxing is impossible. On hosts that allow sandboxing nothing is disabled; on unprivileged containers apps start normally with no flags from the user.
- **Session keeper / ui-guard:** keeper runs as root but relaunches apps as `vdesk` (`subprocess` user/group) with the current session bus and sandbox env; ui-guard restarts picom as `vdesk`; start-vdesk launches the session with `setpriv` and starts keeper/ui-guard as root helpers.
- **Distribution identity:** `/etc/os-release` reports "vdesk OS 9.0 (Debian 13 base)", `vdesk` sudoers entry, standard user directories, migration marker.
- **CI:** smoke verifies the user, session bus, sandbox unit and user-owned home; session restore starts the terminal as vdesk; new **Sandbox test** installs Debian Chromium and launches it as vdesk without `--no-sandbox` (`SANDBOX_OK`).

## 0. v8.0.0-light — Radical UI overhaul, clipboard history, VDS2 flow control, chunked file transfer (delivered)

- **New UI ("midnight glass"):** floating top bar with a connection-quality pill (Excellent/Good/Fair/Poor + RTT), live stat chips, a bottom dock (Clipboard / Files / Settings / Fullscreen), glass side panel, redesigned login page, responsive bottom-sheet layout on phones, fullscreen auto-hide, toasts and a **command palette** (`Ctrl+K`) for navigation, quality presets, clipboard-history paste, diagnostics copy and reconnect.
- **Clipboard panel is back, upgraded:** the agent keeps an 8-entry clipboard-history ring (160-byte previews, full text stays server-side) and streams it to clients (`0x1B CLIP_HISTORY`); cards offer **Copy** (desktop + computer) and **Paste** into the focused desktop window (`0x1C CLIP_PICK`), plus a composer for large text and `0x1D CLIP_CLEAR`. Direct Ctrl+C / Ctrl+V stays on.
- **Connection (VDS2):** HELLO proto 2 with capability negotiation, client-driven **flow control** (`0x18 FLOW` 0/1/2 from the decoder queue) so the agent pauses encoding while a viewer catches up, **1 Hz server stats** (`0x08 STATS`: fps, kbps, encode ms, queue, clients) rendered in a live dashboard with an RTT/bitrate sparkline, plus the v7.5 liveness watchdog, jittered reconnect, input backpressure and `SO_KEEPALIVE`.
- **File transfer v2:** parallel **1 MiB chunked uploads** (`init` / `chunk` / `finish` / `abort`, 3 in flight, per-chunk retry, `pwrite` at offset, unique-name finish), folder upload (picker and drag & drop), breadcrumbs, filter, sort (name/size/modified), multi-select + bulk delete, rename, and **X-Accel-Redirect downloads** streamed by Nginx with sendfile/Range support (`/_files_internal/` internal location).
- **Tests/CI:** bridge pytest now 8 cases (chunked out-of-order upload, incomplete/abort, rename + bulk delete, X-Accel header); `clip_smoke.py` covers history/pick/clear, stats and flow; the CI bridge step exercises a 1.5 MB chunked upload, rename and X-Accel download through Nginx; verified end-to-end in Chromium (clipboard history, chunked upload byte-identical, rename, filter, bulk delete, dashboard, palette).

## 0. v7.5.0-light — Direct Ctrl+C / Ctrl+V clipboard over VDS, no clipboard panel, connection hardening (delivered)

- **Clipboard is part of the VDS WebSocket protocol** (`0x15 CLIPBOARD` server→client, `0x16 CLIPBOARD_SET`, `0x17 CLIPBOARD_GET`): the agent owns the X11 `CLIPBOARD`/`PRIMARY` selections, serves `SelectionRequest`/`TARGETS` itself, and watches foreign copies through XFixes. No HTTP polling, no `xclip` subprocess, no `autocutsel` ownership fights (removed from `xstartup`).
- **Direct copy/paste:** `Ctrl+V` (and `Ctrl+Shift+V`) reads the local clipboard through the browser `paste` event — no permission prompt — sends it to the agent and then the V keystroke; `Ctrl+C` / `Ctrl+Shift+C` sends the keystroke and stops the browser from overwriting the local clipboard with the page selection, while the agent mirrors every desktop copy back via XFixes (also when the same app re-asserts the selection). `Ctrl+C` in a terminal (SIGINT) therefore leaves the local clipboard untouched. Text over 128 KiB is trimmed on a UTF-8 boundary.
- **UI:** the Clipboard panel and toolbar button are gone; the side panel has Files and Settings only, plus a **Reconnect now** button.
- **Connection:** 3 s ping with a 10 s liveness watchdog (half-open sockets reconnect instead of hanging), jittered exponential backoff (300 ms → 4 s), delayed reconnect overlay (no flash on fast reconnects), `online`/`offline`/`focus` handlers, input backpressure guard (`bufferedAmount`), `SO_KEEPALIVE` on agent sockets, and WebSocket close codes 1008/1003/1009 treated as fatal instead of looping.
- **Bug fix:** the bridge's `xclip` calls requested the MIME name `UTF-8` instead of the X11 target `UTF8_STRING`, which is why the old clipboard panel read/wrote nothing in real GTK/Qt apps.
- **Tests/CI:** `vdesk/tools/clip_smoke.py` (SET → TARGETS/PRIMARY, foreign-copy broadcast, GET reply, second-client mirror) runs in both workflows; bridge pytest asserts the `UTF8_STRING` target; verified end-to-end in Chromium against a live agent (Ctrl+V → xclip, remote copy → local clipboard, Ctrl+C re-copy, reconnect after agent restart).

## 0. v7.4.0-light — Redesigned vdesk UI, native clipboard sync, file sharing, faster patches (delivered)

- **UI:** glass toolbar with status pill, live stats, Clipboard/Files/Settings buttons, fullscreen auto-hide bar, right side panel (tabs), toast notifications, drag & drop overlay and a redesigned login page. Settings adds stream-quality presets (Auto/High/Balanced/Low) and a connection info panel.
- **Clipboard bridge (`desk_bridge.py`, 127.0.0.1:6095 behind Nginx cookie auth):** `GET/POST /clipboard` reads/writes the X clipboard via `xclip`; client supports native Ctrl+C / Ctrl+V (and Ctrl+Shift+C/V for terminals), auto-sync polling every 1.2 s, plus manual panel buttons.
- **File sharing:** `GET /files`, `GET /files/download`, `POST /files/upload` (streamed, progress), `POST /files/mkdir`, `POST /files/delete`; client Files panel browses `/root/Desktop` (any path), uploads via picker or drag & drop anywhere on the desktop, downloads with one click.
- **Speed:** palette patch decoding uses a 32-bit LUT (one store per pixel); quality presets sent through `SET_QUALITY`; adaptive controller only runs in Auto mode.
- **Tests/CI:** 4 new desk_bridge pytest cases (35 total); CI verifies the bridge through Nginx login cookie (upload/download/clipboard round trip, `BRIDGE_OK`) in addition to smoke, persistence and session restore.

## 0. v7.3.0-light — Live session restore (open apps, browser tabs, running services) (delivered)

- **`session-keeper.py`** runs inside the XFCE session: every 5 s (and on shutdown from the entrypoint) it snapshots the windows open on `:1` (`wmctrl -l -G -p`) with command line, working directory, geometry/workspace and safe env, plus the active systemd units, to `/persist/session/session.json`.
- **Restore on boot:** `xstartup` starts `--restore`; it waits for xfwm4, starts units that were running but not enabled (enabled units already start via entrypoint), relaunches each app with its saved geometry/workspace (`wmctrl -e/-t`), strips stale `--sm-client-id`, gives terminals their old `--working-directory`, and relaunches Chromium with `--restore-last-session` so tabs reopen from the persisted profile.
- **Race safety:** the daemon waits for the restore pass to finish before its first snapshot and never overwrites the saved session when X/WM is unavailable (shutdown); restore flag/pid/log are reset per boot.
- **CI:** opens `xfce4-terminal`, snapshots, `docker restart`, asserts the terminal is running again (`SESSION_RESTORE_OK`); 9 new pytest cases (30 total in `tests/`).

## 0. v7.2.0-light — Full-disk persistence on the /persist volume (delivered)

- **Whole-tree persistence:** `/usr`, `/var`, `/tmp`, `/root`, `/home`, `/opt`, `/srv`, `/boot`, `/mnt`, `/media` are symlinks onto `/persist`, so packages, logs, caches, web roots, temp files and user data behave like a distro installed on a real disk. Legacy volumes (per-directory symlinks under `/var/lib`) are migrated non-destructively on first boot.
- **`/etc` mirror:** `/etc` cannot be a symlink (the runtime bind-mounts `/etc/hosts`, `/etc/hostname`, `/etc/resolv.conf`), so `etc-persist.py` seeds `/persist/etc` once, overlays persisted values (with deletion tombstones) at every boot, and `etc-persist.service` (inotify) mirrors every live create/write/chmod/rename/delete atomically.
- **`/tmp`:** contents persist across restarts; stale X11/ICE/font/XDG runtime files are cleaned at boot.
- **CI:** runs the container with a real Docker volume and verifies files created in `/etc`, `/var/www`, `/var/cache`, `/var/tmp`, `/srv`, `/tmp`, `/usr/local`, `/opt`, `/root` survive `docker restart` (plus a deleted image file stays deleted); 7 new pytest cases for overlay/sync/daemon.
- **UI:** Miserable_Xfce wallpapers bundled and applied through `xfce4-desktop.xml` + `xstartup`.

## 0. v7.1.0-light — Tailscale bundled (delivered)

- Static `tailscale`/`tailscaled` binaries installed in the light image; `tailscale.service` starts userspace-networking, mints an auth key from `TAILSCALE_API_KEY`, and configures Serve/Funnel as before. CI asserts the binaries exist and the unit is active.

## 0. v7.0.0-light — Debian 13 slim base + Miserable_Xfce theme (delivered)

- **Base:** Debian 13 (trixie) slim with Xfce 4.20 replaces Kali + `kali-linux-default`; image ~1.15 GB (381 MB compressed) and services start in ~3 s instead of ~15 min. `BACKUP_ENABLED=false` disables the Telegram backup daemon while keeping restore available.
- **Theme:** Miserable_Xfce (Serenade, pinned commit) — Lavanda-Dark-Compact-Tokyonight GTK, cirkles xfwm4, Fluent-dark icons, Overpass/JetBrains Mono fonts, Kvantum/rofi configs, picom on `xrender` (no blur/fade) and `ui-guard.py` which drops picom under CPU pressure.
- **VDS:** palette (≤16 colours) patch encoding with 4-bit indices (≈355× smaller for UI/text patches) in agent + client.

## 0. v6.1.0-hardening — Safe restore, verified backups, systemd + watchdog fixes, adaptive quality (delivered)

- **Backup integrity:** every backup now uploads a small manifest document (`<name>.tar.zst.manifest.json`) as the last message of the group, holding `gid`, `parts`, `size`, `sha256`, `image`. Restore downloads the manifest first, checks part count/size and verifies the SHA-256 of the reassembled archive; a mismatch aborts with exit code `4` and leaves `/persist` untouched.
- **Atomic restore:** the archive is extracted into `/persist.restore` and swapped into place only after a clean extraction; the previous tree is kept until the swap succeeds. `entrypoint.sh` no longer swallows a restore failure (`|| true` removed) — it logs the code, writes `/run/restore_failed` and boots on the untouched previous state.
- **Backup efficiency:** scheduled backups skip when nothing under the tracked paths changed since the last good run (exit `75`), `backup-now` forces (`BACKUP_FORCE=1`), a JSONL history is appended to `/var/log/backup-history.jsonl`, Chromium/GPU caches are excluded, and the daemon performs an initial backup after `BACKUP_INITIAL_DELAY` (default 300 s) instead of waiting a full interval.
- **systemd simulator:** `failed` state persisted and reported by `ActiveState`/`Result`, `NRestarts` counter, `mask`/`unmask` (original unit file preserved), correct `is-failed` output and exit code (0 when failed), real state column in `list-unit-files`, process-group RSS/thread totals, and a Kali-accurate version string.
- **Watchdog:** enforces `StartLimitBurst`/`StartLimitIntervalSec` (marks the unit failed and stops retrying), probes `vdesk-agent /healthz` and the gateway/port-gateway TCP ports with a 3-strike restart, and writes `/run/watchdog-events.jsonl`.
- **vdesk:** `SET_QUALITY` is implemented with `x264_encoder_reconfig` (CRF + maxrate), and the web client nudges CRF/bitrate from RTT and decode-queue depth. Delta frames are dropped instead of resetting the decoder, statistics use a 2 s window, decoding pauses while the tab is hidden, and key auto-repeat no longer floods the wire.
- **CI:** `vdesk-check` runs on `main` and pull requests and gains a `unit-tests` job (`tests/`, 16 pytest cases for the shim, wrapper and backup manifest).

## 0. v6.0.0-vdesk — In-house vdesk H.264 web desktop replaces KasmVNC (delivered, Phase 1)

- **KasmVNC, TigerVNC and noVNC removed.** New `vdesk` stack: `Xvfb :1` runs the original Kali XFCE session; `vdesk-agent` (C, `/system-init/bin/vdesk-agent`, built in the Docker builder stage against x264 + X11 libs) captures via **XShm + XDamage**, converts BGRX→I420 (SSE2, BT.601 limited range), encodes **H.264 Baseline profile** (`avc1.42…` at 720p) with x264 ("Turbo 60": `ultrafast` preset, `zerolatency`, bframes=0, CAVLC, deblocking off, frame threads=2, CRF 22, VBV 6000 kbps, 60fps default, AVCC NAL units), and serves protocol **VDS1** over a loopback-only WebSocket (`127.0.0.1:6090/ws`). No work is done while the screen is static; IDR keyframes are produced on demand only (first frame, new client, `KEYFRAME_REQ`, decoder recovery) with no periodic or idle-cleanup keyframes. The agent drains Xlib-buffered events before `ppoll()` so damage wakeups are never delayed, paces frames on sub-millisecond 60fps slots, and drains the frame-thread pipeline with a duplicate P-frame when motion stops. **Hybrid Smart:** XDamage RawRectangles accumulate a damage bbox/area; small updates (≤24 Ki px, ≤32 KiB wire) are sent as `0x07 PATCH` RGBA tiles (LZ4 when smaller) captured with `XGetImage` only for the bbox — zero x264 work — while larger changes/keyframe requests enter a 60fps H.264 burst with a forced IDR and return to patch mode after 200 ms of quiet. The browser requests hardware WebCodecs decoding (`prefer-hardware`, software fallback), caps the decode queue at 8 frames, coalesces decoded frames into `requestAnimationFrame` (newest wins), and applies patches with a small LZ4 block decoder (flushing any older pending VideoFrame first). Tailscale Serve always exposes a tailnet HTTPS URL; optional Funnel adds public HTTPS, and stale devices named `TAILSCALE_HOSTNAME` are removed on boot for a stable `*.ts.net` URL.
- **Browser client** (`/system-init/vdesk/web`, served at `/desk/`): dependency-free `app.js` decodes with **WebCodecs `VideoDecoder`** onto a canvas, draws the real X cursor from XFixes natively, scales to fit any viewport, reports fps/kbps/RTT/resolution, supports fullscreen (F11) and automatic reconnect (+ auth-expiry redirect to `/login`). Decoder errors/decode-queue overload trigger a decoder reset + `KEYFRAME_REQ`.
- **Input:** pointer/wheel/buttons and keyboard as X11 keysyms (from the browser layout) injected via **XTest**; shift-level aware, Unicode/Arabic characters via spare-keycode remap, key/button release on blur and disconnect.
- **Gateway:** Nginx serves `/desk/` (cookie `auth_request`) and proxies `/desk/ws` (WS upgrade, buffering off, 86400 s timeouts); `/` → `/desk/`; legacy `/_kasm/`, `/_novnc/`, `/vnc.html`, `/websockify` → 302 `/desk/`. No KasmVNC BasicAuth include/secret any more.
- **Snapshot upgrade:** `fix-desktop-runtime.sh` runs `ldconfig`, removes stale `kasmvnc`/`xvnc`/`novnc` units, `/run/secrets/kasmpasswd`, `/etc/nginx/conf.d/kasm_auth.inc` and `/usr/share/kasmvnc`; `xstartup` UI stamp bumped to `v6.0.0-vdesk` and wallpaper covers Xvfb's `monitorscreen` output.
- **CI:** `vdesk-check.yml` compiles the agent and runs a real Xvfb protocol smoke test on `vdesk-dev` pushes; `docker-publish.yml` gains Buildx GHA caching, `vdesk` process/health/loopback checks, a rewritten `desktop-probe.py` (login, assets, `/desk/ws` 101, WELCOME/CONFIG/IDR/PONG, unauth + cross-origin rejection) before/after restore and after legacy migration.
- **Next (Phase 2/3):** text clipboard bridge, Opus audio, file transfer, adaptive bitrate/quality, dynamic resolution, JPEG fallback.

Baseline release: **v5.0.1-kali** (December 2026).

## 0. v5.0.0-kali — Kali Linux Rolling + original XFCE (delivered)

- Base switched from Ubuntu 24.04 to **Kali Linux Rolling** (`kalilinux/kali-rolling`, `apt full-upgrade` at build), latest packages at build time.
- Original **Kali XFCE** desktop (`kali-desktop-xfce`, `Kali-Dark`, `Flat-Remix-Blue-Dark`, Kali panel/Whisker menu, `kali-wallpapers-2026`) and the **kali-linux-default** toolset (nmap, Metasploit, sqlmap, hydra, hashcat, aircrack-ng, gobuster, dirb, nikto, wpscan, exploitdb/searchsploit, Burp Suite, Wireshark, etc.). KasmVNC 1.5.2 official Kali package retained.
- Original Kali cubes wallpaper is applied explicitly for KasmVNC's `VNC-0` monitor; XFCE screensaver and DPMS locking are disabled so remote sessions never blank or lock.
- Legacy Ubuntu v4.x snapshots migrate automatically: `/root`, `/home`, `/opt` and Tailscale state are kept; stale Ubuntu `/usr`, `/etc`, dpkg/apt and Openbox/noVNC configs are discarded for a clean Kali base.
- **Multipart Telegram backups:** archives larger than `BACKUP_PART_BYTES` (default 1.8 GiB) split into ordered parts under one `gid`; retention is group-aware; restore concatenates parts. Full Kali archive is ~3.2–3.4 GB compressed (2 parts) and still fits Telegram's 2 GB per-file limit. Default schedule is every 12 h (`BACKUP_INTERVAL=43200`); the `v2-full` snapshot covers all persistent system state (including whole `/var/lib`, logs, spools, `/srv`, `/boot`) with a marker for backward-compatible restore of older archives.
- Tradeoff: cold restore of the full Kali archive takes ~15–25 minutes (download + extract + overlay `/usr` switch); optimizing this is the top remaining roadmap item.

## 0a. v5.0.1-kali — VNC performance fix + original desktop polish (delivered)

- Live KasmVNC negotiated **software H.265/HEVC** (`-1032`) on the CPU-only 2-vCPU container, causing ~4 FPS stutter and heavy server CPU from libx265.
- Server config now sets `encoding.video_streaming_mode.codec: none` (no video-streaming pseudo-encodings advertised) and `allow_client_to_override_kasm_server_settings: false` so stale browser tabs cannot re-enable HEVC/WebP or widen quality; KasmVNC web bundle is patched to force stream mode **JPEG/WEBP (Images)** and force **WebP off** so rectangles are encoded as JPEG only; `webp_encoding_time` lowered to 10 and JPEG quality range 4–7.
- Since Telegram snapshots restore `/usr` with `--update=none` (old snapshot files win), the promoted `/persist/usr/share/kasmvnc/www` is refreshed from the new image on version change and `fix-desktop-runtime.sh` re-applies the web bundle patch on every boot/start.
- XFCE software compositing is disabled; old Openbox/noVNC desktop launchers pointing at missing pcmanfm/rofi/lxterminal are removed on first boot.
- CI asserts the rendered config has `codec: none` + no client Kasm overrides, the JS bundle forces WebP off + stream mode JPEG/WEBP (including upgrade from a simulated v5.0.0 snapshot with an unpatched bundle), compositing is off, launchers are gone, and all pents/tools still pass.

## 0b. v4.2.0 — KasmVNC web desktop + direct clipboard (delivered)

v4.1.x fixed connection errors on TigerVNC + noVNC but web VNC still felt slow on high-latency links and had no reliable text clipboard sync. **v4.2.0 replaces TigerVNC + noVNC + websockify with KasmVNC 1.5.2**:

- Single web desktop server (`kasmvnc.service`, display `:1`, internal HTTP/WebSocket on `127.0.0.1:6801`) with dynamic WebP/JPEG encoding, video mode, built-in client quality settings, mobile/touch support.
- Nginx proxies `/_kasm/` + `/websockify`; `desktop-auth.service` provides a dark `/login` page using `VNC_PASSWORD` and a signed 30-day HttpOnly cookie; Nginx injects a random internal BasicAuth header to KasmVNC so the browser never sees a separate 6+ character KasmVNC prompt.
- Seamless clipboard (text/HTML/PNG on Chromium) plus the KasmVNC clipboard panel; `autocutsel` still syncs X11 PRIMARY/CLIPBOARD.
- Legacy `/_novnc/...` links redirect to `/_kasm/`; old TigerVNC/noVNC units are removed at boot.
- `desktop-probe.py` verifies redirects, 3 rejected wrong passwords, cookie login, KasmVNC HTML + JS/CSS asset, authenticated `/websockify` upgrade (101) and unauthenticated WebSocket block in CI before and after restore.

## 1. What v4.1.x fixed

| Area | Before v4.1 | v4.1.3 |
|---|---|---|
| Browser connection | noVNC 1.7 resolved `path=_novnc/websockify` against `/_novnc/v17/vnc.html` → 404 at `/_novnc/v17/_novnc/websockify`; `package.json` 404 | Relative `path=../websockify` resolves to `/_novnc/websockify`; `/_novnc/v17/websockify` and legacy `/_novnc/v17/_novnc/websockify` also proxied; `package.json` retained |
| VNC lockouts | `-UseBlacklist=0` missing; a few aborted/wrong-password logins from the localhost websockify proxy blacklisted `127.0.0.1` and locked out every device | Blacklisting disabled (`-UseBlacklist=0`) |
| Multi-device sessions | `-AlwaysShared=0 -DisconnectClients=1` kicked the other client (phone vs desktop) | `-AlwaysShared=1`, no client disconnects |
| VNC encoding | 60 FPS, `CompareFB=0`, quality 6 / compression 2 | 30 FPS, `CompareFB=2`, quality 5 / compression 5 (overridable via env) |
| noVNC delivery | noVNC 1.5.0 static files served through Python's single-threaded HTTP server by websockify | noVNC 1.7.0 static files served directly by Nginx with gzip + 24h cache; websockify only relays the WebSocket |
| Nginx workers | `worker_processes auto` → 11 processes in a 2-vCPU/2 GB container | `worker_processes 1` → 1 master + 1 worker |
| Boot errors | Distro `nginx.service` (restored from old `/etc`) tried to bind `:6080` at every boot and logged `Address already in use`; host-only `e2scrub_reap.service` ran pointlessly | Both units removed at build time and on every boot |
| Desktop warnings | GTK AT-SPI warning spam in `/var/log/desktop-shell.log` | `NO_AT_BRIDGE=1` + `GTK_MODULES` unset in the session |

Measured on v4.1.x after deploying to all three apps (cgroup limits `cpu.max=200000 100000`, `memory.max=2 GiB`):

- Idle CPU: ~1.2–1.5% of the 2-vCPU cgroup while sampling (includes probe overhead); ~63–65 pids per container.
- Working set (anon): ~113–118 MB; `memory.current` ~1.4–1.6 GB is mostly reclaimable page cache after restore — judge leaks by `anon` and `slab`, not `memory.current` alone.
- Process set is quiet: 2 Nginx processes, 1 Xvnc, 1 websockify, Openbox, tint2, pcmanfm, cproc-sync, port-gateway, watchdog, Tailscale; no distro `nginx.service` or `e2scrub_reap.service` units/logs.
- `/proc/loadavg` and `free` in a non-wrapped `run_command` shell are host-wide (host load ~15, ~22% steal observed) and do **not** represent container usage. Use cgroup `cpu.stat`, `memory.stat`, `memory.current`, and `pids.current` for real measurements. `nproc` in a plain non-login shell also shows the host's 10 CPUs; login shells load the cgroup-aware `LD_PRELOAD` wrapper.
- Telegram backup archives: `ubuntu-desk-3` and `ubuntu-desk-4` are ~346 MB compressed (`362,121,5xx` bytes); `ubuntu-desk-5` is ~590 MB compressed (`618,296,180` bytes) because it has Chromium installed and ~196 MB in `/root/.config/chromium` (profile + caches). `/usr` is ~1.3 GB on desk-3/4 and ~1.7 GB on desk-5.
- Cold rebuild/restore to healthy HTTP 302 takes ~2.3–2.5 minutes; most of that is restore + overlay copy-up while replacing `/usr`. Backups took ~230 s each (desk-3/4) and ~5 min when desk-3 and desk-5 ran concurrently; upload is the dominant cost.

## 2. Goals and success metrics

| Metric | v4.2.0 baseline | Target |
|---|---|---|
| Idle CPU inside cgroup | near 0% (host contention visible as steal) | < 2% average over 1 hour |
| Working set (anon) | ~113–120 MB | < 180 MB, no leaks over 24 h |
| Nginx processes | 2 | 2 (never scales with host CPUs) |
| Wrong-password lockout | none; cookie login throttles after 8 failures / 5 min | none (CI-tested) |
| Web clipboard sync | KasmVNC seamless + panel | verified on Android/iOS/Windows browsers |
| Boot/restore to healthy KasmVNC | ~140 s, 502 during restore | < 45 s warm, < 15 s HTTP maintenance page |
| Backup archive size | ~346 MB (desk-3/4), ~590 MB (desk-5, Chromium) | < 220 MB for desk-3/4, < 350 MB for desk-5 |
| Backup duration | ~1–2 min (network dependent) | < 60 s typical |
| Unexpected service restarts | 0 | 0 over 7-day soak |
| CI coverage | smoke + round-trip | + RFB/WebSocket auth/concurrency, perf budget, restore-time gate |

## 3. Priorities and releases

### P0 — Verify and harden v4.1.x (now, 0–2 weeks)

1. **Soak test all three apps:** leave idle 24–72 h; sample cgroup `cpu.stat`, `memory.stat`, process count, restart count, backup success.
2. **Real-client acceptance:** phone + desktop connected for 15+ min; 5 wrong passwords then correct login; close/reopen tabs mid-login; Tailscale Funnel and direct Tailscale URL.
3. **Backup + restore drill:** run `backup-now` on each app, confirm Telegram upload and retention, then rebuild one app and verify user files, installed Node/Python packages, and configs survive.
4. **CI regression tests (highest-value additions):**
   - Minimal Python RFB client over the WebSocket proxy: authenticate, request a framebuffer update, verify pixels; repeat with 5 bad auth attempts and confirm the next valid login still works; run two clients concurrently and confirm both receive updates.
   - Assert `nginx.service`/`e2scrub_reap.service` stay disabled and no log files appear for them.
5. **Log hygiene:** rotate/cap `/var/log/systemd-user/*.log`, `/var/log/nginx/*.log`, `/var/log/desktop-shell.log`; buffer or disable noisy access logging; short Nginx `server_tokens off`.

**Exit criteria:** all checks green on three apps, no lockout/kick errors observed, no errors in logs after boot, backups uploaded.

### P1 — v4.3.0: fast boot/restore + persistence v2 (2–4 weeks)

**Problem:** every boot restores a ~346 MB archive and does `mv /usr /usr.bak`, which forces overlay copy-up of the 1.3 GB `/usr`; this is the dominant cost and causes minutes of 502.

1. **Eliminate the `/usr` rename copy-up.**
   - Preferred: build the image with `/usr` already living at the persistent path (e.g. bake `/persist/usr` + `/usr -> /persist/usr` symlink in the final image stage), so boot only extracts new data into the persistent directory and never renames the overlay directory. Prototype on a branch and measure before committing.
   - Fallback: split backup into a **base `/usr` archive** (uploaded only when image version/package state changes) and a small **user/system archive** (`/root`, `/home`, `/opt`, `/etc`, `/var/lib/dpkg`, `/var/lib/apt`, `/var/lib/tailscale`), restoring only the changed parts.
2. **Streaming restore:** pipe the Telegram download directly into `zstd -d | tar -x` instead of downloading to `/tmp`, extracting to `/persist`, then moving files. Add SHA-256 manifest + atomic swap/rollback on failure.
3. **Maintenance page during boot:** tiny Nginx (or built-in `nc`/Python response) serving `503` + auto-refresh page while restoring, so users never see a raw 502.
4. **Backup v2:**
   - Exclude `/usr/share/doc`, `/usr/share/man`, `/usr/share/locale`, and other regenerable data; tune `zstd` level/threads.
   - Exclude regenerable Chromium/Chrome caches (`Cache`, `Code Cache`, `GPUCache`, `Dawn*Cache`, `Service Worker/CacheStorage`, `component_crx_cache`, `WasmTtsEngine`) while keeping bookmarks/passwords/history — this should remove most of desk-5's ~196 MB profile bloat from backups.
   - Skip upload when nothing changed (state hash); retry with exponential backoff; confirm message id after upload; retention cleanup only after verification.
   - Keep secrets out of archives; add archive-level encryption (opt-in `BACKUP_PASSPHRASE`, age/GPG) with a documented recovery warning.
5. **System simulation hardening (same release):**
   - Add commonly expected `systemctl` verbs (`try-restart`, `reload-or-restart`, `is-failed`, `mask/unmask`) and JSON output for `sys-status --json` / health checks.
   - Watchdog: HTTP/port readiness probes for `gateway-nginx` and `kasmvnc`, memory guard for pcmanfm/tint2, optional Telegram alert on repeated restarts.
   - Audit installed packages and remove unused defaults; verify `/etc/profile.d/cproc-isolation.sh` is loaded by interactive shells.

**Exit criteria:** warm restore < 45 s, archive sizes below targets above, no 502 gap > 5 s, three consecutive restore drills pass, idle anon memory unchanged or lower.

### P2 — v4.3.0: lightweight Control Center + security (3–6 weeks)

1. **Desktop Control Center** (GTK/Tk or rofi-driven scripts, no Electron):
   - Status: cgroup CPU/RAM, services, backup last/next, Tailscale URL.
   - Actions: backup now, restart service, view logs, connection diagnostics.
   - VNC presets: quality/compression/FPS presets (Balanced/Slow link/Sharp), persisted via env or runtime config; show current noVNC URL.
2. **UX polish:** rofi powermenu, desktop context menu, Arabic/English keyboard indicator docs, touch/mobile viewport check (360×640), clipboard behavior verified, consistent dark theme for rofi/apps.
3. **Security hardening:**
   - Nginx: `server_tokens off`, block dotfile/scanner paths (`/.env`, `/.git`, etc.) before disk lookup, rate-limit login/WebSocket endpoint, security headers; keep VNC bound to `127.0.0.1`.
   - Versioned GHCR tags (`v4.x.y`, `sha-…`) besides `latest`; SBOM + provenance; Trivy/Grype scan in CI; dependency update cadence for noVNC/TigerVNC/base packages.
   - `telegram-setup` helper to validate session/chat; support channels created by another admin since account `roplizeramr` still cannot create channels; keep `TELEGRAM_CHAT=me` fallback.
4. **Backup encryption rollout:** opt-in first, verify restore on a test app before enabling on all three.

**Exit criteria:** Control Center opens < 1 s and adds < 15 MB RSS idle; no high/critical fixable CVEs; encrypted archive restores cleanly; scanner probes return 404 with no disk error logs.

### P3 — v4.4.0: CI/CD, observability, long-term maintenance

1. **CI gates:** full smoke suite + RFB concurrency/auth tests + VNC frame-update latency budget (local synthetic typing) + restore-time gate + image-size gate + `shellcheck`/`python -m py_compile`/YAML lint/`nginx -t`.
2. **Release process:** versioned tags, changelog, deploy one app first (canary), health gate, then remaining apps; documented rollback to previous tag.
3. **Structured local observability:** JSON events/metrics in `/run` or `/var/log` (no external telemetry), `sys-status --json`, backup duration/size history, restart counters.
4. **Quarterly restore drill:** rebuild a spare/one app from Telegram archive, verify markers and user data.

## 4. Risks and decisions

- **Host contention is outside the container.** The v4.1 probe showed host load ~15 and ~22% CPU steal; cgroup usage is tiny. If latency remains high while container CPU is idle, the lever is CranL region/plan, not more container tuning.
- **Pre-linked `/usr`** is the largest potential speedup but touches image build and restore semantics; do it on a branch with an explicit rollback path. Fallback is the split archive.
- **Encryption key loss = unrecoverable backup.** Keep it opt-in and require a test restore before enabling.
- **Telegram channel creation is account-restricted**, not an app bug. Do not block release on it; `Saved Messages` works, and a channel can be supplied later via `TELEGRAM_CHAT`.
- **Platform app status is unreliable** (`done` while still restoring, `deploying` after completion). Always verify with `check_app_health` plus in-container version/process checks, and trigger `rebuild` if a deploy stays stuck.

## 5. Release checklist (every version)

1. CI green on `main`.
2. Bump `/system-init/.image_version` + README + CI expectations together.
3. Deploy canary app, wait for restore, verify version, HTTP 302 → noVNC v17, gzip/cache headers, nginx worker count, Xvnc flags, all 7 services active.
4. Connect with real noVNC client, verify two-device shared session and aborted-login recovery.
5. `backup-now` + `backup-status`, verify Telegram message size/caption and retention.
6. Roll out remaining apps; repeat checks; record cgroup metrics.
