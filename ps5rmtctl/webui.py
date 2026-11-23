"""The touch web UI served at ``/``.

Single self-contained HTML page: no build step, no external assets. Talks to the
daemon over a WebSocket using press/release pairs so buttons feel like a real
controller (hold to repeat-scroll, quick tap to select). Sign-in sets an HttpOnly
cookie, so the page itself never stores the API token.
"""

INDEX_HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, maximum-scale=1, user-scalable=no, viewport-fit=cover">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">
<meta name="theme-color" content="#07070c">
<link rel="manifest" href="/manifest.webmanifest">
<link rel="apple-touch-icon" href="/icon.svg">
<link rel="icon" href="/icon.svg">
<title>PS5 Remote</title>
<style>
  :root {
    --bg0:#07070c; --bg1:#0d0d16;
    --glass:rgba(255,255,255,0.045); --glass-brd:rgba(255,255,255,0.09);
    --txt:#eef0f7; --muted:#8d92a8;
    --accent:#3b82f6; --accent2:#7c5cff;
    --ok:#34d399; --bad:#fb7185;
    --tri:#46e0a8; --cir:#ff6b7d; --sqr:#ef72d2; --cro:#7aa6ff;
    --r:18px;
  }
  * { box-sizing:border-box; -webkit-tap-highlight-color:transparent;
      -webkit-user-select:none; user-select:none; -webkit-touch-callout:none; }
  html,body { margin:0; min-height:100%; }
  body {
    min-height:100dvh; color:var(--txt); overscroll-behavior:none;
    font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,Inter,sans-serif;
    background:
      radial-gradient(70% 55% at 18% 0%, rgba(124,92,255,0.16), transparent 60%),
      radial-gradient(65% 50% at 100% 8%, rgba(59,130,246,0.18), transparent 55%),
      radial-gradient(90% 60% at 50% 100%, rgba(59,130,246,0.07), transparent 60%),
      linear-gradient(180deg, var(--bg1), var(--bg0));
    background-attachment:fixed;
    display:flex; flex-direction:column; align-items:center;
    padding:calc(env(safe-area-inset-top) + 10px) 14px calc(env(safe-area-inset-bottom) + 14px);
  }
  .wrap { width:100%; max-width:470px; flex:1; display:flex; flex-direction:column; gap:14px;
    animation:rise .5s cubic-bezier(.2,.8,.2,1) both; }
  @keyframes rise { from { opacity:0; transform:translateY(14px) scale(.98); } }

  header { display:flex; align-items:center; gap:10px; }
  .brand { font-weight:800; letter-spacing:.04em; font-size:15px; white-space:nowrap;
    background:linear-gradient(90deg,#fff,#c7d2fe); -webkit-background-clip:text;
    background-clip:text; color:transparent; }
  .brand b { font-weight:800; }
  .pill { margin-left:auto; display:flex; align-items:center; gap:8px; min-width:0;
    padding:7px 12px; border-radius:999px; background:var(--glass);
    border:1px solid var(--glass-brd); backdrop-filter:blur(10px); -webkit-backdrop-filter:blur(10px); }
  #dot { width:9px; height:9px; border-radius:50%; background:#6b7080; flex:0 0 auto;
    box-shadow:0 0 0 0 rgba(0,0,0,0); transition:background .25s, box-shadow .25s; }
  #dot.on  { background:var(--ok);  box-shadow:0 0 10px 1px rgba(52,211,153,.7); }
  #dot.off { background:var(--bad); box-shadow:0 0 10px 1px rgba(251,113,133,.6); }
  #stat { font-size:12.5px; color:var(--muted); overflow:hidden; text-overflow:ellipsis;
    white-space:nowrap; max-width:46vw; }

  .actions { display:flex; gap:10px; }
  .sys { flex:1; appearance:none; cursor:pointer; color:var(--txt);
    background:var(--glass); border:1px solid var(--glass-brd); border-radius:14px;
    padding:11px 12px; font-size:13.5px; font-weight:600; letter-spacing:.02em;
    backdrop-filter:blur(10px); -webkit-backdrop-filter:blur(10px);
    transition:transform .12s, background .18s, border-color .18s, box-shadow .18s; }
  .sys:hover { border-color:rgba(255,255,255,0.18); }
  .sys:active { transform:scale(.97); }
  .sys:disabled { opacity:.5; cursor:default; }
  .sys.busy { background:linear-gradient(165deg,var(--accent),var(--accent2)); border-color:transparent; }
  #link.linked { background:linear-gradient(165deg,var(--accent),var(--accent2)); border-color:transparent;
    box-shadow:0 6px 22px rgba(59,130,246,.35); }

  .controls { flex:1; display:flex; flex-direction:column; gap:16px; }

  /* flash band: the empty space between Link/Wake and the clusters */
  .flash { flex:1; min-height:clamp(64px,13vh,108px);
    display:flex; align-items:center; justify-content:center; overflow:visible; }

  .btn { appearance:none; cursor:pointer; color:var(--txt); border:1px solid rgba(255,255,255,0.2);
    background:linear-gradient(165deg, rgba(255,255,255,0.17), rgba(255,255,255,0.06));
    box-shadow:inset 0 1px 0 rgba(255,255,255,0.16), 0 6px 16px rgba(0,0,0,0.45);
    display:flex; align-items:center; justify-content:center; font-weight:700;
    touch-action:none; -webkit-backdrop-filter:blur(4px); backdrop-filter:blur(4px);
    transition:transform .11s cubic-bezier(.2,.8,.2,1), box-shadow .16s, background .16s, color .16s; }
  .btn:active, .btn.active {
    transform:scale(.9);
    background:linear-gradient(165deg, var(--accent), var(--accent2));
    box-shadow:inset 0 0 0 1px rgba(255,255,255,.25), 0 0 26px rgba(59,130,246,.6);
    color:#fff; }

  /* shoulders */
  .shoulders { display:flex; gap:10px; }
  .shoulders .btn { flex:1; height:clamp(42px,11vw,54px); border-radius:14px;
    font-size:clamp(13px,3.6vw,15px); letter-spacing:.03em; }

  /* clusters */
  .main { display:flex; justify-content:space-between; align-items:center; gap:12px; }
  .well { padding:clamp(7px,2vw,11px); border-radius:28px; border:1px solid var(--glass-brd);
    background:radial-gradient(120% 120% at 50% 30%, rgba(255,255,255,0.06), rgba(255,255,255,0.012));
    box-shadow:inset 0 2px 14px rgba(0,0,0,0.55), 0 8px 24px rgba(0,0,0,0.35); }
  .cluster { display:grid; gap:clamp(6px,1.8vw,9px);
    grid-template-columns:repeat(3, clamp(40px,11.5vw,62px));
    grid-template-rows:repeat(3, clamp(40px,11.5vw,62px)); }
  .cluster .c { display:flex; align-items:center; justify-content:center; }
  .cluster .c::after { content:""; width:8px; height:8px; border-radius:50%;
    background:rgba(255,255,255,0.10); }

  .dpad .btn { border-radius:14px; font-size:clamp(14px,4.2vw,20px); color:#e7eaf6; }
  .dpad .u { grid-area:1/2; } .dpad .l { grid-area:2/1; }
  .dpad .r { grid-area:2/3; } .dpad .d { grid-area:3/2; }
  .dpad .c { grid-area:2/2; }

  .faces .btn { border-radius:50%; font-size:clamp(22px,6.2vw,30px); }
  .faces .t { grid-area:1/2; color:var(--tri); }
  .faces .s { grid-area:2/1; color:var(--sqr); }
  .faces .o { grid-area:2/3; color:var(--cir); }
  .faces .x { grid-area:3/2; color:var(--cro); }
  .faces .c { grid-area:2/2; }
  .faces .btn:active, .faces .btn.active { color:#fff; }

  /* system row */
  .system { display:flex; gap:9px; }
  .system .btn { flex:1; height:clamp(40px,10.5vw,48px); border-radius:14px;
    font-size:clamp(11.5px,3.1vw,13.5px); letter-spacing:.02em; padding:0 6px; }
  .system .ps { font-weight:800; letter-spacing:.06em;
    background:linear-gradient(165deg, var(--accent), var(--accent2)); border-color:transparent;
    box-shadow:0 8px 24px rgba(59,130,246,.4), inset 0 1px 0 rgba(255,255,255,.25);
    color:#fff; }

  /* analog sticks */
  .sticks { display:flex; gap:14px; }
  .stick { position:relative; flex:1; max-width:clamp(96px,30vw,138px); aspect-ratio:1/1;
    margin:0 auto; border-radius:50%; touch-action:none; cursor:grab;
    border:1px solid var(--glass-brd);
    background:radial-gradient(120% 120% at 50% 30%, rgba(255,255,255,0.06), rgba(255,255,255,0.012));
    box-shadow:inset 0 2px 16px rgba(0,0,0,0.55), 0 8px 24px rgba(0,0,0,0.3); }
  .stick .nub { position:absolute; top:50%; left:50%; width:44%; height:44%;
    transform:translate(-50%,-50%); border-radius:50%;
    border:1px solid rgba(255,255,255,0.22);
    background:linear-gradient(165deg, rgba(255,255,255,0.2), rgba(255,255,255,0.07));
    box-shadow:inset 0 1px 0 rgba(255,255,255,0.18), 0 4px 12px rgba(0,0,0,0.5);
    transition:transform .08s ease-out; }
  .stick.active { cursor:grabbing; }
  .stick.active .nub { transition:none;
    background:linear-gradient(165deg, var(--accent), var(--accent2));
    box-shadow:inset 0 0 0 1px rgba(255,255,255,.25), 0 0 22px rgba(59,130,246,.55); }
  .stick .lbl { position:absolute; bottom:7px; left:0; right:0; text-align:center;
    font-size:10px; font-weight:700; letter-spacing:.14em; color:var(--muted); pointer-events:none; }

  .hint { display:none; text-align:center; color:var(--muted); font-size:11.5px; letter-spacing:.02em; }
  .hint kbd { font:inherit; padding:1px 6px; border-radius:6px; background:var(--glass);
    border:1px solid var(--glass-brd); }
  @media (hover:hover) and (pointer:fine) { .hint { display:block; } }

  #signin { position:fixed; inset:0; z-index:10; display:none; align-items:center;
    justify-content:center; padding:20px; background:var(--bg0); }
  #signin.show { display:flex; }
  #signin form { width:100%; max-width:340px; display:flex; flex-direction:column; gap:12px; }
  #signin h1 { margin:0; font-size:20px; }
  #signin p { margin:0; color:var(--muted); font-size:13.5px; line-height:1.4; }
  #signin input { width:100%; padding:13px 14px; border-radius:14px; font-size:16px;
    color:var(--txt); background:var(--glass); border:1px solid var(--glass-brd);
    -webkit-user-select:text; user-select:text; }
  #signin-error { color:var(--bad); min-height:1.2em; }

  #feedback { pointer-events:none; line-height:1; transform:scale(.6); opacity:0;
    font-size:clamp(46px,15vw,82px); font-weight:800; color:#fff;
    text-shadow:0 6px 40px rgba(59,130,246,.65), 0 2px 10px rgba(0,0,0,.6);
    transition:opacity .12s, transform .12s; }
  #feedback.show { opacity:.97; transform:scale(1); }
</style>
</head>
<body>
<div class="wrap">
  <header>
    <div class="brand">PS5&nbsp;<b>Remote</b></div>
    <div class="pill"><span id="dot"></span><span id="stat">connecting…</span></div>
  </header>

  <div class="actions">
    <button class="sys" id="link">Link</button>
    <button class="sys" id="wake">Wake</button>
    <button class="sys" id="logout">Sign out</button>
  </div>

  <div class="controls">
    <div class="flash"><div id="feedback"></div></div>

    <div class="shoulders">
      <button class="btn" data-btn="L1">L1</button>
      <button class="btn" data-btn="L2">L2</button>
      <button class="btn" data-btn="R2">R2</button>
      <button class="btn" data-btn="R1">R1</button>
    </div>

    <div class="main">
      <div class="well">
        <div class="cluster dpad">
          <button class="btn u" data-btn="UP">▲</button>
          <button class="btn l" data-btn="LEFT">◀</button>
          <span class="c"></span>
          <button class="btn r" data-btn="RIGHT">▶</button>
          <button class="btn d" data-btn="DOWN">▼</button>
        </div>
      </div>
      <div class="well">
        <div class="cluster faces">
          <button class="btn t" data-btn="TRIANGLE">△</button>
          <button class="btn s" data-btn="SQUARE">□</button>
          <span class="c"></span>
          <button class="btn o" data-btn="CIRCLE">○</button>
          <button class="btn x" data-btn="CROSS">✕</button>
        </div>
      </div>
    </div>

    <div class="sticks">
      <div class="stick" data-stick="left"><div class="nub"></div><div class="lbl">L</div></div>
      <div class="stick" data-stick="right"><div class="nub"></div><div class="lbl">R</div></div>
    </div>

    <div class="system">
      <button class="btn" data-btn="SHARE">Create</button>
      <button class="btn ps" data-btn="PS">PS</button>
      <button class="btn" data-btn="TOUCHPAD">Pad</button>
      <button class="btn" data-btn="OPTIONS">Options</button>
    </div>

    <div class="hint">
      <kbd>↑↓←→</kbd> d-pad · <kbd>WASD</kbd>/<kbd>IJKL</kbd> sticks · <kbd>↵</kbd> ✕ · <kbd>⌫</kbd> ○ · <kbd>Tab</kbd> PS
    </div>
  </div>
</div>

<div id="signin">
  <form id="signin-form">
    <h1>PS5 Remote</h1>
    <p>Enter the API token to sign in. This device stays signed in.</p>
    <input type="text" name="username" value="ps5rmtctl" autocomplete="username" hidden>
    <input id="signin-token" type="password" name="password" placeholder="API token"
      autocomplete="current-password" autocapitalize="off" spellcheck="false" required>
    <button class="sys" id="signin-submit" type="submit">Sign in</button>
    <p id="signin-error" role="alert"></p>
  </form>
</div>

<script>
(function () {
  // Earlier versions cached the raw token here. Sign-in is a cookie now.
  try { localStorage.removeItem('ps5token'); } catch (_) {}

  const dot = document.getElementById('dot');
  const stat = document.getElementById('stat');
  const linkBtn = document.getElementById('link');
  const fb = document.getElementById('feedback');
  let linked = false, busy = false, signedOut = false, fbTimer;

  // Prettier glyphs for the center flash.
  const GLYPH = { CROSS:'✕', CIRCLE:'○', SQUARE:'□', TRIANGLE:'△',
                  UP:'▲', DOWN:'▼', LEFT:'◀', RIGHT:'▶', PS:'PS' };
  function flash(name) {
    fb.textContent = GLYPH[name] || name;
    fb.classList.add('show');
    clearTimeout(fbTimer);
    fbTimer = setTimeout(() => fb.classList.remove('show'), 220);
  }

  // --- websocket with auto-reconnect ---
  let ws = null, reconnectTimer = null, pollTimer = null;
  function wsUrl() {
    const proto = location.protocol === 'https:' ? 'wss' : 'ws';
    return `${proto}://${location.host}/ws`;
  }
  function connect() {
    if (signedOut) return;
    if (ws && (ws.readyState === 0 || ws.readyState === 1)) return;  // already connecting/open
    ws = new WebSocket(wsUrl());
    ws.onopen = () => { stat.textContent = 'connected'; refreshStatus(); };
    ws.onclose = () => {
      dot.className = '';
      if (signedOut) return;
      if (document.hidden) { stat.textContent = 'paused'; return; }  // we dropped it on purpose
      stat.textContent = 'reconnecting…'; releaseAll(); scheduleReconnect();
      refreshStatus();   // surfaces a rejected token instead of "reconnecting" forever
    };
    ws.onerror = () => { try { ws.close(); } catch (_) {} };
    ws.onmessage = (e) => { try {
      const m = JSON.parse(e.data);
      if (m.error) stat.textContent = '⚠ ' + m.error;
      else if (m.linking && !busy) stat.textContent = 'linking…';
      else if (m.linked) refreshStatus();
    } catch(_){} };
  }
  function scheduleReconnect() { clearTimeout(reconnectTimer); reconnectTimer = setTimeout(connect, 1200); }
  function send(obj) { if (ws && ws.readyState === 1) ws.send(JSON.stringify(obj)); }

  // --- status polling ---
  async function refreshStatus() {
    try {
      const r = await fetch('/api/status');
      if (r.status === 401) { showSignIn(); return; }
      const s = await r.json();
      linked = !!s.session_ready;
      dot.className = s.on ? 'on' : 'off';
      if (!busy) {                          // don't clobber the in-flight state
        linkBtn.textContent = linked ? 'Unlink' : 'Link';
        linkBtn.classList.toggle('linked', linked);
        if (s.linking) stat.textContent = 'linking…';
        else if (s.reachable === false) stat.textContent = 'console unreachable';
        else {
          const base = s.on ? (s.app ? s.app : (s.status || 'on')) : 'rest mode';
          stat.textContent = base + (s.on ? (linked ? ' · linked' : ' · idle') : '');
        }
      }
    } catch (_) {}
  }

  // --- resource-friendly lifecycle ---
  // While the page is hidden (phone locked, tab backgrounded) we drop the socket
  // and stop polling so nothing runs in the background; on return we revive
  // instantly. The poll also resurrects a socket that died silently on the wire.
  function poll() {
    if (document.hidden) return;
    refreshStatus();
    if (!ws || ws.readyState > 1) connect();   // CLOSING(2)/CLOSED(3) -> reconnect now
  }
  function startPolling() { if (!pollTimer) pollTimer = setInterval(poll, 5000); }
  function stopPolling() { clearInterval(pollTimer); pollTimer = null; }
  function goOnline() { if (signedOut) return; clearTimeout(reconnectTimer); connect(); refreshStatus(); startPolling(); }
  function goOffline() {
    if (signedOut) return;
    releaseAll();                 // release held inputs while the socket is still open
    stopPolling();
    clearTimeout(reconnectTimer);
    if (ws) { try { ws.close(); } catch (_) {} }   // onclose sees document.hidden -> no reconnect
    stat.textContent = 'paused';
  }

  // --- d-pad menu auto-repeat ---
  // The console only scrolls a menu on a fresh button down-edge, so a held key
  // is a single move. We synthesize repeats client-side (release+press on a
  // timer) for the directional buttons only — face/system buttons stay single-fire.
  const REPEAT = new Set(['UP', 'DOWN', 'LEFT', 'RIGHT']);
  const REPEAT_DELAY = 350, REPEAT_RATE = 110;
  const repeatTimers = {};
  function startRepeat(btn) {
    if (!REPEAT.has(btn) || repeatTimers[btn]) return;
    const to = setTimeout(() => {
      const iv = setInterval(() => {
        send({ action: 'release', button: btn });
        send({ action: 'press', button: btn });
      }, REPEAT_RATE);
      repeatTimers[btn] = { iv };
    }, REPEAT_DELAY);
    repeatTimers[btn] = { to };
  }
  function stopRepeat(btn) {
    const t = repeatTimers[btn];
    if (!t) return;
    if (t.to) clearTimeout(t.to);
    if (t.iv) clearInterval(t.iv);
    delete repeatTimers[btn];
  }

  // --- button press/release wiring ---
  function bind(el) {
    const btn = el.dataset.btn;
    let down = false;
    const press = (ev) => { ev.preventDefault(); if (down) return; down = true; el.classList.add('active');
      if (navigator.vibrate) navigator.vibrate(8); flash(btn); send({ action: 'press', button: btn }); startRepeat(btn); };
    const release = () => { if (!down) return; down = false; stopRepeat(btn); el.classList.remove('active'); send({ action: 'release', button: btn }); };
    el.addEventListener('pointerdown', press);
    el.addEventListener('pointerup', release);
    el.addEventListener('pointerleave', release);
    el.addEventListener('pointercancel', release);
    el.addEventListener('contextmenu', (e) => e.preventDefault());
  }
  document.querySelectorAll('.btn[data-btn]').forEach(bind);

  // --- analog sticks (touch drag + WASD/IJKL) ---
  function moveNub(side, x, y) {
    const pad = document.querySelector('.stick[data-stick="' + side + '"]');
    if (!pad) return;
    const nub = pad.querySelector('.nub');
    const R = pad.clientWidth / 2 - nub.clientWidth / 2;
    nub.style.transform = 'translate(calc(-50% + ' + (x * R) + 'px), calc(-50% + ' + (y * R) + 'px))';
  }
  const stickDeflected = { left: false, right: false };
  function sendStick(side, x, y) {
    moveNub(side, x, y);
    stickDeflected[side] = x !== 0 || y !== 0;
    send({ action: 'stick', stick: side, x: +x.toFixed(3), y: +y.toFixed(3) });
  }
  function bindStick(el) {
    const side = el.dataset.stick;
    let active = false, pid = null, cx = 0, cy = 0, R = 1, last = 0;
    const begin = (e) => {
      active = true; pid = e.pointerId;
      try { el.setPointerCapture(pid); } catch (_) {}
      el.classList.add('active');
      const r = el.getBoundingClientRect();
      cx = r.left + r.width / 2; cy = r.top + r.height / 2; R = r.width / 2;
      drag(e);
    };
    const drag = (e) => {
      if (!active) return;
      const dx = e.clientX - cx, dy = e.clientY - cy;
      const dist = Math.hypot(dx, dy), m = Math.min(dist, R), a = Math.atan2(dy, dx);
      const x = dist ? Math.cos(a) * m / R : 0, y = dist ? Math.sin(a) * m / R : 0;
      const now = (window.performance && performance.now) ? performance.now() : Date.now();
      if (now - last > 33) { last = now; sendStick(side, x, y); } else { moveNub(side, x, y); }
    };
    const end = () => {
      if (!active) return;
      active = false; el.classList.remove('active');
      try { el.releasePointerCapture(pid); } catch (_) {}
      sendStick(side, 0, 0);
    };
    el.addEventListener('pointerdown', (e) => { e.preventDefault(); begin(e); });
    el.addEventListener('pointermove', drag);
    el.addEventListener('pointerup', end);
    el.addEventListener('pointercancel', end);
    el.addEventListener('contextmenu', (e) => e.preventDefault());
  }
  document.querySelectorAll('.stick[data-stick]').forEach(bindStick);

  const STICK_KEYS = {
    w: ['left', 'y', -1], s: ['left', 'y', 1], a: ['left', 'x', -1], d: ['left', 'x', 1],
    i: ['right', 'y', -1], k: ['right', 'y', 1], j: ['right', 'x', -1], l: ['right', 'x', 1],
  };
  const stickHeld = new Set();
  function recomputeStick(side) {
    let x = 0, y = 0;
    stickHeld.forEach((key) => {
      const m = STICK_KEYS[key];
      if (m && m[0] === side) { if (m[1] === 'x') x += m[2]; else y += m[2]; }
    });
    x = Math.max(-1, Math.min(1, x)); y = Math.max(-1, Math.min(1, y));
    sendStick(side, x, y);
  }

  // --- physical keyboard control (press/release, so holds repeat) ---
  const KEYMAP = {
    ArrowUp: 'UP', ArrowDown: 'DOWN', ArrowLeft: 'LEFT', ArrowRight: 'RIGHT',
    Enter: 'CROSS', Backspace: 'CIRCLE', Tab: 'PS',
  };
  const held = new Set();
  const btnEl = (name) => document.querySelector('.btn[data-btn="' + name + '"]');
  window.addEventListener('keydown', (e) => {
    if (signedOut) return;              // typing in the sign-in form
    const sk = STICK_KEYS[e.key.toLowerCase()];
    if (sk) {
      e.preventDefault();
      if (e.repeat || stickHeld.has(e.key.toLowerCase())) return;
      stickHeld.add(e.key.toLowerCase());
      recomputeStick(sk[0]);
      return;
    }
    const b = KEYMAP[e.key];
    if (!b) return;
    e.preventDefault();                 // stop Backspace=back, arrows=scroll
    if (e.repeat || held.has(e.key)) return;   // OS key-repeat ignored; our timer drives it
    held.add(e.key);
    const el = btnEl(b); if (el) el.classList.add('active');
    flash(b);
    send({ action: 'press', button: b });
    startRepeat(b);
  });
  window.addEventListener('keyup', (e) => {
    if (signedOut) return;
    const stickKey = e.key.toLowerCase();
    const sk = STICK_KEYS[stickKey];
    if (sk) {
      e.preventDefault();
      if (stickHeld.delete(stickKey)) recomputeStick(sk[0]);
      return;
    }
    const b = KEYMAP[e.key];
    if (!b) return;
    e.preventDefault();
    held.delete(e.key);
    stopRepeat(b);
    const el = btnEl(b); if (el) el.classList.remove('active');
    send({ action: 'release', button: b });
  });

  // POST a control endpoint and return the parsed JSON (throws on HTTP/app error).
  async function api(path) {
    const r = await fetch(path, { method: 'POST' });
    if (r.status === 401) { showSignIn(); throw new Error('signed out'); }
    const j = await r.json().catch(() => ({}));
    if (!r.ok || j.error) throw new Error(j.error || ('HTTP ' + r.status));
    return j;
  }

  const wakeBtn = document.getElementById('wake');
  let wakeBusy = false;
  wakeBtn.addEventListener('click', async () => {
    if (wakeBusy) return;
    wakeBusy = true; wakeBtn.disabled = true; stat.textContent = 'waking…';
    try { await api('/api/wake'); }
    catch (e) { stat.textContent = '⚠ ' + e.message; }
    finally { wakeBusy = false; wakeBtn.disabled = false; refreshStatus(); }
  });

  // Link/Unlink: awaits the real result, shows progress, can't be spam-clicked.
  async function setLink(doConnect) {
    if (busy) return;
    busy = true;
    linkBtn.disabled = true;
    linkBtn.classList.add('busy');
    linkBtn.textContent = doConnect ? 'Linking…' : 'Unlinking…';
    stat.textContent = doConnect ? 'linking…' : 'unlinking…';
    try {
      await api(doConnect ? '/api/connect' : '/api/disconnect');
    } catch (e) {
      stat.textContent = '⚠ ' + e.message;
    } finally {
      busy = false;
      linkBtn.disabled = false;
      linkBtn.classList.remove('busy');
      refreshStatus();
    }
  }
  linkBtn.addEventListener('click', () => setLink(!linked));

  // --- sign-in ---
  const signin = document.getElementById('signin');
  const signinToken = document.getElementById('signin-token');
  const signinError = document.getElementById('signin-error');
  const signinSubmit = document.getElementById('signin-submit');
  function showSignIn() {
    if (signedOut) return;
    releaseAll();
    signedOut = true;
    stopPolling();
    clearTimeout(reconnectTimer);
    if (ws) { try { ws.close(); } catch (_) {} }
    dot.className = '';
    stat.textContent = 'signed out';
    signin.classList.add('show');
    signinToken.focus();
  }
  document.getElementById('signin-form').addEventListener('submit', async (e) => {
    e.preventDefault();
    signinSubmit.disabled = true;
    signinError.textContent = '';
    try {
      const r = await fetch('/api/login', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ token: signinToken.value }),
      });
      if (r.ok) {
        signinToken.value = '';
        signedOut = false;
        signin.classList.remove('show');
        goOnline();
      } else if (r.status === 429) {
        const wait = parseInt(r.headers.get('Retry-After'), 10);
        signinError.textContent = 'Too many attempts. Try again in ' +
          (wait > 60 ? Math.ceil(wait / 60) + ' min.' : (wait || 60) + ' s.');
      } else {
        signinError.textContent = r.status === 401 ? 'That token is not valid.' : 'Sign-in failed (HTTP ' + r.status + ').';
      }
    } catch (_) {
      signinError.textContent = 'Cannot reach the server.';
    } finally {
      signinSubmit.disabled = false;
    }
  });
  document.getElementById('logout').addEventListener('click', async () => {
    releaseAll();
    try { await fetch('/api/logout', { method: 'POST' }); } catch (_) {}
    showSignIn();
  });

  // Safety: if the page is hidden/blurred or the socket drops mid-press, make
  // sure nothing stays held down (or a stick stays deflected) on the console.
  function releaseAll() {
    Object.keys(repeatTimers).forEach(stopRepeat);
    held.forEach((key) => {
      const b = KEYMAP[key];
      if (b) { const el = btnEl(b); if (el) el.classList.remove('active'); send({ action: 'release', button: b }); }
    });
    held.clear();
    document.querySelectorAll('.btn.active').forEach((el) => {
      el.classList.remove('active');
      if (el.dataset.btn) send({ action: 'release', button: el.dataset.btn });
    });
    stickHeld.clear();
    document.querySelectorAll('.stick.active').forEach((el) => el.classList.remove('active'));
    // Only recenter a stick that is actually deflected: an idle page must send
    // nothing, or losing focus would count as input and wake/link the console.
    ['left', 'right'].forEach((side) => { if (stickDeflected[side]) sendStick(side, 0, 0); });
  }
  window.addEventListener('blur', releaseAll);   // lost focus but still visible: just let go of inputs
  window.addEventListener('focus', goOnline);     // refocused: make sure we're live again
  document.addEventListener('visibilitychange', () => { if (document.hidden) goOffline(); else goOnline(); });
  window.addEventListener('pageshow', goOnline);  // bfcache restore (back/forward, PWA resume)

  // Register the service worker only in a secure context (HTTPS / localhost),
  // e.g. behind Tailscale Serve. Over plain HTTP this is a no-op.
  if ('serviceWorker' in navigator && window.isSecureContext) {
    navigator.serviceWorker.register('/sw.js').catch(() => {});
  }

  goOnline();
})();
</script>
</body>
</html>
"""
