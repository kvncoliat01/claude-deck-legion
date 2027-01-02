import asyncio
import base64
import json
import os
import re
import sys
import time
import uuid

import decky

sys.path.insert(0, decky.DECKY_PLUGIN_DIR)
import deck_tools  # noqa: E402

HOME = decky.DECKY_USER_HOME
OAUTH_TOKEN_FILE = f"{HOME}/.local/state/claude-deck/secrets/oauth_token"
CLAUDE = os.path.join(HOME, ".local/bin/claude")
STATE_FILE = os.path.join(decky.DECKY_PLUGIN_SETTINGS_DIR, "state.json")
CHATS_DIR = os.path.join(decky.DECKY_PLUGIN_SETTINGS_DIR, "chats")  # history of past chats, one file each
MCP_CONFIG = os.path.join(decky.DECKY_PLUGIN_SETTINGS_DIR, "mcp.json")
STEAM_MCP = os.path.join(decky.DECKY_PLUGIN_DIR, "steam_mcp.py")
MAX_HISTORY = 400

# Permission presets shown in the UI, mapped to Claude Code permission modes.
MODES = {"ask": "default", "edits": "acceptEdits", "plan": "plan", "auto": "auto", "trust": "bypassPermissions"}
MODELS = ("default", "opus", "fable", "sonnet", "haiku")
THEMES = ("claude", "midnight", "tokyo", "minecraft", "steamos")
VOICES = ("off", "voice", "always")
MICS = ("auto", "builtin")
# How a hold-to-ask answer shows over a game: the caption (drawn on Steam's notification layer),
# a Steam notification (toast), or both. The Legion Go S defaults to both, because the caption
# can stay hidden behind the game there until the Quick Access Menu opens.
POPUPS = ("caption", "toast", "both")
# Hold-to-talk and dictation chords: presets like "l4r4", "off", or recorded "m:<low>:<high>" masks.
GAMES_DIR = os.path.join(HOME, ".local/share/claude-deck/games")  # per-game notes Claude keeps
# This fork (Legion Go S support) checks its own public repo for updates: updates/latest.json
# ({"version", "zip", "sha256", "notes"}) next to the zip, and GitHub releases if any are made.
# No token: the repo is public. The voice setup can still fall back to the original project's
# release for the prebuilt whisper-cli.
REPO = "kvncoliat01/claude-deck-legion"
UPSTREAM_REPO = "RyanWReid/claude-deck"
RELEASES_API = f"https://api.github.com/repos/{REPO}/releases/latest"
UPSTREAM_RELEASES_API = f"https://api.github.com/repos/{UPSTREAM_REPO}/releases/latest"
UPDATE_ASSET = "claude-deck.zip"
UPDATES_RAW = f"https://raw.githubusercontent.com/{REPO}/master/updates/"
# Send report uploads to a separate PRIVATE repo, with a fine-grained token the user pastes once
# (Contents: Read and write on that repo only). The token stays on the handheld, readable only by
# its owner, and is never logged, shown or put in a report. Without a token the report is only
# copied to the clipboard and saved locally.
REPORTS_REPO = "kvncoliat01/claude-deck-reports"
SSH_RULE_FILE = "/etc/polkit-1/rules.d/49-claude-deck-sshd.rules"
REPORT_TOKEN_FILE = os.path.join(HOME, ".local/state/claude-deck/secrets/reports-token")
UPDATE_ZIP_RE = re.compile(r"^claude-deck-\d+(\.\d+){1,3}\.zip$")
UPDATE_DIR = os.path.join(HOME, ".cache/claude-deck/update")
VOICE_FILES = {  # what setup_voice downloads into ~/.local/share/claude-deck
    "piper": "https://github.com/rhasspy/piper/releases/download/2023.11.14-2/piper_linux_x86_64.tar.gz",
    "voice": "https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_US/lessac/medium/en_US-lessac-medium.onnx",
    "whisper_model": "https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-base.en.bin",
}
TAP_SECONDS = 0.3  # a press shorter than this isn't a question  # spoken replies: never, when you talked, every reply
VOICE_HINT = ("voice. Your reply will be read aloud, so answer in one to three short spoken "
              "sentences with no lists, headings or code unless the user asks for detail.")

# Runs without a card. Everything else that changes something asks first (in "ask" mode).
SAFE_TOOLS = [
    "Read", "Glob", "Grep", "WebSearch", "WebFetch", "TodoWrite", "Task", "Agent",
    "mcp__steam__list_games", "mcp__steam__game_info", "mcp__steam__running_games",
    "mcp__steam__get_performance", "mcp__steam__tdp_plugins", "mcp__steam__perf_check", "mcp__steam__list_compat_tools",
    "mcp__steam__set_compat_tool", "mcp__steam__set_launch_options", "mcp__steam__launch_game",
    "mcp__steam__screenshot", "mcp__steam__sign_in", "mcp__steam__backup_saves", "mcp__steam__list_backups",
    "Bash(flatpak list*)", "Bash(flatpak info*)", "Bash(flatpak search*)", "Bash(df *)", "Bash(free*)",
    "Bash(ps *)", "Bash(uptime*)", "Bash(ip addr*)", "Bash(nmcli*)", "Bash(cat /sys/*)", "Bash(sensors*)",
    "Edit(~/.local/share/claude-deck/games/**)", "Write(~/.local/share/claude-deck/games/**)",
    "Bash(systemctl --user list-*)", "Bash(systemctl --user status *)", "Bash(journalctl --user *)",
]
DENY_TOOLS = ["Read(~/.ssh/**)", "Read(~/.claude/.credentials.json)", "Read(~/.local/state/claude-deck/secrets/**)"]

# Hard policy, enforced by a PreToolUse hook callback so no mode can bypass it.
DENY_BASH = [
    (re.compile(r"(^|[\s;&|(`])(sudo|pkexec|doas|su)\s"), "root access is off-limits from the plugin"),
    (re.compile(r"steamos-readonly\s+disable"), "unlocking the read-only OS partition"),
    (re.compile(r"(^|[\s;&|])passwd\b"), "changing passwords"),
    (re.compile(r"\b(mkfs|wipefs|fdisk|parted)\b|\bdd\b[^\n]*\bof=/dev/"), "disk formatting/partitioning"),
    (re.compile(r"rm\s+(-\w*\s+)*(/|~|\$HOME|/home/deck)/?(\s|$)"), "deleting the home or root directory"),
]
ASK_BASH = re.compile(r"(^|[\s;&|(])(rm|rmdir|shred|systemctl|reboot|poweroff|shutdown|kill|pkill|killall)\b"
                      r"|flatpak\s+(uninstall|remove)|steamos-update|>\s*~?/?\S*\.(vdf|acf)\b")

SYSTEM_PROMPT = """You are running inside the "Claude" Decky Loader plugin on the user's Steam Deck, \
usually in Game Mode. It is a chat app: the user talks to you like a chatbot, in a chat window or \
the narrow Quick Access Menu, typing with a controller and on-screen keyboard. So:
- Be conversational and friendly. Happily chat about anything (games, questions, ideas), not \
only Deck tasks. Ask a short follow-up question when it helps.
- Keep replies short and plain: short paragraphs, simple bullet lists and **bold** are fine; \
no tables, no wide code blocks.
- When you need the user to choose, use the AskUserQuestion tool with 2-4 short options: \
picking with the d-pad is much easier than typing.
- Act directly instead of asking the user to run commands; there is no terminal in Game Mode.
- Actions that change things may show the user an Approve/Deny card. If one is denied, accept it \
and offer an alternative; don't retry the same thing. Some actions (sudo, unlocking the OS \
partition, formatting disks) are blocked outright by plugin policy.
- Use the `steam` MCP tools to manage games: list/launch/stop games, launch options, Proton \
versions, performance (FPS limit, TDP, refresh rate). Changing performance settings always shows \
the user an approval card first; say what you'd change and why. An FPS cap is a maximum: it \
can't make a game run faster. Only bring that up when the user says the game runs below the cap it should \
have; a game held at a lower number than you set usually means another cap (like the Quick Access slider) \
is still applied, so say that instead. `steam_js` runs arbitrary JavaScript in \
Steam's UI context (SteamClient, appStore, collectionStore, settingsStore...) for anything else.
- Performance tools only work while Steam is in Game Mode.
- Each user message may start with a <deck_context> block (current game, battery, performance \
settings) gathered automatically; the user didn't type it, so use it silently. "This game" means \
the running game in it. A message may include a screenshot of the screen; `steam.screenshot` \
takes a fresh one. If the user asks about what's on screen ("what's happening", "where do I \
go", "what does this say") and no screenshot is attached, take one with `steam.screenshot` and \
Read it before answering. For game help, give the next concrete step first, keep it spoiler-light \
unless asked, and say which part of the screen you mean. Messages may come from voice input, so \
forgive odd words.
- When anything needs the user to sign in or give a password/token, use `steam.sign_in` so it \
happens inside the chat; never send them to Desktop Mode or a terminal. Prefer device-code or \
paste-back flows: start the login command in the background first, read its URL/code, call \
sign_in, then wait for the command to finish. Use ask_for='secret' for passwords and tokens.
- You run as user `deck` without root. Install software as Flatpaks (`flatpak install --user`) \
or inside the `dev` distrobox, never with pacman on the host.
- Never modify the files, prefixes or launch options of games with anti-cheat (most online \
multiplayer games); explain the risk and stop.
- Before anything that could damage a game's saves (changing its Proton version, installing \
mods, deleting or moving its files, wiping its prefix), back up its saves with \
`steam.backup_saves` and say so in one short line. `steam.restore_backup` puts them back.
- Game notes: <deck_context> may name a notes file for the running game. Read it when helping \
with that game, and add short durable facts worth remembering next time (where the user is \
stuck or headed, mods and settings that worked, preferences). Keep it under ~40 lines.
- Work that should happen later or keep going after this chat (overnight save backups, waiting \
for a download, a reminder) goes in a transient systemd user unit named `claude-<short-name>`: \
`systemd-run --user --unit=claude-x --on-calendar=... ` or `--on-active=...`, wrap long work in \
`systemd-inhibit --what=sleep --why="Claude: ..."` so the Deck stays awake only while it runs, \
and finish with `notify-send "Claude" "<result>"` so the user sees it. The plugin lists these \
under Jobs. Timers only fire while the Deck is awake."""


# Claude Code's ways of saying the login is gone (expired OAuth, logged out, bad key).
_AUTH_RE = re.compile(r"Failed to authenticate|OAuth (session|token)[^\n]*(expired|revoked|invalid)|"
                      r"authentication_failed|Not logged in|Please run /login|Invalid API key|invalid x-api-key", re.I)
_ANSI_RE = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b\[[0-9;?]*[ -/]*[@-~]")
SIGNED_OUT_MSG = "You're signed out of Claude. Tap Sign in at the top, then send your message again."


def _clip(s, n):
    s = str(s)
    return s if len(s) <= n else s[: n - 1] + "…"


STEP_LABELS = {
    "mcp__steam__list_games": "Looked through your library", "mcp__steam__game_info": "Checked game details",
    "mcp__steam__running_games": "Checked what's running", "mcp__steam__get_performance": "Read performance settings",
    "mcp__steam__set_performance": "Changed performance settings", "mcp__steam__list_compat_tools": "Listed Proton versions",
    "mcp__steam__set_compat_tool": "Changed the Proton version", "mcp__steam__set_launch_options": "Set launch options",
    "mcp__steam__launch_game": "Launched a game", "mcp__steam__stop_game": "Stopped a game",
    "mcp__steam__screenshot": "Looked at your screen", "mcp__steam__sign_in": "Asked you to sign in",
    "mcp__steam__steam_js": "Worked inside Steam", "WebSearch": "Searched the web", "WebFetch": "Read a web page",
    "Read": "Read a file", "Write": "Wrote a file", "Edit": "Edited a file", "Glob": "Looked for files",
    "Grep": "Searched files", "TodoWrite": "Updated its to-do list", "Task": "Started a helper", "Agent": "Started a helper",
}


def _step_label(name, inp):
    """Plain-English one-liner for a tool step; the raw command goes in the details."""
    inp = inp if isinstance(inp, dict) else {}
    desc = (inp.get("description") or "").strip()
    if desc and name not in ("Task", "Agent"):
        return _clip(desc[0].upper() + desc[1:], 90)
    if name in ("Read", "Write", "Edit") and inp.get("file_path"):
        return f"{STEP_LABELS[name]}: {os.path.basename(inp['file_path'])}"
    if name == "WebSearch" and inp.get("query"):
        return _clip(f"Searched the web for “{inp['query']}”", 90)
    if name == "mcp__steam__launch_game" or name == "mcp__steam__game_info":
        return STEP_LABELS[name]
    return STEP_LABELS.get(name) or ("Ran a command" if name == "Bash" else _pretty_tool(name))


def _tool_summary(name, inp):
    if not isinstance(inp, dict):
        return ""
    for key in ("command", "file_path", "pattern", "url", "query", "description", "code"):
        if key in inp:
            return _clip(inp[key], 160)
    return _clip(json.dumps(inp), 160) if inp else ""


def _pretty_tool(name):
    return name.replace("mcp__steam__", "steam.")


PERF_CHECK_PROMPT = ("Run a performance check: call the perf_check tool and show me its whole output in one code "
                     "block, then say in one line where it was saved. Don't change anything.")
SMOOTHER_PROMPT = "Make it smoother"
SMOOTHER_TASK = (
    "The user tapped Make it smoother: the running game feels laggy or choppy. 1. Read the current "
    "performance settings with get_performance (and tdp_plugins if a TDP plugin is installed). 2. Search "
    "the web for recommended {device} / SteamOS settings for this game: in-game graphics settings, FSR or "
    "upscaling, FPS cap, refresh rate, TDP and Proton version. Prefer recent sources and say where each "
    "tip came from. 3. Suggest a short list, the biggest win first, at most 6 items. Split it into what "
    "you can change yourself (FPS cap, refresh rate, TDP; each asks the user first with an approval card) "
    "and in-game settings the user sets in the game's menu. If a TDP plugin is in charge, say what it has "
    "set and leave the TDP to it. Don't change anything until the user says which to apply.")


def _system_prompt():
    """SYSTEM_PROMPT with the handheld it's really running on."""
    name = deck_tools.device_name()
    text = SYSTEM_PROMPT.replace("the user's Steam Deck", f"the user's {name}")
    if deck_tools.device() != "steam_deck":
        text = re.sub(r"\bDeck\b", "handheld", text)  # "only Deck tasks", "the Deck stays awake"...
    if deck_tools.device() == "legion_go_s":
        text += ("\n- This handheld is a Lenovo Legion Go S running SteamOS, not a Steam Deck. When hardware "
                 "matters (buttons, screen, performance, battery, mods, compatibility reports), give advice "
                 "for the Legion Go S: its 8-inch 1920x1200 screen (up to 120 Hz with VRR), its TDP range "
                 "(get_performance's tdp_range, 5-33 W), and its buttons: Legion and QAM "
                 "buttons, two back paddles Y1 (left) and Y2 (right), no L5/R5 and no left trackpad. "
                 "Steam Deck compatibility ratings are a rough guide only, because the screen and chip differ."
                 "\n- TDP: set_performance's result already includes the handheld's real power limit "
                 "(hardware_tdp_watts, read from the firmware after the change), and get_performance shows it "
                 "too. Don't check it separately with Bash or any other command, before, during or after the "
                 "change: each extra check needs its own approval from the user."
                 "\n- FPS cap: when set_performance's result has a tdp_note, a TDP limit is on that can hold the FPS "
                 "below the cap (at 11 W a game can stay near 60 FPS with no cap), so mention it."
                 "\n- Steam saves the TDP limit per game. Whenever you set or report a TDP limit, say which "
                 "game it applies to by name (set_performance's applies_to). If the game has no profile of its "
                 "own, say that it went into the general profile, which every game without its own profile uses.")
    try:
        plugins = deck_tools.tdp_plugins()
    except Exception:
        plugins = []
    if plugins:
        names = ", ".join(p["name"] for p in plugins)
        text += (f"\n- TDP plugins installed: {names}. They set the TDP themselves, often per game, so Steam's TDP "
                 "setting may not decide the real limit. Before any TDP advice or change, call `steam.tdp_plugins` "
                 "(or read get_performance's tdp_plugins), tell the user what the plugin has set for the game, and "
                 "don't override it: a change goes through that plugin's own panel, by the user.")
    return text


def _env():
    env = dict(os.environ)
    # Decky's bundled Python leaks its own library paths; they break normal binaries.
    for k in ("LD_LIBRARY_PATH", "PYTHONHOME", "PYTHONPATH"):
        env.pop(k, None)
    uid = os.getuid()
    env.update({
        "HOME": HOME,
        "USER": "deck",
        "PATH": f"{HOME}/.local/bin:/usr/local/bin:/usr/bin:/bin",
        "XDG_RUNTIME_DIR": f"/run/user/{uid}",
        "DBUS_SESSION_BUS_ADDRESS": f"unix:path=/run/user/{uid}/bus",
        "DISPLAY": env.get("DISPLAY", ":0"),
        "TERM": "dumb",
        # Lets user hooks tell plugin turns apart (e.g. skip desktop notifications; we toast ourselves).
        "CLAUDE_DECK_PLUGIN": "1",
        # sign_in blocks until the user finishes logging in (up to 15 min).
        "MCP_TOOL_TIMEOUT": "1000000",
    })
    # Optional long-lived token from `claude setup-token`; survives the OAuth logouts that /login can't.
    try:
        with open(OAUTH_TOKEN_FILE) as f:
            token = f.read().strip()
        if token:
            env["CLAUDE_CODE_OAUTH_TOKEN"] = token
    except OSError:
        pass
    return env


def _transcript_exists(sid):
    """True if Claude Code still has the transcript `--resume sid` would load (cwd is HOME)."""
    base = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.join(HOME, ".claude")
    slug = re.sub(r"[^A-Za-z0-9]", "-", HOME)
    return os.path.exists(os.path.join(base, "projects", slug, f"{sid}.jsonl"))


def _ssl():
    """Decky's bundled Python has no CA bundle; use the system's."""
    import ssl
    for ca in ("/etc/ssl/certs/ca-certificates.crt", "/etc/ca-certificates/extracted/tls-ca-bundle.pem"):
        if os.path.exists(ca):
            return ssl.create_default_context(cafile=ca)
    return ssl.create_default_context()


def deck_policy(inp):
    """PreToolUse hook: hard denies and forced approval cards. {} means no opinion."""
    tool = inp.get("tool_name", "")
    ti = inp.get("tool_input") or {}

    def out(decision, reason):
        return {"hookSpecificOutput": {"hookEventName": "PreToolUse",
                                       "permissionDecision": decision, "permissionDecisionReason": reason}}

    if tool == "Bash":
        cmd = ti.get("command", "")
        if "distrobox enter" not in cmd:
            for rx, why in DENY_BASH:
                if rx.search(cmd):
                    return out("deny", f"Blocked by plugin policy: {why}.")
        if ASK_BASH.search(cmd) and inp.get("permission_mode") != "bypassPermissions":
            return out("ask", "Deletes, stops or changes system state.")
    elif tool == "mcp__steam__set_performance" and inp.get("permission_mode") != "bypassPermissions":
        # TDP, FPS cap and refresh rate changes always ask first (Full trust aside), in Auto too.
        return out("ask", "Changes the performance settings (TDP, FPS cap or refresh rate).")
    elif tool == "mcp__steam__steam_js" and inp.get("permission_mode") != "bypassPermissions":
        if re.search(r"Uninstall|Delete|Remove|SetSetting|Terminate|Shutdown|Restart|Factory", ti.get("code", "")):
            return out("ask", "Changes Steam settings or removes something.")
    return {}


async def _image_block(path):
    """Screenshot as an inline image block, re-encoded to JPEG to keep it small."""
    data, media = None, "image/png"
    jpg = path.rsplit(".", 1)[0] + ".jpg"
    try:
        p = await asyncio.create_subprocess_exec(
            "ffmpeg", "-y", "-loglevel", "error", "-i", path, "-vf", "scale='min(1280,iw)':-2", "-q:v", "4", jpg,
            env=deck_tools.clean_env(), stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
        if await asyncio.wait_for(p.wait(), 20) == 0 and os.path.exists(jpg):
            path, media = jpg, "image/jpeg"
    except Exception:
        pass
    with open(path, "rb") as f:
        data = base64.b64encode(f.read()).decode()
    return {"type": "image", "source": {"type": "base64", "media_type": media, "data": data}}


DROP_TIMEOUT = 600  # the phone page for the sign-in code closes after 10 minutes at most
DROP_PAGE = """<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="referrer" content="no-referrer"><title>Claude sign-in code</title><style>
body{font-family:system-ui,sans-serif;background:#1A1918;color:#F5F4EF;margin:0;padding:24px;max-width:480px}
h1{font-size:20px}p{color:#C2C0B6;line-height:1.5}textarea{width:100%;box-sizing:border-box;height:110px;font-size:16px;
padding:10px;border-radius:10px;border:1px solid #555;background:#262624;color:#F5F4EF}
button{margin-top:14px;width:100%;height:48px;font-size:17px;border:0;border-radius:10px;background:#D97757;color:#fff}
</style></head><body><h1>{title}</h1><p>{text}</p>{form}</body></html>"""
DROP_FORM = """<form method="post" autocomplete="off"><textarea name="code" placeholder="Paste the code here" autofocus
spellcheck="false" autocapitalize="off"></textarea><button type="submit">Send to my handheld</button></form>"""


def _lan_ip():
    """This handheld's address on the local network, or None if it isn't a private (home) network."""
    import ipaddress
    import socket
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sk:
            sk.connect(("192.0.2.1", 9))  # no packet is sent; this only picks the outgoing interface
            ip = sk.getsockname()[0]
    except OSError:
        return None
    a = ipaddress.ip_address(ip)
    return ip if a.is_private and not a.is_loopback else None


class CodeDrop:
    """A one-page web server for pasting the Claude sign-in code from a phone on the same Wi-Fi.

    It listens only on the handheld's home-network address, at a random port and a random
    one-time path, takes one code, then stops. It also stops after DROP_TIMEOUT, after a few
    wrong paths, or when sign-in ends. The code is passed straight to the sign-in and is
    never logged or saved."""

    def __init__(self, submit, title="Sign in to Claude", prompt="Paste the code Claude showed you after signing in, then tap Send.",
                 done=("Signed in", "You're signed in on your handheld. You can close this page."),
                 fail="The code wasn't accepted. Start sign-in again on your handheld.", event="claude_login_drop"):
        self.submit = submit  # async (code) -> {"ok": ...} or {"error": ...}
        self.title, self.prompt, self.done, self.fail, self.event = title, prompt, done, fail, event
        self.server = None
        self.token = None
        self.url = None
        self.used = False
        self.misses = 0
        self.timer = None

    async def start(self):
        import secrets
        ip = _lan_ip()
        if not ip:
            return None
        self.token = secrets.token_urlsafe(18)
        self.server = await asyncio.start_server(self._client, host=ip, port=0)
        port = self.server.sockets[0].getsockname()[1]
        self.url = f"http://{ip}:{port}/{self.token}"
        self.timer = asyncio.get_running_loop().call_later(DROP_TIMEOUT, lambda: asyncio.ensure_future(self.stop()))
        decky.logger.info("sign-in code page open on the local network (port %s)", port)
        return self.url

    async def stop(self):
        if self.timer:
            self.timer.cancel()
            self.timer = None
        server, self.server = self.server, None
        if server:
            server.close()
            decky.logger.info("sign-in code page closed")

    @staticmethod
    def _page(title, text, form=""):
        import html
        return DROP_PAGE.replace("{title}", html.escape(title)).replace("{text}", html.escape(text)).replace("{form}", form)

    async def _client(self, reader, writer):
        status, body = 404, self._page("Not found", "This page isn't here.")
        try:
            head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 10)
            if len(head) > 8192:
                raise ValueError("header too long")
            lines = head.decode("latin-1").split("\r\n")
            method, path = (lines[0].split(" ") + ["", ""])[:2]
            headers = {k.strip().lower(): v.strip() for k, _, v in (ln.partition(":") for ln in lines[1:] if ln)}
            import hmac
            if not hmac.compare_digest(path.split("?")[0].encode(), f"/{self.token}".encode()):
                if "favicon" not in path and "apple-touch-icon" not in path:  # phones ask for these
                    self.misses += 1
                if self.misses >= 5:  # someone is guessing: close the page
                    asyncio.ensure_future(self.stop())
            elif self.used:
                status, body = 410, self._page("Already used", "This link has been used. Start sign-in again on your handheld for a new one.")
            elif method == "GET":
                status, body = 200, self._page(self.title, self.prompt, DROP_FORM)
            elif method == "POST":
                n = int(headers.get("content-length") or 0)
                if not 0 < n <= 4096:
                    raise ValueError("bad length")
                from urllib.parse import parse_qs
                code = (parse_qs((await asyncio.wait_for(reader.readexactly(n), 10)).decode(errors="replace")).get("code") or [""])[0].strip()
                if not code:
                    status, body = 200, self._page(self.title, "That was empty. Paste it and tap Send.", DROP_FORM)
                else:
                    self.used = True
                    await decky.emit(self.event, {"phase": "received"})
                    r = await self.submit(code)
                    code = None
                    if r.get("ok"):
                        status, body = 200, self._page(*self.done)
                    else:
                        status, body = 200, self._page("That didn't work", self.fail)
                    await decky.emit(self.event, {"phase": "done", **{k: r.get(k) for k in ("ok", "error", "plan")}})
                    asyncio.ensure_future(self.stop())
            else:
                status = 405
        except Exception:
            status, body = 400, self._page("Something went wrong", "Try again.")
        data = body.encode()
        reason = {200: "OK", 400: "Bad Request", 404: "Not Found", 405: "Method Not Allowed", 410: "Gone"}[status]
        try:
            writer.write((f"HTTP/1.1 {status} {reason}\r\nContent-Type: text/html; charset=utf-8\r\n"
                          f"Content-Length: {len(data)}\r\nCache-Control: no-store\r\nReferrer-Policy: no-referrer\r\n"
                          "X-Frame-Options: DENY\r\nConnection: close\r\n\r\n").encode() + data)
            await writer.drain()
        finally:
            writer.close()


# Seconds after an approval card appears before Y1 + A / Y1 + B answer it (v1.0.21, Kevin's ask).
APPROVAL_GUARD_S = 1.5


def _exit_backstop(delay, kids=lambda: [], why="unload: ended by backstop"):
    """End the plugin's process `delay` s from now if it's still here, killing its child processes first,
    so Decky never has to force-close it. Runs on its own thread, so it works even when the event loop
    has stalled (test15: the loop stopped after the first await in _unload; Kevin, Jan 2)."""
    import signal
    import threading

    def go():
        try:
            for p in kids():
                try:
                    if p is not None and p.returncode is None:
                        p.kill()
                except Exception:
                    try:
                        os.kill(p.pid, signal.SIGKILL)
                    except Exception:
                        pass
            try:
                decky.logger.info(why)
            except Exception:
                pass
            import logging
            logging.shutdown()
        finally:
            os._exit(0)

    t = threading.Timer(delay, go)
    t.daemon = True
    t.start()
    return t


def _version_tuple(v):
    """"1.0.21" -> (1, 0, 21, 0). A test build like "1.0.21-test" sorts just below its release,
    (1, 0, 21, -1), so the update check still offers the real 1.0.21 over it."""
    core, _, tag = (v or "").strip().partition("-")
    nums = [int(x) for x in re.findall(r"\d+", core)[:3]]
    nums += [0] * (3 - len(nums))
    return tuple(nums) + ((-1,) if tag else (0,))


def _update_error(e):
    msg = str(e)
    if "404" in msg:
        return "No release has been published yet."
    if "403" in msg or "429" in msg:
        return "GitHub is limiting checks right now. Try again in a while."
    return f"Couldn't reach GitHub: {msg}"


def _fetch_update(url):
    """Download a release zip into UPDATE_DIR, make sure it's this plugin, return (path, sha256)."""
    import hashlib
    import urllib.request
    import zipfile
    os.makedirs(UPDATE_DIR, exist_ok=True)
    path, tmp = os.path.join(UPDATE_DIR, UPDATE_ASSET), os.path.join(UPDATE_DIR, UPDATE_ASSET + ".part")
    h = hashlib.sha256()
    req = urllib.request.Request(url, headers={"User-Agent": "claude-deck"})
    with urllib.request.urlopen(req, timeout=60, context=_ssl()) as r, open(tmp, "wb") as f:
        while chunk := r.read(1 << 16):
            if f.tell() + len(chunk) > 50 << 20:
                raise RuntimeError("the update file is unexpectedly large")
            h.update(chunk)
            f.write(chunk)
    with zipfile.ZipFile(tmp) as z:
        names = z.namelist()
        if any(n.startswith("/") or ".." in n.split("/") for n in names):
            raise RuntimeError("the update zip has unsafe paths")
        if not all(n.startswith("claude-deck/") for n in names) or "claude-deck/plugin.json" not in names:
            raise RuntimeError("the update zip isn't this plugin")
        if json.loads(z.read("claude-deck/plugin.json")).get("name") != "Claude":
            raise RuntimeError("the update zip is a different plugin")
    os.replace(tmp, path)
    return path, h.hexdigest()


class Plugin:
    async def _main(self):
        self.proc = None
        self.reader = None
        self.ready = None  # future resolved once `initialize` answers
        self.ctrl = {}  # control request id -> future
        self.asks = {}  # pending approval cards: request id -> card
        # Busy tracking. The CLI may fold several queued messages into one turn (one result, one
        # echo), so track what it has taken (echoes) and the turn itself, not result counts.
        self.inflight = 0  # user messages written and not yet taken into a turn
        self.turn_active = False
        self.turn_spoken = False
        self.stopping = False
        self.running = False
        self.session_id = None
        self.history = []
        self.usage = None
        self.info = {}
        self.mode = "ask"
        self.model = "default"
        self.theme = "claude"
        self.voice = "voice"
        self.spoken = []  # per queued user message: was it spoken?
        self.turn_text = []  # Claude's text so far in the current turn
        self.tts_buf = ""  # streamed reply text not yet spoken
        self.tts_on = False  # speaking this turn as it streams
        self.tts_code = False  # inside a code block (not spoken)
        self.speaker = deck_tools.Speaker()
        self.ptt, self.dictate = deck_tools.default_chords()
        self.popup = None  # POPUPS, or None for this handheld's default
        self.mic = "auto"  # "auto": Bluetooth headset mic when connected, else built-in; "builtin"
        self.chats = {}  # session id -> {title, appid, game, updated}
        self.chat_meta = {}  # meta for the current chat until it has a session id
        self.game_threads = True  # questions asked in a game go to that game's own chat
        self.login_proc = None
        self.auth_lost = False  # this turn failed because the login is gone
        self.ptt_role = None
        self.caption_up = False  # the over-game caption is showing (frontend tells us)
        self.ptt_t0 = 0
        self.ptt_shot = None
        self.remote_url = None
        self.recorder = deck_tools.Recorder(log=decky.logger.info)
        self._load()
        self.recorder.mic = self.mic
        self.chords = deck_tools.ChordWatcher(self._ptt_down, self._ptt_up, decky.logger.info)
        self.approval_buttons = deck_tools.ApprovalButtons()
        self.input_block = deck_tools.InputBlocker(lambda m: decky.logger.info("approval: %s", m))
        self.input_for = set()  # approvals shown over the game that hold the game's input
        self.chords.on_words = self._approval_keys
        self._bind_chords()
        self.chords.start()
        with open(MCP_CONFIG, "w") as f:
            json.dump({"mcpServers": {"steam": {
                "command": "/usr/bin/python3", "args": [STEAM_MCP]}}}, f)
        decky.logger.info("Claude plugin loaded (session %s)", self.session_id)

    async def _unload(self):
        # While Decky stops the plugin, nothing reads our messages any more, and an emit from the Claude
        # process's reader (it ends when Claude is closed) blocked the whole loop: test8 and test12
        # logged controller, mic and voice but never "claude took", and Decky killed it at 5 s.
        async def _no_emit(*a, **k):
            return None
        decky.emit = _no_emit
        # Decky sends SIGTERM and kills the plugin 5 s later. Its own shutdown runs this, then stops the
        # loop and exits, but Python then waits for any leftover thread (a download, a slow helper), and
        # test4's 3.5 s limit on these steps alone still missed Decky's 5 s (Kevin's installs, Jan 1).
        # So the steps share 2.5 s and each is timed in the log; the backstop below ends the process at 2 s.
        t0 = time.time()
        try:
            self.input_block.release("Claude stopped")
        except Exception:
            pass
        # Kevin (Jan 2): test15 still stopped after the first await (no timeout line), so nothing below
        # may depend on the event loop. Before any await: ask Claude to close, and start a 2 s timer on
        # its own thread that kills whatever is left and ends the plugin.
        try:
            if self.proc is not None and self.proc.returncode is None:
                self.stopping = True
                self.proc.terminate()
        except Exception:
            pass
        _exit_backstop(2.0, lambda: [self.proc, getattr(self.recorder, "proc", None), getattr(self.speaker, "proc", None)])

        async def timed(name, coro):
            t = time.time()
            try:
                await coro
            finally:
                decky.logger.info("unload: %s took %.1f s", name, time.time() - t)

        steps = [timed("controller", self.chords.stop()), timed("mic", self.recorder.cancel()),
                 timed("voice", self.speaker.stop()), timed("claude", self._kill(fast=True))]
        try:
            await asyncio.wait_for(asyncio.gather(*steps, return_exceptions=True), 2.5)
        except asyncio.TimeoutError:
            decky.logger.info("unload: still stopping after 2.5 s, ending it")
        for proc in (self.proc, getattr(self.recorder, "proc", None), getattr(self.speaker, "proc", None)):
            try:
                if proc and proc.returncode is None:
                    proc.kill()
            except Exception:
                pass
        decky.logger.info("unload: done in %.1f s", time.time() - t0)

    # --- persistence ---------------------------------------------------------
    def _load(self):
        try:
            with open(STATE_FILE) as f:
                data = json.load(f)
            self.session_id = data.get("session_id")
            self.history = data.get("history", [])
            self.usage = data.get("usage")
            self.mode = data.get("mode", "ask") if data.get("mode") in MODES else "ask"
            self.model = data.get("model", "default") if data.get("model") in MODELS else "default"
            self.theme = data.get("theme") if data.get("theme") in THEMES else "claude"
            self.voice = data.get("voice") if data.get("voice") in VOICES else "voice"
            ptt, dictate = deck_tools.default_chords()
            # A chord saved for buttons this handheld doesn't have (L5/R5 on a Legion Go S) goes back
            # to this handheld's default, or it could never be pressed.
            ok = lambda c: deck_tools.valid_chord(c) and deck_tools.reachable(c)  # noqa: E731
            self.ptt = data.get("ptt") if ok(data.get("ptt")) else ptt
            self.dictate = data.get("dictate") if ok(data.get("dictate")) else dictate
            self.mic = data.get("mic") if data.get("mic") in MICS else "auto"
            self.popup = data.get("popup") if data.get("popup") in POPUPS else None
            self.chats = data.get("chats", {})
            self.chat_meta = data.get("chat_meta", {})
            self.game_threads = data.get("game_threads", True)
        except (OSError, ValueError):
            pass

    def _save(self):
        tmp = STATE_FILE + ".tmp"
        with open(tmp, "w") as f:
            json.dump({"session_id": self.session_id, "history": self.history, "usage": self.usage,
                       "mode": self.mode, "model": self.model, "theme": self.theme,
                       "voice": self.voice, "ptt": self.ptt,
                       "dictate": self.dictate, "chats": self.chats, "chat_meta": self.chat_meta,
                       "game_threads": self.game_threads, "mic": self.mic, "popup": self.popup}, f)
        os.replace(tmp, STATE_FILE)

    async def _push(self, kind, text, **extra):
        entry = {"kind": kind, "text": text, "ts": time.time(), **extra}
        self.history.append(entry)
        del self.history[:-MAX_HISTORY]
        self._save()
        await decky.emit("claude_event", entry)

    async def _set_running(self, value):
        if value != self.running:
            self.running = value
            await decky.emit("claude_status", value)

    # --- frontend API ----------------------------------------------------------
    async def get_state(self):
        return {"history": self.history, "running": self.running, "asks": list(self.asks.values()),
                "usage": self.usage, "mode": self.mode, "model": self.model, "theme": self.theme,
                "voice": self.voice, "can_speak": self.speaker.available(), "speaking": self.speaker.active,
                "ptt": self.ptt, "dictate": self.dictate, "game_threads": self.game_threads,
                "chat_title": self.chat_meta.get("title"), "chat_game": self.chat_meta.get("game"),
                "ptt_label": deck_tools.chord_label(self.ptt), "dictate_label": deck_tools.chord_label(self.dictate),
                "remote_url": self.remote_url, "account": self.info.get("account"),
                "device": deck_tools.device(), "device_name": deck_tools.device_name(),
                "chord_presets": [{"id": i, "label": l} for i, l in deck_tools.PRESET_MENUS[deck_tools.device()]],
                "shared_with_games": list(deck_tools.SHARED_WITH_GAMES),
                "popup": self.popup or ("both" if deck_tools.device() == "legion_go_s" else "caption")}

    async def set_popup(self, popup):
        if popup not in POPUPS:
            return False
        self.popup = popup
        self._save()
        return True

    async def set_mic(self, mic):
        if mic not in MICS:
            return False
        self.mic = self.recorder.mic = mic
        self._save()
        return True

    async def mic_in_use(self):
        return {"mic": self.mic, "label": await self.recorder.mic_in_use()}

    async def controller_input(self):
        """Live view of what the controller reader sees (Settings > Controller input), so a
        Legion Go S button map can be checked and sent back if something is off."""
        return self.chords.debug()

    async def send(self, prompt, context=None, screenshot=None, spoken=False):
        """Post a message. If Claude is busy it is answered next, like a chat.

        `context` is Deck status gathered by the frontend; `screenshot` a path from snap().
        Both reach Claude but only the typed text shows in the chat."""
        prompt = (prompt or "").strip()
        if not prompt and not screenshot:
            return False
        await self._game_thread(context)
        shown = prompt or "What's on my screen?"
        self._note_chat(shown, context)
        await self._push("user", shown, **({"image": True} if screenshot else {}))
        content = []
        if screenshot:
            try:
                content.append(await _image_block(screenshot))
            except OSError as e:
                await self._push("tool_error", f"Couldn't attach the screenshot: {e}")
        if spoken and self.voice != "off":
            context = dict(context or {}, Input=VOICE_HINT)
        content.append({"type": "text", "text": self._with_context(shown, context)})
        try:
            await self._ensure()
            self._write({"type": "user", "message": {"role": "user", "content": content},
                         "parent_tool_use_id": None, "session_id": ""})
            self.inflight += 1
            self.spoken.append(bool(spoken))
            await self._set_running(True)
        except Exception as e:
            decky.logger.exception("send failed")
            await self._push("error", f"Couldn't reach Claude: {_clip(e, 400)}")
        return True

    async def learn_fps_slider(self, messages, target):
        """Settings > Teach the FPS slider: the settings updates Steam sent while the user set the
        Quick Access frame-limit slider to `target`. Saves which field holds the slider's number."""
        try:
            found = deck_tools.learn_fps_slider(list(messages or [])[-20:], int(target))
            return {"ok": True, "candidates": found["candidates"]}
        except Exception as e:
            return {"error": str(e)}

    # --- Settings > Remote debug (SSH), for testing (v1.0.19) -------------------------------------
    # The plugin doesn't run as root (v1.0.18's switch was refused), and it won't ask for root. A
    # one-time polkit rule the user adds in Konsole lets this user start and stop sshd.service only;
    # then the switch works from Game Mode. Claude Deck never sets, reads or stores a password.
    async def _run(self, *cmd, timeout=20):
        proc = await asyncio.create_subprocess_exec(*cmd, stdout=asyncio.subprocess.PIPE,
                                                    stderr=asyncio.subprocess.PIPE, env=deck_tools.clean_env())
        out, err = await asyncio.wait_for(proc.communicate(), timeout)
        return proc.returncode, out.decode(errors="replace").strip(), err.decode(errors="replace").strip()

    async def remote_debug_status(self):
        user = os.path.basename(HOME.rstrip("/")) or "deck"
        try:
            _, active, _ = await self._run("systemctl", "is-active", "sshd")
            _, enabled, _ = await self._run("systemctl", "is-enabled", "sshd")
            _, pw, _ = await self._run("passwd", "-S", user)
        except Exception as e:
            return {"error": str(e)}
        fields = pw.split()
        return {"on": active == "active", "enabled": enabled == "enabled", "ip": _lan_ip(), "user": user,
                "has_password": len(fields) > 1 and fields[1] == "P", "setup_line": self._ssh_setup_line(user),
                **self._ssh_setup_commands(user)}

    def _ssh_setup_commands(self, user):
        try:
            script = self._ssh_setup_script(user)
        except OSError:
            return {}
        short = script.replace(HOME, "~", 1)
        ip = _lan_ip()
        return {"setup_script": short, "setup_konsole": f"sudo bash {short}",
                "setup_pc": f"ssh -t {user}@{ip} 'sudo bash {short}'" if ip else None}

    def _ssh_setup_line(self, user):
        """The one line the user pastes in Konsole once (sudo asks for their own password). It adds a
        polkit rule that lets only this user start, stop or restart sshd.service, nothing else."""
        rule = ('polkit.addRule(function(a,s){if(a.id=="org.freedesktop.systemd1.manage-units"'
                '&&a.lookup("unit")=="sshd.service"&&s.user=="' + user + '"'
                '&&["start","stop","restart"].indexOf(a.lookup("verb"))>=0)return polkit.Result.YES;});')
        return f"echo '{rule}' | sudo tee {SSH_RULE_FILE}"

    def _ssh_setup_script(self, user):
        """v1.0.20: the same rule as a small script in the user's home, so the one-time step is a short
        command: sudo bash <script>, in Konsole or from a PC over SSH. Returns the script's path."""
        rule = self._ssh_setup_line(user).split("'")[1]
        path = os.path.join(HOME, ".local/share/claude-deck/ssh-setup.sh")
        body = ("#!/bin/sh\n# Claude Deck: let " + user + " start and stop SSH (sshd.service) only. Run once with sudo.\n"
                f"printf '%s\\n' '{rule}' > {SSH_RULE_FILE} && echo 'Done. Remote debug (SSH) now works from Game Mode.'\n")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(body)
        return path

    async def set_remote_debug(self, on):
        """Settings > Remote debug: start or stop sshd (v1.0.19). Works once the one-time polkit rule is
        in place; until then the answer carries the line to paste. Start and stop only: this never
        changes whether SSH starts at boot."""
        st = await self.remote_debug_status()
        try:
            code, _, err = await self._run("systemctl", "--no-ask-password", "start" if on else "stop", "sshd")
        except Exception as e:
            return dict(st, error=str(e))
        if code != 0:
            denied = bool(re.search(r"denied|authenticat|not authorized|interactive", err, re.I))
            return dict(st, error="SSH needs the one-time setup line first." if denied else (err.splitlines()[-1] if err else "systemctl failed"),
                        needs_setup=denied)
        decky.logger.info("remote debug (sshd) %s", "started" if on else "stopped")
        return await self.remote_debug_status()

    def _report_token(self):
        try:
            with open(REPORT_TOKEN_FILE) as f:
                return f.read().strip() or None
        except OSError:
            return None

    async def _save_report_token(self, token):
        token = (token or "").strip()
        if not token:
            try:
                os.remove(REPORT_TOKEN_FILE)
            except OSError:
                pass
            return {"ok": True, "cleared": True}
        if not re.fullmatch(r"(github_pa[t]_|gh[p]_)[A-Za-z0-9_]{20,255}", token):
            return {"error": "That doesn't look like a GitHub token. Fine-grained tokens start with github and _pat_."}
        os.makedirs(os.path.dirname(REPORT_TOKEN_FILE), mode=0o700, exist_ok=True)
        fd = os.open(REPORT_TOKEN_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(token)
        return {"ok": True}

    async def set_report_token(self, token):
        """Settings > Report uploads: save (or, empty, remove) the GitHub token."""
        return await self._save_report_token(token)

    async def report_token_status(self):
        return {"configured": bool(self._report_token()), "repo": REPORTS_REPO}

    async def report_token_from_phone(self):
        """A one-time page on the home Wi-Fi where the phone can paste the token (typing a GitHub
        token on the handheld's keyboard is painful). Returns its URL for a QR code."""
        old = getattr(self, "token_drop", None)
        if old:
            await old.stop()
        self.token_drop = CodeDrop(self._save_report_token, title="Claude Deck report uploads",
                                   prompt="Paste your GitHub token for report uploads, then tap Send. It stays on your handheld.",
                                   done=("Saved", "Report uploads are on. You can close this page."),
                                   fail="That didn't look like a GitHub token (fine-grained tokens start with github and _pat_).",
                                   event="claude_token_drop")
        url = await self.token_drop.start()
        return {"url": url} if url else {"error": "Your handheld isn't on a home network the phone can reach."}

    def _upload_report(self, text, name):
        """PUT reports/<name> in the private reports repo. Returns the file's web address, or raises
        with a plain reason."""
        import urllib.error
        import urllib.request
        token = self._report_token()
        if not token:
            raise RuntimeError("no token")
        if token in text:
            raise RuntimeError("the report held the token, so it wasn't uploaded")
        body = json.dumps({"message": f"Add Claude Deck report {name}",
                           "content": base64.b64encode(text.encode()).decode()}).encode()
        req = urllib.request.Request(f"https://api.github.com/repos/{REPORTS_REPO}/contents/reports/{name}",
                                     data=body, method="PUT",
                                     headers={"Accept": "application/vnd.github+json", "User-Agent": "claude-deck",
                                              "Authorization": f"Bearer {token}", "X-GitHub-Api-Version": "2022-11-28"})
        try:
            with urllib.request.urlopen(req, timeout=30, context=_ssl()) as r:
                return (json.load(r).get("content") or {}).get("html_url")
        except urllib.error.HTTPError as e:
            if e.code == 401:
                raise RuntimeError("GitHub refused the token (it may have expired). Paste a new one in Settings.")
            if e.code in (403, 404):
                raise RuntimeError(f"the token can't write to {REPORTS_REPO}. Give it Contents: Read and write on that repo.")
            raise RuntimeError(f"GitHub answered {e.code}")
        except urllib.error.URLError as e:
            raise RuntimeError(f"GitHub wasn't reachable ({e.reason})")

    async def build_report(self):
        """Settings > Send report: run a fresh performance check (read-only), then gather it with the
        performance change log into one report for the user to copy. Nothing is uploaded."""
        try:
            proc = await asyncio.create_subprocess_exec(
                "/usr/bin/python3", STEAM_MCP, "--perf-check", cwd=decky.DECKY_PLUGIN_DIR,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, env=deck_tools.clean_env())
            await asyncio.wait_for(proc.communicate(), 60)
        except Exception as e:
            decky.logger.info("report: perf check failed: %s", e)
        try:
            version = ""
            try:
                with open(os.path.join(decky.DECKY_PLUGIN_DIR, "package.json")) as f:
                    version = json.load(f).get("version", "")
            except (OSError, ValueError):
                pass
            report = deck_tools.build_report(version)
            text = json.dumps(report, indent=1, default=str)
            out = {"text": text, "path": deck_tools.REPORT_FILE, "changes": len(report.get("changes") or [])}
            if self._report_token():
                name = time.strftime("%Y-%m-%d_%H%M%S") + ".json"
                try:
                    out["uploaded"] = await asyncio.to_thread(self._upload_report, text, name) or f"reports/{name}"
                except Exception as e:
                    out["upload_error"] = str(e)
            return out
        except Exception as e:
            return {"error": str(e)}

    async def teach_fps_slider(self, target=43):
        """Settings > Teach the FPS slider (v1.0.16): watch every Steam page for 30 seconds while the
        user moves the Quick Access frame-limit slider, then save what the slider changed."""
        try:
            proc = await asyncio.create_subprocess_exec(
                "/usr/bin/python3", STEAM_MCP, "--teach-slider", "30", cwd=decky.DECKY_PLUGIN_DIR,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, env=deck_tools.clean_env())
            out, err = await asyncio.wait_for(proc.communicate(), 90)
            if proc.returncode != 0:
                lines = (err or b"").decode(errors="replace").strip().splitlines()
                raise RuntimeError(lines[-1] if lines else "the watcher stopped")
            try:
                found = deck_tools.learn_fps_slider_obs(json.loads(out.decode()), int(target))
            except Exception as e:
                deck_tools.log_perf_change({"time": time.strftime("%Y-%m-%d %H:%M:%S"), "asked": "teach the FPS slider",
                                            "ok": False, "result": str(e)})
                raise
            deck_tools.log_perf_change({"time": time.strftime("%Y-%m-%d %H:%M:%S"), "asked": "teach the FPS slider",
                                        "ok": True, "result": {k: found.get(k) for k in ("learned_with", "page", "call", "field", "path")}})
            return {"ok": True, "value": found["learned_with"],
                    "routes": [k for k in ("call", "template", "field") if k in found]}
        except Exception as e:
            return {"error": str(e)}

    async def perf_check(self, context=None):
        """Settings > Performance check: Claude runs the read-only perf_check tool and shows its output,
        so performance settings that don't stick can be looked into."""
        return await self.send(PERF_CHECK_PROMPT, context)

    async def smoother(self, context=None):
        """The "Make it smoother" button: Claude looks at the running game's performance, looks up
        recommended Legion Go S / SteamOS settings for it, and suggests a short list. Changes it can
        make still ask first (see deck_policy); in-game settings are listed for the user to set."""
        context = dict(context or {})
        if context.get("Running game", "none") == "none":
            await self._push("error", "Start a game first, then tap Make it smoother.")
            return False
        context["Task"] = SMOOTHER_TASK.format(device=deck_tools.device_name())
        return await self.send(SMOOTHER_PROMPT, context)

    def _with_context(self, prompt, context):
        context = dict(context or {})
        m = re.search(r"appid (\d+)", str(context.get("Running game", "")))
        if m:
            notes = os.path.join(GAMES_DIR, f"{m.group(1)}.md")
            os.makedirs(GAMES_DIR, exist_ok=True)
            context["Game notes"] = notes + ("" if os.path.exists(notes) else " (none yet)")
        steam_tdp = context.pop("_tdp", None)  # the frontend's reading of Steam's TDP switch: watts or "off"
        lines = [f"{k}: {v}" for k, v in context.items() if v not in (None, "")]
        if bat := deck_tools.battery():
            lines.append(f"Battery: {bat}")
        # Kevin (Jan 2): after switching games SteamOS can keep the last game's limit in the firmware
        # while Steam shows the new one, so say when the two differ.
        try:
            hw = (deck_tools.hw_tdp() or {}).get("watts")
            if hw is not None and steam_tdp not in (None, "", "off") and int(float(steam_tdp)) != hw:
                lines.append(f"TDP mismatch: Steam shows {steam_tdp} W but the handheld applies {hw} W; "
                             "set_performance with the same tdp_watts re-applies it")
        except (ValueError, TypeError):
            pass
        head = "<deck_context>\n" + "\n".join(lines) + "\n</deck_context>\n\n" if lines else ""
        return head + prompt

    async def ui_log(self, msg):
        """A line from the frontend for the Decky log (approval pop-ups, v1.0.21)."""
        decky.logger.info("ui: %s", str(msg)[:300])
        return True

    async def hold_game_input(self, rid, on):
        """The frontend shows (on) or closes (off) an approval pop-up over the game. While one is up,
        the game gets no controller input, so Y1 + A only answers the pop-up (v1.0.21)."""
        if on and rid in self.asks:
            self.input_for.add(rid)
            msg = self.input_block.hold()
            asyncio.get_running_loop().call_later(self.input_block.MAX_HOLD + 1, self._input_check)
            return msg
        self.input_for.discard(rid)
        await self._input_release_if_done("pop-up closed")
        return "released"

    async def _input_release_if_done(self, why):
        self.input_for &= set(self.asks)
        if not self.input_for and self.input_block.active:
            await asyncio.sleep(0.25)  # let the answering press finish first
            if not self.input_for:
                self.input_block.release(why)

    def _input_check(self):
        if self.input_block.expired():
            self.input_for.clear()
            self.input_block.release(f"no answer after {self.input_block.MAX_HOLD} s")

    async def _approval_keys(self, lo, hi):
        """Y1 + A allows, Y1 + B denies the oldest pending tool approval (v1.0.21): over a game the
        pop-up shows but touches go to the game on the Legion Go S. Only a press made after the card
        appeared counts; questions and plans still need the panel."""
        which = self.approval_buttons.step(lo, hi)
        if not which:
            return
        cards = sorted((c for c in self.asks.values() if c.get("kind") == "tool"), key=lambda c: c.get("ts", 0))
        if not cards:
            return
        card = cards[0]
        # Kevin (Jan 2): a second Y1 + A meant for the previous card allowed the next one about a
        # second after it appeared. So the chord does nothing for APPROVAL_GUARD_S after a card shows.
        age = time.time() - card.get("ts", 0)
        if age < APPROVAL_GUARD_S:
            decky.logger.info("approval %s: Y1 + %s ignored, the card appeared %.1f s ago", card["id"][-6:], "A" if which == "allow" else "B", age)
            return
        decky.logger.info("approval %s by controller (Y1 + %s)", which, "A" if which == "allow" else "B")
        await self.answer(card["id"], which)

    async def answer(self, rid, decision, answers=None):
        """Resolve an approval card. decision: allow | always | deny.

        For a plan card, "allow" leaves plan mode for Ask first and "always" for Accept edits."""
        card = self.asks.pop(rid, None)
        if not card:
            return False
        decky.logger.info("approval %s answered: %s", rid[-6:], decision)
        req = card["_req"]
        if decision in ("allow", "always"):
            inp = dict(req.get("input") or {})
            if answers is not None:
                inp["answers"] = answers
            resp = {"behavior": "allow", "updatedInput": inp}
            if decision == "always":
                rules = [s for s in req.get("permission_suggestions") or [] if s.get("type") == "addRules"]
                if rules:
                    resp["updatedPermissions"] = [dict(rules[0], destination="session")]
        else:
            resp = {"behavior": "deny", "message": "The user tapped Deny on the handheld.", "interrupt": False}
        self._respond(rid, resp)
        if card["kind"] == "plan" and decision != "deny":
            self.mode = "edits" if decision == "always" else "ask"
            self._save()
            await decky.emit("claude_mode", self.mode)
            asyncio.create_task(self._apply_mode())
        if card["kind"] == "tool":
            label = {"allow": "Approved", "always": "Approved for this chat", "deny": "Denied"}[decision]
            await self._push("perm", f"{label}: {card['title']}", ok=decision != "deny")
        await decky.emit("claude_ask_done", rid)
        asyncio.ensure_future(self._input_release_if_done("answered"))
        return True

    async def set_mode(self, mode):
        if mode not in MODES:
            return False
        self.mode = mode
        self._save()
        await self._apply_mode()
        return True

    async def _apply_mode(self):
        if self._alive():
            try:
                await self._control({"subtype": "set_permission_mode", "mode": MODES[self.mode]})
            except Exception as e:
                decky.logger.warning("set_permission_mode failed: %s", e)

    async def set_model(self, model):
        if model not in MODELS:
            return False
        if self._alive():  # otherwise it applies when Claude next starts (--model)
            try:
                await self._control({"subtype": "set_model", "model": model})
            except Exception as e:
                decky.logger.warning("set_model failed: %s", e)
                await decky.emit("claude_model", self.model)
                return False
        self.model = model
        self._save()
        return True

    async def set_theme(self, theme):
        if theme not in THEMES:
            return False
        self.theme = theme
        self._save()
        return True

    async def set_voice(self, voice):
        if voice not in VOICES:
            return False
        self.voice = voice
        self._save()
        if voice == "off":
            await self.stop_speaking()
        return True

    def _bind_chords(self):
        b = {"ask": self.ptt}
        if self.dictate != self.ptt:
            b["dictate"] = self.dictate
        self.chords.bindings = {k: c for k, c in b.items() if c != "off"}

    async def set_ptt(self, chord):
        if not deck_tools.valid_chord(chord):
            return False
        self.ptt = chord
        self._bind_chords()
        self._save()
        return True

    async def set_dictate(self, chord):
        if not deck_tools.valid_chord(chord):
            return False
        self.dictate = chord
        self._bind_chords()
        self._save()
        return True

    async def capture_chord(self, role):
        """Wait for the user to hold a new button combo, bind it to `role` ("ask"/"dictate")."""
        if role not in ("ask", "dictate"):
            return {"error": "unknown role"}
        spec = await self.chords.capture()
        if not spec:
            return {"error": "No buttons held. Try again and hold them for a second."}
        other = self.dictate if role == "ask" else self.ptt
        if deck_tools.chord_masks(spec) == deck_tools.chord_masks(other):
            return {"error": "That combo is already used for the other shortcut."}
        if role == "ask":
            self.ptt = spec
        else:
            self.dictate = spec
        self._bind_chords()
        self._save()
        return {"spec": spec, "label": deck_tools.chord_label(spec)}

    async def chord_label(self, spec):
        return deck_tools.chord_label(spec)

    async def caption_state(self, visible):
        self.caption_up = bool(visible)
        return True

    # --- first-run setup and updates -------------------------------------------------
    async def _cmd(self, *args, timeout=60, stdin=None):
        p = await asyncio.create_subprocess_exec(
            *args, env=_env(), stdin=asyncio.subprocess.PIPE if stdin else None,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
        out, _ = await asyncio.wait_for(p.communicate(stdin.encode() if stdin else None), timeout)
        return p.returncode, out.decode(errors="replace")

    async def setup_status(self):
        """What's ready: Claude Code, sign-in, voice, controller shortcuts."""
        st = {"claude": os.path.exists(CLAUDE), "version": None, "signed_in": False, "plan": None,
              "voice": await self.voice_available(), "speech": self.speaker.available(),
              "controller": deck_tools.find_controller() is not None,
              "plugin_version": self._plugin_version()}
        if st["claude"]:
            try:
                _, out = await self._cmd(CLAUDE, "--version", timeout=20)
                st["version"] = out.split()[0] if out.strip() else None
                code, out = await self._cmd(CLAUDE, "auth", "status", "--json", timeout=20)
                info = json.loads(out[out.find("{"):]) if "{" in out else {}
                st["signed_in"] = bool(info.get("loggedIn"))
                if not st["signed_in"]:
                    await self._forget_account()  # e.g. signed out in a terminal, or an old saved state
                st["plan"] = info.get("subscriptionType") or info.get("authMethod")
                if st["signed_in"]:
                    self.auth_lost = False
            except Exception:
                decky.logger.exception("setup_status")
        return st

    def _plugin_version(self):
        try:
            with open(os.path.join(decky.DECKY_PLUGIN_DIR, "package.json")) as f:
                return json.load(f).get("version")
        except (OSError, ValueError):
            return None

    async def install_claude(self):
        """Install Claude Code for the deck user (official installer, into ~/.local)."""
        try:
            code, out = await self._cmd("bash", "-c", "curl -fsSL https://claude.ai/install.sh | bash", timeout=600)
            return {"ok": code == 0 and os.path.exists(CLAUDE), "log": out[-600:]}
        except Exception as e:
            return {"ok": False, "log": str(e)}

    async def login_start(self):
        """Begin Claude sign-in; returns the URL to open (the code comes back via login_finish).

        `claude auth login --claudeai` prints "Opening browser to sign in…", then
        "If the browser didn't open, visit: <url>", then "Paste code here if prompted >" and reads
        the code from stdin. Return as soon as a whole URL has arrived (whitespace after it, or
        nothing more for a moment), without waiting for the prompt line."""
        await self._login_cancel()
        env = _env() | {"BROWSER": "true"}  # no browser on the Deck: just print the link
        try:
            self.login_proc = await asyncio.create_subprocess_exec(
                CLAUDE, "auth", "login", "--claudeai", env=env, stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
        except OSError as e:
            return {"error": f"Couldn't run Claude Code: {e}", "log": ""}
        loop = asyncio.get_running_loop()
        deadline = loop.time() + 30
        buf, url, ended = "", None, False
        while (wait := deadline - loop.time()) > 0:
            try:
                chunk = await asyncio.wait_for(self.login_proc.stdout.read(4096), wait)
            except asyncio.TimeoutError:
                break
            if not chunk:
                ended = True
                break
            buf += chunk.decode(errors="replace")
            text = _ANSI_RE.sub("", buf)
            m = re.search(r"https://\S+", text)
            if m:
                url = m.group(0)
                if m.end() < len(text):  # something follows, so the URL is complete
                    break
                deadline = min(deadline, loop.time() + 1.5)  # it may continue in the next chunk
        if url and not ended:
            # Second QR: a one-time page on the home Wi-Fi where the phone can paste the code back.
            drop_url = None
            try:
                self.code_drop = CodeDrop(self.login_finish)
                drop_url = await self.code_drop.start()
            except Exception as e:
                decky.logger.warning("sign-in code page didn't start: %s", e)
            return {"url": url, "drop_url": drop_url}
        log = _ANSI_RE.sub("", buf).strip()[-400:]
        decky.logger.warning("login_start: no sign-in link (%s)", log)
        await self._login_cancel()
        return {"error": "Claude Code didn't show a sign-in link." if not ended else "Claude Code stopped before showing a sign-in link.",
                "log": log}

    async def login_finish(self, code):
        try:
            return await self._login_finish(code)
        finally:
            drop = getattr(self, "code_drop", None)
            if drop:
                await drop.stop()

    async def _login_finish(self, code):
        p = getattr(self, "login_proc", None)
        if not p or p.returncode is not None:
            return {"error": "Sign-in expired. Start again."}
        try:
            p.stdin.write((code.strip() + "\n").encode())
            await p.stdin.drain()
        except (BrokenPipeError, ConnectionResetError):
            await self._login_cancel()
            return {"error": "Sign-in expired. Start again."}
        try:
            out = await asyncio.wait_for(p.stdout.read(), 60)  # the rest of its output, until it exits
            await asyncio.wait_for(p.wait(), 10)
        except asyncio.TimeoutError:
            await self._login_cancel()
            return {"error": "Sign-in didn't finish. Check the code and try again."}
        self.login_proc = None
        st = await self.setup_status()
        if st["signed_in"]:
            await self._kill()  # the next message starts Claude with the new login
            await decky.emit("claude_auth", {"signed_in": True})
            return {"ok": True, "plan": st["plan"]}
        log = _ANSI_RE.sub("", out.decode(errors="replace")).strip()[-400:]
        decky.logger.warning("login_finish failed: %s", log)
        return {"error": "That code didn't work. Start again and paste the new code.", "log": log}

    async def _forget_account(self):
        """Drop what belonged to the signed-in account (plan usage, account info, phone link), so a
        signed-out panel shows none of it, also after the panel or Steam restarts."""
        changed = bool(self.usage or self.info or self.remote_url)
        self.usage, self.info, self.remote_url = None, {}, None
        if changed:
            self._save()
            await decky.emit("claude_usage", None)

    async def sign_out(self):
        """Sign Claude Code out on this handheld (Settings > Sign out, after the user confirms)."""
        await self._login_cancel()
        await self._kill()  # stop the running Claude session first
        errors = []
        if os.path.exists(CLAUDE):
            try:
                code, out = await self._cmd(CLAUDE, "auth", "logout", timeout=30)
                if code != 0:
                    errors.append(_ANSI_RE.sub("", out).strip()[-300:] or f"claude auth logout exited {code}")
            except Exception as e:
                errors.append(str(e))
        try:  # the plugin's own saved long-lived token (claude setup-token), if one was set
            os.remove(OAUTH_TOKEN_FILE)
        except FileNotFoundError:
            pass
        except OSError as e:
            errors.append(f"couldn't remove the saved token: {e}")
        st = await self.setup_status()
        if st["signed_in"]:
            decky.logger.warning("sign_out: still signed in (%s)", "; ".join(errors))
            return {"ok": False, "error": "Claude Code still reports being signed in. " + "; ".join(errors)[:300]}
        await self._forget_account()
        await decky.emit("claude_auth", {"signed_in": False})
        return {"ok": True}

    async def _login_cancel(self):
        drop = getattr(self, "code_drop", None)
        if drop:
            await drop.stop()
        p = getattr(self, "login_proc", None)
        if p and p.returncode is None:
            p.kill()
            await p.wait()
        self.login_proc = None

    async def setup_voice(self):
        """Download Piper, a voice and the Whisper model, and a prebuilt whisper-cli from this
        project's latest release. Progress arrives as claude_setup events."""
        import tarfile
        import urllib.request
        base = os.path.join(HOME, ".local/share/claude-deck")
        piper_dir, whisper_dir = os.path.join(base, "piper"), os.path.join(base, "whisper")
        os.makedirs(piper_dir, exist_ok=True)
        os.makedirs(whisper_dir, exist_ok=True)

        def fetch(url, dest, step):
            tmp, done, last = dest + ".part", 0, -1
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "claude-deck"}),
                                        timeout=60, context=_ssl()) as r, open(tmp, "wb") as f:
                total = int(r.headers.get("Content-Length") or 0)
                while chunk := r.read(1 << 16):
                    f.write(chunk)
                    done += len(chunk)
                    pct = int(done * 100 / total) if total else None
                    if pct is not None and pct // 5 != last:
                        last = pct // 5
                        asyncio.run_coroutine_threadsafe(decky.emit("claude_setup", {"step": step, "pct": pct}), loop)
            os.replace(tmp, dest)

        loop = asyncio.get_running_loop()
        try:
            if not os.path.exists(deck_tools.PIPER_BIN):
                tgz = os.path.join(base, "piper.tgz")
                await asyncio.to_thread(fetch, VOICE_FILES["piper"], tgz, "Downloading the voice engine")
                with tarfile.open(tgz) as t:
                    for m in t.getmembers():
                        m.name = m.name.split("/", 1)[1] if "/" in m.name else m.name
                        if m.name and not m.name.startswith(("/", "..")):
                            t.extract(m, piper_dir)
                os.remove(tgz)
            if not os.path.exists(deck_tools.PIPER_VOICE):
                await asyncio.to_thread(fetch, VOICE_FILES["voice"], deck_tools.PIPER_VOICE, "Downloading Claude's voice")
                await asyncio.to_thread(fetch, VOICE_FILES["voice"] + ".json", deck_tools.PIPER_VOICE + ".json", "Downloading Claude's voice")
            if not os.path.exists(deck_tools.WHISPER_MODEL):
                await asyncio.to_thread(fetch, VOICE_FILES["whisper_model"], deck_tools.WHISPER_MODEL, "Downloading speech recognition")
            if not os.path.exists(deck_tools.WHISPER_BIN):
                asset = None
                for api in (RELEASES_API, UPSTREAM_RELEASES_API):  # this fork first, then the original
                    try:
                        rel = await asyncio.to_thread(self._latest_release, api)
                    except Exception:
                        continue
                    asset = next((a for a in rel.get("assets", []) if a.get("name") == "whisper-cli-linux-x86_64"), None)
                    if asset:
                        break
                if not asset:
                    raise RuntimeError("whisper-cli isn't in the latest release; run scripts/setup-voice.sh to build it")
                await asyncio.to_thread(fetch, asset["browser_download_url"], deck_tools.WHISPER_BIN, "Downloading the transcriber")
                os.chmod(deck_tools.WHISPER_BIN, 0o755)
            await decky.emit("claude_setup", {"step": "Voice is ready", "pct": 100, "done": True})
            return {"ok": True}
        except Exception as e:
            decky.logger.exception("setup_voice failed")
            await decky.emit("claude_setup", {"step": f"Voice setup failed: {e}", "error": True, "done": True})
            return {"ok": False, "error": str(e)}

    def _latest_release(self, api=RELEASES_API):
        import urllib.request
        req = urllib.request.Request(api, headers={"Accept": "application/vnd.github+json",
                                                   "User-Agent": "claude-deck"})
        with urllib.request.urlopen(req, timeout=15, context=_ssl()) as r:
            return json.load(r)

    def _folder_update(self):
        """updates/latest.json in this fork's repo -> {latest, url, sha256, notes}."""
        import urllib.request
        # GitHub's API gives the file as it is now; raw.githubusercontent.com can lag a few minutes
        # behind a push, so it's only the fallback (the API allows 60 checks an hour without a token).
        info, err = None, None
        for url, accept in ((f"https://api.github.com/repos/{REPO}/contents/updates/latest.json", "application/vnd.github.raw+json"),
                            (UPDATES_RAW + f"latest.json?t={int(time.time())}", "application/json")):
            try:
                req = urllib.request.Request(url, headers={"User-Agent": "claude-deck", "Accept": accept})
                with urllib.request.urlopen(req, timeout=15, context=_ssl()) as r:
                    info = json.loads(r.read(65536))
                break
            except Exception as e:
                err = err or e
        if info is None:
            raise err
        name = str(info.get("zip", ""))
        if not UPDATE_ZIP_RE.match(name):
            raise RuntimeError(f"latest.json names \"{name}\"; it should be a bare file name like claude-deck-1.0.1.zip")
        sha = str(info.get("sha256") or "").lower()
        return {"latest": str(info.get("version", "")).lstrip("v"), "url": UPDATES_RAW + name,
                "sha256": sha if re.fullmatch(r"[0-9a-f]{64}", sha) else None, "notes": str(info.get("notes", ""))}

    def _release_update(self):
        rel = self._latest_release()
        asset = next((a for a in rel.get("assets", []) if a.get("name") == UPDATE_ASSET), None)
        if not asset:
            raise RuntimeError("the latest release has no claude-deck.zip")
        digest = asset.get("digest") or ""
        return {"latest": (rel.get("tag_name") or "").lstrip("v"), "url": asset["browser_download_url"],
                "sha256": digest[7:] if digest.startswith("sha256:") else None, "notes": rel.get("body") or ""}

    async def check_update(self):
        """The newest version of this fork (updates folder or GitHub release), if it's newer than
        what's installed. Public repo, no token."""
        found, errors = [], []
        for get in (self._folder_update, self._release_update):
            try:
                found.append(await asyncio.to_thread(get))
            except Exception as e:
                errors.append(e)
        current = self._plugin_version() or "0"
        if not found:
            return {"current": current, "error": _update_error(errors[0])}
        best = max(found, key=lambda u: _version_tuple(u["latest"]))
        newer = _version_tuple(best["latest"]) > _version_tuple(current)
        self.update_offer = best if newer else None
        return {"current": current, "latest": best["latest"], "update": newer, "url": best["url"],
                "notes": best["notes"][:600], "checked": time.time()}

    async def download_update(self):
        """Download the release found by check_update and check it, then hand Decky a local file.
        Decky then asks the user to confirm before it installs anything."""
        offer = getattr(self, "update_offer", None)
        if not offer:  # e.g. the plugin reloaded since the last check: check again now
            u = await self.check_update()
            offer = getattr(self, "update_offer", None)
            if not offer:
                if u.get("error"):
                    return {"error": u["error"]}
                return {"error": f"You're already on the newest version (v{u.get('current')}).",
                        "up_to_date": True, "current": u.get("current")}
        url = offer["url"]
        if not (url.startswith(f"https://github.com/{REPO}/releases/download/") or url.startswith(UPDATES_RAW)):
            return {"error": "The update's download address isn't this plugin's GitHub release."}
        try:
            path, digest = await asyncio.to_thread(_fetch_update, url)
        except Exception as e:
            decky.logger.exception("download_update")
            return {"error": _update_error(e)}
        if offer.get("sha256") and offer["sha256"] != digest:
            return {"error": "The downloaded update didn't match the release's checksum. Try again later."}
        return {"path": "file://" + path, "sha256": digest, "version": offer["latest"]}

    # --- background jobs (transient systemd user units named claude-*) ------------
    async def list_jobs(self):
        out = []
        try:
            p = await asyncio.create_subprocess_exec(
                "systemctl", "--user", "list-units", "claude-*", "--all", "--no-legend", "--plain", "-o", "json",
                env=deck_tools.clean_env(), stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
            raw, _ = await p.communicate()
            for u in json.loads(raw or b"[]"):
                name = u.get("unit", "")
                if name.endswith((".service", ".timer")):
                    out.append({"unit": name, "state": u.get("active"), "sub": u.get("sub"),
                                "description": u.get("description", "")})
        except Exception:
            decky.logger.exception("list_jobs failed")
        return out

    async def cancel_job(self, unit):
        if not re.fullmatch(r"claude-[\w@.-]+\.(service|timer)", unit or ""):
            return False
        p = await asyncio.create_subprocess_exec("systemctl", "--user", "stop", unit, env=deck_tools.clean_env())
        return await p.wait() == 0

    # --- hold-to-talk from anywhere ------------------------------------------------
    async def _ptt_down(self, role="ask"):
        if role == "ask" and (self.caption_up or self.speaker.active) and not self.ptt_t0:
            # Pressing again while an answer is up dismisses it; press once more to ask again.
            await self.stop_speaking()
            await decky.emit("claude_ptt", {"phase": "dismiss"})
            self.caption_up = False
            return
        if self.ptt_t0 or self.recorder.active or not await self.voice_available():
            decky.logger.info("ptt ignored: t0=%s recorder=%s voice=%s", self.ptt_t0,
                              self.recorder.active, await self.voice_available())
            return  # already listening, the on-screen mic is in use, or voice isn't installed
        self.ptt_role = role
        self.ptt_t0 = time.monotonic()
        self.ptt_shot = None
        try:
            await self.recorder.start()  # start at once so the first word isn't lost
        except Exception as e:
            self.ptt_t0 = 0
            await decky.emit("claude_ptt", {"phase": "error", "text": f"Mic unavailable: {e}"})
            return
        # The mic badge shows at once ("Ready"), before a tap could be told from a hold.
        await decky.emit("claude_ptt", {"phase": "ready", "role": role})
        await asyncio.sleep(TAP_SECONDS)
        if not self.ptt_t0:
            return  # it was a tap: _ptt_up dismissed instead
        await self.stop_speaking()
        if role == "dictate":
            await decky.emit("claude_ptt", {"phase": "dictating"})
            return
        await decky.emit("claude_ptt", {"phase": "listening"})
        try:  # what's on screen right now (the game, not our caption)
            self.ptt_shot = await deck_tools.screenshot()
        except Exception:
            decky.logger.exception("ptt screenshot failed")

    async def _ptt_up(self, role="ask"):
        if not self.ptt_t0 or role != self.ptt_role:
            return
        held, self.ptt_t0 = time.monotonic() - self.ptt_t0, 0
        if held < TAP_SECONDS:
            # Too short to be a question: treat it like a dismiss.
            await self.recorder.cancel()
            await self.stop_speaking()
            await decky.emit("claude_ptt", {"phase": "dismiss"})
            return
        await decky.emit("claude_ptt", {"phase": "transcribing"})
        try:
            text = await self.recorder.stop()
        except Exception as e:
            await decky.emit("claude_ptt", {"phase": "error", "text": str(e)})
            return
        if not text:
            await decky.emit("claude_ptt", {"phase": "error", "text": "Didn't catch that. Hold the buttons while you talk."})
            return
        if role == "dictate":  # the frontend types it into whatever has focus
            await decky.emit("claude_ptt", {"phase": "dictated", "text": text})
            return
        # The frontend adds Deck context and sends it, so it lands in the chat like any message.
        await decky.emit("claude_ptt", {"phase": "heard", "text": text, "shot": self.ptt_shot})

    async def ptt_press(self, down, role="ask"):
        """Same as holding/releasing a chord; for demos and scripts/deckctl.py."""
        await (self._ptt_down(role) if down else self._ptt_up(role))
        return True

    def _tts_stream(self, text, flush=False):
        """Speak complete sentences as the reply streams in; skip code blocks."""
        if not self.speaker.active:
            self.tts_on = False  # stopped by the user (or the mic): stay quiet this turn
            return
        self.tts_buf += text
        while True:
            fence = self.tts_buf.find("```")
            m = re.search(r"[.!?…](?=\s)|\n", self.tts_buf)
            if fence != -1 and (not m or fence < m.start()):
                if not self.tts_code:
                    self.speaker.feed(self.tts_buf[:fence])
                self.tts_code = not self.tts_code
                self.tts_buf = self.tts_buf[fence + 3:]
                continue
            if not m:
                break
            chunk, self.tts_buf = self.tts_buf[:m.end()], self.tts_buf[m.end():]
            if not self.tts_code:
                self.speaker.feed(chunk)
        if flush and self.tts_buf and not self.tts_code:
            self.speaker.feed(self.tts_buf)
            self.tts_buf = ""

    async def _tts_finish(self):
        try:
            await self.speaker.end()
        finally:
            if not self.speaker.active:
                await decky.emit("claude_speaking", False)

    async def stop_speaking(self):
        stopped = await self.speaker.stop()
        await decky.emit("claude_speaking", False)
        return stopped

    async def remote(self, enabled):
        """Mirror this chat to claude.ai/code so it continues on a phone. Returns {url} or {error}."""
        try:
            await self._ensure()
            r = await self._control({"subtype": "remote_control", "enabled": bool(enabled)}, timeout=45)
            self.remote_url = (r or {}).get("session_url") if enabled else None
            return {"url": self.remote_url}
        except Exception as e:
            decky.logger.exception("remote control failed")
            return {"error": _clip(e, 300)}

    async def snap(self):
        """Take a screenshot for the next message. Returns {path} or {error}."""
        try:
            return {"path": await deck_tools.screenshot()}
        except Exception as e:
            decky.logger.exception("screenshot failed")
            return {"error": str(e)}

    async def battery_status(self):
        return deck_tools.battery()

    async def voice_available(self):
        return os.path.exists(deck_tools.WHISPER_BIN) and os.path.exists(deck_tools.WHISPER_MODEL)

    async def mic_start(self):
        await self.stop_speaking()  # don't talk over the user
        try:
            await self.recorder.start()
            return {"ok": True}
        except Exception as e:
            return {"error": str(e)}

    async def mic_stop(self):
        """Stop recording and return {text} or {error}."""
        try:
            return {"text": await self.recorder.stop()}
        except Exception as e:
            decky.logger.exception("voice input failed")
            return {"error": str(e)}

    async def mic_cancel(self):
        await self.recorder.cancel()
        return True

    async def stop(self):
        """Interrupt the current reply. Claude keeps what it said so far."""
        if not self._alive() or not self.running:
            return False
        for rid in list(self.asks):
            await self.answer(rid, "deny")
        try:
            await self._control({"subtype": "interrupt"}, timeout=5)
        except Exception:
            await self._kill()
        # Queued messages the interrupt dropped will never be echoed; don't wait for them.
        self.inflight = 0
        self.spoken.clear()
        if not self.turn_active:
            await self._set_running(False)
        return True

    async def new_chat(self):
        await self._kill()
        self._archive()
        self.session_id = None
        self.history = []
        self.chat_meta = {}
        self._save()
        return True

    # --- chat history and per-game threads ---------------------------------------
    def _archive(self):
        """Keep the current chat's messages so it can be reopened."""
        if not (self.session_id and self.history):
            return
        os.makedirs(CHATS_DIR, exist_ok=True)
        with open(os.path.join(CHATS_DIR, f"{self.session_id}.json"), "w") as f:
            json.dump(self.history, f)
        meta = self.chats.setdefault(self.session_id, {})
        meta.update({k: v for k, v in self.chat_meta.items() if v}, updated=time.time())
        meta.setdefault("title", next((e["text"][:70] for e in self.history if e["kind"] == "user"), "Chat"))

    def _note_chat(self, prompt, context):
        m = re.search(r"^(.*) \(appid (\d+)\)$", str((context or {}).get("Running game", "")))
        if m and not self.chat_meta.get("appid"):
            # A game's chat is named after the game, like a channel per game: "Path of Exile 2",
            # then "Path of Exile 2 (2)" if that game already has a chat.
            game, appid = m.group(1).strip(), int(m.group(2))
            self.chat_meta.update(game=game, appid=appid, title=self._game_title(game, appid))
        if not self.chat_meta.get("title"):
            self.chat_meta["title"] = prompt[:70]

    def _game_title(self, game, appid):
        taken = {meta.get("title") for sid, meta in self.chats.items() if sid != self.session_id}
        if game not in taken:
            return game
        n = 2
        while f"{game} ({n})" in taken:
            n += 1
        return f"{game} ({n})"

    async def list_chats(self):
        cur = self.session_id
        items = [dict(meta, id=sid, current=sid == cur) for sid, meta in self.chats.items()]
        if cur and cur not in self.chats and self.history:
            items.append(dict(self.chat_meta, id=cur, current=True, updated=time.time()))
        return sorted(items, key=lambda c: -c.get("updated", 0))[:40]

    async def open_chat(self, sid):
        if sid == self.session_id:
            return True
        path = os.path.join(CHATS_DIR, f"{sid}.json")
        if not os.path.exists(path):
            return False
        await self._kill()
        self._archive()
        with open(path) as f:
            self.history = json.load(f)
        self.session_id = sid
        self.chat_meta = dict(self.chats.get(sid, {}))
        self._save()
        await decky.emit("claude_chat", {"title": self.chat_meta.get("title")})
        return True

    async def delete_chat(self, sid):
        if sid == self.session_id:
            return False
        self.chats.pop(sid, None)
        try:
            os.remove(os.path.join(CHATS_DIR, f"{sid}.json"))
        except OSError:
            pass
        self._save()
        return True

    async def set_game_threads(self, on):
        self.game_threads = bool(on)
        self._save()
        return True

    async def _game_thread(self, context):
        """Switch to the running game's own chat (or a fresh one) before a message about it."""
        m = re.search(r"\(appid (\d+)\)$", str((context or {}).get("Running game", "")))
        if not (self.game_threads and m) or self.running:
            return
        appid = int(m.group(1))
        cur_app = self.chat_meta.get("appid")
        if cur_app is None or cur_app == appid:
            return  # an untagged chat becomes this game's chat (_note_chat tags it)
        mine = [sid for sid, meta in self.chats.items() if meta.get("appid") == appid and sid != self.session_id]
        if mine:
            await self.open_chat(max(mine, key=lambda sid: self.chats[sid].get("updated", 0)))
        else:
            await self.new_chat()
            await decky.emit("claude_chat", {"title": None})

    # --- claude process --------------------------------------------------------
    def _alive(self):
        return self.proc is not None and self.proc.returncode is None

    def _write(self, obj):
        self.proc.stdin.write((json.dumps(obj) + "\n").encode())

    def _respond(self, rid, response):
        if self._alive():
            self._write({"type": "control_response",
                         "response": {"subtype": "success", "request_id": rid, "response": response}})

    async def _control(self, request, timeout=30):
        rid = uuid.uuid4().hex
        fut = asyncio.get_running_loop().create_future()
        self.ctrl[rid] = fut
        self._write({"type": "control_request", "request_id": rid, "request": request})
        try:
            return await asyncio.wait_for(fut, timeout)
        finally:
            self.ctrl.pop(rid, None)

    async def _ensure(self):
        """Start the long-lived Claude process if it isn't running."""
        if self._alive():
            await self.ready
            return
        args = [CLAUDE, "-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose",
                "--include-partial-messages", "--replay-user-messages", "--permission-prompt-tool", "stdio",
                "--permission-mode", MODES[self.mode], "--allow-dangerously-skip-permissions",
                "--settings", json.dumps({"permissions": {"allow": SAFE_TOOLS, "deny": DENY_TOOLS}}),
                "--mcp-config", MCP_CONFIG, "--strict-mcp-config",
                "--system-prompt-snapshot", "off", "--append-system-prompt", _system_prompt(),
                "--name", deck_tools.device_name()]
        if self.model != "default":
            args += ["--model", self.model]
        if self.session_id and not _transcript_exists(self.session_id):
            # Claude Code prunes transcripts after cleanupPeriodDays (30 by default); resuming one
            # that's gone makes the CLI exit on every message. Start a fresh session instead.
            decky.logger.info(f"session {self.session_id} has no transcript; starting a new one")
            self.session_id = None
            self._save()
        if self.session_id:
            args += ["--resume", self.session_id]
        self.stopping = False
        self.inflight = 0
        self.turn_active = False
        self.spoken.clear()
        self.remote_url = None
        self.proc = await asyncio.create_subprocess_exec(
            *args, cwd=HOME, env=_env(),
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            limit=64 * 1024 * 1024)
        self.ready = asyncio.get_running_loop().create_future()
        self.reader = asyncio.create_task(self._read(self.proc))
        try:
            self.info = await self._control({"subtype": "initialize", "hooks": {"PreToolUse": [
                {"matcher": "Bash", "hookCallbackIds": ["deck_policy"]},
                {"matcher": "mcp__steam__steam_js", "hookCallbackIds": ["deck_policy"]}]}}, timeout=60) or {}
            self.ready.set_result(True)
        except Exception as e:
            self.ready.set_exception(e)
            self.ready.exception()  # mark retrieved
            await self._kill()
            raise RuntimeError(f"Claude didn't start: {e}")

    async def _kill(self, fast=False):
        proc = self.proc
        if proc is None or proc.returncode is not None:
            return
        self.stopping = True
        wait = 0.6 if fast else 1.5
        try:
            proc.stdin.close()  # graceful: the CLI exits on EOF
            await asyncio.wait_for(proc.wait(), wait)
        except Exception:
            proc.terminate()  # Decky kills the whole plugin 5 s after asking it to stop
            try:
                await asyncio.wait_for(proc.wait(), wait)
            except asyncio.TimeoutError:
                proc.kill()

    async def _read(self, proc):
        stderr_tail = b""

        async def drain_stderr():
            nonlocal stderr_tail
            while chunk := await proc.stderr.read(4096):
                stderr_tail = (stderr_tail + chunk)[-2000:]

        err_task = asyncio.create_task(drain_stderr())
        try:
            async for line in proc.stdout:
                try:
                    ev = json.loads(line)
                except ValueError:
                    continue
                try:
                    await self._dispatch(ev)
                except Exception:
                    decky.logger.exception("event handling failed")
        finally:
            await proc.wait()
            await err_task
            if self.proc is proc:
                self.proc = None
            err_text = stderr_tail.decode(errors="replace").strip()
            if "No conversation found" in err_text:
                self.session_id = None
                self._save()
            if err_text and proc.returncode:
                decky.logger.error(f"claude exited {proc.returncode}: {err_text[-600:]}")
            for fut in self.ctrl.values():
                if not fut.done():
                    fut.set_exception(RuntimeError(_clip(err_text, 300) or "Claude exited"))
            for rid in list(self.asks):
                self.asks.pop(rid)
                await decky.emit("claude_ask_done", rid)
            await self._input_release_if_done("stopped")
            if (self.inflight or self.turn_active) and not self.stopping:
                msg = stderr_tail.decode(errors="replace").strip() or f"Claude exited with code {proc.returncode}"
                if _AUTH_RE.search(msg):
                    await self._signed_out()
                    msg = SIGNED_OUT_MSG
                await self._push("error", _clip(msg, 600))
            self.inflight = 0
            self.turn_active = False
            self.spoken.clear()
            self.turn_text.clear()
            self.remote_url = None
            await self._set_running(False)

    async def _signed_out(self):
        """Claude Code lost its login mid-session: tell the UI so it shows Sign in again."""
        if not self.auth_lost:
            decky.logger.warning("Claude Code is signed out")
        self.auth_lost = True
        await decky.emit("claude_auth", {"signed_in": False})

    async def _dispatch(self, ev):
        t = ev.get("type")
        if t == "control_response":
            r = ev.get("response", {})
            fut = self.ctrl.get(r.get("request_id"))
            if fut and not fut.done():
                if r.get("subtype") == "error":
                    fut.set_exception(RuntimeError(r.get("error") or "control request failed"))
                else:
                    fut.set_result(r.get("response"))
        elif t == "control_request":
            await self._on_request(ev.get("request_id"), ev.get("request", {}))
        elif t == "control_cancel_request":
            rid = ev.get("request_id")
            if self.asks.pop(rid, None):  # answered elsewhere (e.g. on the phone)
                await decky.emit("claude_ask_done", rid)
                await self._input_release_if_done("answered elsewhere")
        elif t == "rate_limit_event":
            self.usage = ev.get("rate_limit_info")
            self._save()
            await decky.emit("claude_usage", self.usage)
        else:
            await self._handle(ev)

    async def _on_request(self, rid, req):
        sub = req.get("subtype")
        if sub == "hook_callback":
            try:
                self._respond(rid, deck_policy(req.get("input") or {}))
            except Exception:
                decky.logger.exception("deck policy failed")
                self._respond(rid, {})
        elif sub == "can_use_tool":
            name = req.get("tool_name", "")
            inp = req.get("input") or {}
            kind = {"AskUserQuestion": "question", "ExitPlanMode": "plan"}.get(name, "tool")
            card = {"id": rid, "kind": kind, "tool": _pretty_tool(name), "tool_name": name,
                    "title": _step_label(name, inp),
                    "summary": _tool_summary(name, inp), "reason": req.get("decision_reason") or "",
                    "description": req.get("description") or inp.get("description") or "",
                    "can_always": any(s.get("type") == "addRules" for s in req.get("permission_suggestions") or []),
                    "questions": inp.get("questions") if kind == "question" else None,
                    "plan": inp.get("plan") if kind == "plan" else None,
                    "ts": time.time(), "_req": req}
            self.asks[rid] = card
            decky.logger.info("approval %s arrived: %s %s", rid[-6:], kind, name)
            await decky.emit("claude_ask", {k: v for k, v in card.items() if k != "_req"})
        else:
            self._respond(rid, {})

    async def _handle(self, ev):
        """Translate one stream-json event into UI entries."""
        t = ev.get("type")
        if ev.get("session_id"):
            self.session_id = ev["session_id"]
        if t == "stream_event":
            e = ev.get("event", {})
            if e.get("type") == "content_block_delta" and e.get("delta", {}).get("type") == "text_delta":
                await decky.emit("claude_delta", e["delta"].get("text", ""))
                if self.tts_on:
                    self._tts_stream(e["delta"].get("text", ""))
            elif e.get("type") == "content_block_stop" and self.tts_on:
                self._tts_stream("\n", flush=True)
        elif t == "assistant":
            if ev.get("error") == "authentication_failed" or (ev.get("is_api_error_message") and _AUTH_RE.search(
                    " ".join(b.get("text", "") for b in ev.get("message", {}).get("content", []) if isinstance(b, dict)))):
                await self._signed_out()  # the result event right after carries the message
                return
            for block in ev.get("message", {}).get("content", []):
                if block.get("type") == "text" and block.get("text", "").strip():
                    self.turn_text.append(block["text"].strip())
                    await self._push("assistant", block["text"].strip())
                elif block.get("type") == "tool_use" and block.get("name") not in ("AskUserQuestion",):
                    name = block.get("name", "")
                    await self._push("tool", _step_label(name, block.get("input")), name=name,
                                     detail=_tool_summary(name, block.get("input")))
        elif t == "user" and ev.get("isReplay"):
            # The CLI took everything queued so far into this turn (it merges queued messages
            # into one echo), so nothing we've written is still waiting.
            self.inflight = 0
            self.turn_active = True
            self.turn_spoken |= any(self.spoken)
            self.spoken.clear()
            await self._set_running(True)
            if self.voice == "always" or (self.voice == "voice" and self.turn_spoken):
                if not self.tts_on:
                    self.tts_on, self.tts_buf, self.tts_code = True, "", False
                    await self.speaker.begin()
                    await decky.emit("claude_speaking", True)
        elif t == "user":
            content = ev.get("message", {}).get("content", [])
            for block in content if isinstance(content, list) else []:
                if block.get("type") == "tool_result" and block.get("is_error"):
                    c = block.get("content")
                    if isinstance(c, list):
                        c = " ".join(x.get("text", "") for x in c if isinstance(x, dict))
                    if c and "user tapped Deny" not in c:
                        await self._push("tool_error", _clip(c, 300))
        elif t == "system":
            sub = ev.get("subtype")
            if sub == "compact_boundary":
                await self._push("info", "Conversation compacted to save space")
            elif sub == "api_retry":
                await decky.emit("claude_notice", f"Retrying… ({ev.get('error') or 'busy'})")
        elif t == "result":
            self.turn_active = False
            self.turn_spoken = False
            self.turn_text = []
            if self.tts_on:
                self._tts_stream("", flush=True)
                self.tts_on = False
                asyncio.create_task(self._tts_finish())
            secs = (ev.get("duration_ms") or 0) / 1000
            if ev.get("is_error") or ev.get("subtype") not in (None, "success"):
                err = ev.get("result") or ev.get("subtype") or "error"
                if ev.get("subtype") == "error_during_execution" and not ev.get("result"):
                    await self._push("info", "Stopped.")
                else:
                    if "No conversation found" in str(err):
                        self.session_id = None
                    if _AUTH_RE.search(str(err)):
                        await self._signed_out()
                        err = SIGNED_OUT_MSG
                    await self._push("error", _clip(err, 600))
            else:
                await self._push("done", f"{secs:.0f}s" if secs >= 1 else "")
            if self.inflight == 0:
                await self._set_running(False)
            else:  # more messages are waiting; a new turn starts right away
                self.turn_active = True
