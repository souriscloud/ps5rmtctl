# ps5rmtctl

Blind (no-video) remote control for a PlayStation 5 over the local network,
built on Sony's **PS Remote Play** protocol via
[`pyremoteplay`](https://github.com/ktnrg45/pyremoteplay).

Emulates the buttons you'd press on a DualSense — D-pad, face buttons,
shoulders/triggers, PS/home, OPTIONS — from a terminal or a phone-friendly web
remote. No controller hardware and no video decoding involved.

## Why Remote Play (and not Bluetooth)

Impersonating a DualSense over Bluetooth requires defeating Sony's controller
authentication (only partially reverse-engineered) and a Bluetooth-peripheral
mode most computers don't cleanly expose. Remote Play is the supported, working path:
it carries controller input to the console over the network, and the console
can even be woken from rest mode.

## Requirements

- A PS5 with **Remote Play enabled** (Settings → System → Remote Play).
- A PSN account (used once to mint credentials).
- The machine running this and the PS5 on the same network.
- Python 3.12 or newer (3.13 recommended). `netifaces` is compiled during
  install on macOS and Linux, so a C compiler must be available.

## Install

```bash
python3.13 -m venv .venv
.venv/bin/pip install -e .
```

> Note: `pyee` is pinned `<9` because pyremoteplay 0.7.6 imports
> `ExecutorEventEmitter` from the old top-level location.

## One-time setup

Guided:

```bash
.venv/bin/python -m ps5rmtctl setup
```

Or step by step:

```bash
# 1. find your console
.venv/bin/python -m ps5rmtctl discover

# 2. authenticate a PSN account (opens a URL; paste the post-login redirect URL)
.venv/bin/python -m ps5rmtctl login

# 3. on the PS5: Settings -> System -> Remote Play -> Link Device  (shows an 8-digit PIN)
.venv/bin/python -m ps5rmtctl register --host <console-ip> --pin 12345678
```

PSN account + per-console registration keys are stored by pyremoteplay in
`~/.pyremoteplay/.profile.json`. Our own saved defaults (host/user) live in
`~/.ps5rmtctl/config.json` (override that dir with `PS5RMTCTL_HOME`), so later
commands need no flags.

## Usage

```bash
.venv/bin/python -m ps5rmtctl status              # is it on? what's running?
.venv/bin/python -m ps5rmtctl wake                # wake from rest mode

.venv/bin/python -m ps5rmtctl tap cross           # single button
.venv/bin/python -m ps5rmtctl tap down down cross # a sequence in one session
.venv/bin/python -m ps5rmtctl hold r2 --duration 2
.venv/bin/python -m ps5rmtctl tap home --wake     # wake first, then press

.venv/bin/python -m ps5rmtctl remote              # interactive keyboard remote
.venv/bin/python -m ps5rmtctl buttons             # list valid names
```

### Button names

Friendly aliases map onto DualSense buttons:

| You type | Button |
|---|---|
| `up` `down` `left` `right` | D-pad |
| `cross`/`x` `circle`/`o` `square` `triangle` | face buttons |
| `l1` `l2` `r1` `r2` `l3` `r3` | shoulders / triggers / stick clicks |
| `home`/`ps` | PS button |
| `option`/`options`/`pause` | OPTIONS |
| `share`/`create` | Create button |
| `touchpad` | touchpad click |

> The DualSense has no dedicated *pause* button; `pause` is mapped to
> `OPTIONS` (same as `option`). Change this in `ps5rmtctl/buttons.py` if you'd
> rather it be e.g. the touchpad.

### Interactive remote keys

Arrow keys = D-pad · Enter/Space = CROSS · Backspace = CIRCLE ·
`z`/`x`/`c`/`v` = CROSS/CIRCLE/SQUARE/TRIANGLE · `h` = PS · `p` = OPTIONS ·
`t` = TOUCHPAD · `g` = SHARE · `1`/`2`/`9`/`0` = L1/L2/R1/R2 · `q`/Esc = quit.

## Network control server (the daemon)

For an always-available remote, run the server on an always-on machine on the
PS5's LAN and reach it from any device — ideally over a private overlay network
like **Tailscale**, so it's encrypted and low-latency from anywhere.

```bash
# bind to your Tailscale IP so it's not exposed on the open LAN
.venv/bin/python -m ps5rmtctl serve --bind 100.x.y.z --port 8645
```

Without `--bind` it listens on localhost only. On first run it generates an API
token, saves it to `~/.ps5rmtctl/config.json` (mode `600`), and shows it once on
an interactive terminal. Then open this on any device and enter the token:

```
http://<server-ip>:8645/
```

That serves a full touch gamepad — D-pad, face buttons, shoulders/triggers, the
system row (Create / PS / Pad / Options) and **two analog thumbsticks**.

### Sign-in and security

- **Browser sign-in.** The token is exchanged once for a long-lived (1 year)
  `HttpOnly`, `SameSite=Strict` cookie. The cookie holds a signed session value,
  never the token, and the page stores nothing itself. **Sign out** ends that
  session, and stays in effect across server restarts.
- **Sign out everywhere** by changing the API token, which invalidates every
  session.
- **Old `?token=` links** still work for the page: `/?token=<token>` signs you in
  and redirects to a clean URL. They have their own failure limit, so a page that
  loads such a link cannot lock you out of sign-in. `/api/*` and `/ws` no longer
  accept `?token=`.
- **Browsers signed in by an older version** swap their saved token for a session
  cookie on the next visit, with no need to enter it again.
- **Tokens must be at least 16 characters**, or the server refuses to start.
  Generate one with
  `python3 -c "import secrets; print(secrets.token_urlsafe(32))"`.
- **Failed sign-ins are rate limited** to 10 per 5 minutes per client.
- **Cross-site protection.** Cookie-authenticated POSTs and the WebSocket must
  carry a matching `Origin`, and the page refuses to be framed. Bearer-token API
  clients are unaffected.

**Behind a reverse proxy**, set `PS5RMTCTL_TRUSTED_PROXIES` (or
`--trusted-proxies`) to the proxy's address, as a comma-separated list of IPs or
CIDR ranges. It is off by default, and `X-Forwarded-*` headers are ignored from
any other peer. It enables real client IPs in the logs and exact per-client rate
limiting. If it is missing, cookies forwarded as HTTPS are still marked `Secure`,
the server logs a warning, and rate limiting falls back to the proxy's nearest
`X-Forwarded-For` entry with a shared ceiling of 100 failures per 5 minutes. With
Docker's published port the proxy appears as
the bridge gateway, which `docker network inspect` shows. The proxy must pass the
original `Host` or send `X-Forwarded-Host`.

**On-demand session (does not hog the console).** The server does *not* hold a
Remote Play session open 24/7. It links only when you use it:

- Pressing a button auto-links; the **Link/Unlink** button links/releases manually.
- After `--idle-timeout` seconds of inactivity (default 120) the session is
  auto-released, freeing the console for the official Remote Play app or anyone else.
- With no page open, it is released after 60 seconds at most, so a closed browser
  never keeps the console busy.
- A PS5 refuses a new session for 8-9 seconds after the last one ends. The server
  waits that out before linking again ("PS5 is closing the last session…"),
  because asking too early can block the console for another 30-40 seconds.
- Only one Remote Play session can exist per console at a time — so while linked,
  the official app can't connect; Unlink (or wait for idle) to hand it back.

**If linking fails**, the page says why and keeps saying so until you act on it.
When the PS5's own Remote Play service is stuck (it accepts the sign-in, then never
starts a session), **Reset link** puts the console into rest mode, wakes it and
links again. That takes about a minute and suspends whatever is running, so it
always asks first.

### Web UI controls

**Power.** The button next to Link reads *Wake* or *Rest mode*, depending on the
console. Rest mode asks first.

**Settings** (the sliders icon) has *Keep screen on*, *Vibrate on press*, *Reset PS5
link* and *Sign out*. Options your browser does not support are hidden.

**Two layouts.** Phones open in **Remote**, a one-handed TV remote; other devices
open in **Gamepad**. The switch at the top is remembered per browser.
Both rearrange to fit a phone held sideways.

**TV remote.** A large D-pad with OK (✕), plus Back (○), Home, Menu (a short PS
press, which opens the control center) and Options. Home holds the PS button for
1.2 s. Remote Play only carries controller input, so the media row sends ordinary
buttons (✕, L1, R1, L2, R2) and what they do depends on the app. Volume and TV
power are not available.

**Shortcuts.** *Wake & Home* links (waking the console if needed) and goes to the
home screen. **+ New** saves your own button sequence in this browser: up to 12
shortcuts of up to 24 steps, including 1-second waits and text to type
(**Add text**). Tap a step to remove it. Tap **Cancel** or press `Esc` to stop a running one; it also stops
if the page is hidden.

**App shortcuts.** Remote Play can't launch an app directly, so *Netflix*
and *YouTube* are ordinary shortcuts, added once per browser when the
server has typing turned on (they search by name): Home, then up to the top
bar, over to Search (from either home tab), switch the search to its Media tab, open the keyboard,
type the app's name, open the first result and press Launch. If your home
screen differs, tap **Edit** and adjust the steps, or delete the ones you don't
use.

**Typing** (experimental, off by default: start the server with `--keyboard` or
set `PS5RMTCTL_KEYBOARD=1`). When the PS5 opens its on-screen keyboard (a search box, a login
field), a text bar slides up on every open page. Type there and the text appears
on the TV as you go; **Send** or Enter submits it, ✕ or `Esc` cancels. On a
computer the bar takes focus, so you can just start typing. The console's
current text is never sent to pages, since it may be a password typed at the TV.
Turning this on may hand the console's keyboard to the remote while a session
is linked; if that gets in the way of typing with a controller, unlink, or turn
it off again.

**Status.** The bar shows waking (about 24 s), linking, ready, offline or signed
out. A press reads *sent* only after the server confirms it, and *not sent* if it
never got there.

**Touch.** Tap or hold any button; the D-pad **auto-repeats** while held so menus
keep scrolling. Drag either thumbstick — it springs back to center on release.

**Keyboard** (when controlling from a desktop browser):

| Key | Action |
|---|---|
| Arrow keys | D-pad (hold to repeat) |
| `W` `A` `S` `D` | left stick |
| `I` `J` `K` `L` | right stick |
| Enter / Space | CROSS (✕) |
| Backspace | CIRCLE (○) |
| Tab | PS |
| `H` | Home (holds PS) |
| `C` `V` | SQUARE, TRIANGLE |
| `P` | OPTIONS |
| `1` `2` / `9` `0` | L1, L2 / R1, R2 |
| Esc | stop a running shortcut |

While the PS5 keyboard is open, keys go into the text bar instead.

Key combinations with Ctrl, Cmd or Alt are left to the browser.

> `Tab` maps to PS because browsers reserve `Esc` in fullscreen, where it exits
> fullscreen instead of reaching the page.

**Install to home screen.** A web-app manifest + icon are served, so you can add
the remote to your phone's home screen and launch it full-screen. It becomes an
installable PWA when reached over **HTTPS** (a reverse proxy or `tailscale serve`);
over plain HTTP it's a normal "Add to Home Screen" shortcut. The remote always
needs a live connection to the server. Sign-in is a cookie, so an installed app
may ask for the token once, because iOS keeps its storage separate from Safari.

**API** (token via `Authorization: Bearer <t>` header). `GET /api/buttons` needs
no token and is what the Docker healthcheck calls, so it also suits uptime monitors:

| Method | Path | Body | Purpose |
|---|---|---|---|
| POST | `/api/login` | `{"token":"..."}` | browser sign-in (sets the cookie) |
| POST | `/api/logout` | | end this browser's session |
| GET | `/api/buttons` | | valid button names (no auth) |
| GET | `/api/status` | | console + session state |
| POST | `/api/connect` / `/api/disconnect` | | link / release the session |
| POST | `/api/tap` | `{"buttons":["down","cross"]}` | tap a sequence |
| POST | `/api/press` / `/api/release` | `{"button":"r2"}` | hold support |
| POST | `/api/stick` | `{"stick":"left","x":0,"y":-1}` | set an analog stick (x/y in −1..1) |
| POST | `/api/hold` | `{"button":"r2","duration":2}` | press+wait+release |
| POST | `/api/wake` | | wake from rest |
| POST | `/api/standby` | | put the console in rest mode |
| POST | `/api/reset` | | clear a stuck link: rest mode, wake, link (suspends running apps) |
| POST | `/api/text` | `{"text":"Netflix","submit":true,"wait":5}` | type into the open PS5 keyboard (`wait`: seconds to wait for it to open, max 10) |
| POST | `/api/keyboard` | `{"accept":false}` | close the PS5 keyboard (accept submits, else cancel) |
| GET | `/ws` | (WebSocket) | low-latency input stream |

The web UI drives everything over the WebSocket (`press` / `release` / `stick`
messages) for low latency. If a client disconnects mid-press (phone locks,
network blips, tab closes), the server releases what that client was holding and
leaves other clients' input alone, so nothing stays stuck down on the console.
Input sent while the session is still linking is not queued: the press that
started the link is applied once it is up, and the rest are dropped. When the
page is backgrounded (phone locked / tab hidden) it drops the socket and stops
polling to save resources, then reconnects and refreshes when you return to it.

> Button holds and stick positions persist on the console until changed, so each
> input is a single packet — no continuous streaming thread is needed. Menu
> auto-repeat for the D-pad is synthesized client-side (re-press on a timer).

### Deploying on the always-on desktop

The session credentials are not machine-bound — copy the profile you already
made, or re-run `login`/`register` on the desktop.

**Windows:** use the Docker setup below. Running natively also works, but
`netifaces` has no Windows wheels for supported Python versions, so it needs the
MSVC build tools:

1. Install **Python 3.13, 64-bit** and the **Visual Studio C++ Build Tools**.
2. `py -3.13 -m venv .venv && .venv\Scripts\pip install -e .`
3. Copy `~/.pyremoteplay/.profile.json` (from the machine you set up) to
   `%USERPROFILE%\.pyremoteplay\.profile.json` — or run `login` + `register` there.
4. `.venv\Scripts\python -m ps5rmtctl --host <console-ip> --user <psn-online-id> serve --bind <tailscale-ip>`
5. Allow Python through Windows Firewall on the chosen port (private networks).
6. To run at boot: Task Scheduler (trigger "At log on") or a service wrapper like NSSM.

> The interactive `remote` CLI is Unix-only (it uses `termios`); `serve` is
> cross-platform. On the Windows desktop you'll use `serve`.

**Linux** is simplest (`netifaces` builds readily) — same steps with Python 3.12+.

### Docker (Alpine)

A `Dockerfile` (Alpine, about 160 MB) and `docker-compose.yml` are included.

```bash
# your host/user/token go in .env (gitignored)
cp .env.example .env && $EDITOR .env
# seed the registration the container will use (copy the profile you made)
mkdir -p data/.pyremoteplay && cp ~/.pyremoteplay/.profile.json data/.pyremoteplay/
docker compose up -d --build
```

The port is published on the Docker host's localhost by default, so open
`http://127.0.0.1:8645/` there and sign in with the token. To reach it from other
devices, put an HTTPS reverse proxy in front (see below), or set
`PS5RMTCTL_PUBLISH_IP` in `.env` to the host's Tailscale IP.

#### Behind an HTTPS reverse proxy

Point the proxy at `127.0.0.1:8645`. WebSockets must be allowed through. Caddy
needs no extra options and already sends the `X-Forwarded-*` headers:

```
remote.example.com {
    reverse_proxy 127.0.0.1:8645
}
```

Then tell the server to trust the proxy. With a published port, the proxy's
connections arrive from the container network's gateway:

```bash
docker inspect ps5rmtctl \
  --format '{{range .NetworkSettings.Networks}}{{.Gateway}}{{end}}'
# add to .env:  PS5RMTCTL_TRUSTED_PROXIES=<that-address>
docker compose up -d
```

To confirm it, sign in and run `docker compose logs ps5rmtctl | grep "Signed in"`.
It should show your device's address rather than the gateway. Recreating the
Docker network can change the gateway, so check this again if you do.

#### Upgrading an existing deployment

This release changes sign-in. In order:

1. **Check the token length first.** The server now refuses to start with a token
   under 16 characters. This prints only the length:

   ```bash
   sed -n 's/^PS5RMTCTL_TOKEN=//p' .env | tr -d '\r\n' | wc -c
   ```

   If it is below 16, generate a new one and put it in `.env`:
   `python3 -c "import secrets; print(secrets.token_urlsafe(32))"`.
2. **Move API clients to the header.** `/api/*` and `/ws` no longer accept
   `?token=`, so scripts and monitors must send `Authorization: Bearer <token>`.
   `GET /api/buttons` stays open, so healthchecks keep working unchanged.
3. **Rebuild and restart:** `git pull && docker compose up -d --build`.
4. **Behind a proxy, set `PS5RMTCTL_TRUSTED_PROXIES`** as described above.
5. **Sign in once on each device.** Old `/?token=` bookmarks still sign you in and
   then redirect to a clean URL. The token the old page kept in browser storage
   is deleted automatically. Replace any shared link that contains the token.

Your registration in `./data` is not touched. To roll back, check out the previous
commit and run `docker compose up -d --build`.

#### Repeatable builds

The image installs exact versions from `requirements.lock`, with every download
verified by hash. `requirements-build.lock` does the same for the tool that
compiles `netifaces`. Both target Python 3.13 on musl, for x86_64 and aarch64. CI
fails if they no longer match `pyproject.toml`. After changing dependencies, or to
take updates (this needs [uv](https://docs.astral.sh/uv/)):

```bash
scripts/lock.sh            # after editing dependencies; keeps existing pins
scripts/lock.sh --upgrade  # move everything to the latest versions
```

The lock covers Python packages only. The `python:3.13-alpine` base image and
Alpine's compiler packages still follow their tags.

Notes:

- **Alpine/musl + gcc 14** needs `CFLAGS=-Wno-int-conversion` (the Dockerfile
  sets it) because netifaces' unused `gateways()` assumes glibc's `struct
  msghdr`. For zero workarounds, swap the base to `python:3.13-slim` (Debian).
- **Networking actually works through Docker's NAT.** A full Remote Play session
  + button input was confirmed from inside a bridge-NAT'd container — because we
  only use unicast UDP (no broadcast). So the default bridge + `-p 8645:8645`
  works on Docker Desktop (Windows/macOS) *and* Linux.
- On a **Linux** Docker host you can instead use `network_mode: host` (drop the
  `ports:` block) to sit directly on the LAN. Host mode does nothing useful on
  Docker Desktop — keep bridge there.
- The console IP must be reachable from the container; `PS5RMTCTL_HOST` takes
  the LAN IP. Mount `./data:/data` to persist credentials (`HOME=/data` in the image).

> Fallback if a future Docker/WSL2 networking change ever breaks the UDP path on
> Windows: enable WSL2 **mirrored networking** (`.wslconfig` →
> `[wsl2]\nnetworkingMode=mirrored`), which puts WSL/containers directly on the
> host LAN.

## Architecture

```
cli.py      argparse front-end, interactive raw-key remote, `serve` command
core.py     PS5 class: status / register / wake / one-shot async session + tap/hold
service.py  PS5Service: warm, self-healing, on-demand session for the daemon
teardown.py ends sessions completely; fixes what pyremoteplay leaves open
keyboard.py remote on-screen keyboard; fixes pyremoteplay's control-channel framing
server.py   aiohttp REST + WebSocket API, sign-in, Origin checks, idle auto-release
auth.py     session cookies, login rate limit, trusted-proxy + Origin helpers
webui.py    self-contained touch web UI served at /
buttons.py  friendly-name -> canonical-button resolution
config.py   default host/user/token storage under ~/.ps5rmtctl

Dockerfile, docker-compose.yml   Alpine container deploy (Python 3.13, bridge net)
requirements*.lock, scripts/lock.sh   hashed dependency locks for the image
.github/workflows/ci.yml         CI: lock check, offline tests + ruff on every push / PR
```

Status / registration / wake are synchronous (DDP UDP). The Remote Play session
is async and runs on an asyncio loop; `core.PS5.session()` is an async context
manager that connects with **no AV receiver** (blind) and yields a ready
`Controller`.

## Tests

```bash
.venv/bin/python tests/test_offline.py   # no hardware/network needed
```

These also run in CI (`.github/workflows/ci.yml`) on Python 3.12, 3.13 and 3.14
for every pull request and push to `main`, alongside `ruff` and the lock check.

## Limitations / notes

- One Remote Play session at a time; while linked, close/avoid the official
  Remote Play app (and vice versa). Unlink to hand the console back.
- The one-shot `tap`/`hold` CLI commands open and close a session each time (a
  few seconds of handshake). For rapid input use `remote` (holds a session) or
  the `serve` daemon (warm, on-demand session) + web UI.
- Phone control is the `serve` web UI over your network/Tailscale — no native
  app or Swift protocol re-port needed.
- Text entry uses the Remote Play keyboard messages (layout from Chiaki).
  pyremoteplay 0.7.6 only names them, so `keyboard.py` adds them and patches the
  library's control channel: it now frames messages, encrypts the payloads it
  sends, and advances the cipher only for messages that carry a payload.
