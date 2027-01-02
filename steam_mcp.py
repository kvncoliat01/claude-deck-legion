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
  // Steam's settings store writes a client setting the way Steam itself does, when it has the method.
  const ss = window.settingsStore;
  // The Legion's Steam (test12, from Steam's own UI code per the PC session): GetClientSetting(key)
  // returns [value, setter]; the setter serializes the settings message and sends it with
  // SteamClient.Settings.SetSetting. Called as a method, since it uses `this`.
  try {
    const pair = ss && typeof ss.GetClientSetting === "function" ? ss.GetClientSetting(key) : null;
    if (Array.isArray(pair) && typeof pair[1] === "function") return pair[1].call(ss, value);
  } catch (e) {
    if (!(ss && (typeof ss.SetClientSetting === "function" || typeof ss.SetSetting === "function"))) throw e;
  }
  for (const name of ["SetClientSetting", "SetSetting"]) {
    if (ss && typeof ss[name] === "function") { try { return ss[name](key, value); } catch (e) { if (name === "SetSetting") throw e; } }
  }
  const m = findModule("SteamClient.Settings.SetSetting(");
  let f = m && Object.values(m).find(x => typeof x === "function" && x.toString().includes("SetSetting("));
  if (!f) f = findExport(e => srcHas(e, "SteamClient.Settings.SetSetting(") && e.length >= 2);
  if (!f) throw new Error("This Steam version doesn't expose its settings writer, so this setting can't be changed from here");
  return f(key, value);
};
// Steam's client settings. On the Legion's Steam, settingsStore.settings is empty and the values live in
// m_ClientSettings (PC session's read, Jan 1; older builds: clientSettings or settings).
const steamSettings = () => { const ss = window.settingsStore; return (ss && (ss.m_ClientSettings || ss.clientSettings || ss.settings)) || {}; };
// The TDP limit Steam uses, for get_performance and set_performance's read-back. On the Legion Go S
// (and newer SteamOS) it's the settings-store switch steamos_tdp_limit_enabled with the watts in
// steamos_tdp_limit; the performance profile's tdp fields there are an older copy with a 15 W max
// (PC session's read of Kevin's Legion, Jan 1). Only without the settings keys does the profile decide.
// The backend says so on the Legion (_tdp_by_settings), since after a Decky restart Steam's settings
// can be missing for a while (PC session, Jan 1) and the profile's copy must not be used instead.
const tdpUsesSettings = () => (typeof ARGS !== "undefined" && ARGS && ARGS._tdp_by_settings) || steamSettings().steamos_tdp_limit_enabled !== undefined;
const tdpSettingsLoaded = () => steamSettings().steamos_tdp_limit_enabled !== undefined;
const tdpNow = (pa) => {
  const st = steamSettings();
  if (tdpUsesSettings()) {
    if (!tdpSettingsLoaded()) return { source: "Steam's TDP limit switch (settings)", enabled: null, watts: null, note: "Claude Deck couldn't find Steam's TDP setting on this Steam version; the Quick Access Performance tab shows it" };
    const on = !!st.steamos_tdp_limit_enabled;
    return { source: "Steam's TDP limit switch (settings)", enabled: on, watts: on ? Number(st.steamos_tdp_limit) : null,
             saved_watts: Number(st.steamos_tdp_limit), note: on ? undefined : "the TDP limit switch is off, so the saved watts aren't applied" };
  }
  if (pa && (pa.tdp_limit !== undefined || pa.is_tdp_limit_enabled !== undefined)) {
    const on = !!pa.is_tdp_limit_enabled;
    return { source: "this game's performance profile", enabled: on, watts: on ? pa.tdp_limit : null, saved_watts: pa.tdp_limit,
             note: on ? undefined : "the TDP limit switch is off, so the saved watts aren't applied" };
  }
  return { source: "none found", enabled: null, watts: null };
};
// The FPS cap on the Legion's Steam (Kevin's read, Jan 2): with gamescope_enable_app_target_framerate on,
// the Quick Access slider is gamescope_app_target_framerate and its switch is gamescope_disable_framelimit.
// The older per-app fps_limit and GAMESCOPE_FPS_LIMIT don't follow there.
const fpsUsesSettings = () => steamSettings().gamescope_enable_app_target_framerate === true;
const fpsNow = () => {
  const st = steamSettings();
  const off = st.gamescope_disable_framelimit !== false;
  return { source: "Steam's frame limit (Quick Access)", enabled: !off, cap: off ? null : Number(st.gamescope_app_target_framerate),
           saved_cap: Number(st.gamescope_app_target_framerate), note: off ? "the frame limit is off, so there's no FPS cap" : undefined };
};
const tdpHoldsFps = () => { const t = tdpNow(); return t.enabled ? `A ${t.watts} W TDP limit is on, which can hold the FPS below the cap.` : undefined; };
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
         // v1.0.21: the TDP Steam uses, from where Steam keeps it on this handheld (see tdpNow).
         tdp: tdpNow(p?.msgSettingsPerApp),
         ...(fpsUsesSettings() ? { fps: { ...fpsNow(), tdp_note: tdpHoldsFps() }, fps_note: "per_app.fps_limit is an older copy that Quick Access doesn't use here" } : {}),
         ...(tdpUsesSettings() && p?.msgLimits ? { tdp_note: "limits.tdp_limit_min/max belong to the profile's older TDP fields; the real range is in tdp_range" } : {}) };
""",
    },
    "tdp_plugins": {
        "description": "List installed Decky plugins that control TDP (SimpleDeckyTDP, PowerTools and similar) and "
                       "what they set for a game (default: the running game). When one is in charge, Steam's own TDP "
                       "setting doesn't decide the limit: tell the user what the plugin has set and don't override it.",
        "schema": {"appid": {"type": "integer", "description": "Game appid; omit for the running game"}},
        "js": "",
    },
    "perf_check": {
        "description": "Read-only diagnostic for performance settings that don't stick: for each of Steam's UI "
                       "contexts, shows whether Decky runs there, how the performance store was found, its methods, "
                       "the running game's active profile (per_app), global settings and limits. Saved to "
                       "~/.local/share/claude-deck/perf-check.json. Show the user the whole output when they ask for it.",
        "schema": {},
        "js": None,
    },
    "set_performance": {
        "description": "Change Game Mode performance settings. Omit a field to leave it unchanged. "
                       "fps_limit/refresh_hz apply to the current game's profile (or global profile). Every change is read back "
                       "from Steam; an error means it didn't take. After a TDP change the result includes hardware_tdp_watts, "
                       "the power limit the firmware applies (read about 3 s later), so don't check it separately with Bash "
                       "or another tool: each extra check needs its own approval.",
        "schema": {
            "fps_limit": {"type": "integer", "description": "FPS cap; 0 disables the cap. Without VRR it must be one of the caps Steam offers "
                          "(get_performance's limits.fps_limit_options); with VRR on (per_app.is_vrr_enabled) any value from 10 works"},
            "refresh_hz": {"type": "integer", "description": "Display refresh rate in Hz. The allowed range depends on the "
                           "handheld (Steam Deck LCD 40-60, OLED 45-90, Legion Go S up to 120); get_performance's limits has it"},
            "tdp_watts": {"type": "integer", "description": "TDP limit in watts; 0 disables the limit. Applies to the current "
                          "game's profile, like the Quick Access TDP slider. The allowed range is limits.tdp_limit_min-max "
                          "from get_performance; get_performance's tdp shows the current switch and watts"},
            "tdp_enabled": {"type": "boolean", "description": "Turn the TDP limit switch on or off without changing the slider's "
                            "number (tdp_watts sets the number and turns it on)"},
            "per_game_profile": {"type": "boolean", "description": "Use a game-specific profile for the current game. Set it "
                                 "in the same call as tdp_watts or fps_limit to change that game's own profile"},
            "perf_overlay_level": {"type": "integer", "description": "Performance overlay level 0-4"},
        },
        "js": r"""
// Steam's performance store: setters on it, and the running game's active profile in msgSettingsPerApp.
// Each change is read back from the store afterwards and only reported as done when Steam shows it
// (v1.0.8 on the Legion Go S reported an FPS cap that never took).
let p = perfStore();
const fresh = () => perfStore() || p;
const perApp = () => (fresh() && fresh().msgSettingsPerApp) || {};
const limits = () => (fresh() && fresh().msgLimits) || {};
const list = (x) => { try { return Array.from(x || []).map(Number).filter(n => !isNaN(n)); } catch { return []; } };
const done = [], failed = [], soft = [];
const range = (v, lo, hi, what, unit) => {
  if (v > 0 && lo != null && hi != null && hi > 0 && (v < lo || v > hi))
    throw new Error(`${what} ${v}${unit} is outside this handheld's range (${lo}-${hi}${unit})`);
};
const lim0 = limits();
if (ARGS.refresh_hz != null) range(ARGS.refresh_hz, lim0.display_refresh_manual_hz_min, lim0.display_refresh_manual_hz_max, "Refresh rate", " Hz");
const tdpRange = ARGS._tdp_range || (tdpUsesSettings() ? null : { min: lim0.tdp_limit_min, max: lim0.tdp_limit_max });
if (ARGS.tdp_watts != null && tdpRange) range(ARGS.tdp_watts, tdpRange.min, tdpRange.max, "TDP", " W");
const needsPerf = ["fps_limit", "refresh_hz", "per_game_profile", "perf_overlay_level"].some(k => ARGS[k] != null)
  || ((ARGS.tdp_watts != null || ARGS.tdp_enabled != null) && !tdpUsesSettings() && p && typeof p.SetTDPLimit === "function");
if (needsPerf && !(SteamClient.System && SteamClient.System.Perf)) throw new Error("Steam's performance controls are only available in Game Mode");
if (needsPerf && !p) throw new Error("Steam's performance settings weren't found on this Steam version. Set it in the Quick Access menu's Performance tab instead");
const has = (name) => p && typeof p[name] === "function";
const need = (name) => { if (!has(name)) throw new Error(`This Steam version has no ${name}, so it can't be changed from here. Use the Quick Access menu's Performance tab`); };
// Wait for Steam to show the change. The first argument of Steam's setters isn't documented and has
// differed between builds, so when the usual call doesn't take, try the other form once.
// Steam itself sends a state update (RegisterForStateChanges) after it applies a settings change; the
// store's copy alone can change without Steam applying anything. So a change only counts once Steam
// has sent an update since the write and that update shows the new value.
let notices = 0, sub = null;
try { sub = SteamClient.System.Perf.RegisterForStateChanges(() => { notices++; }); } catch {}
const canConfirm = !!sub;
const until = async (check, since, ms = ARGS._wait_ms || 3000) => {
  for (let t = 0; t <= ms; t += 50) {
    if ((!canConfirm || notices > since) && check(perApp())) return true;
    await sleep(50);
  }
  return false;
};
// Route 2, the fallback: build a settings update the way the Quick Access slider's request looks
// (the store's CreateSettingsUpdateRequest, per-app fields in settings_delta) and send it straight to
// Steam with SteamClient.System.Perf.UpdateSettings.
const sendUpdate = (delta) => {
  if (!has("CreateSettingsUpdateRequest")) throw new Error("no CreateSettingsUpdateRequest");
  if (!(SteamClient.System.Perf && typeof SteamClient.System.Perf.UpdateSettings === "function")) throw new Error("no UpdateSettings");
  const req = p.CreateSettingsUpdateRequest();
  let msg = null;
  try {
    const d = typeof req.settings_delta === "function" ? req.settings_delta() : null;
    const pa = d && typeof d.per_app === "function" ? d.per_app() : null;
    if (pa && Object.keys(delta).every(k => typeof pa["set_" + k] === "function")) {
      for (const [k, v] of Object.entries(delta)) pa["set_" + k](v);
      msg = req;
    }
  } catch { msg = null; }
  if (!msg) {
    const C = req && req.constructor;
    if (C && typeof C.fromObject === "function") {
      const o = typeof req.toObject === "function" ? req.toObject() : {};
      const sd = o.settings_delta || {};
      o.settings_delta = { ...sd, per_app: { ...(sd.per_app || {}), ...delta } };
      msg = C.fromObject(o);
    }
  }
  if (!msg) throw new Error("couldn't build Steam's settings update");
  const b64 = typeof msg.serializeBase64 === "function" ? msg.serializeBase64()
    : btoa(String.fromCharCode(...msg.serializeBinary()));
  SteamClient.System.Perf.UpdateSettings(b64);
};
const routes = {};
const R = (route, run) => Object.assign(run, { route });
const apply = async (what, variants, check, describe) => {
  if (check(perApp())) { done.push(what + " (already set)"); return true; }
  let unconfirmed = false;
  for (const run of variants) {
    const since = notices;
    try { await run(); } catch (e) { continue; }
    if (await until(check, since)) { done.push(what); if (run.route) routes[what] = run.route; return true; }
    if (check(perApp())) unconfirmed = true;
  }
  const now = perApp();
  (ARGS._fps_soft && what === "fps_limit" ? soft : failed).push(`${what}: ${unconfirmed ? "Steam's settings copy changed, but Steam didn't confirm applying it" : "Steam still shows " + describe(now)}`);
  return false;
};
// v1.0.21: the Legion's Steam leaves is_game_perf_profile_enabled out of the profile, and the old
// check took that as "already set", so the switch was never sent. Without the field, the state's
// active profile tells: the game's own id when its profile is in use, the general profile otherwise.
const profileOn = (s) => {
  if (s.is_game_perf_profile_enabled !== undefined) return !!s.is_game_perf_profile_enabled;
  const st = (fresh() && fresh().msgState) || {};
  const cur = Number(st.current_game_id ?? fresh()?.nCurrentGameID ?? 0), act = Number(st.active_profile_game_id ?? fresh()?.nActiveProfileGameID ?? 0);
  return cur && act ? act === cur : null;
};
if (ARGS.per_game_profile != null) {
  need("SetGameSpecificProfileEnabled");
  await apply("per_game_profile", [() => p.SetGameSpecificProfileEnabled(ARGS.per_game_profile)],
    s => profileOn(s) === !!ARGS.per_game_profile,
    s => { const on = profileOn(s); return on == null ? "no sign of which profile is in use" : on ? "a per-game profile" : "the default profile"; });
}
// Refresh rate before the FPS cap: the caps Steam offers depend on the refresh rate.
if (ARGS.refresh_hz != null) {
  if (limits().is_manual_display_refresh_rate_available === false)
    throw new Error("This handheld doesn't let Steam set the refresh rate by hand (Steam reports manual refresh rate as unavailable), so it can't be changed from here");
  need("SetDisplayRefreshRateManualHz");
  const v = ARGS.refresh_hz;
  await apply("refresh_hz", [() => p.SetDisplayRefreshRateManualHz(false, v), () => p.SetDisplayRefreshRateManualHz(true, v), () => p.SetDisplayRefreshRateManualHz(v)],
    s => s.display_refresh_manual_hz === undefined || Number(s.display_refresh_manual_hz) === v,
    s => `${s.display_refresh_manual_hz} Hz`);
}
if (ARGS.fps_limit != null) {
  need("SetFPSLimitEnabled");
  const v = ARGS.fps_limit;
  if (v > 0) {
    need("SetFPSLimit");
    const opts = list(limits().fps_limit_options);
    // With variable refresh rate (VRR) on, Steam's FPS slider takes any value, not just the listed steps.
    const vrr = !!perApp().is_vrr_enabled;
    if (vrr && v < 10) throw new Error(`${v} FPS is too low for a cap; use 10 or more`);
    if (!vrr && opts.length && !opts.includes(v)) {
      const hz = perApp().display_refresh_manual_hz;
      throw new Error(`${v} FPS isn't a cap Steam offers${hz ? ` at ${hz} Hz` : ""}. It offers ${opts.filter(n => n > 0).join(", ")} FPS; pick one of those, or change the refresh rate first.`);
    }
    await apply("fps_limit", [
      R("quick access setter", () => { p.SetFPSLimit(false, v); p.SetFPSLimitEnabled(true); }),
      R("settings update", () => sendUpdate({ fps_limit: v, is_fps_limit_enabled: true })),
      R("quick access setter (other form)", () => { p.SetFPSLimit(true, v); p.SetFPSLimitEnabled(true); }),
    ], s => !!s.is_fps_limit_enabled && Number(s.fps_limit) === v,
      s => s.is_fps_limit_enabled ? `a ${s.fps_limit} FPS cap` : "no FPS cap");
  } else {
    await apply("fps_limit", [R("quick access setter", () => p.SetFPSLimitEnabled(false)),
                              R("settings update", () => sendUpdate({ is_fps_limit_enabled: false }))],
      s => !s.is_fps_limit_enabled, s => `a ${s.fps_limit} FPS cap`);
  }
}
if (ARGS.perf_overlay_level != null) {
  need("SetPerfOverlayLevel");
  p.SetPerfOverlayLevel(ARGS.perf_overlay_level);
  done.push("perf_overlay_level");
}
// Settings route (the Legion): write the switch and watts, then wait until Steam's settings show them.
const settingsTdp = async (on, watts) => {
  for (let t = 0; !tdpSettingsLoaded() && t < 1500; t += 200) await sleep(200);
  if (!tdpSettingsLoaded()) { failed.push("tdp: Claude Deck couldn't find Steam's TDP setting (steamos_tdp_limit) on this Steam version. Don't retry: tell the user to set it in Quick Access > Performance, and that this is a Claude Deck bug to report"); return; }
  const want = (st) => !!st.steamos_tdp_limit_enabled === on && (watts == null || Number(st.steamos_tdp_limit) === watts);
  // Kevin (Jan 2): after switching games SteamOS can keep the last game's limit in the firmware
  // (Silksong showed 15 W in Steam, the firmware stayed at 11). So "already set" only counts when the
  // firmware agrees (_hw_tdp, read by the backend); otherwise switch the limit off and on again.
  const target = watts != null ? watts : Number(steamSettings().steamos_tdp_limit);
  const hwOff = on && ARGS._hw_tdp != null && Number(ARGS._hw_tdp) !== target;
  if (want(steamSettings()) && !hwOff) { done.push("tdp (already set)"); return; }
  if (want(steamSettings()) && hwOff) {
    await setSetting("steamos_tdp_limit_enabled", false);
    for (let t = 0; steamSettings().steamos_tdp_limit_enabled && t < 1500; t += 100) await sleep(100);
    await sleep(300);
    routes.tdp_reapplied = `the handheld applied ${ARGS._hw_tdp} W while Steam showed ${target} W, so the limit was switched off and on`;
  }
  const ss = window.settingsStore;
  const writer = ss && typeof ss.GetClientSetting === "function" ? "settingsStore.GetClientSetting setter" : ss && typeof ss.SetClientSetting === "function" ? "settingsStore.SetClientSetting" : ss && typeof ss.SetSetting === "function" ? "settingsStore.SetSetting" : "Steam's settings writer";
  if (watts != null) await setSetting("steamos_tdp_limit", watts);
  await setSetting("steamos_tdp_limit_enabled", on);
  for (let t = 0; t <= (ARGS._wait_ms || 3000); t += 100) {
    if (want(steamSettings())) { done.push("tdp"); routes.tdp = "steam settings"; return; }
    await sleep(100);
  }
  const st = steamSettings();
  failed.push(`tdp: Steam still shows the TDP limit ${st.steamos_tdp_limit_enabled ? "on at " + st.steamos_tdp_limit + " W" : "off"} after writing it (${writer})`);
};
const tdpBySettings = tdpUsesSettings();
if (tdpBySettings && ARGS.tdp_watts != null) await settingsTdp(ARGS.tdp_watts > 0, ARGS.tdp_watts > 0 ? ARGS.tdp_watts : null);
else if (tdpBySettings && ARGS.tdp_enabled != null) await settingsTdp(!!ARGS.tdp_enabled, null);
if (!tdpBySettings && ARGS.tdp_enabled != null && ARGS.tdp_watts == null && has("SetTDPLimitEnabled")) {
  const on = !!ARGS.tdp_enabled;
  await apply("tdp_enabled", [R("quick access setter", () => p.SetTDPLimitEnabled(on)),
                              R("settings update", () => sendUpdate({ is_tdp_limit_enabled: on }))],
    s => s.is_tdp_limit_enabled !== undefined && !!s.is_tdp_limit_enabled === on,
    s => s.is_tdp_limit_enabled === undefined ? "no TDP switch in this profile" : s.is_tdp_limit_enabled ? `the TDP limit on at ${s.tdp_limit} W` : "the TDP limit switch off");
}
if (!tdpBySettings && ARGS.tdp_watts != null) {
  const v = ARGS.tdp_watts;
  if (has("SetTDPLimitEnabled") && has("SetTDPLimit")) {
    // Newer SteamOS keeps TDP in the performance profile, like the FPS cap.
    if (v > 0) await apply("tdp", [
      R("quick access setter", () => { p.SetTDPLimit(false, v); p.SetTDPLimitEnabled(true); }),
      R("settings update", () => sendUpdate({ tdp_limit: v, is_tdp_limit_enabled: true })),
      R("quick access setter (other form)", () => { p.SetTDPLimit(true, v); p.SetTDPLimitEnabled(true); }),
    ], s => !!s.is_tdp_limit_enabled && Number(s.tdp_limit) === v, s => s.is_tdp_limit_enabled ? `a ${s.tdp_limit} W TDP limit` : `the TDP limit switch off (slider at ${s.tdp_limit ?? "?"} W)`);
    else await apply("tdp", [R("quick access setter", () => p.SetTDPLimitEnabled(false)),
                             R("settings update", () => sendUpdate({ is_tdp_limit_enabled: false }))], s => !s.is_tdp_limit_enabled, s => `a ${s.tdp_limit} W TDP limit`);
  } else {
    if (v > 0) { await setSetting("steamos_tdp_limit_enabled", true); await setSetting("steamos_tdp_limit", v); }
    else await setSetting("steamos_tdp_limit_enabled", false);
    await sleep(500);
    const st = steamSettings();
    const ok = v > 0 ? st.steamos_tdp_limit_enabled && Number(st.steamos_tdp_limit) === v : !st.steamos_tdp_limit_enabled;
    if (ok || st.steamos_tdp_limit_enabled === undefined) done.push("tdp"); else failed.push(`tdp: Steam still shows ${st.steamos_tdp_limit} W`);
  }
}
try { sub && sub.unregister && sub.unregister(); } catch {}
const s = steamSettings(), pa = perApp();
const stateMsg = (fresh() && fresh().msgState) || {};
if (failed.length) {
  throw new Error(`Steam didn't take the change (${failed.join("; ")}).` + (done.length ? ` These did change: ${done.join(", ")}.` : "")
    + " Set it in the Quick Access menu's Performance tab, and check whether the game uses its own profile there.");
}
return { applied: done, verified: true, now: { fps_limit: pa.is_fps_limit_enabled ? pa.fps_limit : 0, refresh_hz: pa.display_refresh_manual_hz,
         tdp_watts: tdpNow(pa).watts, tdp_enabled: tdpNow(pa).enabled, per_game_profile: profileOn(pa) },
         routes, steam_store_note: soft.length ? soft.join("; ") : undefined, confirmed_by_steam: canConfirm, steam_updates_seen: notices,
         profile: { current_game_id: stateMsg.current_game_id ?? fresh()?.nCurrentGameID, active_profile_game_id: stateMsg.active_profile_game_id ?? fresh()?.nActiveProfileGameID },
         // Steam saves TDP (and the rest) per game: which profile this went into, by game name (Kevin, Jan 2).
         applies_to: (() => { const on = profileOn(pa); const cur = String(stateMsg.current_game_id ?? fresh()?.nCurrentGameID ?? "");
           const app = runningApps().find(a => String(a.appid) === cur); const name = app ? app.display_name : (cur && cur !== "0" ? "game " + cur : "no game");
           return on ? `${name}'s own profile` : on === false ? `the general profile (used by ${name} and every game without its own profile)` : `unknown profile (${name})`; })(),
         vrr: !!pa.is_vrr_enabled, per_app: pa, limits: limits(), tdp: tdpNow(pa) };
""",
    },
}


# Tab names Steam uses for its shared UI context, as Decky Loader lists them (injector.py). Newer
# Steam builds can show more than one; the one that runs the Game Mode UI loads from steamloopback.
SHARED_CTX_NAMES = ("SharedJSContext", "Steam Shared Context presented by Valve\u2122", "Steam", "SP")


def candidate_tabs(tabs):
    """Steam's shared UI tabs, best first: Game Mode's own UI page (steamloopback), then the rest."""
    named = [t for t in tabs if t.get("title") in SHARED_CTX_NAMES and t.get("webSocketDebuggerUrl")]
    ui = [t for t in named if "steamloopback.host/routes/" in t.get("url", "") or "steamloopback.host/index.html" in t.get("url", "")]
    seen, out = set(), []
    for t in ui + [t for t in named if t.get("title") == "SharedJSContext"] + named:
        if t["webSocketDebuggerUrl"] not in seen:
            seen.add(t["webSocketDebuggerUrl"])
            out.append(t)
    return out


def pick_tab(tabs):
    c = candidate_tabs(tabs)
    return c[0]["webSocketDebuggerUrl"] if c else None


# The Quick Access menu, and Decky with it, runs in one of Steam's JS contexts. Newer Steam builds can
# have several with the same name, each with its own copy of the performance store: writing to the
# wrong copy changes nothing on screen while reading it back looks fine (v1.0.9 on the Legion Go S).
# So tools run in the context where Decky itself is loaded.
PROBE = "!!(window.DeckyPluginLoader || window.DFL) && typeof SteamClient !== 'undefined'"
_ui_tab = None


def friendly_error(text):
    """Steam's raw JS errors ("Cannot read properties of undefined (reading 'push')") mean nothing to
    the user; say that this Steam version lacks what the tool needs, and keep the detail."""
    text = str(text or "").strip()
    if re.search(r"Cannot read propert|is not a function|is undefined|is not defined|undefined is not", text):
        first = text.splitlines()[0]
        return (f"This Steam version doesn't have what this tool expects ({first}). "
                "The Quick Access menu can still change it by hand.")
    return text


async def _evaluate(s, url, expr):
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


async def _tabs(s):
    try:
        return await (await s.get(CDP_LIST)).json()
    except aiohttp.ClientError as e:
        raise RuntimeError(f"Steam's debugger at :8080 is not reachable ({e}). Is Steam running?")


async def ui_tab(s, tabs):
    """The tab where Decky (and the Quick Access menu) runs; cached until Steam restarts."""
    global _ui_tab
    cands = candidate_tabs(tabs)
    urls = [t["webSocketDebuggerUrl"] for t in cands]
    if _ui_tab in urls:
        return _ui_tab
    for url in urls:
        try:
            if await asyncio.wait_for(_evaluate(s, url, PROBE), 5):
                _ui_tab = url
                return url
        except Exception:
            continue
    return urls[0] if urls else None


def _expression(body, args):
    return (
        "(async () => {" + PRELUDE + "\nconst ARGS = " + json.dumps(args) + ";\n"
        + "const __v = await (async () => {\n" + body + "\n})();\n"
        + "return JSON.stringify(__v === undefined ? null : __v, (k, x) => typeof x === 'bigint' ? String(x) : x);\n})()"
    )



async def cdp_eval(body, args):
    global _ui_tab
    timeout = aiohttp.ClientTimeout(total=45)
    async with aiohttp.ClientSession(timeout=timeout) as s:
        url = await ui_tab(s, await _tabs(s))
        if not url:
            raise RuntimeError("Steam's SharedJSContext was not found")
        try:
            return await _evaluate(s, url, _expression(body, args))
        except aiohttp.ClientError:
            _ui_tab = None
            raise


# --- Teach the FPS slider (v1.0.16) ---------------------------------------------------------------
# v1.0.15 only wrapped SteamClient.System.Perf.UpdateSettings in Decky's context, and on the Legion
# Go S the slider changed the real cap while that saw nothing. So watch every Steam page (the Quick
# Access menu has its own), every Perf call and store setter there, and the store's state, for the
# whole window, and learn from whatever changed.
TEACH_START_JS = r"""(() => {
const w = window;
try { if (w.__cdTeach) w.__cdTeach.stop(); } catch {}
const T = { msgs: [], calls: [], states: [], changes: {}, undo: [], notices: 0 };
const prim = a => Array.from(a).map(x => (x == null || ["string", "number", "boolean"].includes(typeof x)) ? x
  : (typeof x === "object" && x.constructor ? "[" + x.constructor.name + "]" : typeof x));
const wrap = (obj, name, rec) => {
  let f; try { f = obj[name]; } catch { return; }
  if (typeof f !== "function" || f.__cdw) return;
  const g = function (...a) { try { rec(name, a); } catch {} return f.apply(this, a); };
  g.__cdw = 1;
  const put = v => { try { obj[name] = v; } catch {} try { if (obj[name] !== v) Object.defineProperty(obj, name, { value: v, configurable: true, writable: true }); } catch {} };
  put(g);
  if (obj[name] === g) T.undo.push(() => put(f));
};
let perf = null; try { perf = w.SteamClient && SteamClient.System && SteamClient.System.Perf; } catch {}
if (perf) for (const k of Object.keys(perf)) {
  if (k === "RegisterForStateChanges" || /^Get/.test(k)) continue;
  wrap(perf, k, (n, a) => {
    if (n === "UpdateSettings" && typeof a[0] === "string") T.msgs.push(a[0]);
    else T.calls.push({ on: "SteamClient.System.Perf", method: n, args: prim(a), t: Date.now() });
  });
}
// v1.0.18: the Legion's slider changed the game's FPS with no Perf call and no store change, so
// watch every SteamClient namespace too (setters only: Get/Register/Is calls are skipped).
try {
  if (w.SteamClient) for (const ns of Object.keys(SteamClient)) {
    const o = SteamClient[ns];
    if (!o || typeof o !== "object" || ns === "System") continue;
    for (const k of Object.keys(o)) {
      if (/^(Get|Register|Unregister|Is|Has|Browser|Log)/.test(k)) continue;
      wrap(o, k, (n, a) => { if (T.calls.length < 400) T.calls.push({ on: "SteamClient." + ns, method: n, args: prim(a), t: Date.now() }); });
    }
  }
  const sys = w.SteamClient && SteamClient.System;
  if (sys) for (const k of Object.keys(sys)) {
    const o = sys[k];
    if (k === "Perf" || !o || typeof o !== "object") continue;
    for (const m of Object.keys(o)) {
      if (/^(Get|Register|Unregister|Is|Has)/.test(m)) continue;
      wrap(o, m, (n, a) => { if (T.calls.length < 400) T.calls.push({ on: "SteamClient.System." + k, method: n, args: prim(a), t: Date.now() }); });
    }
  }
} catch {}
// What the Quick Access sliders show, read from the page itself.
const sliders = () => {
  const out = [];
  try {
    for (const el of document.querySelectorAll('[role="slider"], input[type="range"]')) {
      const row = el.closest('[class*="Field"], [class*="field"], [class*="Row"], div') || el.parentElement;
      const label = (el.getAttribute("aria-label") || (row && row.textContent) || "").replace(/\s+/g, " ").trim().slice(0, 60);
      const val = el.getAttribute("aria-valuenow") ?? el.value ?? null;
      out.push({ label, value: val == null ? null : Number(val) });
      if (out.length >= 20) break;
    }
  } catch {}
  return out;
};
T.sliders_before = sliders();
T.sliders = sliders;
const store = w.SystemPerfStore || null;
if (store) {
  const names = new Set();
  for (let o = store; o && o !== Object.prototype; o = Object.getPrototypeOf(o)) Object.getOwnPropertyNames(o).forEach(n => names.add(n));
  for (const n of names) if (/^Set/.test(n)) wrap(store, n, (m, a) => T.calls.push({ on: "SystemPerfStore", method: m, args: prim(a), t: Date.now() }));
}
const flat = (o, pre, out, d) => {
  if (o == null || d > 4) return;
  if (typeof o === "number" || typeof o === "boolean") { out[pre] = o; return; }
  if (typeof o !== "object") return;
  for (const [k, v] of Object.entries(o)) flat(v, pre + "." + k, out, d + 1);
};
const snap = () => {
  const out = {};
  if (!store) return out;
  for (const k of ["msgSettingsPerApp", "msgSettingsGlobal", "msgState", "msgLimits", "msgSettings", "m_msgState", "m_msgSettings"]) {
    let v; try { v = store[k]; } catch { continue; }
    if (!v) continue;
    let o; try { o = typeof v.toObject === "function" ? v.toObject() : JSON.parse(JSON.stringify(v)); } catch { continue; }
    flat(o, k, out, 0);
  }
  return out;
};
T.before = snap();
let sub = null;
const b64of = b => {
  if (typeof b === "string") return b;
  try {
    const u = b instanceof Uint8Array ? b : (b instanceof ArrayBuffer ? new Uint8Array(b) : (b && b.buffer ? new Uint8Array(b.buffer) : null));
    if (!u) return null;
    let str = ""; for (let i = 0; i < u.length; i++) str += String.fromCharCode(u[i]);
    return btoa(str);
  } catch { return null; }
};
try { if (perf && perf.RegisterForStateChanges) sub = perf.RegisterForStateChanges(b => { T.notices++; const x = b64of(b); if (x && T.states.length < 20) T.states.push(x); }); } catch {}
T.timer = setInterval(() => { try { const s = snap(); for (const [k, v] of Object.entries(s)) if (T.before[k] !== v) T.changes[k] = v; } catch {} }, 250);
T.stop = () => {
  clearInterval(T.timer);
  T.undo.forEach(u => { try { u(); } catch {} });
  try { sub && sub.unregister && sub.unregister(); } catch {}
  try { delete w.__cdTeach; } catch {}
  return { msgs: T.msgs.slice(-20), calls: T.calls.slice(-60), changes: T.changes,
    sliders_before: T.sliders_before, sliders_after: T.sliders(),
    was: Object.fromEntries(Object.keys(T.changes).map(k => [k, T.before[k]])),
    states: T.states, notices: T.notices, store: !!store, perf: !!perf, hooked: T.undo.length };
};
w.__cdTeach = T;
return { store: !!store, perf: !!perf, hooked: T.undo.length, sliders: T.sliders_before.length };
})()"""

TEACH_STOP_JS = "(() => window.__cdTeach ? window.__cdTeach.stop() : null)()"


async def teach_slider(seconds=30):
    """Watch every Steam page while the user moves the Quick Access frame-limit slider."""
    timeout = aiohttp.ClientTimeout(total=seconds + 60)
    async with aiohttp.ClientSession(timeout=timeout) as s:
        tabs = [t for t in await _tabs(s) if t.get("webSocketDebuggerUrl")]
        watched = []
        for t in tabs:
            try:
                r = await asyncio.wait_for(_evaluate(s, t["webSocketDebuggerUrl"], TEACH_START_JS), 5)
                if r and (r.get("perf") or r.get("store") or r.get("sliders")):
                    watched.append(t)
            except Exception:
                continue
        gs = []
        t0 = time.time()
        while time.time() - t0 < seconds:
            try:
                g = deck_tools.gamescope_fps_limit()
            except Exception:
                g = None
            if not gs or gs[-1] != g:
                gs.append(g)
            await asyncio.sleep(0.5)
        pages = []
        for t in watched:
            try:
                r = await asyncio.wait_for(_evaluate(s, t["webSocketDebuggerUrl"], TEACH_STOP_JS), 5)
            except Exception:
                r = None
            if r:
                r["page"] = t.get("title") or ""
                pages.append(r)
        return {"pages": pages, "tabs": len(tabs), "gamescope": gs}


# Replay what was learned, in the page where the slider's change was seen.
SLIDER_REPLAY_JS = r"""
const P = ARGS.plan, did = [];
let seen = 0, sub = null;
try { sub = SteamClient.System.Perf.RegisterForStateChanges(() => { seen++; }); } catch {}
const objOf = on => {
  if (on === "SystemPerfStore") return window.SystemPerfStore;
  if (on && on.startsWith("SteamClient.")) return on.split(".").slice(1).reduce((o, k) => o && o[k], SteamClient);
  return SteamClient.System && SteamClient.System.Perf;
};
const readField = path => {
  if (!path) return undefined;
  const [top, ...rest] = path.split(".");
  let o = window.SystemPerfStore && window.SystemPerfStore[top];
  try { o = o && typeof o.toObject === "function" ? o.toObject() : o; } catch {}
  for (const k of rest) o = o == null ? o : o[k];
  return o;
};
if (P.setting_b64 && SteamClient.Settings && typeof SteamClient.Settings.SetSetting === "function") {
  // The Quick Access slider's own save on the Legion Go S (learned by Teach the FPS slider).
  await SteamClient.Settings.SetSetting(P.setting_b64);
  did.push("SteamClient.Settings.SetSetting");
}
for (const c of did.length ? [] : [P.call, P.enable]) {
  if (!c) continue;
  const o = objOf(c.on);
  if (o && typeof o[c.method] === "function") { await o[c.method](...c.args); did.push(c.on + "." + c.method); }
}
if (!did.length && P.b64) { SteamClient.System.Perf.UpdateSettings(P.b64); did.push("settings update"); }
if (!did.length && P.field && P.field.startsWith("msgSettingsPerApp.")) {
  const p = window.SystemPerfStore, k = P.field.split(".")[1];
  const req = p.CreateSettingsUpdateRequest();
  const pa = req.settings_delta().per_app();
  pa["set_" + k](ARGS.fps);
  SteamClient.System.Perf.UpdateSettings(req.serializeBase64 ? req.serializeBase64() : btoa(String.fromCharCode(...req.serializeBinary())));
  did.push("settings field " + k);
}
for (let t = 0; t < 2000 && !seen; t += 100) await sleep(100);
try { sub && sub.unregister && sub.unregister(); } catch {}
const field = readField(P.field);
return { did, answered: seen > 0, field: P.field || null, field_value: field === undefined ? null : field };
"""


async def cdp_eval_page(title, body, args):
    """Like cdp_eval, but in the Steam page with this title when there is one."""
    if title:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=45)) as s:
            for t in await _tabs(s):
                if t.get("title") == title and t.get("webSocketDebuggerUrl"):
                    try:
                        return await _evaluate(s, t["webSocketDebuggerUrl"], _expression(body, args))
                    except Exception:
                        break
    return await cdp_eval(body, args)



PERF_CHECK_JS = r"""
const clone = (x, depth = 0) => {
  if (x == null || depth > 3) return x ?? null;
  try { if (typeof x.toObject === "function") return x.toObject(); } catch {}
  if (typeof x !== "object") return typeof x === "function" ? undefined : x;
  if (Array.isArray(x)) return x.slice(0, 40).map(v => clone(v, depth + 1));
  const o = {};
  for (const k of Object.keys(x).slice(0, 80)) { try { const v = x[k]; if (typeof v !== "function") o[k] = clone(v, depth + 1); } catch {} }
  return o;
};
const out = { title: typeof document !== "undefined" ? document.title : null, href: typeof location !== "undefined" ? String(location.href).slice(0, 120) : null, decky: !!window.DeckyPluginLoader, dfl: !!window.DFL,
  webpack: !!window.webpackChunksteamui, global_store: !!window.SystemPerfStore,
  perf_api: Object.keys((SteamClient.System && SteamClient.System.Perf) || {}),
  running: runningApps().map(a => ({ appid: a.appid, name: a.display_name })) };
let p = null;
try { p = perfStore(); out.store_via = window.SystemPerfStore ? "window.SystemPerfStore" : (p ? "module lookup" : "not found"); } catch (e) { out.store_error = String(e); }
if (p) {
  const names = new Set(Object.keys(p));
  for (let o = Object.getPrototypeOf(p); o && o !== Object.prototype; o = Object.getPrototypeOf(o)) Object.getOwnPropertyNames(o).forEach(n => names.add(n));
  const methods = [], fields = {};
  for (const n of [...names].sort()) {
    let v; try { v = p[n]; } catch { continue; }
    if (typeof v === "function") { if (n !== "constructor") methods.push(n + "(" + v.length + ")"); }
    else if (!n.startsWith("msg")) fields[n] = clone(v, 2);
  }
  out.store = { methods, fields, per_app: clone(p.msgSettingsPerApp), global: clone(p.msgSettingsGlobal),
                limits: clone(p.msgLimits), state: clone(p.msgState) };
  try { const src = String(p.SetFPSLimit || ""); out.store.set_fps_limit_source = src.slice(0, 400); } catch {}
  // Where the Quick Access slider's number might live: every key about FPS or frame rate, anywhere
  // in the store (3 levels down) and in Steam's settings.
  const hits = [];
  const seen = new Set();
  const walk = (o, path, d) => {
    if (!o || typeof o !== "object" || d > 4 || seen.has(o) || hits.length > 80) return;
    seen.add(o);
    let keys = []; try { keys = Object.keys(o); } catch { return; }
    for (const k of keys.slice(0, 200)) {
      let v; try { v = o[k]; } catch { continue; }
      if (/fps|frame|refresh_cycle|target/i.test(k) && (v == null || typeof v !== "object")) hits.push(path + "." + k + " = " + String(v));
      if (v && typeof v === "object") walk(v, path + "." + k, d + 1);
    }
  };
  try { walk(p, "store", 0); } catch {}
  try { walk(window.settingsStore, "settingsStore", 0); } catch {}
  out.fps_keys = hits;
}
try { const st = steamSettings(); out.settings = { steamos_tdp_limit_enabled: st.steamos_tdp_limit_enabled, steamos_tdp_limit: st.steamos_tdp_limit }; } catch {}
return out;
"""
PERF_CHECK_FILE = os.path.expanduser("~/.local/share/claude-deck/perf-check.json")


async def perf_check():
    """Read-only: what every Steam UI context shows about performance settings. Saved to a file."""
    timeout = aiohttp.ClientTimeout(total=60)
    report = {"time": time.strftime("%Y-%m-%d %H:%M:%S"), "device": deck_tools.device_name(), "contexts": []}
    async with aiohttp.ClientSession(timeout=timeout) as s:
        tabs = await _tabs(s)
        chosen = await ui_tab(s, tabs)
        report["all_tabs"] = [{"title": t.get("title"), "url": str(t.get("url", ""))[:100]} for t in tabs][:20]
        for t in candidate_tabs(tabs):
            entry = {"tab": t.get("title"), "used_by_claude": t["webSocketDebuggerUrl"] == chosen}
            try:
                entry.update(json.loads(await asyncio.wait_for(_evaluate(s, t["webSocketDebuggerUrl"],
                                                                         _expression(PERF_CHECK_JS, {})), 10) or "{}"))
            except Exception as e:
                entry["error"] = _clip_text(e)
            report["contexts"].append(entry)
    try:
        report["gamescope"] = {"fps_limit_property": deck_tools.gamescope_fps_limit(), "game_mode": deck_tools.game_mode()}
    except Exception as e:
        report["gamescope"] = {"error": _clip_text(e)}
    os.makedirs(os.path.dirname(PERF_CHECK_FILE), exist_ok=True)
    with open(PERF_CHECK_FILE, "w") as f:
        json.dump(report, f, indent=1, default=str)
    return report


def _clip_text(e, n=300):
    t = str(e)
    return t if len(t) <= n else t[:n] + "..."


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
    """Every performance change is logged (what was asked, the routes tried, what Steam and gamescope
    read back, the result) so Settings > Send report can show what happened (v1.0.16)."""
    if name != "set_performance":
        return _call_tool(name, args)
    t0 = time.time()
    text, is_error = _call_tool(name, args)
    try:
        try:
            result = json.loads(text)
        except (ValueError, TypeError):
            result = str(text)[:2000]
        deck_tools.log_perf_change({"time": time.strftime("%Y-%m-%d %H:%M:%S"), "asked": args,
                                    "ok": not is_error, "seconds": round(time.time() - t0, 1), "result": result})
    except Exception:
        pass
    return text, is_error


def _call_tool(name, args):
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
    if name == "perf_check":
        try:
            r = asyncio.run(perf_check())
            return json.dumps(r, default=str)[:MAX_OUTPUT], False
        except Exception as e:
            return f"Performance check failed: {_clip_text(e)}", True
    if name == "screenshot":
        try:
            return json.dumps({"path": asyncio.run(take_screenshot())}), False
        except Exception as e:
            return f"{type(e).__name__}: {e}", True
    if name == "set_performance" and (args.get("tdp_watts") is not None or args.get("tdp_enabled") is not None):
        try:
            dev = deck_tools.device()
            rng = deck_tools.tdp_range(dev)
            if rng:
                args = dict(args, _tdp_range=rng)
            if dev == "legion_go_s":
                args = dict(args, _tdp_by_settings=True)
            hw = deck_tools.hw_tdp()
            if hw and hw.get("watts") is not None:
                args = dict(args, _hw_tdp=hw["watts"])
        except Exception:
            pass
    if name in ("tdp_plugins", "get_performance", "set_performance"):
        try:
            appid = args.get("appid") or _running_appid()
            plugins = deck_tools.tdp_plugins(appid)
        except Exception:
            appid, plugins = None, []
        if name == "tdp_plugins":
            return json.dumps({"appid": appid, "plugins": plugins,
                               "in_charge": deck_tools.tdp_plugin_in_charge(appid)}), False
        if name == "set_performance" and (args.get("tdp_watts") is not None or args.get("tdp_enabled")):
            boss = deck_tools.tdp_plugin_in_charge(appid)
            if boss:
                return (f"Not changed: {boss['name']} controls the TDP for this game "
                        f"({boss.get('source', 'its own settings')}: {boss.get('tdp_watts', 'unknown')} W), so Steam's TDP "
                        f"setting would be overridden. Tell the user what {boss['name']} has set, and that they can change "
                        f"it in {boss['name']}'s panel in Quick Access. FPS cap and refresh rate can still be set here."), True
        if name == "get_performance":
            try:
                if deck_tools.device() == "legion_go_s":
                    args = dict(args, _tdp_by_settings=True)
                text = asyncio.run(cdp_eval(t["js"], args))
                data = json.loads(text or "null") or {}
                if plugins:
                    data["tdp_plugins"] = plugins
                try:
                    data["tdp_range"] = deck_tools.tdp_range(deck_tools.device())
                    hw = deck_tools.hw_tdp()
                    if hw:
                        data["hardware_tdp_watts"] = hw.get("watts")
                        tdp = data.get("tdp") or {}
                        if tdp.get("enabled") and tdp.get("watts") is not None and hw.get("watts") != tdp.get("watts"):
                            data["tdp_mismatch"] = (f"Steam shows {tdp['watts']} W but the handheld applies {hw.get('watts')} W "
                                                    "(SteamOS can keep the previous game's limit); set_performance with the "
                                                    "same tdp_watts re-applies it")
                        data["hardware_note"] = ("hardware_tdp_watts is the power limit the firmware applies right now; "
                                                 "Steam's TDP switch (tdp) is what Claude changes")
                except Exception:
                    pass
                try:
                    data["gamescope_fps_limit"] = deck_tools.gamescope_fps_limit()
                    data["note"] = ("gamescope_fps_limit is the frame limiter actually applied to the game (0 = none); "
                                    "per_app.fps_limit is Steam's setting and can differ")
                except Exception:
                    pass
                return json.dumps(data)[:MAX_OUTPUT], False
            except Exception as e:
                return f"{type(e).__name__}: {e}", True
        if False:
            try:
                text = asyncio.run(cdp_eval(t["js"], args))
                data = json.loads(text or "null") or {}
                data["tdp_plugins"] = plugins
                return json.dumps(data)[:MAX_OUTPUT], False
            except Exception as e:
                return f"{type(e).__name__}: {e}", True
    if name == "set_performance" and args.get("fps_limit") is not None:
        return set_fps_limit(t, args)
    if name == "sign_in":
        try:
            return json.dumps(asyncio.run(sign_in(args))), False
        except Exception as e:
            return f"{type(e).__name__}: {e}", True
    body = args.get("code", "") if name == "steam_js" else t["js"]
    try:
        text = asyncio.run(cdp_eval(body, args))
        if name == "set_performance" and (args.get("tdp_watts") is not None or args.get("tdp_enabled") is not None):
            text = _with_hardware_tdp(text, args)
        return (text or "null")[:MAX_OUTPUT], False
    except Exception as e:
        msg = f"{type(e).__name__}: {e}"
        if name == "set_performance" and (args.get("tdp_watts") is not None or args.get("tdp_enabled") is not None):
            try:
                hw = deck_tools.hw_tdp()
                if hw and hw.get("watts") is not None:
                    msg += f" The handheld's power limit right now (firmware): {hw['watts']} W."
            except Exception:
                pass
        return msg, True


def _with_hardware_tdp(text, args, wait=3.0, read=None):
    """After a TDP change, the power limit the firmware applies (ppt_pl1_spl), which followed Steam's
    switch within about 2 s on Kevin's Legion. Adds hardware_tdp_watts and whether it matches."""
    read = read or deck_tools.hw_tdp
    try:
        data = json.loads(text or "null") or {}
    except ValueError:
        return text
    if not isinstance(data, dict) or read() is None:
        return text
    tdp = (data.get("now") or {})
    want = tdp.get("tdp_watts")
    hw, t0 = None, time.time()
    while time.time() - t0 <= wait:
        hw = (read() or {}).get("watts")
        if want is None or hw == want:
            break
        time.sleep(0.25)
    data["hardware_tdp_watts"] = hw
    if want is not None:
        data["hardware_matches"] = hw == want
        if hw != want:
            data["hardware_note"] = f"Steam shows {want} W but the firmware still applies {hw} W after {wait:.0f} s"
    else:
        data["hardware_note"] = "the TDP limit switch is off, so the firmware uses the handheld's full limit"
    return json.dumps(data)


FPS_SETTINGS_JS = r"""
if (!fpsUsesSettings()) return { mode: "old" };
const v = Number(ARGS.fps_limit);
const want = () => { const f = fpsNow(); return v > 0 ? f.enabled && f.cap === v : !f.enabled; };
const before = fpsNow();
if (want()) return { mode: "settings", verified: true, already_set: true, fps_limit: v, now: before, tdp_note: tdpHoldsFps() };
if (v > 0) {
  if (Number(steamSettings().gamescope_app_target_framerate) !== v) await setSetting("gamescope_app_target_framerate", v);
  if (steamSettings().gamescope_disable_framelimit !== false) await setSetting("gamescope_disable_framelimit", false);
} else {
  await setSetting("gamescope_disable_framelimit", true);
}
for (let t = 0; t <= (ARGS._wait_ms || 3000) && !want(); t += 100) await sleep(100);
const now = fpsNow();
if (!want()) throw new Error(`The FPS cap didn't take: Steam's frame limit still shows ${now.enabled ? now.cap + " FPS" : "no cap"}. Set it in Quick Access > Performance.`);
return { mode: "settings", verified: true, fps_limit: v, before, now, route: "Steam's frame limit settings (as Quick Access sets them)", tdp_note: tdpHoldsFps() };
"""


def _fps_by_settings(t, args):
    """On Steam builds where Quick Access's FPS slider is gamescope_app_target_framerate (the Legion Go S),
    set the cap there only, without the performance store. Returns the tool result, or None for the
    older routes."""
    try:
        text = asyncio.run(cdp_eval(FPS_SETTINGS_JS, args))
    except Exception as e:
        return f"{type(e).__name__}: {e}", True
    r = json.loads(text or "null") or {}
    if r.get("mode") != "settings":
        return None
    rest = {k: v for k, v in args.items() if k != "fps_limit" and not k.startswith("_")}
    if rest:  # other changes in the same call (TDP, refresh, profile) go the usual way
        try:
            more = asyncio.run(cdp_eval(t["js"], dict(args, fps_limit=None)))
            r["other_changes"] = json.loads(more or "null")
        except Exception as e:
            return f"The FPS cap is set ({r.get('fps_limit')}), but the other changes failed: {type(e).__name__}: {e}", True
    return json.dumps(r, default=str)[:MAX_OUTPUT], False


def set_fps_limit(t, args):
    """The FPS cap that gamescope (Game Mode's compositor) enforces on the game is its own frame
    limiter, set through the GAMESCOPE_FPS_LIMIT root property (gamescope's steamcompmgr.cpp). On
    the Legion Go S (v1.0.12) Steam's settings store read 60 while the game stayed capped at 57, so the
    store can't be trusted to tell. So: update Steam's settings as the Quick Access menu does (best
    effort), then set gamescope's limiter and read it back; gamescope's value decides success."""
    v = int(args["fps_limit"])
    done = _fps_by_settings(t, args)
    if done is not None:
        return done
    store, store_error = None, None
    try:
        store = json.loads(asyncio.run(cdp_eval(t["js"], dict(args, _fps_soft=True))) or "null")
    except Exception as e:
        store_error = str(e)
        if re.search(r"isn't a cap Steam offers|too low|only available in Game Mode", store_error):
            return store_error, True
    before = deck_tools.gamescope_fps_limit()
    note = ("Sent to gamescope the way Steam's slider sends it, so the game should follow this cap now. Steam can "
            "put its own slider value back when it re-applies its settings (for example when the Quick Access menu "
            "opens). Once the slider is taught (Settings > Teach the FPS slider), the slider is updated too.")
    # Route 1 for gamescope: the same override Steam sends (gamescopectl debug_set_fps_limit).
    via_ctl = False
    try:
        via_ctl = deck_tools.gamescopectl_set_fps(v)
    except Exception:
        via_ctl = False
    # Route 2: gamescope's GAMESCOPE_FPS_LIMIT root property, which can also be read back.
    gs_error = None
    try:
        deck_tools.set_gamescope_fps_limit(v)
        after = deck_tools.gamescope_fps_limit()
    except Exception as e:
        after, gs_error = deck_tools.gamescope_fps_limit() if via_ctl else None, str(e)
    if after is None and not via_ctl:
        # No gamescope limiter to reach (not in Game Mode, or no xprop/gamescopectl): Steam's settings decide.
        if store_error:
            return store_error, True
        return json.dumps(dict(store or {}, gamescope="not reachable" + (f" ({gs_error})" if gs_error else ""), note=note))[:MAX_OUTPUT], False
    if not via_ctl and after != v:
        return (f"The FPS cap didn't take: the game's frame limiter (gamescope) still shows "
                f"{after or 'no'} FPS cap, and Steam's settings {('said: ' + store_error) if store_error else 'were updated'}. "
                "Set it in the Quick Access menu's Performance tab."), True
    # The Quick Access slider: send the learned slider update with the new number, so the slider
    # shows (and keeps) what Claude set instead of sending its old number back.
    learned = os.path.exists(deck_tools.FPS_SLIDER_FILE)
    slider = ("the saved slider setting no longer fits this Steam version: teach the FPS slider again in Settings"
              if learned else "not learned yet: Settings > Teach the FPS slider")
    plan = deck_tools.fps_slider_plan(v) if v > 0 else None
    if plan:
        try:
            r = json.loads(asyncio.run(cdp_eval_page(plan.get("page"), SLIDER_REPLAY_JS, {"plan": plan, "fps": v})) or "null") or {}
            if r.get("field") and r.get("field_value") is not None:
                ok = float(r["field_value"]) == v
            else:
                ok = bool(r.get("answered")) or any("." in d for d in r.get("did", []))
            slider = ("updated" if ok and r.get("did") else
                      "Steam didn't take the saved slider setting (a Steam update may have changed it): "
                      "teach the FPS slider again in Settings")
        except Exception as e:
            slider = f"couldn't update: {e}"
    elif v == 0:
        slider = "left as is (cap turned off)"
    out = {"fps_limit": v, "verified": after == v, "gamescope_fps_limit": after, "gamescope_before": before,
           "quick_access_slider": slider,
           "routes": [r for r, ok in (("gamescope override (as Steam sends it)", via_ctl), ("gamescope property", after == v)) if ok],
           "already_set": before == v, "note": note,
           "steam_settings": store if store is not None else {"error": store_error}}
    return json.dumps(out, default=str)[:MAX_OUTPUT], False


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
    if len(sys.argv) > 1 and sys.argv[1] == "--perf-check":
        print(json.dumps(asyncio.run(perf_check()), default=str)[:200])
    elif len(sys.argv) > 2 and sys.argv[1] == "--teach-slider":
        print(json.dumps(asyncio.run(teach_slider(int(sys.argv[2]))), default=str))
    else:
        main()
