"""Screen capture, voice transcription and Deck status, shared by main.py and steam_mcp.py.

Plain stdlib (no decky import) so the MCP server can use it too.
"""
import asyncio
import glob
import os
import re
import shutil
import time

# Decky sets DECKY_USER_HOME for the plugin; SteamOS (Steam Deck and Legion Go S alike) uses "deck".
HOME = os.environ.get("DECKY_USER_HOME") or os.path.expanduser("~deck")
CACHE = os.path.join(HOME, ".cache/claude-deck")
SHOTS = os.path.join(CACHE, "shots")
WHISPER_DIR = os.path.join(HOME, ".local/share/claude-deck/whisper")
WHISPER_BIN = os.path.join(WHISPER_DIR, "whisper-cli")
WHISPER_MODEL = os.path.join(WHISPER_DIR, "ggml-base.en.bin")
PIPER_DIR = os.path.join(HOME, ".local/share/claude-deck/piper")
PIPER_BIN = os.path.join(PIPER_DIR, "piper")
PIPER_VOICE = os.path.join(PIPER_DIR, "en_US-lessac-medium.onnx")
KEEP_SHOTS = 10


def clean_env():
    uid = os.getuid()
    env = {k: v for k, v in os.environ.items() if k not in ("LD_LIBRARY_PATH", "PYTHONHOME", "PYTHONPATH")}
    env.update({
        "HOME": HOME,
        "PATH": f"{HOME}/.local/bin:/usr/local/bin:/usr/bin:/bin",
        "XDG_RUNTIME_DIR": f"/run/user/{uid}",
        "DBUS_SESSION_BUS_ADDRESS": f"unix:path=/run/user/{uid}/bus",
    })
    return env


async def _run(*args, env=None, timeout=30):
    p = await asyncio.create_subprocess_exec(
        *args, env=env or clean_env(), stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    try:
        out, err = await asyncio.wait_for(p.communicate(), timeout)
    except asyncio.TimeoutError:
        p.kill()
        raise RuntimeError(f"{os.path.basename(args[0])} timed out")
    return p.returncode, out.decode(errors="replace"), err.decode(errors="replace")


def game_mode():
    """True when gamescope (Game Mode) is the compositor."""
    for pid in filter(str.isdigit, os.listdir("/proc")):
        try:
            if open(f"/proc/{pid}/comm").read().startswith("gamescope"):
                return True
        except OSError:
            pass
    return False


# --- screenshots -------------------------------------------------------------------

def _xprop(*args, timeout=5):
    import subprocess
    env = clean_env() | {"DISPLAY": ":0"}
    return subprocess.run(["xprop", "-root", *args], env=env, capture_output=True, text=True, timeout=timeout)


def gamescope_fps_limit():
    """gamescope's frame limiter for the game (the GAMESCOPE_FPS_LIMIT root property): the FPS cap
    the game actually gets. 0 = no cap. None when gamescope isn't reachable (not in Game Mode)."""
    if not game_mode():
        return None
    try:
        r = _xprop("GAMESCOPE_FPS_LIMIT")
    except (OSError, ValueError):
        return None
    m = re.search(r"=\s*(\d+)", r.stdout or "")
    if m:
        return int(m.group(1))
    return 0 if r.returncode == 0 and "not found" in (r.stdout + r.stderr) else None


# --- the Quick Access FPS slider --------------------------------------------------------------------
# The slider's number lives in a Steam setting Claude can't see by name on every SteamOS build (on the
# Legion Go S it isn't per_app.fps_limit). So Claude learns it once: while the user moves the slider to
# a known number, the frontend records the settings update Steam sends (SteamClient.System.Perf.
# UpdateSettings, base64 protobuf). The field holding that number is found here, and the same message
# with a new number is sent later, so the slider shows what Claude set.
FPS_SLIDER_FILE = os.path.join(HOME, ".local/share/claude-deck/fps-slider.json")


def _varint(buf, i):
    shift = result = 0
    while True:
        if i >= len(buf):
            raise ValueError("truncated varint")
        b = buf[i]
        i += 1
        result |= (b & 0x7F) << shift
        if not b & 0x80:
            return result, i
        shift += 7
        if shift > 70:
            raise ValueError("bad varint")


def pb_decode(buf, depth=0):
    """A protobuf message as [field, wire type, value] items; length-delimited values that parse as
    messages become nested lists (a best guess, as with any schema-less decode)."""
    out, i = [], 0
    while i < len(buf):
        key, i = _varint(buf, i)
        field, wt = key >> 3, key & 7
        if field == 0:
            raise ValueError("field 0")
        if wt == 0:
            v, i = _varint(buf, i)
        elif wt == 1:
            v, i = bytes(buf[i:i + 8]), i + 8
        elif wt == 5:
            v, i = bytes(buf[i:i + 4]), i + 4
        elif wt == 2:
            n, i = _varint(buf, i)
            raw = bytes(buf[i:i + n])
            if len(raw) != n:
                raise ValueError("truncated")
            i += n
            v = raw
            if raw and depth < 6:
                try:
                    v = pb_decode(raw, depth + 1)
                except ValueError:
                    v = raw
        else:
            raise ValueError(f"wire type {wt}")
        if i > len(buf):
            raise ValueError("truncated")
        out.append([field, wt, v])
    return out


def _enc_varint(n):
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        out.append(b | (0x80 if n else 0))
        if not n:
            return bytes(out)


def pb_encode(items):
    out = bytearray()
    for field, wt, v in items:
        out += _enc_varint(field << 3 | wt)
        if wt == 0:
            out += _enc_varint(v)
        elif wt == 2:
            raw = pb_encode(v) if isinstance(v, list) else v
            out += _enc_varint(len(raw)) + raw
        else:
            out += v
    return bytes(out)


def pb_find(items, target, path=()):
    """Paths (field numbers, nested) to varint or float32 values equal to `target`."""
    import struct
    hits = []
    for field, wt, v in items:
        p = path + (field,)
        if wt == 0 and v == target:
            hits.append(("varint", p))
        elif wt == 5 and abs(struct.unpack("<f", v)[0] - target) < 0.01:
            hits.append(("float", p))
        elif wt == 2 and isinstance(v, list):
            hits += pb_find(v, target, p)
    return hits


def pb_set(items, path, kind, value):
    import struct
    for item in items:
        if item[0] != path[0]:
            continue
        if len(path) == 1:
            item[2] = int(value) if kind == "varint" else struct.pack("<f", float(value))
            return True
        if item[1] == 2 and isinstance(item[2], list) and pb_set(item[2], path[1:], kind, value):
            return True
    return False


def learn_fps_slider(messages, target, save=True):
    """From settings updates recorded while the slider was moved to `target`, find the field that
    holds the slider's number and save the message as a template. Returns what was learned."""
    import base64, json
    found = None
    for b64 in reversed([m for m in messages if m]):
        try:
            raw = base64.b64decode(b64)
            items = pb_decode(raw)
            if pb_encode(items) != raw:
                continue  # wouldn't rebuild byte for byte: don't replay it
        except (ValueError, TypeError):
            continue
        hits = pb_find(items, int(target))
        if hits:
            kind, path = hits[-1]
            found = {"template": b64, "path": list(path), "kind": kind, "learned_with": int(target),
                     "candidates": len(hits), "time": time.strftime("%Y-%m-%d %H:%M:%S")}
            break
    if not found:
        raise ValueError(f"None of the {len(messages)} settings updates Steam sent held {target}. "
                         f"Set the slider to exactly {target} while learning.")
    if save:
        os.makedirs(os.path.dirname(FPS_SLIDER_FILE), exist_ok=True)
        with open(FPS_SLIDER_FILE, "w") as f:
            json.dump(found, f)
    return found


TEACH_LOG_FILE = os.path.join(HOME, ".local/share/claude-deck/teach-slider.json")
FPS_WORDS = re.compile(r"fps|frame", re.I)


def _nums(args):
    return [(i, a) for i, a in enumerate(args) if isinstance(a, (int, float)) and not isinstance(a, bool)]


def learn_fps_slider_obs(obs, target=43):
    import base64
    """v1.0.16: learn from everything seen on every Steam page while the user moved the Quick Access
    frame-limit slider (calls, settings updates, store state), whatever number they settled on."""
    import json
    os.makedirs(os.path.dirname(TEACH_LOG_FILE), exist_ok=True)
    with open(TEACH_LOG_FILE, "w") as f:
        json.dump(obs, f, default=str)
    pages = obs.get("pages") or []
    # v1.0.20: on the Legion Go S (Kevin's 13:22 report) the slider saves through
    # SteamClient.Settings.SetSetting with a one-field settings message holding the frame limit
    # (field 21002 = 63 when he set 63). That's the way to move the slider: learn it first.
    setting = None
    for pg in pages:
        for c in pg.get("calls") or []:
            if c.get("on") != "SteamClient.Settings" or c.get("method") != "SetSetting":
                continue
            arg = (c.get("args") or [None])[0]
            if not isinstance(arg, str):
                continue
            try:
                raw = base64.b64decode(arg)
                items = pb_decode(raw)
                if pb_encode(items) != raw:
                    continue
            except (ValueError, TypeError):
                continue
            nums = [(f, v) for f, wt, v in items if wt == 0 and isinstance(v, int) and 5 <= v <= 240]
            if len(items) == 1 and nums:
                setting = {"template": arg, "path": [nums[0][0]], "kind": "varint", "value": nums[0][1],
                           "page": pg.get("page")}
    # The number the slider ended on: the setting's number, then a changed fps/frame store field, then an
    # fps/frame call's number.
    value = setting["value"] if setting else None
    for pg in pages:
        for k, v in (pg.get("changes") or {}).items():
            if FPS_WORDS.search(k.split(".")[-1]) and isinstance(v, (int, float)) and not isinstance(v, bool) and 5 <= v <= 240:
                value = v
    slider_seen = None
    for pg in pages:
        before = {x.get("label"): x.get("value") for x in pg.get("sliders_before") or []}
        for x in pg.get("sliders_after") or []:
            if FPS_WORDS.search(x.get("label") or "") and x.get("value") is not None and before.get(x.get("label")) != x.get("value"):
                slider_seen = x.get("value")
    if value is None and slider_seen is not None and 5 <= slider_seen <= 240:
        value = int(slider_seen)
    if value is None:
        for pg in pages:
            for c in pg.get("calls") or []:
                if FPS_WORDS.search(c.get("method", "")) and not re.search(r"enabl", c.get("method", ""), re.I):
                    for _, n in _nums(c.get("args") or []):
                        if 5 <= n <= 240:
                            value = n
    if value is None:
        value = int(target)
    found = {"version": 2, "learned_with": value, "time": time.strftime("%Y-%m-%d %H:%M:%S")}
    if setting:
        found["setting"] = {k: setting[k] for k in ("template", "path", "kind")}
        found["page"] = setting["page"]
    # v1.0.17: on the Legion Go S the store's setters can't be wrapped (they're bound and read-only),
    # so the slider's call isn't seen, but its effect on the store's state is. A changed frame-limit
    # field in the state means the store's own setter is the way to move the slider.
    state_field = None
    for pg in pages:
        for k, v in (pg.get("changes") or {}).items():
            leaf = k.split(".")[-1]
            if v == value and leaf in ("fps_limit", "fps_limit_external") and pg.get("store"):
                state_field = (pg.get("page"), k)
    for pg in pages:
        for c in pg.get("calls") or []:
            m = c.get("method", "")
            if not FPS_WORDS.search(m):
                continue
            if re.search(r"enabl", m, re.I):
                if any(a is True for a in c.get("args") or []):
                    found["enable"] = {"on": c["on"], "method": m, "args": c["args"]}
                continue
            idx = [i for i, n in _nums(c.get("args") or []) if n == value]
            if idx and (c.get("on") == "SystemPerfStore" or "call" not in found):
                found["call"] = {"on": c["on"], "method": m, "args": c["args"], "index": idx[-1]}
                found["page"] = pg.get("page")
        if "call" not in found and slider_seen is not None:
            for c in pg.get("calls") or []:
                idx = [i for i, n in _nums(c.get("args") or []) if n == value]
                if idx and str(c.get("on", "")).startswith("SteamClient."):
                    found["call"] = {"on": c["on"], "method": c["method"], "args": c["args"], "index": idx[-1]}
                    found["page"] = pg.get("page")
        for k, v in (pg.get("changes") or {}).items():
            if v == value and FPS_WORDS.search(k.split(".")[-1]):
                found["field"] = k
                found.setdefault("page", pg.get("page"))
    if state_field and "call" not in found:
        found["call"] = {"on": "SystemPerfStore", "method": "SetFPSLimit", "args": [False, value], "index": 1}
        found["enable"] = {"on": "SystemPerfStore", "method": "SetFPSLimitEnabled", "args": [True]}
        found["page"], found["field"] = state_field
        found["from_state"] = True
    msgs = [m for pg in pages for m in pg.get("msgs") or []]
    try:
        legacy = learn_fps_slider(msgs, value, save=False) if msgs else None
    except ValueError:
        legacy = None
    if legacy:
        found.update({k: legacy[k] for k in ("template", "path", "kind")})
        found.setdefault("page", next((pg.get("page") for pg in pages if pg.get("msgs")), None))
    if not any(k in found for k in ("setting", "call", "template", "field")):
        calls = sum(len(pg.get("calls") or []) for pg in pages)
        changes = sum(len(pg.get("changes") or {}) for pg in pages)
        notices = sum(pg.get("notices") or 0 for pg in pages)
        raise ValueError(
            f"I watched {len(pages)} Steam page(s) for 30 seconds and saw no frame-limit change "
            f"(Steam sent {notices} state update(s){', the slider showed ' + str(slider_seen) if slider_seen is not None else ''}) "
            f"({calls} performance calls, {len(msgs)} settings updates, {changes} changed settings). "
            "Start a game first, then tap Teach and move the Framerate Limit slider in Quick Access > Performance.")
    with open(FPS_SLIDER_FILE, "w") as f:
        json.dump(found, f)
    return found


def fps_slider_plan(fps):
    """What to replay so the Quick Access slider shows `fps`, from what was learned; None if nothing."""
    import json
    try:
        with open(FPS_SLIDER_FILE) as f:
            learned = json.load(f)
    except (OSError, ValueError):
        return None
    plan = {"page": learned.get("page"), "field": learned.get("field")}
    st = learned.get("setting")
    if st:
        import base64
        try:
            items = pb_decode(base64.b64decode(st["template"]))
            if pb_set(items, st["path"], st.get("kind", "varint"), int(fps)):
                plan["setting_b64"] = base64.b64encode(pb_encode(items)).decode()
        except (ValueError, TypeError, KeyError):
            pass
    c = learned.get("call")
    if c and isinstance(c.get("index"), int) and c["index"] < len(c.get("args") or []):
        args = list(c["args"])
        args[c["index"]] = int(fps)
        plan["call"] = {"on": c["on"], "method": c["method"], "args": args}
        if learned.get("enable"):
            plan["enable"] = learned["enable"]
    b64 = fps_slider_message(fps)
    if b64:
        plan["b64"] = b64
    return plan if any(plan.get(k) for k in ("setting_b64", "call", "b64", "field")) else None


CHANGES_FILE = os.path.join(HOME, ".local/share/claude-deck/perf-changes.jsonl")
REPORT_FILE = os.path.join(HOME, ".local/share/claude-deck/report.json")
PERF_CHECK_FILE = os.path.join(HOME, ".local/share/claude-deck/perf-check.json")
KEEP_CHANGES = 200


def log_perf_change(entry):
    """Append one performance change to the change log, keeping the newest KEEP_CHANGES."""
    import json
    os.makedirs(os.path.dirname(CHANGES_FILE), exist_ok=True)
    try:
        with open(CHANGES_FILE) as f:
            lines = f.read().splitlines()
    except OSError:
        lines = []
    lines.append(json.dumps(entry, default=str))
    with open(CHANGES_FILE, "w") as f:
        f.write("\n".join(lines[-KEEP_CHANGES:]) + "\n")


_SECRET_KEY = re.compile(r"token|secret|password|passwd|cookie|auth|session|api.?key|credential|email|account_?name|persona", re.I)
_SECRET_TEXT = [
    (re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+"), "[email]"),
    (re.compile(r"(sk-an[t]|gh[p]_|github_pa[t]_|gh[o]_|xox[abp]-)[\w-]+"), "[token]"),
    (re.compile(r"\b7656119\d{10}\b"), "[steam id]"),
    (re.compile(r"(?i)bearer\s+[\w.-]+"), "[token]"),
]


def scrub(x, key=""):
    """Drop tokens and personal details from anything going into a report."""
    if key and _SECRET_KEY.search(str(key)):
        return "[removed]"
    if isinstance(x, dict):
        return {k: scrub(v, k) for k, v in x.items()}
    if isinstance(x, list):
        return [scrub(v) for v in x]
    if isinstance(x, str):
        for r, rep in _SECRET_TEXT:
            x = r.sub(rep, x)
        return x
    return x


def _state_numbers(states):
    """Small numbers (10 to 240) in Steam's performance state updates, by protobuf path: where the
    frame limit sits in the state when the store's own fields don't show it."""
    import base64
    out = []
    for b64 in states[-5:]:
        try:
            items = pb_decode(base64.b64decode(b64))
        except (ValueError, TypeError):
            continue
        found = {}
        def walk(its, path):
            for f, wt, v in its:
                if wt == 0 and isinstance(v, int) and 10 <= v <= 240:
                    found[".".join(map(str, path + [f]))] = v
                elif wt == 2 and isinstance(v, list):
                    walk(v, path + [f])
        walk(items, [])
        out.append(found)
    return out


def build_report(version="", limit=30):
    """Settings > Send report: recent performance changes, the latest performance check, the FPS
    slider teaching. Nothing is uploaded; the user copies it. Saved to REPORT_FILE too."""
    import json
    def load(path):
        try:
            with open(path) as f:
                return json.load(f)
        except (OSError, ValueError):
            return None
    changes = []
    try:
        with open(CHANGES_FILE) as f:
            for line in f.read().splitlines()[-limit:]:
                try:
                    changes.append(json.loads(line))
                except ValueError:
                    pass
    except OSError:
        pass
    teach = load(TEACH_LOG_FILE)
    if teach:
        teach = {"tabs": teach.get("tabs"), "gamescope": teach.get("gamescope"),
                 "pages": [{"page": p.get("page"), "calls": (p.get("calls") or [])[-15:], "changes": p.get("changes"),
                            "was": p.get("was"), "settings_updates": len(p.get("msgs") or []), "notices": p.get("notices"),
                            "hooked": p.get("hooked"), "state_numbers": _state_numbers(p.get("states") or []),
                            "sliders_before": p.get("sliders_before"), "sliders_after": p.get("sliders_after")}
                           for p in teach.get("pages") or []]}
    slider = load(FPS_SLIDER_FILE)
    if slider:
        slider = {k: slider.get(k) for k in ("learned_with", "time", "page", "call", "enable", "field", "path", "kind") if k in slider}
    report = scrub({"report": "Claude Deck", "version": version, "time": time.strftime("%Y-%m-%d %H:%M:%S"),
                    "device": device_name(), "changes": changes, "fps_slider": slider or "not learned",
                    "last_teach": teach, "perf_check": load(PERF_CHECK_FILE)})
    os.makedirs(os.path.dirname(REPORT_FILE), exist_ok=True)
    with open(REPORT_FILE, "w") as f:
        json.dump(report, f, indent=1, default=str)
    return report


def fps_slider_message(fps):
    """The learned slider update with `fps` in place of the learned number (base64), or None."""
    import base64, json
    try:
        with open(FPS_SLIDER_FILE) as f:
            learned = json.load(f)
        items = pb_decode(base64.b64decode(learned["template"]))
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if not pb_set(items, learned["path"], learned.get("kind", "varint"), fps):
        return None
    return base64.b64encode(pb_encode(items)).decode()


def gamescopectl_set_fps(fps):
    """Set gamescope's frame limiter the way Steam itself does: gamescope's app refresh-cycle
    override (Steam sends it over the gamescope_control protocol; gamescopectl's debug_set_fps_limit
    command makes the same call). True when gamescopectl ran it."""
    import subprocess
    exe = shutil.which("gamescopectl", path=clean_env()["PATH"])
    if not exe or not game_mode():
        return False
    env = clean_env()
    env.setdefault("GAMESCOPE_WAYLAND_DISPLAY", "gamescope-0")
    try:
        r = subprocess.run([exe, "debug_set_fps_limit", str(int(fps))], env=env, capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return r.returncode == 0 and "Failed" not in (r.stderr or "")


def set_gamescope_fps_limit(fps):
    r = _xprop("-f", "GAMESCOPE_FPS_LIMIT", "32c", "-set", "GAMESCOPE_FPS_LIMIT", str(int(fps)))
    if r.returncode != 0:
        raise RuntimeError((r.stderr or r.stdout or "xprop failed").strip()[:200])
    time.sleep(0.2)


async def screenshot():
    """Capture the screen to a PNG and return its path."""
    os.makedirs(SHOTS, exist_ok=True)
    path = os.path.join(SHOTS, time.strftime("shot-%Y%m%d-%H%M%S.png"))
    if game_mode():
        # gamescope writes /tmp/gamescope.png (older builds: /tmp/gamescope_<time>.png) when
        # this root-window atom is set.
        t0 = time.time()
        env = clean_env() | {"DISPLAY": ":0"}
        await _run("xprop", "-root", "-f", "GAMESCOPECTRL_REQUEST_SCREENSHOT", "32c",
                   "-set", "GAMESCOPECTRL_REQUEST_SCREENSHOT", "1", env=env)
        for _ in range(40):
            await asyncio.sleep(0.15)
            new = [f for f in glob.glob("/tmp/gamescope*.png") if os.path.getmtime(f) >= t0 - 0.05]
            if new:
                src = max(new, key=os.path.getmtime)
                size = -1
                while size != os.path.getsize(src):  # wait until gamescope finishes writing
                    size = os.path.getsize(src)
                    await asyncio.sleep(0.25)
                shutil.move(src, path)
                break
        else:
            raise RuntimeError("gamescope did not produce a screenshot")
    else:
        env = clean_env() | {"WAYLAND_DISPLAY": "wayland-0", "QT_QPA_PLATFORM": "wayland"}
        code, _, err = await _run("spectacle", "-b", "-n", "-f", "-o", path, env=env)
        if not os.path.exists(path):
            raise RuntimeError(f"spectacle failed ({code}): {err.strip()[-300:]}")
    for old in sorted(glob.glob(os.path.join(SHOTS, "shot-*.png")))[:-KEEP_SHOTS]:
        os.remove(old)
    return path


# --- voice input ---------------------------------------------------------------------

# --- microphone choice ---------------------------------------------------------------------
# PipeWire (SteamOS) has no Bluetooth headset mic while the headphones play in A2DP (music quality).
# The mic only exists in the headset profile (HFP/HSP), which also makes playback phone-call quality.
# So with mic "auto", a recording from a connected Bluetooth headset switches it to the headset
# profile for just that recording, then switches it back so game audio and spoken answers sound
# normal again. Each recording looks again, so connecting or disconnecting mid-session just works.

def _props(o):
    return (o.get("info") or {}).get("props") or {}


def _is_bt(props):
    return props.get("device.api") == "bluez5" or str(props.get("node.name", "")).startswith("bluez_")


def bt_source(objs):
    """node.name of a Bluetooth headset microphone that exists right now, or None."""
    for o in objs:
        p = _props(o)
        if o.get("type", "").endswith("Node") and p.get("media.class") == "Audio/Source" and _is_bt(p):
            return p.get("node.name")
    return None


def _params(o, key):
    return ((o.get("info") or {}).get("params") or {}).get(key) or []


def bt_headset_profile(objs):
    """(device id, headset profile index, current profile index) for a connected Bluetooth headset
    that could give a mic by switching profile, or None. Prefers mSBC/LC3 (wideband) headset profiles."""
    best = None
    for o in objs:
        p = _props(o)
        if not (o.get("type", "").endswith("Device") and p.get("device.api") == "bluez5"):
            continue
        cur = next((x.get("index") for x in _params(o, "Profile")), None)
        for prof in _params(o, "EnumProfile"):
            name = str(prof.get("name", ""))
            if prof.get("available") == "no" or not (name.startswith("headset-head-unit") or "hfp" in name or "hsp" in name):
                continue
            score = 2 if ("msbc" in name or "lc3" in name or name == "headset-head-unit") else 1
            if best is None or score > best[0]:
                best = (score, o.get("id"), prof.get("index"), cur)
    return best[1:] if best else None


async def pw_objects():
    code, out, _ = await _run("pw-dump", timeout=10)
    if code != 0:
        return []
    import json
    try:
        return json.loads(out)
    except ValueError:
        return []


class Recorder:
    def __init__(self, log=None):
        self.proc = None
        self.path = os.path.join(CACHE, "voice.wav")
        self.mic = "auto"  # "auto": Bluetooth headset mic when one is connected; "builtin": default source
        self.log = log
        self.restore = None  # (device id, profile index) to switch back to after recording
        self.source = None  # what the current recording uses, for the UI

    @property
    def active(self):
        return self.proc is not None and self.proc.returncode is None

    async def _pick_source(self):
        """The Bluetooth headset mic's node name (switching its profile if needed), or None for the
        default source (the handheld's built-in mic)."""
        if self.mic != "auto":
            return None
        try:
            objs = await pw_objects()
            name = bt_source(objs)
            if name:
                return name
            hs = bt_headset_profile(objs)
            if not hs or hs[1] is None:
                return None
            dev, idx, cur = hs
            await _run("wpctl", "set-profile", str(dev), str(idx), timeout=10)
            if cur is not None and cur != idx:
                self.restore = (dev, cur)
            for _ in range(20):  # the headset mic appears a moment after the switch
                await asyncio.sleep(0.1)
                name = bt_source(await pw_objects())
                if name:
                    return name
        except Exception as e:
            if self.log:
                self.log(f"mic: Bluetooth headset check failed: {e}")
        await self._restore()
        return None

    async def _restore(self):
        r, self.restore = self.restore, None
        if r:
            try:
                await _run("wpctl", "set-profile", str(r[0]), str(r[1]), timeout=10)
            except Exception as e:
                if self.log:
                    self.log(f"mic: couldn't switch the headset back: {e}")

    async def start(self):
        if self.active:
            return
        os.makedirs(CACHE, exist_ok=True)
        target = await self._pick_source()
        self.source = target or "built-in"
        if self.log:
            self.log(f"mic: recording from {self.source}")
        args = ["pw-record", "--rate", "16000", "--channels", "1", "--format", "s16"]
        if target:
            args += ["--target", target]
        self.proc = await asyncio.create_subprocess_exec(
            *args, self.path, env=clean_env(), stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
        if target:
            # Never lose a question over the mic choice: if the headset mic won't record, use the default.
            await asyncio.sleep(0.15)
            if self.proc.returncode is not None:
                if self.log:
                    self.log("mic: headset mic failed to record; using the built-in mic")
                await self._restore()
                self.source = "built-in"
                self.proc = await asyncio.create_subprocess_exec(
                    *args[:-2], self.path, env=clean_env(), stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.DEVNULL)

    async def mic_in_use(self):
        """A short description of the mic the next recording will use, for the panel."""
        if self.active and self.source and self.source != "built-in":
            return "Bluetooth headset (recording now)"
        if self.mic != "auto":
            return "Built-in mic (Bluetooth headset mic is off)"
        try:
            objs = await pw_objects()
        except Exception:
            objs = []
        for o in objs:
            p = _props(o)
            if o.get("type", "").endswith("Device") and p.get("device.api") == "bluez5":
                name = p.get("device.description") or p.get("device.alias") or "Bluetooth headset"
                if bt_source(objs) or bt_headset_profile(objs):
                    return f"{name} (Bluetooth)"
                return f"Built-in mic ({name} has no mic)"
        return "Built-in mic"

    async def stop(self):
        """Stop recording and return the transcript."""
        if not await self.cancel():
            raise RuntimeError("Not recording")
        return await transcribe(self.path)

    async def cancel(self):
        """Stop recording; returns whether it was recording."""
        proc, self.proc = self.proc, None
        try:
            if proc is None or proc.returncode is not None:
                return False
            proc.terminate()
            await proc.wait()
            return True
        finally:
            await self._restore()  # back to music-quality playback before any spoken answer


async def transcribe(wav):
    if not (os.path.exists(WHISPER_BIN) and os.path.exists(WHISPER_MODEL)):
        raise RuntimeError("Voice input isn't installed (whisper-cli or model missing)")
    # Size the audio context to the clip: a 5 s question decodes ~2.5x faster than with the
    # default 30 s window. 4 threads beats 8 on the Deck (SMT siblings, and a game is running).
    try:
        import wave
        with wave.open(wav) as w:
            secs = w.getnframes() / w.getframerate()
        ctx = min(1500, max(256, -(-int(secs * 50 + 128) // 64) * 64))
    except Exception:
        ctx = 1500
    code, out, err = await _run(WHISPER_BIN, "-m", WHISPER_MODEL, "-f", wav, "-l", "en",
                                "-nt", "-np", "-t", "4", "-ac", str(ctx), timeout=120)
    if code != 0:
        raise RuntimeError(f"whisper failed: {err.strip()[-300:]}")
    text = " ".join(line.strip() for line in out.splitlines() if line.strip())
    # whisper marks silence/noise as [BLANK_AUDIO], (wind), etc.
    if text.strip("[]() .").upper() in ("", "BLANK_AUDIO", "SILENCE", "MUSIC"):
        return ""
    # Whisper's classic hallucinations on near-silence.
    if text.strip(" .!?").lower() in ("you", "thank you", "thanks for watching", "bye"):
        return ""
    # Game audio comes through as sound captions like "(footsteps)" or "[music]"; drop those.
    import re
    text = re.sub(r"\([^)]*\)|\[[^\]]*\]|\*[^*]*\*|♪+", " ", text)
    text = re.sub(r"\s{2,}", " ", text).strip()
    if not re.search(r"[A-Za-z]{2}", text):
        return ""
    return text


# --- spoken replies -------------------------------------------------------------------------

def speech_text(md):
    """Markdown reply -> something pleasant to hear: no code, symbols or link targets."""
    import re
    t = re.sub(r"```.*?```", " ", md, flags=re.S)
    t = re.sub(r"`([^`]*)`", r"\1", t)
    t = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", t)
    t = re.sub(r"https?://\S+", "a link", t)
    t = re.sub(r"^\s*#+\s*", "", t, flags=re.M)
    t = re.sub(r"^\s*(?:[-*+]|\d+[.)])\s+", "", t, flags=re.M)
    t = re.sub(r"[*_>|#]|~~", "", t)
    t = re.sub(r"\s*\n+\s*", ". ", t)
    t = re.sub(r"\.\s*\.", ".", t)
    return re.sub(r"\s{2,}", " ", t).strip()


class Speaker:
    """Streams Piper speech to the speakers sentence by sentence (espeak-ng as a fallback).

    Either say(text) for a whole reply, or begin() / feed(sentence)... / end() to start talking
    while the reply is still being written."""

    def __init__(self):
        self.proc = None

    @staticmethod
    def available():
        return (os.path.exists(PIPER_BIN) and os.path.exists(PIPER_VOICE)) or shutil.which("espeak-ng") is not None

    @property
    def active(self):
        return self.proc is not None and self.proc.returncode is None

    async def begin(self):
        await self.stop()
        if os.path.exists(PIPER_BIN) and os.path.exists(PIPER_VOICE):
            # Piper speaks each stdin line as soon as it arrives.
            cmd = (f"'{PIPER_BIN}' --model '{PIPER_VOICE}' --output-raw --sentence_silence 0.15 2>/dev/null | "
                   "pw-play --rate 22050 --channels 1 --format s16 -")
        else:
            cmd = "espeak-ng -v en-us -s 165 --stdout | pw-play -"
        self.proc = await asyncio.create_subprocess_shell(
            cmd, env=clean_env(), stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL, start_new_session=True)

    def feed(self, text):
        text = speech_text(text)
        if text and self.active and not self.proc.stdin.is_closing():
            self.proc.stdin.write((text + "\n").encode())

    async def end(self):
        """No more text: let it finish speaking."""
        proc = self.proc
        if proc is None:
            return
        if not proc.stdin.is_closing():
            proc.stdin.close()
        await proc.wait()

    async def say(self, text):
        await self.begin()
        self.feed(text)
        await self.end()

    async def stop(self):
        proc, self.proc = self.proc, None
        if proc is None or proc.returncode is not None:
            return False
        import signal
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        await proc.wait()
        return True


# --- push-to-talk chord -------------------------------------------------------------------

# Steam Deck controller input report (hidraw, vendor interface): byte 2 == 0x09, then two
# little-endian button words at offsets 8 ("low") and 12 ("high"). Bits as in SDL's driver.
LOW_BITS = {
    0x1: "R2", 0x2: "L2", 0x4: "R1", 0x8: "L1", 0x10: "Y", 0x20: "B", 0x40: "X", 0x80: "A",
    0x100: "Up", 0x200: "Right", 0x400: "Left", 0x800: "Down", 0x1000: "View", 0x2000: "Steam",
    0x4000: "Menu", 0x8000: "L5", 0x10000: "R5", 0x20000: "Left pad", 0x40000: "Right pad",
    0x400000: "L3", 0x4000000: "R3",
}
HIGH_BITS = {0x200: "L4", 0x400: "R4", 0x40000: "QAM"}
NOISY_HIGH = 0x4000 | 0x8000  # stick touch sensors
NOISY_LOW = 0x80000 | 0x100000  # trackpad touch (not click)
BACK_BUTTONS = (0x8000 | 0x10000, 0x200 | 0x400)  # chords made only of these never reach games
PRESETS = {
    "l4r4": (0, 0x600), "l5r5": (0x18000, 0), "l4l5": (0x8000, 0x200), "r4r5": (0x10000, 0x400),
    "l4": (0, 0x200), "r4": (0, 0x400), "l5": (0x8000, 0), "r5": (0x10000, 0),
    "viewmenu": (0x1000 | 0x4000, 0), "l3r3": (0x400000 | 0x4000000, 0), "pads": (0x20000 | 0x40000, 0),
    # One back button plus the small button above it on the same side (Legion Go S: Y1 + View, Y2 + Menu).
    "l4view": (0x1000, 0x200), "r4menu": (0x4000, 0x400),
}

# Shortcut menu per handheld: (preset, label). The Legion Go S has only two back paddles (Y1, Y2).
PRESET_MENUS = {
    "steam_deck": [
        ("l4r4", "L4 + R4"), ("l5r5", "L5 + R5"), ("l4l5", "L4 + L5 (left side)"), ("r4r5", "R4 + R5 (right side)"),
        ("l4", "L4"), ("r4", "R4"), ("l5", "L5"), ("r5", "R5"), ("viewmenu", "View + Menu"),
        ("l3r3", "Both stick clicks"), ("pads", "Both trackpad clicks"), ("off", "Off"),
    ],
    "legion_go_s": [
        ("l4r4", "Y1 + Y2 (both back paddles)"), ("l4view", "Y1 + View"), ("r4menu", "Y2 + Menu"),
        ("l4", "Y1"), ("r4", "Y2"), ("viewmenu", "View + Menu"), ("l3r3", "Both stick clicks"), ("off", "Off"),
    ],
}
PRESET_MENUS["handheld"] = PRESET_MENUS["steam_deck"]
# Presets that use buttons games also see (the back buttons are unbound in most games).
SHARED_WITH_GAMES = ("viewmenu", "l3r3", "pads", "l4view", "r4menu")
DEFAULTS = {"steam_deck": ("l4r4", "l5r5"), "legion_go_s": ("l4r4", "l4view"), "handheld": ("l4r4", "l5r5")}


def default_chords(dev=None):
    """(hold to ask, hold to dictate) defaults for this handheld."""
    return DEFAULTS[dev or device()]


def reachable(spec, dev=None):
    """False when the chord uses a button this handheld doesn't have (L5/R5 on a Legion Go S)."""
    lo, hi = chord_masks(spec)
    if (dev or device()) != "legion_go_s":
        return True
    return not (lo & ~GO_S_REACH[0] or hi & ~GO_S_REACH[1])


def chord_masks(spec):
    """'l4r4' or 'm:<low hex>:<high hex>' -> (low mask, high mask); (0, 0) means off."""
    if spec in PRESETS:
        return PRESETS[spec]
    if isinstance(spec, str) and spec.startswith("m:"):
        try:
            lo, hi = (int(x, 16) for x in spec[2:].split(":"))
            return lo, hi
        except ValueError:
            pass
    return 0, 0


def valid_chord(spec):
    return spec == "off" or chord_masks(spec) != (0, 0)


def chord_label(spec, dev=None):
    lo, hi = chord_masks(spec)
    if not (lo or hi):
        return "Off"
    low_names, high_names = ((GO_S_LOW_NAMES, GO_S_HIGH_NAMES) if (dev or device()) == "legion_go_s"
                             else (LOW_BITS, HIGH_BITS))
    names = [n for b, n in high_names.items() if hi & b] + [n for b, n in low_names.items() if lo & b]
    unknown = bin(lo & ~sum(low_names)).count("1") + bin(hi & ~sum(high_names)).count("1")
    names += ["button"] * unknown
    return " + ".join(names)


# --- which handheld, and which controller -----------------------------------------------

# Legion Go S machine types, as InputPlumber matches them (50-legion_go_s.yaml): 83L3, 83N6, 83Q2, 83Q3.
GO_S_PRODUCTS = ("83L3", "83N6", "83Q2", "83Q3")
DEVICE_NAMES = {"steam_deck": "Steam Deck", "legion_go_s": "Legion Go S", "handheld": "handheld"}
_device = None


def _dmi(field):
    try:
        return open(f"/sys/class/dmi/id/{field}").read().strip()
    except OSError:
        return ""


def device():
    """'steam_deck', 'legion_go_s' or 'handheld' (anything else running SteamOS)."""
    global _device
    if _device is None:
        vendor, product = _dmi("sys_vendor").upper(), _dmi("product_name").upper()
        if vendor.startswith("LENOVO") and any(product.startswith(p) for p in GO_S_PRODUCTS):
            _device = "legion_go_s"
        elif vendor.startswith("VALVE"):
            _device = "steam_deck"
        elif any(p.kind == "legion_go_s" for p in find_pads()):
            _device = "legion_go_s"
        elif any(p.kind == "steam_deck" for p in find_pads()):
            _device = "steam_deck"
        else:
            _device = "handheld"
    return _device


def device_name():
    return DEVICE_NAMES[device()]


def _deck_decode(d):
    """Steam Deck report -> (low, high) button words, or None for other report types."""
    if len(d) < 16 or d[0] != 0x01 or d[2] != 0x09:
        return None
    return int.from_bytes(d[8:12], "little"), int.from_bytes(d[12:16], "little")


# Legion Go S gamepad report, read from hidraw interface 6 (vendor page 0xFFA0) of USB
# 1a86:e310 (XInput mode) or 1a86:e311 (DInput mode). No report ID; buttons in bytes 0-2.
# Source: InputPlumber src/drivers/legion_go_s/hid_report.rs (XInputDataReport, 32-byte
# reports) and hhd src/hhd/device/legion_go/slim/const.py (GOS_INTERFACE_BTN_MAP); both agree.
# Each Go S button is translated to the Steam Deck bit Steam shows it as, so the presets,
# recorded combos and labels work the same way on both handhelds. The back paddles Y1 (left)
# and Y2 (right) take the L4 and R4 bits.
GO_S_VID, GO_S_PIDS, GO_S_IFACE = 0x1A86, (0xE310, 0xE311), 6
GO_S_REPORT_MIN = 32
GO_S_MAP = (  # (byte, mask, word 0=low/1=high, Deck bit, Go S name)
    (0, 0x01, 0, 0x2000, "Legion"), (0, 0x02, 1, 0x40000, "QAM"),
    (0, 0x04, 0, 0x400000, "L3"), (0, 0x08, 0, 0x4000000, "R3"),
    (0, 0x10, 0, 0x100, "Up"), (0, 0x20, 0, 0x800, "Down"), (0, 0x40, 0, 0x400, "Left"), (0, 0x80, 0, 0x200, "Right"),
    (1, 0x01, 0, 0x80, "A"), (1, 0x02, 0, 0x20, "B"), (1, 0x04, 0, 0x40, "X"), (1, 0x08, 0, 0x10, "Y"),
    (1, 0x10, 0, 0x8, "LB"), (1, 0x20, 0, 0x2, "LT"), (1, 0x40, 0, 0x4, "RB"), (1, 0x80, 0, 0x1, "RT"),
    (2, 0x01, 1, 0x200, "Y1"), (2, 0x02, 1, 0x400, "Y2"), (2, 0x40, 0, 0x1000, "View"), (2, 0x80, 0, 0x4000, "Menu"),
)
GO_S_REACH = (sum(b for _, _, w, b, _ in GO_S_MAP if w == 0), sum(b for _, _, w, b, _ in GO_S_MAP if w == 1))
GO_S_LOW_NAMES = {b: n for _, _, w, b, n in GO_S_MAP if w == 0}
GO_S_HIGH_NAMES = {b: n for _, _, w, b, n in GO_S_MAP if w == 1}


def _go_s_decode(d):
    """Legion Go S report -> Steam Deck-style (low, high) words, or None if it isn't one."""
    if len(d) < GO_S_REPORT_MIN:
        return None
    lo = hi = 0
    for byte, mask, word, bit, _ in GO_S_MAP:
        if d[byte] & mask:
            if word:
                hi |= bit
            else:
                lo |= bit
    return lo, hi


class Pad:
    def __init__(self, kind, path, decode):
        self.kind, self.path, self.decode = kind, path, decode


def _uevent_fields(text):
    return dict(line.split("=", 1) for line in text.splitlines() if "=" in line)


# SteamOS on handhelds other than the Deck runs InputPlumber, which hides the real controller and
# gives Steam a virtual Steam Deck controller (a uhid device sending Deck reports). Its product IDs,
# from InputPlumber src/drivers/steam_deck/mod.rs: 0x12FF is the Legion Go S (that's why Steam shows
# Y1/Y2), where InputPlumber maps Y1 to L4 and Y2 to R4 (src/input/source/hidraw/legion_go_s/mod.rs,
# src/input/target/steam_deck_uhid.rs). Idea from RyanWReid/claude-deck pull request #1.
VIRTUAL_DECK_PIDS = (0x12F0, 0x12FA, 0x12FB, 0x12FC, 0x12FD, 0x12FE, 0x12FF)


def find_pads(sysfs="/sys/class/hidraw"):
    """Every controller input we could read, best first: a real Steam Deck controller, then
    InputPlumber's virtual Deck controller, then the Legion Go S controller itself."""
    found = []
    for dev in sorted(glob.glob(os.path.join(sysfs, "hidraw*"))):
        try:
            with open(os.path.join(dev, "device/uevent")) as fh:
                f = _uevent_fields(fh.read())
            _, vid, pid = (int(x, 16) for x in f.get("HID_ID", "").split(":"))
        except (OSError, ValueError):
            continue
        phys = f.get("HID_PHYS", "")
        node = "/dev/" + os.path.basename(dev)
        uhid = "uhid" in os.path.realpath(os.path.join(dev, "device")).split(os.sep)
        if vid == 0x28DE and pid == 0x1205 and "input2" in phys and not uhid:
            found.append((0, Pad("steam_deck", node, _deck_decode)))
        elif vid == 0x28DE and (pid in VIRTUAL_DECK_PIDS or (uhid and pid == 0x1205)):
            found.append((1, Pad("virtual_deck", node, _deck_decode)))
        elif vid == GO_S_VID and pid in GO_S_PIDS and phys.endswith(f"/input{GO_S_IFACE}"):
            found.append((2, Pad("legion_go_s", node, _go_s_decode)))
    return [p for _, p in sorted(found, key=lambda x: x[0])]


def find_pad():
    pads = find_pads()
    return pads[0] if pads else None


def find_controller():
    """The hidraw node of the built-in controller's input interface, or None."""
    p = find_pad()
    return p.path if p else None


# --- keep the game from seeing controller presses while an approval waits (v1.0.21) --------------
# Steam turns the controller into a virtual gamepad (uinput) that the game reads. While an approval
# pop-up is up over a game, Claude takes that gamepad for itself with EVIOCGRAB, so Y1 + A answers
# the pop-up and the game gets nothing. Claude still reads the real controller through hidraw, so the
# chord keeps working. The grab ends when the approval is answered or dismissed, after MAX_HOLD
# seconds at most, and when Claude stops; closing the file ends it even if Claude crashes.
EVIOCGRAB = 0x40044590
BTN_SOUTH = 0x130


def _has_key(caps_hex, code):
    words = caps_hex.split()
    bits = 64 if any(len(w) > 8 for w in words) else 32
    i, b = divmod(code, bits)
    if i >= len(words):
        return False
    return bool(int(words[-1 - i], 16) >> b & 1)


def find_virtual_gamepads(sysfs="/sys/class/input"):
    """Steam's virtual gamepads: made by software (under devices/virtual), with a gamepad A button."""
    found = []
    for ev in sorted(glob.glob(os.path.join(sysfs, "event*"))):
        dev = os.path.join(ev, "device")
        try:
            name = open(os.path.join(dev, "name")).read().strip()
            caps = open(os.path.join(dev, "capabilities", "key")).read().strip()
        except OSError:
            continue
        virtual = "/virtual/" in os.path.realpath(dev) + "/"
        low = name.lower()
        if not virtual or not _has_key(caps, BTN_SOUTH) or any(w in low for w in ("keyboard", "mouse", "touch")):
            continue
        found.append(("/dev/input/" + os.path.basename(ev), name))
    return found


class InputBlocker:
    MAX_HOLD = 180

    def __init__(self, log=None, ioctl=None, find=None):
        self.log = log or (lambda m: None)
        self.fds = {}
        self.since = 0
        self._ioctl = ioctl
        self._find = find or find_virtual_gamepads

    def _grab(self, fd, on):
        if self._ioctl:
            return self._ioctl(fd, EVIOCGRAB, 1 if on else 0)
        import fcntl
        return fcntl.ioctl(fd, EVIOCGRAB, 1 if on else 0)

    @property
    def active(self):
        return bool(self.fds)

    def hold(self):
        """Grab every virtual gamepad. Returns a line for the log."""
        if self.fds:
            return f"game input already held ({len(self.fds)})"
        pads, got, errs = self._find(), [], []
        for path, name in pads:
            try:
                fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
            except OSError as e:
                errs.append(f"{name} {path}: {e.strerror or e}")
                continue
            try:
                self._grab(fd, True)
            except OSError as e:
                os.close(fd)
                errs.append(f"{name} {path}: grab {e.strerror or e}")
                continue
            self.fds[path] = fd
            got.append(f"{name} {path}")
        self.since = time.time()
        msg = f"game input held: {', '.join(got) or 'none'}" + (f"; failed: {'; '.join(errs)}" if errs else "") + ("" if pads else " (no virtual gamepad found)")
        self.log(msg)
        return msg

    def drain(self):
        for fd in list(self.fds.values()):
            try:
                while os.read(fd, 4096):
                    pass
            except OSError:
                pass

    def release(self, why=""):
        if not self.fds:
            return
        for fd in self.fds.values():
            try:
                self._grab(fd, False)
            except OSError:
                pass
            try:
                os.close(fd)
            except OSError:
                pass
        self.log(f"game input released ({len(self.fds)}){': ' + why if why else ''}")
        self.fds = {}

    def expired(self):
        return bool(self.fds) and time.time() - self.since > self.MAX_HOLD


# Approval buttons (v1.0.21): over a game the Allow/Deny pop-up can't take touches on the Legion Go S,
# so a pending approval can be answered with the controller. The back paddle has to be held, so a
# plain A or B meant for the game never answers it. (low, high) masks: Y1/L4 + A, Y1/L4 + B.
APPROVE_CHORD = (0x80, 0x200)
DENY_CHORD = (0x20, 0x200)


class ApprovalButtons:
    """Fires once per press (pressed after the card appeared, not held over from before)."""

    def __init__(self):
        self.prev = {"allow": False, "deny": False}

    def step(self, lo, hi):
        out = None
        for name, (mlo, mhi) in (("allow", APPROVE_CHORD), ("deny", DENY_CHORD)):
            down = (lo & mlo) == mlo and (hi & mhi) == mhi
            if down and not self.prev[name] and out is None:
                out = name
            self.prev[name] = down
        return out


class ChordWatcher:
    """Reads the controller directly (alongside Steam, not instead of it) and reports when a
    button chord is pressed and released, even while a game has focus.

    `bindings` maps a role ("ask", "dictate") to a chord name; callbacks get the role."""

    def __init__(self, on_down, on_up, log=None):
        self.on_down, self.on_up, self.log = on_down, on_up, log
        self.bindings = {}
        self.held = set()
        self.task = None
        self.words = (0, 0)  # latest (low, high) button words
        self.capturing = False
        self.pad = None  # the controller being read (Pad), once found
        self.error = None  # why reading stopped last time, for the input readout
        self.raw = b""  # the latest raw report, for the input readout
        self.reports = 0
        self.on_words = None  # async (low, high) -> None, called on every report (approval buttons)

    def debug(self):
        """What the watcher sees right now, for Settings > Controller input."""
        lo, hi = self.words
        dev = device()
        pressed = chord_label(f"m:{lo:x}:{hi:x}", dev) if (lo or hi) else ""
        return {"device": device_name(), "controller": self.pad.kind if self.pad else None,
                "path": self.pad.path if self.pad else None, "error": self.error,
                "reports": self.reports, "raw": self.raw[:32].hex(" "), "pressed": pressed,
                "words": f"{lo:x}:{hi:x}"}

    def start(self):
        if not self.task:
            self.task = asyncio.create_task(self._run())

    async def stop(self):
        if self.task:
            self.task.cancel()
            self.task = None

    async def _run(self):
        loop = asyncio.get_running_loop()
        while True:
            fd = None
            try:
                pads, pad, errors = find_pads(), None, []
                if not pads:
                    raise OSError("controller not found")
                for p in pads:  # InputPlumber may hide the real controller; use what opens
                    try:
                        fd = os.open(p.path, os.O_RDONLY | os.O_NONBLOCK)
                        pad = p
                        break
                    except OSError as e:
                        errors.append(f"{p.kind} {p.path}: {e.strerror or e}")
                if pad is None:
                    raise OSError("can't open the controller (" + "; ".join(errors) + ")")
                if self.log and (self.pad is None or self.pad.path != pad.path or self.error):
                    self.log(f"chord watcher: reading {pad.kind} controller at {pad.path}")
                self.pad, self.error = pad, None
                q = asyncio.Queue(maxsize=8)

                def readable():
                    try:
                        data = os.read(fd, 64)
                    except BlockingIOError:
                        return
                    except OSError as e:
                        q.put_nowait(e)
                        return
                    if q.full():
                        q.get_nowait()  # only the latest state matters
                    q.put_nowait(data)

                loop.add_reader(fd, readable)
                try:
                    while True:
                        data = await q.get()
                        if isinstance(data, Exception):
                            raise data
                        await self._report(data)
                finally:
                    loop.remove_reader(fd)
            except asyncio.CancelledError:
                raise
            except Exception as e:  # unplugged, suspended, permissions: try again shortly
                if self.log and str(e) != self.error:
                    self.log(f"chord watcher: {e}")
                self.error = str(e)
                for role in list(self.held):
                    self.held.discard(role)
                    await self.on_up(role)
                await asyncio.sleep(3)
            finally:
                if fd is not None:
                    os.close(fd)

    async def capture(self, timeout=10.0, hold=1.0):
        """Wait for the user to hold a new button combination; returns its 'm:lo:hi' spec or None."""
        self.capturing = True
        for role in list(self.held):  # release anything bound so it doesn't fire meanwhile
            self.held.discard(role)
            await self.on_up(role)
        try:
            base_lo, base_hi = self.words
            deadline = time.monotonic() + timeout
            cand, since = None, 0.0
            while time.monotonic() < deadline:
                lo, hi = self.words
                cur = (lo & ~base_lo & ~NOISY_LOW, hi & ~base_hi & ~NOISY_HIGH)
                if cur != (0, 0) and cur == cand:
                    if time.monotonic() - since >= hold:
                        # wait for release so the combo doesn't trigger right after binding
                        while any(self.words[i] & cand[i] for i in range(2)) and time.monotonic() < deadline + 5:
                            await asyncio.sleep(0.05)
                        return f"m:{cand[0]:x}:{cand[1]:x}"
                elif cur != cand:
                    cand, since = cur, time.monotonic()
                await asyncio.sleep(0.03)
            return None
        finally:
            self.capturing = False

    async def _report(self, d):
        self.raw, self.reports = bytes(d), self.reports + 1
        words = (self.pad.decode if self.pad else _deck_decode)(d)
        if words is None:
            return
        lo, hi = words
        self.words = (lo, hi)
        if self.capturing:
            return
        if self.on_words:
            try:
                await self.on_words(lo, hi)
            except Exception as e:
                if self.log:
                    self.log(f"approval buttons: {e}")
        for role, chord in self.bindings.items():
            mlo, mhi = chord_masks(chord)
            down = bool(mlo or mhi) and (lo & mlo) == mlo and (hi & mhi) == mhi
            if down != (role in self.held):
                if self.log:
                    self.log(f"chord {role} {'down' if down else 'up'}")
                if down:
                    self.held.add(role)
                    await self.on_down(role)
                else:
                    self.held.discard(role)
                    await self.on_up(role)


# --- other plugins that control TDP ----------------------------------------------------
# Decky plugins like SimpleDeckyTDP and PowerTools set the TDP themselves, often per game. Steam's
# own TDP slider (what set_performance moves) then doesn't decide the real limit, so Claude reads
# their settings and leaves them alone. Read-only: nothing here writes another plugin's files.
# SimpleDeckyTDP: ~/homebrew/settings/SimpleDeckyTDP/settings.json, "tdpProfiles" keyed by game id
# ("default" too), used per game when "enableTdpProfiles" is on (its py_modules/plugin_settings.py).
# PowerTools: ~/.config/powertools/<appid>.json per game, default_settings.json otherwise, with
# gpu.slow_ppt/fast_ppt in the device's power units (its backend/src/utility.rs, persist/).
KNOWN_TDP_PLUGINS = {"simpledeckytdp": "SimpleDeckyTDP", "powertools": "PowerTools", "docky": "Docky"}


def _read_json(path):
    import json
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _watts(v):
    """A power value in W, mW or uW -> watts (PowerTools stores device units)."""
    try:
        v = float(v)
    except (TypeError, ValueError):
        return None
    if v > 100000:
        v /= 1000000
    elif v > 1000:
        v /= 1000
    return round(v, 1)


def _find_key(obj, key):
    """The value of `key` anywhere in a parsed JSON object, or None."""
    if isinstance(obj, dict):
        if key in obj:
            return obj[key]
        for v in obj.values():
            r = _find_key(v, key)
            if r is not None:
                return r
    elif isinstance(obj, list):
        for v in obj:
            r = _find_key(v, key)
            if r is not None:
                return r
    return None


def hw_tdp(base="/sys/class/firmware-attributes"):
    """The handheld's sustained power limit from firmware (ppt_pl1_spl on the Legion Go S):
    {watts, min, max}, or None where the firmware doesn't offer it. Read-only."""
    for attr in sorted(glob.glob(os.path.join(base, "*", "attributes", "ppt_pl1_spl"))):
        out = {}
        for k, f in (("watts", "current_value"), ("min", "min_value"), ("max", "max_value")):
            try:
                with open(os.path.join(attr, f)) as fh:
                    out[k] = int(fh.read().strip())
            except (OSError, ValueError):
                pass
        if out:
            return out
    return None


# The Legion Go S's TDP range when the firmware doesn't say (PC session's read, Jan 1 2027).
GO_S_TDP_RANGE = {"min": 5, "max": 33}


def tdp_range(device=None, base="/sys/class/firmware-attributes"):
    hw = hw_tdp(base)
    if hw and hw.get("min") is not None and hw.get("max"):
        return {"min": hw["min"], "max": hw["max"]}
    if (device or "").startswith("legion_go_s"):
        return dict(GO_S_TDP_RANGE)
    return None


def tdp_plugins(appid=None, home=None, docky_config="/var/lib/docky/config.json"):
    """Installed Decky plugins that control TDP, with what they set for `appid` where readable.

    [] when there are none (then nothing about TDP changes). Each entry: name, enabled, and, when
    its settings could be read, per_game (a game-specific profile applies), tdp_watts, source."""
    home = home or HOME
    hb = os.path.join(home, "homebrew")
    loader = _read_json(os.path.join(hb, "settings", "loader.json")) or {}
    disabled = set(loader.get("disabled_plugins") or [])
    found = []
    for pj in sorted(glob.glob(os.path.join(hb, "plugins", "*", "plugin.json"))):
        meta = _read_json(pj) or {}
        name = str(meta.get("name") or os.path.basename(os.path.dirname(pj)))
        key = name.lower().replace(" ", "")
        text = " ".join([name, str(meta.get("publish", {}).get("description", "")),
                         " ".join(meta.get("publish", {}).get("tags", []) or [])]).lower()
        if key not in KNOWN_TDP_PLUGINS and "tdp" not in text:
            continue
        if name == "Claude":
            continue
        e = {"name": name, "enabled": name not in disabled}
        gid = str(appid) if appid else None
        if key == "simpledeckytdp":
            st = _read_json(os.path.join(hb, "settings", "SimpleDeckyTDP", "settings.json"))
            if st is None:
                e["note"] = "settings not readable"
            else:
                profiles = st.get("tdpProfiles") or {}
                per_game = bool(st.get("enableTdpProfiles")) and gid in profiles
                prof = profiles.get(gid) if per_game else profiles.get("default")
                e.update(per_game=per_game, tdp_watts=(prof or {}).get("tdp"),
                         source="per-game profile" if per_game else "default profile")
        elif key == "powertools":
            base = os.path.join(home, ".config", "powertools")
            st = _read_json(os.path.join(base, f"{gid}.json")) if gid else None
            per_game = bool(st and st.get("persistent", True))
            if not per_game:
                st = _read_json(os.path.join(base, "default_settings.json"))
            if st is None:
                e["note"] = "settings not readable"
            else:
                gpu = st.get("gpu") or {}
                e.update(per_game=per_game, tdp_watts=_watts(gpu.get("slow_ppt")),
                         fast_tdp_watts=_watts(gpu.get("fast_ppt")),
                         source="per-game file" if per_game else "default settings")
        elif key == "docky":
            # Docky keeps its settings in /var/lib/docky/config.json. It only holds the TDP when
            # tdpEnforce is on (false on Kevin's Legion, Jan 1); otherwise Steam's TDP switch decides.
            st = _read_json(docky_config)
            if st is None:
                e["note"] = "a TDP plugin this version can't read; ask before changing TDP"
            elif _find_key(st, "tdpEnforce"):
                e.update(per_game=False, tdp_watts=_find_key(st, "tdp") or _find_key(st, "tdpLimit") or "unknown",
                         source="Docky's TDP enforce setting")
            else:
                e["note"] = "TDP enforce is off, so Steam's TDP setting decides"
        else:
            e["note"] = "a TDP plugin this version can't read; ask before changing TDP"
        found.append(e)
    return found


def tdp_plugin_in_charge(appid=None, home=None, docky_config="/var/lib/docky/config.json"):
    """The enabled plugin that sets the TDP for this game (a readable TDP value), or None."""
    for e in tdp_plugins(appid, home, docky_config):
        if e.get("enabled") and (e.get("tdp_watts") is not None or "can't read" in e.get("note", "")):
            return e
    return None


# --- status ---------------------------------------------------------------------------

def battery(base="/sys/class/power_supply"):
    """'NN% (status)' for the internal battery. Looks for any supply of type Battery, not only
    BAT*, since handhelds name it differently; skips controller/peripheral batteries."""
    def read(path):
        with open(path) as f:
            return f.read().strip()

    for sup in sorted(glob.glob(os.path.join(base, "*"))):
        try:
            if read(f"{sup}/type") != "Battery":
                continue
            if os.path.exists(f"{sup}/scope") and read(f"{sup}/scope").lower() == "device":
                continue  # a controller's or headset's battery, not the handheld's
            return f"{read(f'{sup}/capacity')}% ({read(f'{sup}/status').lower()})"
        except OSError:
            continue
    return None
