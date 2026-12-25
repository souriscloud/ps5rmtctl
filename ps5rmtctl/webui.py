"""The touch web UI served at ``/``.

Single self-contained HTML page: no build step, no external assets. Talks to the
daemon over a WebSocket using press/release pairs so buttons feel like a real
controller (hold to repeat-scroll, quick tap to select). Sign-in sets an HttpOnly
cookie, so the page itself never stores the API token. Browser storage holds only
the chosen layout and the user's saved shortcuts.

Remote Play carries controller input only, so the media row sends ordinary
controller buttons. There is no volume, TV power or dedicated media key to send.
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
<link rel="apple-touch-icon" href="/icon-180.png">
<link rel="icon" href="/icon.svg">
<title>PS5 Remote</title>
<script>
  // Pick the layout before first paint so the page doesn't flash the wrong one.
  (function () {
    var mode = null;
    try { mode = localStorage.getItem('ps5rmtctl.mode'); } catch (_) {}
    if (mode !== 'remote' && mode !== 'pad') {
      var coarse = window.matchMedia && matchMedia('(pointer:coarse)').matches;
      mode = coarse && Math.min(screen.width, screen.height) < 700 ? 'remote' : 'pad';
    }
    document.documentElement.dataset.mode = mode;
  })();
</script>
<style>
  :root {
    --bg0:#07070c; --bg1:#0d0d16;
    --glass:rgba(255,255,255,0.045); --glass-brd:rgba(255,255,255,0.09);
    --txt:#eef0f7; --muted:#8d92a8;
    --accent:#3b82f6; --accent2:#7c5cff;
    --ok:#34d399; --bad:#fb7185; --warn:#fbbf24;
    --tri:#46e0a8; --cir:#ff6b7d; --sqr:#ef72d2; --cro:#7aa6ff;
    --r:18px;
  }
  * { box-sizing:border-box; -webkit-tap-highlight-color:transparent;
      -webkit-user-select:none; user-select:none; -webkit-touch-callout:none; }
  html { touch-action:manipulation; -webkit-text-size-adjust:100%; text-size-adjust:100%; }
  html,body { margin:0; min-height:100%; }
  input { -webkit-user-select:text; user-select:text; }
  button { font-family:inherit; }
  [hidden] { display:none !important; }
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
    padding:calc(env(safe-area-inset-top) + 10px) calc(env(safe-area-inset-right) + 14px)
      calc(env(safe-area-inset-bottom) + 12px) calc(env(safe-area-inset-left) + 14px);
  }
  .wrap { width:100%; max-width:470px; flex:1; display:flex; flex-direction:column; gap:10px;
    animation:rise .5s cubic-bezier(.2,.8,.2,1) both; }
  @keyframes rise { from { opacity:0; transform:translateY(14px) scale(.98); } }

  header { display:flex; align-items:center; gap:10px; }
  .brand { font-weight:800; letter-spacing:.04em; font-size:15px; white-space:nowrap;
    background:linear-gradient(90deg,#fff,#c7d2fe); -webkit-background-clip:text;
    background-clip:text; color:transparent; }
  .brand b { font-weight:800; }
  .modes { margin-left:auto; display:flex; padding:3px; border-radius:12px;
    background:var(--glass); border:1px solid var(--glass-brd); }
  .modes button { appearance:none; border:0; background:transparent; color:var(--muted);
    min-height:32px; padding:0 12px; border-radius:9px; font-size:12.5px; font-weight:700; cursor:pointer; }
  .modes button[aria-pressed="true"] { color:#fff;
    background:linear-gradient(165deg,var(--accent),var(--accent2)); }

  .statusbar { position:relative; overflow:hidden; display:flex; align-items:center; gap:9px;
    min-height:40px; padding:8px 12px; border-radius:13px; background:var(--glass);
    border:1px solid var(--glass-brd); }
  #dot { width:10px; height:10px; border-radius:50%; background:#6b7080; flex:0 0 auto;
    transition:background .25s, box-shadow .25s; }
  .statusbar[data-state="ready"] #dot { background:var(--ok); box-shadow:0 0 10px 1px rgba(52,211,153,.7); }
  .statusbar[data-state="idle"] #dot { background:#a5b4fc; }
  .statusbar[data-state="waking"] #dot,
  .statusbar[data-state="linking"] #dot { background:var(--warn); animation:pulse 1s ease-in-out infinite; }
  .statusbar[data-state="offline"] #dot,
  .statusbar[data-state="auth"] #dot { background:var(--bad); box-shadow:0 0 10px 1px rgba(251,113,133,.6); }
  @keyframes pulse { 50% { opacity:.35; } }
  #stat { flex:1; min-width:0; font-size:13px; font-weight:600; overflow:hidden;
    text-overflow:ellipsis; white-space:nowrap; }
  #sent { flex:0 0 auto; max-width:45%; overflow:hidden; text-overflow:ellipsis; white-space:nowrap;
    font-size:12px; font-weight:700; color:var(--muted); opacity:0; transition:opacity .15s; }
  #sent.show { opacity:1; }
  #sent.ok { color:var(--ok); } #sent.bad { color:var(--bad); } #sent.wait { color:var(--warn); }
  .progress { position:absolute; left:0; right:0; bottom:0; height:3px; display:none; }
  .progress i { display:block; height:100%; width:0; background:var(--warn); transition:width .5s linear; }
  .statusbar[data-state="waking"] .progress,
  .statusbar[data-state="linking"] .progress { display:block; }
  .statusbar[data-state="linking"] .progress i { width:35% !important; transition:none;
    animation:slide 1.1s ease-in-out infinite alternate; }
  @keyframes slide { from { margin-left:0; } to { margin-left:65%; } }

  #menu-btn { appearance:none; flex:0 0 auto; width:40px; height:40px; border-radius:12px; cursor:pointer;
    color:var(--txt); background:var(--glass); border:1px solid var(--glass-brd);
    display:flex; align-items:center; justify-content:center; }
  #menu-btn svg { width:19px; height:19px; }

  /* why linking failed, and what to do about it */
  .alert { display:flex; flex-direction:column; gap:9px; padding:11px 12px; border-radius:13px;
    background:rgba(251,113,133,.1); border:1px solid rgba(251,113,133,.42); }
  .alert p { margin:0; font-size:13px; line-height:1.4; font-weight:600; }
  .alert div { display:flex; gap:8px; }
  .alert button { flex:1; min-height:40px; border-radius:10px; cursor:pointer; padding:0 10px;
    font-size:13px; font-weight:700; color:var(--txt); background:rgba(255,255,255,.08); border:1px solid var(--glass-brd); }
  .alert button.primary { color:#fff; border-color:transparent; background:linear-gradient(165deg,var(--accent),var(--accent2)); }

  .actions { display:flex; gap:10px; }
  .sys { flex:1; min-height:40px; appearance:none; cursor:pointer; color:var(--txt);
    background:var(--glass); border:1px solid var(--glass-brd); border-radius:14px;
    padding:8px 10px; font-size:13.5px; font-weight:600; letter-spacing:.02em;
    backdrop-filter:blur(10px); -webkit-backdrop-filter:blur(10px);
    transition:transform .12s, background .18s, border-color .18s, box-shadow .18s; }
  .sys:hover { border-color:rgba(255,255,255,0.18); }
  .sys:active { transform:scale(.97); }
  .sys:disabled { opacity:.5; cursor:default; }
  .sys.busy { background:linear-gradient(165deg,var(--accent),var(--accent2)); border-color:transparent; }
  #link.linked { background:linear-gradient(165deg,var(--accent),var(--accent2)); border-color:transparent;
    box-shadow:0 6px 22px rgba(59,130,246,.35); }

  .controls { flex:1; display:flex; flex-direction:column; gap:clamp(8px,1.8dvh,16px); }

  /* flash band: the empty space between Link/Wake and the clusters */
  .flash { flex:1; min-height:clamp(0px,13dvh - 70px,108px);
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
    grid-template-columns:repeat(3, clamp(30px,min(11.5vw,5.8dvh),62px));
    grid-template-rows:repeat(3, clamp(30px,min(11.5vw,5.8dvh),62px)); }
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
  .sticks { display:flex; align-items:center; gap:14px; }
  .stick { position:relative; flex:1; max-width:clamp(72px,min(30vw,13dvh),138px); aspect-ratio:1/1;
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

  .clicks { display:flex; flex-direction:column; justify-content:center; gap:9px; flex:0 0 auto; }
  .clicks .btn { width:46px; height:40px; border-radius:12px; font-size:12.5px; }

  .hint { display:none; text-align:center; color:var(--muted); font-size:11.5px; letter-spacing:.02em; }
  html[data-mode="remote"] .hint { display:none !important; }
  .hint kbd { font:inherit; padding:1px 6px; border-radius:6px; background:var(--glass);
    border:1px solid var(--glass-brd); }
  @media (hover:hover) and (pointer:fine) { .hint { display:block; } }

  /* TV remote */
  .tv { display:none; flex:1; flex-direction:column; gap:10px; min-height:0; }
  html[data-mode="remote"] .tv { display:flex; }
  html[data-mode="remote"] .controls { display:none; }
  /* Gamepad is tall: keep shortcuts above it instead of below the fold. */
  html:not([data-mode="remote"]) .controls { order:1; }
  /* The ring takes whatever height is left on screen, so everything fits on short phones. */
  .ringbox { flex:1 1 0; min-height:150px; container-type:size;
    display:flex; align-items:center; justify-content:center; }
  .ring { position:relative; flex:0 0 auto; aspect-ratio:1/1; border-radius:50%; overflow:hidden;
    width:min(100cqw, 100cqh, 420px);
    border:1px solid var(--glass-brd);
    background:
      linear-gradient(45deg, transparent calc(50% - .5px), rgba(255,255,255,.1) 50%, transparent calc(50% + .5px)),
      linear-gradient(-45deg, transparent calc(50% - .5px), rgba(255,255,255,.1) 50%, transparent calc(50% + .5px)),
      radial-gradient(120% 120% at 50% 25%, rgba(255,255,255,.1), rgba(255,255,255,.02));
    box-shadow:inset 0 2px 18px rgba(0,0,0,.55), 0 10px 28px rgba(0,0,0,.4); }
  .ring .btn.w { position:absolute; border:0; border-radius:0; background:transparent; box-shadow:none;
    color:#e7eaf6; font-size:clamp(20px,6vw,28px); padding:7%; backdrop-filter:none; -webkit-backdrop-filter:none; }
  .ring .btn.w:active, .ring .btn.w.active { transform:none; box-shadow:none;
    background:linear-gradient(165deg,var(--accent),var(--accent2)); }
  .ring .up { left:0; right:0; top:0; height:50%; align-items:flex-start; clip-path:polygon(0 0,100% 0,50% 100%); }
  .ring .down { left:0; right:0; bottom:0; height:50%; align-items:flex-end; clip-path:polygon(50% 0,100% 100%,0 100%); }
  .ring .left { left:0; top:0; bottom:0; width:50%; justify-content:flex-start; clip-path:polygon(0 0,100% 50%,0 100%); }
  .ring .right { right:0; top:0; bottom:0; width:50%; justify-content:flex-end; clip-path:polygon(0 50%,100% 0,100% 100%); }
  .ring .ok { position:absolute; z-index:1; left:30%; top:30%; width:40%; height:40%; border-radius:50%;
    font-size:clamp(20px,6vw,28px); letter-spacing:.04em; }
  .nav, .media { display:grid; gap:7px; }
  .nav { grid-template-columns:repeat(4,1fr); }
  .media { grid-template-columns:repeat(5,1fr); }
  .nav .btn, .media .btn { min-height:50px; border-radius:13px; flex-direction:column; gap:2px;
    font-size:11.5px; padding:3px 2px; line-height:1.1; }
  .btn, .palette button, .seq button { font-variant-emoji:text; }
  .nav .btn b, .media .btn b { font-size:17px; line-height:1; }
  .media-note { margin:0; text-align:center; color:var(--muted); font-size:11px; line-height:1.25; }
  /* Short phones (iPhone SE with browser bars): trim so nothing falls below the fold. */
  @media (max-height:620px) {
    .wrap, .tv { gap:7px; }
    .media-note { display:none; }
    .ringbox { min-height:120px; }
    .nav .btn, .media .btn { min-height:44px; }
    .chip, .sys { min-height:36px; }
    .shoulders .btn, .system .btn { height:38px; }
    .controls { gap:7px; }
    .flash { flex:0 0 0; min-height:0; height:0; }
    .well { padding:5px; border-radius:22px; }
    .clicks { flex-direction:row; }
    .clicks .btn { width:42px; }
    /* one swipeable row, so the gamepad stays above the fold */
    html:not([data-mode="remote"]) .shortcuts { flex-wrap:nowrap; overflow-x:auto; scrollbar-width:none; }
    html:not([data-mode="remote"]) .chip { flex:0 0 auto; }
  }
  @media (max-width:350px) { .brand { display:none; } .modes { margin-left:0; margin-right:auto; } }

  /* shortcuts */
  .shortcuts { display:flex; flex-wrap:wrap; gap:7px; padding:1px; }
  .chip { flex:1 1 auto; appearance:none; cursor:pointer; min-height:42px; max-width:170px; padding:0 13px;
    overflow:hidden; text-overflow:ellipsis; white-space:nowrap; color:var(--txt); font-size:13px; font-weight:700;
    border-radius:12px; background:var(--glass); border:1px solid var(--glass-brd); }
  .chip.primary { border-color:transparent; background:linear-gradient(165deg,var(--accent),var(--accent2)); color:#fff; }
  .chip.editing { border-color:var(--warn); color:var(--warn); }
  .chip:active { transform:scale(.97); }
  .runbar { display:flex; align-items:center; gap:10px; min-height:42px; padding:0 6px 0 12px; border-radius:12px;
    background:rgba(251,191,36,.12); border:1px solid rgba(251,191,36,.4); }
  #run-label { flex:1; min-width:0; overflow:hidden; text-overflow:ellipsis; white-space:nowrap;
    font-size:13px; font-weight:700; }
  #run-cancel { flex:0 0 auto; min-height:34px; padding:0 14px; border-radius:9px; border:0; cursor:pointer;
    font-size:13px; font-weight:800; color:#1b1405; background:var(--warn); }

  /* overlays */
  .overlay { position:fixed; inset:0; z-index:10; display:none; align-items:center; justify-content:center;
    overflow-y:auto; background:var(--bg0);
    padding:calc(env(safe-area-inset-top) + 20px) calc(env(safe-area-inset-right) + 20px)
      calc(env(safe-area-inset-bottom) + 20px) calc(env(safe-area-inset-left) + 20px); }
  .overlay.show { display:flex; }
  #confirm { z-index:12; background:rgba(7,7,12,.86); backdrop-filter:blur(8px); -webkit-backdrop-filter:blur(8px); }
  #signin { z-index:14; }
  #signin form, .sheet { width:100%; max-width:360px; margin:auto; display:flex; flex-direction:column; gap:12px; }
  #signin img { width:58px; height:58px; border-radius:15px; }
  #signin h1, .sheet h2 { margin:0; font-size:21px; }
  #signin p { margin:0; color:var(--muted); font-size:13.5px; line-height:1.4; }
  .overlay input[type="password"], .overlay input[type="text"] { width:100%; min-height:48px; padding:12px 14px;
    border-radius:13px; font-size:16px; color:var(--txt); background:var(--glass); border:1px solid var(--glass-brd); }
  .overlay input:focus-visible, .overlay button:focus-visible { outline:2px solid var(--accent); outline-offset:2px; }
  .field { position:relative; }
  .field input { padding-right:68px !important; }
  #signin-toggle { position:absolute; right:5px; top:5px; bottom:5px; padding:0 11px; border:0; border-radius:9px;
    cursor:pointer; color:var(--muted); background:transparent; font-size:12.5px; font-weight:700; }
  #signin-submit { min-height:48px; flex:none; color:#fff; border-color:transparent;
    background:linear-gradient(165deg,var(--accent),var(--accent2)); }
  #signin-error { color:var(--bad); min-height:1.2em; }

  .seq { display:flex; flex-wrap:wrap; align-content:flex-start; gap:5px; min-height:64px; max-height:112px;
    overflow-y:auto; padding:8px; border-radius:12px; background:var(--glass); border:1px solid var(--glass-brd); }
  .seq button { appearance:none; border:0; min-height:32px; padding:4px 9px; border-radius:8px; cursor:pointer;
    color:var(--txt); font-size:12px; font-weight:700; background:rgba(255,255,255,.1); }
  .seq button:active { background:var(--bad); color:#1b0509; }
  .seq em { color:var(--muted); font-size:12.5px; font-style:normal; }
  .count { color:var(--muted); font-size:12px; text-align:right; }
  .palette { display:grid; grid-template-columns:repeat(5,1fr); gap:6px; }
  .palette button { min-height:42px; padding:0 2px; border-radius:10px; cursor:pointer; color:var(--txt);
    font-size:12px; font-weight:700; background:var(--glass); border:1px solid var(--glass-brd); }
  .palette button:active { background:var(--accent); }
  .sheet-actions { display:flex; gap:8px; }
  #sc-delete { color:var(--bad); }
  #sc-save { color:#fff; border-color:transparent; background:linear-gradient(165deg,var(--accent),var(--accent2)); }

  /* menu and confirmation sheets */
  .sheet p { margin:0; color:var(--muted); font-size:14px; line-height:1.45; }
  .row { display:flex; align-items:center; justify-content:space-between; gap:14px; min-height:52px; padding:8px 14px;
    border-radius:14px; background:var(--glass); border:1px solid var(--glass-brd); font-size:14px; font-weight:600; }
  .row small { display:block; margin-top:2px; color:var(--muted); font-size:12px; font-weight:500; line-height:1.35; }
  .row input { appearance:none; -webkit-appearance:none; flex:0 0 auto; width:46px; height:28px; margin:0; cursor:pointer;
    border-radius:14px; background:rgba(255,255,255,.16); position:relative; transition:background .16s; }
  .row input::after { content:""; position:absolute; left:3px; top:3px; width:22px; height:22px; border-radius:50%;
    background:#fff; transition:transform .16s; }
  .row input:checked { background:var(--accent); }
  .row input:checked::after { transform:translateX(18px); }
  .sheet .sys { min-height:46px; }
  .danger { color:var(--bad); }
  #confirm-ok { color:#fff; border-color:transparent; background:linear-gradient(165deg,var(--accent),var(--accent2)); }

  /* text entry: shown while the console's on-screen keyboard is open */
  .typebar { position:fixed; z-index:6; left:0; right:0; bottom:0; display:none; gap:8px; align-items:center;
    padding:10px calc(env(safe-area-inset-right) + 12px) calc(env(safe-area-inset-bottom) + 10px)
      calc(env(safe-area-inset-left) + 12px);
    background:rgba(7,7,12,.94); border-top:1px solid var(--glass-brd);
    backdrop-filter:blur(14px); -webkit-backdrop-filter:blur(14px); }
  .typebar.show { display:flex; }
  .typebar input { flex:1; min-width:0; min-height:46px; padding:10px 13px; border-radius:12px; font-size:16px;
    color:var(--txt); background:var(--glass); border:1px solid var(--accent); }
  .typebar input:focus-visible { outline:2px solid var(--accent); outline-offset:1px; }
  .typebar button { flex:0 0 auto; min-height:46px; padding:0 14px; border-radius:12px; cursor:pointer;
    font-size:14px; font-weight:800; color:var(--txt); background:var(--glass); border:1px solid var(--glass-brd); }
  #type-send { color:#fff; border-color:transparent; background:linear-gradient(165deg,var(--accent),var(--accent2)); }
  .addtext { display:flex; gap:6px; }
  .addtext input { flex:1; min-width:0; }
  .addtext button { flex:0 0 auto; min-height:48px; padding:0 13px; border-radius:13px; cursor:pointer;
    color:var(--txt); font-size:13px; font-weight:700; background:var(--glass); border:1px solid var(--glass-brd); }

  /* phone on its side: two hands, everything on one screen */
  @media (orientation:landscape) and (max-height:520px) {
    .wrap { max-width:940px; display:grid; gap:8px 12px; align-content:start;
      grid-template-columns:auto minmax(0,1fr) minmax(0,1fr);
      grid-template-areas:"head stat act" "alert alert alert" "main main main" "cuts cuts cuts"; }
    header { grid-area:head; } .brand { display:none; }
    .modes { margin-left:0; }
    .statusbar { grid-area:stat; } .actions { grid-area:act; } .alert { grid-area:alert; }
    .shortcuts, .runbar { grid-area:cuts; }
    .hint { display:none; }
    .controls, html[data-mode="remote"] .tv { grid-area:main; min-height:calc(100dvh - 84px); }
    .controls { display:grid; gap:8px 18px; align-items:center; justify-items:center;
      grid-template-columns:auto minmax(0,1fr) auto; grid-template-rows:auto 1fr auto;
      grid-template-areas:"sh sh sh" "dpad sticks faces" "sys sys sys"; }
    .controls .flash { display:none; }
    .controls .main { display:contents; }
    .shoulders { grid-area:sh; width:100%; } .shoulders .btn { height:42px; }
    .system { grid-area:sys; width:100%; } .system .btn { height:42px; }
    .sticks { grid-area:sticks; width:100%; justify-content:center; }
    .stick { max-width:min(18vw,36dvh); }
    .cluster { grid-template-columns:repeat(3,min(13.5dvh,60px)); grid-template-rows:repeat(3,min(13.5dvh,60px)); gap:6px; }
    html[data-mode="remote"] .tv { display:grid; gap:10px 22px; grid-template-columns:minmax(0,1fr) minmax(0,1.15fr);
      grid-template-rows:1fr 1fr; }
    .ringbox { grid-row:1 / 3; min-height:0; align-self:stretch; }
    .nav { align-self:end; } .media { align-self:start; }
    .nav .btn, .media .btn { min-height:64px; }
    .media-note { display:none; }
  }

  @media (prefers-reduced-motion:reduce) {
    *, *::before, *::after { animation-duration:.01ms !important; transition-duration:.01ms !important; }
  }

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
    <div class="modes" role="group" aria-label="Control layout">
      <button id="mode-remote" type="button" data-mode="remote">Remote</button>
      <button id="mode-pad" type="button" data-mode="pad">Gamepad</button>
    </div>
    <button id="menu-btn" type="button" aria-label="Settings" aria-haspopup="dialog">
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true">
        <path d="M4 7h9M19 7h1M4 17h1M11 17h9"/><circle cx="16" cy="7" r="2.6"/><circle cx="8" cy="17" r="2.6"/></svg>
    </button>
  </header>

  <div class="statusbar" id="statusbar" data-state="connecting">
    <span id="dot"></span><span id="stat" role="status">Connecting…</span>
    <span id="sent" aria-hidden="true"></span>
    <div class="progress" aria-hidden="true"><i id="progress"></i></div>
  </div>

  <div class="actions">
    <button class="sys" id="link">Link</button>
    <button class="sys" id="wake">Wake</button>
  </div>

  <div class="alert" id="alert" role="alert" hidden>
    <p id="alert-text"></p>
    <div>
      <button id="alert-retry" type="button">Try again</button>
      <button id="alert-reset" type="button">Reset link…</button>
      <button id="alert-close" type="button">Dismiss</button>
    </div>
  </div>

  <section class="tv" aria-label="TV remote">
    <div class="ringbox"><div class="ring">
      <button class="btn w up" data-btn="UP" aria-label="Up">▲</button>
      <button class="btn w left" data-btn="LEFT" aria-label="Left">◀︎</button>
      <button class="btn w right" data-btn="RIGHT" aria-label="Right">▶︎</button>
      <button class="btn w down" data-btn="DOWN" aria-label="Down">▼</button>
      <button class="btn ok" data-btn="CROSS" aria-label="OK (Cross)">OK</button>
    </div></div>
    <div class="nav">
      <button class="btn" data-btn="CIRCLE" aria-label="Back (Circle)"><b>○</b>Back</button>
      <button class="btn" id="home-btn" aria-label="Home (hold PS button)"><b>⌂</b>Home</button>
      <button class="btn" data-btn="PS" aria-label="Control center (PS button)"><b>PS</b>Menu</button>
      <button class="btn" data-btn="OPTIONS" aria-label="Options"><b>≡</b>Options</button>
    </div>
    <div class="media" role="group" aria-label="Media controls">
      <button class="btn" data-btn="L2" aria-label="L2, rewind in some apps"><b>◀︎◀︎</b>L2</button>
      <button class="btn" data-btn="L1" aria-label="L1, previous in some apps"><b>▮◀︎</b>L1</button>
      <button class="btn" data-btn="CROSS" aria-label="Cross, play or pause in most apps"><b>▶︎❚❚</b>✕</button>
      <button class="btn" data-btn="R1" aria-label="R1, next in some apps"><b>▶︎▮</b>R1</button>
      <button class="btn" data-btn="R2" aria-label="R2, fast-forward in some apps"><b>▶︎▶︎</b>R2</button>
    </div>
    <p class="media-note">Sends controller buttons, so results vary by app. No volume or TV power.</p>
  </section>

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
          <button class="btn l" data-btn="LEFT">◀︎</button>
          <span class="c"></span>
          <button class="btn r" data-btn="RIGHT">▶︎</button>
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
      <div class="clicks">
        <button class="btn" data-btn="L3" aria-label="L3 (press left stick)">L3</button>
        <button class="btn" data-btn="R3" aria-label="R3 (press right stick)">R3</button>
      </div>
      <div class="stick" data-stick="right"><div class="nub"></div><div class="lbl">R</div></div>
    </div>

    <div class="system">
      <button class="btn" data-btn="SHARE">Create</button>
      <button class="btn ps" data-btn="PS">PS</button>
      <button class="btn" data-btn="TOUCHPAD">Pad</button>
      <button class="btn" data-btn="OPTIONS">Options</button>
    </div>

    <div class="hint">
      <kbd>↑↓←→</kbd> d-pad · <kbd>WASD</kbd>/<kbd>IJKL</kbd> sticks · <kbd>↵</kbd>/<kbd>Space</kbd> ✕ · <kbd>⌫</kbd> ○ ·
      <kbd>C</kbd> □ · <kbd>V</kbd> △ · <kbd>1</kbd> <kbd>2</kbd> L1 L2 · <kbd>9</kbd> <kbd>0</kbd> R1 R2 ·
      <kbd>P</kbd> Options · <kbd>H</kbd> Home · <kbd>Tab</kbd> PS · <kbd>Esc</kbd> stop shortcut
    </div>
  </div>

  <div class="shortcuts" id="shortcuts" role="group" aria-label="Shortcuts"></div>
  <div class="runbar" id="runbar" hidden>
    <span id="run-label" role="status"></span>
    <button id="run-cancel" type="button">Cancel</button>
  </div>
</div>

<form class="typebar" id="typebar" aria-label="Type on the PS5">
  <input id="type-input" type="text" maxlength="256" placeholder="Type on PS5…" aria-label="Text for the PS5"
    autocomplete="off" autocapitalize="off" autocorrect="off" spellcheck="false" enterkeyhint="send">
  <button id="type-cancel" type="button" aria-label="Close the PS5 keyboard">✕</button>
  <button id="type-send" type="submit">Send</button>
</form>

<div id="signin" class="overlay">
  <form id="signin-form">
    <img src="/icon.svg" alt="">
    <h1>PS5 Remote</h1>
    <p id="signin-intro">Enter the API token to sign in. This device stays signed in.</p>
    <input type="text" name="username" value="ps5rmtctl" autocomplete="username" hidden>
    <div class="field">
      <input id="signin-token" type="password" name="password" placeholder="API token" aria-label="API token"
        autocomplete="current-password" autocapitalize="off" autocorrect="off" spellcheck="false" required>
      <button id="signin-toggle" type="button" aria-pressed="false">Show</button>
    </div>
    <button class="sys" id="signin-submit" type="submit">Sign in</button>
    <p id="signin-error" role="alert"></p>
  </form>
</div>

<div id="editor" class="overlay" role="dialog" aria-modal="true" aria-labelledby="sc-title">
  <div class="sheet">
    <h2 id="sc-title">New shortcut</h2>
    <input id="sc-name" type="text" maxlength="24" placeholder="Name" aria-label="Shortcut name"
      autocomplete="off" autocapitalize="sentences" spellcheck="false">
    <div class="seq" id="sc-seq" role="group" aria-label="Steps, tap one to remove it"></div>
    <div class="count" id="sc-count"></div>
    <div class="palette" id="sc-palette" role="group" aria-label="Add a step"></div>
    <div class="addtext">
      <input id="sc-text" type="text" maxlength="64" placeholder="Text to type, e.g. Netflix"
        aria-label="Text step" autocomplete="off" autocapitalize="off" spellcheck="false">
      <button id="sc-addtext" type="button">Add text</button>
    </div>
    <div class="sheet-actions">
      <button class="sys" id="sc-undo" type="button">Undo</button>
      <button class="sys" id="sc-clear" type="button">Clear</button>
      <button class="sys" id="sc-delete" type="button">Delete</button>
    </div>
    <div class="sheet-actions">
      <button class="sys" id="sc-close" type="button">Cancel</button>
      <button class="sys" id="sc-save" type="button">Save</button>
    </div>
  </div>
</div>

<div id="menu" class="overlay" role="dialog" aria-modal="true" aria-labelledby="menu-title">
  <div class="sheet">
    <h2 id="menu-title">Settings</h2>
    <p id="menu-info"></p>
    <label class="row" id="row-awake"><span>Keep screen on<small>While the remote is open. Uses more battery.</small></span>
      <input id="set-awake" type="checkbox" role="switch"></label>
    <label class="row" id="row-haptics"><span>Vibrate on press</span>
      <input id="set-haptics" type="checkbox" role="switch"></label>
    <button class="sys" id="menu-reset" type="button">Reset PS5 link…</button>
    <button class="sys danger" id="logout" type="button">Sign out</button>
    <button class="sys" id="menu-close" type="button">Done</button>
  </div>
</div>

<div id="confirm" class="overlay" role="alertdialog" aria-modal="true" aria-labelledby="confirm-title" aria-describedby="confirm-text">
  <div class="sheet">
    <h2 id="confirm-title"></h2>
    <p id="confirm-text"></p>
    <div class="sheet-actions">
      <button class="sys" id="confirm-cancel" type="button">Cancel</button>
      <button class="sys" id="confirm-ok" type="button"></button>
    </div>
  </div>
</div>

<script>
(function () {
  const $ = (id) => document.getElementById(id);
  const bar = $('statusbar'), stat = $('stat'), sentEl = $('sent'), progress = $('progress');
  const linkBtn = $('link'), wakeBtn = $('wake'), fb = $('feedback');

  // Layout and shortcuts are per-browser conveniences. Storage can be missing or
  // blocked (private mode), so the page must work without it.
  const PREFS = 'ps5rmtctl.';
  function prefGet(key) { try { return localStorage.getItem(PREFS + key); } catch (_) { return null; } }
  function prefSet(key, value) {
    try { localStorage.setItem(PREFS + key, value); return true; } catch (_) { return false; }
  }

  // Prettier glyphs for feedback.
  const GLYPH = { CROSS:'✕', CIRCLE:'○', SQUARE:'□', TRIANGLE:'△',
                  UP:'▲', DOWN:'▼', LEFT:'◀︎', RIGHT:'▶︎', PS:'PS', OPTIONS:'Options',
                  SHARE:'Create', TOUCHPAD:'Pad', HOME:'Home', WAIT:'Wait 1s' };
  const TEXT_STEP = 'TEXT:';
  const isTextStep = (step) => typeof step === 'string' && step.startsWith(TEXT_STEP);
  const glyph = (name) => isTextStep(name) ? '“' + name.slice(TEXT_STEP.length) + '”' : (GLYPH[name] || name);
  let fbTimer, sentTimer;
  function flash(name) {
    fb.textContent = glyph(name);
    fb.classList.add('show');
    clearTimeout(fbTimer);
    fbTimer = setTimeout(() => fb.classList.remove('show'), 220);
  }
  function showSent(text, kind) {
    sentEl.textContent = text;
    sentEl.className = 'show ' + kind;
    clearTimeout(sentTimer);
    sentTimer = setTimeout(() => sentEl.classList.remove('show'), kind === 'ok' ? 1100 : 2600);
  }

  // --- connection and console state ---
  const WAKE_SECONDS = 24;   // typical time from rest mode to ready
  let signedOut = false, serverDown = false, lastStatus = null;
  let pendingPhase = null, stopRequested = false;   // a wake/link this page started
  let errorNote = '', errorTimer, wakeStartedAt = 0, wakeTicker = null;

  const socketOpen = () => !!ws && ws.readyState === 1;
  const isReady = () => !!(lastStatus && lastStatus.session_ready) && socketOpen();
  let dismissedProblem = null;
  function phase() {
    if (lastStatus && lastStatus.phase) return lastStatus.phase;
    if (lastStatus && lastStatus.linking) return 'linking';
    return pendingPhase;
  }
  function note(message) {
    errorNote = message;
    clearTimeout(errorTimer);
    errorTimer = setTimeout(() => { errorNote = ''; render(); }, 7000);
    render();
  }

  const PHASE_TEXT = {
    clearing: 'PS5 is closing the last session…',
    resetting: 'Resetting: PS5 going to rest mode…',
    resting: 'Going to rest mode…',
  };
  function deriveState() {
    if (signedOut) return ['auth', 'Signed out'];
    if (document.hidden) return ['connecting', 'Paused'];
    if (serverDown) return ['offline', 'Server offline. Retrying…'];
    const p = phase();
    if (p === 'waking') {
      const left = Math.ceil(WAKE_SECONDS - (Date.now() - wakeStartedAt) / 1000);
      return ['waking', left > 0 ? 'Waking console… about ' + left + ' s' : 'Still waking…'];
    }
    if (p) return ['linking', PHASE_TEXT[p] || 'Linking…'];
    if (!socketOpen()) return ['connecting', lastStatus ? 'Reconnecting…' : 'Connecting…'];
    if (!lastStatus) return ['connecting', 'Connecting…'];
    const s = lastStatus;
    if (s.session_ready) return ['ready', 'Ready' + (s.app ? ' · ' + s.app : '')];
    if (s.reachable === false) return ['offline', 'Console offline'];
    if (s.on) return ['idle', (s.app || 'Console on') + ' · not linked'];
    return ['idle', 'Rest mode · tap Wake'];
  }

  function render() {
    const [state, text] = deriveState();
    if (state === 'waking') {
      if (!wakeStartedAt) { wakeStartedAt = Date.now(); return render(); }
      if (!wakeTicker) wakeTicker = setInterval(render, 500);
      const pct = Math.min(95, (Date.now() - wakeStartedAt) / (WAKE_SECONDS * 10));
      progress.style.width = pct + '%';
    } else {
      wakeStartedAt = 0;
      clearInterval(wakeTicker); wakeTicker = null;
      progress.style.width = '0';
    }
    bar.dataset.state = state;
    stat.textContent = errorNote && state !== 'auth' ? '⚠ ' + errorNote : text;

    const inFlight = state === 'waking' || state === 'linking';
    linkBtn.textContent = inFlight ? 'Stop' : (state === 'ready' ? 'Unlink' : 'Link');
    linkBtn.classList.toggle('linked', state === 'ready');
    linkBtn.classList.toggle('busy', inFlight);
    const on = consoleOn();
    wakeBtn.disabled = inFlight || state === 'offline' || state === 'connecting';
    wakeBtn.textContent = state === 'waking' ? 'Waking…' : (on ? 'Rest mode' : 'Wake');
    renderAlert();
  }
  const consoleOn = () => !!(lastStatus && (lastStatus.on || lastStatus.session_ready));

  // A failed link stays on screen, with the ways out, until it is dealt with.
  function renderAlert() {
    const problem = !signedOut && !serverDown && !phase() && lastStatus && lastStatus.problem;
    if (phase()) dismissedProblem = null;   // a new attempt may fail the same way
    const show = !!problem && problem.message !== dismissedProblem;
    if (show && $('alert-text').textContent !== problem.message) $('alert-text').textContent = problem.message;
    if (!show) $('alert-text').textContent = '';
    const canReset = show && problem.kind !== 'error', stuck = show && problem.kind === 'stuck';
    $('alert-reset').hidden = !canReset;
    $('alert-reset').classList.toggle('primary', stuck);   // retrying a stuck console rarely helps
    $('alert-retry').classList.toggle('primary', !stuck);
    $('alert').hidden = !show;
  }

  // --- websocket with auto-reconnect ---
  let ws = null, reconnectTimer = null, pollTimer = null, polling = false, statusSeq = 0;
  let nextRef = 1;
  const pendingRefs = new Map();
  const ACK_TIMEOUT = 4000;
  const SUBMIT_TIMEOUT = 10000;   // the server waits for the PS5's echo and search results
  const STATUS_FETCH_TIMEOUT = 12000;

  function wsUrl() {
    const proto = location.protocol === 'https:' ? 'wss' : 'ws';
    return `${proto}://${location.host}/ws`;
  }
  function failPending(message) {
    pendingRefs.forEach((p) => { clearTimeout(p.timer); p.reject(new Error(message)); });
    pendingRefs.clear();
  }
  function connect() {
    if (signedOut) return;
    if (ws && (ws.readyState === 0 || ws.readyState === 1)) return;  // already connecting/open
    const sock = ws = new WebSocket(wsUrl());
    sock.onopen = () => { render(); refreshStatus(); };
    sock.onclose = (e) => {
      if (sock !== ws) return;
      failPending('connection lost');
      settleLinkWait('connection lost');
      if (e.code === 4401) { showSignIn(true); return; }
      if (signedOut) return;
      render();
      if (document.hidden) return;   // we dropped it on purpose
      releaseAll(); scheduleReconnect();
      refreshStatus();   // surfaces a rejected session instead of "reconnecting" forever
    };
    sock.onerror = () => { try { sock.close(); } catch (_) {} };
    sock.onmessage = (e) => { try {
      const m = JSON.parse(e.data);
      if (m.ref !== undefined && pendingRefs.has(m.ref)) {
        const p = pendingRefs.get(m.ref);
        pendingRefs.delete(m.ref);
        clearTimeout(p.timer);
        if (m.error) p.reject(new Error(m.error));
        else p.resolve(m);
      } else if (m.error && !m.link_failed) {
        note(m.error);
      }
      if (m.keyboard) { kbPushAt = Date.now(); applyKeyboard(m.keyboard); }
      if (m.linked) settleLinkWait();
      else if (m.link_failed) settleLinkWait(m.error);
      if (m.linking || m.linked || m.link_failed || m.changed) refreshStatus();
    } catch (_) {} };
  }
  function scheduleReconnect() { clearTimeout(reconnectTimer); reconnectTimer = setTimeout(connect, 1200); }
  function send(obj) { if (socketOpen()) ws.send(JSON.stringify(obj)); }

  // Send and resolve when the server confirms it, so feedback never claims a
  // press that did not leave the phone.
  function sendTracked(obj, timeout) {
    return new Promise((resolve, reject) => {
      if (!socketOpen()) { reject(new Error('not connected')); return; }
      const ref = nextRef++;
      const timer = setTimeout(() => {
        pendingRefs.delete(ref);
        reject(new Error('no reply'));
      }, timeout || ACK_TIMEOUT);
      pendingRefs.set(ref, { resolve, reject, timer });
      ws.send(JSON.stringify({ ...obj, ref }));
    });
  }
  function pressFeedback(name, promise) {
    const label = glyph(name);
    promise.then((m) => {
      if (m.linking) showSent(label + ' waits for link', 'wait');
      else { showSent(label + ' sent', 'ok'); flash(name); }
    }).catch((e) => {
      showSent(label + ' not sent', 'bad');
      if (e.message !== 'not connected' && e.message !== 'connection lost') note(e.message);
    });
  }
  function buzz() {
    if (socketOpen() && navigator.vibrate && prefGet('haptics') !== '0') navigator.vibrate(8);
  }
  function sendPress(name) {
    buzz();
    pressFeedback(name, sendTracked({ action: 'press', button: name }));
  }

  // --- status polling ---
  async function refreshStatus() {
    const seq = ++statusSeq, startedAt = Date.now();
    // A request stuck on a dead network must not stop polling for good.
    const abort = new AbortController();
    const abortTimer = setTimeout(() => abort.abort(), STATUS_FETCH_TIMEOUT);
    try {
      const r = await fetch('/api/status', { cache: 'no-store', signal: abort.signal });
      if (seq !== statusSeq) return;
      if (r.status === 401) { showSignIn(lastStatus !== null); return; }
      if (!r.ok) throw new Error('HTTP ' + r.status);
      lastStatus = await r.json();
      if (seq !== statusSeq) return;
      serverDown = false;
      if (lastStatus.keyboard_enabled && !keyboardEnabled) { keyboardEnabled = true; seedAppShortcuts(); }
      // A push that arrived while this request was in flight is newer.
      if (startedAt > kbPushAt) applyKeyboard(lastStatus.session_ready && lastStatus.keyboard || { open: false });
    } catch (_) {
      if (seq !== statusSeq) return;
      serverDown = true;
    } finally {
      clearTimeout(abortTimer);
    }
    render();
    schedulePoll();
  }

  // --- resource-friendly lifecycle ---
  // While the page is hidden (phone locked, tab backgrounded) we drop the socket
  // and stop polling so nothing runs in the background; on return we revive
  // instantly. The poll also resurrects a socket that died silently on the wire.
  function schedulePoll() {
    clearTimeout(pollTimer);
    if (!polling || signedOut) return;
    pollTimer = setTimeout(poll, phase() ? 1500 : 5000);
  }
  function poll() {
    if (document.hidden) return;
    refreshStatus();
    if (!ws || ws.readyState > 1) connect();   // CLOSING(2)/CLOSED(3) -> reconnect now
  }
  function startPolling() { polling = true; schedulePoll(); }
  function stopPolling() { polling = false; clearTimeout(pollTimer); }
  let migrating = false;
  function goOnline() {
    if (signedOut || document.hidden || migrating) return;
    clearTimeout(reconnectTimer); connect(); refreshStatus(); startPolling(); holdScreen();
  }
  function goOffline() {
    if (signedOut) return;
    cancelRun();
    releaseAll();                 // release held inputs while the socket is still open
    stopPolling();
    clearTimeout(reconnectTimer);
    if (ws) { try { ws.close(); } catch (_) {} }   // onclose sees document.hidden -> no reconnect
    render();
  }

  // --- d-pad menu auto-repeat ---
  // The console only scrolls a menu on a fresh button down-edge, so a held key
  // is a single move. We synthesize repeats client-side (release+press on a
  // timer) for the directional buttons only — face/system buttons stay single-fire.
  // Repeats only run on a ready session, so nothing piles up during a link.
  const REPEAT = new Set(['UP', 'DOWN', 'LEFT', 'RIGHT']);
  const REPEAT_DELAY = 350, REPEAT_RATE = 110;
  const repeatTimers = {};
  function startRepeat(btn) {
    if (!REPEAT.has(btn) || repeatTimers[btn]) return;
    const to = setTimeout(() => {
      const iv = setInterval(() => {
        if (!isReady()) return;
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
      sendPress(btn); startRepeat(btn); };
    const release = () => { if (!down) return; down = false; stopRepeat(btn); el.classList.remove('active'); send({ action: 'release', button: btn }); };
    el.addEventListener('pointerdown', press);
    el.addEventListener('pointerup', release);
    el.addEventListener('pointerleave', release);
    el.addEventListener('pointercancel', release);
    el.addEventListener('contextmenu', (e) => e.preventDefault());
    // Screen readers and switch control click without any pointer events.
    el.addEventListener('click', (e) => {
      if (e.detail === 0) pressFeedback(btn, sendTracked({ action: 'tap', buttons: [btn] }));
    });
  }
  document.querySelectorAll('.btn[data-btn]').forEach(bind);

  // Home: on PS5 a short PS press opens the control center and holding it goes
  // to the home screen, so this button sends a timed hold.
  const HOME_HOLD_SECONDS = 1.2;
  const homeBtn = $('home-btn');
  homeBtn.addEventListener('pointerdown', (e) => { e.preventDefault(); goHome(); });
  homeBtn.addEventListener('click', (e) => { if (e.detail === 0) goHome(); });
  function goHome() {
    if (homeBtn.classList.contains('active')) return;
    homeBtn.classList.add('active');
    setTimeout(() => homeBtn.classList.remove('active'), 200);
    buzz();
    pressFeedback('HOME', sendTracked({ action: 'hold', button: 'PS', duration: HOME_HOLD_SECONDS }));
  }
  homeBtn.addEventListener('contextmenu', (e) => e.preventDefault());

  // --- analog sticks (touch drag + WASD/IJKL) ---
  function moveNub(side, x, y) {
    const pad = document.querySelector('.stick[data-stick="' + side + '"]');
    if (!pad) return;
    const nub = pad.querySelector('.nub');
    const R = pad.clientWidth / 2 - nub.clientWidth / 2;
    nub.style.transform = 'translate(calc(-50% + ' + (x * R) + 'px), calc(-50% + ' + (y * R) + 'px))';
  }
  const stickDeflected = { left: false, right: false };
  const stickCancels = [];
  function sendStick(side, x, y) {
    moveNub(side, x, y);
    stickDeflected[side] = x !== 0 || y !== 0;
    send({ action: 'stick', stick: side, x: +x.toFixed(3), y: +y.toFixed(3) });
  }
  const STICK_INTERVAL = 33;
  function bindStick(el) {
    const side = el.dataset.stick;
    let active = false, pid = null, cx = 0, cy = 0, R = 1, last = 0, trailing = null;
    const clock = () => ((window.performance && performance.now) ? performance.now() : Date.now());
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
      const wait = STICK_INTERVAL - (clock() - last);
      clearTimeout(trailing); trailing = null;
      if (wait <= 0) { last = clock(); sendStick(side, x, y); return; }
      moveNub(side, x, y);
      // Throttled: make sure the final position of a fast flick still goes out.
      trailing = setTimeout(() => {
        trailing = null;
        if (active) { last = clock(); sendStick(side, x, y); }
      }, wait);
    };
    const stop = () => {
      active = false; clearTimeout(trailing); trailing = null;
      el.classList.remove('active');
      try { el.releasePointerCapture(pid); } catch (_) {}
    };
    const end = () => {
      if (!active) return;
      stop();
      sendStick(side, 0, 0);
    };
    stickCancels.push(() => { if (active) stop(); });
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
    Enter: 'CROSS', ' ': 'CROSS', Backspace: 'CIRCLE', Tab: 'PS',
    // By position, because the number row types letters on some layouts (Czech).
    Digit1: 'L1', Digit2: 'L2', Digit9: 'R1', Digit0: 'R2',
    KeyC: 'SQUARE', KeyV: 'TRIANGLE', KeyP: 'OPTIONS',
  };
  const keyOf = (e) => (KEYMAP[e.code] ? e.code : (e.key || ''));
  const held = new Set();
  const btnEls = (name) => document.querySelectorAll('.btn[data-btn="' + name + '"]');
  const keysDisabled = () => signedOut || !!document.querySelector('.overlay.show') ||
    document.activeElement === typeInput;
  function releaseKeyboard() {
    held.forEach((key) => {
      const b = KEYMAP[key];
      stopRepeat(b);
      btnEls(b).forEach((el) => el.classList.remove('active'));
      send({ action: 'release', button: b });
    });
    held.clear();
    const sides = new Set();
    stickHeld.forEach((key) => sides.add(STICK_KEYS[key][0]));
    stickHeld.clear();
    sides.forEach(recomputeStick);
  }
  window.addEventListener('keydown', (e) => {
    if (keysDisabled()) return;         // typing in a form
    if (e.key === 'Escape' && run) { e.preventDefault(); cancelRun(); return; }
    // Browser shortcuts stay with the browser. macOS also withholds the letter's
    // keyup while Cmd is down, so let go of anything held rather than stick.
    if (e.ctrlKey || e.metaKey || e.altKey) { releaseKeyboard(); return; }
    const key = keyOf(e);
    const sk = STICK_KEYS[key.toLowerCase()];
    if (sk) {
      e.preventDefault();
      if (e.repeat || stickHeld.has(key.toLowerCase())) return;
      stickHeld.add(key.toLowerCase());
      recomputeStick(sk[0]);
      return;
    }
    if (e.code === 'KeyH') { e.preventDefault(); if (!e.repeat) goHome(); return; }
    const b = KEYMAP[key];
    if (!b) return;
    e.preventDefault();                 // stop Backspace=back, arrows=scroll
    if (e.repeat || held.has(key)) return;   // OS key-repeat ignored; our timer drives it
    held.add(key);
    btnEls(b).forEach((el) => el.classList.add('active'));
    sendPress(b);
    startRepeat(b);
  });
  window.addEventListener('keyup', (e) => {
    if (keysDisabled()) return;
    const key = keyOf(e);
    const stickKey = key.toLowerCase();
    const sk = STICK_KEYS[stickKey];
    if (sk) {
      if (stickHeld.delete(stickKey)) { e.preventDefault(); recomputeStick(sk[0]); }
      return;
    }
    const b = KEYMAP[key];
    if (!b || !held.delete(key)) return;
    e.preventDefault();
    stopRepeat(b);
    btnEls(b).forEach((el) => el.classList.remove('active'));
    send({ action: 'release', button: b });
  });

  // --- text entry into the console's on-screen keyboard ---
  // The console says when its keyboard opens, and takes the whole text in one
  // message, so typing here replaces letter-by-letter d-pad entry. Text is
  // mirrored live as you type; Enter submits it.
  const typebar = $('typebar'), typeInput = $('type-input');
  const TYPE_DEBOUNCE = 150;
  let kbOpen = false, typeTimer = null, kbPushAt = 0, keyboardEnabled = false;
  function applyKeyboard(kb) {
    const open = !!(kb && kb.open);
    if (open === kbOpen) return;
    kbOpen = open;
    clearTimeout(typeTimer);
    typebar.classList.toggle('show', open);
    if (open) {
      releaseAll();
      typeInput.value = '';
      // A running shortcut types for itself and keeps Esc for Cancel.
      if (!run && !document.querySelector('.overlay.show') && !signedOut) typeInput.focus();
    } else if (document.activeElement === typeInput) {
      typeInput.blur();
    }
  }
  typeInput.addEventListener('input', () => {
    clearTimeout(typeTimer);
    typeTimer = setTimeout(() => {
      // Quiet: a mirror that lands just after the keyboard closed is harmless.
      if (kbOpen) sendTracked({ action: 'text', text: typeInput.value }).catch(() => {});
    }, TYPE_DEBOUNCE);
  });
  typebar.addEventListener('submit', (e) => {
    e.preventDefault();
    clearTimeout(typeTimer);
    sendTracked({ action: 'text', text: typeInput.value, submit: true }, SUBMIT_TIMEOUT)
      .then(() => { showSent('Text sent', 'ok'); applyKeyboard({ open: false }); })
      .catch((err) => {
        showSent('Text not sent', 'bad');
        if (err.message !== 'not connected' && err.message !== 'connection lost') note(err.message);
      });
  });
  function closeConsoleKeyboard() {
    clearTimeout(typeTimer);
    sendTracked({ action: 'keyboard', accept: false }).catch(() => {});
    applyKeyboard({ open: false });
  }
  $('type-cancel').addEventListener('click', closeConsoleKeyboard);
  typeInput.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') { e.preventDefault(); closeConsoleKeyboard(); }
  });

  // POST a control endpoint and return the parsed JSON (throws on HTTP/app error).
  async function api(path) {
    let r;
    try { r = await fetch(path, { method: 'POST' }); }
    catch (_) { throw new Error('Server unreachable'); }
    if (r.status === 401) { showSignIn(true); throw new Error('signed out'); }
    const j = await r.json().catch(() => ({}));
    if (!r.ok || j.error) throw new Error(j.error || ('HTTP ' + r.status));
    return j;
  }

  // Wake and Link report through the shared status, so every open page agrees.
  async function bringUp(path, startPhase) {
    pendingPhase = startPhase; stopRequested = false;
    dismissedProblem = null;
    render();
    setTimeout(refreshStatus, 250);
    let failure = null;
    try { await api(path); }
    catch (e) { failure = e; }
    pendingPhase = null;
    await refreshStatus();
    // The alert explains link problems; anything else goes in the status bar.
    const explained = lastStatus && lastStatus.problem;
    if (failure && !explained && !stopRequested && failure.message !== 'signed out') note(failure.message);
    return !failure;
  }
  async function stopBringUp() {
    stopRequested = true;
    try { await api('/api/disconnect'); } catch (e) { if (e.message !== 'signed out') note(e.message); }
    refreshStatus();
  }

  wakeBtn.addEventListener('click', async () => {
    if (phase()) return;
    if (!consoleOn()) { bringUp('/api/wake', 'waking'); return; }
    const app = lastStatus.app ? lastStatus.app + ' will be suspended.' : 'Anything running will be suspended.';
    if (await ask('Put the PS5 in rest mode?', app, 'Rest mode')) {
      cancelRun();
      bringUp('/api/standby', 'resting');
    }
  });

  // --- sheets: settings and confirmation ---
  const menu = $('menu'), confirmBox = $('confirm');
  let answer = null, sheetOpener = null;
  function openSheet(sheet, focus) {
    releaseAll();
    sheetOpener = document.activeElement;
    sheet.classList.add('show');
    focus.focus();
  }
  function closeSheet(sheet) {
    if (!sheet.classList.contains('show')) return;
    sheet.classList.remove('show');
    if (sheetOpener && sheetOpener.blur) sheetOpener.blur();   // keys go back to the console
  }
  function ask(title, text, action) {
    if (answer) answer(false);
    $('confirm-title').textContent = title;
    $('confirm-text').textContent = text;
    $('confirm-ok').textContent = action;
    openSheet(confirmBox, $('confirm-cancel'));
    return new Promise((resolve) => { answer = resolve; });
  }
  function settle(yes) {
    closeSheet(confirmBox);
    const done = answer;
    answer = null;
    if (done) done(yes);
  }
  $('confirm-ok').addEventListener('click', () => settle(true));
  $('confirm-cancel').addEventListener('click', () => settle(false));
  confirmBox.addEventListener('click', (e) => { if (e.target === confirmBox) settle(false); });
  menu.addEventListener('click', (e) => { if (e.target === menu) closeSheet(menu); });
  $('menu-close').addEventListener('click', () => closeSheet(menu));
  document.addEventListener('keydown', (e) => {
    if (e.key !== 'Escape') return;
    if (confirmBox.classList.contains('show')) { e.stopPropagation(); settle(false); }
    else if (menu.classList.contains('show')) { e.stopPropagation(); closeSheet(menu); }
  });

  $('menu-btn').addEventListener('click', () => {
    const s = lastStatus;
    $('menu-info').textContent = s ? 'Console ' + s.host + ' · signed in to PSN as ' + s.user : '';
    $('set-awake').checked = prefGet('awake') === '1';
    $('set-haptics').checked = prefGet('haptics') !== '0';
    openSheet(menu, $('menu-close'));
  });
  $('row-haptics').hidden = !navigator.vibrate;
  $('row-awake').hidden = !('wakeLock' in navigator);
  $('set-haptics').addEventListener('change', (e) => { prefSet('haptics', e.target.checked ? '1' : '0'); buzz(); });
  $('set-awake').addEventListener('change', (e) => { prefSet('awake', e.target.checked ? '1' : '0'); holdScreen(); });

  // The browser drops the lock whenever the page is hidden, so ask again on return.
  let screenLock = null;
  async function holdScreen() {
    if (!('wakeLock' in navigator)) return;
    const want = prefGet('awake') === '1' && !document.hidden && !signedOut;
    try {
      if (want && (!screenLock || screenLock.released)) screenLock = await navigator.wakeLock.request('screen');
      else if (!want && screenLock) { const lock = screenLock; screenLock = null; await lock.release(); }
    } catch (_) {}   // refused, e.g. in low power mode
  }

  async function resetLink() {
    const yes = await ask('Reset the PS5 link?',
      'The PS5 goes into rest mode, wakes up and links again. It takes about a minute, and anything running is suspended.',
      'Reset link');
    if (!yes) return;
    cancelRun();
    if (await bringUp('/api/reset', 'resetting')) showSent('Link reset', 'ok');
  }
  $('menu-reset').addEventListener('click', () => { closeSheet(menu); resetLink(); });
  $('alert-reset').addEventListener('click', resetLink);
  $('alert-retry').addEventListener('click', () => { if (!phase()) bringUp('/api/connect', 'linking'); });
  $('alert-close').addEventListener('click', () => {
    dismissedProblem = lastStatus && lastStatus.problem ? lastStatus.problem.message : null;
    render();
  });
  linkBtn.addEventListener('click', async () => {
    if (phase()) { stopBringUp(); return; }
    if (lastStatus && lastStatus.session_ready) {
      linkBtn.disabled = true;
      try { await api('/api/disconnect'); }
      catch (e) { if (e.message !== 'signed out') note(e.message); }
      finally { linkBtn.disabled = false; refreshStatus(); }
      return;
    }
    bringUp('/api/connect', 'linking');
  });

  // --- layout ---
  const modeBtns = document.querySelectorAll('.modes button');
  function applyMode(mode) {
    document.documentElement.dataset.mode = mode;
    modeBtns.forEach((b) => b.setAttribute('aria-pressed', String(b.dataset.mode === mode)));
  }
  modeBtns.forEach((b) => b.addEventListener('click', () => {
    releaseAll();
    applyMode(b.dataset.mode);
    prefSet('mode', b.dataset.mode);
  }));
  applyMode(document.documentElement.dataset.mode);

  // --- shortcuts ---
  const MAX_STEPS = 24, MAX_SHORTCUTS = 12, MAX_NAME = 24;
  const STEP_GAP = 450, WAIT_STEP = 1000, SETTLE_AFTER_LINK = 1500;
  const LINK_WAIT = 100000;   // longer than the server's wake + link timeouts
  const STEPS = ['UP', 'DOWN', 'LEFT', 'RIGHT', 'CROSS', 'CIRCLE', 'SQUARE', 'TRIANGLE', 'OPTIONS',
                 'PS', 'HOME', 'L1', 'R1', 'L2', 'R2', 'SHARE', 'TOUCHPAD', 'L3', 'R3', 'WAIT'];
  const STEP_SET = new Set(STEPS);
  const MAX_TEXT_STEP = 64, TEXT_WAIT_SECONDS = 6;
  const validTextStep = (step) => isTextStep(step) && step.length > TEXT_STEP.length &&
    step.length <= TEXT_STEP.length + MAX_TEXT_STEP && !/[\x00-\x1f]/.test(step);
  const WAKE_HOME = { name: 'Wake & Home', steps: ['HOME'] };
  // Apps can't be launched directly over Remote Play, so these go Home, open
  // Search (Up to the tab bar, Left Left to Games whichever tab home
  // remembers, Right past Media to the magnifier), switch
  // the search to its Media tab (L1 L1 R1 works from any tab), open the
  // keyboard, type the name, give the results a moment to take focus, open
  // the top app and press its Launch button.
  // Checked on a PS5 with the Czech UI; edit them if your console differs.
  const appSteps = (app) => ['HOME', 'WAIT', 'UP', 'LEFT', 'LEFT', 'RIGHT', 'RIGHT', 'CROSS', 'WAIT',
    'L1', 'L1', 'R1', 'WAIT', 'CROSS', TEXT_STEP + app, 'WAIT', 'WAIT', 'CROSS', 'WAIT', 'WAIT', 'CROSS'];
  const APP_SHORTCUTS = ['Netflix', 'YouTube'].map((app) => ({ name: app, steps: appSteps(app) }));
  // Offered earlier, now dropped from browsers that never edited them.
  const RETIRED_APPS = ['Disney+'];
  // Earlier releases' paths missed the keyboard; unedited copies get the new one.
  const OLD_APP_STEPS = (app) => [
    ['HOME', 'WAIT', 'UP', 'LEFT', 'RIGHT', 'RIGHT', 'CROSS', TEXT_STEP + app, 'WAIT', 'CROSS'],
    ['HOME', 'WAIT', 'UP', 'RIGHT', 'RIGHT', 'CROSS', 'WAIT', 'L1', 'L1', 'R1', 'WAIT',
     'CROSS', TEXT_STEP + app, 'WAIT', 'CROSS', 'WAIT', 'CROSS'],
    ['HOME', 'WAIT', 'UP', 'LEFT', 'LEFT', 'RIGHT', 'RIGHT', 'CROSS', 'WAIT', 'L1', 'L1', 'R1',
     'WAIT', 'CROSS', TEXT_STEP + app, 'WAIT', 'CROSS', 'WAIT', 'CROSS'],
    ['HOME', 'WAIT', 'UP', 'LEFT', 'LEFT', 'RIGHT', 'RIGHT', 'CROSS', 'WAIT', 'L1', 'L1', 'R1',
     'WAIT', 'CROSS', TEXT_STEP + app, 'WAIT', 'WAIT', 'CROSS', 'WAIT', 'CROSS'],
  ].map((steps) => JSON.stringify(steps));
  const APPS_SEEDED = '6';

  function cleanShortcuts(raw) {
    if (!Array.isArray(raw)) return [];
    const out = [];
    for (const item of raw) {
      if (out.length >= MAX_SHORTCUTS) break;
      if (!item || typeof item.name !== 'string' || !Array.isArray(item.steps)) continue;
      const name = item.name.trim().slice(0, MAX_NAME);
      const steps = item.steps.filter((s) => STEP_SET.has(s) || validTextStep(s)).slice(0, MAX_STEPS);
      if (name && steps.length) out.push({ name, steps });
    }
    return out;
  }
  let shortcuts = [];
  try { shortcuts = cleanShortcuts(JSON.parse(prefGet('shortcuts') || '[]')); } catch (_) {}
  // Offer the app shortcuts once, and only when the server can type (they
  // search by name); after that they are ordinary, editable shortcuts.
  function seedAppShortcuts() {
    const seeded = prefGet('apps-seeded');
    if (seeded === APPS_SEEDED) return;
    if (seeded) {
      const unedited = (sc) => OLD_APP_STEPS(sc.name).concat(JSON.stringify(appSteps(sc.name)))
        .includes(JSON.stringify(sc.steps));
      shortcuts = shortcuts.filter((sc) => !(RETIRED_APPS.includes(sc.name) && unedited(sc)));
      shortcuts.forEach((sc) => {
        const app = APP_SHORTCUTS.find((a) => a.name === sc.name);
        if (app && unedited(sc)) sc.steps = app.steps.slice();
      });
    } else {
      const names = new Set(shortcuts.map((sc) => sc.name.toLowerCase()));
      APP_SHORTCUTS.forEach((sc) => {
        if (shortcuts.length < MAX_SHORTCUTS && !names.has(sc.name.toLowerCase())) shortcuts.push(sc);
      });
    }
    if (prefSet('shortcuts', JSON.stringify(shortcuts))) prefSet('apps-seeded', APPS_SEEDED);
    renderChips();
  }
  let editingChips = false, run = null;
  const chipRow = $('shortcuts'), runbar = $('runbar'), runLabel = $('run-label');

  function chip(label, cls, onClick) {
    const b = document.createElement('button');
    b.type = 'button';
    b.className = 'chip' + (cls ? ' ' + cls : '');
    b.textContent = label;       // user text: never parsed as HTML
    b.addEventListener('click', onClick);
    return b;
  }
  function renderChips() {
    chipRow.replaceChildren();
    if (!editingChips) chipRow.append(chip(WAKE_HOME.name, 'primary', () => runSequence(WAKE_HOME)));
    shortcuts.forEach((sc, i) => {
      chipRow.append(chip(sc.name, editingChips ? 'editing' : '', () => {
        if (editingChips) openEditor(i); else runSequence(sc);
      }));
    });
    if (shortcuts.length < MAX_SHORTCUTS) chipRow.append(chip('+ New', '', () => openEditor(-1)));
    if (shortcuts.length) {
      chipRow.append(chip(editingChips ? 'Done' : 'Edit', '', () => { editingChips = !editingChips; renderChips(); }));
    }
    chipRow.hidden = !!run;
    runbar.hidden = !run;
  }

  const sleep = (ms, me) => new Promise((resolve) => {
    const t = setTimeout(resolve, ms);
    me.wakeSleep = () => { clearTimeout(t); resolve(); };
  });

  // A step sent while the session is down is queued by the server, which links
  // and then applies it. Wait for that, keeping Cancel available throughout.
  let linkWait = null;
  function armLinkWait() {
    const wait = {};
    wait.promise = new Promise((resolve, reject) => { wait.resolve = resolve; wait.reject = reject; });
    wait.promise.catch(() => {});
    linkWait = wait;
    return wait;
  }
  function settleLinkWait(error) {
    const wait = linkWait;
    if (!wait) return;
    linkWait = null;
    if (error) wait.reject(new Error(error)); else wait.resolve();
  }
  async function waitForRelink(me, sc, wait) {
    me.linking = true;
    runLabel.textContent = sc.name + ' · linking';
    const timer = setTimeout(() => { settleLinkWait('Timed out linking'); stopBringUp(); }, LINK_WAIT);
    try { await wait.promise; }
    finally { clearTimeout(timer); me.linking = false; }
  }

  async function runSequence(sc) {
    if (run || signedOut) return;
    const me = run = { cancelled: false, linking: false, holding: false, wakeSleep: null };
    const total = sc.steps.length;
    runLabel.textContent = sc.name + ' · starting';
    renderChips();
    try {
      if (!isReady()) {
        runLabel.textContent = sc.name + ' · linking';
        me.linking = true;
        const linked = await bringUp('/api/connect', 'linking');
        me.linking = false;
        if (!linked || me.cancelled) return;
        await sleep(SETTLE_AFTER_LINK, me);   // a freshly woken console drops early input
      }
      for (let i = 0; i < total && !me.cancelled; i++) {
        const step = sc.steps[i];
        runLabel.textContent = sc.name + ' · ' + (i + 1) + '/' + total + ' ' + glyph(step);
        if (step === 'WAIT') { await sleep(WAIT_STEP, me); continue; }
        if (isTextStep(step)) {
          // The server waits for the console's keyboard to open, then submits.
          me.texting = true;
          await sendTracked({ action: 'text', text: step.slice(TEXT_STEP.length), submit: true,
                              wait: TEXT_WAIT_SECONDS }, (TEXT_WAIT_SECONDS + 8) * 1000);
          me.texting = false;
          if (me.cancelled) return;
          showSent(glyph(step) + ' sent', 'ok');
          await sleep(STEP_GAP, me);
          continue;
        }
        const hold = step === 'HOME';
        const message = hold
          ? { action: 'hold', button: 'PS', duration: HOME_HOLD_SECONDS }
          : { action: 'tap', buttons: [step] };
        const wait = armLinkWait();
        let reply;
        try { reply = await sendTracked(message); }
        catch (e) {
          // Without a reply the server may still have this step queued behind a link.
          if (e.message === 'no reply') stopBringUp();
          throw e;
        }
        finally { if (!reply || !reply.linking) { if (linkWait === wait) linkWait = null; } }
        if (me.cancelled) {
          // Cancelled before the reply arrived: drop a step queued behind a link.
          if (reply.linking) stopBringUp();
          return;
        }
        if (reply.linking) {
          await waitForRelink(me, sc, wait);
          if (me.cancelled) return;
          runLabel.textContent = sc.name + ' · ' + (i + 1) + '/' + total + ' ' + glyph(step);
        }
        showSent(glyph(step) + ' sent', 'ok');
        me.holding = hold;
        const settle = reply.linking ? SETTLE_AFTER_LINK : 0;   // a fresh link drops early input
        await sleep((hold ? HOME_HOLD_SECONDS * 1000 : 0) + STEP_GAP + settle, me);
        me.holding = false;
      }
      if (me.cancelled) return;
      showSent(sc.name + ' done', 'ok');
    } catch (e) {
      if (!me.cancelled && e.message !== 'signed out') {
        showSent(sc.name + ' stopped', 'bad');
        note(e.message);
      }
    } finally {
      if (run === me) run = null;
      renderChips();
    }
  }

  function cancelRun() {
    const me = run;
    if (!me || me.cancelled) return;
    me.cancelled = true;
    if (me.wakeSleep) me.wakeSleep();
    if (me.holding) send({ action: 'release', button: 'PS' });
    if (me.texting) send({ action: 'keyboard', accept: false });
    if (me.linking) stopBringUp();
    settleLinkWait();
    showSent('Cancelled', 'wait');
  }
  $('run-cancel').addEventListener('click', cancelRun);

  // --- shortcut editor ---
  const editor = $('editor'), scName = $('sc-name'), scSeq = $('sc-seq'), scCount = $('sc-count');
  let draft = [], editIndex = -1;
  STEPS.forEach((step) => {
    const b = document.createElement('button');
    b.type = 'button';
    b.textContent = step === 'WAIT' ? 'Wait' : glyph(step);
    b.setAttribute('aria-label', 'Add ' + glyph(step));
    b.addEventListener('click', () => { if (draft.length < MAX_STEPS) { draft.push(step); renderDraft(); } });
    $('sc-palette').append(b);
  });
  function renderDraft(removed) {
    scSeq.replaceChildren();
    if (!draft.length) {
      const empty = document.createElement('em');
      empty.textContent = 'Tap buttons below to add steps.';
      scSeq.append(empty);
    }
    draft.forEach((step, i) => {
      const s = document.createElement('button');
      s.type = 'button';
      s.textContent = glyph(step);
      s.setAttribute('aria-label', 'Remove step ' + (i + 1) + ', ' + glyph(step));
      s.addEventListener('click', () => { draft.splice(i, 1); renderDraft(i); });
      scSeq.append(s);
    });
    if (removed === undefined) scSeq.scrollTop = scSeq.scrollHeight;
    scCount.textContent = (draft.length ? 'Tap a step to remove it · ' : '') + draft.length + ' / ' + MAX_STEPS;
    $('sc-save').disabled = !draft.length || !scName.value.trim();
  }
  function openEditor(index) {
    releaseAll();
    editIndex = index;
    const sc = shortcuts[index];
    draft = sc ? sc.steps.slice() : [];
    scName.value = sc ? sc.name : '';
    $('sc-title').textContent = sc ? 'Edit shortcut' : 'New shortcut';
    $('sc-delete').hidden = !sc;
    editor.classList.add('show');
    renderDraft();
  }
  function closeEditor() { editor.classList.remove('show'); }
  function persistShortcuts() {
    if (!prefSet('shortcuts', JSON.stringify(shortcuts))) note('Could not save in this browser');
    if (!shortcuts.length) editingChips = false;
    renderChips();
  }
  scName.addEventListener('input', () => renderDraft());
  const scText = $('sc-text');
  function addTextStep() {
    const step = TEXT_STEP + scText.value.trim();
    if (!validTextStep(step) || draft.length >= MAX_STEPS) return;
    draft.push(step);
    scText.value = '';
    renderDraft();
  }
  $('sc-addtext').addEventListener('click', addTextStep);
  scText.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); addTextStep(); } });
  $('sc-undo').addEventListener('click', () => { draft.pop(); renderDraft(); });
  $('sc-clear').addEventListener('click', () => { draft = []; renderDraft(); });
  $('sc-close').addEventListener('click', closeEditor);
  $('sc-delete').addEventListener('click', async () => {
    const index = editIndex, sc = shortcuts[index];
    if (!sc || !await ask('Delete “' + sc.name + '”?', 'This removes the shortcut from this browser.', 'Delete')) return;
    if (shortcuts[index] === sc) shortcuts.splice(index, 1);
    closeEditor();
    persistShortcuts();
  });
  $('sc-save').addEventListener('click', () => {
    const [clean] = cleanShortcuts([{ name: scName.value, steps: draft }]);
    if (!clean) return;
    if (editIndex >= 0) shortcuts[editIndex] = clean;
    else if (shortcuts.length < MAX_SHORTCUTS) shortcuts.push(clean);
    closeEditor();
    persistShortcuts();
  });
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && editor.classList.contains('show') && !confirmBox.classList.contains('show')) { e.stopPropagation(); closeEditor(); }
  });

  // --- sign-in ---
  const signin = $('signin'), signinToken = $('signin-token');
  const signinError = $('signin-error'), signinSubmit = $('signin-submit');
  const signinToggle = $('signin-toggle');
  let lockTimer = null;
  function showSignIn(expired) {
    if (signedOut) return;
    cancelRun();
    releaseAll();
    signedOut = true;
    stopPolling();
    clearTimeout(reconnectTimer);
    failPending('signed out');
    if (ws) { try { ws.close(); } catch (_) {} }
    closeEditor();
    closeSheet(menu);
    settle(false);
    signinError.textContent = expired ? 'Your session ended. Sign in again.' : '';
    signin.classList.add('show');
    render();
    signinToken.focus();
  }
  function lockSignIn(seconds) {
    let left = seconds;
    clearInterval(lockTimer);
    const tick = () => {
      if (left <= 0) {
        clearInterval(lockTimer); lockTimer = null;
        signinSubmit.disabled = false;
        signinError.textContent = '';
        return;
      }
      signinSubmit.disabled = true;
      signinError.textContent = 'Too many attempts. Try again in ' +
        (left > 60 ? Math.ceil(left / 60) + ' min.' : left + ' s.');
      left -= 1;
    };
    tick();
    lockTimer = setInterval(tick, 1000);
  }
  signinToggle.addEventListener('click', () => {
    const show = signinToken.type === 'password';
    signinToken.type = show ? 'text' : 'password';
    signinToggle.textContent = show ? 'Hide' : 'Show';
    signinToggle.setAttribute('aria-pressed', String(show));
    signinToken.focus();
  });
  $('signin-form').addEventListener('submit', async (e) => {
    e.preventDefault();
    if (lockTimer) return;
    signinSubmit.disabled = true;
    signinSubmit.textContent = 'Signing in…';
    signinError.textContent = '';
    try {
      const r = await fetch('/api/login', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ token: signinToken.value }),
      });
      if (r.ok) {
        signinToken.value = '';
        signinToken.type = 'password';
        signinToggle.textContent = 'Show';
        signinToggle.setAttribute('aria-pressed', 'false');
        signedOut = false;
        serverDown = false;
        lastStatus = null;
        signin.classList.remove('show');
        goOnline();
        render();
      } else if (r.status === 429) {
        lockSignIn(parseInt(r.headers.get('Retry-After'), 10) || 60);
      } else {
        signinError.textContent = r.status === 401 ? 'That token is not valid.' : 'Sign-in failed (HTTP ' + r.status + ').';
      }
    } catch (_) {
      signinError.textContent = 'Cannot reach the server.';
    } finally {
      signinSubmit.textContent = 'Sign in';
      if (!lockTimer) signinSubmit.disabled = false;
    }
  });
  $('logout').addEventListener('click', async () => {
    closeSheet(menu);
    cancelRun();
    releaseAll();
    try { await fetch('/api/logout', { method: 'POST' }); } catch (_) {}
    showSignIn(false);
  });

  // Safety: if the page is hidden/blurred or the socket drops mid-press, make
  // sure nothing stays held down (or a stick stays deflected) on the console.
  function releaseAll() {
    Object.keys(repeatTimers).forEach(stopRepeat);
    held.forEach((key) => {
      const b = KEYMAP[key];
      if (b) { btnEls(b).forEach((el) => el.classList.remove('active')); send({ action: 'release', button: b }); }
    });
    held.clear();
    document.querySelectorAll('.btn.active').forEach((el) => {
      el.classList.remove('active');
      if (el.dataset.btn) send({ action: 'release', button: el.dataset.btn });
    });
    stickHeld.clear();
    stickCancels.forEach((cancel) => cancel());
    // Only recenter a stick that is actually deflected: an idle page must send
    // nothing, or losing focus would count as input and wake/link the console.
    ['left', 'right'].forEach((side) => { if (stickDeflected[side]) sendStick(side, 0, 0); });
  }
  window.addEventListener('blur', releaseAll);   // lost focus but still visible: just let go of inputs
  window.addEventListener('focus', goOnline);     // refocused: make sure we're live again
  document.addEventListener('visibilitychange', () => { if (document.hidden) goOffline(); else goOnline(); });
  window.addEventListener('pageshow', goOnline);  // bfcache restore (back/forward, PWA resume)
  // iOS ignores user-scalable=no, so block the pinch gesture directly.
  document.addEventListener('gesturestart', (e) => e.preventDefault());

  // Register the service worker only in a secure context (HTTPS / localhost),
  // e.g. behind Tailscale Serve. Over plain HTTP this is a no-op.
  if ('serviceWorker' in navigator && window.isSecureContext) {
    navigator.serviceWorker.register('/sw.js').catch(() => {});
  }

  // Earlier versions cached the raw token in the browser. Swap it for a session
  // cookie once, and keep it if the server could not give a definite answer.
  async function migrateSavedToken() {
    let saved = null;
    try { saved = localStorage.getItem('ps5token'); } catch (_) { return; }
    if (saved === null) return;
    const forget = () => { try { localStorage.removeItem('ps5token'); } catch (_) {} };
    if (!saved) { forget(); return; }
    migrating = true;
    const abort = new AbortController();
    const abortTimer = setTimeout(() => abort.abort(), 8000);
    try {
      const r = await fetch('/api/login', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ token: saved }),
        signal: abort.signal,
      });
      if (r.ok || r.status === 400 || r.status === 401) forget();
    } catch (_) {
      // Offline or timed out: try again on the next load.
    } finally {
      clearTimeout(abortTimer);
      migrating = false;
    }
  }

  renderChips();
  render();
  migrateSavedToken().then(goOnline);
})();
</script>
</body>
</html>
"""
