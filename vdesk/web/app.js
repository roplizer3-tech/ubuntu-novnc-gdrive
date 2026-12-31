/*
 * vdesk web client — VDS1 protocol over WebSocket + WebCodecs H.264 decoder.
 * No third-party libraries. Input via XTest on the agent side.
 */
(() => {
  'use strict';

  /* ---------------- protocol constants ---------------- */

  const VDS = {
    WELCOME: 0x01,
    CONFIG: 0x02,
    VIDEO: 0x03,
    PONG: 0x04,
    ERROR: 0x05,
    CURSOR: 0x06,
    PATCH: 0x07,
    CLIPBOARD: 0x15,
    HELLO: 0x10,
    INPUT: 0x11,
    KEYFRAME_REQ: 0x12,
    SET_QUALITY: 0x13,
    PING: 0x14,
    CLIPBOARD_SET: 0x16,
    CLIPBOARD_GET: 0x17,
  };
  const FLAG_KEY = 0x01;
  const CURSOR_HAS_IMAGE = 0x01;
  const PATCH_LZ4 = 0x01;
  const PATCH_PALETTE = 0x02;
  const INPUT_MOVE = 1;
  const INPUT_BUTTON = 2;
  const INPUT_KEY = 3;
  const DESKTOP_URL = '/desk/';
  const BRIDGE_URL = '/desk/bridge';
  const CLIPBOARD_MAX_BYTES = 128 * 1024;
  const PING_INTERVAL_MS = 3000;
  const PING_TIMEOUT_MS = 10000;

  /* ---------------- DOM ---------------- */

  const $ = (id) => document.getElementById(id);
  const els = {
    stage: $('stage'),
    viewport: $('viewport'),
    screen: $('screen'),
    cursor: $('cursor'),
    statusDot: $('statusDot'),
    statusText: $('statusText'),
    stats: $('stats'),
    statFps: $('statFps'),
    statKbps: $('statKbps'),
    statRtt: $('statRtt'),
    statRes: $('statRes'),
    btnFull: $('btnFull'),
    btnLogout: $('btnLogout'),
    btnFiles: $('btnFiles'),
    btnSettings: $('btnSettings'),
    btnReconnect: $('btnReconnect'),
    panel: $('panel'),
    panelClose: $('panelClose'),
    tabs: Array.from(document.querySelectorAll('.tab')),
    tabPanels: {
      files: $('tab-files'),
      settings: $('tab-settings'),
    },
    filesPath: $('filesPath'),
    filesUp: $('filesUp'),
    filesRefresh: $('filesRefresh'),
    filesUpload: $('filesUpload'),
    filesMkdir: $('filesMkdir'),
    filesList: $('filesList'),
    fileInput: $('fileInput'),
    uploadStatus: $('uploadStatus'),
    qualityGroup: $('qualityGroup'),
    statsToggle: $('statsToggle'),
    infoRes: $('infoRes'),
    infoCodec: $('infoCodec'),
    infoAgent: $('infoAgent'),
    infoFrames: $('infoFrames'),
    sessionInfo: $('sessionInfo'),
    dropOverlay: $('dropOverlay'),
    toasts: $('toasts'),
    veil: $('veil'),
    veilSpinner: $('veilSpinner'),
    veilTitle: $('veilTitle'),
    veilText: $('veilText'),
    veilBtn: $('veilBtn'),
  };

  /* ---------------- state ---------------- */

  const state = {
    ws: null,
    wsOpen: false,
    ready: false,
    manualClose: false,
    fatal: false,
    everConnected: false,
    backoff: 300,
    reconnectTimer: 0,
    pingTimer: 0,
    pingWatch: 0,
    lastPongAt: 0,
    lastAuthCheck: 0,
    offline: typeof navigator !== 'undefined' && navigator.onLine === false,
    veilTimer: 0,
    closeCode: 0,

    width: 0,
    height: 0,
    fps: 30,
    frameUs: 33333,
    codec: '',
    desc: null,
    hwAccel: 'prefer-hardware',
    session: '',
    agentVersion: '',

    decoder: null,
    awaitingKey: true,
    decodeTs: 0,
    lastRecoverAt: 0,
    lastKeyframeReqAt: 0,
    firstFrameTimer: 0,

    screenCtx: null,
    pendingFrame: null,
    frameRaf: 0,
    cursorCtx: null,
    cursorImg: null,
    cursor: { x: 640, y: 360, hx: 0, hy: 0, w: 0, h: 0, visible: false, hasImage: false },
    scale: 1,
    dpr: 1,
    cursorRaf: 0,

    pressedKeys: new Map(),
    buttons: new Map(),
    pendingMove: null,
    moveRaf: 0,
    wheelAccum: 0,

    rtt: 0,
    frameCount: 0,
    byteCount: 0,
    framesTotal: 0,
    statSamples: [],
    droppedFrames: 0,
    lastPresentAt: 0,
    paused: false,
    crf: 22,
    maxrateMbps: 6,
    firstFrame: false,

    qualityMode: 'auto',
    suppressKeyUp: new Set(),
    clipboard: {
      remote: '',        // last text known to be in the remote clipboard
      pendingLocal: '',  // remote text waiting for a user gesture to be written
      pendingAt: 0,
      paste: null,       // Ctrl+V in flight: { code, keysym, timer }
    },
    files: { path: '', parent: null, entries: [] },
  };

  /* ---------------- logging ---------------- */

  function logWarn(...args) {
    // Keep console quiet in production but useful for debugging.
    if (window.localStorage && localStorage.getItem('vdesk.debug') === '1') console.warn('[vdesk]', ...args);
  }

  /* ---------------- status / veil ---------------- */

  function setStatus(kind, text) {
    const k = kind || (state.wsOpen && state.ready ? 'ok' : state.wsOpen ? 'wait' : 'warn');
    els.statusDot.className = 'dot ' + k;
    els.statusText.textContent =
      text || (state.wsOpen && state.ready ? 'Connected' : state.wsOpen ? 'Negotiating…' : 'Connecting…');
  }

  function showVeil(title, text, withButton, buttonLabel) {
    els.veil.classList.remove('hidden');
    els.veilTitle.textContent = title || '';
    els.veilText.textContent = text || '';
    els.veilSpinner.style.display = withButton ? 'none' : '';
    els.veilBtn.classList.toggle('hidden', !withButton);
    if (withButton) els.veilBtn.textContent = buttonLabel || 'Reload';
  }

  function hideVeil() {
    els.veil.classList.add('hidden');
  }

  function fatal(title, text) {
    if (state.fatal) return;
    state.fatal = true;
    state.manualClose = true;
    teardownDecoder();
    stopPing();
    try {
      if (state.ws) state.ws.close();
    } catch (e) { /* ignore */ }
    setStatus('err', 'Unavailable');
    showVeil(title || 'Desktop unavailable', text || '', true, 'Reload');
  }

  /* ---------------- video canvas + cursor overlay ---------------- */

  function fit() {
    const availW = Math.max(1, els.stage.clientWidth);
    const availH = Math.max(1, els.stage.clientHeight);
    const vw = state.width || 1280;
    const vh = state.height || 720;
    const scale = Math.min(availW / vw, availH / vh);
    const cssW = Math.max(1, Math.floor(vw * scale));
    const cssH = Math.max(1, Math.floor(vh * scale));
    state.scale = cssW / vw;
    state.dpr = Math.min(window.devicePixelRatio || 1, 3);
    els.viewport.style.width = cssW + 'px';
    els.viewport.style.height = cssH + 'px';
    els.cursor.width = Math.max(1, Math.round(cssW * state.dpr));
    els.cursor.height = Math.max(1, Math.round(cssH * state.dpr));
    drawCursor();
  }

  function scheduleCursorDraw() {
    if (state.cursorRaf) return;
    state.cursorRaf = requestAnimationFrame(() => {
      state.cursorRaf = 0;
      drawCursor();
    });
  }

  function drawCursor() {
    const canvas = els.cursor;
    const ctx = state.cursorCtx;
    if (!ctx) return;
    ctx.setTransform(1, 0, 0, 1, 0, 0);
    ctx.clearRect(0, 0, canvas.width, canvas.height);
    const cur = state.cursor;
    const img = state.cursorImg;
    if (!cur.visible || !cur.hasImage || !img) return;
    const s = cur.w > 0 ? (canvas.width / (state.width || 1280)) : 0;
    if (!(s > 0)) return;
    ctx.setTransform(s, 0, 0, s, 0, 0);
    ctx.imageSmoothingEnabled = true;
    ctx.drawImage(img, cur.x - cur.hx, cur.y - cur.hy, cur.w, cur.h);
  }

  function toVideo(clientX, clientY) {
    const r = els.screen.getBoundingClientRect();
    const vw = state.width || 1280;
    const vh = state.height || 720;
    const x = Math.round(((clientX - r.left) * vw) / Math.max(1, r.width));
    const y = Math.round(((clientY - r.top) * vh) / Math.max(1, r.height));
    return [
      Math.min(vw - 1, Math.max(0, x)),
      Math.min(vh - 1, Math.max(0, y)),
    ];
  }

  function updateLocalCursor(x, y) {
    state.cursor.x = x;
    state.cursor.y = y;
    scheduleCursorDraw();
  }

  /* ---------------- WebSocket transport ---------------- */

  const textEncoder = new TextEncoder();
  const textDecoder = new TextDecoder();

  function sendVds(type, flags, seq, payload) {
    const ws = state.ws;
    if (!ws || ws.readyState !== 1) return false;
    // Never let input queue up behind video on a congested link: dropping a
    // mouse move is far better than adding hundreds of ms of input latency.
    if (type === VDS.INPUT && ws.bufferedAmount > 512 * 1024) return false;
    const plen = payload ? payload.byteLength : 0;
    const buf = new ArrayBuffer(12 + plen);
    const dv = new DataView(buf);
    dv.setUint8(0, type);
    dv.setUint8(1, flags || 0);
    dv.setUint16(2, 0);
    dv.setUint32(4, plen);
    dv.setUint32(8, seq || 0);
    if (plen) new Uint8Array(buf, 12).set(payload);
    try {
      ws.send(buf);
      return true;
    } catch (e) {
      return false;
    }
  }

  function sendHello() {
    const json = JSON.stringify({
      proto: 1,
      name: 'vdesk-web',
      w: window.innerWidth,
      h: window.innerHeight,
      dpr: window.devicePixelRatio || 1,
      caps: ['avc1'],
    });
    sendVds(VDS.HELLO, 0, 0, textEncoder.encode(json));
  }

  function sendKeyframeReq() {
    sendVds(VDS.KEYFRAME_REQ, 0, 0, null);
  }

  function maybeRequestKeyframe() {
    const now = performance.now();
    if (now - state.lastKeyframeReqAt < 200) return;
    state.lastKeyframeReqAt = now;
    sendKeyframeReq();
  }

  function startPing() {
    stopPing();
    state.lastPongAt = performance.now();
    pingOnce();
    state.pingTimer = window.setInterval(pingOnce, PING_INTERVAL_MS);
    // Liveness watchdog: a half-open connection (NAT timeout, sleep/wake,
    // Wi-Fi handover) never fires onclose. Drop it ourselves so the reconnect
    // logic can bring the desktop back immediately.
    state.pingWatch = window.setInterval(() => {
      if (!state.wsOpen) return;
      if (performance.now() - state.lastPongAt > PING_TIMEOUT_MS) {
        forceReconnect('ping timeout');
      }
    }, 2000);
  }

  function stopPing() {
    if (state.pingTimer) {
      clearInterval(state.pingTimer);
      state.pingTimer = 0;
    }
    if (state.pingWatch) {
      clearInterval(state.pingWatch);
      state.pingWatch = 0;
    }
  }

  function forceReconnect(reason) {
    const ws = state.ws;
    if (!ws) return;
    logWarn('forcing reconnect:', reason);
    state.ws = null;
    state.wsOpen = false;
    state.closeCode = 0;
    try {
      ws.onclose = null;
      ws.close();
    } catch (e) { /* ignore */ }
    onWsClosed();
  }

  function pingOnce() {
    if (!state.wsOpen) return;
    const f = new Float64Array(1);
    f[0] = performance.now();
    sendVds(VDS.PING, 0, 0, new Uint8Array(f.buffer));
  }

  function connect() {
    if (state.manualClose || state.fatal || state.offline) return;
    if (state.ws && (state.ws.readyState === 0 || state.ws.readyState === 1)) return;
    clearTimeout(state.reconnectTimer);
    state.reconnectTimer = 0;
    setStatus('wait', state.everConnected ? 'Reconnecting…' : 'Connecting…');
    const url = (location.protocol === 'https:' ? 'wss://' : 'ws://') + location.host + '/desk/ws';
    let ws;
    try {
      ws = new WebSocket(url);
    } catch (e) {
      scheduleReconnect();
      return;
    }
    ws.binaryType = 'arraybuffer';
    state.ws = ws;
    ws.onopen = () => {
      if (state.ws !== ws) return;
      state.wsOpen = true;
      state.backoff = 300;
      state.closeCode = 0;
      state.everConnected = true;
      clearTimeout(state.veilTimer);
      state.veilTimer = 0;
      sendHello();
      startPing();
      setStatus('wait', 'Negotiating…');
    };
    ws.onmessage = (ev) => {
      if (state.ws !== ws) return;
      if (ev.data instanceof ArrayBuffer) handleMessage(ev.data);
    };
    ws.onclose = (ev) => {
      if (state.ws !== ws) return;
      state.closeCode = ev && ev.code ? ev.code : 0;
      onWsClosed();
    };
    ws.onerror = () => {
      try {
        ws.close();
      } catch (e) { /* ignore */ }
    };
  }

  function scheduleReconnect() {
    if (state.manualClose || state.fatal || state.offline) return;
    clearTimeout(state.reconnectTimer);
    // Jittered exponential backoff: fast first retry (server restart is the
    // common case) without hammering a down backend.
    const delay = Math.max(200, Math.round(state.backoff * (0.85 + Math.random() * 0.3)));
    state.backoff = Math.min(4000, Math.round(state.backoff * 1.6));
    state.reconnectTimer = window.setTimeout(() => {
      state.reconnectTimer = 0;
      connect();
    }, delay);
  }

  function onWsClosed() {
    state.ws = null;
    state.wsOpen = false;
    state.ready = false;
    stopPing();
    clearTimeout(state.firstFrameTimer);
    state.firstFrameTimer = 0;
    teardownDecoder();
    releaseAllInput(true);
    setStatus('warn', 'Disconnected');
    if (state.manualClose || state.fatal) return;
    if (state.closeCode === 1008 || state.closeCode === 1003 || state.closeCode === 1009) {
      fatal('Desktop unavailable', 'The server rejected this session (WebSocket ' + state.closeCode + ')');
      return;
    }
    // Delay the overlay slightly: a reconnect that completes in a few hundred
    // ms should not flash a full-screen "Reconnecting" card.
    clearTimeout(state.veilTimer);
    state.veilTimer = window.setTimeout(() => {
      state.veilTimer = 0;
      if (!state.wsOpen && !state.fatal && !state.manualClose) {
        showVeil('Reconnecting…', 'Connection lost — retrying automatically', false);
      }
    }, 400);
    checkAuth();
    scheduleReconnect();
  }

  function reconnectNow() {
    if (state.fatal || state.manualClose) return;
    state.offline = false;
    state.backoff = 300;
    clearTimeout(state.reconnectTimer);
    state.reconnectTimer = 0;
    const ws = state.ws;
    if (ws) {
      state.ws = null;
      state.wsOpen = false;
      state.closeCode = 0;
      try {
        ws.onclose = null;
        ws.close();
      } catch (e) { /* ignore */ }
      onWsClosed();
      // "Reconnect now" means now: skip the backoff wait.
      clearTimeout(state.reconnectTimer);
      state.reconnectTimer = 0;
      connect();
    } else {
      connect();
    }
  }

  async function checkAuth() {
    const now = performance.now();
    if (now - state.lastAuthCheck < 1500) return;
    state.lastAuthCheck = now;
    try {
      const res = await fetch('index.html?auth=' + Date.now(), {
        cache: 'no-store',
        credentials: 'same-origin',
        redirect: 'follow',
      });
      if (res.url && new URL(res.url).pathname.indexOf('/login') === 0) {
        state.manualClose = true;
        location.replace('/login?next=' + encodeURIComponent(DESKTOP_URL));
      }
    } catch (e) { /* ignore */ }
  }

  /* ---------------- decoder ---------------- */

  function cancelPendingFrame() {
    if (state.frameRaf) {
      cancelAnimationFrame(state.frameRaf);
      state.frameRaf = 0;
    }
    if (state.pendingFrame) {
      try {
        state.pendingFrame.close();
      } catch (e) { /* ignore */ }
      state.pendingFrame = null;
    }
  }

  function teardownDecoder() {
    cancelPendingFrame();
    const dec = state.decoder;
    state.decoder = null;
    if (dec) {
      try {
        dec.close();
      } catch (e) { /* ignore */ }
    }
  }

  function configureDecoder() {
    teardownDecoder();
    if (typeof VideoDecoder === 'undefined') {
      fatal('WebCodecs is not available', 'Use a recent Chrome, Edge, Firefox or Safari with H.264 WebCodecs support.');
      return;
    }
    try {
      const dec = new VideoDecoder({
        output: onVideoFrame,
        error: (err) => {
          if (state.decoder !== dec) return;
          logWarn('decoder error', err && err.message ? err.message : err);
          if (state.hwAccel === 'prefer-hardware') state.hwAccel = 'no-preference';
          state.decoder = null;
          try {
            dec.close();
          } catch (e) { /* ignore */ }
          if (state.ready && !state.fatal) {
            setTimeout(() => {
              if (state.ready && !state.decoder && !state.fatal) recoverDecoder('decoder error');
            }, 20);
          }
        },
      });
      dec.configure({
        codec: state.codec,
        description: state.desc,
        optimizeForLatency: true,
        hardwareAcceleration: state.hwAccel,
      });
      state.decoder = dec;
      state.awaitingKey = true;
      state.decodeTs = 0;
    } catch (err) {
      logWarn('decoder configure failed', err);
      state.decoder = null;
      if (state.hwAccel !== 'no-preference') {
        state.hwAccel = 'no-preference';
        configureDecoder();
        return;
      }
      fatal('Cannot start H.264 decoder (' + state.codec + ')', err && err.message ? err.message : String(err));
    }
  }

  function recoverDecoder(reason) {
    if (!state.ready || !state.desc || state.fatal) return;
    const now = performance.now();
    if (now - state.lastRecoverAt < 150) {
      maybeRequestKeyframe();
      return;
    }
    state.lastRecoverAt = now;
    if (reason) logWarn('resetting decoder:', reason);
    configureDecoder();
    if (state.fatal) return;
    state.awaitingKey = true;
    maybeRequestKeyframe();
  }

  function drawFrameNow(frame) {
    const ctx = state.screenCtx;
    if (ctx) {
      try {
        ctx.drawImage(frame, 0, 0, els.screen.width, els.screen.height);
      } catch (e) { /* ignore */ }
    }
    try {
      frame.close();
    } catch (e) { /* ignore */ }
    state.frameCount++;
    state.framesTotal++;
    state.lastPresentAt = performance.now();
    if (!state.firstFrame) {
      state.firstFrame = true;
      clearTimeout(state.firstFrameTimer);
      state.firstFrameTimer = 0;
      hideVeil();
    }
  }

  function presentPendingFrame() {
    state.frameRaf = 0;
    const frame = state.pendingFrame;
    state.pendingFrame = null;
    if (frame) drawFrameNow(frame);
  }

  function flushPendingFrame() {
    if (state.frameRaf) {
      cancelAnimationFrame(state.frameRaf);
      state.frameRaf = 0;
    }
    const frame = state.pendingFrame;
    state.pendingFrame = null;
    if (frame) drawFrameNow(frame);
  }

  function onVideoFrame(frame) {
    // Coalesce decoded frames onto the display refresh: if compositing is busy,
    // drop superseded frames and present only the newest one (keeps latency low).
    if (state.pendingFrame) {
      try {
        state.pendingFrame.close();
      } catch (e) { /* ignore */ }
    }
    state.pendingFrame = frame;
    if (!state.frameRaf) state.frameRaf = requestAnimationFrame(presentPendingFrame);
  }

  function armFirstFrameWatchdog() {
    clearTimeout(state.firstFrameTimer);
    state.firstFrameTimer = window.setTimeout(() => {
      if (!state.ready || state.firstFrame || state.fatal) return;
      recoverDecoder('first frame timeout');
      armFirstFrameWatchdog();
    }, 3000);
  }

  function decodeVideo(flags, seq, payload) {
    const dec = state.decoder;
    if (!dec || dec.state !== 'configured') return;
    const isKey = (flags & FLAG_KEY) !== 0;
    if (state.awaitingKey) {
      if (!isKey) return;
      state.awaitingKey = false;
    }
    if (dec.decodeQueueSize > 8) {
      // Drop delta frames instead of resetting the decoder: a reset forces a
      // fresh keyframe and shows up as flicker on slow links. Only recover when
      // the queue stays stuck (too many drops or nothing presented for 2s).
      if (!isKey) {
        state.droppedFrames++;
        const stuck = state.lastPresentAt > 0 && (performance.now() - state.lastPresentAt > 2000);
        if (state.droppedFrames > 30 || stuck) {
          state.droppedFrames = 0;
          recoverDecoder('decode queue stuck');
        }
        return;
      }
      recoverDecoder('keyframe queue');
      return;
    }
    state.droppedFrames = 0;
    state.decodeTs += state.frameUs;
    try {
      dec.decode(
        new EncodedVideoChunk({
          type: isKey ? 'key' : 'delta',
          timestamp: Math.round(state.decodeTs),
          data: payload,
        })
      );
    } catch (err) {
      logWarn('decode enqueue failed', err);
      recoverDecoder('decode enqueue');
    }
  }

  /* ---------------- hybrid patch fast path ---------------- */

  function lz4Decompress(src, dst) {
    const sl = src.length;
    const dl = dst.length;
    let ip = 0, op = 0;
    while (ip < sl) {
      const token = src[ip++];
      let lit = token >>> 4;
      if (lit === 15) {
        let b;
        do {
          if (ip >= sl) return -1;
          b = src[ip++];
          lit += b;
        } while (b === 255);
      }
      if (ip + lit > sl || op + lit > dl) return -1;
      if (lit) {
        dst.set(src.subarray(ip, ip + lit), op);
        ip += lit;
        op += lit;
      }
      if (ip >= sl) break;
      if (ip + 2 > sl) return -1;
      const off = src[ip] | (src[ip + 1] << 8);
      ip += 2;
      if (off === 0 || off > op) return -1;
      let ml = (token & 15) + 4;
      if ((token & 15) === 15) {
        let b;
        do {
          if (ip >= sl) return -1;
          b = src[ip++];
          ml += b;
        } while (b === 255);
      }
      if (op + ml > dl) return -1;
      let ref = op - off;
      for (let i = 0; i < ml; i++) dst[op++] = dst[ref++];
    }
    return op;
  }

  function handlePatch(flags, body) {
    if (body.byteLength < 12) return;
    const dv = new DataView(body.buffer, body.byteOffset, body.byteLength);
    const x = dv.getUint16(0);
    const y = dv.getUint16(2);
    const w = dv.getUint16(4);
    const h = dv.getUint16(6);
    const rawLen = dv.getUint32(8);
    if (!w || !h || rawLen !== w * h * 4) return;
    if (x + w > state.width || y + h > state.height) return;
    const data = body.subarray(12);
    let raw;
    if (flags & PATCH_PALETTE) {
      // 64-byte RGBA palette followed by 4-bit indices (LZ4 when flagged).
      if (data.byteLength < 64) return;
      const pal = data.subarray(0, 64);
      const idxData = data.subarray(64);
      const npix = w * h;
      const packedLen = (npix + 1) >> 1;
      const packed = new Uint8Array(packedLen);
      if (flags & PATCH_LZ4) {
        if (lz4Decompress(idxData, packed) !== packedLen) {
          logWarn('palette lz4 decode failed');
          return;
        }
      } else {
        if (idxData.byteLength !== packedLen) return;
        packed.set(idxData);
      }
      raw = new Uint8ClampedArray(npix * 4);
      // 32-bit palette LUT: one store per pixel instead of four byte stores.
      const pal32 = new Uint32Array(16);
      new Uint8Array(pal32.buffer).set(pal);
      const raw32 = new Uint32Array(raw.buffer);
      for (let i = 0; i < npix; i++) {
        const byte = packed[i >> 1];
        raw32[i] = pal32[(i & 1) ? (byte >> 4) : (byte & 0x0f)];
      }
    } else if (flags & PATCH_LZ4) {
      raw = new Uint8ClampedArray(rawLen);
      if (lz4Decompress(data, raw) !== rawLen) {
        logWarn('patch lz4 decode failed');
        return;
      }
    } else {
      if (data.byteLength !== rawLen) return;
      raw = new Uint8ClampedArray(data.buffer, data.byteOffset, rawLen);
    }
    // Preserve display order: an older decoded VideoFrame must land first.
    flushPendingFrame();
    const ctx = state.screenCtx;
    if (ctx) {
      try {
        ctx.putImageData(new ImageData(raw, w, h), x, y);
      } catch (e) { /* ignore */ }
    }
    if (state.firstFrame) {
      state.frameCount++;
      state.framesTotal++;
    }
  }

  /* ---------------- VDS message handling ---------------- */

  function handleMessage(buf) {
    if (buf.byteLength < 12) return;
    const dv = new DataView(buf);
    const type = dv.getUint8(0);
    const flags = dv.getUint8(1);
    const len = dv.getUint32(4);
    const seq = dv.getUint32(8);
    if (12 + len > buf.byteLength) return;
    const body = new Uint8Array(buf, 12, len);

    switch (type) {
      case VDS.WELCOME:
        try {
          const w = JSON.parse(textDecoder.decode(body));
          state.session = w.session || '';
          state.agentVersion = w.version || '';
          if (els.infoAgent) els.infoAgent.textContent = state.agentVersion || '–';
          if (els.sessionInfo) els.sessionInfo.textContent = state.agentVersion ? 'agent ' + state.agentVersion : 'cloud desktop';
        } catch (e) { /* ignore */ }
        break;
      case VDS.CONFIG:
        handleConfig(body);
        break;
      case VDS.VIDEO:
        if (state.ready && !state.paused) {
          state.byteCount += len;
          decodeVideo(flags, seq, body);
        }
        break;
      case VDS.PATCH:
        if (state.ready && !state.paused) {
          state.byteCount += len;
          handlePatch(flags, body);
        }
        break;
      case VDS.PONG:
        handlePong(body);
        break;
      case VDS.ERROR:
        handleServerError(body);
        break;
      case VDS.CURSOR:
        handleCursor(flags, body);
        break;
      case VDS.CLIPBOARD:
        handleRemoteClipboard(flags, body);
        break;
      default:
        break;
    }
  }

  function handleConfig(body) {
    if (body.byteLength < 8) return;
    const dv = new DataView(body.buffer, body.byteOffset, body.byteLength);
    const w = dv.getUint16(0);
    const h = dv.getUint16(2);
    const fps = dv.getUint8(4);
    const codec = dv.getUint8(5);
    const dlen = dv.getUint16(6);
    if (codec !== 1 || body.byteLength < 8 + dlen || dlen < 4) {
      fatal('Unsupported stream configuration', 'Unexpected CONFIG frame from server.');
      return;
    }
    const desc = body.slice(8, 8 + dlen);
    const hex = (b) => b.toString(16).padStart(2, '0');
    state.width = w;
    state.height = h;
    state.fps = fps || 30;
    state.frameUs = 1e6 / state.fps;
    state.codec = 'avc1.' + hex(desc[1]) + hex(desc[2]) + hex(desc[3]);
    state.desc = desc;
    els.screen.width = w;
    els.screen.height = h;
    state.ready = true;
    state.firstFrame = false;
    state.hwAccel = 'prefer-hardware';
    configureDecoder();
    if (state.fatal) return;
    fit();
    sendKeyframeReq();
    armFirstFrameWatchdog();
    els.statRes.textContent = w + '×' + h;
    if (els.infoRes) els.infoRes.textContent = w + '×' + h;
    if (els.infoCodec) els.infoCodec.textContent = state.codec;
    sendQuality();
    setStatus('ok', 'Connected');
  }

  function handlePong(body) {
    state.lastPongAt = performance.now();
    if (body.byteLength !== 8) return;
    const f = new Float64Array(body.slice().buffer);
    const rtt = performance.now() - f[0];
    if (rtt >= 0 && rtt < 60000) {
      state.rtt = rtt;
      els.statRtt.textContent = String(Math.round(rtt));
    }
  }

  function handleServerError(body) {
    let msg = 'Unknown server error';
    try {
      const o = JSON.parse(textDecoder.decode(body));
      msg = (o.code ? o.code + ': ' : '') + (o.message || msg);
    } catch (e) {
      msg = textDecoder.decode(body) || msg;
    }
    fatal('Desktop unavailable', msg);
  }

  function handleCursor(flags, body) {
    if (body.byteLength < 12) return;
    const dv = new DataView(body.buffer, body.byteOffset, body.byteLength);
    state.cursor.x = dv.getUint16(0);
    state.cursor.y = dv.getUint16(2);
    const hx = dv.getUint16(4);
    const hy = dv.getUint16(6);
    const w = dv.getUint16(8);
    const h = dv.getUint16(10);
    if (flags & CURSOR_HAS_IMAGE) {
      if (w > 0 && h > 0 && body.byteLength >= 12 + w * h * 4) {
        const pxBytes = body.slice(12, 12 + w * h * 4);
        const px = new Uint32Array(pxBytes.buffer);
        const img = new ImageData(w, h);
        const out = img.data;
        for (let i = 0; i < px.length; i++) {
          const p = px[i];
          const a = p >>> 24;
          const o = i * 4;
          if (a === 0) continue;
          const r = (p >>> 16) & 255;
          const g = (p >>> 8) & 255;
          const b = p & 255;
          if (a === 255) {
            out[o] = r;
            out[o + 1] = g;
            out[o + 2] = b;
            out[o + 3] = 255;
          } else {
            const k = 255 / a;
            out[o] = Math.min(255, Math.round(r * k));
            out[o + 1] = Math.min(255, Math.round(g * k));
            out[o + 2] = Math.min(255, Math.round(b * k));
            out[o + 3] = a;
          }
        }
        if (!state.cursorImg) state.cursorImg = document.createElement('canvas');
        state.cursorImg.width = w;
        state.cursorImg.height = h;
        const cctx = state.cursorImg.getContext('2d');
        cctx.clearRect(0, 0, w, h);
        cctx.putImageData(img, 0, 0);
        state.cursor.w = w;
        state.cursor.h = h;
        state.cursor.hx = hx;
        state.cursor.hy = hy;
        state.cursor.hasImage = true;
        state.cursor.visible = true;
        els.viewport.classList.add('custom-cursor');
      } else if (w === 0 || h === 0) {
        state.cursor.hasImage = false;
        state.cursor.visible = false;
      }
    }
    scheduleCursorDraw();
  }

  /* ---------------- bridge: file sharing ---------------- */

  function toast(message, kind) {
    if (!els.toasts) return;
    const el = document.createElement('div');
    el.className = 'toast' + (kind ? ' ' + kind : '');
    el.textContent = message;
    els.toasts.appendChild(el);
    requestAnimationFrame(() => el.classList.add('show'));
    setTimeout(() => {
      el.classList.remove('show');
      setTimeout(() => el.remove(), 250);
    }, 2600);
  }

  async function bridgeFetch(path, options) {
    const res = await fetch(BRIDGE_URL + path, Object.assign({ cache: 'no-store' }, options || {}));
    if (!res.ok) throw new Error('HTTP ' + res.status);
    return res.json();
  }

  /* ---------------- direct clipboard (Ctrl+C / Ctrl+V) ----------------
   * Clipboard text travels over the existing VDS WebSocket (0x15/0x16/0x17):
   *   Ctrl+C in the desktop -> agent reads the X11 CLIPBOARD -> we write it to
   *   the computer clipboard; Ctrl+V here -> we read the computer clipboard ->
   *   agent owns the X11 CLIPBOARD/PRIMARY -> the remote app pastes it.
   * No side panel, no HTTP polling. */

  function encodeClipboard(text) {
    const full = textEncoder.encode(text);
    if (full.byteLength <= CLIPBOARD_MAX_BYTES) return full;
    const buf = new Uint8Array(CLIPBOARD_MAX_BYTES);
    const res = textEncoder.encodeInto(text, buf);
    toast('Clipboard text is large — pasted the first 128 KB', 'warn');
    return buf.subarray(0, res.written);
  }

  function sendClipboardSet(text) {
    if (!text) return false;
    state.clipboard.remote = text;
    return sendVds(VDS.CLIPBOARD_SET, 0, 0, encodeClipboard(text));
  }

  function writeLocalClipboard(text) {
    const clip = state.clipboard;
    if (!text) return Promise.resolve(true);
    if (!navigator.clipboard || !navigator.clipboard.writeText) {
      clip.pendingLocal = text;
      return Promise.resolve(false);
    }
    // Always write: the local clipboard can be changed by any other app at any
    // time, so "we already wrote this text" is not a safe reason to skip.
    return navigator.clipboard.writeText(text).then(
      () => {
        clip.pendingLocal = '';
        return true;
      },
      () => {
        // Normally "document is not focused": keep it and retry on the next
        // click or keypress inside the page.
        clip.pendingLocal = text;
        return false;
      }
    );
  }

  function flushLocalClipboard() {
    const clip = state.clipboard;
    if (!clip.pendingLocal) return;
    if (performance.now() - clip.pendingAt < 400) return;
    clip.pendingAt = performance.now();
    writeLocalClipboard(clip.pendingLocal);
  }

  function handleRemoteClipboard(flags, body) {
    const text = textDecoder.decode(body);
    if (!text) return;
    const clip = state.clipboard;
    // Every broadcast is a real copy action in the desktop (XFixes fires even
    // when the same owner re-asserts the selection), so mirror it every time:
    // the computer clipboard may have been changed by another app meanwhile.
    clip.remote = text;
    writeLocalClipboard(text);
  }

  function finishPaste(text, keysym) {
    if (text) sendClipboardSet(text);
    // Same WebSocket, ordered: the agent owns the selection before V arrives.
    sendKey(keysym, 1);
    setTimeout(() => sendKey(keysym, 0), 18);
  }

  function requestPaste(keysym) {
    const clip = state.clipboard;
    if (clip.paste) clearTimeout(clip.paste.timer);
    const paste = { keysym: keysym || 0x76, timer: 0 };
    clip.paste = paste;
    // Ctrl+V makes the browser fire a `paste` event (also on the non-editable
    // canvas) which exposes the local clipboard with no permission prompt.
    // If that event does not arrive, fall back to the async Clipboard API.
    paste.timer = window.setTimeout(() => {
      if (clip.paste !== paste) return;
      clip.paste = null;
      if (!navigator.clipboard || !navigator.clipboard.readText) {
        toast('Clipboard is not available in this browser', 'warn');
        finishPaste('', paste.keysym);
        return;
      }
      navigator.clipboard.readText().then(
        (text) => finishPaste(text || '', paste.keysym),
        () => {
          toast('Browser blocked clipboard access — allow it for this site, then paste again', 'warn');
          finishPaste('', paste.keysym);
        }
      );
    }, 120);
  }

  function onPasteEvent(e) {
    if (isTypingTarget(e.target)) return;
    const clip = state.clipboard;
    const paste = clip.paste;
    if (!paste || !state.ready) return;
    e.preventDefault();
    clearTimeout(paste.timer);
    clip.paste = null;
    let text = '';
    try {
      text = e.clipboardData ? e.clipboardData.getData('text/plain') : '';
    } catch (err) {
      text = '';
    }
    finishPaste(text || '', paste.keysym);
  }

  function bindClipboard() {
    document.addEventListener('paste', onPasteEvent, true);
    window.addEventListener('pointerdown', flushLocalClipboard, true);
    window.addEventListener('keydown', flushLocalClipboard, true);
  }

  function fmtSize(n) {
    if (n < 1024) return n + ' B';
    if (n < 1048576) return (n / 1024).toFixed(1) + ' KB';
    if (n < 1073741824) return (n / 1048576).toFixed(1) + ' MB';
    return (n / 1073741824).toFixed(2) + ' GB';
  }

  function joinPath(base, name) {
    if (!base) return name;
    return base.replace(/\/+$/, '') + '/' + name;
  }

  async function loadFiles(path) {
    if (!els.filesList) return;
    try {
      const q = path ? '?path=' + encodeURIComponent(path) : '';
      const data = await bridgeFetch('/files' + q);
      state.files.path = data.path;
      state.files.parent = data.parent;
      state.files.entries = data.entries || [];
      if (els.filesPath) els.filesPath.textContent = data.path;
      renderFiles();
      try { localStorage.setItem('vdesk.files.path', data.path); } catch (e) { /* ignore */ }
    } catch (e) {
      els.filesList.textContent = '';
      const empty = document.createElement('div');
      empty.className = 'files-empty';
      empty.textContent = 'Cannot read ' + (path || 'folder');
      els.filesList.appendChild(empty);
    }
  }

  function renderFiles() {
    const list = els.filesList;
    if (!list) return;
    list.textContent = '';
    if (!state.files.entries.length) {
      const empty = document.createElement('div');
      empty.className = 'files-empty';
      empty.textContent = 'This folder is empty';
      list.appendChild(empty);
      return;
    }
    for (const entry of state.files.entries) {
      const row = document.createElement('div');
      row.className = 'file-row';

      const ico = document.createElement('span');
      ico.className = 'file-ico';
      ico.innerHTML = entry.dir
        ? '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/></svg>'
        : '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8z"/><path d="M14 3v5h5"/></svg>';
      row.appendChild(ico);

      const name = document.createElement('button');
      name.type = 'button';
      name.className = 'file-name';
      name.textContent = entry.name + (entry.link ? ' ↗' : '');
      name.title = entry.name;
      name.addEventListener('click', () => {
        const full = joinPath(state.files.path, entry.name);
        if (entry.dir) loadFiles(full);
        else downloadFile(full);
      });
      row.appendChild(name);

      const meta = document.createElement('span');
      meta.className = 'file-meta';
      meta.textContent = entry.dir ? 'folder' : fmtSize(entry.size);
      row.appendChild(meta);

      const actions = document.createElement('span');
      actions.className = 'file-actions';
      if (!entry.dir) {
        const dl = document.createElement('button');
        dl.type = 'button';
        dl.title = 'Download';
        dl.textContent = '↓';
        dl.addEventListener('click', () => downloadFile(joinPath(state.files.path, entry.name)));
        actions.appendChild(dl);
      }
      const del = document.createElement('button');
      del.type = 'button';
      del.title = 'Delete';
      del.textContent = '✕';
      del.addEventListener('click', () => deleteFile(joinPath(state.files.path, entry.name), entry.name));
      actions.appendChild(del);
      row.appendChild(actions);

      list.appendChild(row);
    }
  }

  function downloadFile(path) {
    const a = document.createElement('a');
    a.href = BRIDGE_URL + '/files/download?path=' + encodeURIComponent(path);
    a.download = '';
    document.body.appendChild(a);
    a.click();
    a.remove();
    toast('Downloading ' + path.split('/').pop(), 'ok');
  }

  async function deleteFile(path, name) {
    if (!window.confirm('Delete "' + name + '" from the remote desktop?')) return;
    try {
      await bridgeFetch('/files/delete', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ path: path }),
      });
      toast('Deleted ' + name, 'ok');
      loadFiles(state.files.path);
    } catch (e) {
      toast('Delete failed', 'err');
    }
  }

  function uploadFiles(fileList) {
    const files = Array.from(fileList || []);
    if (!files.length) return;
    const dir = state.files.path || '/root/Desktop';
    let index = 0;
    const uploadNext = () => {
      if (index >= files.length) {
        if (els.uploadStatus) els.uploadStatus.textContent = 'Uploaded ' + files.length + ' file(s)';
        toast('Uploaded ' + files.length + ' file(s) to ' + dir, 'ok');
        loadFiles(dir);
        return;
      }
      const file = files[index++];
      const url = BRIDGE_URL + '/files/upload?path=' + encodeURIComponent(dir) + '&name=' + encodeURIComponent(file.name);
      const xhr = new XMLHttpRequest();
      xhr.open('POST', url, true);
      xhr.upload.onprogress = (ev) => {
        if (ev.lengthComputable && els.uploadStatus) {
          els.uploadStatus.textContent = 'Uploading ' + file.name + ' · ' + Math.round((ev.loaded / ev.total) * 100) + '%';
        }
      };
      xhr.onload = () => {
        if (xhr.status >= 200 && xhr.status < 300) {
          uploadNext();
        } else {
          toast('Upload failed: ' + file.name, 'err');
          uploadNext();
        }
      };
      xhr.onerror = () => {
        toast('Upload failed: ' + file.name, 'err');
        uploadNext();
      };
      xhr.send(file);
    };
    uploadNext();
  }

  /* ---------------- quality presets ---------------- */

  const QUALITY_PRESETS = {
    auto: { crf: 22, mbps: 6 },
    high: { crf: 20, mbps: 8 },
    balanced: { crf: 26, mbps: 3 },
    low: { crf: 34, mbps: 1 },
  };

  function sendQuality() {
    if (!state.ready) return;
    sendVds(VDS.SET_QUALITY, 0, 0, new Uint8Array([state.crf, state.maxrateMbps]));
  }

  function setQualityMode(mode) {
    if (!QUALITY_PRESETS[mode]) mode = 'auto';
    state.qualityMode = mode;
    const preset = QUALITY_PRESETS[mode];
    state.crf = preset.crf;
    state.maxrateMbps = preset.mbps;
    try { localStorage.setItem('vdesk.quality', mode); } catch (e) { /* ignore */ }
    if (els.qualityGroup) {
      els.qualityGroup.querySelectorAll('button').forEach((b) => {
        b.classList.toggle('active', b.dataset.quality === mode);
      });
    }
    sendQuality();
  }

  /* ---------------- side panel ---------------- */

  function setActiveTab(name) {
    els.tabs.forEach((t) => t.classList.toggle('active', t.dataset.tab === name));
    Object.keys(els.tabPanels).forEach((key) => {
      const panel = els.tabPanels[key];
      if (panel) panel.classList.toggle('active', key === name);
    });
    if (name === 'files' && !state.files.path) {
      let start = '/root/Desktop';
      try { start = localStorage.getItem('vdesk.files.path') || start; } catch (e) { /* ignore */ }
      loadFiles(start);
    }
  }

  function openPanel(tab) {
    if (els.panel.classList.contains('open') && els.panel.dataset.tab === tab) {
      closePanel();
      return;
    }
    els.panel.dataset.tab = tab;
    els.panel.classList.add('open');
    els.panel.setAttribute('aria-hidden', 'false');
    setActiveTab(tab);
    if (els.btnFiles) els.btnFiles.classList.toggle('active', tab === 'files');
    if (els.btnSettings) els.btnSettings.classList.toggle('active', tab === 'settings');
  }

  function closePanel() {
    els.panel.classList.remove('open');
    els.panel.setAttribute('aria-hidden', 'true');
    if (els.btnFiles) els.btnFiles.classList.remove('active');
    if (els.btnSettings) els.btnSettings.classList.remove('active');
  }

  /* ---------------- input: mouse / wheel / keyboard ---------------- */

  function sendMouseMove(x, y) {
    const b = new Uint8Array(5);
    b[0] = INPUT_MOVE;
    b[1] = (x >> 8) & 255;
    b[2] = x & 255;
    b[3] = (y >> 8) & 255;
    b[4] = y & 255;
    return sendVds(VDS.INPUT, 0, 0, b);
  }

  function sendButton(button, down, x, y) {
    const b = new Uint8Array(7);
    b[0] = INPUT_BUTTON;
    b[1] = button;
    b[2] = down ? 1 : 0;
    b[3] = (x >> 8) & 255;
    b[4] = x & 255;
    b[5] = (y >> 8) & 255;
    b[6] = y & 255;
    return sendVds(VDS.INPUT, 0, 0, b);
  }

  function sendKey(keysym, down) {
    const b = new Uint8Array(8);
    b[0] = INPUT_KEY;
    b[1] = down ? 1 : 0;
    b[4] = (keysym >>> 24) & 255;
    b[5] = (keysym >>> 16) & 255;
    b[6] = (keysym >>> 8) & 255;
    b[7] = keysym & 255;
    return sendVds(VDS.INPUT, 0, 0, b);
  }

  function queueMove(x, y) {
    state.pendingMove = [x, y];
    if (state.moveRaf) return;
    state.moveRaf = requestAnimationFrame(() => {
      state.moveRaf = 0;
      const m = state.pendingMove;
      state.pendingMove = null;
      if (m) sendMouseMove(m[0], m[1]);
    });
  }

  function releaseAllInput(skipSend) {
    if (!skipSend && state.ready) {
      for (const ks of state.pressedKeys.values()) sendKey(ks, 0);
      for (const b of state.buttons.values()) sendButton(b.button, 0, b.x, b.y);
    }
    state.pressedKeys.clear();
    state.buttons.clear();
    state.wheelAccum = 0;
    state.pendingMove = null;
  }

  function bindMouse() {
    const vp = els.viewport;

    vp.addEventListener('pointermove', (e) => {
      if (!state.ready) return;
      const [x, y] = toVideo(e.clientX, e.clientY);
      updateLocalCursor(x, y);
      queueMove(x, y);
    });

    vp.addEventListener('pointerdown', (e) => {
      if (!state.ready) return;
      e.preventDefault();
      try {
        vp.focus({ preventScroll: true });
      } catch (err) { /* ignore */ }
      const btn = e.button === 0 ? 1 : e.button === 1 ? 2 : e.button === 2 ? 3 : 0;
      if (!btn) return;
      const [x, y] = toVideo(e.clientX, e.clientY);
      updateLocalCursor(x, y);
      state.pendingMove = null;
      try {
        vp.setPointerCapture(e.pointerId);
      } catch (err) { /* ignore */ }
      state.buttons.set(e.pointerId, { button: btn, x, y });
      sendButton(btn, 1, x, y);
    });

    const endPointer = (e) => {
      const b = state.buttons.get(e.pointerId);
      if (!b) return;
      state.buttons.delete(e.pointerId);
      const [x, y] = toVideo(e.clientX, e.clientY);
      updateLocalCursor(x, y);
      sendButton(b.button, 0, x, y);
      try {
        vp.releasePointerCapture(e.pointerId);
      } catch (err) { /* ignore */ }
    };
    vp.addEventListener('pointerup', endPointer);
    vp.addEventListener('pointercancel', endPointer);
    vp.addEventListener('lostpointercapture', (e) => {
      const b = state.buttons.get(e.pointerId);
      if (!b) return;
      state.buttons.delete(e.pointerId);
      sendButton(b.button, 0, b.x, b.y);
    });

    vp.addEventListener('contextmenu', (e) => e.preventDefault());
    vp.addEventListener('dragstart', (e) => e.preventDefault());

    vp.addEventListener(
      'wheel',
      (e) => {
        if (!state.ready) return;
        e.preventDefault();
        const [x, y] = toVideo(e.clientX, e.clientY);
        updateLocalCursor(x, y);
        let dy = e.deltaY || 0;
        let dx = e.deltaX || 0;
        if (e.deltaMode === 1) {
          dy *= 40;
          dx *= 40;
        } else if (e.deltaMode === 2) {
          dy *= 400;
          dx *= 400;
        }
        if (dy !== 0 && state.wheelAccum !== 0 && Math.sign(dy) !== Math.sign(state.wheelAccum)) state.wheelAccum = 0;
        state.wheelAccum += dy;
        while (state.wheelAccum >= 80) {
          state.wheelAccum -= 80;
          sendButton(5, 1, x, y);
          sendButton(5, 0, x, y);
        }
        while (state.wheelAccum <= -80) {
          state.wheelAccum += 80;
          sendButton(4, 1, x, y);
          sendButton(4, 0, x, y);
        }
        while (dx >= 80) {
          dx -= 80;
          sendButton(7, 1, x, y);
          sendButton(7, 0, x, y);
        }
        while (dx <= -80) {
          dx += 80;
          sendButton(6, 1, x, y);
          sendButton(6, 0, x, y);
        }
      },
      { passive: false }
    );
  }

  const XK = {
    ShiftL: 0xffe1, ShiftR: 0xffe2,
    ControlL: 0xffe3, ControlR: 0xffe4,
    AltL: 0xffe9, AltR: 0xffea,
    SuperL: 0xffeb, SuperR: 0xffec,
    CapsLock: 0xffe5, NumLock: 0xff7f, ScrollLock: 0xff14,
    Backspace: 0xff08, Tab: 0xff09, Enter: 0xff0d, Escape: 0xff1b,
    Insert: 0xff63, Delete: 0xffff, Home: 0xff50, End: 0xff57,
    PageUp: 0xff55, PageDown: 0xff56,
    Left: 0xff51, Up: 0xff52, Right: 0xff53, Down: 0xff54,
    Pause: 0xff13, Print: 0xff61, Menu: 0xff67,
    F1: 0xffbe,
  };

  function keysymFor(e) {
    switch (e.code) {
      case 'ShiftLeft': return XK.ShiftL;
      case 'ShiftRight': return XK.ShiftR;
      case 'ControlLeft': return XK.ControlL;
      case 'ControlRight': return XK.ControlR;
      case 'AltLeft': return XK.AltL;
      case 'AltRight': return XK.AltR;
      case 'MetaLeft': case 'OSLeft': case 'SuperLeft': return XK.SuperL;
      case 'MetaRight': case 'OSRight': case 'SuperRight': return XK.SuperR;
      case 'CapsLock': return XK.CapsLock;
      case 'NumLock': return XK.NumLock;
      case 'ScrollLock': return XK.ScrollLock;
      case 'Backspace': return XK.Backspace;
      case 'Tab': return XK.Tab;
      case 'Enter': case 'NumpadEnter': return XK.Enter;
      case 'Escape': return XK.Escape;
      case 'Insert': return XK.Insert;
      case 'Delete': return XK.Delete;
      case 'Home': return XK.Home;
      case 'End': return XK.End;
      case 'PageUp': return XK.PageUp;
      case 'PageDown': return XK.PageDown;
      case 'ArrowLeft': return XK.Left;
      case 'ArrowUp': return XK.Up;
      case 'ArrowRight': return XK.Right;
      case 'ArrowDown': return XK.Down;
      case 'Pause': return XK.Pause;
      case 'PrintScreen': return XK.Print;
      case 'ContextMenu': case 'Menu': return XK.Menu;
      case 'AltGraph': return 0xfe03;
      case 'Help': return 0xff6a;
      case 'Undo': return 0xff65;
      case 'Again': return 0xff66;
      case 'Find': return 0xff68;
      case 'Cancel': return 0xff69;
      case 'Select': return 0xff60;
      case 'Clear': return 0xff0b;
      case 'Execute': return 0xff62;
      default:
        break;
    }
    if (/^F([1-9]|1[0-2])$/.test(e.code)) {
      return XK.F1 + (parseInt(e.code.slice(1), 10) - 1);
    }
    const key = e.key;
    if (key && key !== 'Unidentified' && key !== 'Dead' && key !== 'Process') {
      const cps = Array.from(key);
      if (cps.length === 1) {
        const cp = cps[0].codePointAt(0);
        if (cp >= 0x20 && cp < 0x7f) return cp;
        if (cp >= 0xa0 && cp < 0x100) return cp;
        if (cp >= 0x100) return 0x01000000 + cp;
      }
    }
    return 0;
  }

  function isTypingTarget(t) {
    if (!t || !t.tagName) return false;
    const tag = t.tagName;
    return tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || t.isContentEditable;
  }

  function bindKeyboard() {
    window.addEventListener(
      'keydown',
      (e) => {
        if (e.isComposing || e.key === 'Process' || e.key === 'Dead' || e.key === 'Unidentified') return;
        if (e.key === 'F11' && !e.ctrlKey && !e.altKey && !e.shiftKey && !e.metaKey) {
          e.preventDefault();
          toggleFullscreen();
          return;
        }
        if (isTypingTarget(e.target)) return;
        if (e.key === 'Escape' && els.panel && els.panel.classList.contains('open')) {
          closePanel();
          return;
        }
        if (!state.ready) return;
        if (!e.repeat && (e.ctrlKey || e.metaKey) && !e.altKey && e.code === 'KeyV') {
          // Leave the default action alone: the browser then fires a `paste`
          // event carrying the local clipboard text (no permission prompt).
          state.suppressKeyUp.add(e.code);
          requestPaste(keysymFor(e) || 0x76);
          return;
        }
        if (!e.repeat && (e.ctrlKey || e.metaKey) && !e.altKey && e.code === 'KeyC') {
          // Copying text selected inside the page UI stays a local copy.
          if (window.getSelection && String(window.getSelection())) return;
          // Otherwise the remote app owns the copy: stop the browser from
          // overwriting the local clipboard with the (empty) page selection.
          // The agent mirrors the desktop selection back as soon as the app
          // sets it (XFixes), so Ctrl+C in a terminal (SIGINT) touches nothing.
          e.preventDefault();
        }
        if (e.repeat) {
          // The X server auto-repeats while the key stays down; re-sending
          // keydown for every browser repeat only wastes bandwidth.
          e.preventDefault();
          return;
        }
        const ks = keysymFor(e);
        if (!ks) return;
        e.preventDefault();
        if (!state.pressedKeys.has(e.code)) state.pressedKeys.set(e.code, ks);
        sendKey(ks, 1);
      },
      { capture: true }
    );

    window.addEventListener(
      'keyup',
      (e) => {
        if (e.key === 'F11') return;
        if (isTypingTarget(e.target)) return;
        if (state.suppressKeyUp.has(e.code)) {
          state.suppressKeyUp.delete(e.code);
          return;
        }
        if (!state.ready) return;
        let ks = state.pressedKeys.get(e.code);
        if (ks === undefined) {
          ks = keysymFor(e);
          if (!ks) return;
          e.preventDefault();
          sendKey(ks, 0);
          return;
        }
        e.preventDefault();
        state.pressedKeys.delete(e.code);
        sendKey(ks, 0);
      },
      { capture: true }
    );

    window.addEventListener('blur', () => releaseAllInput(false));
    document.addEventListener('visibilitychange', () => {
      if (document.hidden) {
        releaseAllInput(false);
        state.paused = true;
      } else {
        if (state.paused) {
          state.paused = false;
          if (state.ready) {
            // Frames were skipped while hidden: resume from a clean keyframe.
            state.awaitingKey = true;
            state.droppedFrames = 0;
            maybeRequestKeyframe();
          }
        }
        if (!state.wsOpen && !state.manualClose && !state.fatal) {
          clearTimeout(state.reconnectTimer);
          state.backoff = 300;
          connect();
        }
      }
    });
    window.addEventListener('offline', () => {
      state.offline = true;
      if (!state.fatal && !state.manualClose) setStatus('warn', 'Offline');
    });
    window.addEventListener('online', () => {
      state.offline = false;
      if (!state.wsOpen && !state.manualClose && !state.fatal) {
        clearTimeout(state.reconnectTimer);
        state.backoff = 300;
        connect();
      }
    });
    window.addEventListener('focus', () => {
      if (!state.wsOpen && !state.manualClose && !state.fatal && !state.offline) {
        clearTimeout(state.reconnectTimer);
        state.backoff = 300;
        connect();
      }
    });
    window.addEventListener('pagehide', () => {
      state.manualClose = true;
      try {
        if (state.ws) state.ws.close();
      } catch (e) { /* ignore */ }
    });
  }

  /* ---------------- fullscreen / UI buttons ---------------- */

  function toggleFullscreen() {
    if (document.fullscreenElement) {
      document.exitFullscreen().catch(() => {});
    } else if (document.documentElement.requestFullscreen) {
      document.documentElement.requestFullscreen().catch(() => {});
    }
  }

  function bindUi() {
    els.btnFull.addEventListener('click', toggleFullscreen);
    document.addEventListener('fullscreenchange', () => {
      const on = !!document.fullscreenElement;
      document.body.classList.toggle('fullscreen', on);
      document.body.classList.remove('bar-visible');
      els.btnFull.classList.toggle('active', on);
      setTimeout(fit, 60);
    });
    document.addEventListener('mousemove', (e) => {
      if (!document.fullscreenElement) return;
      document.body.classList.toggle('bar-visible', e.clientY <= 64);
    });

    els.btnLogout.addEventListener('click', () => {
      state.manualClose = true;
      try {
        if (state.ws) state.ws.close();
      } catch (e) { /* ignore */ }
    });

    els.veilBtn.addEventListener('click', () => {
      if (state.fatal) {
        location.reload();
      } else {
        reconnectNow();
      }
    });

    // ----- side panel -----
    if (els.btnFiles) els.btnFiles.addEventListener('click', () => openPanel('files'));
    if (els.btnSettings) els.btnSettings.addEventListener('click', () => openPanel('settings'));
    if (els.panelClose) els.panelClose.addEventListener('click', closePanel);
    els.tabs.forEach((t) => t.addEventListener('click', () => {
      els.panel.dataset.tab = t.dataset.tab;
      setActiveTab(t.dataset.tab);
      if (els.btnFiles) els.btnFiles.classList.toggle('active', t.dataset.tab === 'files');
      if (els.btnSettings) els.btnSettings.classList.toggle('active', t.dataset.tab === 'settings');
    }));
    if (els.btnReconnect) els.btnReconnect.addEventListener('click', reconnectNow);

    // ----- files -----
    if (els.filesRefresh) els.filesRefresh.addEventListener('click', () => loadFiles(state.files.path || '/root/Desktop'));
    if (els.filesUp) els.filesUp.addEventListener('click', () => { if (state.files.parent) loadFiles(state.files.parent); });
    if (els.filesUpload) els.filesUpload.addEventListener('click', () => { if (els.fileInput) els.fileInput.click(); });
    if (els.fileInput) els.fileInput.addEventListener('change', () => {
      uploadFiles(els.fileInput.files);
      els.fileInput.value = '';
    });
    if (els.filesMkdir) els.filesMkdir.addEventListener('click', async () => {
      const name = window.prompt('Folder name');
      if (!name) return;
      try {
        await bridgeFetch('/files/mkdir', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ path: joinPath(state.files.path || '/root/Desktop', name) }),
        });
        loadFiles(state.files.path || '/root/Desktop');
      } catch (e) {
        toast('Could not create folder', 'err');
      }
    });

    // drag & drop upload
    let dragDepth = 0;
    const hasFiles = (e) => e.dataTransfer && Array.from(e.dataTransfer.types || []).includes('Files');
    window.addEventListener('dragenter', (e) => {
      if (!hasFiles(e)) return;
      e.preventDefault();
      dragDepth++;
      if (els.dropOverlay) els.dropOverlay.classList.remove('hidden');
    });
    window.addEventListener('dragover', (e) => { if (hasFiles(e)) e.preventDefault(); });
    window.addEventListener('dragleave', () => {
      dragDepth = Math.max(0, dragDepth - 1);
      if (!dragDepth && els.dropOverlay) els.dropOverlay.classList.add('hidden');
    });
    window.addEventListener('drop', (e) => {
      if (!hasFiles(e)) return;
      e.preventDefault();
      dragDepth = 0;
      if (els.dropOverlay) els.dropOverlay.classList.add('hidden');
      uploadFiles(e.dataTransfer.files);
    });

    // ----- settings -----
    if (els.qualityGroup) {
      els.qualityGroup.querySelectorAll('button').forEach((b) => {
        b.addEventListener('click', () => setQualityMode(b.dataset.quality));
      });
    }
    let savedQuality = 'auto';
    try { savedQuality = localStorage.getItem('vdesk.quality') || 'auto'; } catch (e) { /* ignore */ }
    state.qualityMode = QUALITY_PRESETS[savedQuality] ? savedQuality : 'auto';
    const preset = QUALITY_PRESETS[state.qualityMode];
    state.crf = preset.crf;
    state.maxrateMbps = preset.mbps;
    if (els.qualityGroup) {
      els.qualityGroup.querySelectorAll('button').forEach((b) => {
        b.classList.toggle('active', b.dataset.quality === state.qualityMode);
      });
    }

    let statsVisible = true;
    try { statsVisible = localStorage.getItem('vdesk.stats') !== '0'; } catch (e) { /* ignore */ }
    const applyStats = () => {
      els.stats.classList.toggle('hidden', !statsVisible);
      if (els.statsToggle) els.statsToggle.checked = statsVisible;
    };
    applyStats();
    if (els.statsToggle) {
      els.statsToggle.addEventListener('change', () => {
        statsVisible = els.statsToggle.checked;
        try { localStorage.setItem('vdesk.stats', statsVisible ? '1' : '0'); } catch (e) { /* ignore */ }
        applyStats();
      });
    }

    if (window.ResizeObserver) {
      const ro = new ResizeObserver(() => fit());
      ro.observe(els.stage);
    }
    window.addEventListener('resize', fit);

    // Adaptive quality: nudge CRF / max bitrate towards the measured link
    // (only in Auto mode; manual presets stay where the user put them).
    setInterval(() => {
      if (!state.ready || !state.wsOpen || state.paused) return;
      if (state.qualityMode !== 'auto') return;
      const q = state.decoder ? state.decoder.decodeQueueSize : 0;
      const rtt = state.rtt || 0;
      let crf = state.crf;
      let mbps = state.maxrateMbps;
      if (rtt > 150 || q > 4) {
        crf = Math.min(40, crf + 4);
        mbps = Math.max(1, mbps - 1);
      } else if (rtt > 0 && rtt < 60 && q === 0) {
        crf = Math.max(18, crf - 2);
        mbps = Math.min(6, mbps + 1);
      }
      if (crf !== state.crf || mbps !== state.maxrateMbps) {
        state.crf = crf;
        state.maxrateMbps = mbps;
        sendQuality();
      }
    }, 2000);

    setInterval(() => {
      const now = performance.now();
      state.statSamples.push({ t: now, frames: state.frameCount, bytes: state.byteCount });
      while (state.statSamples.length > 1 && now - state.statSamples[0].t > 2000) {
        state.statSamples.shift();
      }
      const first = state.statSamples[0];
      const dt = (now - first.t) / 1000;
      if (dt <= 0) return;
      const frames = state.frameCount - first.frames;
      const fps = frames / dt;
      const kbps = ((state.byteCount - first.bytes) * 8) / dt / 1000;
      els.statFps.textContent = frames > 0 ? (fps >= 10 ? String(Math.round(fps)) : fps.toFixed(1)) : '0';
      els.statKbps.textContent = String(Math.round(kbps));
      if (els.infoFrames) els.infoFrames.textContent = String(state.framesTotal);
    }, 500);
  }

  /* ---------------- init ---------------- */

  function init() {
    state.screenCtx = els.screen.getContext('2d', { alpha: false, desynchronized: true });
    state.cursorCtx = els.cursor.getContext('2d');
    fit();

    if (typeof WebSocket === 'undefined') {
      fatal('WebSocket is not available', 'This browser cannot open the desktop stream.');
      return;
    }
    if (typeof VideoDecoder === 'undefined' || typeof EncodedVideoChunk === 'undefined') {
      fatal(
        'WebCodecs is not available',
        'This browser cannot decode the H.264 desktop stream. Use a recent Chrome, Edge, Firefox or Safari.'
      );
      return;
    }

    bindUi();
    bindMouse();
    bindKeyboard();
    bindClipboard();
    setStatus('wait', 'Connecting…');
    if (state.offline) {
      setStatus('warn', 'Offline');
    } else {
      showVeil('Connecting to desktop…', 'Negotiating H.264 stream over WebSocket', false);
    }
    connect();
  }

  init();
})();
