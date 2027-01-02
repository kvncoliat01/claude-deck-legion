"""Tests for the Legion Go S controller reader, mic choice and update check (no hardware needed).

Run: python3 -m unittest discover -s tests
"""
import asyncio
import importlib
import shutil
import io
import json
import os
import sys
import tempfile
import time
import types
import unittest
import zipfile
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import deck_tools as dt  # noqa: E402


def gos_report(b0=0, b1=0, b2=0, size=32):
    r = bytearray(size)
    r[0], r[1], r[2] = b0, b1, b2
    return bytes(r)


class GoSDecode(unittest.TestCase):
    def test_paddles_are_l4_r4(self):
        self.assertEqual(dt._go_s_decode(gos_report(b2=0x01)), (0, 0x200))  # Y1
        self.assertEqual(dt._go_s_decode(gos_report(b2=0x02)), (0, 0x400))  # Y2
        lo, hi = dt._go_s_decode(gos_report(b2=0x03))
        self.assertEqual(dt.chord_masks("l4r4"), (lo, hi))

    def test_every_button(self):
        for byte, mask, word, bit, name in dt.GO_S_MAP:
            b = [0, 0, 0]
            b[byte] = mask
            lo, hi = dt._go_s_decode(gos_report(*b))
            self.assertEqual((hi if word else lo), bit, name)
            self.assertEqual((lo if word else hi), 0, name)
            self.assertEqual(dt.chord_label(f"m:{lo:x}:{hi:x}", "legion_go_s"), name)

    def test_short_report_ignored(self):
        self.assertIsNone(dt._go_s_decode(b"\x00" * 10))

    def test_labels(self):
        self.assertEqual(dt.chord_label("l4r4", "legion_go_s"), "Y1 + Y2")
        self.assertEqual(dt.chord_label("l4view", "legion_go_s"), "Y1 + View")
        self.assertEqual(dt.chord_label("l4r4", "steam_deck"), "L4 + R4")

    def test_defaults_and_reach(self):
        ask, dictate = dt.default_chords("legion_go_s")
        self.assertTrue(dt.reachable(ask, "legion_go_s") and dt.reachable(dictate, "legion_go_s"))
        self.assertNotEqual(dt.chord_masks(ask), dt.chord_masks(dictate))
        self.assertFalse(dt.reachable("l5r5", "legion_go_s"))
        self.assertTrue(dt.reachable("l5r5", "steam_deck"))
        for pid, label in dt.PRESET_MENUS["legion_go_s"]:
            self.assertTrue(pid == "off" or dt.reachable(pid, "legion_go_s"), pid)

    def test_deck_unchanged(self):
        r = bytearray(64)
        r[0], r[2] = 0x01, 0x09
        r[12:16] = (0x600).to_bytes(4, "little")
        self.assertEqual(dt._deck_decode(bytes(r)), (0, 0x600))
        self.assertIsNone(dt._deck_decode(gos_report()))


class FindPad(unittest.TestCase):
    def fake_sysfs(self, uevents):
        tmp = tempfile.mkdtemp()
        for name, text in uevents.items():
            os.makedirs(os.path.join(tmp, name, "device"))
            with open(os.path.join(tmp, name, "device/uevent"), "w") as f:
                f.write(text)
        real_glob = dt.glob.glob
        return mock.patch.object(dt.glob, "glob", lambda pat: real_glob(os.path.join(tmp, "hidraw*"))
                                 if pat.startswith("/sys/class/hidraw") else real_glob(pat))

    def test_go_s_interface_6(self):
        ue = {
            "hidraw2": "HID_ID=0003:00001A86:0000E310\nHID_PHYS=usb-0000:c4:00.3-1/input2\n",
            "hidraw6": "HID_ID=0003:00001A86:0000E310\nHID_PHYS=usb-0000:c4:00.3-1/input6\n",
        }
        with self.fake_sysfs(ue):
            p = dt.find_pad()
        self.assertEqual((p.kind, p.path), ("legion_go_s", "/dev/hidraw6"))

    def test_dinput_mode(self):
        with self.fake_sysfs({"hidraw3": "HID_ID=0003:00001A86:0000E311\nHID_PHYS=usb-x/input6\n"}):
            self.assertEqual(dt.find_pad().kind, "legion_go_s")

    def test_deck(self):
        with self.fake_sysfs({"hidraw1": "HID_ID=0003:000028DE:00001205\nHID_PHYS=usb-x/input2\n"}):
            self.assertEqual(dt.find_pad().kind, "steam_deck")

    def test_inputplumber_virtual_deck_wins(self):
        tmp = tempfile.mkdtemp()
        os.makedirs(os.path.join(tmp, "hidraw6", "device"))
        with open(os.path.join(tmp, "hidraw6", "device/uevent"), "w") as f:
            f.write("HID_ID=0003:00001A86:0000E310\nHID_PHYS=usb-x/input6\n")
        target = os.path.join(tmp, "devices/virtual/misc/uhid/0003:28DE:12FF.0009")
        os.makedirs(target)
        with open(os.path.join(target, "uevent"), "w") as f:
            f.write("HID_ID=0003:000028DE:000012FF\nHID_PHYS=\n")
        os.makedirs(os.path.join(tmp, "hidraw9"))
        os.symlink(target, os.path.join(tmp, "hidraw9", "device"))
        pads = dt.find_pads(tmp)
        self.assertEqual([(p.kind, p.path) for p in pads],
                         [("virtual_deck", "/dev/hidraw9"), ("legion_go_s", "/dev/hidraw6")])

    def test_none(self):
        with self.fake_sysfs({"hidraw0": "HID_ID=0003:0000046D:0000C52B\nHID_PHYS=usb-x/input0\n"}):
            self.assertIsNone(dt.find_pad())


class TdpPlugins(unittest.TestCase):
    def home(self, sdt=None, pt=None, disabled=()):
        h = tempfile.mkdtemp()
        def put(path, data):
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w") as f:
                json.dump(data, f)
        put(os.path.join(h, "homebrew/plugins/claude-deck/plugin.json"), {"name": "Claude"})
        put(os.path.join(h, "homebrew/settings/loader.json"), {"disabled_plugins": list(disabled)})
        if sdt is not None:
            put(os.path.join(h, "homebrew/plugins/SimpleDeckyTDP/plugin.json"), {"name": "SimpleDeckyTDP", "publish": {"tags": ["tdp"]}})
            put(os.path.join(h, "homebrew/settings/SimpleDeckyTDP/settings.json"), sdt)
        if pt is not None:
            put(os.path.join(h, "homebrew/plugins/PowerTools/plugin.json"), {"name": "PowerTools"})
            for name, data in pt.items():
                put(os.path.join(h, ".config/powertools", name), data)
        return h

    def test_none_installed(self):
        h = self.home()
        self.assertEqual(dt.tdp_plugins(123, h), [])
        self.assertIsNone(dt.tdp_plugin_in_charge(123, h))

    def test_simpledeckytdp_per_game(self):
        h = self.home(sdt={"enableTdpProfiles": True, "tdpProfiles": {"default": {"tdp": 15}, "123": {"tdp": 9}}})
        e = dt.tdp_plugin_in_charge(123, h)
        self.assertEqual((e["name"], e["tdp_watts"], e["per_game"]), ("SimpleDeckyTDP", 9, True))
        self.assertEqual(dt.tdp_plugin_in_charge(456, h)["tdp_watts"], 15)  # no profile: default

    def test_simpledeckytdp_profiles_off(self):
        h = self.home(sdt={"enableTdpProfiles": False, "tdpProfiles": {"default": {"tdp": 12}, "123": {"tdp": 9}}})
        self.assertEqual(dt.tdp_plugin_in_charge(123, h)["tdp_watts"], 12)

    def test_powertools(self):
        h = self.home(pt={"123.json": {"persistent": True, "gpu": {"slow_ppt": 8000000, "fast_ppt": 10000000}},
                          "default_settings.json": {"gpu": {"slow_ppt": 15000, "fast_ppt": None}}})
        e = dt.tdp_plugin_in_charge(123, h)
        self.assertEqual((e["tdp_watts"], e["fast_tdp_watts"], e["source"]), (8.0, 10.0, "per-game file"))
        self.assertEqual(dt.tdp_plugin_in_charge(9, h)["tdp_watts"], 15.0)

    def test_disabled_plugin_not_in_charge(self):
        h = self.home(sdt={"tdpProfiles": {"default": {"tdp": 15}}}, disabled=["SimpleDeckyTDP"])
        self.assertEqual(len(dt.tdp_plugins(1, h)), 1)
        self.assertIsNone(dt.tdp_plugin_in_charge(1, h))


class PerformanceAsksFirst(unittest.TestCase):
    def setUp(self):
        fake = types.ModuleType("decky")
        fake.DECKY_PLUGIN_DIR, fake.DECKY_USER_HOME, fake.DECKY_PLUGIN_SETTINGS_DIR = ROOT, tempfile.mkdtemp(), tempfile.mkdtemp()
        fake.logger = mock.Mock()
        sys.modules["decky"] = fake
        sys.modules.pop("main", None)
        import main
        self.main = main

    def test_policy(self):
        pol = self.main.deck_policy
        for mode in ("default", "acceptEdits", "plan", "auto"):
            r = pol({"tool_name": "mcp__steam__set_performance", "tool_input": {"tdp_watts": 10}, "permission_mode": mode})
            self.assertEqual(r["hookSpecificOutput"]["permissionDecision"], "ask", mode)
        self.assertEqual(pol({"tool_name": "mcp__steam__set_performance", "tool_input": {}, "permission_mode": "bypassPermissions"}), {})
        self.assertNotIn("mcp__steam__set_performance", self.main.SAFE_TOOLS)
        self.assertIn("mcp__steam__tdp_plugins", self.main.SAFE_TOOLS)

    def test_mcp_blocks_tdp_when_plugin_in_charge(self):
        sys.modules.setdefault("aiohttp", types.ModuleType("aiohttp"))
        import importlib.util
        spec = importlib.util.spec_from_file_location("steam_mcp_t", os.path.join(ROOT, "steam_mcp.py"))
        sm = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(sm)
        boss = {"name": "SimpleDeckyTDP", "tdp_watts": 9, "source": "per-game profile", "enabled": True}
        with mock.patch.object(sm, "_running_appid", lambda: 123), \
                mock.patch.object(sm.deck_tools, "tdp_plugins", lambda appid: [boss]), \
                mock.patch.object(sm.deck_tools, "tdp_plugin_in_charge", lambda appid: boss), \
                mock.patch.object(sm, "cdp_eval", mock.AsyncMock(return_value="{}")) as cdp:
            text, err = sm.call_tool("set_performance", {"tdp_watts": 15})
            self.assertTrue(err)
            self.assertIn("SimpleDeckyTDP controls the TDP", text)
            cdp.assert_not_called()
            text, err = sm.call_tool("set_performance", {"fps_limit": 40})  # FPS still goes through
            self.assertFalse(err)
            text, err = sm.call_tool("tdp_plugins", {})
            self.assertEqual(json.loads(text)["in_charge"]["name"], "SimpleDeckyTDP")


class MakeItSmoother(unittest.TestCase):
    def setUp(self):
        fake = types.ModuleType("decky")
        fake.DECKY_PLUGIN_DIR, fake.DECKY_USER_HOME, fake.DECKY_PLUGIN_SETTINGS_DIR = ROOT, tempfile.mkdtemp(), tempfile.mkdtemp()
        fake.logger = mock.Mock()
        sys.modules["decky"] = fake
        sys.modules.pop("main", None)
        import main
        self.main = main

    def test_sends_task_with_game(self):
        import asyncio
        p = self.main.Plugin.__new__(self.main.Plugin)
        p.send, p._push = mock.AsyncMock(return_value=True), mock.AsyncMock()
        ok = asyncio.run(self.main.Plugin.smoother(p, {"Running game": "Hades II (appid 1145350)"}))
        self.assertTrue(ok)
        prompt, ctx = p.send.call_args.args
        self.assertEqual(prompt, "Make it smoother")
        for word in ("get_performance", "Search the web", "in-game", "approval card", "TDP plugin"):
            self.assertIn(word, ctx["Task"])

    def test_needs_a_game(self):
        import asyncio
        p = self.main.Plugin.__new__(self.main.Plugin)
        p.send, p._push = mock.AsyncMock(), mock.AsyncMock()
        self.assertFalse(asyncio.run(self.main.Plugin.smoother(p, {"Running game": "none"})))
        p.send.assert_not_called()


class SteamJsWithoutWebpack(unittest.TestCase):
    """v1.0.7 on the Legion: every Steam tool died with "Cannot read properties of undefined
    (reading 'push')" because newer Steam has no window.webpackChunksteamui."""

    def expr(self, name, args):
        sys.modules.setdefault("aiohttp", types.ModuleType("aiohttp"))
        import importlib.util
        spec = importlib.util.spec_from_file_location("steam_mcp_w", os.path.join(ROOT, "steam_mcp.py"))
        sm = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(sm)
        self.sm = sm
        return ("(async () => {" + sm.PRELUDE + "\nconst ARGS = " + json.dumps(args) + ";\n"
                + "const __v = await (async () => {\n" + sm.TOOLS[name]["js"] + "\n})();\n"
                + "return JSON.stringify(__v === undefined ? null : __v);\n})()")

    def run_js(self, mode, code):
        import shutil, subprocess
        if not shutil.which("node"):
            self.skipTest("node not installed")
        harness = r"""
const calls = [];
globalThis.window = globalThis;
const subs = [];
const mode = process.argv[1];
globalThis.SteamClient = { System: { Perf: { RegisterForStateChanges: (cb) => { subs.push(cb); return { unregister() {} }; } } }, Apps: {} };
// Shape of the Legion Go S report (perf-check.json, Jan 1 2027): default profile 769, VRR on.
const pa = { fps_limit: 50, is_fps_limit_enabled: true, is_vrr_enabled: mode === "vrr", tdp_limit: 16, is_tdp_limit_enabled: false };
globalThis.settingsStore = { settings: mode === "settingstdp" ? { steamos_tdp_limit_enabled: false, steamos_tdp_limit: 16 } : {} };
if (mode === "legionfps" || mode === "legionfps_nostore") {
  // Kevin's read (Jan 2): the Quick Access FPS slider and switch are these client settings.
  globalThis.settingsStore = { settings: {}, m_ClientSettings: { gamescope_enable_app_target_framerate: true, gamescope_app_target_framerate: 60,
      gamescope_disable_framelimit: true, steamos_tdp_limit_enabled: true, steamos_tdp_limit: 11 },
    GetClientSetting(k) { const self = this; return [this.m_ClientSettings[k], function (v) { calls.push(["client", k, v]); setTimeout(() => { self.m_ClientSettings = { ...self.m_ClientSettings, [k]: v }; }, 30); }]; } };
}
if (mode === "legiontdp") {
  // The Legion's Steam (PC session, Jan 1): settings is empty, the values live in m_ClientSettings,
  // and the store writes them itself.
  // test12: no SetClientSetting or SetSetting there; GetClientSetting(key) returns [value, setter],
  // and the setter needs `this` (it's bound to the store by the call).
  globalThis.settingsStore = { settings: {}, m_ClientSettings: { steamos_tdp_limit_enabled: true, steamos_tdp_limit: 11 },
    GetClientSetting(k) { const self = this; return [this.m_ClientSettings[k], function (v) { if (this !== undefined && this !== self) throw new Error("wrong this"); calls.push(["client", k, v]); setTimeout(() => { self.m_ClientSettings = { ...self.m_ClientSettings, [k]: v }; }, 30); }]; } };
}
if (mode === "settingstdp") {
  // Steam's settings writer, found by its source like steam_mcp's setSetting does.
  const writer = function (k, v) { /* SteamClient.Settings.SetSetting( */ calls.push(["setting", k, v]); settingsStore.settings[k] = v; };
  window.DFL = { findModuleExport: (t) => [writer].find(e => { try { return t(e); } catch { return false; } }) };
}
const takes = (first) => mode === "truefirst" ? first === true : mode !== "ignore";
if (mode === "ignore") SteamClient.System.Perf.noop = true;
const tell = () => { if (mode !== "silent") setTimeout(() => subs.forEach(f => f(new ArrayBuffer(8))), 20); };
const store = { msgSettingsPerApp: pa,
  msgLimits: { fps_limit_options: [15, 30, 60, 0], is_manual_display_refresh_rate_available: false, display_refresh_manual_hz_min: 0, display_refresh_manual_hz_max: 0, tdp_limit_min: 3, tdp_limit_max: 15 },
  msgState: { current_game_id: "1030300", active_profile_game_id: "769" },
  SetFPSLimit: (a, b) => { calls.push(["fps", a, b]); if (takes(a)) pa.fps_limit = b; tell(); },
  SetFPSLimitEnabled: (a) => { calls.push(["on", a]); if (mode !== "ignore") pa.is_fps_limit_enabled = a; tell(); },
  SetDisplayRefreshRateManualHz: (a, b) => calls.push(["hz", a, b]),
  SetTDPLimit: (a, v) => { calls.push(["tdp", a, v]); pa.tdp_limit = v; tell(); },
  SetTDPLimitEnabled: (on) => { calls.push(["tdpon", on]); pa.is_tdp_limit_enabled = on; tell(); },
  SetGameSpecificProfileEnabled: (on) => { calls.push(["profile", on]); store.msgState = { ...store.msgState, active_profile_game_id: on ? "1030300" : "769" }; tell(); },
  // Route 2: a jspb-like request, sent as base64 to SteamClient.System.Perf.UpdateSettings.
  CreateSettingsUpdateRequest: () => { const d = {}; const per = {};
    ["fps_limit", "is_fps_limit_enabled", "tdp_limit", "is_tdp_limit_enabled"].forEach(k => per["set_" + k] = (v) => { d[k] = v; });
    return { settings_delta: () => ({ per_app: () => per }), serializeBase64: () => Buffer.from(JSON.stringify(d)).toString("base64") }; } };
SteamClient.System.Perf.UpdateSettings = (b64) => { const d = JSON.parse(Buffer.from(b64, "base64").toString());
  calls.push(["update", d]); if (mode !== "nosend" && mode !== "ignore") { Object.assign(pa, d); tell(); } };
if (mode === "setterdead" || mode === "nosend") { store.SetFPSLimit = (a, b) => calls.push(["fps", a, b]); store.SetFPSLimitEnabled = (a) => calls.push(["on", a]); }
if (mode !== "dfl" && mode !== "none" && mode !== "legionfps_nostore") window.SystemPerfStore = store;
if (mode === "dfl") window.DFL = { findModuleExport: (t) => [{}, function f() {}, store].find(e => { try { return t(e); } catch { return false; } }) };
eval(require("fs").readFileSync(0, "utf8")).then(r => console.log(JSON.stringify({ r: JSON.parse(r), calls })), e => console.log(JSON.stringify({ err: e.message, calls })));
"""
        out = subprocess.run(["node", "-e", harness, mode], input=code, capture_output=True, text=True, timeout=20).stdout
        return json.loads(out)

    def test_fps_with_global_store(self):
        res = self.run_js("global", self.expr("set_performance", {"fps_limit": 30, "_wait_ms": 300}))
        self.assertEqual(res["calls"], [["fps", False, 30], ["on", True]])
        self.assertEqual((res["r"]["now"]["fps_limit"], res["r"]["verified"]), (30, True))
        self.assertEqual(res["r"]["profile"]["active_profile_game_id"], "769")

    def test_per_game_profile_not_already_set(self):
        """v1.0.21: the Legion's profile has no is_game_perf_profile_enabled; it was called "already set"."""
        res = self.run_js("global", self.expr("set_performance", {"per_game_profile": True, "_wait_ms": 300}))
        self.assertIn(["profile", True], res["calls"])
        self.assertEqual(res["r"]["profile"]["active_profile_game_id"], "1030300")
        self.assertNotIn("(already set)", json.dumps(res["r"]))

    def test_tdp_from_steam_settings_on_the_legion(self):
        """test10: the Legion's TDP switch is steamos_tdp_limit(_enabled); the profile's copy stops at 15 W."""
        res = self.run_js("settingstdp", self.expr("get_performance", {}))
        self.assertEqual(res["r"]["tdp"]["source"], "Steam's TDP limit switch (settings)")
        self.assertEqual((res["r"]["tdp"]["enabled"], res["r"]["tdp"]["watts"], res["r"]["tdp"]["saved_watts"]), (False, None, 16))

    def test_tdp_watts_by_settings_uses_the_real_range(self):
        res = self.run_js("settingstdp", self.expr("set_performance", {"tdp_watts": 20, "_tdp_range": {"min": 5, "max": 33}, "_wait_ms": 300}))
        self.assertIn(["setting", "steamos_tdp_limit", 20], res["calls"])
        self.assertIn(["setting", "steamos_tdp_limit_enabled", True], res["calls"])
        self.assertEqual((res["r"]["now"]["tdp_watts"], res["r"]["now"]["tdp_enabled"]), (20, True))
        self.assertNotIn("tdp", [c[0] for c in res["calls"]])  # the profile's 15 W copy isn't used
        res = self.run_js("settingstdp", self.expr("set_performance", {"tdp_watts": 40, "_tdp_range": {"min": 5, "max": 33}, "_wait_ms": 300}))
        self.assertIn("outside this handheld's range (5-33 W)", res["err"])

    def test_tdp_switch_on_by_settings(self):
        res = self.run_js("settingstdp", self.expr("set_performance", {"per_game_profile": True, "tdp_enabled": True, "_wait_ms": 300}))
        self.assertIn(["profile", True], res["calls"])
        self.assertIn(["setting", "steamos_tdp_limit_enabled", True], res["calls"])
        self.assertEqual(res["r"]["now"]["tdp_enabled"], True)

    def test_tdp_waits_for_steam_settings_on_the_legion(self):
        """After a Decky restart Steam's settings can be missing; don't fall back to the profile's copy."""
        res = self.run_js("global", self.expr("set_performance", {"tdp_watts": 12, "_tdp_by_settings": True, "_tdp_range": {"min": 5, "max": 33}}))
        self.assertIn("couldn't find Steam's TDP setting", res["err"])
        self.assertNotIn("tdp", [c[0] for c in res["calls"]])
        res = self.run_js("global", self.expr("get_performance", {"_tdp_by_settings": True}))
        self.assertIn("couldn't find Steam's TDP setting", res["r"]["tdp"]["note"])

    def test_hardware_check_after_change(self):
        self.expr("get_performance", {})  # loads steam_mcp as self.sm
        reads = iter([{"watts": 33}, {"watts": 33}, {"watts": 12}])
        out = json.loads(self.sm._with_hardware_tdp(json.dumps({"now": {"tdp_watts": 12}}), {}, wait=2, read=lambda: next(reads, {"watts": 12})))
        self.assertEqual((out["hardware_tdp_watts"], out["hardware_matches"]), (12, True))
        out = json.loads(self.sm._with_hardware_tdp(json.dumps({"now": {"tdp_watts": None}}), {}, wait=0, read=lambda: {"watts": 33}))
        self.assertIn("switch is off", out["hardware_note"])
        self.assertEqual(self.sm._with_hardware_tdp('{"now": {}}', {}, read=lambda: None), '{"now": {}}')

    def test_tdp_reapplied_when_the_firmware_differs(self):
        """Kevin: after switching games Steam showed 15 W on while the firmware stayed at 11."""
        res = self.run_js("legiontdp", self.expr("set_performance", {"tdp_watts": 11, "_tdp_by_settings": True, "_tdp_range": {"min": 5, "max": 33}, "_wait_ms": 800}))
        self.assertEqual(res["r"]["applied"], ["tdp (already set)"])  # firmware not known: trust Steam
        res = self.run_js("legiontdp", self.expr("set_performance", {"tdp_watts": 11, "_hw_tdp": 15, "_tdp_by_settings": True, "_tdp_range": {"min": 5, "max": 33}, "_wait_ms": 800}))
        self.assertEqual([c for c in res["calls"] if c[0] == "client"][:1], [["client", "steamos_tdp_limit_enabled", False]])
        self.assertIn(["client", "steamos_tdp_limit_enabled", True], res["calls"])
        self.assertIn("switched off and on", res["r"]["routes"]["tdp_reapplied"])
        res = self.run_js("legiontdp", self.expr("set_performance", {"tdp_watts": 11, "_hw_tdp": 11, "_tdp_by_settings": True, "_tdp_range": {"min": 5, "max": 33}, "_wait_ms": 300}))
        self.assertEqual(res["r"]["applied"], ["tdp (already set)"])

    def fps_expr(self, args):
        self.expr("get_performance", {})
        sm = self.sm
        return ("(async () => {" + sm.PRELUDE + "\nconst ARGS = " + json.dumps(args) + ";\n"
                + "const __v = await (async () => {\n" + sm.FPS_SETTINGS_JS + "\n})();\nreturn JSON.stringify(__v);\n})()")

    def test_fps_cap_by_steam_settings(self):
        """test17: on the Legion the slider is gamescope_app_target_framerate, the switch gamescope_disable_framelimit."""
        res = self.run_js("legionfps_nostore", self.fps_expr({"fps_limit": 45, "_wait_ms": 500}))
        self.assertEqual(res["calls"], [["client", "gamescope_app_target_framerate", 45], ["client", "gamescope_disable_framelimit", False]])
        self.assertEqual((res["r"]["verified"], res["r"]["now"]["cap"]), (True, 45))
        self.assertIn("11 W TDP limit is on", res["r"]["tdp_note"])
        res = self.run_js("legionfps", self.fps_expr({"fps_limit": 0, "_wait_ms": 500}))
        self.assertEqual(res["r"]["already_set"], True)  # the limit was already off
        res = self.run_js("global", self.fps_expr({"fps_limit": 45}))
        self.assertEqual(res["r"], {"mode": "old"})

    def test_get_performance_reads_the_new_fps_settings(self):
        res = self.run_js("legionfps_nostore", self.expr("get_performance", {}))
        self.assertEqual((res["r"]["fps"]["enabled"], res["r"]["fps"]["cap"]), (False, None))
        self.assertIn("no FPS cap", res["r"]["fps"]["note"])

    def test_result_names_the_profile(self):
        res = self.run_js("settingstdp", self.expr("set_performance", {"tdp_watts": 12, "_tdp_range": {"min": 5, "max": 33}, "_wait_ms": 300}))
        self.assertIn("general profile", res["r"]["applies_to"])
        res = self.run_js("settingstdp", self.expr("set_performance", {"per_game_profile": True, "tdp_watts": 12, "_tdp_range": {"min": 5, "max": 33}, "_wait_ms": 300}))
        self.assertIn("own profile", res["r"]["applies_to"])

    def test_tdp_on_the_legions_client_settings(self):
        """test11: on the Legion the values are in settingsStore.m_ClientSettings, written by SetClientSetting."""
        res = self.run_js("legiontdp", self.expr("get_performance", {"_tdp_by_settings": True}))
        self.assertEqual((res["r"]["tdp"]["enabled"], res["r"]["tdp"]["watts"]), (True, 11))
        res = self.run_js("legiontdp", self.expr("set_performance", {"tdp_watts": 12, "_tdp_by_settings": True, "_tdp_range": {"min": 5, "max": 33}, "_wait_ms": 500}))
        self.assertIn(["client", "steamos_tdp_limit", 12], res["calls"])
        self.assertEqual((res["r"]["now"]["tdp_watts"], res["r"]["now"]["tdp_enabled"]), (12, True))

    def test_deck_context_reads_the_new_fps_settings(self):
        src = open(os.path.join(ROOT, "src", "index.tsx")).read()
        self.assertIn("st.gamescope_enable_app_target_framerate === true", src)
        self.assertIn('st.gamescope_disable_framelimit !== false ? "no FPS cap"', src)

    def test_deck_context_reads_steams_tdp_switch(self):
        src = open(os.path.join(ROOT, "src", "index.tsx")).read()
        self.assertIn("tdpContext(p || {})", src)
        self.assertIn("ss?.m_ClientSettings || ss?.clientSettings || ss?.settings", src)

    def test_tdp_profile_route_without_settings_keys(self):
        res = self.run_js("global", self.expr("set_performance", {"tdp_enabled": True, "_wait_ms": 300}))
        self.assertIn(["tdpon", True], res["calls"])
        self.assertEqual(res["r"]["now"]["tdp_enabled"], True)
        res = self.run_js("global", self.expr("get_performance", {}))
        self.assertEqual(res["r"]["tdp"]["source"], "this game's performance profile")

    def test_fps_with_decky_ui_lookup(self):
        res = self.run_js("dfl", self.expr("set_performance", {"fps_limit": 15, "_wait_ms": 300}))
        self.assertEqual(res["r"]["applied"], ["fps_limit"])

    def test_fps_falls_back_to_settings_update(self):
        # Kevin's ask: if the Quick Access setter doesn't stick, quietly try Steam's settings update.
        res = self.run_js("setterdead", self.expr("set_performance", {"fps_limit": 30, "_wait_ms": 300}))
        self.assertEqual(res["r"]["now"]["fps_limit"], 30)
        self.assertEqual(res["r"]["routes"]["fps_limit"], "settings update")
        self.assertIn(["update", {"fps_limit": 30, "is_fps_limit_enabled": True}], res["calls"])

    def test_both_routes_fail(self):
        res = self.run_js("nosend", self.expr("set_performance", {"fps_limit": 30, "_wait_ms": 150}))
        self.assertIn("Steam still shows a 50 FPS cap", res["err"])
        self.assertTrue(any(c[0] == "update" for c in res["calls"]))

    def test_fps_that_never_takes_is_an_error(self):
        # v1.0.8 on the Legion: "changed" while the game still showed 50.
        res = self.run_js("ignore", self.expr("set_performance", {"fps_limit": 30, "_wait_ms": 150}))
        self.assertIn("didn't take", res["err"])
        self.assertIn("50 FPS", res["err"])

    def test_fps_not_offered_without_vrr(self):
        res = self.run_js("global", self.expr("set_performance", {"fps_limit": 40, "_wait_ms": 150}))
        self.assertIn("isn't a cap Steam offers", res["err"])
        self.assertIn("15, 30, 60", res["err"])
        self.assertEqual(res["calls"], [])

    def test_any_fps_with_vrr(self):
        # Legion Go S: VRR on, so the Quick Access slider allows 57 though the list says 15/30/60.
        res = self.run_js("vrr", self.expr("set_performance", {"fps_limit": 57, "_wait_ms": 300}))
        self.assertEqual(res["r"]["now"]["fps_limit"], 57)
        self.assertTrue(res["r"]["vrr"])

    def test_store_change_without_steam_confirming(self):
        res = self.run_js("silent", self.expr("set_performance", {"fps_limit": 30, "_wait_ms": 150}))
        self.assertIn("didn't confirm", res["err"])

    def test_refresh_unavailable_on_this_handheld(self):
        res = self.run_js("global", self.expr("set_performance", {"refresh_hz": 90, "_wait_ms": 150}))
        self.assertIn("refresh rate by hand", res["err"])
        self.assertEqual(res["calls"], [])

    def test_already_set(self):
        res = self.run_js("vrr", self.expr("set_performance", {"fps_limit": 50, "_wait_ms": 150}))
        self.assertEqual(res["r"]["applied"], ["fps_limit (already set)"])
        self.assertEqual(res["calls"], [])

    def test_readable_error_without_store(self):
        res = self.run_js("none", self.expr("set_performance", {"fps_limit": 40}))
        self.assertIn("Performance tab", res["err"])
        res = self.run_js("none", self.expr("running_games", {}))
        self.assertEqual(res["r"], [])

    def test_perf_check_js(self):
        self.expr("running_games", {})
        code = ("(async () => {" + self.sm.PRELUDE + "\nconst ARGS = {};\nconst __v = await (async () => {\n"
                + self.sm.PERF_CHECK_JS + "\n})();\nreturn JSON.stringify(__v);\n})()")
        res = self.run_js("global", code)["r"]
        self.assertEqual(res["store_via"], "window.SystemPerfStore")
        self.assertIn("SetFPSLimit(2)", res["store"]["methods"])
        self.assertEqual(res["store"]["per_app"]["fps_limit"], 50)
        self.assertIn("store.msgSettingsPerApp.fps_limit = 50", res["fps_keys"])

    def test_tools_run_where_decky_runs(self):
        # Two tabs share the name; only the second has Decky (and the Quick Access menu).
        import asyncio
        self.expr("running_games", {})
        sm = self.sm
        tabs = [{"title": "SharedJSContext", "url": "https://steamloopback.host/routes/", "webSocketDebuggerUrl": "a"},
                {"title": "SharedJSContext", "url": "https://steamloopback.host/index.html", "webSocketDebuggerUrl": "b"}]
        async def fake(s, url, expr):
            return url == "b"
        with mock.patch.object(sm, "_evaluate", fake):
            sm._ui_tab = None
            self.assertEqual(asyncio.run(sm.ui_tab(None, tabs)), "b")
        async def none(s, url, expr):
            return False
        with mock.patch.object(sm, "_evaluate", none):
            sm._ui_tab = None
            self.assertEqual(asyncio.run(sm.ui_tab(None, tabs)), "a")

    def test_friendly_error_and_tab(self):
        self.expr("running_games", {})
        msg = self.sm.friendly_error("TypeError: Cannot read properties of undefined (reading 'push')\n    at <anonymous>:2:58")
        self.assertIn("This Steam version", msg)
        self.assertNotIn("<anonymous>", msg)
        tabs = [{"title": "SharedJSContext", "url": "about:blank", "webSocketDebuggerUrl": "a"},
                {"title": "SharedJSContext", "url": "https://steamloopback.host/routes/library", "webSocketDebuggerUrl": "b"}]
        self.assertEqual(self.sm.pick_tab(tabs), "b")


class GamescopeFpsCap(unittest.TestCase):
    """v1.0.12 on the Legion: Steam's store said 60 was "already set" while the game stayed at 57.
    The cap the game gets is gamescope's limiter, so that decides."""

    def sm(self):
        sys.modules.setdefault("aiohttp", types.ModuleType("aiohttp"))
        import importlib.util
        spec = importlib.util.spec_from_file_location("steam_mcp_g", os.path.join(ROOT, "steam_mcp.py"))
        sm = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(sm)
        return sm

    def run_with(self, gs_values, store='{"applied": ["fps_limit (already set)"]}', store_raises=None, fps=60, ctl=False):
        sm = self.sm()
        vals = list(gs_values)
        set_calls = []
        async def cdp(body, args):
            if body == sm.FPS_SETTINGS_JS:
                return '{"mode": "old"}'  # Steam without the Legion's frame-limit settings
            if store_raises:
                raise RuntimeError(store_raises)
            self.assertTrue(args.get("_fps_soft"))
            return store
        with mock.patch.object(sm, "cdp_eval", cdp), \
                mock.patch.object(sm.deck_tools, "gamescope_fps_limit", lambda: vals.pop(0) if vals else None), \
                mock.patch.object(sm.deck_tools, "set_gamescope_fps_limit", lambda v: set_calls.append(v)), \
                mock.patch.object(sm.deck_tools, "gamescopectl_set_fps", lambda v: ctl):
            text, err = sm.call_tool("set_performance", {"fps_limit": fps})
        return text, err, set_calls

    def test_gamescope_decides(self):
        text, err, calls = self.run_with([57, 60])
        self.assertFalse(err)
        r = json.loads(text)
        self.assertEqual((r["gamescope_before"], r["gamescope_fps_limit"], r["already_set"]), (57, 60, False))
        self.assertEqual(calls, [60])

    def test_gamescopectl_route(self):
        # Same override Steam sends; the property read-back may lag behind it.
        text, err, calls = self.run_with([55, 55], fps=40, ctl=True)
        self.assertFalse(err)
        r = json.loads(text)
        self.assertIn("gamescope override (as Steam sends it)", r["routes"])
        self.assertIn("the way Steam's slider sends it", r["note"])

    def slider_run(self, reply, plan=None):
        sm = self.sm()
        sent = []
        async def page(title, body, args):
            sent.append((title, args["plan"], args["fps"]))
            return json.dumps(reply)
        async def cdp(body, args):
            return '{"applied": []}'
        vals = [55, 90]
        plan = plan or {"page": "QuickAccess_uid2", "call": {"on": "SystemPerfStore", "method": "SetFPSLimit", "args": [False, 90]}}
        with mock.patch.object(sm, "cdp_eval", cdp), mock.patch.object(sm, "cdp_eval_page", page), \
                mock.patch.object(sm.deck_tools, "gamescope_fps_limit", lambda: vals.pop(0) if vals else 90), \
                mock.patch.object(sm.deck_tools, "set_gamescope_fps_limit", lambda v: None), \
                mock.patch.object(sm.deck_tools, "gamescopectl_set_fps", lambda v: True), \
                mock.patch.object(sm.deck_tools, "fps_slider_plan", lambda v: plan):
            text, err = sm.call_tool("set_performance", {"fps_limit": 90})
        self.assertFalse(err)
        return json.loads(text)["quick_access_slider"], sent

    def test_slider_updated_when_learned(self):
        slider, sent = self.slider_run({"did": ["SystemPerfStore.SetFPSLimit"], "answered": False, "field": None})
        self.assertEqual(slider, "updated")
        self.assertEqual(sent[0][0], "QuickAccess_uid2")
        self.assertEqual(sent[0][2], 90)

    def test_slider_field_checked(self):
        slider, _ = self.slider_run({"did": ["SystemPerfStore.SetFPSLimit"], "answered": True,
                                     "field": "msgSettingsPerApp.fps_limit", "field_value": 60})
        self.assertIn("teach the FPS slider again", slider)

    def test_slider_silent_message_asks_to_reteach(self):
        slider, _ = self.slider_run({"did": ["settings update"], "answered": False, "field": None}, plan={"b64": "MSG"})
        self.assertIn("teach the FPS slider again", slider)

    def test_gamescope_still_old(self):
        text, err, _ = self.run_with([57, 57])
        self.assertTrue(err)
        self.assertIn("still shows 57 FPS", text)

    def test_store_unconfirmed_but_gamescope_took_it(self):
        text, err, _ = self.run_with([57, 45], store_raises=None,
                                     store='{"applied": [], "steam_store_note": "fps_limit: Steam didn\'t confirm"}', fps=45)
        self.assertFalse(err)
        self.assertEqual(json.loads(text)["gamescope_fps_limit"], 45)

    def test_no_gamescope_uses_steam(self):
        text, err, _ = self.run_with([None, None], store_raises="Steam didn't take the change (fps_limit: ...)")
        self.assertTrue(err)
        self.assertIn("didn't take", text)

    def test_bad_cap_stops_before_gamescope(self):
        text, err, calls = self.run_with([50, 50], store_raises="40 FPS isn't a cap Steam offers. It offers 15, 30, 60 FPS", fps=40)
        self.assertTrue(err)
        self.assertEqual(calls, [])

    def test_xprop_parsing(self):
        r = mock.Mock(stdout="GAMESCOPE_FPS_LIMIT(CARDINAL) = 57\n", stderr="", returncode=0)
        with mock.patch.object(dt, "game_mode", lambda: True), mock.patch.object(dt, "_xprop", lambda *a, **k: r):
            self.assertEqual(dt.gamescope_fps_limit(), 57)
        r2 = mock.Mock(stdout="GAMESCOPE_FPS_LIMIT:  not found.\n", stderr="", returncode=0)
        with mock.patch.object(dt, "game_mode", lambda: True), mock.patch.object(dt, "_xprop", lambda *a, **k: r2):
            self.assertEqual(dt.gamescope_fps_limit(), 0)
        with mock.patch.object(dt, "game_mode", lambda: False):
            self.assertIsNone(dt.gamescope_fps_limit())


class FpsSliderLearning(unittest.TestCase):
    """v1.0.15: the Quick Access slider kept showing 55 after Claude's cap worked through gamescope."""

    def msg(self, fps, gameid=1030300):
        import base64
        return base64.b64encode(dt.pb_encode([[1, 0, gameid], [2, 2, [[2, 2, [[7, 0, 1], [33, 0, fps]]]]]])).decode()

    def test_learn_and_replay(self):
        import base64
        with mock.patch.object(dt, "FPS_SLIDER_FILE", os.path.join(tempfile.mkdtemp(), "s.json")):
            found = dt.learn_fps_slider([self.msg(50), self.msg(43)], 43)
            self.assertEqual(found["path"], [2, 2, 33])
            out = dt.fps_slider_message(90)
            self.assertEqual(out, self.msg(90))

    def test_not_found(self):
        with mock.patch.object(dt, "FPS_SLIDER_FILE", os.path.join(tempfile.mkdtemp(), "s.json")):
            with self.assertRaises(ValueError):
                dt.learn_fps_slider([self.msg(50)], 43)
            self.assertIsNone(dt.fps_slider_message(90))

    def test_float_field(self):
        import base64, struct
        raw = dt.pb_encode([[4, 5, struct.pack("<f", 43.0)]])
        with mock.patch.object(dt, "FPS_SLIDER_FILE", os.path.join(tempfile.mkdtemp(), "s.json")):
            dt.learn_fps_slider([base64.b64encode(raw).decode()], 43)
            self.assertEqual(base64.b64decode(dt.fps_slider_message(60)), dt.pb_encode([[4, 5, struct.pack("<f", 60.0)]]))


class TeachSliderEverywhere(unittest.TestCase):
    """v1.0.16: on the Legion the slider set the real cap to 43 while Teach (v1.0.15) saw nothing."""

    def tmp(self):
        d = tempfile.mkdtemp()
        return mock.patch.multiple(dt, FPS_SLIDER_FILE=os.path.join(d, "s.json"), TEACH_LOG_FILE=os.path.join(d, "t.json"))

    def test_learns_store_call_at_any_number(self):
        obs = {"pages": [{"page": "SharedJSContext", "calls": [], "changes": {}, "msgs": []},
                         {"page": "QuickAccess_uid2", "msgs": [],
                          "calls": [{"on": "SystemPerfStore", "method": "SetFPSLimit", "args": [False, 47]},
                                    {"on": "SystemPerfStore", "method": "SetFPSLimitEnabled", "args": [True]}],
                          "changes": {"msgSettingsPerApp.fps_limit": 47}}]}
        with self.tmp():
            found = dt.learn_fps_slider_obs(obs, 43)
            self.assertEqual(found["learned_with"], 47)
            self.assertEqual(found["field"], "msgSettingsPerApp.fps_limit")
            plan = dt.fps_slider_plan(90)
        self.assertEqual(plan["page"], "QuickAccess_uid2")
        self.assertEqual(plan["call"]["args"], [False, 90])
        self.assertEqual(plan["enable"]["method"], "SetFPSLimitEnabled")

    def test_learns_from_store_state_when_setters_hidden(self):
        """The Legion's store setters are bound and read-only, so only the state change is seen."""
        obs = {"pages": [{"page": "SharedJSContext", "store": True, "msgs": [], "calls": [],
                          "changes": {"m_msgState.settings.per_app.fps_limit": 43}, "notices": 1}]}
        with self.tmp():
            found = dt.learn_fps_slider_obs(obs, 43)
            self.assertTrue(found["from_state"])
            plan = dt.fps_slider_plan(90)
        self.assertEqual(plan["call"], {"on": "SystemPerfStore", "method": "SetFPSLimit", "args": [False, 90]})
        self.assertEqual(plan["field"], "m_msgState.settings.per_app.fps_limit")

    def test_learns_other_steamclient_call_from_slider_on_screen(self):
        """v1.0.18: the slider changed the game's FPS with no Perf call and no store change."""
        obs = {"pages": [
            {"page": "QuickAccess_uid2", "calls": [], "changes": {}, "msgs": [],
             "sliders_before": [{"label": "Framerate Limit 60", "value": 60}],
             "sliders_after": [{"label": "Framerate Limit 77", "value": 77}]},
            {"page": "SharedJSContext", "store": True, "msgs": [], "changes": {},
             "calls": [{"on": "SteamClient.Apps", "method": "SetFrameLimit", "args": [1030300, 77]}]}]}
        with self.tmp():
            found = dt.learn_fps_slider_obs(obs, 43)
            plan = dt.fps_slider_plan(90)
        self.assertEqual(found["learned_with"], 77)
        self.assertEqual(plan["call"], {"on": "SteamClient.Apps", "method": "SetFrameLimit", "args": [1030300, 90]})
        self.assertEqual(plan["page"], "SharedJSContext")

    def test_slider_seen_but_nothing_to_replay_says_so(self):
        obs = {"pages": [{"page": "QuickAccess_uid2", "calls": [], "changes": {}, "msgs": [],
                          "sliders_before": [{"label": "Framerate Limit", "value": 60}],
                          "sliders_after": [{"label": "Framerate Limit", "value": 77}]}]}
        with self.tmp():
            with self.assertRaises(ValueError) as e:
                dt.learn_fps_slider_obs(obs, 43)
        self.assertIn("the slider showed 77", str(e.exception))

    def test_learns_settings_setsetting_from_legion_report(self):
        """Kevin's 13:22 report: slider to 63 sent SteamClient.Settings.SetSetting("0KAKPw==")."""
        obs = {"pages": [
            {"page": "QuickAccess_uid2", "msgs": [], "changes": {},
             "calls": [{"on": "SteamClient.OpenVR", "method": "TriggerOverlayHapticEffect", "args": [4, 0]}],
             "sliders_before": [{"label": "12120", "value": 65}], "sliders_after": [{"label": "12120", "value": 51}]},
            {"page": "SharedJSContext", "store": True, "msgs": [], "changes": {}, "notices": 1,
             "calls": [{"on": "SteamClient.SharedConnection", "method": "SendMsg", "args": [2, "lwAAgCIAAAB"]},
                       {"on": "SteamClient.Settings", "method": "SetSetting", "args": ["0KAKPw=="]},
                       {"on": "SteamClient._internal", "method": "ExecutePromise", "args": ["function", "function"]}]}]}
        with self.tmp():
            found = dt.learn_fps_slider_obs(obs, 43)
            plan = dt.fps_slider_plan(77)
        self.assertEqual(found["learned_with"], 63)
        self.assertEqual(found["setting"]["path"], [21002])
        self.assertEqual(plan["setting_b64"], "0KAKTQ==")
        self.assertEqual(plan["page"], "SharedJSContext")

    def test_report_decodes_state_numbers(self):
        import base64
        b64 = base64.b64encode(dt.pb_encode([[1, 2, [[2, 2, [[3, 0, 43], [4, 0, 1]]]]]])).decode()
        self.assertEqual(dt._state_numbers([b64]), [{"1.2.3": 43}])

    def test_learns_from_settings_message(self):
        import base64
        b64 = base64.b64encode(dt.pb_encode([[2, 2, [[33, 0, 43]]]])).decode()
        with self.tmp():
            found = dt.learn_fps_slider_obs({"pages": [{"page": "SP", "msgs": [b64], "calls": [], "changes": {}}]}, 43)
            self.assertEqual(found["path"], [2, 33])
            self.assertIn("b64", dt.fps_slider_plan(60))

    def test_nothing_seen_says_what_was_watched(self):
        with self.tmp():
            with self.assertRaises(ValueError) as e:
                dt.learn_fps_slider_obs({"pages": [{"page": "SP", "msgs": [], "calls": [], "changes": {}}]}, 43)
            self.assertIn("watched 1 Steam page", str(e.exception))
            self.assertTrue(os.path.exists(dt.TEACH_LOG_FILE))
            self.assertIsNone(dt.fps_slider_plan(60))

    @unittest.skipUnless(shutil.which("node"), "node not installed")
    def test_watch_js_sees_quick_access_store(self):
        import subprocess
        sm = importlib.import_module("steam_mcp")
        js = """
        const store = { msgSettingsPerApp: { fps_limit: 60, is_fps_limit_enabled: true },
          SetFPSLimit(a, v) { this.msgSettingsPerApp = { ...this.msgSettingsPerApp, fps_limit: v }; },
          SetFPSLimitEnabled(on) {} };
        globalThis.window = globalThis; window.SystemPerfStore = store;
        window.SteamClient = { System: { Perf: { UpdateSettings() {}, RegisterForStateChanges(f) { return { unregister() {} }; } } } };
        const start = """ + sm.TEACH_START_JS + """;
        store.SetFPSLimit(false, 43); store.SetFPSLimitEnabled(true);
        setTimeout(() => { const r = """ + sm.TEACH_STOP_JS + """; console.log(JSON.stringify({start, r, unwrapped: !store.SetFPSLimit.__cdw})); }, 400);
        """
        out = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=20)
        self.assertEqual(out.returncode, 0, out.stderr)
        d = json.loads(out.stdout)
        self.assertTrue(d["start"]["store"])
        self.assertEqual(d["r"]["calls"][0]["args"], [False, 43])
        self.assertEqual(d["r"]["changes"]["msgSettingsPerApp.fps_limit"], 43)
        self.assertTrue(d["unwrapped"])


class ChangeLogAndReport(unittest.TestCase):
    """v1.0.16: every performance change is logged, and Send report gathers it for Kevin to paste."""

    def tmp(self):
        d = tempfile.mkdtemp()
        return mock.patch.multiple(dt, CHANGES_FILE=os.path.join(d, "c.jsonl"), REPORT_FILE=os.path.join(d, "r.json"),
                                   PERF_CHECK_FILE=os.path.join(d, "p.json"), FPS_SLIDER_FILE=os.path.join(d, "s.json"),
                                   TEACH_LOG_FILE=os.path.join(d, "t.json"))

    def test_set_performance_is_logged(self):
        sys.modules.setdefault("aiohttp", types.ModuleType("aiohttp"))
        sm = importlib.import_module("steam_mcp")
        with self.tmp(), mock.patch.object(sm, "_call_tool", lambda n, a: ('{"fps_limit": 90, "gamescope_fps_limit": 90, "quick_access_slider": "not learned yet"}', False)):
            sm.call_tool("set_performance", {"fps_limit": 90})
            sm.call_tool("get_performance", {})
            with open(dt.CHANGES_FILE) as f:
                lines = [json.loads(l) for l in f.read().splitlines()]
        self.assertEqual(len(lines), 1)
        self.assertEqual(lines[0]["asked"], {"fps_limit": 90})
        self.assertEqual(lines[0]["result"]["gamescope_fps_limit"], 90)
        self.assertTrue(lines[0]["ok"])

    def test_log_keeps_newest(self):
        with self.tmp(), mock.patch.object(dt, "KEEP_CHANGES", 3):
            for i in range(5):
                dt.log_perf_change({"n": i})
            with open(dt.CHANGES_FILE) as f:
                self.assertEqual([json.loads(l)["n"] for l in f.read().splitlines()], [2, 3, 4])

    def test_report_leaves_out_secrets(self):
        with self.tmp():
            dt.log_perf_change({"asked": {"fps_limit": 90}, "result": "mail kvn@example.com " + "sk-" + "ant-abc123 id 76561198000000000"})
            with open(dt.PERF_CHECK_FILE, "w") as f:
                json.dump({"contexts": [{"tab": "SP", "access_token": "xyz", "store": {"fps_limit": 55}}]}, f)
            r = dt.build_report("1.0.16")
            text = json.dumps(r)
            self.assertTrue(os.path.exists(dt.REPORT_FILE))
        self.assertNotIn("example.com", text)
        self.assertNotIn("ant-abc123", text)
        self.assertNotIn("76561198000000000", text)
        self.assertNotIn("xyz", text)
        self.assertIn('"fps_limit": 55', text)
        self.assertEqual(r["version"], "1.0.16")


class ReportUploads(unittest.TestCase):
    """v1.0.16: Send report uploads to the private reports repo once a token is pasted."""

    def setUp(self):
        fake = types.ModuleType("decky")
        fake.DECKY_PLUGIN_DIR, fake.DECKY_USER_HOME, fake.DECKY_PLUGIN_SETTINGS_DIR = ROOT, tempfile.mkdtemp(), tempfile.mkdtemp()
        fake.logger = mock.Mock()
        async def emit(name, data=None):
            pass
        fake.emit = emit
        sys.modules["decky"] = fake
        sys.modules.pop("main", None)
        import main
        self.main = main
        self.p = main.Plugin.__new__(main.Plugin)
        d = tempfile.mkdtemp()
        self.patch = mock.patch.object(main, "REPORT_TOKEN_FILE", os.path.join(d, "s", "reports-token"))
        self.patch.start()

    def tearDown(self):
        self.patch.stop()

    def test_token_saved_private_and_checked(self):
        r = asyncio.run(self.p.set_report_token("not a token"))
        self.assertIn("error", r)
        tok = "github_" + "pat_" + "A" * 40
        self.assertTrue(asyncio.run(self.p.set_report_token(tok))["ok"])
        self.assertEqual(os.stat(self.main.REPORT_TOKEN_FILE).st_mode & 0o777, 0o600)
        self.assertTrue(asyncio.run(self.p.report_token_status())["configured"])
        self.assertEqual(asyncio.run(self.p.report_token_status())["repo"], "kvncoliat01/claude-deck-reports")
        asyncio.run(self.p.set_report_token(""))
        self.assertFalse(asyncio.run(self.p.report_token_status())["configured"])

    def test_remote_debug_status(self):
        async def run(*cmd, timeout=20):
            if cmd[0] == "passwd":
                return 0, f"{cmd[2]} NP 2027-01-01 0 99999 7 -1", ""
            return 0, {"is-active": "inactive", "is-enabled": "disabled"}[cmd[1]], ""
        self.p._run = run
        with mock.patch.object(self.main, "_lan_ip", lambda: "192.168.1.20"):
            st = asyncio.run(self.p.remote_debug_status())
        self.assertEqual(st["ip"], "192.168.1.20")
        self.assertFalse(st["on"])
        self.assertFalse(st["has_password"])

    def test_remote_debug_switch_needs_setup_then_works(self):
        state = {"allowed": False, "active": "inactive"}
        async def run(*cmd, timeout=20):
            if cmd[0] == "passwd":
                return 0, f"{cmd[2]} P 2027-01-01 0 99999 7 -1", ""
            if cmd[1] in ("start", "stop") or (len(cmd) > 2 and cmd[2] in ("start", "stop")):
                if not state["allowed"]:
                    return 1, "", "Failed to start sshd.service: Access denied"
                state["active"] = "active" if "start" in cmd else "inactive"
                return 0, "", ""
            return 0, {"is-active": state["active"], "is-enabled": "disabled"}[cmd[1]], ""
        self.p._run = run
        with mock.patch.object(self.main, "_lan_ip", lambda: "192.168.1.20"):
            r = asyncio.run(self.p.set_remote_debug(True))
            self.assertTrue(r["needs_setup"])
            line = r["setup_line"]
            self.assertIn('a.lookup("unit")=="sshd.service"', line)
            self.assertIn("sudo tee /etc/polkit-1/rules.d/", line)
            self.assertNotIn("enable", line)
            state["allowed"] = True
            r = asyncio.run(self.p.set_remote_debug(True))
            self.assertTrue(r["on"])
            self.assertNotIn("error", r)

    @unittest.skipUnless(shutil.which("node"), "node not installed")
    def test_polkit_rule_allows_only_sshd_start_stop(self):
        import subprocess
        line = self.main.Plugin._ssh_setup_line(self.p, "deck")
        rule = line.split("'")[1]
        js = """
        const polkit = { Result: { YES: "yes" }, rules: [], addRule(f) { this.rules.push(f); } };
        """ + rule + """
        const f = polkit.rules[0];
        const ask = (id, unit, verb, user) => f({ id, lookup: k => ({ unit, verb })[k] }, { user }) || "no";
        console.log(JSON.stringify([
          ask("org.freedesktop.systemd1.manage-units", "sshd.service", "start", "deck"),
          ask("org.freedesktop.systemd1.manage-units", "sshd.service", "stop", "deck"),
          ask("org.freedesktop.systemd1.manage-units", "sshd.service", "start", "other"),
          ask("org.freedesktop.systemd1.manage-units", "sddm.service", "stop", "deck"),
          ask("org.freedesktop.systemd1.manage-unit-files", "sshd.service", "enable", "deck"),
        ]));
        """
        out = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=20)
        self.assertEqual(json.loads(out.stdout), ["yes", "yes", "no", "no", "no"])

    def test_ssh_setup_script_writes_the_rule(self):
        import subprocess
        d = tempfile.mkdtemp()
        target = os.path.join(d, "49-claude-deck-sshd.rules")
        with mock.patch.object(self.main, "SSH_RULE_FILE", target), mock.patch.object(self.main, "HOME", d), \
                mock.patch.object(self.main, "_lan_ip", lambda: "192.168.1.20"):
            cmds = self.p._ssh_setup_commands("deck")
            script = cmds["setup_script"].replace("~", d, 1)
            out = subprocess.run(["sh", script], capture_output=True, text=True, timeout=10)
            self.assertEqual(out.returncode, 0, out.stderr)
            with open(target) as f:
                written = f.read().strip()
            self.assertEqual(written, self.p._ssh_setup_line("deck").split("'")[1])
        self.assertEqual(cmds["setup_pc"], "ssh -t deck@192.168.1.20 'sudo bash ~/.local/share/claude-deck/ssh-setup.sh'")
        self.assertEqual(cmds["setup_konsole"], "sudo bash ~/.local/share/claude-deck/ssh-setup.sh")

    def test_upload_goes_to_private_repo_and_never_carries_token(self):
        tok = "github_" + "pat_" + "B" * 40
        asyncio.run(self.p.set_report_token(tok))
        seen = {}
        class R:
            def __enter__(s): return s
            def __exit__(s, *a): return False
            def read(s): return b'{"content": {"html_url": "https://github.com/x"}}'
        def urlopen(req, timeout=0, context=None):
            seen["url"], seen["method"], seen["auth"] = req.full_url, req.get_method(), req.get_header("Authorization")
            return R()
        import urllib.request
        with mock.patch.object(urllib.request, "urlopen", urlopen), mock.patch.object(self.main, "_ssl", lambda: None):
            self.assertEqual(self.p._upload_report('{"a": 1}', "x.json"), "https://github.com/x")
            self.assertTrue(seen["url"].startswith("https://api.github.com/repos/kvncoliat01/claude-deck-reports/contents/reports/"))
            self.assertEqual(seen["method"], "PUT")
            with self.assertRaises(RuntimeError):
                self.p._upload_report("oops " + tok, "y.json")


class TestBuildVersion(unittest.TestCase):
    """A test build (1.0.21-test) shows its own version and never blocks the real release."""

    def test_order(self):
        sys.modules.pop("main", None)
        fake = types.ModuleType("decky")
        fake.DECKY_PLUGIN_DIR, fake.DECKY_USER_HOME, fake.DECKY_PLUGIN_SETTINGS_DIR = ROOT, tempfile.mkdtemp(), tempfile.mkdtemp()
        fake.logger = mock.Mock()
        sys.modules["decky"] = fake
        import main
        v = main._version_tuple
        self.assertLess(v("1.0.20"), v("1.0.21-test"))
        self.assertLess(v("1.0.21-test"), v("1.0.21"))
        self.assertLess(v("1.0.21-test"), v("1.0.22"))
        self.assertEqual(v("1.0.21"), (1, 0, 21, 0))
        self.assertLess(v("1.0.9"), v("1.0.10"))


class ApprovalWaitsForPanel(unittest.TestCase):
    """v1.0.21-test2: an approval that arrived with the panel open popped up nowhere (Kevin, 18:52Z)."""

    def test_frontend_pops_on_close_and_logs(self):
        src = open(os.path.join(ROOT, "src", "index.tsx")).read()
        self.assertIn('showWaitingAsks("panel closed")', src)
        self.assertIn("pop-up waits until it closes", src)
        self.assertIn('callable<[msg: string], boolean>("ui_log")', src)

    def test_game_page_does_not_count_as_a_view(self):
        """test3: the game's library page stays mounted behind the game and blocked every pop-up."""
        src = open(os.path.join(ROOT, "src", "index.tsx")).read()
        i = src.index("function AskOnGamePage")
        self.assertIn("useStore(false)", src[i:i + 400])
        self.assertIn("!inGame && viewers", src)
        self.assertIn("over-game card drawn", src)

    def test_backend_logs(self):
        src = open(os.path.join(ROOT, "main.py")).read()
        self.assertIn("async def ui_log", src)
        self.assertIn('"approval %s arrived', src)
        self.assertIn('"approval %s answered', src)


class ApprovalGuard(unittest.TestCase):
    """test13: a second Y1 + A meant for the previous card allowed the next one a second after it showed."""

    def test_ignored_right_after_the_card_appears(self):
        import time as _t
        fake = types.ModuleType("decky")
        fake.DECKY_PLUGIN_DIR, fake.DECKY_USER_HOME, fake.DECKY_PLUGIN_SETTINGS_DIR = ROOT, tempfile.mkdtemp(), tempfile.mkdtemp()
        fake.logger = mock.Mock()
        sys.modules["decky"] = fake
        sys.modules.pop("main", None)
        import main
        self.assertEqual(main.APPROVAL_GUARD_S, 1.5)
        p = main.Plugin.__new__(main.Plugin)
        p.approval_buttons = dt.ApprovalButtons()
        answered = []
        async def answer(rid, d, answers=None):
            answered.append((rid, d))
        p.answer = answer
        p.asks = {"r2": {"id": "r2", "kind": "tool", "ts": _t.time()}}
        asyncio.run(p._approval_keys(0x80, 0x200))   # 0 s after it appeared: ignored
        asyncio.run(p._approval_keys(0, 0))
        self.assertEqual(answered, [])
        p.asks["r2"]["ts"] = _t.time() - 2
        asyncio.run(p._approval_keys(0x80, 0x200))
        self.assertEqual(answered, [("r2", "allow")])

    def test_no_separate_hardware_check(self):
        """Kevin: Claude ran a Bash check of the hardware limit next to set_performance (an extra approval)."""
        main_src = open(os.path.join(ROOT, "main.py")).read()
        mcp_src = open(os.path.join(ROOT, "steam_mcp.py")).read()
        self.assertIn("Don't check it separately with Bash", main_src)
        self.assertIn("so don't check it separately with Bash", mcp_src)
        self.assertIn("game it applies to by name", main_src)
        self.assertIn("general profile", main_src)

    def test_cards_show_when_buttons_are_ready(self):
        src = open(os.path.join(ROOT, "src", "index.tsx")).read()
        self.assertIn("const APPROVAL_GUARD_MS = 1500;", src)
        self.assertEqual(src.count("useButtonsReady(ask)"), 2)


class UnloadAndContext(unittest.TestCase):
    def _plugin(self):
        fake = types.ModuleType("decky")
        fake.DECKY_PLUGIN_DIR, fake.DECKY_USER_HOME, fake.DECKY_PLUGIN_SETTINGS_DIR = ROOT, tempfile.mkdtemp(), tempfile.mkdtemp()
        fake.logger = mock.Mock()
        sent = []
        async def emit(*a):
            sent.append(a)
            await asyncio.sleep(3600)  # Decky no longer reads while it stops the plugin
        fake.emit = emit
        sys.modules["decky"] = fake
        sys.modules.pop("main", None)
        import main
        return main, fake, sent

    def test_unload_doesnt_wait_on_emits(self):
        main, fake, sent = self._plugin()
        p = main.Plugin.__new__(main.Plugin)
        p.input_block = dt.InputBlocker(None, ioctl=lambda *a: None, find=lambda: [])
        async def quick():
            return None
        async def kill(fast=False):
            await main.decky.emit("claude_status", False)  # what the reader does when Claude exits
        p.chords = types.SimpleNamespace(stop=quick)
        p.recorder = types.SimpleNamespace(cancel=quick, proc=None)
        p.speaker = types.SimpleNamespace(stop=quick, proc=None)
        p._kill = kill
        p.proc = None
        t = time.time()
        with mock.patch.object(main, "_exit_backstop"):
            asyncio.run(p._unload())
        self.assertLess(time.time() - t, 1.0)
        self.assertEqual(sent, [])

    def _run_unload(self, stall):
        """Runs _unload in a child Python with a real Claude stand-in that ignores SIGTERM."""
        import subprocess
        script = r"""
import asyncio, os, sys, tempfile, time, types
from unittest import mock
fake = types.ModuleType("decky")
fake.DECKY_PLUGIN_DIR, fake.DECKY_USER_HOME, fake.DECKY_PLUGIN_SETTINGS_DIR = sys.argv[1], tempfile.mkdtemp(), tempfile.mkdtemp()
fake.logger = mock.Mock()
fake.logger.info = lambda *a: print("LOG", a[0] % a[1:] if len(a) > 1 else a[0], flush=True)
async def emit(*a): pass
fake.emit = emit
sys.modules["decky"] = fake
sys.path.insert(0, sys.argv[1])
import main, deck_tools as dt
stall = sys.argv[2] == "stall"
async def go():
    p = main.Plugin.__new__(main.Plugin)
    p.proc = await asyncio.create_subprocess_exec("bash", "-c", "trap '' TERM; sleep 60", stdin=asyncio.subprocess.PIPE)
    print("KID", p.proc.pid, flush=True)
    p.stopping = False
    p.input_block = dt.InputBlocker(None, ioctl=lambda *a: None, find=lambda: [])
    async def stop():
        await asyncio.sleep(0)
        if stall:
            time.sleep(30)  # the loop stalls right after the first await
    async def quick(): return None
    p.chords = types.SimpleNamespace(stop=stop)
    p.recorder = types.SimpleNamespace(cancel=quick, proc=None)
    p.speaker = types.SimpleNamespace(stop=quick, proc=None)
    await p._unload()
    time.sleep(30)  # like Python waiting on a leftover thread
asyncio.run(go())
"""
        t = time.time()
        out = subprocess.run([sys.executable, "-c", script, ROOT, "stall" if stall else "ok"], capture_output=True, text=True, timeout=20).stdout
        took = time.time() - t
        kid = int(out.split("KID ")[1].split()[0])
        time.sleep(0.3)
        alive = os.path.exists(f"/proc/{kid}") and open(f"/proc/{kid}/stat").read().split()[2] != "Z"
        return out, took, alive

    def test_unload_backstop_with_claude_running(self):
        out, took, alive = self._run_unload(stall=False)
        self.assertLess(took, 4.5)
        self.assertIn("unload: ended by backstop", out)
        self.assertFalse(alive)

    def test_unload_backstop_when_the_loop_stalls(self):
        out, took, alive = self._run_unload(stall=True)
        self.assertLess(took, 4.5)
        self.assertIn("unload: ended by backstop", out)
        self.assertNotIn("unload: done", out)
        self.assertFalse(alive)

    def test_context_says_when_tdp_differs(self):
        main, fake, sent = self._plugin()
        p = main.Plugin.__new__(main.Plugin)
        with mock.patch.object(dt, "hw_tdp", return_value={"watts": 11}), mock.patch.object(dt, "battery", return_value=None):
            out = p._with_context("hi", {"Running game": "none", "_tdp": "15"})
            self.assertIn("TDP mismatch: Steam shows 15 W but the handheld applies 11 W", out)
            self.assertNotIn("_tdp", out)
            out = p._with_context("hi", {"Running game": "none", "_tdp": "11"})
            self.assertNotIn("mismatch", out)


class BlockGameInput(unittest.TestCase):
    """test4: the Y1 + A press also reached the game; the virtual gamepad is grabbed while the card is up."""

    def _sysfs(self, root, n, name, virtual, caps):
        real = os.path.join(root, "devices", "virtual" if virtual else "pci0", f"input{n}")
        os.makedirs(os.path.join(real, "capabilities"))
        open(os.path.join(real, "name"), "w").write(name + "\n")
        open(os.path.join(real, "capabilities", "key"), "w").write(caps + "\n")
        ev = os.path.join(root, "class", f"event{n}")
        os.makedirs(ev)
        os.symlink(real, os.path.join(ev, "device"))

    def test_finds_only_virtual_gamepads(self):
        root = tempfile.mkdtemp()
        pad = "7fdb000000000000 0 0 0 0"  # 64-bit words, BTN_SOUTH (0x130) is word 4 bit 48
        words = ["0"] * 5
        words[0] = format(1 << (0x130 - 256), "x")
        pad = " ".join(words)
        self._sysfs(root, 1, "Microsoft X-Box 360 pad 0", True, pad)
        self._sysfs(root, 2, "Lenovo Legion Go S", False, pad)
        self._sysfs(root, 3, "Steam Deck Keyboard", True, pad)
        self._sysfs(root, 4, "Some mouse", True, "70000 0 0 0 0")
        found = dt.find_virtual_gamepads(os.path.join(root, "class"))
        self.assertEqual(found, [("/dev/input/event1", "Microsoft X-Box 360 pad 0")])

    def test_has_key_32bit_words(self):
        words = ["0"] * 10
        words[0] = format(1 << (0x130 - 9 * 32), "x")
        self.assertTrue(dt._has_key(" ".join(words), 0x130))
        self.assertFalse(dt._has_key("0", 0x130))

    def test_hold_and_release(self):
        calls, logs = [], []
        r, w = os.pipe()
        os.close(w)
        path = f"/proc/self/fd/{r}"
        b = dt.InputBlocker(logs.append, ioctl=lambda fd, req, on: calls.append((req, on)), find=lambda: [(path, "pad")])
        self.assertIn("game input held: pad", b.hold())
        self.assertTrue(b.active)
        self.assertEqual(calls, [(dt.EVIOCGRAB, 1)])
        b.release("answered")
        self.assertFalse(b.active)
        self.assertEqual(calls[-1], (dt.EVIOCGRAB, 0))
        self.assertIn("released", logs[-1])
        os.close(r)

    def test_nothing_found_is_logged(self):
        b = dt.InputBlocker(None, ioctl=lambda *a: None, find=lambda: [])
        self.assertIn("no virtual gamepad found", b.hold())
        self.assertFalse(b.active)

    def test_frontend_holds_and_uses_store(self):
        src = open(os.path.join(ROOT, "src", "index.tsx")).read()
        self.assertIn('callable<[id: string, on: boolean], string>("hold_game_input")', src)
        self.assertIn("AddMinimumCompositionStateRequest(state)", src)
        self.assertIn("holdGameInput(id, false)", src)

    def test_menu_instead_of_notifications(self):
        """test8: no notifications while an approval waits (Kevin); the Quick Access menu shows it."""
        src = open(os.path.join(ROOT, "src", "index.tsx")).read()
        self.assertIn('if (overGame && ask.kind === "tool" && !compositionHook() && !panelAsk) openAskInMenu(ask, "new");', src)
        self.assertIn("&& !overGame) {", src)
        self.assertNotIn("startKeepAlive", src)
        self.assertIn("closeAskInMenu(id)", src)
        i = src.index("function PanelAsk")
        seg = src[i:i + 4000]
        self.assertIn('"data-cd-hint": "1"', seg)  # focus starts on the hint, not on Allow or Deny
        self.assertNotIn('autoFocus: true, "data-cd-deny"', seg)

    def test_unload_is_bounded(self):
        src = open(os.path.join(ROOT, "main.py")).read()
        i = src.index("async def _unload")
        self.assertIn("asyncio.wait_for(asyncio.gather(", src[i:i + 4000])
        self.assertIn("_exit_backstop(2.0,", src[i:i + 4000])


class DockyAndTdpRange(unittest.TestCase):
    def _home(self, enforce):
        home = tempfile.mkdtemp()
        os.makedirs(os.path.join(home, "homebrew", "plugins", "Docky"))
        json.dump({"name": "Docky", "publish": {"description": "TDP and fan control"}},
                  open(os.path.join(home, "homebrew", "plugins", "Docky", "plugin.json"), "w"))
        cfg = os.path.join(home, "docky.json")
        if enforce is not None:
            json.dump({"tdpEnforce": enforce, "tdp": 12}, open(cfg, "w"))
        return home, cfg

    def test_docky_not_in_charge_without_enforce(self):
        home, cfg = self._home(False)
        self.assertIsNone(dt.tdp_plugin_in_charge(1030300, home, cfg))
        self.assertIn("enforce is off", dt.tdp_plugins(1030300, home, cfg)[0]["note"])

    def test_docky_in_charge_with_enforce(self):
        home, cfg = self._home(True)
        self.assertEqual(dt.tdp_plugin_in_charge(1030300, home, cfg)["name"], "Docky")

    def test_docky_unreadable_still_asks(self):
        home, cfg = self._home(None)
        self.assertEqual(dt.tdp_plugin_in_charge(1030300, home, cfg)["name"], "Docky")

    def test_range_from_firmware_then_legion_default(self):
        base = tempfile.mkdtemp()
        a = os.path.join(base, "lenovo-wmi", "attributes", "ppt_pl1_spl")
        os.makedirs(a)
        for f, v in (("current_value", 33), ("min_value", 5), ("max_value", 33)):
            open(os.path.join(a, f), "w").write(f"{v}\n")
        self.assertEqual(dt.hw_tdp(base), {"watts": 33, "min": 5, "max": 33})
        self.assertEqual(dt.tdp_range("steam_deck", base), {"min": 5, "max": 33})
        self.assertEqual(dt.tdp_range("legion_go_s", tempfile.mkdtemp()), {"min": 5, "max": 33})
        self.assertIsNone(dt.tdp_range("steam_deck", tempfile.mkdtemp()))


class ApprovalByController(unittest.TestCase):
    """v1.0.21: over a game the pop-up showed but touches went to the game; Y1 + A / Y1 + B answer it."""

    def test_edges_and_needs_paddle(self):
        b = dt.ApprovalButtons()
        self.assertIsNone(b.step(0x80, 0))          # A alone: the game's
        self.assertIsNone(b.step(0, 0x200))         # Y1 alone
        self.assertEqual(b.step(0x80, 0x200), "allow")
        self.assertIsNone(b.step(0x80, 0x200))      # still held: once only
        self.assertIsNone(b.step(0, 0))
        self.assertEqual(b.step(0x20, 0x200), "deny")

    def test_held_before_card_does_not_answer(self):
        fake = types.ModuleType("decky")
        fake.DECKY_PLUGIN_DIR, fake.DECKY_USER_HOME, fake.DECKY_PLUGIN_SETTINGS_DIR = ROOT, tempfile.mkdtemp(), tempfile.mkdtemp()
        fake.logger = mock.Mock()
        async def emit(name, data=None):
            pass
        fake.emit = emit
        sys.modules["decky"] = fake
        sys.modules.pop("main", None)
        import main
        p = main.Plugin.__new__(main.Plugin)
        p.approval_buttons = dt.ApprovalButtons()
        p.asks = {}
        answered = []
        async def answer(rid, d, answers=None):
            answered.append((rid, d))
        p.answer = answer
        asyncio.run(p._approval_keys(0x80, 0x200))   # held with no card
        p.asks = {"r1": {"id": "r1", "kind": "tool", "ts": 1}, "q": {"id": "q", "kind": "question", "ts": 0}}  # long ago
        asyncio.run(p._approval_keys(0x80, 0x200))   # still held: no answer
        self.assertEqual(answered, [])
        asyncio.run(p._approval_keys(0, 0))
        asyncio.run(p._approval_keys(0x20, 0x200))
        self.assertEqual(answered, [("r1", "deny")])


class MicBadgeEvents(unittest.TestCase):
    """v1.0.13: the mic badge shows "Ready" the moment the combo is pressed, then "Listening"."""

    def setUp(self):
        fake = types.ModuleType("decky")
        fake.DECKY_PLUGIN_DIR, fake.DECKY_USER_HOME, fake.DECKY_PLUGIN_SETTINGS_DIR = ROOT, tempfile.mkdtemp(), tempfile.mkdtemp()
        fake.logger = mock.Mock()
        self.events = []
        async def emit(name, data=None):
            self.events.append((name, data))
        fake.emit = emit
        sys.modules["decky"] = fake
        sys.modules.pop("main", None)
        import main
        self.main = main

    def plugin(self):
        p = self.main.Plugin.__new__(self.main.Plugin)
        p.caption_up, p.ptt_t0, p.ptt_role, p.ptt_shot = False, 0, "ask", None
        p.speaker = mock.Mock(active=False)
        p.recorder = mock.Mock(active=False, start=mock.AsyncMock(), stop=mock.AsyncMock(return_value="hi"), cancel=mock.AsyncMock())
        p.voice_available = mock.AsyncMock(return_value=True)
        p.stop_speaking = mock.AsyncMock()
        return p

    def test_hold_emits_ready_then_listening(self):
        import asyncio
        p = self.plugin()
        with mock.patch.object(self.main.deck_tools, "screenshot", mock.AsyncMock(return_value=None)):
            asyncio.run(self.main.Plugin._ptt_down(p, "ask"))
        phases = [d["phase"] for n, d in self.events if n == "claude_ptt"]
        self.assertEqual(phases, ["ready", "listening"])
        self.assertEqual(self.events[0][1]["role"], "ask")

    def test_dictate_and_tap(self):
        import asyncio
        p = self.plugin()
        asyncio.run(self.main.Plugin._ptt_down(p, "dictate"))
        self.assertEqual([d["phase"] for n, d in self.events], ["ready", "dictating"])
        self.events.clear()
        p = self.plugin()
        async def tap():
            t = asyncio.create_task(self.main.Plugin._ptt_down(p, "ask"))
            await asyncio.sleep(0.05)
            await self.main.Plugin._ptt_up(p, "ask")
            await t
        asyncio.run(tap())
        self.assertEqual([d["phase"] for n, d in self.events], ["ready", "dismiss"])


class Battery(unittest.TestCase):
    def test_finds_system_battery(self):
        tmp = tempfile.mkdtemp()
        for name, files in {"ADP1": {"type": "Mains"},
                            "hid-headset-battery": {"type": "Battery", "scope": "Device", "capacity": "80", "status": "Discharging"},
                            "BAT0": {"type": "Battery", "capacity": "19", "status": "Discharging"}}.items():
            os.makedirs(os.path.join(tmp, name))
            for k, v in files.items():
                with open(os.path.join(tmp, name, k), "w") as f:
                    f.write(v + "\n")
        self.assertEqual(dt.battery(tmp), "19% (discharging)")
        self.assertIsNone(dt.battery(tempfile.mkdtemp()))


class Prompt(unittest.TestCase):
    def test_go_s_prompt_has_no_deck(self):
        fake = types.ModuleType("decky")
        fake.DECKY_PLUGIN_DIR, fake.DECKY_USER_HOME, fake.DECKY_PLUGIN_SETTINGS_DIR = ROOT, tempfile.mkdtemp(), tempfile.mkdtemp()
        fake.logger = mock.Mock()
        sys.modules["decky"] = fake
        sys.modules.pop("main", None)
        import main
        with mock.patch.object(dt, "_device", "legion_go_s"):
            text = main._system_prompt()
        body = text.split("\n- This handheld is a Lenovo")[0]
        self.assertNotRegex(body, r"\bDeck\b")
        self.assertIn("Legion Go S", text)
        with mock.patch.object(dt, "_device", "steam_deck"):
            self.assertEqual(main._system_prompt(), main.SYSTEM_PROMPT)


class Watcher(unittest.TestCase):
    def test_chord_fires_on_go_s(self):
        events = []

        async def down(r):
            events.append(("down", r))

        async def up(r):
            events.append(("up", r))

        async def go():
            w = dt.ChordWatcher(down, up)
            w.pad = dt.Pad("legion_go_s", "/dev/null", dt._go_s_decode)
            w.bindings = {"ask": "l4r4", "dictate": "l4view"}
            await w._report(gos_report(b2=0x01))  # Y1 alone: nothing
            await w._report(gos_report(b2=0x03))  # Y1 + Y2: ask
            await w._report(gos_report())
            await w._report(gos_report(b2=0x41))  # Y1 + View: dictate
            await w._report(gos_report())
            return w

        w = asyncio.run(go())
        self.assertEqual(events, [("down", "ask"), ("up", "ask"), ("down", "dictate"), ("up", "dictate")])
        with mock.patch.object(dt, "_device", "legion_go_s"):
            self.assertEqual(w.debug()["controller"], "legion_go_s")


def pw_dump(headset_mic=False, a2dp_only=False):
    objs = [{"id": 40, "type": "PipeWire:Interface:Node",
             "info": {"props": {"media.class": "Audio/Source", "node.name": "alsa_input.pci-0000_c4_00.6.analog-stereo"}}}]
    profiles = [{"index": 0, "name": "off", "available": "yes"}, {"index": 1, "name": "a2dp-sink", "available": "yes"}]
    if not a2dp_only:
        profiles += [{"index": 2, "name": "headset-head-unit-cvsd", "available": "yes"},
                     {"index": 3, "name": "headset-head-unit", "available": "yes"}]
    objs.append({"id": 77, "type": "PipeWire:Interface:Device",
                 "info": {"props": {"device.api": "bluez5", "device.description": "My Buds"},
                          "params": {"EnumProfile": profiles, "Profile": [{"index": 3 if headset_mic else 1}]}}})
    if headset_mic:
        objs.append({"id": 90, "type": "PipeWire:Interface:Node",
                     "info": {"props": {"media.class": "Audio/Source", "device.api": "bluez5",
                                        "node.name": "bluez_input.AA_BB.0"}}})
    return objs


class Mic(unittest.TestCase):
    def test_pick(self):
        self.assertIsNone(dt.bt_source(pw_dump()))
        self.assertEqual(dt.bt_source(pw_dump(headset_mic=True)), "bluez_input.AA_BB.0")
        self.assertEqual(dt.bt_headset_profile(pw_dump()), (77, 3, 1))
        self.assertIsNone(dt.bt_headset_profile(pw_dump(a2dp_only=True)))

    def run_pick(self, states, mic="auto"):
        calls = []
        it = iter(states)
        last = [states[-1]]

        async def objs():
            try:
                last[0] = next(it)
            except StopIteration:
                pass
            return last[0]

        async def run(*a, **k):
            calls.append(a)
            return 0, "", ""

        r = dt.Recorder()
        r.mic = mic
        with mock.patch.object(dt, "pw_objects", objs), mock.patch.object(dt, "_run", run), \
                mock.patch.object(dt.asyncio, "sleep", mock.AsyncMock()):
            src = asyncio.run(r._pick_source())
            restore = r.restore
            asyncio.run(r._restore())
        return src, restore, calls

    def test_switches_profile_and_back(self):
        src, restore, calls = self.run_pick([pw_dump(), pw_dump(headset_mic=True)])
        self.assertEqual(src, "bluez_input.AA_BB.0")
        self.assertEqual(restore, (77, 1))
        self.assertEqual(calls, [("wpctl", "set-profile", "77", "3"), ("wpctl", "set-profile", "77", "1")])

    def test_no_headset_uses_default(self):
        objs = [o for o in pw_dump() if o["id"] != 77]
        src, restore, calls = self.run_pick([objs])
        self.assertIsNone(src)
        self.assertEqual(calls, [])

    def test_headset_mic_never_appears(self):
        src, restore, calls = self.run_pick([pw_dump()])
        self.assertIsNone(src)  # falls back to the built-in mic and switches the headset back
        self.assertEqual(calls[-1], ("wpctl", "set-profile", "77", "1"))

    def test_builtin_only(self):
        src, _, calls = self.run_pick([pw_dump(headset_mic=True)], mic="builtin")
        self.assertIsNone(src)
        self.assertEqual(calls, [])


class Update(unittest.TestCase):
    def setUp(self):
        fake = types.ModuleType("decky")
        fake.DECKY_PLUGIN_DIR = ROOT
        fake.DECKY_USER_HOME = tempfile.mkdtemp()
        fake.DECKY_PLUGIN_SETTINGS_DIR = tempfile.mkdtemp()
        fake.logger = mock.Mock()
        sys.modules["decky"] = fake
        sys.modules.pop("main", None)
        import main
        self.main = main

    def zip_file(self, name="Claude", folder="claude-deck"):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr(f"{folder}/plugin.json", json.dumps({"name": name}))
            z.writestr(f"{folder}/main.py", "")
        path = os.path.join(tempfile.mkdtemp(), "claude-deck.zip")
        with open(path, "wb") as f:
            f.write(buf.getvalue())
        return path

    def test_versions(self):
        v = self.main._version_tuple
        self.assertGreater(v("1.0.1"), v("1.0.0"))
        self.assertGreater(v("v1.1.0"), v("0.9.1"))

    def test_fetch_checks_zip(self):
        path, digest = self.main._fetch_update("file://" + self.zip_file())
        self.assertTrue(path.endswith("claude-deck.zip") and len(digest) == 64)
        with self.assertRaises(RuntimeError):
            self.main._fetch_update("file://" + self.zip_file(name="Other"))
        with self.assertRaises(RuntimeError):
            self.main._fetch_update("file://" + self.zip_file(folder="else"))

    def test_update_flow(self):
        p = self.main.Plugin()
        folder = {"latest": "9.0.0", "url": self.main.UPDATES_RAW + "claude-deck-9.0.0.zip", "sha256": "0" * 64, "notes": "n"}
        with mock.patch.object(self.main.Plugin, "_folder_update", lambda self: folder), \
                mock.patch.object(self.main.Plugin, "_release_update", mock.Mock(side_effect=RuntimeError("404"))):
            u = asyncio.run(p.check_update())
        self.assertTrue(u["update"])
        self.assertEqual(u["latest"], "9.0.0")
        with mock.patch.object(self.main, "_fetch_update", lambda url: ("/tmp/x.zip", "1" * 64)):
            r = asyncio.run(p.download_update())
        self.assertIn("checksum", r["error"])  # a mismatched download is never offered to Decky
        p.update_offer["sha256"] = "1" * 64
        with mock.patch.object(self.main, "_fetch_update", lambda url: ("/tmp/x.zip", "1" * 64)):
            r = asyncio.run(p.download_update())
        self.assertEqual(r["path"], "file:///tmp/x.zip")
        p.update_offer["url"] = "https://example.com/evil.zip"
        self.assertIn("error", asyncio.run(p.download_update()))

    def test_install_without_offer_rechecks(self):
        p = self.main.Plugin()
        cur = p._plugin_version()
        with mock.patch.object(self.main.Plugin, "_folder_update", lambda self: {"latest": cur, "url": "f", "sha256": None, "notes": ""}), \
                mock.patch.object(self.main.Plugin, "_release_update", mock.Mock(side_effect=RuntimeError("404"))):
            r = asyncio.run(p.download_update())
        self.assertTrue(r["up_to_date"])
        self.assertEqual(r["current"], cur)

    def test_newest_of_folder_and_release(self):
        p = self.main.Plugin()
        folder = {"latest": "1.0.1", "url": "f", "sha256": None, "notes": ""}
        rel = {"latest": "1.2.0", "url": "r", "sha256": None, "notes": ""}
        with mock.patch.object(self.main.Plugin, "_folder_update", lambda self: folder), \
                mock.patch.object(self.main.Plugin, "_release_update", lambda self: rel):
            self.assertEqual(asyncio.run(p.check_update())["latest"], "1.2.0")

    def test_up_to_date(self):
        p = self.main.Plugin()
        cur = p._plugin_version()
        with mock.patch.object(self.main.Plugin, "_folder_update", lambda self: {"latest": cur, "url": "f", "sha256": None, "notes": ""}), \
                mock.patch.object(self.main.Plugin, "_release_update", mock.Mock(side_effect=RuntimeError("404"))):
            self.assertFalse(asyncio.run(p.check_update())["update"])

    def test_zip_name_rule(self):
        self.assertTrue(self.main.UPDATE_ZIP_RE.match("claude-deck-1.0.1.zip"))
        self.assertFalse(self.main.UPDATE_ZIP_RE.match("updates/claude-deck-1.0.1.zip"))
        self.assertFalse(self.main.UPDATE_ZIP_RE.match("../x.zip"))


class SignOut(Update):
    def test_sign_out(self):
        p = self.main.Plugin()
        p.usage, p.info, p.remote_url = {"unifiedWindows": {"five_hour": 0.4}}, {"account": "x"}, "https://x"
        p.session_id, p.history, p.mode, p.model, p.theme, p.voice = None, [], "ask", "default", "claude", "voice"
        p.ptt, p.dictate, p.chats, p.chat_meta, p.game_threads, p.mic, p.popup = "l4r4", "l4view", {}, {}, True, "auto", None
        os.makedirs(os.path.dirname(self.main.OAUTH_TOKEN_FILE), exist_ok=True)
        with open(self.main.OAUTH_TOKEN_FILE, "w") as f:
            f.write("tok")
        calls, events = [], []

        async def cmd(*a, **k):
            calls.append(a)
            return 0, ""

        async def emit(*a):
            events.append(a)

        async def nothing(*a, **k):
            return None

        self.main.decky.emit = emit
        with mock.patch.object(p, "_cmd", cmd), mock.patch.object(p, "_kill", nothing), \
                mock.patch.object(p, "_login_cancel", nothing), \
                mock.patch.object(p, "setup_status", mock.AsyncMock(return_value={"signed_in": False})), \
                mock.patch.object(self.main.os.path, "exists", lambda path: True if path == self.main.CLAUDE else os.path.lexists(path)):
            r = asyncio.run(p.sign_out())
        self.assertTrue(r["ok"])
        self.assertEqual(calls, [(self.main.CLAUDE, "auth", "logout")])
        self.assertFalse(os.path.exists(self.main.OAUTH_TOKEN_FILE))
        self.assertEqual(events, [("claude_usage", None), ("claude_auth", {"signed_in": False})])
        self.assertIsNone(p.usage)
        self.assertIsNone(p.remote_url)
        with open(self.main.STATE_FILE) as f:
            self.assertIsNone(json.load(f)["usage"])  # stays cleared after a reload


class CodeDropPage(Update):
    def test_one_code_then_closed(self):
        import urllib.request
        import urllib.error
        got = []

        async def submit(code):
            got.append(code)
            return {"ok": True}

        async def emit(*a):
            pass

        self.main.decky.emit = emit

        async def go():
            d = self.main.CodeDrop(submit)
            with mock.patch.object(self.main, "_lan_ip", lambda: "127.0.0.1"):
                url = await d.start()
            base = url.rsplit("/", 1)[0]

            def req(u, data=None):
                try:
                    with urllib.request.urlopen(u, data=data, timeout=5) as r:
                        return r.status, r.read().decode()
                except urllib.error.HTTPError as e:
                    return e.code, ""
            loop = asyncio.get_running_loop()
            wrong = await loop.run_in_executor(None, req, base + "/nope")
            page = await loop.run_in_executor(None, req, url)
            sent = await loop.run_in_executor(None, req, url, b"code=abc%23123")
            await asyncio.sleep(0.05)
            closed = d.server is None
            return wrong, page, sent, closed

        wrong, page, sent, closed = asyncio.run(go())
        self.assertEqual(wrong[0], 404)
        self.assertEqual(page[0], 200)
        self.assertIn("Paste the code", page[1])
        self.assertIn("Signed in", sent[1])
        self.assertEqual(got, ["abc#123"])
        self.assertTrue(closed)

    def test_guessing_closes_it(self):
        async def go():
            d = self.main.CodeDrop(None)
            with mock.patch.object(self.main, "_lan_ip", lambda: "127.0.0.1"):
                url = await d.start()
            base = url.rsplit("/", 1)[0]
            import urllib.request
            for i in range(5):
                try:
                    await asyncio.get_running_loop().run_in_executor(None, lambda: urllib.request.urlopen(base + f"/x{i}", timeout=5))
                except Exception:
                    pass
            await asyncio.sleep(0.05)
            return d.server

        self.assertIsNone(asyncio.run(go()))


class GameChatNames(Update):
    def plugin(self, chats=None):
        p = self.main.Plugin()
        p.chats, p.chat_meta, p.session_id = dict(chats or {}), {}, "cur"
        return p

    def test_named_after_game(self):
        p = self.plugin()
        p._note_chat("where do I go next?", {"Running game": "Path of Exile 2 (appid 2694490)"})
        self.assertEqual(p.chat_meta["title"], "Path of Exile 2")

    def test_second_chat_gets_suffix(self):
        p = self.plugin({"old": {"title": "Path of Exile 2", "appid": 2694490}})
        p._note_chat("hi", {"Running game": "Path of Exile 2 (appid 2694490)"})
        self.assertEqual(p.chat_meta["title"], "Path of Exile 2 (2)")

    def test_no_game_keeps_question(self):
        p = self.plugin()
        p._note_chat("how much storage is left?", {})
        self.assertEqual(p.chat_meta["title"], "how much storage is left?")


if __name__ == "__main__":
    unittest.main()
