#!/usr/bin/env python3
"""Stdio MCP server exposing Steam client controls to Claude.

Each tool is a JavaScript snippet evaluated in Steam's SharedJSContext through the
CEF remote debugger on localhost:8080 (the same channel Decky Loader uses).
"""
import asyncio
import json
import re
import os
import sys
import time

import aiohttp

import deck_tools

CDP_LIST = "http://127.0.0.1:8080/json"
MAX_OUTPUT = 60_000
SIGN_IN_TIMEOUT = 15 * 60
SECRETS_DIR = os.path.expanduser("~/.local/state/claude-deck/secrets")
BACKUPS_DIR = os.path.expanduser("~/.local/share/claude-deck/backups")
KEEP_BACKUPS = 10

PRELUDE = r"""
// Steam's own modules. Older Steam builds bundle the UI with webpack (window.webpackChunksteamui);
// newer ones, like recent SteamOS on the Legion Go S, load ES modules and have no webpack global,
// so that lookup must never run eagerly or crash a tool. Decky's @decky/ui (window.DFL) can search
// either kind, so it is the fallback.
let __req;
const webpackReq = () => {
  if (__req !== undefined) return __req;
  __req = null;
  try {
    const chunk = window.webpackChunksteamui;
    if (chunk && typeof chunk.push === "function") chunk.push([[Symbol()], {}, x => { __req = x; }]);
  } catch (e) { __req = null; }
  return __req;
};
const findModule = (src) => {
  const r = webpackReq();
  if (r && r.m) {
    const id = Object.keys(r.m).find(i => { try { return r.m[i].toString().includes(src); } catch { return false; } });
    if (id) return r(id);
  }
  return null;
};
// An exported function or object whose source mentions `src`, through webpack or @decky/ui.
const findExport = (test) => {
  const dfl = window.DFL;
  try {
    if (dfl && typeof dfl.findModuleExport === "function") { const e = dfl.findModuleExport(test); if (e) return e; }
  } catch {}
  const r = webpackReq();
  if (r && r.m) {
    for (const id of Object.keys(r.m)) {
      let m; try { m = r(id); } catch { continue; }
      for (const e of Object.values(m || {})) { try { if (test(e)) return e; } catch {} }
    }
  }
  return null;
};
const srcHas = (e, text) => typeof e === "function" && e.toString().includes(text);
const perfStore = () => {
  if (window.SystemPerfStore) return window.SystemPerfStore;
  const m = findModule("window.SystemPerfStore=");
  let c = m && Object.values(m).find(v => typeof v === "function" && v.Get);
  if (!c) c = findExport(e => typeof e === "function" && typeof e.Get === "function" && (srcHas(e, "SetFPSLimit") || srcHas(e, "msgSettingsPerApp")));
  if (c) { try { return c.Get(); } catch {} }
  return findExport(e => e && typeof e === "object" && "msgSettingsPerApp" in e && typeof e.SetFPSLimit === "function");
};
const setSetting = (key, value) => {
  const m = findModule("SteamClient.Settings.SetSetting(");
  let f = m && Object.values(m).find(x => typeof x === "function" && x.toString().includes("SetSetting("));
  if (!f) f = findExport(e => srcHas(e, "SteamClient.Settings.SetSetting(") && e.length >= 2);
  if (!f) throw new Error("This Steam version doesn't expose its settings writer, so this setting can't be changed from here");
  return f(key, value);
};
const steamSettings = () => (window.settingsStore && window.settingsStore.settings) || {};
const runningApps = () => (window.SteamUIStore && window.SteamUIStore.RunningApps) || [];
const SHORTCUT = 1073741824;
const appOverview = (id) => {
  const o = appStore.GetAppOverviewByAppID(Number(id));
  if (!o) throw new Error(`No app with appid ${id}`);
  return o;
};
const gameId = (o) => o.m_gameid || String(o.appid);
const appDetails = (id) => new Promise((res, rej) => {
  let h;
  const t = setTimeout(() => { h?.unregister(); rej(new Error("Timed out loading app details")); }, 8000);
  h = SteamClient.Apps.RegisterForAppDetails(Number(id), d => { clearTimeout(t); h?.unregister(); res(d); });
});
const plain = (o) => Object.fromEntries(Object.entries(o || {}).filter(([, v]) => v === null || ["string", "number", "boolean"].includes(typeof v)));
const sleep = (ms) => new Promise(r => setTimeout(r, ms));
"""

TOOLS = {
    "steam_js": {
        "description": "Run an async JavaScript function body in Steam's UI context (SharedJSContext) and return its JSON result. "
                       "Globals: SteamClient, appStore, collectionStore, appDetailsStore, settingsStore, SteamUIStore, etc. "
                       "Helpers: findModule(srcSubstring), perfStore(), setSetting(key,value), appOverview(appid), appDetails(appid), plain(obj), sleep(ms). "
                       "Use `return` to return a value. Use this for anything the other tools don't cover.",
        "schema": {"code": {"type": "string", "description": "Function body, e.g. `return Object.keys(SteamClient.Apps)`"}},
        "required": ["code"],
        "js": None,
    },
    "sign_in": {
        "description": "Ask the user to sign in to something without leaving the chat. Shows a card in the Claude chat "
                       "(and the Quick Access Menu) with the URL as a QR code, an 'Open here' button that opens Steam's "
                       "built-in browser, an optional device/user code with a Copy button, and optionally a box for the "
                       "user to paste a value back. Blocks until the user finishes or cancels (up to 15 minutes). "
                       "Use it for device-code logins (Microsoft, GitHub, etc.), OAuth URLs whose resulting code must be "
                       "pasted back (e.g. legendary/Epic authorizationCode), or when you need a password or API token. "
                       "With ask_for='secret' the value is NOT returned; it is saved to a 0600 file and you get the path, "
                       "so pipe it into commands (e.g. `--password-stdin < path`) and delete the file when done. "
                       "Start background login commands (device-code flows) BEFORE calling this so their code is ready.",
        "schema": {
            "service": {"type": "string", "description": "What the user signs in to, e.g. 'Microsoft (Minecraft)'"},
            "url": {"type": "string", "description": "Page the user must visit"},
            "code": {"type": "string", "description": "Device/user code to enter on that page, if any"},
            "instructions": {"type": "string", "description": "One or two short sentences on what to do"},
            "ask_for": {"type": "string", "enum": ["none", "text", "secret"], "default": "none",
                        "description": "'text' to have the user paste a code back, 'secret' for passwords/tokens"},
            "input_label": {"type": "string", "description": "Label for the input box"},
        },
        "required": ["service"],
        "js": None,
    },
    "screenshot": {
        "description": "Capture what's on the handheld's screen right now (the game, after closing the Quick Access Menu) "
                       "and return the PNG path. Then Read the file to see it.",
        "schema": {},
        "js": None,
    },
    "backup_saves": {
        "description": "Snapshot a game's save files before anything risky (changing Proton version, mods, "
                       "deleting or moving game files). Pass the absolute save paths (find them from the game's "
                       "PCGamingWiki 'Save game data location', its compatdata prefix, or the launcher). "
                       "Keeps the last 10 per game. Returns the backup file.",
        "schema": {"game": {"type": "string", "description": "Game name, used to group backups"},
                   "paths": {"type": "array", "items": {"type": "string"}, "description": "Absolute files/folders"}},
        "required": ["game", "paths"],
        "js": None,
    },
    "list_backups": {
        "description": "List save backups made with backup_saves, newest first (optionally for one game).",
        "schema": {"game": {"type": "string"}},
        "js": None,
    },
    "restore_backup": {
        "description": "Restore a save backup over the current saves (they're backed up first, as 'before-restore').",
        "schema": {"file": {"type": "string", "description": "A path from list_backups"}},
        "required": ["file"],
        "js": None,
    },
    "list_games": {
        "description": "List games in the Steam library (including non-Steam shortcuts), most recently played first.",
        "schema": {
            "query": {"type": "string", "description": "Case-insensitive name filter"},
            "installed_only": {"type": "boolean", "default": True},
            "limit": {"type": "integer", "default": 50},
        },
        "js": r"""
const col = ARGS.installed_only === false ? collectionStore.allGamesCollection : collectionStore.localGamesCollection;
const q = (ARGS.query || "").toLowerCase();
let apps = [...col.allApps].filter(a => !q || a.display_name.toLowerCase().includes(q));
apps.sort((a, b) => (b.rt_last_time_played || 0) - (a.rt_last_time_played || 0));
return { total: apps.length, games: apps.slice(0, ARGS.limit || 50).map(a => ({
  appid: a.appid, name: a.display_name, installed: a.installed, non_steam: a.app_type === SHORTCUT,
  size_gb: +(Number(a.size_on_disk || 0) / 1e9).toFixed(1),
  hours: +((a.minutes_playtime_forever || 0) / 60).toFixed(1),
  last_played: a.rt_last_time_played ? new Date(a.rt_last_time_played * 1000).toISOString().slice(0, 10) : null,
})) };
""",
    },
    "game_info": {
        "description": "Details for one game: launch options, compatibility tool (Proton), install info, cloud status, etc.",
        "schema": {"appid": {"type": "integer"}},
        "required": ["appid"],
        "js": r"""
const o = appOverview(ARGS.appid);
const d = await appDetails(o.appid);
const running = runningApps().some(a => a.appid === o.appid);
return { appid: o.appid, name: o.display_name, non_steam: o.app_type === SHORTCUT, installed: o.installed, running,
         compat_data_path: `~/.steam/steam/steamapps/compatdata/${o.appid}/pfx`, details: plain(d) };
""",
    },
    "set_launch_options": {
        "description": "Set a game's launch options (e.g. `PROTON_LOG=1 %command%`). Pass an empty string to clear.",
        "schema": {"appid": {"type": "integer"}, "options": {"type": "string"}},
        "required": ["appid", "options"],
        "js": r"""
const o = appOverview(ARGS.appid);
if (o.app_type === SHORTCUT) SteamClient.Apps.SetShortcutLaunchOptions(o.appid, ARGS.options);
else SteamClient.Apps.SetAppLaunchOptions(o.appid, ARGS.options);
await sleep(300);
const d = await appDetails(o.appid);
return { name: o.display_name, launch_options: d.strLaunchOptions };
""",
    },
    "list_compat_tools": {
        "description": "List the compatibility tools (Proton versions) available for a game.",
        "schema": {"appid": {"type": "integer"}},
        "required": ["appid"],
        "js": "return await SteamClient.Apps.GetAvailableCompatTools(Number(ARGS.appid));",
    },
    "set_compat_tool": {
        "description": "Force a compatibility tool for a game by its internal name (strToolName from list_compat_tools). Empty string resets to default.",
        "schema": {"appid": {"type": "integer"}, "tool": {"type": "string"}},
        "required": ["appid", "tool"],
        "js": r"""
SteamClient.Apps.SpecifyCompatTool(Number(ARGS.appid), ARGS.tool);
await sleep(300);
const d = await appDetails(ARGS.appid);
return { compat_tool: d.strCompatToolName, display: d.strCompatToolDisplayName };
""",
    },
    "launch_game": {
        "description": "Launch a game.",
        "schema": {"appid": {"type": "integer"}},
        "required": ["appid"],
        "js": r"""
const o = appOverview(ARGS.appid);
SteamClient.Apps.RunGame(gameId(o), "", -1, 100);
return { launching: o.display_name };
""",
    },
    "stop_game": {
        "description": "Force-quit a running game (unsaved progress is lost).",
        "schema": {"appid": {"type": "integer"}},
        "required": ["appid"],
        "js": r"""
const o = appOverview(ARGS.appid);
SteamClient.Apps.TerminateApp(gameId(o), false);
return { stopping: o.display_name };
""",
    },
    "running_games": {
        "description": "List currently running games.",
        "schema": {},
        "js": "return runningApps().map(a => ({ appid: a.appid, name: a.display_name }));",
    },
    "get_performance": {
        "description": "Read Game Mode performance settings: FPS limit, refresh rate, TDP, per-game profile, overlay level, limits.",
        "schema": {},
        "js": r"""
const p = perfStore();
const s = steamSettings();
return { perf_api_available: !!(SteamClient.System && SteamClient.System.Perf) && !!p,
         ...(p ? {} : { note: "Steam's performance settings weren't found on this Steam version; the Quick Access Performance tab still works" }),
         current_game_id: p?.nCurrentGameID,
         per_app: p?.msgSettingsPerApp, global: p?.msgSettingsGlobal, limits: p?.msgLimits, state: p?.msgState,
         tdp_limit_enabled: s.steamos_tdp_limit_enabled, tdp_limit_watts: s.steamos_tdp_limit };
""",
    },
    "tdp_plugins": {
        "description": "List installed Decky plugins that control TDP (SimpleDeckyTDP, PowerTools and similar) and "
                       "what they set for a game (default: the running game). When one is in charge, Steam's own TDP "
                       "setting doesn't decide the limit: tell the user what the plugin has set and don't override it.",
        "schema": {"appid": {"type": "integer", "description": "Game appid; omit for the running game"}},
        "js": "",
    },
    "set_performance": {
        "description": "Change Game Mode performance settings. Omit a field to leave it unchanged. "
                       "fps_limit/refresh_hz apply to the current game's profile (or global profile).",
        "schema": {
            "fps_limit": {"type": "integer", "description": "FPS cap; 0 disables the cap"},
            "refresh_hz": {"type": "integer", "description": "Display refresh rate in Hz. The allowed range depends on the "
                           "handheld (Steam Deck LCD 40-60, OLED 45-90, Legion Go S up to 120); get_performance's limits has it"},
            "tdp_watts": {"type": "integer", "description": "TDP limit in watts; 0 disables the limit. The allowed range "
                          "depends on the handheld; get_performance's limits has it"},
            "per_game_profile": {"type": "boolean", "description": "Use a game-specific profile for the current game"},
            "perf_overlay_level": {"type": "integer", "description": "Performance overlay level 0-4"},
        },
        "js": r"""
const p = perfStore();
const done = [];
// Check values against this handheld's own limits (they differ between Steam Deck models and
// the Legion Go S), so a Deck-sized value is never forced onto another screen or chip.
const lim = p?.msgLimits || {};
const range = (v, lo, hi, what, unit) => {
  if (v > 0 && lo != null && hi != null && hi > 0 && (v < lo || v > hi))
    throw new Error(`${what} ${v}${unit} is outside this handheld's range (${lo}-${hi}${unit})`);
};
if (ARGS.refresh_hz != null) range(ARGS.refresh_hz, lim.display_refresh_manual_hz_min, lim.display_refresh_manual_hz_max, "Refresh rate", " Hz");
if (ARGS.tdp_watts != null) range(ARGS.tdp_watts, lim.tdp_limit_min, lim.tdp_limit_max, "TDP", " W");
const needsPerf = ["fps_limit", "refresh_hz", "per_game_profile", "perf_overlay_level"].some(k => ARGS[k] != null);
if (needsPerf && !(SteamClient.System && SteamClient.System.Perf)) throw new Error("Steam's performance controls are only available in Game Mode");
if (needsPerf && !p) throw new Error("Steam's performance settings weren't found on this Steam version. Set it in the Quick Access menu's Performance tab instead");
const call = (name, ...a) => {
  if (typeof p[name] !== "function") throw new Error(`This Steam version has no ${name}, so it can't be changed from here. Use the Quick Access menu's Performance tab`);
  return p[name](...a);
};
if (ARGS.per_game_profile != null) { call("SetGameSpecificProfileEnabled", ARGS.per_game_profile); done.push("per_game_profile"); await sleep(300); }
if (ARGS.fps_limit != null) {
  if (ARGS.fps_limit > 0) { call("SetFPSLimit", false, ARGS.fps_limit); call("SetFPSLimitEnabled", true); }
  else call("SetFPSLimitEnabled", false);
  done.push("fps_limit");
}
if (ARGS.refresh_hz != null) { call("SetDisplayRefreshRateManualHz", false, ARGS.refresh_hz); done.push("refresh_hz"); }
if (ARGS.perf_overlay_level != null) { call("SetPerfOverlayLevel", ARGS.perf_overlay_level); done.push("perf_overlay_level"); }
if (ARGS.tdp_watts != null) {
  if (p && typeof p.SetTDPLimitEnabled === "function" && typeof p.SetTDPLimit === "function") {
    // Newer SteamOS keeps TDP in the performance profile, like the FPS cap.
    if (ARGS.tdp_watts > 0) { p.SetTDPLimit(false, ARGS.tdp_watts); p.SetTDPLimitEnabled(true); }
    else p.SetTDPLimitEnabled(false);
    done.push("tdp (profile)");
  } else {
    if (ARGS.tdp_watts > 0) { await setSetting("steamos_tdp_limit_enabled", true); await setSetting("steamos_tdp_limit", ARGS.tdp_watts); }
    else await setSetting("steamos_tdp_limit_enabled", false);
    done.push("tdp");
  }
}
await sleep(500);
const s = steamSettings();
return { applied: done, per_app: p?.msgSettingsPerApp, limits: p?.msgLimits,
         tdp_limit_enabled: s.steamos_tdp_limit_enabled, tdp_limit_watts: s.steamos_tdp_limit };
""",
    },
}


# Tab names Steam uses for its shared UI context, as Decky Loader lists them (injector.py). Newer
# Steam builds can show more than one; the one that runs the Game Mode UI loads from steamloopback.
SHARED_CTX_NAMES = ("SharedJSContext", "Steam Shared Context presented by Valve\u2122", "Steam", "SP")


def pick_tab(tabs):
    named = [t for t in tabs if t.get("title") in SHARED_CTX_NAMES and t.get("webSocketDebuggerUrl")]
    ui = [t for t in named if "steamloopback.host/routes/" in t.get("url", "") or "steamloopback.host/index.html" in t.get("url", "")]
    for t in ui + [t for t in named if t.get("title") == "SharedJSContext"] + named:
        return t["webSocketDebuggerUrl"]
    return None


def friendly_error(text):
    """Steam's raw JS errors ("Cannot read properties of undefined (reading 'push')") mean nothing to
    the user; say that this Steam version lacks what the tool needs, and keep the detail."""
    text = str(text or "").strip()
    if re.search(r"Cannot read propert|is not a function|is undefined|is not defined|undefined is not", text):
        first = text.splitlines()[0]
        return (f"This Steam version doesn't have what this tool expects ({first}). "
                "The Quick Access menu can still change it by hand.")
    return text


async def cdp_eval(body, args):
    expr = (
        "(async () => {" + PRELUDE + "\nconst ARGS = " + json.dumps(args) + ";\n"
        + "const __v = await (async () => {\n" + body + "\n})();\n"
        + "return JSON.stringify(__v === undefined ? null : __v, (k, x) => typeof x === 'bigint' ? String(x) : x);\n})()"
    )
    timeout = aiohttp.ClientTimeout(total=45)
    async with aiohttp.ClientSession(timeout=timeout) as s:
        try:
            tabs = await (await s.get(CDP_LIST)).json()
        except aiohttp.ClientError as e:
            raise RuntimeError(f"Steam's debugger at :8080 is not reachable ({e}). Is Steam running?")
        url = pick_tab(tabs)
        if not url:
            raise RuntimeError("Steam's SharedJSContext was not found")
        async with s.ws_connect(url, max_msg_size=0) as ws:
            await ws.send_json({"id": 1, "method": "Runtime.evaluate", "params": {
                "expression": expr, "awaitPromise": True, "returnByValue": True}})
            async for msg in ws:
                d = json.loads(msg.data)
                if d.get("id") != 1:
                    continue
                if "error" in d:
                    raise RuntimeError(d["error"].get("message"))
                r = d["result"]
                if "exceptionDetails" in r:
                    ex = r["exceptionDetails"]
                    raise RuntimeError(friendly_error(ex.get("exception", {}).get("description") or ex.get("text")))
                return r["result"].get("value")
    raise RuntimeError("No response from Steam")


def tool_list():
    out = []
    for name, t in TOOLS.items():
        out.append({"name": name, "description": t["description"], "inputSchema": {
            "type": "object", "properties": t["schema"], "required": t.get("required", [])}})
    return out


async def sign_in(args):
    req = {k: args[k] for k in ("service", "url", "code", "instructions", "ask_for", "input_label") if args.get(k)}
    sid = await cdp_eval("if (!window.__claudeDeck) throw new Error('The Claude plugin UI is not loaded'); "
                         "return window.__claudeDeck.signIn(ARGS);", req)
    sid = json.loads(sid)
    deadline = time.monotonic() + SIGN_IN_TIMEOUT
    result = None
    while time.monotonic() < deadline:
        r = await cdp_eval("return window.__claudeDeck ? await window.__claudeDeck.wait(ARGS.id, 25000) "
                           ": {status: 'cancelled', value: 'Plugin unloaded'};", {"id": sid})
        result = json.loads(r or "null")
        if result:
            break
    if not result:
        await cdp_eval("window.__claudeDeck?.cancel(ARGS.id); return null;", {"id": sid})
        return {"status": "timeout", "note": "The user did not respond within 15 minutes; the card was removed."}
    if result.get("status") == "submitted" and req.get("ask_for") == "secret":
        os.makedirs(SECRETS_DIR, mode=0o700, exist_ok=True)
        path = os.path.join(SECRETS_DIR, sid)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(result.pop("value", ""))
        result["secret_file"] = path
        result["note"] = "Value saved without showing it to you. Use it from the file, then delete the file."
    return result


async def take_screenshot():
    try:
        await cdp_eval("window.DFL?.Navigation?.CloseSideMenus(); return null;", {})
        await asyncio.sleep(0.6)
    except Exception:
        pass  # capture anyway
    return await deck_tools.screenshot()


def _slug(name):
    return "".join(c if c.isalnum() else "-" for c in name.lower()).strip("-")[:60] or "game"


def backup_saves(game, paths):
    import tarfile
    paths = [os.path.expanduser(p) for p in paths]
    missing = [p for p in paths if not os.path.exists(p)]
    if missing:
        raise RuntimeError(f"Not found: {', '.join(missing)}")
    d = os.path.join(BACKUPS_DIR, _slug(game))
    os.makedirs(d, exist_ok=True)
    out = os.path.join(d, time.strftime("%Y%m%d-%H%M%S") + ".tar.gz")
    with tarfile.open(out, "w:gz") as t:
        for p in paths:
            t.add(p, arcname=p.lstrip("/"))
    for old in sorted(f for f in os.listdir(d) if f.endswith(".tar.gz"))[:-KEEP_BACKUPS]:
        os.remove(os.path.join(d, old))
    return {"file": out, "size_mb": round(os.path.getsize(out) / 1e6, 1), "paths": paths}


def list_backups(game=None):
    out = []
    if not os.path.isdir(BACKUPS_DIR):
        return out
    for g in sorted(os.listdir(BACKUPS_DIR)):
        if game and g != _slug(game):
            continue
        for f in sorted(os.listdir(os.path.join(BACKUPS_DIR, g)), reverse=True):
            p = os.path.join(BACKUPS_DIR, g, f)
            out.append({"game": g, "file": p, "size_mb": round(os.path.getsize(p) / 1e6, 1)})
    return out


def restore_backup(file):
    import tarfile
    file = os.path.realpath(os.path.expanduser(file))
    if not file.startswith(os.path.realpath(BACKUPS_DIR) + os.sep):
        raise RuntimeError("Only backups made by backup_saves can be restored")
    with tarfile.open(file) as t:
        members = t.getmembers()
        existing = [p for p in {"/" + m.name for m in members if not m.isdir()} if os.path.exists(p)]
        safety = None
        if existing:
            safety = backup_saves(os.path.basename(os.path.dirname(file)) + "-before-restore", existing)
        for m in members:
            if m.name.startswith(("/", "..")) or "/../" in m.name:
                raise RuntimeError("Unsafe path in backup")
        t.extractall("/", members=members, filter="tar")
    return {"restored": file, "files": len(members), "previous_saved_to": safety and safety["file"]}


def _running_appid():
    try:
        apps = json.loads(asyncio.run(cdp_eval(TOOLS["running_games"]["js"], {})) or "[]")
        return apps[0]["appid"] if apps else None
    except Exception:
        return None


def call_tool(name, args):
    t = TOOLS.get(name)
    if not t:
        return f"Unknown tool {name}", True
    if name in ("backup_saves", "list_backups", "restore_backup"):
        try:
            fn = {"backup_saves": lambda: backup_saves(args["game"], args["paths"]),
                  "list_backups": lambda: list_backups(args.get("game")),
                  "restore_backup": lambda: restore_backup(args["file"])}[name]
            return json.dumps(fn()), False
        except Exception as e:
            return f"{type(e).__name__}: {e}", True
    if name == "screenshot":
        try:
            return json.dumps({"path": asyncio.run(take_screenshot())}), False
        except Exception as e:
            return f"{type(e).__name__}: {e}", True
    if name in ("tdp_plugins", "get_performance", "set_performance"):
        try:
            appid = args.get("appid") or _running_appid()
            plugins = deck_tools.tdp_plugins(appid)
        except Exception:
            appid, plugins = None, []
        if name == "tdp_plugins":
            return json.dumps({"appid": appid, "plugins": plugins,
                               "in_charge": deck_tools.tdp_plugin_in_charge(appid)}), False
        if name == "set_performance" and args.get("tdp_watts") is not None:
            boss = deck_tools.tdp_plugin_in_charge(appid)
            if boss:
                return (f"Not changed: {boss['name']} controls the TDP for this game "
                        f"({boss.get('source', 'its own settings')}: {boss.get('tdp_watts', 'unknown')} W), so Steam's TDP "
                        f"setting would be overridden. Tell the user what {boss['name']} has set, and that they can change "
                        f"it in {boss['name']}'s panel in Quick Access. FPS cap and refresh rate can still be set here."), True
        if name == "get_performance" and plugins:
            try:
                text = asyncio.run(cdp_eval(t["js"], args))
                data = json.loads(text or "null") or {}
                data["tdp_plugins"] = plugins
                return json.dumps(data)[:MAX_OUTPUT], False
            except Exception as e:
                return f"{type(e).__name__}: {e}", True
    if name == "sign_in":
        try:
            return json.dumps(asyncio.run(sign_in(args))), False
        except Exception as e:
            return f"{type(e).__name__}: {e}", True
    body = args.get("code", "") if name == "steam_js" else t["js"]
    try:
        text = asyncio.run(cdp_eval(body, args))
        return (text or "null")[:MAX_OUTPUT], False
    except Exception as e:
        return f"{type(e).__name__}: {e}", True


def handle(msg):
    method = msg.get("method")
    params = msg.get("params") or {}
    if method == "initialize":
        return {"protocolVersion": params.get("protocolVersion", "2025-06-18"),
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "steam", "version": "0.1.0"}}
    if method == "tools/list":
        return {"tools": tool_list()}
    if method == "tools/call":
        text, is_error = call_tool(params.get("name"), params.get("arguments") or {})
        return {"content": [{"type": "text", "text": text}], "isError": is_error}
    if method == "ping":
        return {}
    raise KeyError(method)


def main():
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        if "id" not in msg:
            continue  # notification
        try:
            reply = {"jsonrpc": "2.0", "id": msg["id"], "result": handle(msg)}
        except KeyError as e:
            reply = {"jsonrpc": "2.0", "id": msg["id"], "error": {"code": -32601, "message": f"Method not found: {e}"}}
        sys.stdout.write(json.dumps(reply) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main()
