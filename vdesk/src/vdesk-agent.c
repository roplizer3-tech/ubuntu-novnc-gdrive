/*
 * vdesk-agent — in-house low-latency web desktop server for Linux/X11 (protocol VDS1).
 *
 * Pipeline: Xvfb (X11) -> XShm capture + XDamage damage events -> BGRX->I420 ->
 * x264 (zerolatency, Baseline, frame-threaded 60fps, AVCC) -> WebSocket (RFC6455,
 * binary frames) and XTest input injection. No VNC, no external network services,
 * loopback only.
 *
 * VDS1 frame header (12 bytes, big-endian):
 *   u8 type | u8 flags | u16 reserved | u32 length | u32 seq
 *
 * Server -> client types:
 *   0x01 WELCOME   JSON  {"proto":1,"server":"vdesk",...}
 *   0x02 CONFIG    [u16 w][u16 h][u8 fps][u8 codec=1][u16 desc_len][avcC...]
 *   0x03 VIDEO     raw AVCC (4-byte length prefixed NAL units); flags: 1=KEY
 *   0x04 PONG      echo of the 8-byte PING payload
 *   0x05 ERROR     JSON {"code":"...","message":"..."}
 *   0x06 CURSOR    [u16 x][u16 y][u16 hot_x][u16 hot_y][u16 w][u16 h] + optional
 *                  w*h little-endian CARD32 pixels (premultiplied ARGB, as from XFixes)
 *                  flags: 1=HAS_IMAGE
 *   0x07 PATCH     [u16 x][u16 y][u16 w][u16 h][u32 raw_len] + w*h RGBA pixels
 *                  (raw, or LZ4 block when flags bit0 LZ4 is set); fast path for
 *                  small XDamage updates without touching the H.264 encoder
 *   0x15 CLIPBOARD UTF-8 text of the X11 CLIPBOARD selection. Sent when another
 *                  application copies something (flags=0, broadcast) or as a
 *                  direct reply to CLIPBOARD_GET (flags=1, requester only).
 *   0x08 STATS     JSON once per second {"fps":..,"kbps":..,"enc":..,"q":..,"clients":..}
 *   0x1B CLIP_HISTORY JSON {"items":[{"i":0,"src":"desktop|browser","ts":ms,"len":N,"preview":"..."}]}
 *                  (previews only; the full text stays on the agent)
 *
 * Client -> server types:
 *   0x10 HELLO     JSON {"proto":2,...}
 *   0x11 INPUT     [u8 kind] ... kind 1 move: [u16 x][u16 y]
 *                                 kind 2 button: [u8 button][u8 down][u16 x][u16 y]
 *                                 kind 3 key: [u8 down][u16 rsv][u32 keysym]
 *   0x12 KEYFRAME_REQ  empty
 *   0x13 SET_QUALITY   [u8 crf][u8 maxrate_mbps]
 *   0x14 PING      opaque 8-byte payload (echoed in PONG)
 *   0x16 CLIPBOARD_SET UTF-8 text -> becomes the X11 CLIPBOARD + PRIMARY selection
 *   0x17 CLIPBOARD_GET empty -> agent re-reads CLIPBOARD and replies with 0x15
 *   0x18 FLOW      [u8 level] client backpressure: 0=ok, 1=busy, 2=stalled
 *   0x1C CLIP_PICK [u8 index] activate a clipboard-history entry (sets + broadcasts it)
 *   0x1D CLIP_CLEAR empty -> forget the clipboard history
 */

#define _GNU_SOURCE
#include <arpa/inet.h>
#include <ctype.h>
#include <errno.h>
#include <fcntl.h>
#include <math.h>
#include <netinet/in.h>
#include <netinet/tcp.h>
#include <poll.h>
#include <signal.h>
#include <stdarg.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include <sys/ipc.h>
#include <sys/shm.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

#include <X11/Xlib.h>
#include <X11/Xatom.h>
#include <X11/Xutil.h>
#include <X11/XKBlib.h>
#include <X11/keysym.h>
#include <X11/extensions/XShm.h>
#include <X11/extensions/Xdamage.h>
#include <X11/extensions/Xfixes.h>
#include <X11/extensions/XTest.h>
#include <x264.h>
#include <lz4.h>

#include "palette.h"

#ifdef __SSE2__
#include <emmintrin.h>
#endif

#ifndef VDESK_VERSION
#define VDESK_VERSION "6.0.0"
#endif
#ifndef X264_KEYINT_MAX_INFINITE
#define X264_KEYINT_MAX_INFINITE (1 << 30)
#endif
#ifndef XkbUseCoreKbd
#define XkbUseCoreKbd 0x0100
#endif

/* ---------------- protocol constants ---------------- */

enum {
    VDS_WELCOME = 0x01,
    VDS_CONFIG = 0x02,
    VDS_VIDEO = 0x03,
    VDS_PONG = 0x04,
    VDS_ERROR = 0x05,
    VDS_CURSOR = 0x06,
    VDS_PATCH = 0x07,
    VDS_STATS = 0x08,
    VDS_SESSION = 0x09,
    VDS_CLIPBOARD = 0x15,
    VDS_CLIP_HISTORY = 0x1B,

    VDS_HELLO = 0x10,
    VDS_INPUT = 0x11,
    VDS_KEYFRAME_REQ = 0x12,
    VDS_SET_QUALITY = 0x13,
    VDS_PING = 0x14,
    VDS_CLIPBOARD_SET = 0x16,
    VDS_CLIPBOARD_GET = 0x17,
    VDS_FLOW = 0x18,
    VDS_CLIP_PICK = 0x1C,
    VDS_CLIP_CLEAR = 0x1D,
    VDS_ACK = 0x1E,
    VDS_NACK = 0x1F,
};

#define VDS_HDR_SIZE 12
/* VDS3 frame header (16 bytes, big-endian):
 *   [u8 ver=3][u8 type][u8 flags][u8 channel][u32 seq][u32 ts_ms][u32 len]
 * Channels: 0 control, 1 video (VIDEO/PATCH), 2 input, 3 clipboard. */
#define VDS3_HDR_SIZE 16
#define VDS3_VERSION 3

/* Stream cache: recent VIDEO/PATCH frames (shared seq space) so a new client
 * gets the cached IDR + GOP immediately and a reconnecting client can resume
 * without a new keyframe. */
#define FRAME_RING_MAX 300
#define FRAME_RING_BYTES (12 * 1024 * 1024)
#define FRAME_MAX_CACHE (3 * 1024 * 1024)
#define IDR_CACHE_MAX (8 * 1024 * 1024)
#define REPLAY_MAX_BYTES (3 * 1024 * 1024)
#define REPLAY_MAX_FRAMES 240
#define REPLAY_GRACE_MS 1500
#define VDS_FLAG_KEY 0x01
#define VDS_CURSOR_HAS_IMAGE 0x01
#define VDS_PATCH_LZ4 0x01
#define VDS_PATCH_PALETTE 0x02
#define VDS_CODEC_AVC1 1

/* Hybrid Smart: small damage bounding boxes are sent as RGBA patches (no x264);
 * larger changes and keyframe requests use the 60fps H.264 video path. */
#define PATCH_MAX_PIXELS (24 * 1024)
#define PATCH_MAX_WIRE (32 * 1024)
#define VIDEO_HOLD_S 0.20

#define INPUT_MOVE 1
#define INPUT_BUTTON 2
#define INPUT_KEY 3

#define MAX_CLIENTS 12
#define HIGH_WATER (160 * 1024)
#define KEY_WATER (HIGH_WATER + 64 * 1024)
#define HARD_LIMIT (4 * 1024 * 1024)
#define MAX_CLIENT_MSG (256 * 1024)
#define MAX_HTTP_HEADER 16384
/* Clipboard text cap: must stay below MAX_CLIENT_MSG so a SET frame fits in one
 * WebSocket message. 128 KiB of UTF-8 is a very large amount of text. */
#define MAX_CLIPBOARD (128 * 1024)
#define CLIP_HIST_MAX 8
#define CLIP_HIST_ITEM_MAX (16 * 1024)
#define CLIP_HIST_PREVIEW 160

/* ---------------- logging / time ---------------- */

static int64_t g_start_ms;
static volatile sig_atomic_t g_stop = 0;
static volatile sig_atomic_t g_x_error = 0;

static int64_t now_ms(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (int64_t)ts.tv_sec * 1000 + ts.tv_nsec / 1000000;
}

/* Wall-clock milliseconds for timestamps the browser renders (clipboard history). */
static int64_t wall_ms(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_REALTIME, &ts);
    return (int64_t)ts.tv_sec * 1000 + ts.tv_nsec / 1000000;
}

static double mono_sec(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (double)ts.tv_sec + (double)ts.tv_nsec / 1e9;
}

static void logmsg(const char *fmt, ...)
{
    va_list ap;
    double t = (mono_sec() * 1000.0) - (double)g_start_ms;
    fprintf(stderr, "[vdesk %10.3f] ", t);
    va_start(ap, fmt);
    vfprintf(stderr, fmt, ap);
    va_end(ap);
    fputc('\n', stderr);
    fflush(stderr);
}

static void on_signal(int sig)
{
    g_stop = sig;
}

/* ---------------- big-endian helpers ---------------- */

static inline uint16_t rd16(const uint8_t *p)
{
    return (uint16_t)(((uint16_t)p[0] << 8) | p[1]);
}

static inline uint32_t rd32(const uint8_t *p)
{
    return ((uint32_t)p[0] << 24) | ((uint32_t)p[1] << 16) | ((uint32_t)p[2] << 8) | (uint32_t)p[3];
}

static inline void wr16(uint8_t *p, uint16_t v)
{
    p[0] = (uint8_t)(v >> 8);
    p[1] = (uint8_t)(v & 0xff);
}

static inline void wr32(uint8_t *p, uint32_t v)
{
    p[0] = (uint8_t)(v >> 24);
    p[1] = (uint8_t)((v >> 16) & 0xff);
    p[2] = (uint8_t)((v >> 8) & 0xff);
    p[3] = (uint8_t)(v & 0xff);
}

/* ---------------- growable buffer ---------------- */

typedef struct {
    uint8_t *data;
    size_t len;
    size_t cap;
    size_t off;
} buf_t;

static size_t buf_pending(const buf_t *b)
{
    return b->len - b->off;
}

static bool buf_reserve(buf_t *b, size_t extra)
{
    if (b->cap >= b->len && b->cap - b->len >= extra)
        return true;
    if (b->off > 0) {
        size_t pend = b->len - b->off;
        if (pend > 0)
            memmove(b->data, b->data + b->off, pend);
        b->len = pend;
        b->off = 0;
        if (b->cap - b->len >= extra)
            return true;
    }
    size_t ncap = b->cap ? b->cap : 4096;
    while (ncap - b->len < extra) {
        if (ncap > (size_t)1 << 30)
            return false;
        ncap *= 2;
    }
    uint8_t *nd = realloc(b->data, ncap);
    if (!nd)
        return false;
    b->data = nd;
    b->cap = ncap;
    return true;
}

static bool buf_append(buf_t *b, const void *p, size_t n)
{
    if (n == 0)
        return true;
    if (!buf_reserve(b, n))
        return false;
    memcpy(b->data + b->len, p, n);
    b->len += n;
    return true;
}

static void buf_consume(buf_t *b, size_t n)
{
    b->off += n;
    if (b->off >= b->len)
        b->off = b->len = 0;
}

/* ---------------- SHA1 + base64 (WebSocket handshake) ---------------- */

typedef struct {
    uint32_t h[5];
    uint64_t total;
    uint8_t block[64];
    size_t fill;
} sha1_t;

static uint32_t rol32(uint32_t v, int n)
{
    return (v << n) | (v >> (32 - n));
}

static void sha1_block(sha1_t *c, const uint8_t *p)
{
    uint32_t w[80];
    for (int i = 0; i < 16; i++)
        w[i] = rd32(p + i * 4);
    for (int i = 16; i < 80; i++)
        w[i] = rol32(w[i - 3] ^ w[i - 8] ^ w[i - 14] ^ w[i - 16], 1);
    uint32_t a = c->h[0], b = c->h[1], cc = c->h[2], d = c->h[3], e = c->h[4];
    for (int i = 0; i < 80; i++) {
        uint32_t f, k;
        if (i < 20) {
            f = (b & cc) | ((~b) & d);
            k = 0x5A827999u;
        } else if (i < 40) {
            f = b ^ cc ^ d;
            k = 0x6ED9EBA1u;
        } else if (i < 60) {
            f = (b & cc) | (b & d) | (cc & d);
            k = 0x8F1BBCDCu;
        } else {
            f = b ^ cc ^ d;
            k = 0xCA62C1D6u;
        }
        uint32_t t = rol32(a, 5) + f + e + k + w[i];
        e = d;
        d = cc;
        cc = rol32(b, 30);
        b = a;
        a = t;
    }
    c->h[0] += a;
    c->h[1] += b;
    c->h[2] += cc;
    c->h[3] += d;
    c->h[4] += e;
}

static void sha1_init(sha1_t *c)
{
    c->h[0] = 0x67452301u;
    c->h[1] = 0xEFCDAB89u;
    c->h[2] = 0x98BADCFEu;
    c->h[3] = 0x10325476u;
    c->h[4] = 0xC3D2E1F0u;
    c->total = 0;
    c->fill = 0;
}

static void sha1_update(sha1_t *c, const uint8_t *p, size_t n)
{
    c->total += n;
    while (n > 0) {
        size_t take = 64 - c->fill;
        if (take > n)
            take = n;
        memcpy(c->block + c->fill, p, take);
        c->fill += take;
        p += take;
        n -= take;
        if (c->fill == 64) {
            sha1_block(c, c->block);
            c->fill = 0;
        }
    }
}

static void sha1_final(sha1_t *c, uint8_t out[20])
{
    uint64_t bits = c->total * 8;
    uint8_t pad = 0x80, zero = 0;
    sha1_update(c, &pad, 1);
    while (c->fill != 56)
        sha1_update(c, &zero, 1);
    uint8_t lenb[8];
    for (int i = 0; i < 8; i++)
        lenb[i] = (uint8_t)(bits >> (56 - 8 * i));
    sha1_update(c, lenb, 8);
    for (int i = 0; i < 5; i++)
        wr32(out + i * 4, c->h[i]);
}

static void b64_encode(const uint8_t *in, size_t n, char *out)
{
    static const char tbl[] = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    size_t i = 0, o = 0;
    while (i + 3 <= n) {
        uint32_t v = ((uint32_t)in[i] << 16) | ((uint32_t)in[i + 1] << 8) | in[i + 2];
        out[o++] = tbl[(v >> 18) & 63];
        out[o++] = tbl[(v >> 12) & 63];
        out[o++] = tbl[(v >> 6) & 63];
        out[o++] = tbl[v & 63];
        i += 3;
    }
    if (i < n) {
        uint32_t v = (uint32_t)in[i] << 16;
        if (i + 1 < n)
            v |= (uint32_t)in[i + 1] << 8;
        out[o++] = tbl[(v >> 18) & 63];
        out[o++] = tbl[(v >> 12) & 63];
        out[o++] = (i + 1 < n) ? tbl[(v >> 6) & 63] : '=';
        out[o++] = '=';
    }
    out[o] = 0;
}

static void random_hex(char *out, size_t bytes)
{
    uint8_t b[32];
    bool ok = false;
    if (bytes > sizeof b)
        bytes = sizeof b;
    FILE *f = fopen("/dev/urandom", "rb");
    if (f) {
        ok = fread(b, 1, bytes, f) == bytes;
        fclose(f);
    }
    if (!ok) {
        uint64_t x = (uint64_t)now_ms() ^ ((uint64_t)getpid() << 32) ^ (uintptr_t)out;
        for (size_t i = 0; i < bytes; i++) {
            x = x * 6364136223846793005ULL + 1442695040888963407ULL;
            b[i] = (uint8_t)(x >> 33);
        }
    }
    static const char hx[] = "0123456789abcdef";
    for (size_t i = 0; i < bytes; i++) {
        out[i * 2] = hx[b[i] >> 4];
        out[i * 2 + 1] = hx[b[i] & 15];
    }
    out[bytes * 2] = 0;
}

/* ---------------- configuration ---------------- */

typedef struct {
    const char *display;
    const char *listen_host;
    int port;
    int fps;
    int crf;
    int maxrate; /* kbps */
    int threads;
    int keyint; /* 0 = no periodic IDR (on-demand only) */
    const char *preset;
} config_t;

/* ---------------- clients ---------------- */

enum { C_FREE = 0, C_HTTP, C_WS, C_CLOSING };

typedef struct client {
    int fd;
    int state;
    buf_t in, out;
    bool hello;
    bool ready;
    bool need_keyframe;
    uint8_t flow;          /* client-reported backpressure: 0 ok, 1 busy, 2 stalled */
    int64_t flow_at_ms;
    int64_t created_ms;
    int64_t closing_since;
    char ip[48];
    /* VDS3 */
    bool vds3;
    bool resumed;          /* this connection continued a live decoder */
    uint32_t tx_seq;       /* per-client control sequence */
    uint32_t last_ack;     /* highest VIDEO/PATCH seq acknowledged by the client */
    int64_t last_ack_ms;
    int64_t replay_until;  /* grace window after a cache/replay burst */
} client_t;

static client_t g_clients[MAX_CLIENTS];
static int g_listen_fd = -1;

/* ---------------- agent state ---------------- */

typedef struct {
    char *text;
    size_t len;
    int64_t ts;
    uint8_t src; /* 0 = desktop app, 1 = browser */
} clip_item_t;

typedef struct {
    uint32_t seq;
    uint8_t type;
    uint8_t flags;
    uint32_t len;
    uint8_t *data;
    int64_t ts;
} frame_entry_t;

typedef struct {
    config_t cfg;

    Display *dpy;
    Window root;
    int screen;
    int width, height;

    /* capture */
    XImage *img;
    bool use_shm;
    bool shm_attached;
    XShmSegmentInfo shminfo;
    Damage damage;
    bool have_damage;
    int damage_ev_base;
    bool dmg_valid;
    int dmg_x0, dmg_y0, dmg_x1, dmg_y1;
    uint64_t dmg_area;

    /* cursor */
    bool have_fixes;
    int fixes_ev_base;
    bool cursor_dirty;
    bool cursor_pos_dirty;
    double cursor_sync_at;
    int cursor_x, cursor_y;

    /* clipboard: the agent owns X11 CLIPBOARD/PRIMARY and serves requests, so
     * copy/paste works natively in every X11 app without xclip round-trips. */
    bool have_clip;          /* XFixes selection notifications available */
    Window clip_win;         /* hidden owner/requestor window */
    Atom atom_clipboard;
    Atom atom_primary;
    Atom atom_utf8;
    Atom atom_targets;
    Atom atom_text;
    Atom atom_text_plain;
    Atom atom_vdesk_prop;
    char *clip_text;
    size_t clip_len;
    size_t clip_cap;
    bool clip_owned_clip;
    int clip_read_idx;       /* target index being converted, -1 = idle */
    int clip_read_target;    /* client slot to answer, -1 = broadcast */
    clip_item_t clip_hist[CLIP_HIST_MAX]; /* most recent first, previews sent to clients */
    int clip_hist_n;

    /* 1 Hz stats push + client-driven flow control */
    int64_t stats_push_ms;
    uint64_t push_frames;
    uint64_t push_bytes;
    double push_enc_ms;
    uint64_t push_enc_n;

    /* keyboard layout map (core mapping: group 0, levels 0/1 per keycode) */
    KeySym *kmap;
    int kmap_per;
    int kmap_count;
    int64_t kmap_at_ms;
    KeyCode spare_kcs[16];
    KeySym spare_syms[16];
    int nspare;
    int spare_next;
    bool kdown[256];
    bool ksynth_shift[256];
    bool shift_client_down;
    bool synth_shift_held;
    KeyCode shift_l;
    unsigned int buttons_down;

    /* encoder */
    x264_t *enc;
    x264_param_t param;
    x264_picture_t pic_in;
    x264_picture_t pic_out;
    bool pic_inited;
    int64_t pts;
    uint8_t *enc_out;
    size_t enc_out_cap;
    uint8_t sps[256];
    int sps_len;
    uint8_t pps[256];
    int pps_len;
    uint8_t avcc[640];
    size_t avcc_len;

    /* hybrid patch fast path buffers */
    uint8_t *patch_rgba;
    size_t patch_rgba_cap;
    uint8_t *patch_comp;
    size_t patch_comp_cap;
    uint8_t *patch_wire;
    size_t patch_wire_cap;
    uint8_t *pal_idx;      /* packed 4-bit indices for the palette candidate */
    size_t pal_idx_cap;
    uint8_t *pal_comp;     /* LZ4 of the packed indices */
    size_t pal_comp_cap;

    /* main loop state */
    bool dirty;
    bool video_mode;      /* H.264 streaming active (hysteresis vs patch mode) */
    bool video_force_idr; /* next video frame must be IDR (patch-fallback) */
    double last_video_at; /* monotonic seconds of last real video frame */
    int small_streak;     /* consecutive small-damage slots while in video mode */
    double patch_retry_at;  /* backoff before retrying a failed patch */
    double patch_fail_hold; /* current backoff seconds */
    double next_frame_at; /* monotonic seconds */
    bool pending_real;    /* last real capture is still inside x264 (frame threads) */
    int frame_delay;      /* x264 frame-thread delay (1 with threads=2) */
    int64_t retry_after_ms;
    uint32_t video_seq;
    uint32_t patch_seq;
    uint64_t total_frames;
    uint64_t total_keys;
    uint64_t total_patches;

    /* stats window */
    int64_t stat_start_ms;
    uint64_t stat_frames;
    uint64_t stat_bytes;
    uint64_t stat_keys;
    double stat_enc_s;
    uint64_t stat_caps;
    double stat_cap_s;
    double stat_cvt_s;
    double stat_x264_s;
    uint64_t stat_patches;
    uint64_t stat_patch_bytes;
    double stat_patch_s;

    /* VDS3 stream cache: ring of recent VIDEO/PATCH frames + last IDR */
    frame_entry_t ring[FRAME_RING_MAX];
    int ring_head;       /* index of the oldest entry */
    int ring_count;
    size_t ring_bytes;
    uint32_t stream_seq; /* shared sequence for VIDEO + PATCH (VDS3) */
    uint8_t *idr_data;
    uint32_t idr_len;
    uint32_t idr_seq;
    int64_t idr_ms;
    uint32_t resumes;
} agent_t;

static agent_t g_agent;
static char g_session[17];

/* forward declarations */
static void client_close(client_t *c, const char *reason);
static void handle_input(const uint8_t *p, size_t n);
static bool capture_frame(agent_t *a);
static int submit_picture(agent_t *a, int type, bool *out_key, const uint8_t **out_data, size_t *out_len);
static void broadcast_video(agent_t *a, bool is_key, const uint8_t *data, size_t len);
static void send_cursor(agent_t *a, bool include_image, bool query_pointer);
static void send_config(client_t *c);
static void enc_set_quality(agent_t *a, int crf, int maxrate, int fps);

/* ---------------- WebSocket helpers ---------------- */

static void ws_send_raw(client_t *c, uint8_t opcode, const void *payload, size_t plen)
{
    if (c->state != C_WS)
        return;
    uint8_t hdr[10];
    size_t hlen = 2;
    hdr[0] = (uint8_t)(0x80 | (opcode & 0x0f));
    if (plen < 126) {
        hdr[1] = (uint8_t)plen;
    } else if (plen <= 0xffff) {
        hdr[1] = 126;
        hdr[2] = (uint8_t)(plen >> 8);
        hdr[3] = (uint8_t)(plen & 0xff);
        hlen = 4;
    } else {
        hdr[1] = 127;
        for (int i = 0; i < 8; i++)
            hdr[2 + i] = (uint8_t)((uint64_t)plen >> (56 - 8 * i));
        hlen = 10;
    }
    buf_append(&c->out, hdr, hlen);
    if (plen > 0)
        buf_append(&c->out, payload, plen);
}

static uint8_t vds_channel(uint8_t type)
{
    switch (type) {
    case VDS_VIDEO:
    case VDS_PATCH:
        return 1;
    case VDS_INPUT:
        return 2;
    case VDS_CLIPBOARD:
    case VDS_CLIPBOARD_SET:
    case VDS_CLIPBOARD_GET:
    case VDS_CLIP_HISTORY:
    case VDS_CLIP_PICK:
    case VDS_CLIP_CLEAR:
        return 3;
    default:
        return 0;
    }
}

static void ws_frame_header(buf_t *out, size_t total)
{
    uint8_t hdr[10];
    size_t hlen = 2;
    hdr[0] = 0x82; /* FIN + binary */
    if (total < 126) {
        hdr[1] = (uint8_t)total;
    } else if (total <= 0xffff) {
        hdr[1] = 126;
        hdr[2] = (uint8_t)(total >> 8);
        hdr[3] = (uint8_t)(total & 0xff);
        hlen = 4;
    } else {
        hdr[1] = 127;
        for (int i = 0; i < 8; i++)
            hdr[2 + i] = (uint8_t)((uint64_t)total >> (56 - 8 * i));
        hlen = 10;
    }
    buf_append(out, hdr, hlen);
}

static void ws_send_vds_seq(client_t *c, uint8_t type, uint8_t flags, uint32_t seq, const void *payload, size_t plen)
{
    if (c->state != C_WS)
        return;
    if (c->vds3) {
        ws_frame_header(&c->out, VDS3_HDR_SIZE + plen);
        uint8_t vh[VDS3_HDR_SIZE];
        vh[0] = VDS3_VERSION;
        vh[1] = type;
        vh[2] = flags;
        vh[3] = vds_channel(type);
        wr32(vh + 4, seq);
        wr32(vh + 8, (uint32_t)(now_ms() & 0xffffffff));
        wr32(vh + 12, (uint32_t)plen);
        buf_append(&c->out, vh, VDS3_HDR_SIZE);
        if (plen > 0)
            buf_append(&c->out, payload, plen);
        return;
    }
    ws_frame_header(&c->out, VDS_HDR_SIZE + plen);
    uint8_t vh[VDS_HDR_SIZE];
    vh[0] = type;
    vh[1] = flags;
    vh[2] = 0;
    vh[3] = 0;
    wr32(vh + 4, (uint32_t)plen);
    wr32(vh + 8, seq);
    buf_append(&c->out, vh, VDS_HDR_SIZE);
    if (plen > 0)
        buf_append(&c->out, payload, plen);
}

static void ws_send_vds(client_t *c, uint8_t type, uint8_t flags, uint32_t seq, const void *payload, size_t plen)
{
    if (c->state != C_WS)
        return;
    if (c->vds3 && seq == 0 && type != VDS_VIDEO && type != VDS_PATCH)
        seq = ++c->tx_seq;
    ws_send_vds_seq(c, type, flags, seq, payload, plen);
}

static void ws_send_close(client_t *c, uint16_t code)
{
    if (c->state != C_WS)
        return;
    uint8_t payload[2];
    wr16(payload, code);
    ws_send_raw(c, 0x8, payload, 2);
    if (c->state == C_WS) {
        c->state = C_CLOSING;
        c->closing_since = now_ms();
    }
}

static void ws_fail(client_t *c, uint16_t code)
{
    logmsg("closing websocket %s: code %u", c->ip, code);
    ws_send_close(c, code);
}

static void send_error(client_t *c, const char *code, const char *msg)
{
    char json[320];
    snprintf(json, sizeof json, "{\"code\":\"%s\",\"message\":\"%s\"}", code, msg);
    ws_send_vds(c, VDS_ERROR, 0, 0, json, strlen(json));
}

static void send_config(client_t *c)
{
    agent_t *a = &g_agent;
    uint8_t buf[1024];
    wr16(buf + 0, (uint16_t)a->width);
    wr16(buf + 2, (uint16_t)a->height);
    buf[4] = (uint8_t)a->cfg.fps;
    buf[5] = VDS_CODEC_AVC1;
    wr16(buf + 6, (uint16_t)a->avcc_len);
    memcpy(buf + 8, a->avcc, a->avcc_len);
    ws_send_vds(c, VDS_CONFIG, 0, 0, buf, 8 + a->avcc_len);
}

/* ---------------- VDS3 stream cache (keyframe + resume) ---------------- */

static void ring_clear(agent_t *a)
{
    for (int i = 0; i < FRAME_RING_MAX; i++) {
        free(a->ring[i].data);
        a->ring[i].data = NULL;
    }
    a->ring_head = 0;
    a->ring_count = 0;
    a->ring_bytes = 0;
}

static void ring_push(agent_t *a, uint8_t type, uint8_t flags, uint32_t seq, const uint8_t *data, size_t len)
{
    if (len > FRAME_MAX_CACHE) {
        /* Too large to cache: drop history so a replay never has a hole. */
        ring_clear(a);
        return;
    }
    while (a->ring_count > 0 &&
           (a->ring_count >= FRAME_RING_MAX || a->ring_bytes + len > FRAME_RING_BYTES)) {
        frame_entry_t *old = &a->ring[a->ring_head];
        a->ring_bytes -= old->len;
        free(old->data);
        old->data = NULL;
        a->ring_head = (a->ring_head + 1) % FRAME_RING_MAX;
        a->ring_count--;
    }
    uint8_t *copy = malloc(len ? len : 1);
    if (!copy) {
        ring_clear(a);
        return;
    }
    memcpy(copy, data, len);
    int idx = (a->ring_head + a->ring_count) % FRAME_RING_MAX;
    a->ring[idx].seq = seq;
    a->ring[idx].type = type;
    a->ring[idx].flags = flags;
    a->ring[idx].len = (uint32_t)len;
    a->ring[idx].data = copy;
    a->ring[idx].ts = now_ms();
    a->ring_count++;
    a->ring_bytes += len;
}

static frame_entry_t *ring_find(agent_t *a, uint32_t seq)
{
    for (int i = 0; i < a->ring_count; i++) {
        frame_entry_t *e = &a->ring[(a->ring_head + i) % FRAME_RING_MAX];
        if (e->seq == seq)
            return e;
    }
    return NULL;
}

/* True when every frame after `after_seq` is still cached, contiguous and
 * small enough to replay in one burst. */
static bool ring_can_replay(agent_t *a, uint32_t after_seq, size_t *out_bytes, int *out_count)
{
    size_t bytes = 0;
    int count = 0;
    bool found = false;
    uint32_t expect = after_seq + 1;
    for (int i = 0; i < a->ring_count; i++) {
        frame_entry_t *e = &a->ring[(a->ring_head + i) % FRAME_RING_MAX];
        if (e->seq <= after_seq)
            continue;
        if (!found) {
            if (e->seq != expect)
                return false;
            found = true;
        } else if (e->seq != expect) {
            return false;
        }
        expect++;
        bytes += e->len;
        count++;
        if (bytes > REPLAY_MAX_BYTES || count > REPLAY_MAX_FRAMES)
            return false;
    }
    if (!found && after_seq != a->stream_seq)
        return false;
    if (out_bytes)
        *out_bytes = bytes;
    if (out_count)
        *out_count = count;
    return true;
}

static void ring_replay(client_t *c, agent_t *a, uint32_t after_seq)
{
    for (int i = 0; i < a->ring_count; i++) {
        frame_entry_t *e = &a->ring[(a->ring_head + i) % FRAME_RING_MAX];
        if (e->seq <= after_seq)
            continue;
        if (buf_pending(&c->out) > HARD_LIMIT) {
            /* Socket is already congested: a fresh IDR will catch this client up. */
            c->need_keyframe = true;
            return;
        }
        ws_send_vds_seq(c, e->type, e->flags, e->seq, e->data, e->len);
    }
    /* The burst is already caught up with the live stream: allow it to drain
     * without being treated as a slow consumer for a moment. */
    c->replay_until = now_ms() + REPLAY_GRACE_MS;
}

static void idr_cache_set(agent_t *a, uint32_t seq, const uint8_t *data, size_t len)
{
    if (len == 0 || len > IDR_CACHE_MAX)
        return;
    uint8_t *copy = malloc(len);
    if (!copy)
        return;
    memcpy(copy, data, len);
    free(a->idr_data);
    a->idr_data = copy;
    a->idr_len = (uint32_t)len;
    a->idr_seq = seq;
    a->idr_ms = now_ms();
}

static void send_session(client_t *c, bool resumed, bool idr)
{
    char json[256];
    snprintf(json, sizeof json,
             "{\"proto\":%d,\"resumed\":%s,\"idr\":%s,\"seq\":%u,\"session\":\"%s\"}",
             VDS3_VERSION, resumed ? "true" : "false", idr ? "true" : "false",
             g_agent.stream_seq, g_session);
    ws_send_vds(c, VDS_SESSION, 0, 0, json, strlen(json));
}

/* ---------------- clipboard (X11 CLIPBOARD/PRIMARY) ---------------- */

/* Targets tried in order when reading a foreign selection. GTK/Qt/Chromium
 * advertise UTF8_STRING; text/plain;charset=utf-8 is the ICCCM fallback and
 * STRING the legacy Latin-1 one. */
static const char *clip_target_names[3] = {
    "UTF8_STRING", "text/plain;charset=utf-8", "STRING"
};
#define CLIP_TARGET_COUNT 3

static void clip_send(agent_t *a, int only_client, uint8_t flags, const char *text, size_t len)
{
    (void)a;
    for (int i = 0; i < MAX_CLIENTS; i++) {
        client_t *c = &g_clients[i];
        if (c->state != C_WS || !c->ready)
            continue;
        if (only_client >= 0 && i != only_client)
            continue;
        if (only_client < 0 && buf_pending(&c->out) > HIGH_WATER)
            continue; /* slow client: never queue a clipboard behind video */
        ws_send_vds(c, VDS_CLIPBOARD, flags, 0, text, len);
    }
}

/* Become the owner of CLIPBOARD (and PRIMARY when asked) and keep the text so
 * SelectionRequest can be answered for as long as we own it. */
static bool clip_own(agent_t *a, const char *text, size_t len)
{
    if (len > MAX_CLIPBOARD)
        len = MAX_CLIPBOARD;
    if (len + 1 > a->clip_cap) {
        size_t cap = len + 4096;
        char *p = realloc(a->clip_text, cap);
        if (!p)
            return false;
        a->clip_text = p;
        a->clip_cap = cap;
    }
    if (len)
        memcpy(a->clip_text, text, len);
    a->clip_text[len] = 0;
    a->clip_len = len;
    if (!a->dpy || !a->clip_win || !a->atom_clipboard)
        return false;
    XSetSelectionOwner(a->dpy, a->atom_clipboard, a->clip_win, CurrentTime);
    XSetSelectionOwner(a->dpy, a->atom_primary, a->clip_win, CurrentTime);
    XFlush(a->dpy);
    a->clip_owned_clip = (XGetSelectionOwner(a->dpy, a->atom_clipboard) == a->clip_win);
    return a->clip_owned_clip;
}

static void clip_request(agent_t *a, int target_idx, int reply_client)
{
    if (!a->dpy || !a->clip_win || !a->atom_clipboard)
        return;
    if (target_idx < 0 || target_idx >= CLIP_TARGET_COUNT)
        target_idx = 0;
    a->clip_read_idx = target_idx;
    a->clip_read_target = reply_client;
    Atom target = XInternAtom(a->dpy, clip_target_names[target_idx], False);
    XDeleteProperty(a->dpy, a->clip_win, a->atom_vdesk_prop);
    XConvertSelection(a->dpy, a->atom_clipboard, target, a->atom_vdesk_prop, a->clip_win, CurrentTime);
    XFlush(a->dpy);
}

/* Answer an application asking for the selection we own. */
static void clip_serve_request(agent_t *a, XSelectionRequestEvent *req)
{
    XSelectionEvent ev;
    memset(&ev, 0, sizeof ev);
    ev.type = SelectionNotify;
    ev.display = req->display;
    ev.requestor = req->requestor;
    ev.selection = req->selection;
    ev.target = req->target;
    ev.time = req->time;
    Atom prop = req->property != None ? req->property : req->target;
    ev.property = prop;

    bool ours = (req->selection == a->atom_clipboard) || (req->selection == a->atom_primary);
    Atom type = None;
    int format = 8;
    const unsigned char *data = NULL;
    unsigned long nitems = 0;
    Atom targets[8];
    unsigned long ntargets = 0;

    if (!ours) {
        ev.property = None;
    } else if (req->target == a->atom_targets) {
        targets[ntargets++] = a->atom_targets;
        targets[ntargets++] = a->atom_utf8;
        targets[ntargets++] = a->atom_text_plain;
        targets[ntargets++] = a->atom_text;
        targets[ntargets++] = XA_STRING;
        type = XA_ATOM;
        format = 32;
        data = (const unsigned char *)targets;
        nitems = ntargets;
    } else if (req->target == a->atom_utf8 || req->target == a->atom_text_plain ||
               req->target == a->atom_text || req->target == XA_STRING) {
        type = req->target;
        data = (const unsigned char *)(a->clip_text ? a->clip_text : "");
        nitems = (unsigned long)a->clip_len;
    } else {
        ev.property = None;
    }

    if (ev.property != None && type != None) {
        XChangeProperty(a->dpy, req->requestor, prop, type, format, PropModeReplace, data, (int)nitems);
    } else {
        ev.property = None;
    }
    XSendEvent(a->dpy, req->requestor, False, 0, (XEvent *)&ev);
    XFlush(a->dpy);
}

static size_t utf8_safe_len(const char *s, size_t len)
{
    if (len == 0)
        return 0;
    size_t i = len;
    int back = 0;
    while (i > 0 && back < 4 && (((unsigned char)s[i - 1] & 0xC0) == 0x80)) {
        i--;
        back++;
    }
    if (i == 0)
        return len;
    unsigned char lead = (unsigned char)s[i - 1];
    int need = 1;
    if ((lead & 0x80) == 0)
        need = 1;
    else if ((lead & 0xE0) == 0xC0)
        need = 2;
    else if ((lead & 0xF0) == 0xE0)
        need = 3;
    else if ((lead & 0xF8) == 0xF0)
        need = 4;
    size_t have = len - (i - 1);
    if (have < (size_t)need)
        return i - 1;
    return len;
}

static size_t json_escape(const char *src, size_t len, char *dst, size_t dstsz)
{
    size_t o = 0;
    for (size_t i = 0; i < len && o + 8 < dstsz; i++) {
        unsigned char c = (unsigned char)src[i];
        if (c == '"' || c == '\\') {
            dst[o++] = '\\';
            dst[o++] = (char)c;
        } else if (c == '\n') {
            dst[o++] = '\\';
            dst[o++] = 'n';
        } else if (c == '\r') {
            dst[o++] = '\\';
            dst[o++] = 'r';
        } else if (c == '\t') {
            dst[o++] = '\\';
            dst[o++] = 't';
        } else if (c < 0x20) {
            dst[o++] = ' ';
        } else {
            dst[o++] = (char)c;
        }
    }
    dst[o] = 0;
    return o;
}

static void clip_history_broadcast(agent_t *a);

static void clip_history_add(agent_t *a, const char *text, size_t len, uint8_t src)
{
    if (!text || len == 0 || len > CLIP_HIST_ITEM_MAX)
        return;
    /* Duplicate: drop the old copy so the entry moves to the front. */
    for (int i = 0; i < a->clip_hist_n; i++) {
        clip_item_t *it = &a->clip_hist[i];
        if (it->len == len && memcmp(it->text, text, len) == 0) {
            free(it->text);
            for (int j = i; j + 1 < a->clip_hist_n; j++)
                a->clip_hist[j] = a->clip_hist[j + 1];
            a->clip_hist_n--;
            break;
        }
    }
    if (a->clip_hist_n == CLIP_HIST_MAX) {
        free(a->clip_hist[CLIP_HIST_MAX - 1].text);
        a->clip_hist_n--;
    }
    for (int j = a->clip_hist_n; j > 0; j--)
        a->clip_hist[j] = a->clip_hist[j - 1];
    char *copy = malloc(len + 1);
    if (!copy)
        return;
    memcpy(copy, text, len);
    copy[len] = 0;
    a->clip_hist[0].text = copy;
    a->clip_hist[0].len = len;
    a->clip_hist[0].ts = wall_ms();
    a->clip_hist[0].src = src;
    a->clip_hist_n++;
    clip_history_broadcast(a);
}

static void clip_history_clear(agent_t *a)
{
    for (int i = 0; i < a->clip_hist_n; i++) {
        free(a->clip_hist[i].text);
        a->clip_hist[i].text = NULL;
        a->clip_hist[i].len = 0;
    }
    a->clip_hist_n = 0;
    clip_history_broadcast(a);
}

static size_t clip_history_json(agent_t *a, char *out, size_t outsz)
{
    size_t o = (size_t)snprintf(out, outsz, "{\"items\":[");
    for (int i = 0; i < a->clip_hist_n && o + 64 < outsz; i++) {
        clip_item_t *it = &a->clip_hist[i];
        size_t plen = it->len > CLIP_HIST_PREVIEW ? CLIP_HIST_PREVIEW : it->len;
        plen = utf8_safe_len(it->text, plen);
        char raw[CLIP_HIST_PREVIEW + 1];
        memcpy(raw, it->text, plen);
        raw[plen] = 0;
        char esc[CLIP_HIST_PREVIEW * 2 + 16];
        json_escape(raw, plen, esc, sizeof esc);
        bool cut = plen < it->len;
        int n = snprintf(out + o, outsz - o,
                         "%s{\"i\":%d,\"src\":%d,\"ts\":%lld,\"len\":%zu,\"preview\":\"%s%s\"}",
                         i ? "," : "", i, (int)it->src, (long long)it->ts, it->len, esc,
                         cut ? "\xe2\x80\xa6" : "");
        if (n < 0 || (size_t)n >= outsz - o)
            break;
        o += (size_t)n;
    }
    o += (size_t)snprintf(out + o, outsz - o, "]}");
    return o;
}

static void clip_history_send(client_t *c)
{
    char json[4096];
    size_t n = clip_history_json(&g_agent, json, sizeof json);
    ws_send_vds(c, VDS_CLIP_HISTORY, 0, 0, json, n);
}

static void clip_history_broadcast(agent_t *a)
{
    char json[4096];
    size_t n = clip_history_json(a, json, sizeof json);
    for (int i = 0; i < MAX_CLIENTS; i++) {
        client_t *c = &g_clients[i];
        if (c->state != C_WS || !c->ready)
            continue;
        if (buf_pending(&c->out) > HIGH_WATER)
            continue;
        ws_send_vds(c, VDS_CLIP_HISTORY, 0, 0, json, n);
    }
}

static void clip_history_pick(agent_t *a, int idx)
{
    if (idx < 0 || idx >= a->clip_hist_n)
        return;
    clip_item_t it = a->clip_hist[idx];
    for (int j = idx; j > 0; j--)
        a->clip_hist[j] = a->clip_hist[j - 1];
    a->clip_hist[0] = it;
    a->clip_hist[0].ts = wall_ms();
    if (clip_own(a, a->clip_hist[0].text, a->clip_hist[0].len)) {
        /* Shared clipboard: mirror the picked text to every client too. */
        clip_send(a, -1, 0, a->clip_hist[0].text, a->clip_hist[0].len);
    }
    clip_history_broadcast(a);
}

static void clip_handle_notify(agent_t *a, XSelectionEvent *ev)
{
    if (ev->requestor != a->clip_win || ev->selection != a->atom_clipboard)
        return;
    if (ev->property == None) {
        /* Owner refused this target: fall back to the next encoding. */
        if (a->clip_read_idx >= 0 && a->clip_read_idx + 1 < CLIP_TARGET_COUNT) {
            clip_request(a, a->clip_read_idx + 1, a->clip_read_target);
        } else {
            a->clip_read_idx = -1;
        }
        return;
    }
    Atom actual_type = None;
    int actual_format = 0;
    unsigned long nitems = 0, bytes_after = 0;
    unsigned char *prop = NULL;
    int rc = XGetWindowProperty(a->dpy, a->clip_win, a->atom_vdesk_prop, 0,
                                (long)(MAX_CLIPBOARD / 4 + 16), True, AnyPropertyType, &actual_type,
                                &actual_format, &nitems, &bytes_after, &prop);
    if (rc == Success && prop) {
        size_t len = actual_format == 8 ? (size_t)nitems : 0;
        if (len > MAX_CLIPBOARD)
            len = MAX_CLIPBOARD;
        if (len > 0) {
            int target = a->clip_read_target;
            /* flags=1 marks a direct reply to CLIPBOARD_GET (a broadcast is
             * flags=0); the client mirrors both. */
            clip_send(a, target, target >= 0 ? 1 : 0, (const char *)prop, len);
            clip_history_add(a, (const char *)prop, len, 0);
        }
        XFree(prop);
    }
    a->clip_read_idx = -1;
}

/* ---------------- HTTP request handling ---------------- */

static bool header_get(const char *hdrs, const char *name, char *out, size_t outsz)
{
    size_t nlen = strlen(name);
    const char *p = hdrs;
    while (p && *p) {
        const char *eol = strstr(p, "\r\n");
        if (!eol)
            eol = p + strlen(p);
        if ((size_t)(eol - p) > nlen && strncasecmp(p, name, nlen) == 0 && p[nlen] == ':') {
            const char *v = p + nlen + 1;
            while (v < eol && (*v == ' ' || *v == '\t'))
                v++;
            size_t vl = (size_t)(eol - v);
            while (vl > 0 && (v[vl - 1] == ' ' || v[vl - 1] == '\t'))
                vl--;
            if (vl >= outsz)
                vl = outsz - 1;
            memcpy(out, v, vl);
            out[vl] = 0;
            return true;
        }
        p = (*eol) ? eol + 2 : eol;
    }
    return false;
}

static void str_lower(char *s)
{
    for (; *s; s++)
        *s = (char)tolower((unsigned char)*s);
}

/* Extract lowercase hostname (without scheme/port/path) from an Origin header. */
static void origin_host(const char *origin, char *out, size_t outsz)
{
    const char *p = strstr(origin, "://");
    p = p ? p + 3 : origin;
    size_t i = 0;
    if (*p == '[') {
        while (p[i] && p[i] != ']' && i + 1 < outsz)
            i++;
        if (p[i] == ']' && i + 1 < outsz)
            i++;
    } else {
        while (p[i] && p[i] != ':' && p[i] != '/' && i + 1 < outsz)
            i++;
    }
    size_t k = 0;
    for (size_t j = 0; j < i && k + 1 < outsz; j++)
        out[k++] = (char)tolower((unsigned char)p[j]);
    out[k] = 0;
}

/* Extract lowercase hostname from a Host header (strips :port, keeps [v6]). */
static void host_normalize(const char *host, char *out, size_t outsz)
{
    size_t i = 0;
    if (host[0] == '[') {
        while (host[i] && host[i] != ']' && i + 1 < outsz)
            i++;
        if (host[i] == ']' && i + 1 < outsz)
            i++;
    } else {
        while (host[i] && host[i] != ':' && host[i] != '/' && i + 1 < outsz)
            i++;
    }
    size_t k = 0;
    for (size_t j = 0; j < i && k + 1 < outsz; j++)
        out[k++] = (char)tolower((unsigned char)host[j]);
    out[k] = 0;
}

static void http_respond(client_t *c, int code, const char *reason, const char *ctype,
                         const char *extra, const void *body, size_t blen)
{
    char hdr[1024];
    int n = snprintf(hdr, sizeof hdr,
                     "HTTP/1.1 %d %s\r\nServer: vdesk\r\nContent-Type: %s\r\nContent-Length: %zu\r\n"
                     "Cache-Control: no-store\r\nConnection: close\r\n%s\r\n",
                     code, reason, ctype ? ctype : "text/plain; charset=utf-8", blen, extra ? extra : "");
    if (n > 0) {
        if ((size_t)n > sizeof hdr)
            n = (int)sizeof hdr;
        buf_append(&c->out, hdr, (size_t)n);
    }
    if (blen > 0)
        buf_append(&c->out, body, blen);
    c->state = C_CLOSING;
    c->closing_since = now_ms();
}

static void ws_process(client_t *c);

static void send_health(client_t *c)
{
    agent_t *a = &g_agent;
    int nclients = 0;
    for (int i = 0; i < MAX_CLIENTS; i++)
        if (g_clients[i].state == C_WS && g_clients[i].ready)
            nclients++;
    char body[640];
    snprintf(body, sizeof body,
             "{\"ok\":true,\"service\":\"vdesk-agent\",\"version\":\"%s\",\"width\":%d,\"height\":%d,"
             "\"fps\":%d,\"preset\":\"%s\",\"crf\":%d,\"clients\":%d,\"frames\":%llu,\"keyframes\":%llu,"
             "\"patches\":%llu,\"video_mode\":%s,\"video_seq\":%u,\"shm\":%s,\"damage\":%s,\"cursor\":%s,"
             "\"uptime_s\":%lld}",
             VDESK_VERSION, a->width, a->height, a->cfg.fps, a->cfg.preset, a->cfg.crf, nclients,
             (unsigned long long)a->total_frames, (unsigned long long)a->total_keys,
             (unsigned long long)a->total_patches, a->video_mode ? "true" : "false", a->video_seq,
             a->use_shm ? "true" : "false", a->have_damage ? "true" : "false",
             a->have_fixes ? "true" : "false", (long long)((now_ms() - g_start_ms) / 1000));
    http_respond(c, 200, "OK", "application/json", NULL, body, strlen(body));
}

static void handle_http(client_t *c)
{
    const char *base = (const char *)c->in.data + c->in.off;
    size_t pend = buf_pending(&c->in);
    const char *end = memmem(base, pend, "\r\n\r\n", 4);
    if (!end) {
        if (pend > MAX_HTTP_HEADER) {
            http_respond(c, 431, "Request Header Fields Too Large", NULL, NULL, "Too large\n", 10);
        }
        return;
    }
    size_t hdr_len = (size_t)(end - base) + 4;
    if (hdr_len > MAX_HTTP_HEADER) {
        http_respond(c, 431, "Request Header Fields Too Large", NULL, NULL, "Too large\n", 10);
        return;
    }
    char hdr[MAX_HTTP_HEADER + 1];
    memcpy(hdr, base, hdr_len);
    hdr[hdr_len] = 0;

    char method[8] = {0}, path[512] = {0}, proto[16] = {0};
    if (sscanf(hdr, "%7s %511s %15s", method, path, proto) != 3) {
        http_respond(c, 400, "Bad Request", NULL, NULL, "Bad request\n", 12);
        return;
    }
    char *q = strchr(path, '?');
    if (q)
        *q = 0;

    if (strcmp(path, "/healthz") == 0) {
        if (strcmp(method, "GET") != 0 && strcmp(method, "HEAD") != 0) {
            http_respond(c, 405, "Method Not Allowed", NULL, NULL, "Method not allowed\n", 19);
            return;
        }
        send_health(c);
        return;
    }
    if (strcmp(path, "/ws") != 0) {
        http_respond(c, 404, "Not Found", NULL, NULL, "Not found\n", 10);
        return;
    }
    if (strcmp(method, "GET") != 0) {
        http_respond(c, 405, "Method Not Allowed", NULL, NULL, "Method not allowed\n", 19);
        return;
    }

    char upgrade[64], key[128], version[32], origin[512], host[256];
    if (!header_get(hdr, "Upgrade", upgrade, sizeof upgrade) || !header_get(hdr, "Sec-WebSocket-Key", key, sizeof key) ||
        !header_get(hdr, "Sec-WebSocket-Version", version, sizeof version)) {
        http_respond(c, 400, "Bad Request", NULL, NULL, "WebSocket upgrade required\n", 26);
        return;
    }
    str_lower(upgrade);
    if (!strstr(upgrade, "websocket") || strcmp(version, "13") != 0 || key[0] == 0) {
        http_respond(c, 400, "Bad Request", NULL, NULL, "WebSocket upgrade required\n", 26);
        return;
    }

    if (header_get(hdr, "Origin", origin, sizeof origin) && origin[0]) {
        char oh[256] = {0}, hh[256] = {0};
        origin_host(origin, oh, sizeof oh);
        if (!header_get(hdr, "Host", host, sizeof host)) {
            http_respond(c, 403, "Forbidden", NULL, NULL, "Origin rejected\n", 16);
            return;
        }
        host_normalize(host, hh, sizeof hh);
        if (oh[0] == 0 || strcmp(oh, hh) != 0) {
            logmsg("rejecting websocket from %s: Origin %s host %s mismatch", c->ip, origin, hh);
            http_respond(c, 403, "Forbidden", NULL, NULL, "Origin rejected\n", 16);
            return;
        }
    }

    char concat[256];
    snprintf(concat, sizeof concat, "%s258EAFA5-E914-47DA-95CA-C5AB0DC85B11", key);
    sha1_t sh;
    uint8_t digest[20];
    sha1_init(&sh);
    sha1_update(&sh, (const uint8_t *)concat, strlen(concat));
    sha1_final(&sh, digest);
    char accept[64];
    b64_encode(digest, sizeof digest, accept);

    char resp[512];
    int rn = snprintf(resp, sizeof resp,
                      "HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                      "Sec-WebSocket-Accept: %s\r\n\r\n",
                      accept);
    buf_append(&c->out, resp, (size_t)rn);
    buf_consume(&c->in, hdr_len);
    c->state = C_WS;
    c->hello = false;
    c->ready = false;
    c->need_keyframe = false;
    logmsg("websocket open: %s", c->ip);

    char welcome[448];
    snprintf(welcome, sizeof welcome,
             "{\"proto\":3,\"server\":\"vdesk\",\"version\":\"%s\",\"session\":\"%s\","
             "\"width\":%d,\"height\":%d,\"fps\":%d,"
             "\"caps\":[\"avc1\",\"clipboard-history\",\"flow-control\",\"stats\","
             "\"vds3\",\"resume\",\"ack\",\"keyframe-cache\"]}",
             VDESK_VERSION, g_session, g_agent.width, g_agent.height, g_agent.cfg.fps);
    ws_send_vds(c, VDS_WELCOME, 0, 0, welcome, strlen(welcome));

    if (buf_pending(&c->in) > 0)
        ws_process(c);
}

/* ---------------- VDS client -> server ---------------- */

static int json_proto(const uint8_t *body, size_t len)
{
    char tmp[512];
    size_t n = len < sizeof tmp - 1 ? len : sizeof tmp - 1;
    memcpy(tmp, body, n);
    tmp[n] = 0;
    const char *p = strstr(tmp, "\"proto\"");
    if (!p)
        return -1;
    p = strchr(p + 7, ':');
    if (!p)
        return -1;
    p++;
    while (*p == ' ' || *p == '\t')
        p++;
    if (!(*p == '-' || (*p >= '0' && *p <= '9')))
        return -1;
    return atoi(p);
}

static bool json_resume(const uint8_t *body, size_t len, char *sess, size_t sesssz, uint32_t *seq)
{
    char tmp[768];
    size_t n = len < sizeof tmp - 1 ? len : sizeof tmp - 1;
    memcpy(tmp, body, n);
    tmp[n] = 0;
    const char *r = strstr(tmp, "\"resume\"");
    if (!r)
        return false;
    const char *s = strstr(r, "\"session\"");
    if (!s)
        return false;
    s = strchr(s + 9, ':');
    if (!s)
        return false;
    s++;
    while (*s == ' ' || *s == '\t')
        s++;
    if (*s != '"')
        return false;
    s++;
    size_t i = 0;
    while (*s && *s != '"' && i + 1 < sesssz)
        sess[i++] = *s++;
    sess[i] = 0;
    if (*s != '"')
        return false;
    const char *q = strstr(r, "\"seq\"");
    if (!q)
        return false;
    q = strchr(q + 5, ':');
    if (!q)
        return false;
    q++;
    while (*q == ' ' || *q == '\t')
        q++;
    if (!(*q >= '0' && *q <= '9'))
        return false;
    *seq = (uint32_t)strtoul(q, NULL, 10);
    return sess[0] != 0;
}

static void client_handle_vds(client_t *c, const uint8_t *p, size_t n)
{
    size_t hsz = c->vds3 ? VDS3_HDR_SIZE : VDS_HDR_SIZE;
    if (n < hsz)
        return;
    uint8_t type;
    uint32_t len, seq;
    if (c->vds3) {
        if (p[0] != VDS3_VERSION) {
            ws_fail(c, 1002);
            return;
        }
        type = p[1];
        seq = rd32(p + 4);
        len = rd32(p + 12);
    } else {
        type = p[0];
        len = rd32(p + 4);
        seq = rd32(p + 8);
    }
    if (len > n - hsz) {
        ws_fail(c, 1002);
        return;
    }
    const uint8_t *body = p + hsz;

    switch (type) {
    case VDS_HELLO: {
        int proto = json_proto(body, len);
        if (proto < 1 || proto > VDS3_VERSION) {
            send_error(c, "bad_proto", "unsupported protocol version");
            ws_send_close(c, 1008);
            return;
        }
        bool first = !c->hello;
        c->hello = true;
        c->ready = true;
        c->need_keyframe = true;
        c->flow = 0;
        c->flow_at_ms = now_ms();
        c->resumed = false;
        if (proto >= 3)
            c->vds3 = true;

        bool resumed = false, idr = false;
        uint32_t rseq = 0;
        if (c->vds3) {
            char rsess[64] = "";
            if (json_resume(body, len, rsess, sizeof rsess, &rseq) &&
                strcmp(rsess, g_session) == 0 && rseq <= g_agent.stream_seq) {
                if (ring_can_replay(&g_agent, rseq, NULL, NULL))
                    resumed = true;
            }
            if (!resumed && g_agent.idr_data && g_agent.idr_len > 0 &&
                g_agent.idr_seq > 0 && g_agent.idr_seq <= g_agent.stream_seq) {
                if (ring_find(&g_agent, g_agent.idr_seq) &&
                    ring_can_replay(&g_agent, g_agent.idr_seq - 1, NULL, NULL))
                    idr = true;
            }
            send_session(c, resumed, idr);
        }
        send_config(c);
        clip_history_send(c);
        if (resumed) {
            c->resumed = true;
            c->need_keyframe = false;
            g_agent.resumes++;
            ring_replay(c, &g_agent, rseq);
        } else if (idr) {
            c->need_keyframe = false;
            ring_replay(c, &g_agent, g_agent.idr_seq - 1);
        }
        g_agent.cursor_dirty = true;
        if (first)
            logmsg("client %s ready (hello proto %d%s%s)", c->ip, proto,
                   c->vds3 ? ", vds3" : "", resumed ? ", resumed" : "");
        break;
    }
    case VDS_INPUT:
        if (c->ready && len >= 1)
            handle_input(body, len);
        break;
    case VDS_KEYFRAME_REQ:
        if (c->ready)
            c->need_keyframe = true;
        break;
    case VDS_SET_QUALITY:
        if (c->ready && len >= 1) {
            int crf = body[0];
            int maxrate = (len >= 2 && body[1] > 0) ? (int)body[1] * 1000 : g_agent.cfg.maxrate;
            int fps = (len >= 3) ? (int)body[2] : g_agent.cfg.fps;
            enc_set_quality(&g_agent, crf, maxrate, fps);
        }
        break;
    case VDS_PING:
        ws_send_vds(c, VDS_PONG, 0, seq, body, len);
        break;
    case VDS_CLIPBOARD_SET:
        if (c->ready && len > 0) {
            size_t nclip = len > MAX_CLIPBOARD ? MAX_CLIPBOARD : len;
            if (clip_own(&g_agent, (const char *)body, nclip)) {
                /* Mirror to every other connected client (multi-tab sync). */
                for (int i = 0; i < MAX_CLIENTS; i++) {
                    client_t *o = &g_clients[i];
                    if (o == c || o->state != C_WS || !o->ready)
                        continue;
                    if (buf_pending(&o->out) > HIGH_WATER)
                        continue;
                    ws_send_vds(o, VDS_CLIPBOARD, 0, 0, body, nclip);
                }
                clip_history_add(&g_agent, (const char *)body, nclip, 1);
            }
        }
        break;
    case VDS_CLIPBOARD_GET:
        if (c->ready)
            clip_request(&g_agent, 0, (int)(c - g_clients));
        break;
    case VDS_FLOW:
        if (c->ready && len >= 1) {
            c->flow = body[0] > 2 ? 2 : body[0];
            c->flow_at_ms = now_ms();
        }
        break;
    case VDS_CLIP_PICK:
        if (c->ready && len >= 1)
            clip_history_pick(&g_agent, body[0]);
        break;
    case VDS_CLIP_CLEAR:
        if (c->ready)
            clip_history_clear(&g_agent);
        break;
    case VDS_ACK:
        if (c->ready && len >= 4) {
            uint32_t ack = rd32(body);
            if (ack > c->last_ack)
                c->last_ack = ack;
            c->last_ack_ms = now_ms();
        }
        break;
    case VDS_NACK:
        if (c->ready && len >= 4) {
            uint32_t want = rd32(body);
            frame_entry_t *e = ring_find(&g_agent, want);
            if (e && e->type == VDS_PATCH) {
                /* Patches are full-region RGBA: replaying one late is safe. */
                ws_send_vds_seq(c, e->type, e->flags, e->seq, e->data, e->len);
            } else if (e && e->type == VDS_VIDEO && (e->flags & VDS_FLAG_KEY)) {
                ws_send_vds_seq(c, e->type, e->flags, e->seq, e->data, e->len);
            } else if (g_agent.idr_data && g_agent.idr_len > 0) {
                /* A lost delta frame cannot be replayed alone: resync from the
                 * cached IDR (the client resets its decoder on KEY). */
                ws_send_vds_seq(c, VDS_VIDEO, VDS_FLAG_KEY, g_agent.idr_seq, g_agent.idr_data, g_agent.idr_len);
            } else {
                c->need_keyframe = true;
            }
        }
        break;
    default:
        break;
    }
}

/* ---------------- WebSocket frame processing ---------------- */

static void ws_process(client_t *c)
{
    for (;;) {
        size_t avail = buf_pending(&c->in);
        if (avail < 2)
            return;
        const uint8_t *p = c->in.data + c->in.off;
        if ((p[0] & 0x80) == 0) {
            ws_fail(c, 1002);
            return;
        }
        uint8_t opcode = p[0] & 0x0f;
        bool masked = (p[1] & 0x80) != 0;
        uint64_t plen = p[1] & 0x7f;
        size_t pos = 2;
        if (plen == 126) {
            if (avail < 4)
                return;
            plen = ((uint64_t)p[2] << 8) | p[3];
            pos = 4;
        } else if (plen == 127) {
            if (avail < 10)
                return;
            plen = 0;
            for (int i = 0; i < 8; i++)
                plen = (plen << 8) | p[2 + i];
            pos = 10;
        }
        if (!masked) {
            ws_fail(c, 1002);
            return;
        }
        if (plen > MAX_CLIENT_MSG) {
            ws_fail(c, 1009);
            return;
        }
        if (avail < pos + 4 + plen)
            return;
        uint8_t mask[4] = { p[pos], p[pos + 1], p[pos + 2], p[pos + 3] };
        pos += 4;
        uint8_t *payload = c->in.data + c->in.off + pos;
        for (size_t i = 0; i < (size_t)plen; i++)
            payload[i] ^= mask[i & 3];

        if (opcode == 0x2) {
            size_t off = 0, n = (size_t)plen;
            while (n - off >= (c->vds3 ? VDS3_HDR_SIZE : VDS_HDR_SIZE)) {
                const uint8_t *fp = payload + off;
                size_t hsz = c->vds3 ? VDS3_HDR_SIZE : VDS_HDR_SIZE;
                uint32_t flen = c->vds3 ? rd32(fp + 12) : rd32(fp + 4);
                if ((size_t)flen > n - off - hsz) {
                    ws_fail(c, 1002);
                    break;
                }
                client_handle_vds(c, fp, hsz + (size_t)flen);
                if (c->state != C_WS)
                    break;
                off += hsz + (size_t)flen;
            }
        } else if (opcode == 0x9) {
            ws_send_raw(c, 0xA, payload, (size_t)plen);
        } else if (opcode == 0x8) {
            if (c->state == C_WS) {
                if (plen >= 2)
                    ws_send_raw(c, 0x8, payload, 2);
                else
                    ws_send_raw(c, 0x8, NULL, 0);
                c->state = C_CLOSING;
                c->closing_since = now_ms();
            }
        } else if (opcode == 0xA) {
            /* WS-level pong: ignore */
        } else {
            ws_fail(c, 1003);
        }
        if (c->state == C_WS || c->state == C_CLOSING)
            buf_consume(&c->in, pos + (size_t)plen);
        if (c->state != C_WS)
            return;
    }
}

/* ---------------- client lifecycle ---------------- */

static void release_all_input(agent_t *a);

static void client_close(client_t *c, const char *reason)
{
    if (c->state == C_FREE)
        return;
    bool was_ready = c->ready;
    logmsg("client %s closed (%s)", c->ip[0] ? c->ip : "?", reason);
    if (c->fd >= 0)
        close(c->fd);
    free(c->in.data);
    free(c->out.data);
    memset(c, 0, sizeof *c);
    c->fd = -1;
    c->state = C_FREE;
    if (was_ready && g_agent.dpy)
        release_all_input(&g_agent);
}

static bool flush_client(client_t *c)
{
    while (buf_pending(&c->out) > 0) {
        ssize_t n = write(c->fd, c->out.data + c->out.off, buf_pending(&c->out));
        if (n > 0) {
            buf_consume(&c->out, (size_t)n);
            continue;
        }
        if (n < 0 && errno == EINTR)
            continue;
        if (n < 0 && (errno == EAGAIN || errno == EWOULDBLOCK))
            return true;
        client_close(c, "write error");
        return false;
    }
    if (c->state == C_CLOSING) {
        client_close(c, "done");
        return false;
    }
    return true;
}

static bool client_read(client_t *c)
{
    uint8_t tmp[8192];
    for (;;) {
        ssize_t n = read(c->fd, tmp, sizeof tmp);
        if (n > 0) {
            if (!buf_append(&c->in, tmp, (size_t)n)) {
                client_close(c, "oom");
                return false;
            }
            if (buf_pending(&c->in) > 1024 * 1024) {
                client_close(c, "input limit");
                return false;
            }
            if (n < (ssize_t)sizeof tmp)
                break;
        } else if (n == 0) {
            client_close(c, "peer closed");
            return false;
        } else if (errno == EINTR) {
            continue;
        } else if (errno == EAGAIN || errno == EWOULDBLOCK) {
            break;
        } else {
            client_close(c, "read error");
            return false;
        }
    }
    if (c->state == C_HTTP)
        handle_http(c);
    if (c->state == C_WS)
        ws_process(c);
    return c->state != C_FREE;
}

static void accept_clients(void)
{
    for (;;) {
        struct sockaddr_in sa;
        socklen_t sl = sizeof sa;
        int fd = accept(g_listen_fd, (struct sockaddr *)&sa, &sl);
        if (fd < 0) {
            if (errno == EINTR)
                continue;
            break;
        }
        int slot = -1;
        for (int i = 0; i < MAX_CLIENTS; i++) {
            if (g_clients[i].state == C_FREE) {
                slot = i;
                break;
            }
        }
        if (slot < 0) {
            close(fd);
            continue;
        }
        int fl = fcntl(fd, F_GETFL, 0);
        if (fl >= 0)
            fcntl(fd, F_SETFL, fl | O_NONBLOCK);
        int one = 1;
        setsockopt(fd, IPPROTO_TCP, TCP_NODELAY, &one, sizeof one);
        setsockopt(fd, SOL_SOCKET, SO_KEEPALIVE, &one, sizeof one);
        client_t *c = &g_clients[slot];
        memset(c, 0, sizeof *c);
        c->fd = fd;
        c->state = C_HTTP;
        c->created_ms = now_ms();
        if (!inet_ntop(AF_INET, &sa.sin_addr, c->ip, sizeof c->ip))
            strcpy(c->ip, "?");
        logmsg("connection from %s:%u (slot %d)", c->ip, ntohs(sa.sin_port), slot);
    }
}

/* ---------------- X11 capture + events ---------------- */

static int on_x_error(Display *d, XErrorEvent *e)
{
    char buf[128];
    XGetErrorText(d, e->error_code, buf, sizeof buf);
    g_x_error = e->error_code;
    logmsg("X error: %s (request %u.%u resource 0x%lx)", buf, e->request_code, e->minor_code,
           (unsigned long)e->resourceid);
    return 0;
}

static bool x_init(agent_t *a, const char *display_name)
{
    XSetErrorHandler(on_x_error);
    a->dpy = XOpenDisplay(display_name);
    if (!a->dpy) {
        logmsg("cannot open X display %s", display_name);
        return false;
    }
    a->screen = DefaultScreen(a->dpy);
    a->root = RootWindow(a->dpy, a->screen);
    a->width = DisplayWidth(a->dpy, a->screen);
    a->height = DisplayHeight(a->dpy, a->screen);
    int depth = DefaultDepth(a->dpy, a->screen);
    Visual *vis = DefaultVisual(a->dpy, a->screen);
    logmsg("X display %s: %dx%d depth %d", display_name, a->width, a->height, depth);
    if (a->width < 64 || a->height < 64 || (a->width & 1) || (a->height & 1)) {
        logmsg("unsupported X screen size %dx%d (must be even and >= 64)", a->width, a->height);
        return false;
    }
    if (depth != 24) {
        logmsg("unsupported X depth %d (expected 24)", depth);
        return false;
    }

    if (XShmQueryExtension(a->dpy)) {
        memset(&a->shminfo, 0, sizeof a->shminfo);
        a->img = XShmCreateImage(a->dpy, vis, (unsigned int)depth, ZPixmap, NULL, &a->shminfo,
                                 (unsigned int)a->width, (unsigned int)a->height);
        if (a->img) {
            size_t bytes = (size_t)a->img->bytes_per_line * (size_t)a->img->height;
            a->shminfo.shmid = shmget(IPC_PRIVATE, bytes, IPC_CREAT | 0600);
            if (a->shminfo.shmid >= 0) {
                a->shminfo.shmaddr = (char *)shmat(a->shminfo.shmid, NULL, 0);
                a->shminfo.readOnly = False;
                if (a->shminfo.shmaddr != (char *)-1) {
                    a->img->data = a->shminfo.shmaddr;
                    g_x_error = 0;
                    XShmAttach(a->dpy, &a->shminfo);
                    XSync(a->dpy, False);
                    if (g_x_error == 0) {
                        a->use_shm = true;
                        a->shm_attached = true;
                        shmctl(a->shminfo.shmid, IPC_RMID, NULL);
                    } else {
                        shmdt(a->shminfo.shmaddr);
                        a->shminfo.shmaddr = NULL;
                        shmctl(a->shminfo.shmid, IPC_RMID, NULL);
                        a->img->data = NULL;
                        XDestroyImage(a->img);
                        a->img = NULL;
                    }
                } else {
                    a->shminfo.shmaddr = NULL;
                    shmctl(a->shminfo.shmid, IPC_RMID, NULL);
                    a->img->data = NULL;
                    XDestroyImage(a->img);
                    a->img = NULL;
                }
            } else {
                a->img->data = NULL;
                XDestroyImage(a->img);
                a->img = NULL;
            }
        }
        if (!a->use_shm)
            logmsg("MIT-SHM unavailable; falling back to XGetImage");
    }
    if (!a->img) {
        size_t bytes = (size_t)a->width * (size_t)a->height * 4;
        char *buf = calloc(1, bytes);
        if (!buf)
            return false;
        a->img = XCreateImage(a->dpy, vis, (unsigned int)depth, ZPixmap, 0, buf, (unsigned int)a->width,
                              (unsigned int)a->height, 32, 0);
        if (!a->img) {
            free(buf);
            return false;
        }
    }
    if (a->img->bits_per_pixel != 32 || a->img->byte_order != LSBFirst) {
        logmsg("unsupported X image format: bpp=%d byte_order=%d", a->img->bits_per_pixel, a->img->byte_order);
        return false;
    }
    logmsg("capture buffer ready: %s, %dx%d stride=%d", a->use_shm ? "XShm" : "XGetImage", a->width, a->height,
           a->img->bytes_per_line);

    int err_base = 0;
    if (XDamageQueryExtension(a->dpy, &a->damage_ev_base, &err_base)) {
        a->damage = XDamageCreate(a->dpy, a->root, XDamageReportRawRectangles);
        a->have_damage = (a->damage != None);
    }
    if (!a->have_damage)
        logmsg("XDamage unavailable; falling back to continuous capture");

    /* Clipboard window: owns CLIPBOARD/PRIMARY and receives SelectionRequest,
     * SelectionNotify and SelectionClear. Never mapped, so it paints nothing. */
    a->clip_win = XCreateSimpleWindow(a->dpy, a->root, 0, 0, 1, 1, 0, 0, 0);
    a->atom_clipboard = XInternAtom(a->dpy, "CLIPBOARD", False);
    a->atom_primary = XInternAtom(a->dpy, "PRIMARY", False);
    a->atom_utf8 = XInternAtom(a->dpy, "UTF8_STRING", False);
    a->atom_targets = XInternAtom(a->dpy, "TARGETS", False);
    a->atom_text = XInternAtom(a->dpy, "TEXT", False);
    a->atom_text_plain = XInternAtom(a->dpy, "text/plain;charset=utf-8", False);
    a->atom_vdesk_prop = XInternAtom(a->dpy, "VDESK_CLIPBOARD", False);
    a->clip_read_idx = -1;
    a->clip_read_target = -1;

    if (XFixesQueryExtension(a->dpy, &a->fixes_ev_base, &err_base)) {
        int maj = 0, min = 0;
        if (XFixesQueryVersion(a->dpy, &maj, &min) && maj >= 2) {
            XFixesSelectCursorInput(a->dpy, a->root, XFixesDisplayCursorNotifyMask);
            if (a->clip_win != None)
                XFixesSelectSelectionInput(a->dpy, a->clip_win, a->atom_clipboard,
                                           XFixesSetSelectionOwnerNotifyMask);
            a->have_fixes = true;
            a->have_clip = a->clip_win != None;
            a->cursor_dirty = true;
        }
    }
    if (!a->have_fixes)
        logmsg("XFixes cursor images unavailable; client falls back to its local pointer");

    XSync(a->dpy, False);
    logmsg("X extensions: DAMAGE=%s XFIXES=%s CLIPBOARD=%s", a->have_damage ? "yes" : "no",
           a->have_fixes ? "yes" : "no", a->have_clip ? "yes" : "no");
    a->cursor_x = -1;
    a->cursor_y = -1;
    return true;
}

static bool x_capture(agent_t *a)
{
    if (a->use_shm) {
        if (XShmGetImage(a->dpy, a->root, a->img, 0, 0, AllPlanes))
            return true;
        logmsg("XShmGetImage failed");
        return false;
    }
    XImage *im = XGetImage(a->dpy, a->root, 0, 0, (unsigned int)a->width, (unsigned int)a->height, AllPlanes,
                           ZPixmap);
    if (!im)
        return false;
    for (int y = 0; y < a->height; y++)
        memcpy(a->img->data + (size_t)y * a->img->bytes_per_line, im->data + (size_t)y * im->bytes_per_line,
               (size_t)a->width * 4);
    XDestroyImage(im);
    return true;
}

static void kmap_load(agent_t *a);

static void x_handle_events(agent_t *a)
{
    bool saw_damage = false;
    while (XPending(a->dpy) > 0) {
        XEvent ev;
        XNextEvent(a->dpy, &ev);
        if (a->have_damage && ev.type == a->damage_ev_base + XDamageNotify) {
            XDamageNotifyEvent *de = (XDamageNotifyEvent *)&ev;
            int dx = de->area.x, dy = de->area.y;
            int dw = de->area.width, dh = de->area.height;
            if (dw > 0 && dh > 0) {
                int x0 = dx < 0 ? 0 : dx;
                int y0 = dy < 0 ? 0 : dy;
                int x1 = dx + dw > a->width ? a->width : dx + dw;
                int y1 = dy + dh > a->height ? a->height : dy + dh;
                if (x1 > x0 && y1 > y0) {
                    if (!a->dmg_valid) {
                        a->dmg_valid = true;
                        a->dmg_x0 = x0;
                        a->dmg_y0 = y0;
                        a->dmg_x1 = x1;
                        a->dmg_y1 = y1;
                    } else {
                        if (x0 < a->dmg_x0)
                            a->dmg_x0 = x0;
                        if (y0 < a->dmg_y0)
                            a->dmg_y0 = y0;
                        if (x1 > a->dmg_x1)
                            a->dmg_x1 = x1;
                        if (y1 > a->dmg_y1)
                            a->dmg_y1 = y1;
                    }
                    uint64_t px = (uint64_t)(x1 - x0) * (uint64_t)(y1 - y0);
                    a->dmg_area += px;
                    if (a->dmg_area > (uint64_t)a->width * (uint64_t)a->height * 4)
                        a->dmg_area = (uint64_t)a->width * (uint64_t)a->height * 4;
                    a->dirty = true;
                }
            }
            saw_damage = true;
        } else if (a->have_fixes && ev.type == a->fixes_ev_base + XFixesCursorNotify) {
            a->cursor_dirty = true;
        } else if (ev.type == SelectionRequest) {
            clip_serve_request(a, &ev.xselectionrequest);
        } else if (ev.type == SelectionNotify) {
            clip_handle_notify(a, &ev.xselection);
        } else if (ev.type == SelectionClear) {
            if (ev.xselectionclear.selection == a->atom_clipboard)
                a->clip_owned_clip = false;
        } else if (a->have_clip && ev.type == a->fixes_ev_base + XFixesSelectionNotify) {
            XFixesSelectionNotifyEvent *se = (XFixesSelectionNotifyEvent *)&ev;
            if (se->selection == a->atom_clipboard && se->owner != a->clip_win) {
                /* Another application copied: pull the text and mirror it to
                 * every connected browser so Ctrl+C reaches the local clipboard. */
                clip_request(a, 0, -1);
            }
        } else if (ev.type == MappingNotify) {
            XRefreshKeyboardMapping(&ev.xmapping);
            if (a->kmap) {
                XFree(a->kmap);
                a->kmap = NULL;
            }
            a->kmap_per = 0;
            a->kmap_count = 0;
            kmap_load(a);
        }
    }
    /* RawRectangles: one Subtract after draining every queued rectangle. */
    if (saw_damage)
        XDamageSubtract(a->dpy, a->damage, None, None);
}

/* ---------------- keyboard mapping + XTest input ---------------- */

static void kmap_free(agent_t *a)
{
    if (a->kmap) {
        XFree(a->kmap);
        a->kmap = NULL;
    }
    a->kmap_per = 0;
    a->kmap_count = 0;
}

static void kmap_load(agent_t *a)
{
    kmap_free(a);
    int per = 0;
    KeySym *m = XGetKeyboardMapping(a->dpy, 8, 248, &per);
    if (!m || per <= 0) {
        if (m)
            XFree(m);
        a->kmap_at_ms = now_ms();
        return;
    }
    a->kmap = m;
    a->kmap_per = per;
    a->kmap_count = 248;
    a->kmap_at_ms = now_ms();
}

static bool is_spare_kc(agent_t *a, int kc)
{
    for (int i = 0; i < a->nspare; i++) {
        if ((int)a->spare_kcs[i] == kc)
            return true;
    }
    return false;
}

static bool kmap_find(agent_t *a, KeySym sym, KeyCode *kc_out, int *level_out)
{
    if (!a->kmap || sym == NoSymbol)
        return false;
    int lim = a->kmap_per < 2 ? a->kmap_per : 2;
    for (int i = 0; i < a->kmap_count; i++) {
        int kc = i + 8;
        if (is_spare_kc(a, kc))
            continue;
        const KeySym *syms = a->kmap + (size_t)i * (size_t)a->kmap_per;
        for (int l = 0; l < lim; l++) {
            if (syms[l] == sym) {
                *kc_out = (KeyCode)kc;
                *level_out = l;
                return true;
            }
        }
    }
    return false;
}

/*
 * Unicode / unmapped-keysym injection. A pool of unused keycodes is rotated so
 * each keycode keeps its temporary Unicode keysym for many more key events;
 * re-mapping a single keycode for every character races with the focused
 * client's keycode->text translation (events are translated when the client
 * processes them, which can be after the next request already changed the map).
 */
static void ensure_spare_pool(agent_t *a)
{
    if (a->nspare > 0 || !a->kmap)
        return;
    int lim = a->kmap_per < 2 ? a->kmap_per : 2;
    int count = 0;
    for (int kc = 255; kc >= 8 && count < 12; kc--) {
        int idx = kc - 8;
        if (idx >= a->kmap_count)
            continue;
        if (kc == (int)a->shift_l)
            continue;
        const KeySym *syms = a->kmap + (size_t)idx * (size_t)a->kmap_per;
        bool used = false;
        for (int l = 0; l < lim; l++) {
            if (syms[l] != NoSymbol) {
                used = true;
                break;
            }
        }
        if (!used) {
            a->spare_kcs[count] = (KeyCode)kc;
            a->spare_syms[count] = NoSymbol;
            count++;
        }
    }
    a->nspare = count;
    a->spare_next = 0;
}

static void lock_group0(agent_t *a)
{
    XkbStateRec st;
    if (XkbGetState(a->dpy, XkbUseCoreKbd, &st) == Success && st.group != 0)
        XkbLockGroup(a->dpy, XkbUseCoreKbd, 0);
}

static void tap_unicode(agent_t *a, KeySym sym)
{
    if (!a->kmap)
        kmap_load(a);
    ensure_spare_pool(a);
    if (a->nspare <= 0) {
        logmsg("no spare keycode available for keysym 0x%lx", (unsigned long)sym);
        return;
    }
    int slot = a->spare_next;
    a->spare_next = (a->spare_next + 1) % a->nspare;
    KeyCode kc = a->spare_kcs[slot];
    if (a->spare_syms[slot] != sym) {
        XChangeKeyboardMapping(a->dpy, (int)kc, 1, &sym, 1);
        XSync(a->dpy, False);
        a->spare_syms[slot] = sym;
    }
    lock_group0(a);
    XTestFakeKeyEvent(a->dpy, (unsigned int)kc, True, CurrentTime);
    XTestFakeKeyEvent(a->dpy, (unsigned int)kc, False, CurrentTime);
    XFlush(a->dpy);
}

static void do_key(agent_t *a, KeySym sym, bool down)
{
    if (sym == NoSymbol)
        return;
    if (!a->kmap)
        kmap_load(a);

    if (sym == XK_Shift_L || sym == XK_Shift_R) {
        if (a->shift_client_down == down)
            return;
        KeyCode kc = 0;
        int level = 0;
        if (!kmap_find(a, sym, &kc, &level))
            return;
        if (down && a->synth_shift_held) {
            XTestFakeKeyEvent(a->dpy, (unsigned int)a->shift_l, False, CurrentTime);
            a->synth_shift_held = false;
            for (int i = 0; i < 256; i++)
                a->ksynth_shift[i] = false;
        }
        a->shift_client_down = down;
        XTestFakeKeyEvent(a->dpy, (unsigned int)kc, down ? True : False, CurrentTime);
        XFlush(a->dpy);
        return;
    }

    KeyCode kc = 0;
    int level = 0;
    bool found = kmap_find(a, sym, &kc, &level);
    if (!found && a->kmap_at_ms > 0 && now_ms() - a->kmap_at_ms > 1500) {
        /* setxkbmap may have finished after the agent started */
        kmap_load(a);
        found = kmap_find(a, sym, &kc, &level);
    }

    if (!down) {
        if (!found || !a->kdown[kc])
            return;
        XTestFakeKeyEvent(a->dpy, (unsigned int)kc, False, CurrentTime);
        a->kdown[kc] = false;
        if (a->ksynth_shift[kc]) {
            a->ksynth_shift[kc] = false;
            bool any = false;
            for (int i = 0; i < 256; i++) {
                if (a->ksynth_shift[i] && a->kdown[i]) {
                    any = true;
                    break;
                }
            }
            if (!any && a->synth_shift_held) {
                XTestFakeKeyEvent(a->dpy, (unsigned int)a->shift_l, False, CurrentTime);
                a->synth_shift_held = false;
            }
        }
        XFlush(a->dpy);
        return;
    }

    if (found) {
        if (a->kdown[kc])
            return; /* duplicate keydown (auto-repeat) is handled by the X server */
        if (!a->shift_l) {
            int lv = 0;
            kmap_find(a, XK_Shift_L, &a->shift_l, &lv);
        }
        bool need_shift = (level == 1) && !a->shift_client_down;
        if (need_shift && !a->synth_shift_held && a->shift_l) {
            XTestFakeKeyEvent(a->dpy, (unsigned int)a->shift_l, True, CurrentTime);
            a->synth_shift_held = true;
        }
        lock_group0(a);
        XTestFakeKeyEvent(a->dpy, (unsigned int)kc, True, CurrentTime);
        a->kdown[kc] = true;
        a->ksynth_shift[kc] = need_shift;
        XFlush(a->dpy);
        return;
    }

    /* Not in the X layout (Arabic, other Unicode, unmapped keysyms): tap via spare keycode. */
    if (sym >= 0x20)
        tap_unicode(a, sym);
}

static void clamp_coords(agent_t *a, int *x, int *y)
{
    if (*x < 0)
        *x = 0;
    if (*y < 0)
        *y = 0;
    if (*x >= a->width)
        *x = a->width - 1;
    if (*y >= a->height)
        *y = a->height - 1;
}

static void release_all_input(agent_t *a)
{
    if (!a->dpy)
        return;
    bool any = false;
    for (int kc = 0; kc < 256; kc++) {
        if (a->kdown[kc]) {
            XTestFakeKeyEvent(a->dpy, (unsigned int)kc, False, CurrentTime);
            a->kdown[kc] = false;
            any = true;
        }
        a->ksynth_shift[kc] = false;
    }
    if (a->synth_shift_held && a->shift_l) {
        XTestFakeKeyEvent(a->dpy, (unsigned int)a->shift_l, False, CurrentTime);
        any = true;
    }
    a->synth_shift_held = false;
    if (a->shift_client_down) {
        KeyCode kc = 0;
        int lv = 0;
        if (kmap_find(a, XK_Shift_L, &kc, &lv))
            XTestFakeKeyEvent(a->dpy, (unsigned int)kc, False, CurrentTime);
        if (kmap_find(a, XK_Shift_R, &kc, &lv))
            XTestFakeKeyEvent(a->dpy, (unsigned int)kc, False, CurrentTime);
        a->shift_client_down = false;
        any = true;
    }
    for (int b = 1; b <= 7; b++) {
        if (a->buttons_down & (1u << b)) {
            XTestFakeButtonEvent(a->dpy, (unsigned int)b, False, CurrentTime);
            any = true;
        }
    }
    a->buttons_down = 0;
    if (any)
        XFlush(a->dpy);
}

static void handle_input(const uint8_t *p, size_t n)
{
    agent_t *a = &g_agent;
    uint8_t kind = p[0];
    if (kind == INPUT_MOVE && n >= 5) {
        int x = rd16(p + 1), y = rd16(p + 3);
        clamp_coords(a, &x, &y);
        XTestFakeMotionEvent(a->dpy, a->screen, x, y, CurrentTime);
        XFlush(a->dpy);
        a->cursor_x = x;
        a->cursor_y = y;
        a->cursor_pos_dirty = true;
    } else if (kind == INPUT_BUTTON && n >= 7) {
        uint8_t button = p[1], down = p[2];
        int x = rd16(p + 3), y = rd16(p + 5);
        clamp_coords(a, &x, &y);
        if (button >= 1 && button <= 7) {
            XTestFakeMotionEvent(a->dpy, a->screen, x, y, CurrentTime);
            XTestFakeButtonEvent(a->dpy, (unsigned int)button, down ? True : False, CurrentTime);
            a->cursor_x = x;
            a->cursor_y = y;
            a->cursor_pos_dirty = true;
            if (button <= 7) {
                if (down)
                    a->buttons_down |= (1u << button);
                else
                    a->buttons_down &= ~(1u << button);
            }
            XFlush(a->dpy);
        }
    } else if (kind == INPUT_KEY && n >= 8) {
        uint8_t down = p[1];
        KeySym sym = (KeySym)rd32(p + 4);
        do_key(a, sym, down != 0);
    }
}

/* ---------------- cursor ---------------- */

static void send_cursor(agent_t *a, bool include_image, bool query_pointer)
{
    int px = a->cursor_x, py = a->cursor_y;
    if (query_pointer) {
        Window rr, cr;
        int rx = px, ry = py, wx = 0, wy = 0;
        unsigned int mask = 0;
        if (XQueryPointer(a->dpy, a->root, &rr, &cr, &rx, &ry, &wx, &wy, &mask)) {
            px = rx;
            py = ry;
        }
    }
    if (px < 0)
        px = 0;
    if (py < 0)
        py = 0;
    a->cursor_x = px;
    a->cursor_y = py;

    bool any = false;
    for (int i = 0; i < MAX_CLIENTS; i++) {
        client_t *c = &g_clients[i];
        if (c->state == C_WS && c->ready) {
            any = true;
            break;
        }
    }
    if (!any) {
        a->cursor_dirty = false;
        return;
    }

    uint8_t flags = 0;
    int w = 0, h = 0, hx = 0, hy = 0;
    uint8_t *pixels = NULL;
    size_t pix_bytes = 0;
    if (include_image && a->have_fixes) {
        XFixesCursorImage *ci = XFixesGetCursorImage(a->dpy);
        if (ci) {
            if (ci->width > 0 && ci->height > 0 && ci->width <= 128 && ci->height <= 128) {
                w = ci->width;
                h = ci->height;
                hx = ci->xhot;
                hy = ci->yhot;
                pix_bytes = (size_t)w * (size_t)h * 4;
                pixels = malloc(pix_bytes);
                if (pixels) {
                    for (int i = 0; i < w * h; i++) {
                        uint32_t v = (uint32_t)ci->pixels[i];
                        memcpy(pixels + (size_t)i * 4, &v, 4);
                    }
                    flags |= VDS_CURSOR_HAS_IMAGE;
                } else {
                    pix_bytes = 0;
                }
            }
            XFree(ci);
        }
    }

    uint8_t hdr[12];
    wr16(hdr + 0, (uint16_t)px);
    wr16(hdr + 2, (uint16_t)py);
    wr16(hdr + 4, (uint16_t)hx);
    wr16(hdr + 6, (uint16_t)hy);
    wr16(hdr + 8, (uint16_t)w);
    wr16(hdr + 10, (uint16_t)h);
    size_t plen = 12 + pix_bytes;
    uint8_t *pl = malloc(plen);
    if (pl) {
        memcpy(pl, hdr, 12);
        if (pix_bytes)
            memcpy(pl + 12, pixels, pix_bytes);
        for (int i = 0; i < MAX_CLIENTS; i++) {
            client_t *c = &g_clients[i];
            if (c->state == C_WS && c->ready) {
                if (buf_pending(&c->out) < HARD_LIMIT)
                    ws_send_vds(c, VDS_CURSOR, flags, 0, pl, plen);
            }
        }
        free(pl);
    }
    free(pixels);
    a->cursor_dirty = false;
}

/* ---------------- BGRX -> I420 conversion ---------------- */

static inline uint8_t clamp8(int v, int lo, int hi)
{
    return (uint8_t)(v < lo ? lo : (v > hi ? hi : v));
}

/* BT.601 limited-range reference path (also used for the <8 px column tail). */
static void convert_i420_scalar(const uint8_t *src, int src_stride, int W, int H, uint8_t *yp, int ystride,
                                uint8_t *up, int ustride, uint8_t *vp, int vstride)
{
    for (int y = 0; y < H; y += 2) {
        const uint32_t *s0 = (const uint32_t *)(src + (size_t)y * (size_t)src_stride);
        const uint32_t *s1 = (const uint32_t *)(src + (size_t)(y + 1) * (size_t)src_stride);
        uint8_t *y0 = yp + (size_t)y * (size_t)ystride;
        uint8_t *y1 = y0 + ystride;
        uint8_t *u = up + (size_t)(y >> 1) * (size_t)ustride;
        uint8_t *v = vp + (size_t)(y >> 1) * (size_t)vstride;
        for (int x = 0; x < W; x += 2) {
            uint32_t p00 = s0[x], p01 = s0[x + 1], p10 = s1[x], p11 = s1[x + 1];
            int b00 = (int)(p00 & 0xff), g00 = (int)((p00 >> 8) & 0xff), r00 = (int)((p00 >> 16) & 0xff);
            int b01 = (int)(p01 & 0xff), g01 = (int)((p01 >> 8) & 0xff), r01 = (int)((p01 >> 16) & 0xff);
            int b10 = (int)(p10 & 0xff), g10 = (int)((p10 >> 8) & 0xff), r10 = (int)((p10 >> 16) & 0xff);
            int b11 = (int)(p11 & 0xff), g11 = (int)((p11 >> 8) & 0xff), r11 = (int)((p11 >> 16) & 0xff);

            y0[x] = clamp8(((66 * r00 + 129 * g00 + 25 * b00 + 128) >> 8) + 16, 16, 235);
            y0[x + 1] = clamp8(((66 * r01 + 129 * g01 + 25 * b01 + 128) >> 8) + 16, 16, 235);
            y1[x] = clamp8(((66 * r10 + 129 * g10 + 25 * b10 + 128) >> 8) + 16, 16, 235);
            y1[x + 1] = clamp8(((66 * r11 + 129 * g11 + 25 * b11 + 128) >> 8) + 16, 16, 235);

            int rs = r00 + r01 + r10 + r11;
            int gs = g00 + g01 + g10 + g11;
            int bs = b00 + b01 + b10 + b11;
            u[x >> 1] = clamp8(((-38 * rs - 74 * gs + 112 * bs + 512) >> 10) + 128, 16, 240);
            v[x >> 1] = clamp8(((112 * rs - 94 * gs - 18 * bs + 512) >> 10) + 128, 16, 240);
        }
    }
}

#if defined(__SSE2__)
/* 4 consecutive BGRX pixels -> 4 luma samples (dword lanes). */
static inline __m128i y4_sse2(__m128i v, const __m128i zero, const __m128i cy)
{
    __m128i lo = _mm_unpacklo_epi8(v, zero);
    __m128i hi = _mm_unpackhi_epi8(v, zero);
    __m128i m0 = _mm_madd_epi16(lo, cy);
    __m128i m1 = _mm_madd_epi16(hi, cy);
    __m128i s0 = _mm_add_epi32(m0, _mm_shuffle_epi32(m0, _MM_SHUFFLE(2, 3, 0, 1)));
    __m128i s1 = _mm_add_epi32(m1, _mm_shuffle_epi32(m1, _MM_SHUFFLE(2, 3, 0, 1)));
    __m128i y = _mm_castps_si128(_mm_shuffle_ps(_mm_castsi128_ps(s0), _mm_castsi128_ps(s1), _MM_SHUFFLE(2, 0, 2, 0)));
    return _mm_add_epi32(_mm_srai_epi32(_mm_add_epi32(y, _mm_set1_epi32(128)), 8), _mm_set1_epi32(16));
}

/* Sum two BGRX rows (4 pixels each) -> two 2x2 chroma blocks as 4 x 16-bit sums each. */
static inline __m128i ch4_sse2(__m128i v, __m128i w, const __m128i zero)
{
    __m128i a = _mm_add_epi16(_mm_unpacklo_epi8(v, zero), _mm_unpacklo_epi8(w, zero));
    __m128i b = _mm_add_epi16(_mm_unpackhi_epi8(v, zero), _mm_unpackhi_epi8(w, zero));
    a = _mm_add_epi16(a, _mm_shuffle_epi32(a, _MM_SHUFFLE(1, 0, 3, 2)));
    b = _mm_add_epi16(b, _mm_shuffle_epi32(b, _MM_SHUFFLE(1, 0, 3, 2)));
    return _mm_unpacklo_epi64(a, b);
}

static inline __m128i pack4_sse2(__m128i q)
{
    return _mm_packus_epi16(_mm_packs_epi32(q, q), q);
}

/* Processes x in [0, W) with W a multiple of 8; W and H must be even. */
static void convert_i420_sse2(const uint8_t *src, int src_stride, int W, int H, uint8_t *yp, int ystride,
                              uint8_t *up, int ustride, uint8_t *vp, int vstride)
{
    const __m128i zero = _mm_setzero_si128();
    const __m128i cy = _mm_setr_epi16(25, 129, 66, 0, 25, 129, 66, 0);
    const __m128i cu = _mm_setr_epi16(112, -74, -38, 0, 112, -74, -38, 0);
    const __m128i cv = _mm_setr_epi16(-18, -94, 112, 0, -18, -94, 112, 0);
    const __m128i r512 = _mm_set1_epi32(512);
    const __m128i r128 = _mm_set1_epi32(128);
    for (int y = 0; y < H; y += 2) {
        const uint8_t *r0 = src + (size_t)y * (size_t)src_stride;
        const uint8_t *r1 = r0 + src_stride;
        uint8_t *y0 = yp + (size_t)y * (size_t)ystride;
        uint8_t *y1 = y0 + ystride;
        uint8_t *u = up + (size_t)(y >> 1) * (size_t)ustride;
        uint8_t *v = vp + (size_t)(y >> 1) * (size_t)vstride;
        for (int x = 0; x + 8 <= W; x += 8) {
            __m128i a0 = _mm_loadu_si128((const __m128i *)(r0 + (size_t)x * 4));
            __m128i a1 = _mm_loadu_si128((const __m128i *)(r0 + (size_t)(x + 4) * 4));
            __m128i b0 = _mm_loadu_si128((const __m128i *)(r1 + (size_t)x * 4));
            __m128i b1 = _mm_loadu_si128((const __m128i *)(r1 + (size_t)(x + 4) * 4));
            __m128i yw0 = _mm_packs_epi32(y4_sse2(a0, zero, cy), y4_sse2(a1, zero, cy));
            _mm_storel_epi64((__m128i *)(y0 + x), _mm_packus_epi16(yw0, yw0));
            __m128i yw1 = _mm_packs_epi32(y4_sse2(b0, zero, cy), y4_sse2(b1, zero, cy));
            _mm_storel_epi64((__m128i *)(y1 + x), _mm_packus_epi16(yw1, yw1));
            __m128i sab0 = ch4_sse2(a0, b0, zero);
            __m128i sab1 = ch4_sse2(a1, b1, zero);
            __m128i ua = _mm_madd_epi16(sab0, cu);
            ua = _mm_add_epi32(ua, _mm_shuffle_epi32(ua, _MM_SHUFFLE(2, 3, 0, 1)));
            __m128i ub = _mm_madd_epi16(sab1, cu);
            ub = _mm_add_epi32(ub, _mm_shuffle_epi32(ub, _MM_SHUFFLE(2, 3, 0, 1)));
            __m128i va = _mm_madd_epi16(sab0, cv);
            va = _mm_add_epi32(va, _mm_shuffle_epi32(va, _MM_SHUFFLE(2, 3, 0, 1)));
            __m128i vb = _mm_madd_epi16(sab1, cv);
            vb = _mm_add_epi32(vb, _mm_shuffle_epi32(vb, _MM_SHUFFLE(2, 3, 0, 1)));
            __m128i uq = _mm_castps_si128(_mm_shuffle_ps(_mm_castsi128_ps(ua), _mm_castsi128_ps(ub), _MM_SHUFFLE(2, 0, 2, 0)));
            __m128i vq = _mm_castps_si128(_mm_shuffle_ps(_mm_castsi128_ps(va), _mm_castsi128_ps(vb), _MM_SHUFFLE(2, 0, 2, 0)));
            uq = _mm_add_epi32(_mm_srai_epi32(_mm_add_epi32(uq, r512), 10), r128);
            vq = _mm_add_epi32(_mm_srai_epi32(_mm_add_epi32(vq, r512), 10), r128);
            uint32_t upx = (uint32_t)_mm_cvtsi128_si32(pack4_sse2(uq));
            uint32_t vpx = (uint32_t)_mm_cvtsi128_si32(pack4_sse2(vq));
            memcpy(u + (x >> 1), &upx, 4);
            memcpy(v + (x >> 1), &vpx, 4);
        }
    }
}
#endif

static void convert_i420(const uint8_t *src, int src_stride, int W, int H, uint8_t *yp, int ystride,
                         uint8_t *up, int ustride, uint8_t *vp, int vstride)
{
#if defined(__SSE2__)
    int w8 = W & ~7;
    if (w8 > 0)
        convert_i420_sse2(src, src_stride, w8, H, yp, ystride, up, ustride, vp, vstride);
    if (w8 < W)
        convert_i420_scalar(src + (size_t)w8 * 4, src_stride, W - w8, H, yp + w8, ystride, up + (w8 >> 1),
                            ustride, vp + (w8 >> 1), vstride);
#else
    convert_i420_scalar(src, src_stride, W, H, yp, ystride, up, ustride, vp, vstride);
#endif
}

/* ---------------- x264 encoder ---------------- */

static bool enc_init(agent_t *a)
{
    x264_param_t *p = &a->param;
    if (x264_param_default_preset(p, a->cfg.preset, "zerolatency") != 0) {
        logmsg("x264: cannot apply preset '%s'", a->cfg.preset);
        return false;
    }
    p->i_width = a->width;
    p->i_height = a->height;
    p->i_csp = X264_CSP_I420;
    p->i_fps_num = (uint32_t)a->cfg.fps;
    p->i_fps_den = 1;
    p->b_vfr_input = 0;
    p->i_threads = a->cfg.threads;
    /* Frame-threading (not sliced threads) gives ~15-20% more 60fps headroom
     * under host CPU contention; the main loop drains the one-frame pipeline. */
    p->b_sliced_threads = 0;
    if (a->cfg.keyint > 0) {
        p->i_keyint_max = a->cfg.keyint;
        p->i_keyint_min = a->cfg.keyint;
    } else {
        p->i_keyint_max = X264_KEYINT_MAX_INFINITE;
    }
    p->i_scenecut_threshold = 0;
    p->i_bframe = 0;
    p->b_open_gop = 0;
    p->b_annexb = 0;
    p->b_repeat_headers = 0;
    p->i_sps_id = 0;
    p->b_aud = 0;
    p->rc.i_rc_method = X264_RC_CRF;
    p->rc.f_rf_constant = (float)a->cfg.crf;
    p->rc.f_rf_constant_max = (float)(a->cfg.crf + 8);
    p->rc.i_vbv_max_bitrate = a->cfg.maxrate;
    p->rc.i_vbv_buffer_size = a->cfg.maxrate;
    p->rc.b_mb_tree = 0;
    p->i_log_level = X264_LOG_ERROR;
    /* 60fps smooth mode: Baseline + CAVLC + no deblocking is the lightest
     * libx264 configuration (~15ms CPU per 720p motion frame on 2 vCPU),
     * leaving enough headroom for 60fps even on a busy shared host. */
    p->b_cabac = 0;
    p->b_deblocking_filter = 0;
    if (x264_param_apply_profile(p, "baseline") != 0) {
        logmsg("x264: cannot apply baseline profile");
        return false;
    }
    a->enc = x264_encoder_open(p);
    if (!a->enc) {
        logmsg("x264: encoder open failed");
        return false;
    }

    x264_nal_t *nals = NULL;
    int ncount = 0;
    if (x264_encoder_headers(a->enc, &nals, &ncount) < 0) {
        logmsg("x264: cannot read stream headers");
        return false;
    }
    for (int i = 0; i < ncount; i++) {
        const uint8_t *d = nals[i].p_payload;
        int n = nals[i].i_payload;
        if (n < 5)
            continue;
        int nal_type = d[4] & 0x1f;
        if (nal_type == 7 && n - 4 <= (int)sizeof(a->sps)) {
            memcpy(a->sps, d + 4, (size_t)(n - 4));
            a->sps_len = n - 4;
        } else if (nal_type == 8 && n - 4 <= (int)sizeof(a->pps)) {
            memcpy(a->pps, d + 4, (size_t)(n - 4));
            a->pps_len = n - 4;
        }
    }
    if (!a->sps_len || !a->pps_len) {
        logmsg("x264: SPS/PPS missing from stream headers");
        return false;
    }
    if ((size_t)(8 + a->sps_len + 3 + a->pps_len) > sizeof a->avcc) {
        logmsg("x264: avcC description too large");
        return false;
    }
    uint8_t *av = a->avcc;
    av[0] = 1;
    av[1] = a->sps[1];
    av[2] = a->sps[2];
    av[3] = a->sps[3];
    av[4] = 0xff;
    av[5] = 0xe1;
    wr16(av + 6, (uint16_t)a->sps_len);
    memcpy(av + 8, a->sps, (size_t)a->sps_len);
    size_t o = 8 + (size_t)a->sps_len;
    av[o++] = 1;
    wr16(av + o, (uint16_t)a->pps_len);
    o += 2;
    memcpy(av + o, a->pps, (size_t)a->pps_len);
    o += (size_t)a->pps_len;
    a->avcc_len = o;

    if (x264_picture_alloc(&a->pic_in, X264_CSP_I420, a->width, a->height) < 0) {
        logmsg("x264: picture alloc failed");
        return false;
    }
    a->pic_inited = true;
    a->pic_in.i_type = X264_TYPE_KEYFRAME;
    a->pic_in.i_pts = 0;
    a->pic_out.i_pts = 0;
    a->frame_delay = a->cfg.threads > 1 ? 1 : 0;
    logmsg("x264 ready: preset=%s profile=baseline crf=%d maxrate=%dkbps threads=%d sliced=%d keyint=%d "
           "frame_delay=%d profile=%02x%02x%02x avcC=%zu bytes",
           a->cfg.preset, a->cfg.crf, a->cfg.maxrate, a->cfg.threads, p->b_sliced_threads, a->cfg.keyint,
           a->frame_delay, av[1], av[2], av[3], a->avcc_len);
    return true;
}

/* Reconfigure CRF / maxrate at runtime (VDS_SET_QUALITY) without reopening the encoder. */
/* Runtime quality control (VDS_SET_QUALITY, VDS3 C2).
 * crf + maxrate go through x264_encoder_reconfig; the fps target paces the
 * capture/encode loop (the encoder itself keeps its VUI timing, frames carry
 * explicit timestamps in WebCodecs). */
static void enc_set_quality(agent_t *a, int crf, int maxrate, int fps)
{
    if (crf < 10)
        crf = 10;
    if (crf > 45)
        crf = 45;
    if (maxrate < 300)
        maxrate = 300;
    if (maxrate > 12000)
        maxrate = 12000;
    if (fps < 10)
        fps = 10;
    if (fps > 60)
        fps = 60;
    if (fps != a->cfg.fps) {
        a->cfg.fps = fps;
        logmsg("fps target changed: %d", fps);
    }
    if (!a->enc)
        return;
    if (crf == a->cfg.crf && maxrate == a->cfg.maxrate)
        return;
    a->param.rc.f_rf_constant = (float)crf;
    a->param.rc.f_rf_constant_max = (float)(crf + 8);
    a->param.rc.i_vbv_max_bitrate = maxrate;
    a->param.rc.i_vbv_buffer_size = maxrate;
    if (x264_encoder_reconfig(a->enc, &a->param) == 0) {
        a->cfg.crf = crf;
        a->cfg.maxrate = maxrate;
        logmsg("quality changed: crf=%d maxrate=%dkbps fps=%d", crf, maxrate, a->cfg.fps);
    } else {
        logmsg("quality reconfig failed (crf=%d maxrate=%d)", crf, maxrate);
    }
}

/* Capture the X root window and convert it into a->pic_in (no encoding yet). */
static bool capture_frame(agent_t *a)
{
    double t0 = mono_sec();
    if (!x_capture(a))
        return false;
    double t1 = mono_sec();
    convert_i420((const uint8_t *)a->img->data, a->img->bytes_per_line, a->width, a->height,
                 a->pic_in.img.plane[0], a->pic_in.img.i_stride[0], a->pic_in.img.plane[1],
                 a->pic_in.img.i_stride[1], a->pic_in.img.plane[2], a->pic_in.img.i_stride[2]);
    double t2 = mono_sec();
    a->stat_cap_s += t1 - t0;
    a->stat_cvt_s += t2 - t1;
    a->stat_caps++;
    return true;
}

/* Submit the current a->pic_in to x264.
 * Returns 1 when an encoded frame is available (possibly an earlier frame when
 * frame threading is active), 0 when the encoder buffered the picture without
 * emitting anything yet, -1 on error. */
static int submit_picture(agent_t *a, int type, bool *out_key, const uint8_t **out_data, size_t *out_len)
{
    a->pic_in.i_type = type;
    a->pic_in.i_pts = a->pts++;
    x264_nal_t *nals = NULL;
    int ncount = 0;
    double t0 = mono_sec();
    int sz = x264_encoder_encode(a->enc, &nals, &ncount, &a->pic_in, &a->pic_out);
    double dt = mono_sec() - t0;
    a->stat_x264_s += dt;
    a->stat_enc_s += dt;
    if (sz < 0) {
        logmsg("x264_encoder_encode failed (%d)", sz);
        return -1;
    }
    if (sz == 0)
        return 0;
    size_t need = 0;
    for (int i = 0; i < ncount; i++) {
        if (nals[i].i_payload > 0)
            need += (size_t)nals[i].i_payload;
    }
    if (need == 0)
        return 0;
    if (need > a->enc_out_cap) {
        uint8_t *nb = realloc(a->enc_out, need);
        if (!nb)
            return -1;
        a->enc_out = nb;
        a->enc_out_cap = need;
    }
    size_t pos = 0;
    for (int i = 0; i < ncount; i++) {
        if (nals[i].i_payload > 0) {
            memcpy(a->enc_out + pos, nals[i].p_payload, (size_t)nals[i].i_payload);
            pos += (size_t)nals[i].i_payload;
        }
    }
    *out_key = a->pic_out.b_keyframe != 0;
    *out_data = a->enc_out;
    *out_len = pos;
    return 1;
}

static void reset_damage(agent_t *a)
{
    a->dirty = false;
    a->dmg_valid = false;
    a->dmg_area = 0;
}

static bool ensure_buf(uint8_t **buf, size_t *cap, size_t need)
{
    if (*cap >= need)
        return true;
    uint8_t *nb = realloc(*buf, need);
    if (!nb)
        return false;
    *buf = nb;
    *cap = need;
    return true;
}

/* Build a PATCH payload for the accumulated damage bounding box.  Returns
 * false when the box is too large or incompressible; the caller then uses the
 * H.264 video path instead. */
static bool capture_patch(agent_t *a, uint8_t *out_flags, size_t *out_len)
{
    if (!a->have_damage || !a->dmg_valid)
        return false;
    int x = a->dmg_x0, y = a->dmg_y0;
    int w = a->dmg_x1 - x, h = a->dmg_y1 - y;
    if (w <= 0 || h <= 0 || x < 0 || y < 0 || x + w > a->width || y + h > a->height)
        return false;
    if ((uint64_t)w * (uint64_t)h > PATCH_MAX_PIXELS)
        return false;
    double t0 = mono_sec();
    XImage *im = XGetImage(a->dpy, a->root, x, y, (unsigned int)w, (unsigned int)h, AllPlanes, ZPixmap);
    if (!im)
        return false;
    size_t npix = (size_t)w * (size_t)h;
    size_t raw_len = npix * 4;
    if (!ensure_buf(&a->patch_rgba, &a->patch_rgba_cap, raw_len)) {
        XDestroyImage(im);
        return false;
    }
    uint8_t *dst = a->patch_rgba;
    for (int row = 0; row < h; row++) {
        const uint8_t *sp = (const uint8_t *)im->data + (size_t)row * (size_t)im->bytes_per_line;
        uint8_t *dp = dst + (size_t)row * (size_t)w * 4;
        for (int col = 0; col < w; col++) {
            uint32_t p = *(const uint32_t *)(sp + (size_t)col * 4);
            dp[0] = (uint8_t)((p >> 16) & 0xff);
            dp[1] = (uint8_t)((p >> 8) & 0xff);
            dp[2] = (uint8_t)(p & 0xff);
            dp[3] = 255;
            dp += 4;
        }
    }
    XDestroyImage(im);

    /* Candidate A: LZ4 over raw RGBA. */
    int bound = LZ4_compressBound((int)raw_len);
    if (!ensure_buf(&a->patch_comp, &a->patch_comp_cap, (size_t)bound))
        return false;
    int clen = LZ4_compress_default((const char *)dst, (char *)a->patch_comp, (int)raw_len, bound);
    size_t best_len = raw_len;
    uint8_t best_flags = 0;
    const uint8_t *best_data = dst;
    if (clen > 0 && (size_t)clen < best_len) {
        best_len = (size_t)clen;
        best_flags = VDS_PATCH_LZ4;
        best_data = a->patch_comp;
    }

    /* Candidate B: 16-colour palette + 4-bit indices (text/UI regions). */
    uint8_t palbuf[VDS_PALETTE_BYTES];
    size_t idx_cap = (npix + 1) / 2;
    bool pal_lz4 = false;
    size_t pal_payload = 0;
    if (ensure_buf(&a->pal_idx, &a->pal_idx_cap, idx_cap)) {
        int packed = vds_palette_pack(dst, npix, palbuf, a->pal_idx, a->pal_idx_cap);
        if (packed > 0) {
            int pbound = LZ4_compressBound(packed);
            if (ensure_buf(&a->pal_comp, &a->pal_comp_cap, (size_t)pbound)) {
                int pclen = LZ4_compress_default((const char *)a->pal_idx, (char *)a->pal_comp, packed, pbound);
                if (pclen > 0 && (size_t)pclen < (size_t)packed) {
                    pal_lz4 = true;
                    pal_payload = (size_t)pclen;
                } else {
                    pal_payload = (size_t)packed;
                }
                if (VDS_PALETTE_BYTES + pal_payload < best_len) {
                    best_len = VDS_PALETTE_BYTES + pal_payload;
                    best_flags = VDS_PATCH_PALETTE | (pal_lz4 ? VDS_PATCH_LZ4 : 0);
                    best_data = NULL; /* assembled below */
                }
            }
        }
    }

    if (best_len + 12 > PATCH_MAX_WIRE)
        return false;
    size_t total = 12 + best_len;
    if (!ensure_buf(&a->patch_wire, &a->patch_wire_cap, total))
        return false;
    wr16(a->patch_wire + 0, (uint16_t)x);
    wr16(a->patch_wire + 2, (uint16_t)y);
    wr16(a->patch_wire + 4, (uint16_t)w);
    wr16(a->patch_wire + 6, (uint16_t)h);
    wr32(a->patch_wire + 8, (uint32_t)raw_len);
    if (best_data) {
        memcpy(a->patch_wire + 12, best_data, best_len);
    } else {
        memcpy(a->patch_wire + 12, palbuf, VDS_PALETTE_BYTES);
        memcpy(a->patch_wire + 12 + VDS_PALETTE_BYTES, pal_lz4 ? a->pal_comp : a->pal_idx, pal_payload);
    }
    *out_flags = best_flags;
    *out_len = total;
    a->stat_patch_s += mono_sec() - t0;
    return true;
}

/* Watermark check: clients that just received a replay/cache burst get a
 * higher limit until their socket drains, so a catch-up burst is not treated
 * as a slow consumer. */
static bool client_has_room(client_t *c, int64_t now, bool key)
{
    size_t pending = buf_pending(&c->out);
    if (c->replay_until > now)
        return pending <= HARD_LIMIT;
    return key ? pending <= KEY_WATER : pending <= HIGH_WATER;
}

static bool broadcast_patch(agent_t *a, uint8_t flags, const uint8_t *payload, size_t len)
{
    int64_t now = now_ms();
    bool target = false;
    for (int i = 0; i < MAX_CLIENTS; i++) {
        client_t *c = &g_clients[i];
        if (c->state != C_WS || !c->ready || c->need_keyframe)
            continue;
        if (client_has_room(c, now, false)) {
            target = true;
            break;
        }
        /* Backpressured: mark now so a later patch cannot desync it. */
        c->need_keyframe = true;
    }
    if (!target)
        return false;
    uint32_t seq = ++a->stream_seq;
    a->patch_seq++;
    bool sent = false;
    for (int i = 0; i < MAX_CLIENTS; i++) {
        client_t *c = &g_clients[i];
        if (c->state != C_WS || !c->ready)
            continue;
        if (c->need_keyframe)
            continue;
        if (client_has_room(c, now, false)) {
            ws_send_vds_seq(c, VDS_PATCH, flags, seq, payload, len);
            sent = true;
        } else {
            /* Dropping a patch would desync the canvas: resync with an IDR. */
            c->need_keyframe = true;
        }
    }
    if (sent) {
        ring_push(a, VDS_PATCH, flags, seq, payload, len);
        a->total_patches++;
        a->stat_patches++;
        a->stat_patch_bytes += len;
        a->push_frames++;
        a->push_bytes += len;
    }
    return sent;
}

static void broadcast_video(agent_t *a, bool is_key, const uint8_t *data, size_t len)
{
    uint8_t flags = (uint8_t)(is_key ? VDS_FLAG_KEY : 0);
    int64_t now = now_ms();
    bool target = false;
    for (int i = 0; i < MAX_CLIENTS; i++) {
        client_t *c = &g_clients[i];
        if (c->state != C_WS || !c->ready)
            continue;
        if (is_key) {
            if (client_has_room(c, now, true)) {
                target = true;
                break;
            }
            c->need_keyframe = true;
        } else if (!c->need_keyframe) {
            if (client_has_room(c, now, false)) {
                target = true;
                break;
            }
            c->need_keyframe = true;
        }
    }
    if (!target)
        return;
    uint32_t seq = ++a->stream_seq;
    a->video_seq++;
    bool sent = false;
    for (int i = 0; i < MAX_CLIENTS; i++) {
        client_t *c = &g_clients[i];
        if (c->state != C_WS || !c->ready)
            continue;
        if (is_key) {
            if (client_has_room(c, now, true)) {
                ws_send_vds_seq(c, VDS_VIDEO, flags, seq, data, len);
                c->need_keyframe = false;
                sent = true;
            } else {
                c->need_keyframe = true;
            }
        } else if (!c->need_keyframe) {
            if (client_has_room(c, now, false)) {
                ws_send_vds_seq(c, VDS_VIDEO, flags, seq, data, len);
                sent = true;
            } else {
                c->need_keyframe = true;
            }
        }
        if (buf_pending(&c->out) > HARD_LIMIT)
            client_close(c, "slow consumer");
    }
    if (sent) {
        ring_push(a, VDS_VIDEO, flags, seq, data, len);
        if (is_key)
            idr_cache_set(a, seq, data, len);
    }
}

static void emit_video(agent_t *a, bool is_key, const uint8_t *data, size_t len, double dt_ms)
{
    bool first = (a->total_frames == 0);
    broadcast_video(a, is_key, data, len);
    a->total_frames++;
    if (is_key)
        a->total_keys++;
    a->stat_frames++;
    a->stat_bytes += len;
    a->push_frames++;
    a->push_bytes += len;
    a->push_enc_ms += dt_ms;
    a->push_enc_n++;
    if (is_key)
        a->stat_keys++;
    if (first)
        logmsg("first frame: %s %zu bytes encoded in %.1f ms", is_key ? "IDR" : "P", len, dt_ms);
}

/* ---------------- shutdown ---------------- */

static void agent_cleanup(agent_t *a)
{
    for (int i = 0; i < MAX_CLIENTS; i++) {
        if (g_clients[i].state != C_FREE)
            client_close(&g_clients[i], "shutdown");
    }
    if (a->enc) {
        x264_encoder_close(a->enc);
        a->enc = NULL;
    }
    if (a->pic_inited) {
        x264_picture_clean(&a->pic_in);
        a->pic_inited = false;
    }
    free(a->enc_out);
    a->enc_out = NULL;
    free(a->patch_rgba);
    free(a->patch_comp);
    free(a->patch_wire);
    free(a->pal_idx);
    free(a->pal_comp);
    a->patch_rgba = a->patch_comp = a->patch_wire = NULL;
    a->patch_rgba_cap = a->patch_comp_cap = a->patch_wire_cap = 0;
    a->pal_idx = a->pal_comp = NULL;
    a->pal_idx_cap = a->pal_comp_cap = 0;
    if (a->kmap) {
        XFree(a->kmap);
        a->kmap = NULL;
    }
    free(a->clip_text);
    a->clip_text = NULL;
    a->clip_len = 0;
    a->clip_cap = 0;
    for (int i = 0; i < a->clip_hist_n; i++) {
        free(a->clip_hist[i].text);
        a->clip_hist[i].text = NULL;
    }
    a->clip_hist_n = 0;
    ring_clear(a);
    free(a->idr_data);
    a->idr_data = NULL;
    a->idr_len = 0;
    a->idr_seq = 0;
    if (a->dpy) {
        if (a->have_damage && a->damage)
            XDamageDestroy(a->dpy, a->damage);
        if (a->clip_win != None) {
            XDestroyWindow(a->dpy, a->clip_win);
            a->clip_win = None;
        }
        if (a->img) {
            if (a->use_shm && a->shm_attached) {
                XShmDetach(a->dpy, &a->shminfo);
                XSync(a->dpy, False);
                XDestroyImage(a->img);
                shmdt(a->shminfo.shmaddr);
            } else {
                XDestroyImage(a->img);
            }
            a->img = NULL;
        }
        XCloseDisplay(a->dpy);
        a->dpy = NULL;
    }
}

/* True when every connected client asked us to slow down (flow control). */
static bool clients_busy(agent_t *a, int64_t now)
{
    (void)a;
    bool any = false;
    for (int i = 0; i < MAX_CLIENTS; i++) {
        client_t *c = &g_clients[i];
        if (c->state != C_WS || !c->ready)
            continue;
        any = true;
        if (!(c->flow > 0 && now - c->flow_at_ms < 1500))
            return false;
    }
    return any;
}

/* 1 Hz server-side stats for the client connection dashboard. */
static void send_stats(agent_t *a, int64_t now)
{
    if (a->stats_push_ms == 0) {
        a->stats_push_ms = now;
        return;
    }
    int64_t elapsed = now - a->stats_push_ms;
    if (elapsed < 1000)
        return;
    double dt = (double)elapsed / 1000.0;
    double fps = (double)a->push_frames / dt;
    double kbps = (double)a->push_bytes * 8.0 / dt / 1000.0;
    double enc = a->push_enc_n ? a->push_enc_ms / (double)a->push_enc_n : 0.0;
    a->stats_push_ms = now;
    a->push_frames = 0;
    a->push_bytes = 0;
    a->push_enc_ms = 0.0;
    a->push_enc_n = 0;

    size_t maxq = 0;
    int nclients = 0;
    uint32_t ack_lag = 0;
    for (int i = 0; i < MAX_CLIENTS; i++) {
        client_t *c = &g_clients[i];
        if (c->state != C_WS || !c->ready)
            continue;
        nclients++;
        size_t q = buf_pending(&c->out);
        if (q > maxq)
            maxq = q;
        if (c->last_ack > 0 && a->stream_seq > c->last_ack) {
            uint32_t lag = a->stream_seq - c->last_ack;
            if (lag > ack_lag)
                ack_lag = lag;
        }
    }
    if (nclients == 0)
        return;
    char json[256];
    int n = snprintf(json, sizeof json,
                     "{\"fps\":%.1f,\"kbps\":%.0f,\"enc\":%.1f,\"q\":%zu,\"clients\":%d,\"mode\":\"%s\","
                     "\"ack\":%u,\"seq\":%u,\"resumes\":%u,\"tfps\":%d,\"crf\":%d,\"mbps\":%d}",
                     fps, kbps, enc, maxq / 1024, nclients, a->video_mode ? "video" : "patch",
                     ack_lag, a->stream_seq, a->resumes, a->cfg.fps, a->cfg.crf, a->cfg.maxrate / 1000);
    if (n < 0)
        return;
    for (int i = 0; i < MAX_CLIENTS; i++) {
        client_t *c = &g_clients[i];
        if (c->state != C_WS || !c->ready)
            continue;
        if (buf_pending(&c->out) > HIGH_WATER)
            continue;
        ws_send_vds(c, VDS_STATS, 0, 0, json, (size_t)n);
    }
}

/* ---------------- main ---------------- */

static void usage(const char *prog)
{
    fprintf(stderr,
            "usage: %s [--display :1] [--listen 127.0.0.1:6090] [--fps N, default 60] [--crf N] [--preset NAME]\n"
            "          [--maxrate KBPS] [--threads 1|2, default 2] [--keyint FRAMES (0=on-demand only)]\n",
            prog);
}

static int env_int(const char *name, int def)
{
    const char *v = getenv(name);
    if (!v || !*v)
        return def;
    char *end = NULL;
    long x = strtol(v, &end, 10);
    if (end == v)
        return def;
    return (int)x;
}

int main(int argc, char **argv)
{
    setvbuf(stdout, NULL, _IONBF, 0);
    setvbuf(stderr, NULL, _IONBF, 0);
    g_start_ms = now_ms();
    random_hex(g_session, 8);

    agent_t *a = &g_agent;
    memset(a, 0, sizeof *a);
    static char g_listen_buf[128];
    a->cfg.display = getenv("VDESK_DISPLAY");
    if (!a->cfg.display || !*a->cfg.display)
        a->cfg.display = ":1";
    a->cfg.listen_host = "127.0.0.1";
    a->cfg.port = env_int("VDESK_PORT", 6090);
    a->cfg.fps = env_int("VDESK_FPS", 60);
    a->cfg.crf = env_int("VDESK_CRF", 22);
    a->cfg.maxrate = env_int("VDESK_MAXRATE_KBPS", 6000);
    a->cfg.threads = env_int("VDESK_THREADS", 2);
    a->cfg.keyint = env_int("VDESK_KEYINT", 0);
    a->cfg.preset = getenv("VDESK_PRESET");
    if (!a->cfg.preset || !*a->cfg.preset)
        a->cfg.preset = "ultrafast";

    for (int i = 1; i < argc; i++) {
        const char *arg = argv[i];
        if (strcmp(arg, "--help") == 0 || strcmp(arg, "-h") == 0) {
            usage(argv[0]);
            return 0;
        } else if (strcmp(arg, "--display") == 0 && i + 1 < argc) {
            a->cfg.display = argv[++i];
        } else if (strcmp(arg, "--listen") == 0 && i + 1 < argc) {
            snprintf(g_listen_buf, sizeof g_listen_buf, "%s", argv[++i]);
            char *colon = strrchr(g_listen_buf, ':');
            if (colon) {
                *colon = 0;
                a->cfg.listen_host = g_listen_buf;
                a->cfg.port = atoi(colon + 1);
            } else {
                a->cfg.port = atoi(g_listen_buf);
                a->cfg.listen_host = "127.0.0.1";
            }
        } else if (strcmp(arg, "--fps") == 0 && i + 1 < argc) {
            a->cfg.fps = atoi(argv[++i]);
        } else if (strcmp(arg, "--crf") == 0 && i + 1 < argc) {
            a->cfg.crf = atoi(argv[++i]);
        } else if (strcmp(arg, "--preset") == 0 && i + 1 < argc) {
            a->cfg.preset = argv[++i];
        } else if (strcmp(arg, "--maxrate") == 0 && i + 1 < argc) {
            a->cfg.maxrate = atoi(argv[++i]);
        } else if (strcmp(arg, "--threads") == 0 && i + 1 < argc) {
            a->cfg.threads = atoi(argv[++i]);
        } else if (strcmp(arg, "--keyint") == 0 && i + 1 < argc) {
            a->cfg.keyint = atoi(argv[++i]);
        } else {
            fprintf(stderr, "unknown or incomplete option: %s\n", arg);
            usage(argv[0]);
            return 2;
        }
    }

    if (a->cfg.fps < 1)
        a->cfg.fps = 1;
    if (a->cfg.fps > 60)
        a->cfg.fps = 60;
    if (a->cfg.crf < 0)
        a->cfg.crf = 0;
    if (a->cfg.crf > 51)
        a->cfg.crf = 51;
    if (a->cfg.maxrate < 300)
        a->cfg.maxrate = 300;
    if (a->cfg.threads < 1)
        a->cfg.threads = 1;
    /* One frame of frame-thread delay; 2 threads is the 60fps sweet spot. */
    if (a->cfg.threads > 2)
        a->cfg.threads = 2;
    if (a->cfg.keyint < 0)
        a->cfg.keyint = 0;
    if (a->cfg.keyint > 0 && a->cfg.keyint < a->cfg.fps)
        a->cfg.keyint = a->cfg.fps;
    if (a->cfg.port < 1 || a->cfg.port > 65535) {
        logmsg("invalid port %d", a->cfg.port);
        return 2;
    }

    signal(SIGPIPE, SIG_IGN);
    struct sigaction sa;
    memset(&sa, 0, sizeof sa);
    sa.sa_handler = on_signal;
    sigaction(SIGTERM, &sa, NULL);
    sigaction(SIGINT, &sa, NULL);

    for (int i = 0; i < MAX_CLIENTS; i++) {
        g_clients[i].fd = -1;
        g_clients[i].state = C_FREE;
    }

    if (!x_init(a, a->cfg.display))
        return 1;
    double t_kmap = mono_sec();
    kmap_load(a);
    logmsg("keyboard map: %d keysyms/keycode (%.1f ms)", a->kmap_per, (mono_sec() - t_kmap) * 1000.0);
    double t_enc = mono_sec();
    if (!enc_init(a)) {
        agent_cleanup(a);
        return 1;
    }
    logmsg("encoder init: %.1f ms", (mono_sec() - t_enc) * 1000.0);

    g_listen_fd = socket(AF_INET, SOCK_STREAM, 0);
    if (g_listen_fd < 0) {
        logmsg("socket() failed: %s", strerror(errno));
        agent_cleanup(a);
        return 1;
    }
    int one = 1;
    setsockopt(g_listen_fd, SOL_SOCKET, SO_REUSEADDR, &one, sizeof one);
    int fl = fcntl(g_listen_fd, F_GETFL, 0);
    if (fl >= 0)
        fcntl(g_listen_fd, F_SETFL, fl | O_NONBLOCK);
    struct sockaddr_in addr;
    memset(&addr, 0, sizeof addr);
    addr.sin_family = AF_INET;
    addr.sin_port = htons((uint16_t)a->cfg.port);
    if (inet_pton(AF_INET, a->cfg.listen_host, &addr.sin_addr) != 1) {
        logmsg("invalid listen host '%s'", a->cfg.listen_host);
        agent_cleanup(a);
        return 1;
    }
    if (bind(g_listen_fd, (struct sockaddr *)&addr, sizeof addr) < 0) {
        logmsg("bind %s:%d failed: %s", a->cfg.listen_host, a->cfg.port, strerror(errno));
        agent_cleanup(a);
        return 1;
    }
    if (listen(g_listen_fd, 16) < 0) {
        logmsg("listen() failed: %s", strerror(errno));
        agent_cleanup(a);
        return 1;
    }

    a->dirty = true;
    a->next_frame_at = 0.0;
    a->stat_start_ms = now_ms();
    logmsg("vdesk-agent %s ready: session=%s display=%s screen=%dx%d listen=%s:%d fps=%d",
           VDESK_VERSION, g_session, a->cfg.display, a->width, a->height, a->cfg.listen_host, a->cfg.port,
           a->cfg.fps);

    struct pollfd pfds[2 + MAX_CLIENTS];
    int pmap[2 + MAX_CLIENTS];

    while (!g_stop) {
        double loop_t = mono_sec();
        int64_t now = now_ms();
        x_handle_events(a);
        if (!a->have_damage)
            a->dirty = true;

        bool any_ready = false, any_need_key = false;
        for (int i = 0; i < MAX_CLIENTS; i++) {
            client_t *c = &g_clients[i];
            if (c->state == C_WS && c->ready) {
                any_ready = true;
                if (c->need_keyframe && buf_pending(&c->out) <= HIGH_WATER)
                    any_need_key = true;
            }
        }

        if (any_ready)
            send_stats(a, now);

        /* Client-driven backpressure: when every viewer reports a full decode
         * queue, hold the encoder. Damage accumulates and the next frame (once
         * they are ready again) carries everything in one shot. */
        if (any_ready && a->dirty && clients_busy(a, now)) {
            a->next_frame_at = loop_t + 0.008;
        } else if (any_ready && now >= a->retry_after_ms) {
            const double period = 1.0 / (double)a->cfg.fps;
            bool has_bbox = a->have_damage && a->dmg_valid;
            uint64_t bbox_px = 0;
            if (has_bbox)
                bbox_px = (uint64_t)(a->dmg_x1 - a->dmg_x0) * (uint64_t)(a->dmg_y1 - a->dmg_y0);
            bool small_damage = has_bbox && a->dmg_area > 0 && a->dmg_area <= PATCH_MAX_PIXELS &&
                                bbox_px <= PATCH_MAX_PIXELS;

            const bool slot_due = (loop_t >= a->next_frame_at);
            bool stale_video = (loop_t - a->last_video_at) >= VIDEO_HOLD_S;
            bool patch_allowed = small_damage && !any_need_key && loop_t >= a->patch_retry_at;

            if (a->dirty && slot_due) {
                if (small_damage)
                    a->small_streak++;
                else
                    a->small_streak = 0;
                /* Leave video mode for small updates when they persist for two
                 * damage frames or arrive after a quiet gap.  If a real frame is
                 * still buffered inside x264, drain and emit it before applying
                 * the first patch so a stale video frame can never overwrite it. */
                if (a->video_mode && patch_allowed && (a->small_streak >= 2 || stale_video)) {
                    if (a->pending_real && a->frame_delay > 0) {
                        double t0 = mono_sec();
                        bool is_key = false;
                        const uint8_t *data = NULL;
                        size_t len = 0;
                        int r = submit_picture(a, X264_TYPE_AUTO, &is_key, &data, &len);
                        a->pending_real = false;
                        a->last_video_at = loop_t;
                        if (r == 1)
                            emit_video(a, is_key, data, len, (mono_sec() - t0) * 1000.0);
                        else if (r < 0)
                            a->retry_after_ms = now + 200;
                    }
                    a->video_mode = false;
                }
            }

            bool handled = false;
            if (getenv("VDESK_DEBUG_PATCH") && a->dirty)
                logmsg("dbg dirty vm=%d small=%d area=%llu bbox=%llu valid=%d allowed=%d slot=%d streak=%d",
                       (int)a->video_mode, (int)small_damage, (unsigned long long)a->dmg_area,
                       (unsigned long long)bbox_px, (int)a->dmg_valid, (int)patch_allowed,
                       (int)slot_due, a->small_streak);
            /* 1) Hybrid Smart patch fast path: small damage, no keyframe needed,
             *    not inside an active H.264 motion burst. */
            if (a->dirty && !a->video_mode && patch_allowed && slot_due) {
                uint8_t pflags = 0;
                size_t plen = 0;
                if (capture_patch(a, &pflags, &plen)) {
                    broadcast_patch(a, pflags, a->patch_wire, plen);
                    reset_damage(a);
                    a->small_streak = 0;
                    a->patch_fail_hold = 0.0;
                    a->patch_retry_at = 0.0;
                    a->next_frame_at = loop_t + period;
                    handled = true;
                } else {
                    /* Too large/incompressible for a patch: use the video path,
                     * forcing a fresh IDR and backing off patch retries. */
                    a->patch_fail_hold = a->patch_fail_hold > 0.0
                                             ? (a->patch_fail_hold * 2.0 > 5.0 ? 5.0 : a->patch_fail_hold * 2.0)
                                             : 1.0;
                    a->patch_retry_at = loop_t + a->patch_fail_hold;
                    a->small_streak = 0;
                    a->video_mode = true;
                    a->video_force_idr = true;
                }
            }

            /* 2) H.264 video path (large motion, new/recovering clients, drain). */
            if (!handled) {
                bool do_encode = false, force_idr = false;
                if (a->dirty) {
                    if (slot_due) {
                        do_encode = true;
                        bool entering = !a->video_mode || (loop_t - a->last_video_at) >= VIDEO_HOLD_S ||
                                        a->video_force_idr;
                        if (entering)
                            a->video_mode = true;
                        force_idr = any_need_key || a->pts == 0 || entering;
                        if (!small_damage) {
                            a->patch_fail_hold = 0.0;
                            a->patch_retry_at = 0.0;
                        }
                    }
                } else if (any_need_key) {
                    do_encode = true;
                    force_idr = true;
                    a->video_mode = true;
                } else if (a->pending_real && a->frame_delay > 0 && slot_due) {
                    /* Motion stopped: submit a duplicate P-frame to pull the last
                     * real frame out of the frame-thread pipeline and display it. */
                    double t0 = mono_sec();
                    bool is_key = false;
                    const uint8_t *data = NULL;
                    size_t len = 0;
                    int r = submit_picture(a, X264_TYPE_AUTO, &is_key, &data, &len);
                    a->pending_real = false;
                    a->next_frame_at = loop_t + period;
                    a->last_video_at = loop_t;
                    if (r == 1)
                        emit_video(a, is_key, data, len, (mono_sec() - t0) * 1000.0);
                    else if (r < 0)
                        a->retry_after_ms = now + 200;
                }
                if (do_encode) {
                    double t0 = mono_sec();
                    if (!capture_frame(a)) {
                        a->retry_after_ms = now + 200;
                    } else {
                        bool is_key = false;
                        const uint8_t *data = NULL;
                        size_t len = 0;
                        int r = submit_picture(a, force_idr ? X264_TYPE_KEYFRAME : X264_TYPE_AUTO, &is_key,
                                               &data, &len);
                        if (r < 0) {
                            a->retry_after_ms = now + 200;
                        } else {
                            if (a->frame_delay > 0) {
                                if (force_idr) {
                                    /* Discard any pre-IDR pending frame (the IDR resets
                                     * every decoder) and pull the IDR out immediately
                                     * with a duplicate P-frame so new/recovering clients
                                     * get their keyframe without waiting for motion. */
                                    bool k2 = false;
                                    const uint8_t *d2 = NULL;
                                    size_t l2 = 0;
                                    int r2 = submit_picture(a, X264_TYPE_AUTO, &k2, &d2, &l2);
                                    a->pending_real = false;
                                    if (r2 == 1)
                                        emit_video(a, k2, d2, l2, (mono_sec() - t0) * 1000.0);
                                    else if (r2 < 0)
                                        a->retry_after_ms = now + 200;
                                } else {
                                    if (r == 1)
                                        emit_video(a, is_key, data, len, (mono_sec() - t0) * 1000.0);
                                    a->pending_real = true;
                                }
                            } else {
                                if (r == 1)
                                    emit_video(a, is_key, data, len, (mono_sec() - t0) * 1000.0);
                                a->pending_real = false;
                            }
                            a->video_force_idr = false;
                            reset_damage(a);
                            a->last_video_at = loop_t;
                            a->next_frame_at = loop_t + period;
                        }
                    }
                }
            }
        }

        if (now - a->stat_start_ms >= 10000) {
            if (a->stat_frames > 0 || a->stat_patches > 0) {
                double el = (double)(now - a->stat_start_ms) / 1000.0;
                int ready_n = 0;
                size_t maxq = 0;
                for (int i = 0; i < MAX_CLIENTS; i++) {
                    client_t *c = &g_clients[i];
                    if (c->state == C_WS && c->ready) {
                        ready_n++;
                        size_t q = buf_pending(&c->out);
                        if (q > maxq)
                            maxq = q;
                    }
                }
                double caps = a->stat_caps ? (double)a->stat_caps : 1.0;
                double enc_avg = a->stat_caps
                                     ? (a->stat_cap_s + a->stat_cvt_s + a->stat_enc_s) * 1000.0 / caps
                                     : 0.0;
                double patch_avg = a->stat_patches
                                       ? a->stat_patch_s * 1000.0 / (double)a->stat_patches
                                       : 0.0;
                logmsg("stats: %.1f fps, %.0f kbps, %llu frames (%llu IDR), enc avg %.1f ms "
                       "(cap %.1f cvt %.1f x264 %.1f), patches %llu (%.2f ms), clients %d, maxq %zu",
                       (double)a->stat_frames / el,
                       (double)(a->stat_bytes + a->stat_patch_bytes) * 8.0 / el / 1000.0,
                       (unsigned long long)a->stat_frames, (unsigned long long)a->stat_keys, enc_avg,
                       a->stat_caps ? a->stat_cap_s * 1000.0 / caps : 0.0,
                       a->stat_caps ? a->stat_cvt_s * 1000.0 / caps : 0.0,
                       a->stat_caps ? a->stat_enc_s * 1000.0 / caps : 0.0,
                       (unsigned long long)a->stat_patches, patch_avg, ready_n, maxq);
            }
            a->stat_start_ms = now;
            a->stat_frames = 0;
            a->stat_bytes = 0;
            a->stat_keys = 0;
            a->stat_enc_s = 0.0;
            a->stat_caps = 0;
            a->stat_cap_s = 0.0;
            a->stat_cvt_s = 0.0;
            a->stat_x264_s = 0.0;
            a->stat_patches = 0;
            a->stat_patch_bytes = 0;
            a->stat_patch_s = 0.0;
        }

        /* Cursor shape / position updates.  Pointer motion is tracked from
         * client input events, so we only do a synchronous XQueryPointer
         * round-trip for shape changes or a 2 Hz resync (apps may warp the
         * pointer) instead of blocking every frame on a busy Xvfb. */
        if (any_ready) {
            if (a->cursor_dirty || a->cursor_pos_dirty) {
                bool query = a->cursor_dirty && !a->cursor_pos_dirty;
                send_cursor(a, a->cursor_dirty, query);
                a->cursor_pos_dirty = false;
                if (query)
                    a->cursor_sync_at = loop_t;
            } else if (loop_t - a->cursor_sync_at >= 0.5) {
                a->cursor_sync_at = loop_t;
                int px = a->cursor_x, py = a->cursor_y;
                Window rr, cr;
                int rx = px, ry = py, wx = 0, wy = 0;
                unsigned int mask = 0;
                if (XQueryPointer(a->dpy, a->root, &rr, &cr, &rx, &ry, &wx, &wy, &mask)) {
                    px = rx;
                    py = ry;
                }
                if (px != a->cursor_x || py != a->cursor_y) {
                    a->cursor_x = px;
                    a->cursor_y = py;
                    send_cursor(a, false, false);
                }
            }
        }

        /* flush queued data before sleeping */
        for (int i = 0; i < MAX_CLIENTS; i++) {
            client_t *c = &g_clients[i];
            if (c->state == C_WS || c->state == C_CLOSING)
                flush_client(c);
        }
        for (int i = 0; i < MAX_CLIENTS; i++) {
            client_t *c = &g_clients[i];
            if (c->state == C_CLOSING && now_ms() - c->closing_since > 5000)
                client_close(c, "close timeout");
            else if (c->state == C_HTTP && now_ms() - c->created_ms > 30000)
                client_close(c, "http timeout");
        }

        /* Xlib may have buffered X events while we were encoding (XShmGetImage)
         * or querying the pointer; poll() on the X fd would sleep through them
         * until the idle timeout.  Drain them here so fresh damage shortens the
         * poll timeout to the next frame slot. */
        x_handle_events(a);

        int nfds = 0;
        pfds[nfds].fd = g_listen_fd;
        pfds[nfds].events = POLLIN;
        pfds[nfds].revents = 0;
        nfds++;
        pfds[nfds].fd = ConnectionNumber(a->dpy);
        pfds[nfds].events = POLLIN;
        pfds[nfds].revents = 0;
        nfds++;
        int client_start = nfds;
        for (int i = 0; i < MAX_CLIENTS; i++) {
            client_t *c = &g_clients[i];
            if (c->state == C_FREE)
                continue;
            pfds[nfds].fd = c->fd;
            pfds[nfds].events = (short)(POLLIN | (buf_pending(&c->out) > 0 ? POLLOUT : 0));
            pfds[nfds].revents = 0;
            pmap[nfds] = i;
            nfds++;
        }

        /* compute precise ppoll timeout from pending work (sub-ms 60fps slots) */
        double nsec = mono_sec();
        double deadline = nsec + 1.0;
        bool rdy2 = false, needk2 = false;
        for (int i = 0; i < MAX_CLIENTS; i++) {
            client_t *c = &g_clients[i];
            if (c->state == C_WS && c->ready) {
                rdy2 = true;
                if (c->need_keyframe && buf_pending(&c->out) <= HIGH_WATER)
                    needk2 = true;
            }
        }
        int64_t n2ms = now_ms();
        double retry_s = a->retry_after_ms > n2ms ? (double)a->retry_after_ms / 1000.0 : 0.0;
        if (rdy2) {
            if (a->dirty) {
                double d = a->next_frame_at;
                if (retry_s > d)
                    d = retry_s;
                if (d < deadline)
                    deadline = d;
            } else if (needk2) {
                if (retry_s > nsec && retry_s < deadline)
                    deadline = retry_s;
                else if (retry_s <= nsec)
                    deadline = nsec;
            } else if (a->pending_real && a->frame_delay > 0) {
                double d = a->next_frame_at;
                if (retry_s > d)
                    d = retry_s;
                if (d < deadline)
                    deadline = d;
            }
        }
        double wait_s = deadline - nsec;
        if (wait_s < 0)
            wait_s = 0;
        struct timespec wait_ts;
        wait_ts.tv_sec = (time_t)wait_s;
        wait_ts.tv_nsec = (long)((wait_s - (double)wait_ts.tv_sec) * 1e9);
        if (wait_ts.tv_nsec < 0)
            wait_ts.tv_nsec = 0;
        if (wait_ts.tv_nsec > 999999999L)
            wait_ts.tv_nsec = 999999999L;

        int pr = ppoll(pfds, (nfds_t)nfds, &wait_ts, NULL);
        if (pr < 0) {
            if (errno == EINTR)
                continue;
            logmsg("poll failed: %s", strerror(errno));
            break;
        }
        if (pr == 0)
            continue;

        if (pfds[0].revents & POLLIN)
            accept_clients();

        for (int k = client_start; k < nfds; k++) {
            client_t *c = &g_clients[pmap[k]];
            if (c->state == C_FREE || pfds[k].fd != c->fd)
                continue;
            short re = pfds[k].revents;
            if (re & POLLNVAL) {
                client_close(c, "invalid fd");
                continue;
            }
            if (re & (POLLIN | POLLHUP)) {
                client_read(c);
                if (c->state == C_FREE)
                    continue;
            }
            if (re & POLLERR) {
                client_close(c, "socket error");
                continue;
            }
            if (re & POLLOUT)
                flush_client(c);
        }
    }

    logmsg("shutting down (signal %d)", (int)g_stop);
    agent_cleanup(a);
    if (g_listen_fd >= 0)
        close(g_listen_fd);
    return 0;
}
