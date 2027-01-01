/*
 * vdesk web client — VDS2 protocol over WebSocket + WebCodecs H.264 decoder.
 * No third-party libraries. Input via XTest on the agent side.
 * Strings go through t() (i18n.js) so the whole UI works in English and Arabic (RTL).
 */
(() => {
  'use strict';

  const i18n = window.VDSK_I18N || {
    t: (text, vars) => {
      if (!vars) return text;
      return text.replace(/\{(\w+)\}/g, (m, k) => (k in vars ? String(vars[k]) : m));
    },
    apply() {},
    setLang() {},
    lang: 'en',
    languages: [{ code: 'en', label: 'English' }],
  };
  const t = i18n.t;

  const VDS = {
    WELCOME: 0x01,
    CONFIG: 0x02,
    VIDEO: 0x03,
    PONG: 0x04,
    ERROR: 0x05,
    CURSOR: 0x06,
    PATCH: 0x07,
    STATS: 0x08,
    SESSION: 0x09,
    CLIPBOARD: 0x15,
    CLIP_HISTORY: 0x1B,
    HELLO: 0x10,
    INPUT: 0x11,
    KEYFRAME_REQ: 0x12,
    SET_QUALITY: 0x13,
    PING: 0x14,
    CLIPBOARD_SET: 0x16,
    CLIPBOARD_GET: 0x17,
    FLOW: 0x18,
    CLIP_PICK: 0x1C,
    CLIP_CLEAR: 0x1D,
    ACK: 0x1E,
    NACK: 0x1F,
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
  const PROTO_VERSION = 3;
  const VDS3_VERSION = 3;
  const ACK_INTERVAL_MS = 250;
  const CLIPBOARD_MAX_BYTES = 128 * 1024;
  const PING_INTERVAL_MS = 3000;
  const PING_TIMEOUT_MS = 10000;
  const FLOW_INTERVAL_MS = 500;
  const GRAPH_POINTS = 60;
  const UPLOAD_CHUNK_FALLBACK = 1024 * 1024;
  const UPLOAD_PARALLEL = 3;

  const $ = (id) => document.getElementById(id);
  const els = {
    stage: $('stage'),
    viewport: $('viewport'),
    screen: $('screen'),
    cursor: $('cursor'),
    bar: $('bar'),
    statusDot: $('statusDot'),
    statusText: $('statusText'),
    qualityPill: $('qualityPill'),
    qualityRtt: $('qualityRtt'),
    stats: $('stats'),
    statFps: $('statFps'),
    statKbps: $('statKbps'),
    statRtt: $('statRtt'),
    statRes: $('statRes'),
    btnPalette: $('btnPalette'),
    btnLogout: $('btnLogout'),
    dock: $('dock'),
    dockFull: $('dockFull'),
    dockButtons: Array.from(document.querySelectorAll('.dock-btn[data-panel]')),
    panel: $('panel'),
    panelClose: $('panelClose'),
    tabs: Array.from(document.querySelectorAll('.seg-btn[data-tab]')),
    tabPanels: {
      apps: $('tab-apps'),
      clipboard: $('tab-clipboard'),
      files: $('tab-files'),
      settings: $('tab-settings'),
    },
    appsSearch: $('appsSearch'),
    appsGrid: $('appsGrid'),
    appsRefresh: $('appsRefresh'),
    langGroup: $('langGroup'),
    sysGrid: $('sysGrid'),
    btnSetup: $('btnSetup'),
    backupList: $('backupList'),
    btnBackup: $('btnBackup'),
    wizard: $('wizard'),
    wizardStepLabel: $('wizardStepLabel'),
    wizardClose: $('wizardClose'),
    wizError: $('wizError'),
    wizTz: $('wizTz'),
    wizKb: $('wizKb'),
    wizHost: $('wizHost'),
    wizCur: $('wizCur'),
    wizNew: $('wizNew'),
    wizNew2: $('wizNew2'),
    wizSummary: $('wizSummary'),
    wizSkip: $('wizSkip'),
    wizBack: $('wizBack'),
    wizNext: $('wizNext'),
    wizardSteps: Array.from(document.querySelectorAll('.wizard-step')),
    clipHistory: $('clipHistory'),
    clipClear: $('clipClear'),
    clipText: $('clipText'),
    clipSend: $('clipSend'),
    clipStatus: $('clipStatus'),
    filesUp: $('filesUp'),
    filesCrumbs: $('filesCrumbs'),
    filesRefresh: $('filesRefresh'),
    filesUpload: $('filesUpload'),
    filesUploadDir: $('filesUploadDir'),
    filesMkdir: $('filesMkdir'),
    filesSearch: $('filesSearch'),
    filesSort: $('filesSort'),
    filesBulk: $('filesBulk'),
    filesBulkCount: $('filesBulkCount'),
    filesBulkDelete: $('filesBulkDelete'),
    filesBulkClear: $('filesBulkClear'),
    uploads: $('uploads'),
    filesList: $('filesList'),
    fileInput: $('fileInput'),
    dirInput: $('dirInput'),
    uploadStatus: $('uploadStatus'),
    qualityGroup: $('qualityGroup'),
    statsToggle: $('statsToggle'),
    graph: $('graph'),
    dashQuality: $('dashQuality'),
    dashRtt: $('dashRtt'),
    dashSrvFps: $('dashSrvFps'),
    dashEnc: $('dashEnc'),
    dashQueue: $('dashQueue'),
    dashTarget: $('dashTarget'),
    dashAck: $('dashAck'),
    dashTransport: $('dashTransport'),
    btnReconnect: $('btnReconnect'),
    infoRes: $('infoRes'),
    infoCodec: $('infoCodec'),
    infoAgent: $('infoAgent'),
    infoSession: $('infoSession'),
    palette: $('palette'),
    paletteInput: $('paletteInput'),
    paletteList: $('paletteList'),
    sessionInfo: $('sessionInfo'),
    dropOverlay: $('dropOverlay'),
    toasts: $('toasts'),
    veil: $('veil'),
    veilSpinner: $('veilSpinner'),
    veilTitle: $('veilTitle'),
    veilText: $('veilText'),
    veilBtn: $('veilBtn'),
  };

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
    proto: 1,
    caps: [],
    v3: false,
    v3Session: null,
    lastStreamSeq: 0,
    resume: null,          // {session, seq} kept across a disconnect (VDS3)
    resumed: false,
    needKeyAfterConfig: false,
    ackTimer: 0,
    lastNackAt: 0,
    helloDone: false,
    helloFallback: 0,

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
    targetFps: 30,
    cc: { minRtt: 0, samples: [], mbps: 6, fps: 30, lastAdjust: 0, lastFpsChange: 0, goodStreak: 0, badStreak: 0 },
    suppressKeyUp: new Set(),

    /* clipboard: direct sync + history (agent-side ring buffer) */
    clipboard: {
      remote: '',        // last text known to be in the remote clipboard
      pendingLocal: '',  // remote text waiting for a user gesture to be written
      pendingAt: 0,
      paste: null,       // Ctrl+V in flight: { keysym, timer }
      history: [],       // [{i, src, ts, len, preview}]
      lastSyncAt: 0,
    },

    /* connection telemetry */
    flowLevel: 0,
    flowTimer: 0,
    serverStats: null,
    telemetry: { rtt: [], kbps: [] },
    lastSampleAt: 0,

    files: {
      path: '',
      parent: null,
      entries: [],
      selected: new Set(),
      filter: '',
      sort: 'name',
      sortDir: 1,
      loading: false,
    },
    uploads: [],

    palette: { open: false, index: 0, items: [] },

    apps: { loaded: false, loading: false, list: [], filter: '' },
    system: null,
    backups: { items: [], running: false, timer: 0, last: null },
    wizard: { open: false, step: 0, status: null },
  };

  function logWarn(...args) {
    // Keep console quiet in production but useful for debugging.
    if (window.localStorage && localStorage.getItem('vdesk.debug') === '1') console.warn('[vdesk]', ...args);
  }

  function setStatus(kind, text) {
    const k = kind || (state.wsOpen && state.ready ? 'ok' : state.wsOpen ? 'wait' : 'warn');
    els.statusDot.className = 'dot ' + k;
    const fallback = state.wsOpen && state.ready ? 'Connected' : state.wsOpen ? 'Negotiating…' : 'Connecting…';
    els.statusText.textContent = t(text || fallback);
    updateQualityPill();
  }

  function showVeil(title, text, withButton, buttonLabel) {
    state.veil = { title: title || '', text: text || '', withButton: !!withButton, buttonLabel: buttonLabel || 'Reload' };
    els.veil.classList.remove('hidden');
    els.veilTitle.textContent = t(title || '');
    els.veilText.textContent = t(text || '');
    els.veilSpinner.style.display = withButton ? 'none' : '';
    els.veilBtn.classList.toggle('hidden', !withButton);
    if (withButton) els.veilBtn.textContent = t(buttonLabel || 'Reload');
  }

  function hideVeil() {
    els.veil.classList.add('hidden');
  }

  function fatal(title, text) {
    if (state.fatal) return;
    state.fatal = true;
    state.manualClose = true;
    state.resume = null;
    teardownDecoder();
    stopPing();
    try {
      if (state.ws) state.ws.close();
    } catch (e) { /* ignore */ }
    setStatus('err', 'Unavailable');
    showVeil(title || 'Desktop unavailable', text || '', true, 'Reload');
  }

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

  const textEncoder = new TextEncoder();
  const textDecoder = new TextDecoder();

  function vdsChannel(type) {
    switch (type) {
      case VDS.VIDEO:
      case VDS.PATCH:
        return 1;
      case VDS.INPUT:
        return 2;
      case VDS.CLIPBOARD:
      case VDS.CLIPBOARD_SET:
      case VDS.CLIPBOARD_GET:
      case VDS.CLIP_HISTORY:
      case VDS.CLIP_PICK:
      case VDS.CLIP_CLEAR:
        return 3;
      default:
        return 0;
    }
  }

  function sendVdsFrame(type, flags, seq, payload, v3) {
    const ws = state.ws;
    if (!ws || ws.readyState !== 1) return false;
    // Never let input queue up behind video on a congested link: dropping a
    // mouse move is far better than adding hundreds of ms of input latency.
    if (type === VDS.INPUT && ws.bufferedAmount > 512 * 1024) return false;
    const plen = payload ? payload.byteLength : 0;
    const hsz = v3 ? 16 : 12;
    const buf = new ArrayBuffer(hsz + plen);
    const dv = new DataView(buf);
    if (v3) {
      // VDS3: [u8 ver][u8 type][u8 flags][u8 channel][u32 seq][u32 ts_ms][u32 len]
      dv.setUint8(0, VDS3_VERSION);
      dv.setUint8(1, type);
      dv.setUint8(2, flags || 0);
      dv.setUint8(3, vdsChannel(type));
      dv.setUint32(4, seq || 0);
      dv.setUint32(8, Math.round(performance.now()) >>> 0);
      dv.setUint32(12, plen);
    } else {
      dv.setUint8(0, type);
      dv.setUint8(1, flags || 0);
      dv.setUint16(2, 0);
      dv.setUint32(4, plen);
      dv.setUint32(8, seq || 0);
    }
    if (plen) new Uint8Array(buf, hsz).set(payload);
    try {
      ws.send(buf);
      return true;
    } catch (e) {
      return false;
    }
  }

  function sendVds(type, flags, seq, payload) {
    return sendVdsFrame(type, flags, seq, payload, state.v3);
  }

  function sendHello(proto, resume) {
    const payload = {
      proto: proto,
      name: 'vdesk-web',
      w: window.innerWidth,
      h: window.innerHeight,
      dpr: window.devicePixelRatio || 1,
      caps: ['avc1', 'clipboard-history', 'flow-control', 'stats'],
    };
    if (proto >= 3) {
      payload.caps.push('vds3', 'ack', 'resume', 'keyframe-cache');
      if (resume && resume.session) payload.resume = { session: resume.session, seq: resume.seq || 0 };
    }
    // HELLO always uses the legacy frame: the agent switches the connection to
    // VDS3 right after reading it.
    sendVdsFrame(VDS.HELLO, 0, 0, textEncoder.encode(JSON.stringify(payload)), false);
    if (proto >= 3) {
      state.v3 = true;
      state.helloDone = true;
    }
  }

  /* VDS3 stream tracking: acknowledge the highest VIDEO/PATCH seq we received
   * and NACK the first missing one (the agent replays it or resyncs from its
   * cached IDR). */
  function sendAck() {
    if (!state.v3 || !state.wsOpen || !state.ready || !state.lastStreamSeq) return;
    const b = new Uint8Array(4);
    new DataView(b.buffer).setUint32(0, state.lastStreamSeq);
    sendVds(VDS.ACK, 0, 0, b);
  }

  function startAck() {
    stopAck();
    sendAck();
    state.ackTimer = window.setInterval(sendAck, ACK_INTERVAL_MS);
  }

  function stopAck() {
    if (state.ackTimer) {
      clearInterval(state.ackTimer);
      state.ackTimer = 0;
    }
  }

  function sendNack(seq) {
    const now = performance.now();
    if (now - state.lastNackAt < 300) return;
    state.lastNackAt = now;
    const b = new Uint8Array(4);
    new DataView(b.buffer).setUint32(0, seq >>> 0);
    sendVds(VDS.NACK, 0, 0, b);
  }

  function trackStreamSeq(seq, isKey) {
    if (!state.v3 || !state.ready || !seq) return;
    if (isKey || !state.lastStreamSeq) {
      // A keyframe is a clean restart: it becomes the new resume baseline.
      state.lastStreamSeq = seq;
      return;
    }
    if (seq > state.lastStreamSeq + 1) sendNack(state.lastStreamSeq + 1);
    if (seq > state.lastStreamSeq) state.lastStreamSeq = seq;
  }

  /* Client-driven backpressure: tell the agent how deep our decoder queue is.
   * Sent twice a second (tiny frame) so the agent can hold the encoder while a
   * slow device catches up instead of piling frames onto the socket. */
  function sendFlow() {
    if (!state.wsOpen || !state.ready) return;
    const q = state.decoder ? state.decoder.decodeQueueSize : 0;
    const level = q >= 8 ? 2 : q >= 4 ? 1 : 0;
    state.flowLevel = level;
    sendVds(VDS.FLOW, 0, 0, new Uint8Array([level]));
  }

  function startFlow() {
    stopFlow();
    sendFlow();
    state.flowTimer = window.setInterval(sendFlow, FLOW_INTERVAL_MS);
  }

  function stopFlow() {
    if (state.flowTimer) {
      clearInterval(state.flowTimer);
      state.flowTimer = 0;
    }
    state.flowLevel = 0;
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
      state.v3 = false;
      state.v3Session = null;
      state.resumed = false;
      state.helloDone = false;
      clearTimeout(state.veilTimer);
      state.veilTimer = 0;
      // The agent sends WELCOME immediately; HELLO follows once we know the
      // highest protocol both sides speak (VDS3 framing depends on it).
      clearTimeout(state.helloFallback);
      state.helloFallback = window.setTimeout(() => {
        state.helloFallback = 0;
        if (state.ws === ws && state.wsOpen && !state.helloDone) {
          state.helloDone = true;
          sendHello(2, null);
        }
      }, 1500);
      startPing();
      startFlow();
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
    stopFlow();
    stopAck();
    clearTimeout(state.firstFrameTimer);
    state.firstFrameTimer = 0;
    clearTimeout(state.helloFallback);
    state.helloFallback = 0;
    const fatalClose = state.closeCode === 1008 || state.closeCode === 1003 || state.closeCode === 1009;
    // VDS3: keep the decoder alive across a short disconnect so the agent can
    // replay the frames we missed and the stream continues without a keyframe.
    const canResume = state.v3 && state.session && state.decoder && state.desc &&
      !state.manualClose && !state.fatal && !fatalClose;
    if (canResume) {
      state.resume = { session: state.session, seq: state.lastStreamSeq };
    } else {
      state.resume = null;
      teardownDecoder();
    }
    releaseAllInput(true);
    setStatus('warn', 'Disconnected');
    if (state.manualClose || state.fatal) return;
    if (fatalClose) {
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

  function handleMessage(buf) {
    const v3 = state.v3;
    const hsz = v3 ? 16 : 12;
    if (buf.byteLength < hsz) return;
    const dv = new DataView(buf);
    let type, flags, len, seq;
    if (v3) {
      if (dv.getUint8(0) !== VDS3_VERSION) return;
      type = dv.getUint8(1);
      flags = dv.getUint8(2);
      seq = dv.getUint32(4);
      len = dv.getUint32(12);
    } else {
      type = dv.getUint8(0);
      flags = dv.getUint8(1);
      len = dv.getUint32(4);
      seq = dv.getUint32(8);
    }
    if (hsz + len > buf.byteLength) return;
    const body = new Uint8Array(buf, hsz, len);

    switch (type) {
      case VDS.WELCOME:
        try {
          const w = JSON.parse(textDecoder.decode(body));
          state.session = w.session || '';
          state.agentVersion = w.version || '';
          state.proto = w.proto || 1;
          state.caps = Array.isArray(w.caps) ? w.caps : [];
          if (els.infoAgent) els.infoAgent.textContent = state.agentVersion || '–';
          if (els.infoSession) els.infoSession.textContent = state.session || '–';
          if (els.sessionInfo) els.sessionInfo.textContent = state.agentVersion ? 'agent ' + state.agentVersion : 'cloud desktop';
          if (els.dashTransport) els.dashTransport.textContent = 'WS · VDS' + state.proto;
          if (!state.resume || state.resume.session !== state.session) {
            state.lastStreamSeq = 0;
            state.resume = null;
          } else {
            state.lastStreamSeq = state.resume.seq || 0;
          }
          clearTimeout(state.helloFallback);
          state.helloFallback = 0;
          if (!state.helloDone) {
            state.helloDone = true;
            const helloProto = state.proto >= 3 ? 3 : Math.min(2, state.proto || 1);
            sendHello(helloProto, state.resume);
          }
        } catch (e) { /* ignore */ }
        break;
      case VDS.SESSION:
        try {
          const s = JSON.parse(textDecoder.decode(body));
          state.v3Session = s;
          if (s.resumed && state.decoder && state.desc) {
            state.resumed = true;
            state.awaitingKey = false;
            state.needKeyAfterConfig = false;
          } else {
            state.resumed = false;
            state.needKeyAfterConfig = s.resumed ? true : !s.idr;
          }
        } catch (e) { /* ignore */ }
        break;
      case VDS.CONFIG:
        handleConfig(body);
        break;
      case VDS.VIDEO:
        trackStreamSeq(seq, (flags & FLAG_KEY) !== 0);
        if (state.ready && !state.paused) {
          state.byteCount += len;
          decodeVideo(flags, seq, body);
        }
        break;
      case VDS.PATCH:
        trackStreamSeq(seq, false);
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
      case VDS.STATS:
        handleStats(body);
        break;
      case VDS.CLIP_HISTORY:
        handleClipHistory(body);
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
    const same = !!state.desc && state.desc.byteLength === desc.byteLength &&
      state.desc.every((b, i) => b === desc[i]);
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
    if (state.resumed && state.decoder && same) {
      // VDS3 seamless resume: the decoder kept its reference frames and the
      // agent replayed what we missed — keep decoding without a keyframe.
      state.resume = null;
      fit();
      els.statRes.textContent = w + '×' + h;
      if (els.infoRes) els.infoRes.textContent = w + '×' + h;
      if (els.infoCodec) els.infoCodec.textContent = state.codec;
      sendQuality();
      startFlow();
      startAck();
      setStatus('ok', 'Connected');
      return;
    }
    state.resumed = false;
    state.resume = null;
    state.hwAccel = 'prefer-hardware';
    configureDecoder();
    if (state.fatal) return;
    fit();
    const sess = state.v3Session;
    if (!(sess && !state.needKeyAfterConfig && (sess.idr || sess.resumed))) {
      // Fresh VDS3 clients get the cached IDR + GOP from the agent right away;
      // legacy agents and cache misses still need to ask for a keyframe.
      sendKeyframeReq();
    }
    state.needKeyAfterConfig = false;
    armFirstFrameWatchdog();
    els.statRes.textContent = w + '×' + h;
    if (els.infoRes) els.infoRes.textContent = w + '×' + h;
    if (els.infoCodec) els.infoCodec.textContent = state.codec;
    sendQuality();
    startFlow();
    startAck();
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
      updateQualityPill();
    }
  }

  function handleStats(body) {
    try {
      const s = JSON.parse(textDecoder.decode(body));
      state.serverStats = s;
      if (els.dashSrvFps) els.dashSrvFps.textContent = (s.fps != null ? Math.round(s.fps) : '–') + ' fps';
      if (els.dashEnc) els.dashEnc.textContent = (s.enc != null ? Number(s.enc).toFixed(1) : '–') + ' ms';
      if (els.dashQueue) els.dashQueue.textContent = (s.q != null ? s.q : '–') + ' KB';
      if (els.dashAck) els.dashAck.textContent = s.ack != null ? s.ack + ' fr' : '–';
    } catch (e) { /* ignore */ }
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

  /* ---------------- connection telemetry ---------------- */

  function qualityInfo() {
    if (!state.wsOpen) return { label: state.offline ? 'Offline' : 'Disconnected', cls: 'poor', rtt: null };
    if (!state.ready) return { label: 'Negotiating', cls: 'fair', rtt: null };
    const rtt = state.rtt || 0;
    if (!rtt) return { label: 'Measuring', cls: 'good', rtt: null };
    if (rtt < 45) return { label: 'Excellent', cls: 'excellent', rtt };
    if (rtt < 110) return { label: 'Good', cls: 'good', rtt };
    if (rtt < 220) return { label: 'Fair', cls: 'fair', rtt };
    return { label: 'Poor', cls: 'poor', rtt };
  }

  function updateQualityPill() {
    if (!els.qualityPill) return;
    const q = qualityInfo();
    els.qualityPill.classList.remove('g-excellent', 'g-good', 'g-fair', 'g-poor');
    els.qualityPill.classList.add('g-' + q.cls);
    if (els.qualityRtt) els.qualityRtt.textContent = q.rtt ? Math.round(q.rtt) + ' ms' : '– ms';
    if (els.dashQuality) {
      els.dashQuality.textContent = t(q.label);
      els.dashQuality.style.color =
        q.cls === 'excellent' ? 'var(--ok)' : q.cls === 'good' ? 'var(--accent-3)' : q.cls === 'fair' ? 'var(--warn)' : 'var(--danger)';
    }
    if (els.dashRtt) els.dashRtt.textContent = q.rtt ? Math.round(q.rtt) + ' ms' : '–';
  }

  function pushTelemetry() {
    const tel = state.telemetry;
    tel.rtt.push(state.wsOpen && state.ready ? state.rtt || 0 : 0);
    tel.kbps.push(state.kbps || 0);
    while (tel.rtt.length > GRAPH_POINTS) tel.rtt.shift();
    while (tel.kbps.length > GRAPH_POINTS) tel.kbps.shift();
    if (state.panelTab === 'settings') drawGraph();
  }

  function drawGraph() {
    const canvas = els.graph;
    if (!canvas || !canvas.clientWidth) return;
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    const cw = canvas.clientWidth;
    const ch = canvas.clientHeight || 128;
    if (canvas.width !== Math.round(cw * dpr) || canvas.height !== Math.round(ch * dpr)) {
      canvas.width = Math.round(cw * dpr);
      canvas.height = Math.round(ch * dpr);
    }
    const ctx = canvas.getContext('2d');
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, cw, ch);
    const w = cw, h = ch;
    const top = 6, bottom = h - 8;
    ctx.strokeStyle = 'rgba(148,163,210,.10)';
    ctx.lineWidth = 1;
    for (let i = 0; i <= 3; i++) {
      const y = Math.round(top + ((bottom - top) * i) / 3) + 0.5;
      ctx.beginPath();
      ctx.moveTo(0, y);
      ctx.lineTo(w, y);
      ctx.stroke();
    }
    const tel = state.telemetry;
    const maxRtt = Math.max(60, ...tel.rtt);
    const maxKbps = Math.max(800, ...tel.kbps);
    const plot = (arr, max, rgb) => {
      if (arr.length < 2) return;
      const step = w / (GRAPH_POINTS - 1);
      const off = GRAPH_POINTS - arr.length;
      ctx.beginPath();
      for (let i = 0; i < arr.length; i++) {
        const x = (off + i) * step;
        const v = Math.min(arr[i], max) / max;
        const y = bottom - v * (bottom - top);
        if (i === 0) ctx.moveTo(x, y);
        else ctx.lineTo(x, y);
      }
      ctx.lineJoin = 'round';
      ctx.lineCap = 'round';
      ctx.strokeStyle = 'rgba(' + rgb + ',.9)';
      ctx.lineWidth = 1.7;
      ctx.stroke();
      ctx.lineTo((off + arr.length - 1) * step, bottom);
      ctx.lineTo(off * step, bottom);
      ctx.closePath();
      const g = ctx.createLinearGradient(0, top, 0, bottom);
      g.addColorStop(0, 'rgba(' + rgb + ',.20)');
      g.addColorStop(1, 'rgba(' + rgb + ',0)');
      ctx.fillStyle = g;
      ctx.fill();
    };
    plot(tel.rtt, maxRtt, '125, 207, 255');
    plot(tel.kbps, maxKbps, '187, 154, 247');
    ctx.fillStyle = 'rgba(148,163,210,.55)';
    ctx.font = '9px ui-monospace, monospace';
    ctx.fillText('rtt ' + Math.round(maxRtt) + 'ms', 4, 12);
    ctx.fillText('net ' + Math.round(maxKbps) + 'kbps', w - 78, 12);
  }

  /* ---------------- files (bridge v2: chunked uploads, rename, bulk) ---------------- */

  async function bridgeFetch(path, options) {
    const res = await fetch(BRIDGE_URL + path, Object.assign({ cache: 'no-store' }, options || {}));
    if (!res.ok) {
      let detail = 'HTTP ' + res.status;
      try {
        const j = await res.json();
        if (j && j.error) detail = j.error;
      } catch (e) { /* ignore */ }
      throw new Error(detail);
    }
    return res.json();
  }

  function fmtSize(n) {
    n = Number(n) || 0;
    if (n < 1024) return n + ' B';
    if (n < 1048576) return (n / 1024).toFixed(1) + ' KB';
    if (n < 1073741824) return (n / 1048576).toFixed(1) + ' MB';
    return (n / 1073741824).toFixed(2) + ' GB';
  }

  function fmtDate(ts) {
    if (!ts) return '';
    const d = new Date(ts * 1000);
    const now = new Date();
    const sameYear = d.getFullYear() === now.getFullYear();
    const pad = (x) => String(x).padStart(2, '0');
    return (sameYear ? '' : d.getFullYear() + '-') + pad(d.getMonth() + 1) + '-' + pad(d.getDate()) + ' ' + pad(d.getHours()) + ':' + pad(d.getMinutes());
  }

  function joinPath(base, name) {
    if (!base) return name;
    return base.replace(/\/+$/, '') + '/' + name;
  }

  function basename(p) {
    const s = String(p || '').replace(/\/+$/, '');
    const i = s.lastIndexOf('/');
    return i >= 0 ? s.slice(i + 1) : s;
  }

  async function loadFiles(path) {
    if (!els.filesList) return;
    state.files.loading = true;
    try {
      const q = path ? '?path=' + encodeURIComponent(path) : '';
      const data = await bridgeFetch('/files' + q);
      state.files.path = data.path;
      state.files.parent = data.parent;
      state.files.entries = data.entries || [];
      state.files.selected.clear();
      renderCrumbs();
      renderFiles();
      updateBulkBar();
      try { localStorage.setItem('vdesk.files.path', data.path); } catch (e) { /* ignore */ }
    } catch (e) {
      if (els.filesList) {
        els.filesList.textContent = '';
        const empty = document.createElement('div');
        empty.className = 'files-empty';
        empty.textContent = t('Cannot read {path} — {err}', { path: path || t('folder'), err: e.message || t('unavailable') });
        els.filesList.appendChild(empty);
      }
    } finally {
      state.files.loading = false;
    }
  }

  function renderCrumbs() {
    const box = els.filesCrumbs;
    if (!box) return;
    box.textContent = '';
    const path = state.files.path || '/';
    const root = document.createElement('button');
    root.type = 'button';
    root.className = 'crumb';
    root.textContent = '/';
    root.title = '/';
    root.addEventListener('click', () => loadFiles('/'));
    box.appendChild(root);
    let acc = '';
    for (const part of path.split('/').filter(Boolean)) {
      acc += '/' + part;
      const target = acc;
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'crumb';
      btn.textContent = part;
      btn.title = target;
      btn.addEventListener('click', () => loadFiles(target));
      box.appendChild(btn);
    }
    box.scrollLeft = box.scrollWidth;
  }

  function visibleEntries() {
    const q = (state.files.filter || '').trim().toLowerCase();
    let list = state.files.entries.slice();
    if (q) list = list.filter((e) => e.name.toLowerCase().includes(q));
    const sort = state.files.sort || 'name';
    list.sort((a, b) => {
      if (a.dir !== b.dir) return a.dir ? -1 : 1;
      if (sort === 'size') return (b.size || 0) - (a.size || 0) || a.name.localeCompare(b.name);
      if (sort === 'mtime') return (b.mtime || 0) - (a.mtime || 0) || a.name.localeCompare(b.name);
      return a.name.localeCompare(b.name, undefined, { numeric: true, sensitivity: 'base' });
    });
    return list;
  }

  function renderFiles() {
    const list = els.filesList;
    if (!list) return;
    list.textContent = '';
    const entries = visibleEntries();
    if (!entries.length) {
      const empty = document.createElement('div');
      empty.className = 'files-empty';
      empty.textContent = state.files.filter ? t('Nothing matches "{q}"', { q: state.files.filter }) : t('This folder is empty');
      list.appendChild(empty);
      return;
    }
    for (const entry of entries) {
      const full = joinPath(state.files.path, entry.name);
      const row = document.createElement('div');
      row.className = 'file-row' + (entry.dir ? ' dir' : '') + (state.files.selected.has(full) ? ' selected' : '');
      row.dataset.path = full;

      const check = document.createElement('input');
      check.type = 'checkbox';
      check.className = 'file-check';
      check.checked = state.files.selected.has(full);
      check.title = 'Select';
      check.addEventListener('change', () => {
        if (check.checked) state.files.selected.add(full);
        else state.files.selected.delete(full);
        row.classList.toggle('selected', check.checked);
        updateBulkBar();
      });
      row.appendChild(check);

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
        if (entry.dir) loadFiles(full);
        else downloadFile(full);
      });
      row.appendChild(name);

      const meta = document.createElement('span');
      meta.className = 'file-meta';
      meta.textContent = entry.dir ? fmtDate(entry.mtime) : fmtSize(entry.size) + ' · ' + fmtDate(entry.mtime);
      row.appendChild(meta);

      const actions = document.createElement('span');
      actions.className = 'file-actions';
      if (!entry.dir) {
        const dl = document.createElement('button');
        dl.type = 'button';
        dl.title = 'Download';
        dl.textContent = '↓';
        dl.addEventListener('click', () => downloadFile(full));
        actions.appendChild(dl);
      }
      const ren = document.createElement('button');
      ren.type = 'button';
      ren.title = 'Rename';
      ren.textContent = '✎';
      ren.addEventListener('click', () => renameEntry(entry, full));
      actions.appendChild(ren);
      const del = document.createElement('button');
      del.type = 'button';
      del.title = 'Delete';
      del.textContent = '✕';
      del.addEventListener('click', () => deletePaths([full], entry.name));
      actions.appendChild(del);
      row.appendChild(actions);

      list.appendChild(row);
    }
  }

  function updateBulkBar() {
    if (!els.filesBulk) return;
    const n = state.files.selected.size;
    els.filesBulk.classList.toggle('hidden', n === 0);
    if (els.filesBulkCount) els.filesBulkCount.textContent = t('{n} selected', { n: n });
  }

  async function deletePaths(paths, label) {
    if (!paths.length) return;
    const msg = paths.length === 1
      ? t('Delete "{name}" from the desktop?', { name: label || basename(paths[0]) })
      : t('Delete {n} items from the desktop?', { n: paths.length });
    if (!window.confirm(msg)) return;
    try {
      await bridgeFetch('/files/delete', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ paths: paths }),
      });
      toast(paths.length === 1 ? t('Deleted 1 item') : t('Deleted {n} items', { n: paths.length }), 'ok');
      loadFiles(state.files.path);
    } catch (e) {
      toast(t('Delete failed: {err}', { err: e.message || 'error' }), 'err');
    }
  }

  async function renameEntry(entry, full) {
    const name = window.prompt(t('New name'), entry.name);
    if (!name || name === entry.name) return;
    try {
      await bridgeFetch('/files/rename', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ path: full, name: name }),
      });
      toast(t('Renamed to {name}', { name: name }), 'ok');
      loadFiles(state.files.path);
    } catch (e) {
      toast(t('Rename failed: {err}', { err: e.message || 'error' }), 'err');
    }
  }

  async function createFolder() {
    const name = window.prompt(t('Folder name'));
    if (!name) return;
    try {
      await bridgeFetch('/files/mkdir', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ path: joinPath(state.files.path || '', name) }),
      });
      toast(t('Folder created'), 'ok');
      loadFiles(state.files.path);
    } catch (e) {
      toast(t('Could not create folder'), 'err');
    }
  }

  function downloadFile(path) {
    const a = document.createElement('a');
    a.href = BRIDGE_URL + '/files/download?path=' + encodeURIComponent(path);
    a.download = '';
    document.body.appendChild(a);
    a.click();
    a.remove();
    toast(t('Downloading {name}', { name: basename(path) }), 'ok');
  }

  /* ---------------- chunked uploads ---------------- */

  function uploadFiles(fileList, baseDir) {
    const files = Array.from(fileList || []);
    if (!files.length) return;
    const dir = baseDir || state.files.path || '';
    for (const file of files) {
      const task = {
        uid: 'u' + Math.random().toString(36).slice(2, 9),
        file: file,
        name: file.name,
        rel: file.webkitRelativePath || '',
        dir: dir,
        size: file.size,
        sent: 0,
        status: 'queued',
        error: '',
        speed: 0,
        startedAt: 0,
        uploadId: '',
        chunkSize: UPLOAD_CHUNK_FALLBACK,
        cancelled: false,
      };
      state.uploads.push(task);
      runUpload(task);
    }
    renderUploads();
  }

  async function runUpload(task) {
    const api = BRIDGE_URL;
    try {
      task.status = 'uploading';
      task.startedAt = performance.now();
      renderUploads();

      let targetDir = task.dir;
      if (task.rel) {
        const relDir = task.rel.split('/').slice(0, -1).join('/');
        if (relDir) {
          targetDir = joinPath(task.dir, relDir);
          await bridgeFetch('/files/mkdir', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ path: targetDir }),
          });
        }
      }

      const init = await bridgeFetch('/files/upload/init', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ dir: targetDir, name: task.name, size: task.size }),
      });
      task.uploadId = init.id;
      task.chunkSize = init.chunk_size || UPLOAD_CHUNK_FALLBACK;

      const total = Math.max(1, Math.ceil(task.size / task.chunkSize));
      let next = 0;
      let failure = null;
      const worker = async () => {
        while (!task.cancelled && !failure) {
          const idx = next++;
          if (idx >= total) return;
          const start = idx * task.chunkSize;
          const end = Math.min(task.size, start + task.chunkSize);
          const body = task.file.slice(start, end);
          let ok = false;
          let lastErr = null;
          for (let attempt = 0; attempt < 4 && !task.cancelled; attempt++) {
            try {
              const res = await fetch(api + '/files/upload/chunk?id=' + encodeURIComponent(task.uploadId) + '&offset=' + start, {
                method: 'PUT',
                body: body,
                cache: 'no-store',
              });
              if (res.ok) {
                ok = true;
                break;
              }
              lastErr = new Error('HTTP ' + res.status);
              if (res.status === 404 || res.status === 400) break;
            } catch (err) {
              lastErr = err;
            }
            await new Promise((r) => setTimeout(r, 250 * (attempt + 1)));
          }
          if (!ok) {
            failure = lastErr || new Error('chunk failed');
            return;
          }
          task.sent += end - start;
          const elapsed = Math.max(0.001, (performance.now() - task.startedAt) / 1000);
          task.speed = task.sent / elapsed;
          scheduleUploadsRender();
        }
      };
      const workers = [];
      for (let i = 0; i < Math.min(UPLOAD_PARALLEL, total); i++) workers.push(worker());
      await Promise.all(workers);
      if (failure) throw failure;

      if (task.cancelled) {
        try {
          await bridgeFetch('/files/upload/abort', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ id: task.uploadId }),
          });
        } catch (e) { /* ignore */ }
        task.status = 'cancelled';
        return;
      }

      const fin = await bridgeFetch('/files/upload/finish', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ id: task.uploadId }),
      });
      task.status = 'done';
      task.sent = task.size;
      task.remotePath = fin.path;
      task.uploadId = '';
      toast(t('Uploaded {name}', { name: task.name }), 'ok');
      if (state.files.path === task.dir) loadFiles(state.files.path);
      setTimeout(() => {
        state.uploads = state.uploads.filter((u) => u !== task);
        renderUploads();
      }, 5000);
    } catch (e) {
      task.status = 'error';
      task.error = e && e.message ? e.message : 'upload failed';
      if (task.uploadId) {
        try {
          await bridgeFetch('/files/upload/abort', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ id: task.uploadId }),
          });
        } catch (err) { /* ignore */ }
        task.uploadId = '';
      }
      toast(t('Upload failed: {name} — {err}', { name: task.name, err: task.error }), 'err');
    } finally {
      renderUploads();
    }
  }

  function cancelUpload(task) {
    task.cancelled = true;
    if (task.uploadId) {
      bridgeFetch('/files/upload/abort', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ id: task.uploadId }),
      }).catch(() => {});
    }
    task.status = 'cancelled';
    renderUploads();
  }

  function scheduleUploadsRender() {
    if (state.uploadsRaf) return;
    state.uploadsRaf = requestAnimationFrame(() => {
      state.uploadsRaf = 0;
      renderUploads();
    });
  }

  function renderUploads() {
    const box = els.uploads;
    if (!box) return;
    box.textContent = '';
    const list = state.uploads.slice(-6);
    for (const task of list) {
      const card = document.createElement('div');
      card.className = 'upload-card' + (task.status === 'done' ? ' done' : task.status === 'error' ? ' error' : '');

      const top = document.createElement('div');
      top.className = 'upload-top';
      const name = document.createElement('span');
      name.className = 'upload-name';
      name.textContent = (task.rel ? task.rel : task.name);
      name.title = name.textContent;
      top.appendChild(name);
      const pct = document.createElement('span');
      pct.className = 'upload-pct';
      const ratio = task.size > 0 ? Math.min(1, task.sent / task.size) : (task.status === 'done' ? 1 : 0);
      pct.textContent = task.status === 'done' ? t('saved') : task.status === 'error' ? t('failed') : task.status === 'cancelled' ? t('cancelled') : Math.round(ratio * 100) + '%';
      top.appendChild(pct);
      if (task.status === 'uploading' || task.status === 'queued') {
        const cancel = document.createElement('button');
        cancel.type = 'button';
        cancel.className = 'upload-cancel';
        cancel.textContent = '✕';
        cancel.title = 'Cancel';
        cancel.addEventListener('click', () => cancelUpload(task));
        top.appendChild(cancel);
      }
      card.appendChild(top);

      const bar = document.createElement('div');
      bar.className = 'upload-bar';
      const fill = document.createElement('i');
      fill.style.width = Math.round(ratio * 100) + '%';
      bar.appendChild(fill);
      card.appendChild(bar);

      const meta = document.createElement('div');
      meta.className = 'upload-meta';
      const left = document.createElement('span');
      left.textContent = fmtSize(task.sent) + ' / ' + fmtSize(task.size);
      meta.appendChild(left);
      const right = document.createElement('span');
      if (task.status === 'uploading' && task.speed > 0) {
        const remain = Math.max(0, task.size - task.sent);
        const eta = Math.max(1, Math.round(remain / task.speed));
        right.textContent = fmtSize(task.speed) + '/s · ' + (eta > 60 ? Math.floor(eta / 60) + 'm ' + (eta % 60) + 's' : eta + 's');
      } else if (task.status === 'error') {
        right.textContent = task.error;
      } else if (task.status === 'done') {
        right.textContent = t('saved');
      }
      meta.appendChild(right);
      card.appendChild(meta);

      box.appendChild(card);
    }
  }

  /* ---------------- direct clipboard (Ctrl+C / Ctrl+V) + history ----------------
   * Text travels over the VDS WebSocket:
   *   Ctrl+C in the desktop -> agent reads X11 CLIPBOARD -> we write it locally
   *   Ctrl+V here -> we read the local clipboard -> agent owns CLIPBOARD/PRIMARY
   * The agent also keeps a ring of the last copies (previews only) so the
   * Clipboard panel can offer them back with one click. */

  function encodeClipboard(text) {
    const full = textEncoder.encode(text);
    if (full.byteLength <= CLIPBOARD_MAX_BYTES) return full;
    const buf = new Uint8Array(CLIPBOARD_MAX_BYTES);
    const res = textEncoder.encodeInto(text, buf);
    toast(t('Clipboard text is large — pasted the first 128 KB'), 'warn');
    return buf.subarray(0, res.written);
  }

  function sendClipboardSet(text) {
    if (!text) return false;
    state.clipboard.remote = text;
    state.clipboard.lastSyncAt = performance.now();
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
    // when the same owner re-asserts the selection), so mirror it every time.
    clip.remote = text;
    clip.lastSyncAt = performance.now();
    writeLocalClipboard(text);
    setClipStatus(t('Synced from desktop · {n} chars', { n: text.length }));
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
        toast(t('Clipboard is not available in this browser'), 'warn');
        finishPaste('', paste.keysym);
        return;
      }
      navigator.clipboard.readText().then(
        (text) => finishPaste(text || '', paste.keysym),
        () => {
          toast(t('Browser blocked clipboard access — allow it for this site, then paste again'), 'warn');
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

  /* ---------------- clipboard history (agent ring buffer) ---------------- */

  function handleClipHistory(body) {
    try {
      const data = JSON.parse(textDecoder.decode(body));
      state.clipboard.history = Array.isArray(data.items) ? data.items : [];
      renderClipHistory();
    } catch (e) { /* ignore */ }
  }

  function fmtAgo(ts) {
    if (!ts) return '';
    const s = Math.max(0, Math.round((Date.now() - ts) / 1000));
    if (s < 5) return t('just now');
    if (s < 60) return t('{n}s ago', { n: s });
    if (s < 3600) return t('{n}m ago', { n: Math.floor(s / 60) });
    if (s < 86400) return t('{n}h ago', { n: Math.floor(s / 3600) });
    return t('{n}d ago', { n: Math.floor(s / 86400) });
  }

  function setClipStatus(text) {
    if (els.clipStatus) els.clipStatus.textContent = text || '';
  }

  function renderClipHistory() {
    const box = els.clipHistory;
    if (!box) return;
    const items = state.clipboard.history || [];
    box.textContent = '';
    if (!items.length) {
      const empty = document.createElement('div');
      empty.className = 'clip-empty';
      empty.textContent = t('Copies from the desktop and from this browser will show up here.');
      box.appendChild(empty);
      return;
    }
    for (const item of items) {
      const card = document.createElement('div');
      card.className = 'clip-card';

      const preview = document.createElement('div');
      preview.className = 'clip-preview';
      preview.textContent = item.preview || '';
      card.appendChild(preview);

      const meta = document.createElement('div');
      meta.className = 'clip-meta';
      const src = document.createElement('span');
      src.className = 'clip-src ' + (item.src ? 'browser' : 'desktop');
      src.textContent = item.src ? t('Browser') : t('Desktop');
      meta.appendChild(src);
      const size = document.createElement('span');
      size.textContent = fmtSize(item.len || 0);
      meta.appendChild(size);
      const time = document.createElement('span');
      time.textContent = fmtAgo(item.ts);
      meta.appendChild(time);
      const grow = document.createElement('span');
      grow.className = 'grow';
      meta.appendChild(grow);
      card.appendChild(meta);

      const actions = document.createElement('div');
      actions.className = 'clip-actions';
      const copy = document.createElement('button');
      copy.type = 'button';
      copy.textContent = t('Copy');
      copy.title = t('Put this back on the clipboard (desktop + computer)');
      copy.addEventListener('click', () => pickClip(item, false));
      actions.appendChild(copy);
      const paste = document.createElement('button');
      paste.type = 'button';
      paste.className = 'primary-ghost';
      paste.textContent = t('Paste');
      paste.title = t('Paste into the focused desktop window');
      paste.addEventListener('click', () => pickClip(item, true));
      actions.appendChild(paste);
      card.appendChild(actions);

      box.appendChild(card);
    }
  }

  function pickClip(item, paste) {
    if (!state.ready || !item) return;
    sendVds(VDS.CLIP_PICK, 0, 0, new Uint8Array([item.i & 0xff]));
    if (paste) {
      // Give the agent a moment to own the selection, then Ctrl+V.
      setTimeout(() => {
        sendKey(0xffe3, 1); // Control_L
        setTimeout(() => {
          sendKey(0x76, 1);
          setTimeout(() => {
            sendKey(0x76, 0);
            sendKey(0xffe3, 0);
          }, 22);
        }, 22);
      }, 70);
    }
    toast(paste ? t('Pasted from history') : t('Copied from history'), 'ok');
  }

  function sendComposerClipboard() {
    let text = els.clipText ? els.clipText.value : '';
    if (!text) {
      toast(t('Nothing to send'), 'warn');
      return;
    }
    if (!sendClipboardSet(text)) {
      toast(t('Not connected'), 'err');
      return;
    }
    setClipStatus(t('Sent to desktop · {n} chars', { n: text.length }));
    toast(t('Sent to the desktop clipboard'), 'ok');
  }

  function clearClipHistory() {
    sendVds(VDS.CLIP_CLEAR, 0, 0, null);
    toast(t('Clipboard history cleared'), 'ok');
  }

  const QUALITY_PRESETS = {
    auto: { crf: 22, mbps: 6, fps: 30 },
    high: { crf: 20, mbps: 8, fps: 60 },
    balanced: { crf: 26, mbps: 3, fps: 30 },
    low: { crf: 34, mbps: 1, fps: 15 },
  };

  /* ---------------- congestion control (GCC-like, VDS3 C2) ----------------
   * Samples RTT (windowed min + gradient), decoder queue, client flow level
   * and the agent-reported ack lag every 500 ms:
   *   overuse  -> multiplicative decrease of the target bitrate
   *   underuse -> additive increase after clean samples
   * The target maps to CRF + an fps target; SET_QUALITY [crf][mbps][fps]
   * reconfigures x264 and the capture pacing on the agent. */
  const CC_MIN_MBPS = 1;
  const CC_MAX_MBPS = 8;
  const CC_SAMPLE_MS = 500;

  function ccCrfFor(mbps) {
    const crf = Math.round(34 - 3 * Math.log2(Math.max(1, mbps)));
    return Math.max(22, Math.min(38, crf));
  }

  function ccFpsFor(mbps, rtt) {
    let fps;
    if (mbps < 1.5) fps = 15;
    else if (mbps < 2.5) fps = 20;
    else if (mbps < 4) fps = 24;
    else if (mbps < 6) fps = 30;
    else fps = 60;
    if (rtt > 180) fps = Math.min(fps, 15);
    else if (rtt > 120) fps = Math.min(fps, 20);
    return fps;
  }

  function updateTargetCell() {
    if (!els.dashTarget) return;
    const mbps = state.maxrateMbps || 0;
    const fps = state.targetFps || 0;
    els.dashTarget.textContent = (state.qualityMode === 'auto' ? t('Auto') + ' · ' : '') + mbps + ' Mbps · ' + fps + ' fps';
  }

  function resetCongestion() {
    const preset = QUALITY_PRESETS[state.qualityMode] || QUALITY_PRESETS.auto;
    state.cc = {
      minRtt: 0,
      samples: [],
      mbps: Math.min(CC_MAX_MBPS, Math.max(CC_MIN_MBPS, preset.mbps)),
      fps: preset.fps,
      lastAdjust: 0,
      lastFpsChange: 0,
      goodStreak: 0,
      badStreak: 0,
    };
    if (state.qualityMode === 'auto') {
      state.crf = 22;
      state.maxrateMbps = Math.round(state.cc.mbps);
      state.targetFps = state.cc.fps;
    }
    updateTargetCell();
  }

  function congestionTick() {
    if (!state.ready || !state.wsOpen || state.paused) return;
    if (state.qualityMode !== 'auto') return;
    const now = performance.now();
    const cc = state.cc;
    const rtt = state.rtt || 0;
    const q = state.decoder ? state.decoder.decodeQueueSize : 0;
    const ack = state.serverStats && state.serverStats.ack != null ? state.serverStats.ack : 0;
    if (rtt > 0) {
      cc.samples.push({ t: now, rtt: rtt });
      while (cc.samples.length && now - cc.samples[0].t > 10000) cc.samples.shift();
      cc.minRtt = cc.samples.reduce((m, s) => Math.min(m, s.rtt), rtt);
    }
    if (now - cc.lastAdjust < 1000) return;
    const overuse = (rtt > 0 && cc.minRtt > 0 && rtt - cc.minRtt > 40) || q >= 4 || state.flowLevel > 0 || ack > 12;
    const clean = q === 0 && state.flowLevel === 0 && ack <= 4 &&
      (rtt === 0 || cc.minRtt === 0 || rtt - cc.minRtt < 15);
    if (overuse) {
      cc.badStreak++;
      cc.goodStreak = 0;
      cc.mbps = Math.max(CC_MIN_MBPS, cc.mbps * 0.85);
    } else if (clean) {
      cc.goodStreak++;
      cc.badStreak = 0;
      if (cc.goodStreak >= 2) {
        cc.mbps = Math.min(CC_MAX_MBPS, cc.mbps * 1.1 + 0.1);
        cc.goodStreak = 0;
      }
    }
    cc.lastAdjust = now;
    const mbpsInt = Math.max(CC_MIN_MBPS, Math.min(CC_MAX_MBPS, Math.round(cc.mbps)));
    const crf = ccCrfFor(cc.mbps);
    let fps = ccFpsFor(cc.mbps, rtt);
    if (fps !== cc.fps && now - cc.lastFpsChange < 1500) fps = cc.fps;
    if (fps !== cc.fps) cc.lastFpsChange = now;
    cc.fps = fps;
    if (crf !== state.crf || mbpsInt !== state.maxrateMbps || fps !== state.targetFps) {
      state.crf = crf;
      state.maxrateMbps = mbpsInt;
      state.targetFps = fps;
      sendQuality();
      updateTargetCell();
    }
  }

  function sendQuality() {
    if (!state.ready) return;
    const fps = state.targetFps || 30;
    sendVds(VDS.SET_QUALITY, 0, 0, new Uint8Array([state.crf, state.maxrateMbps, fps]));
  }

  function setQualityMode(mode) {
    if (!QUALITY_PRESETS[mode]) mode = 'auto';
    state.qualityMode = mode;
    const preset = QUALITY_PRESETS[mode];
    state.crf = preset.crf;
    state.maxrateMbps = preset.mbps;
    state.targetFps = preset.fps;
    if (mode === 'auto') resetCongestion();
    try { localStorage.setItem('vdesk.quality', mode); } catch (e) { /* ignore */ }
    if (els.qualityGroup) {
      els.qualityGroup.querySelectorAll('button').forEach((b) => {
        b.classList.toggle('active', b.dataset.quality === mode);
      });
    }
    updateTargetCell();
    sendQuality();
  }

  /* ---------------- applications (desktop launcher) ---------------- */

  function appDisplayName(app) {
    const lang = i18n.lang;
    if (app.names && app.names[lang]) return app.names[lang];
    return app.name || app.id || '';
  }

  function appDisplayComment(app) {
    const lang = i18n.lang;
    if (app.comments && app.comments[lang]) return app.comments[lang];
    return app.comment || '';
  }

  async function loadApps(force) {
    if (state.apps.loading) return;
    if (state.apps.loaded && !force) {
      renderApps();
      return;
    }
    state.apps.loading = true;
    if (els.appsGrid) {
      els.appsGrid.textContent = '';
      const loading = document.createElement('div');
      loading.className = 'apps-empty';
      loading.textContent = t('Loading apps…');
      els.appsGrid.appendChild(loading);
    }
    try {
      const data = await bridgeFetch('/apps');
      state.apps.list = Array.isArray(data.apps) ? data.apps : [];
      state.apps.loaded = true;
    } catch (e) {
      state.apps.list = [];
    } finally {
      state.apps.loading = false;
      renderApps();
    }
  }

  function renderApps() {
    const grid = els.appsGrid;
    if (!grid) return;
    const q = (state.apps.filter || '').trim().toLowerCase();
    const apps = (state.apps.list || []).filter((a) => {
      if (!q) return true;
      const names = Object.values(a.names || {}).join(' ');
      return (a.name + ' ' + (a.comment || '') + ' ' + (a.id || '') + ' ' + names).toLowerCase().includes(q);
    });
    grid.textContent = '';
    if (!apps.length) {
      const empty = document.createElement('div');
      empty.className = 'apps-empty';
      empty.textContent = t('No applications found');
      grid.appendChild(empty);
      return;
    }
    for (const app of apps) {
      const tile = document.createElement('button');
      tile.type = 'button';
      tile.className = 'app-tile';
      tile.title = appDisplayComment(app) || app.name;
      tile.dataset.app = app.id;

      const iconWrap = document.createElement('span');
      iconWrap.className = 'app-icon';
      const fallback = document.createElement('span');
      fallback.className = 'app-monogram';
      fallback.textContent = appDisplayName(app).slice(0, 1).toUpperCase();
      iconWrap.appendChild(fallback);
      if (app.icon) {
        const img = document.createElement('img');
        img.alt = '';
        img.loading = 'lazy';
        img.src = BRIDGE_URL + '/apps/icon?name=' + encodeURIComponent(app.icon) + '&size=48';
        img.addEventListener('load', () => { fallback.style.display = 'none'; });
        img.addEventListener('error', () => { img.remove(); });
        iconWrap.appendChild(img);
      }
      tile.appendChild(iconWrap);

      const name = document.createElement('span');
      name.className = 'app-name';
      name.textContent = appDisplayName(app);
      tile.appendChild(name);

      tile.addEventListener('click', () => launchApp(app));
      grid.appendChild(tile);
    }
  }

  async function launchApp(app) {
    try {
      await bridgeFetch('/apps/launch', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ id: app.id }),
      });
      toast(t('Launching {name}…', { name: appDisplayName(app) }), 'ok');
      closePanel();
      try {
        els.viewport.focus({ preventScroll: true });
      } catch (e) { /* ignore */ }
    } catch (e) {
      toast(t('Could not launch {name}: {err}', { name: appDisplayName(app), err: e.message || 'error' }), 'err');
    }
  }

  /* ---------------- system info + backups ---------------- */

  function fmtUptime(sec) {
    sec = Math.floor(Number(sec) || 0);
    const d = Math.floor(sec / 86400);
    const h = Math.floor((sec % 86400) / 3600);
    const m = Math.floor((sec % 3600) / 60);
    if (d) return d + 'd ' + h + 'h';
    if (h) return h + 'h ' + m + 'm';
    return m + 'm';
  }

  function sysCell(label, value) {
    const box = document.createElement('div');
    const small = document.createElement('small');
    small.textContent = t(label);
    box.appendChild(small);
    const b = document.createElement('b');
    b.textContent = value == null || value === '' ? '–' : String(value);
    box.appendChild(b);
    return box;
  }

  async function loadSystemInfo() {
    if (!els.sysGrid) return;
    try {
      state.system = await bridgeFetch('/system/info');
    } catch (e) {
      state.system = null;
    }
    renderSystemInfo();
  }

  function renderSystemInfo() {
    const grid = els.sysGrid;
    if (!grid) return;
    const info = state.system;
    grid.textContent = '';
    if (!info) {
      grid.appendChild(sysCell('System', t('Unavailable')));
      return;
    }
    const disk = info.disk || {};
    const mem = info.memory || {};
    const sandbox = info.sandbox === 'userns' ? 'user namespaces'
      : info.sandbox === 'suid' ? 'setuid helper'
      : info.sandbox === 'none' ? t('Unavailable') : (info.sandbox || '–');
    grid.appendChild(sysCell('Operating system', info.os));
    grid.appendChild(sysCell('User', info.user + ' (' + info.uid + ')'));
    grid.appendChild(sysCell('Hostname', info.hostname));
    grid.appendChild(sysCell('Timezone', info.timezone));
    grid.appendChild(sysCell('Keyboard', info.keyboard));
    grid.appendChild(sysCell('Sandbox', sandbox));
    grid.appendChild(sysCell('Disk', disk.total ? fmtSize(disk.used) + ' / ' + fmtSize(disk.total) : '–'));
    grid.appendChild(sysCell('Memory', mem.total ? fmtSize(mem.total - mem.available) + ' / ' + fmtSize(mem.total) : '–'));
    grid.appendChild(sysCell('Uptime', fmtUptime(info.uptime)));
    grid.appendChild(sysCell('Image', info.image || '–'));
    grid.appendChild(sysCell('Flatpak', info.flatpak ? t('Enabled') : t('Unavailable')));
  }

  async function loadBackups() {
    if (!els.backupList) return;
    try {
      const data = await bridgeFetch('/backup');
      state.backups.items = data.items || [];
      state.backups.running = !!data.running;
      state.backups.last = data.last || null;
    } catch (e) {
      state.backups.items = [];
      state.backups.running = false;
    }
    renderBackups();
    if (state.backups.running) scheduleBackupPoll();
  }

  function scheduleBackupPoll() {
    if (state.backups.timer) return;
    state.backups.timer = window.setTimeout(() => {
      state.backups.timer = 0;
      if (state.panelTab === 'settings') loadBackups();
    }, 1500);
  }

  function renderBackups() {
    const box = els.backupList;
    if (!box) return;
    box.textContent = '';
    if (els.btnBackup) {
      els.btnBackup.disabled = state.backups.running;
      els.btnBackup.textContent = state.backups.running ? t('Backup running…') : t('Create backup');
    }
    const items = state.backups.items || [];
    if (!items.length) {
      const empty = document.createElement('div');
      empty.className = 'files-empty';
      empty.textContent = t('No backups yet');
      box.appendChild(empty);
      return;
    }
    for (const item of items) {
      const row = document.createElement('div');
      row.className = 'backup-row';
      const name = document.createElement('span');
      name.className = 'backup-name';
      name.textContent = item.name;
      name.title = item.name;
      row.appendChild(name);
      const meta = document.createElement('span');
      meta.className = 'backup-meta';
      meta.textContent = fmtSize(item.size) + ' · ' + fmtDate(item.mtime);
      row.appendChild(meta);
      const del = document.createElement('button');
      del.type = 'button';
      del.className = 'backup-del';
      del.textContent = '✕';
      del.title = t('Delete');
      del.addEventListener('click', async () => {
        if (!window.confirm(t('Delete {name}?', { name: item.name }))) return;
        try {
          await bridgeFetch('/backup/delete', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ name: item.name }),
          });
          toast(t('Backup deleted'), 'ok');
          loadBackups();
        } catch (e) {
          toast(t('Delete failed: {err}', { err: e.message || 'error' }), 'err');
        }
      });
      row.appendChild(del);
      box.appendChild(row);
    }
  }

  async function createBackup() {
    try {
      await bridgeFetch('/backup', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ action: 'create' }),
      });
      toast(t('Backup started'), 'ok');
      state.backups.running = true;
      renderBackups();
      scheduleBackupPoll();
    } catch (e) {
      toast(t('Backup failed: {err}', { err: e.message || 'error' }), 'err');
    }
  }

  /* ---------------- setup wizard (first run) ---------------- */

  const WIZ_TZ_COMMON = ['Africa/Cairo', 'Asia/Riyadh', 'Asia/Dubai', 'Europe/London', 'Europe/Paris',
    'America/New_York', 'America/Los_Angeles', 'UTC'];
  const KB_LABELS = {
    us: 'English (US)', gb: 'English (UK)', ar: 'العربية', de: 'Deutsch', fr: 'Français', es: 'Español',
    it: 'Italiano', pt: 'Português', nl: 'Nederlands', se: 'Svenska', no: 'Norsk', dk: 'Dansk', fi: 'Suomi',
    pl: 'Polski', cz: 'Čeština', ru: 'Русский', tr: 'Türkçe', fa: 'فارسی', ur: 'اردو', he: 'עברית',
    in: 'हिन्दी', jp: '日本語', kr: '한국어', cn: '中文', br: 'Português (BR)',
  };

  async function loadSetupStatus() {
    try {
      const data = await bridgeFetch('/setup/status');
      state.wizard.status = data;
      return data;
    } catch (e) {
      return null;
    }
  }

  function fillWizard() {
    const st = state.wizard.status;
    if (!st) return;
    if (els.wizTz) {
      els.wizTz.textContent = '';
      const zones = st.timezones && st.timezones.length ? st.timezones.slice() : WIZ_TZ_COMMON.slice();
      const cur = (st.settings && st.settings.timezone) || 'UTC';
      if (!zones.includes(cur)) zones.unshift(cur);
      for (const zone of zones) {
        const opt = document.createElement('option');
        opt.value = zone;
        opt.textContent = zone;
        els.wizTz.appendChild(opt);
      }
      els.wizTz.value = cur;
    }
    if (els.wizKb) {
      els.wizKb.textContent = '';
      const kbs = st.keyboards && st.keyboards.length ? st.keyboards.slice() : Object.keys(KB_LABELS);
      const cur = (st.settings && st.settings.keyboard) || 'us';
      if (!kbs.includes(cur)) kbs.unshift(cur);
      for (const kb of kbs) {
        const opt = document.createElement('option');
        opt.value = kb;
        opt.textContent = kb + ' — ' + (KB_LABELS[kb] || kb);
        els.wizKb.appendChild(opt);
      }
      els.wizKb.value = cur;
    }
    if (els.wizHost) els.wizHost.value = (st.settings && st.settings.hostname) || '';
  }

  function renderWizard() {
    const wiz = state.wizard;
    if (!els.wizard) return;
    if (!wiz.open) {
      els.wizard.classList.add('hidden');
      return;
    }
    els.wizard.classList.remove('hidden');
    els.wizardSteps.forEach((sec) => sec.classList.toggle('active', Number(sec.dataset.step) === wiz.step));
    if (els.wizardStepLabel) {
      els.wizardStepLabel.textContent = wiz.step >= 3 ? '' : t('Step {n} of {total}', { n: wiz.step + 1, total: 3 });
    }
    if (els.wizBack) els.wizBack.classList.toggle('hidden', wiz.step === 0);
    if (els.wizSkip) els.wizSkip.classList.toggle('hidden', wiz.step >= 3);
    if (els.wizNext) {
      els.wizNext.textContent = wiz.step === 2 ? t('Finish') : wiz.step === 3 ? t('Done') : t('Next');
    }
    document.querySelectorAll('#wizard .lang-card').forEach((b) => {
      b.classList.toggle('active', b.dataset.lang === i18n.lang);
    });
    if (wiz.step === 3) renderWizardSummary();
  }

  function renderWizardSummary() {
    const box = els.wizSummary;
    if (!box) return;
    const st = state.wizard.status || {};
    const s = st.settings || {};
    const sys = st.system || {};
    box.textContent = '';
    const rows = [
      ['Language', i18n.lang === 'ar' ? 'العربية' : 'English'],
      ['Timezone', s.timezone || '–'],
      ['Keyboard layout', s.keyboard || '–'],
      ['Device name', s.hostname || '–'],
      ['Operating system', sys.os || '–'],
      ['User', sys.user || '–'],
      ['Sandbox', sys.sandbox || '–'],
    ];
    for (const [label, value] of rows) {
      const row = document.createElement('div');
      const k = document.createElement('span');
      k.textContent = t(label);
      const v = document.createElement('b');
      v.textContent = value;
      row.appendChild(k);
      row.appendChild(v);
      box.appendChild(row);
    }
  }

  function setWizardError(msg) {
    if (!els.wizError) return;
    els.wizError.textContent = msg || '';
    els.wizError.classList.toggle('hidden', !msg);
  }

  async function openWizard(step) {
    setWizardError('');
    state.wizard.open = true;
    state.wizard.step = step || 0;
    if (!state.wizard.status) await loadSetupStatus();
    fillWizard();
    renderWizard();
  }

  function closeWizard(skip) {
    state.wizard.open = false;
    renderWizard();
    if (skip) {
      try { localStorage.setItem('vdesk.setup.skipped', '1'); } catch (e) { /* ignore */ }
    }
  }

  async function wizardNext() {
    const wiz = state.wizard;
    if (wiz.step === 0) {
      wiz.step = 1;
      renderWizard();
      return;
    }
    if (wiz.step === 1) {
      setWizardError('');
      if (els.wizNext) {
        els.wizNext.disabled = true;
        els.wizNext.textContent = t('Applying…');
      }
      try {
        await bridgeFetch('/setup/apply', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            language: i18n.lang,
            timezone: els.wizTz ? els.wizTz.value : undefined,
            keyboard: els.wizKb ? els.wizKb.value : undefined,
            hostname: els.wizHost ? els.wizHost.value.trim() : undefined,
          }),
        });
        state.wizard.status = await loadSetupStatus();
        fillWizard();
        toast(t('Applied'), 'ok');
        wiz.step = 2;
        renderWizard();
      } catch (e) {
        setWizardError(t('Could not apply settings') + ' — ' + (e.message || 'error'));
      } finally {
        if (els.wizNext) els.wizNext.disabled = false;
        renderWizard();
      }
      return;
    }
    if (wiz.step === 2) {
      const cur = els.wizCur ? els.wizCur.value : '';
      const nw = els.wizNew ? els.wizNew.value : '';
      const nw2 = els.wizNew2 ? els.wizNew2.value : '';
      if (nw || nw2) {
        if (nw.length < 4) {
          setWizardError(t('Password too short (min 4 characters)'));
          return;
        }
        if (nw !== nw2) {
          setWizardError(t('Passwords do not match'));
          return;
        }
        try {
          await bridgeFetch('/setup/password', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ current: cur, new: nw }),
          });
          toast(t('Password changed'), 'ok');
          if (els.wizCur) els.wizCur.value = '';
          if (els.wizNew) els.wizNew.value = '';
          if (els.wizNew2) els.wizNew2.value = '';
        } catch (e) {
          const msg = (e.message || '').includes('wrong_password')
            ? t('Wrong current password')
            : t('Could not apply settings') + ' — ' + (e.message || 'error');
          setWizardError(msg);
          return;
        }
      }
      setWizardError('');
      wiz.step = 3;
      renderWizard();
      return;
    }
    closeWizard(false);
  }

  function wizardBack() {
    if (state.wizard.step > 0) {
      state.wizard.step -= 1;
      setWizardError('');
      renderWizard();
    }
  }

  async function maybeShowWizard() {
    let skipped = false;
    try { skipped = localStorage.getItem('vdesk.setup.skipped') === '1'; } catch (e) { /* ignore */ }
    const status = await loadSetupStatus();
    if (!status) return;
    if (!status.configured && !skipped) openWizard(0);
  }

  function onLanguageChanged() {
    if (els.langGroup) {
      els.langGroup.querySelectorAll('button').forEach((b) => b.classList.toggle('active', b.dataset.lang === i18n.lang));
    }
    if (els.appsSearch) els.appsSearch.value = state.apps.filter || '';
    renderClipHistory();
    if (state.files.path || state.files.entries.length) {
      renderCrumbs();
      renderFiles();
    }
    updateBulkBar();
    renderUploads();
    renderApps();
    renderSystemInfo();
    renderBackups();
    updateTargetCell();
    renderWizard();
    if (state.palette.open) renderPalette();
    if (state.fatal) setStatus('err', 'Unavailable');
    else if (state.wsOpen && state.ready) setStatus('ok', 'Connected');
    else if (state.wsOpen) setStatus('wait', 'Negotiating…');
    else if (state.offline) setStatus('warn', 'Offline');
    else setStatus('warn', 'Disconnected');
    updateQualityPill();
    if (state.veil && els.veil && !els.veil.classList.contains('hidden')) {
      showVeil(state.veil.title, state.veil.text, state.veil.withButton, state.veil.buttonLabel);
    }
  }

  /* ---------------- panel + navigation ---------------- */

  function setActiveTab(name) {
    state.panelTab = name;
    els.tabs.forEach((t) => t.classList.toggle('active', t.dataset.tab === name));
    Object.keys(els.tabPanels).forEach((key) => {
      const panel = els.tabPanels[key];
      if (panel) panel.classList.toggle('active', key === name);
    });
    els.dockButtons.forEach((b) => b.classList.toggle('active', b.dataset.panel === name));
    if (name === 'apps') loadApps(false);
    if (name === 'clipboard') renderClipHistory();
    if (name === 'files' && !state.files.path) {
      let start = '';
      try { start = localStorage.getItem('vdesk.files.path') || ''; } catch (e) { /* ignore */ }
      loadFiles(start);
    }
    if (name === 'settings') {
      updateQualityPill();
      drawGraph();
      loadSystemInfo();
      loadBackups();
    }
  }

  function openPanel(tab, force) {
    if (!els.tabPanels[tab]) tab = 'clipboard';
    if (!force && els.panel.classList.contains('open') && els.panel.dataset.tab === tab) {
      closePanel();
      return;
    }
    els.panel.dataset.tab = tab;
    els.panel.classList.add('open');
    els.panel.setAttribute('aria-hidden', 'false');
    setActiveTab(tab);
  }

  function closePanel() {
    els.panel.classList.remove('open');
    els.panel.setAttribute('aria-hidden', 'true');
    els.dockButtons.forEach((b) => b.classList.remove('active'));
    state.panelTab = '';
  }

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
        if (e.key === 'Escape') {
          if (state.wizard.open) {
            closeWizard(false);
            return;
          }
          if (state.palette.open) {
            closePalette();
            return;
          }
          if (els.panel && els.panel.classList.contains('open')) {
            closePanel();
            return;
          }
        }
        if (state.wizard.open) return;
        if (!e.repeat && (e.ctrlKey || e.metaKey) && !e.altKey && e.code === 'KeyK') {
          e.preventDefault();
          openPalette();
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

  /* ---------------- UI: toasts, palette, bindings ---------------- */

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

  /* ---------------- command palette ---------------- */

  const PAL_ICONS = {
    clip: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><rect x="8" y="3" width="8" height="4" rx="1.5"/><path d="M8 5H6a2 2 0 0 0-2 2v12a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7a2 2 0 0 0-2-2h-2"/></svg>',
    folder: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/></svg>',
    gear: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.7 1.7 0 0 0 .3 1.9l.1.1a2 2 0 1 1-2.8 2.8l-.1-.1a1.7 1.7 0 0 0-1.9-.3 1.7 1.7 0 0 0-1 1.5V21a2 2 0 1 1-4 0v-.1a1.7 1.7 0 0 0-1.1-1.5 1.7 1.7 0 0 0-1.9.3l-.1.1a2 2 0 1 1-2.8-2.8l.1-.1a1.7 1.7 0 0 0 .3-1.9 1.7 1.7 0 0 0-1.5-1H3a2 2 0 1 1 0-4h.1a1.7 1.7 0 0 0 1.5-1.1 1.7 1.7 0 0 0-.3-1.9l-.1-.1a2 2 0 1 1 2.8-2.8l.1.1a1.7 1.7 0 0 0 1.9.3H9a1.7 1.7 0 0 0 1-1.5V3a2 2 0 1 1 4 0v.1a1.7 1.7 0 0 0 1 1.5 1.7 1.7 0 0 0 1.9-.3l.1-.1a2 2 0 1 1 2.8 2.8l-.1.1a1.7 1.7 0 0 0-.3 1.9V9a1.7 1.7 0 0 0 1.5 1H21a2 2 0 1 1 0 4h-.1a1.7 1.7 0 0 0-1.5 1z"/></svg>',
    refresh: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M21 12a9 9 0 1 1-2.6-6.4M21 3v6h-6"/></svg>',
    expand: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M8 3H5a2 2 0 0 0-2 2v3M16 3h3a2 2 0 0 1 2 2v3M8 21H5a2 2 0 0 1-2-2v-3M16 21h3a2 2 0 0 0 2-2v-3"/></svg>',
    spark: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M13 2L4 14h6l-1 8 9-12h-6z"/></svg>',
    trash: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M4 7h16M9 7V5a1 1 0 0 1 1-1h4a1 1 0 0 1 1 1v2M6 7l1 13a1 1 0 0 0 1 1h8a1 1 0 0 0 1-1l1-13"/></svg>',
    copy: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><rect x="9" y="9" width="11" height="11" rx="2"/><path d="M5 15V5a2 2 0 0 1 2-2h10"/></svg>',
    paste: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M9 5h6M9 5a2 2 0 0 0-2 2v12a2 2 0 0 0 2 2h6a2 2 0 0 0 2-2V7a2 2 0 0 0-2-2"/><path d="M12 11v5M9.5 13.5L12 16l2.5-2.5"/></svg>',
  };

  function paletteActions() {
    const items = [];
    const add = (label, hint, icon, run) => items.push({ label, hint, icon, run });
    add(t('Open apps'), t('panel'), 'folder', () => openPanel('apps', true));
    add(t('Open clipboard history'), t('panel'), 'clip', () => openPanel('clipboard', true));
    add(t('Open files'), t('panel'), 'folder', () => openPanel('files', true));
    add(t('Open settings & connection'), t('panel'), 'gear', () => openPanel('settings', true));
    add(t('Reconnect now'), 'connection', 'refresh', () => {
      reconnectNow();
      toast(t('Reconnecting…'), 'ok');
    });
    add(t('Toggle fullscreen'), 'F11', 'expand', toggleFullscreen);
    add(t('Run setup wizard'), 'vdesk OS', 'gear', () => openWizard(0));
    for (const mode of ['auto', 'high', 'balanced', 'low']) {
      const label = mode.charAt(0).toUpperCase() + mode.slice(1);
      add(t('Stream quality: {mode}', { mode: t(label) }), t('stream'), 'spark', () => {
        setQualityMode(mode);
        toast(t('Quality: {mode}', { mode: t(label) }), 'ok');
      });
    }
    add(t('Clear clipboard history'), t('clipboard'), 'trash', clearClipHistory);
    add(t('Copy connection diagnostics'), t('debug'), 'copy', copyDiagnostics);
    for (const app of state.apps.list || []) {
      const name = appDisplayName(app);
      add(t('Launch {name}', { name: name }), t('Apps'), 'folder', () => launchApp(app));
    }
    for (const item of state.clipboard.history || []) {
      const text = String(item.preview || '').replace(/\s+/g, ' ').trim();
      const label = t('Paste: {text}', { text: text.length > 46 ? text.slice(0, 46) + '…' : text || '(empty)' });
      add(label, item.src ? t('browser') : t('desktop'), 'paste', () => pickClip(item, true));
    }
    return items;
  }

  function copyDiagnostics() {
    const info = {
      quality: qualityInfo().label,
      rtt_ms: Math.round(state.rtt || 0),
      fps: els.statFps ? els.statFps.textContent : null,
      kbps: els.statKbps ? els.statKbps.textContent : null,
      resolution: state.width + 'x' + state.height,
      codec: state.codec,
      agent: state.agentVersion,
      proto: state.proto,
      caps: state.caps,
      server: state.serverStats,
      flow: state.flowLevel,
      qualityMode: state.qualityMode,
      crf: state.crf,
      maxrateMbps: state.maxrateMbps,
      targetFps: state.targetFps,
      cc: {
        minRtt: Math.round(state.cc.minRtt || 0),
        mbps: Number((state.cc.mbps || 0).toFixed(2)),
        fps: state.cc.fps,
        badStreak: state.cc.badStreak,
        goodStreak: state.cc.goodStreak,
      },
    };
    const text = JSON.stringify(info, null, 2);
    writeLocalClipboard(text).then(() => toast(t('Diagnostics copied to your clipboard'), 'ok'));
  }

  function renderPalette() {
    const list = els.paletteList;
    if (!list) return;
    const q = (els.paletteInput ? els.paletteInput.value : '').trim().toLowerCase();
    let items = paletteActions();
    if (q) items = items.filter((it) => it.label.toLowerCase().includes(q) || (it.hint || '').toLowerCase().includes(q));
    state.palette.items = items.slice(0, 40);
    if (state.palette.index >= state.palette.items.length) state.palette.index = 0;
    list.textContent = '';
    if (!state.palette.items.length) {
      const empty = document.createElement('div');
      empty.className = 'palette-item';
      empty.textContent = t('No matching command');
      list.appendChild(empty);
      return;
    }
    state.palette.items.forEach((item, i) => {
      const row = document.createElement('div');
      row.className = 'palette-item' + (i === state.palette.index ? ' active' : '');
      row.setAttribute('role', 'option');
      const ico = document.createElement('span');
      ico.className = 'p-ico';
      ico.innerHTML = PAL_ICONS[item.icon] || '';
      row.appendChild(ico);
      const label = document.createElement('span');
      label.className = 'p-label';
      label.textContent = item.label;
      row.appendChild(label);
      const hint = document.createElement('span');
      hint.className = 'p-hint';
      hint.textContent = item.hint || '';
      row.appendChild(hint);
      row.addEventListener('mouseenter', () => {
        state.palette.index = i;
        renderPalette();
      });
      row.addEventListener('click', () => runPaletteItem(item));
      list.appendChild(row);
    });
  }

  function runPaletteItem(item) {
    closePalette();
    if (item && item.run) item.run();
  }

  function openPalette() {
    if (!els.palette) return;
    state.palette.open = true;
    state.palette.index = 0;
    els.palette.classList.remove('hidden');
    if (els.paletteInput) {
      els.paletteInput.value = '';
      els.paletteInput.focus();
    }
    renderPalette();
  }

  function closePalette() {
    if (!els.palette) return;
    state.palette.open = false;
    els.palette.classList.add('hidden');
  }

  /* ---------------- fullscreen ---------------- */

  function toggleFullscreen() {
    if (document.fullscreenElement) {
      document.exitFullscreen().catch(() => {});
    } else if (document.documentElement.requestFullscreen) {
      document.documentElement.requestFullscreen().catch(() => {});
    }
  }

  /* ---------------- drag & drop (files + folders) ---------------- */

  function entryFiles(entry, prefix) {
    return new Promise((resolve) => {
      if (entry.isFile) {
        entry.file(
          (f) => {
            try {
              Object.defineProperty(f, 'webkitRelativePath', { value: prefix + f.name, configurable: true });
            } catch (e) { /* ignore */ }
            resolve([f]);
          },
          () => resolve([])
        );
      } else if (entry.isDirectory) {
        const reader = entry.createReader();
        const all = [];
        const read = () => {
          reader.readEntries(
            (batch) => {
              if (!batch.length) {
                Promise.all(all.map((e) => entryFiles(e, prefix + entry.name + '/'))).then((nested) => {
                  resolve([].concat(...nested));
                });
                return;
              }
              all.push(...batch);
              read();
            },
            () => resolve([])
          );
        };
        read();
      } else {
        resolve([]);
      }
    });
  }

  function collectDropped(dataTransfer) {
    const items = Array.from(dataTransfer.items || []);
    const roots = [];
    const plain = [];
    for (const item of items) {
      if (item.kind !== 'file') continue;
      const entry = item.webkitGetAsEntry ? item.webkitGetAsEntry() : null;
      if (entry) roots.push(entry);
      else {
        const f = item.getAsFile();
        if (f) plain.push(f);
      }
    }
    if (!roots.length) return Promise.resolve(plain.length ? plain : Array.from(dataTransfer.files || []));
    return Promise.all(roots.map((e) => entryFiles(e, ''))).then((groups) => plain.concat(...groups));
  }

  /* ---------------- bindings ---------------- */

  function bindUi() {
    document.addEventListener('fullscreenchange', () => {
      const on = !!document.fullscreenElement;
      document.body.classList.toggle('fullscreen', on);
      document.body.classList.remove('bar-visible');
      els.dockFull.classList.toggle('active', on);
      setTimeout(fit, 60);
    });
    document.addEventListener('mousemove', (e) => {
      if (!document.fullscreenElement) return;
      document.body.classList.toggle('bar-visible', e.clientY <= 64 || e.clientY >= window.innerHeight - 80);
    });

    els.dockFull.addEventListener('click', toggleFullscreen);
    if (els.btnPalette) els.btnPalette.addEventListener('click', openPalette);
    if (els.btnLogout) {
      els.btnLogout.addEventListener('click', () => {
        state.manualClose = true;
        try {
          if (state.ws) state.ws.close();
        } catch (e) { /* ignore */ }
      });
    }
    els.veilBtn.addEventListener('click', () => {
      if (state.fatal) location.reload();
      else reconnectNow();
    });
    if (els.btnReconnect) els.btnReconnect.addEventListener('click', reconnectNow);
    if (els.qualityPill) els.qualityPill.addEventListener('click', () => openPanel('settings', true));

    // dock + tabs + close
    els.dockButtons.forEach((b) => b.addEventListener('click', () => openPanel(b.dataset.panel)));
    els.tabs.forEach((t) =>
      t.addEventListener('click', () => {
        els.panel.dataset.tab = t.dataset.tab;
        setActiveTab(t.dataset.tab);
      })
    );
    if (els.panelClose) els.panelClose.addEventListener('click', closePanel);

    // applications panel
    if (els.appsSearch) {
      els.appsSearch.addEventListener('input', () => {
        state.apps.filter = els.appsSearch.value || '';
        renderApps();
      });
    }
    if (els.appsRefresh) els.appsRefresh.addEventListener('click', () => loadApps(true));

    // language
    if (els.langGroup) {
      els.langGroup.querySelectorAll('button').forEach((b) => {
        b.addEventListener('click', () => i18n.setLang(b.dataset.lang));
      });
    }
    window.addEventListener('vdesk:lang', onLanguageChanged);

    // system + backups + setup wizard
    if (els.btnSetup) els.btnSetup.addEventListener('click', () => openWizard(0));
    if (els.btnBackup) els.btnBackup.addEventListener('click', createBackup);
    if (els.wizNext) els.wizNext.addEventListener('click', wizardNext);
    if (els.wizBack) els.wizBack.addEventListener('click', wizardBack);
    if (els.wizSkip) els.wizSkip.addEventListener('click', () => closeWizard(true));
    if (els.wizardClose) els.wizardClose.addEventListener('click', () => closeWizard(false));
    document.querySelectorAll('#wizard .lang-card').forEach((b) => {
      b.addEventListener('click', () => {
        i18n.setLang(b.dataset.lang);
        renderWizard();
      });
    });

    // clipboard panel
    if (els.clipSend) els.clipSend.addEventListener('click', sendComposerClipboard);
    if (els.clipClear) els.clipClear.addEventListener('click', clearClipHistory);
    if (els.clipText) {
      els.clipText.addEventListener('keydown', (e) => {
        if ((e.ctrlKey || e.metaKey) && e.key === 'Enter') {
          e.preventDefault();
          sendComposerClipboard();
        }
      });
    }

    // files panel
    if (els.filesRefresh) els.filesRefresh.addEventListener('click', () => loadFiles(state.files.path || ''));
    if (els.filesUp) {
      els.filesUp.addEventListener('click', () => {
        if (state.files.parent) loadFiles(state.files.parent);
      });
    }
    if (els.filesUpload) els.filesUpload.addEventListener('click', () => els.fileInput && els.fileInput.click());
    if (els.filesUploadDir) els.filesUploadDir.addEventListener('click', () => els.dirInput && els.dirInput.click());
    if (els.filesMkdir) els.filesMkdir.addEventListener('click', createFolder);
    if (els.fileInput) {
      els.fileInput.addEventListener('change', () => {
        uploadFiles(els.fileInput.files);
        els.fileInput.value = '';
      });
    }
    if (els.dirInput) {
      els.dirInput.addEventListener('change', () => {
        uploadFiles(els.dirInput.files);
        els.dirInput.value = '';
      });
    }
    if (els.filesSearch) {
      els.filesSearch.addEventListener('input', () => {
        state.files.filter = els.filesSearch.value || '';
        renderFiles();
      });
    }
    if (els.filesSort) {
      els.filesSort.addEventListener('change', () => {
        state.files.sort = els.filesSort.value;
        renderFiles();
      });
    }
    if (els.filesBulkDelete) {
      els.filesBulkDelete.addEventListener('click', () => {
        deletePaths(Array.from(state.files.selected));
      });
    }
    if (els.filesBulkClear) {
      els.filesBulkClear.addEventListener('click', () => {
        state.files.selected.clear();
        renderFiles();
        updateBulkBar();
      });
    }

    // drag & drop upload
    let dragDepth = 0;
    const hasFiles = (e) => e.dataTransfer && Array.from(e.dataTransfer.types || []).includes('Files');
    window.addEventListener('dragenter', (e) => {
      if (!hasFiles(e)) return;
      e.preventDefault();
      dragDepth++;
      if (els.dropOverlay) els.dropOverlay.classList.remove('hidden');
    });
    window.addEventListener('dragover', (e) => {
      if (hasFiles(e)) e.preventDefault();
    });
    window.addEventListener('dragleave', () => {
      dragDepth = Math.max(0, dragDepth - 1);
      if (!dragDepth && els.dropOverlay) els.dropOverlay.classList.add('hidden');
    });
    window.addEventListener('drop', (e) => {
      if (!hasFiles(e)) return;
      e.preventDefault();
      dragDepth = 0;
      if (els.dropOverlay) els.dropOverlay.classList.add('hidden');
      collectDropped(e.dataTransfer).then((files) => {
        if (files && files.length) uploadFiles(files);
      });
    });

    // palette
    if (els.paletteInput) {
      els.paletteInput.addEventListener('input', () => {
        state.palette.index = 0;
        renderPalette();
      });
      els.paletteInput.addEventListener('keydown', (e) => {
        if (e.key === 'Escape') {
          e.preventDefault();
          closePalette();
        } else if (e.key === 'ArrowDown') {
          e.preventDefault();
          state.palette.index = Math.min(state.palette.items.length - 1, state.palette.index + 1);
          renderPalette();
        } else if (e.key === 'ArrowUp') {
          e.preventDefault();
          state.palette.index = Math.max(0, state.palette.index - 1);
          renderPalette();
        } else if (e.key === 'Enter') {
          e.preventDefault();
          runPaletteItem(state.palette.items[state.palette.index]);
        } else if ((e.ctrlKey || e.metaKey) && e.code === 'KeyK') {
          e.preventDefault();
          closePalette();
        }
      });
    }
    if (els.palette) {
      els.palette.addEventListener('mousedown', (e) => {
        if (e.target === els.palette) closePalette();
      });
    }

    // settings: quality + stats visibility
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
    state.targetFps = preset.fps;
    resetCongestion();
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
    window.addEventListener('resize', () => {
      fit();
      if (state.panelTab === 'settings') drawGraph();
    });

    // Congestion control (Auto mode only; manual presets stay put).
    setInterval(congestionTick, CC_SAMPLE_MS);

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
      state.kbps = kbps;
      els.statFps.textContent = frames > 0 ? (fps >= 10 ? String(Math.round(fps)) : fps.toFixed(1)) : '0';
      els.statKbps.textContent = String(Math.round(kbps));
    }, 500);

    setInterval(pushTelemetry, 1000);
    setInterval(updateQualityPill, 2000);
  }

  /* ---------------- init ---------------- */

  function init() {
    if (window.VDSK_I18N) window.VDSK_I18N.apply();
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
    maybeShowWizard();
  }

  init();
})();

