<p align="center">
  <img src="docs/media/banner.png" alt="Claude for Legion Go S, SteamOS only, not Windows: hold both back paddles in any game and ask. It sees your screen, answers out loud, and can fix your Legion." width="100%">
</p>

# Claude Deck for Legion Go S

**Hold both back paddles in any game and ask Claude.** It sees your screen, answers over the game,
says it out loud, and can fix things on your Lenovo Legion Go S running SteamOS.

> [!IMPORTANT]
> **Disclaimer: tested only on the Lenovo Legion Go S running SteamOS, not the Windows version.**
> It doesn't work on the Windows version of the Legion Go S:
> it's a [Decky Loader](https://github.com/SteamDeckHomebrew/decky-loader) plugin, and Decky and Game
> Mode exist only on SteamOS. A Go S that came with Windows needs SteamOS installed first.

<p>
  <a href="LICENSE"><img alt="MIT license" src="https://img.shields.io/badge/license-MIT-D97757?style=flat-square"></a>
  <img alt="Legion Go S" src="https://img.shields.io/badge/Lenovo-Legion%20Go%20S-E2231A?style=flat-square">
  <img alt="SteamOS 3.7+" src="https://img.shields.io/badge/SteamOS-3.7%2B-1A9FFF?style=flat-square">
  <img alt="Decky Loader 3.2.8+" src="https://img.shields.io/badge/Decky%20Loader-3.2.8%2B-1A9FFF?style=flat-square">
  <img alt="Requires Claude Code" src="https://img.shields.io/badge/needs-Claude%20Code-D97757?style=flat-square">
</p>

<a href="#install">Install</a> · <a href="#hold-to-ask-anywhere">Hold to ask</a> ·
<a href="#what-you-can-ask">What you can ask</a> · <a href="#youre-in-charge">Safety</a> ·
<a href="#how-it-works">How it works</a> · <a href="#faq">FAQ</a> · <a href="CHANGELOG.md">Changelog</a>

> [!NOTE]
> **Based on [Claude Deck](https://github.com/RyanWReid/claude-deck) by
> [Ryan Reid](https://github.com/RyanWReid), released under the [MIT License](LICENSE).** The
> plugin is his work; this fork adapts it for the Legion Go S and keeps the original commit history.
> Please report problems with this version here, not to the original project. Screenshots and videos
> of the plugin are in the [original project](https://github.com/RyanWReid/claude-deck) (taken on a
> Steam Deck).

---

You're forty minutes into a boss fight, or lost in a modpack, or your game just crashed on launch.
Normally that means pausing, pulling out your phone, searching, and squinting at a wiki.

**With this plugin you hold Y1 + Y2 and ask.** Claude sees what's on your screen, answers over the
game, and says it out loud. And because it's [Claude Code](https://code.claude.com) running on your
Legion Go S, it doesn't just tell you what to do: it can change the FPS cap, refresh rate and TDP,
switch the Proton version, install the mod, read the crash log, and back up your saves first.

All without ever touching Desktop Mode.

## Hold to ask, anywhere

Hold **Y1 + Y2** (both back paddles) in any game. Claude grabs the screen the moment you press,
listens while you hold, and answers when you let go:

> **"Where do I go from here?"** · **"What does this sign say?"** · **"How do I beat this guy?"** ·
> **"Why is my FPS tanking?"**

The answer pops up over the game as a Steam notification and, where Steam allows it, a caption at
the top of the screen (Settings › *Answer pop-up in games*: caption and notification, caption only,
or notification only). Press the shortcut again to dismiss it and stop the voice. Your game keeps
control the whole time: the plugin *reads* the controller alongside Steam; nothing is remapped.

**Make the buttons yours.** Settings › *Hold to ask* and *Hold to dictate*:

| Preset | Notes |
|---|---|
| **Y1 + Y2** (default to ask) | Both back paddles, unused by almost every game |
| **Y1 + View** (default to dictate) | Left paddle plus the View button above it |
| Y2 + Menu | Right paddle plus the Menu button |
| Y1 · Y2 | A single back paddle |
| View + Menu · both stick clicks | Work too, but the game also sees those presses |
| **Record new combo…** | Hold any buttons for a second and they become the shortcut |

**Dictation:** hold **Y1 + View** and whatever you say is typed into the text box you're in: Steam
search, chat, a game's name field.

**Show controller input** (Settings) shows live which buttons the plugin sees, to check the map.

## Look & ask

The same thing from the Quick Access menu: press **Look & ask**, the menu slides away, the game is
captured, and the mic opens. The panel also shows what's playing, Claude's last reply, your plan
usage, and every setting.

## It talks back

Ask by voice and Claude answers out loud, starting with the first sentence while the rest is still
being written. Spoken replies are kept short and skip code. Both directions run **on the handheld**:

- **Listening:** [whisper.cpp](https://github.com/ggml-org/whisper.cpp) on the Legion's CPU.
- **Speaking:** [Piper](https://github.com/rhasspy/piper), a natural neural voice.
- **Microphone:** the Legion's built-in mic, or your Bluetooth headset's mic while you hold the
  button. The headphones switch to headset mode only for that moment, then straight back to normal
  sound. Settings › *Microphone* shows which mic it will use.
- Sound captions that game audio produces, like *(footsteps)* or *[music]*, are filtered out, so the
  game can't ask questions on your behalf.

Set *Spoken replies* to *When I talk*, *Always* or *Off*.

## What you can ask

Claude has real tools on your Legion Go S, not just a chat window:

| You say | Claude can |
|---|---|
| "Make this game run cooler and last longer" | Read the current profile, then set the FPS cap, refresh rate and TDP for that game, within the Legion's own limits |
| "This keeps crashing on launch" | Read the Proton logs, look up known fixes, try another Proton version (after backing up saves) |
| "Install performance mods for this pack" | Find them, install them, adjust memory and Java, and tell you what changed |
| "How much space are my games using?" | Measure every library folder and suggest what's safe to clear |
| "Back up my saves every night" | Schedule a job that keeps the handheld awake only while it runs |
| "Sign me in to Heroic" | Show a QR code and code right in the chat; passwords go to a private file Claude never reads |
| "What should I play tonight?" | Look through your library and playtime, and pick something |

**Make it smoother.** Game feeling laggy? Tap Make it smoother under Now playing. Claude checks the
game's performance settings, looks up recommended Legion Go S settings for it online, and gives you a
short list: what it can change for you (each with an approval card) and what to set in the game's menu.

**Permission pop-up.** When Claude needs your OK, Deny and Allow pop up over the game, so you don't
have to open the Quick Access menu. Nothing happens unless you press Allow. Over a game, answer it with the controller: hold Y1 and press A to allow, or hold Y1 and press B to deny.

**Teach the FPS slider.** Tap it in Settings and move the Quick Access frame-limit slider to the number
shown. After that, an FPS cap Claude sets also shows on the slider.

**Performance check.** If a performance setting doesn't stick, tap Performance check in Settings.

**Send report.** Every performance change Claude makes is logged: what was asked, what it tried, and what Steam and gamescope read back. Tap Send report in Settings and the log, a fresh performance check and the FPS slider teaching go to your clipboard as one report, also saved to `~/.local/share/claude-deck/report.json`. To have reports uploaded too, open Settings > Report uploads and paste a GitHub fine-grained token (scan the QR code to paste it from your phone). Reports go to `reports/` in the private repo named in `REPORTS_REPO` in `main.py`; change it to your own private repo if you use this fork. Make the token at GitHub > Settings > Developer settings > Fine-grained tokens: Repository access "Only select repositories" with just that repo, and Permissions > Contents: Read and write. The token stays on the handheld and never goes into a report. Nothing is uploaded, and tokens and personal details are left out.

**Remote debug (SSH).** For testing only. A switch in Settings starts and stops SteamOS's SSH server so a PC on your home network can connect, and shows the address. Claude Deck doesn't run as root, so the first time, it shows one line to paste in Konsole (Desktop Mode). That line adds a polkit rule letting your user start and stop `sshd.service` only. Set a password first with `passwd` if you haven't. Remove the rule any time with `sudo rm /etc/polkit-1/rules.d/49-claude-deck-sshd.rules`.
Claude shows what Steam reports for the running game's profile and saves it to
`~/.local/share/claude-deck/perf-check.json`, so the problem can be looked into.

**Performance changes ask first.** Changing the TDP, FPS cap or refresh rate always shows an approval
card (outside Full trust). If a TDP plugin like SimpleDeckyTDP or PowerTools is installed, Claude reads
what it has set for the game and tells you, and leaves it alone: you change it in that plugin's panel.

Claude knows it's on a Legion Go S: the 8-inch 1920x1200 screen (up to 120 Hz), its TDP range and its
buttons. Steam Deck compatibility ratings are only a rough guide for the Go S, and Claude treats them
that way. Every message quietly includes the running game, battery and performance settings, so
"this game" just works, and Claude keeps a short **notes file per game**.

## You're in charge

Anything that changes your system asks first, with an **Allow / Always this chat / Deny** card you
answer with the controller. What Claude is about to do is written in plain English; the exact command
is behind **Details**. Choose how much it may do on its own:

| Mode | What happens |
|---|---|
| **Ask first** (default) | Looking around is free; anything else gets a card |
| **Accept edits** | File edits go through; commands still ask |
| **Plan first** | Claude looks around, then shows a plan for you to approve |
| **Auto** | Claude Code's safety check approves routine actions; risky ones still ask |
| **Full trust** | Nothing asks (hard blocks still apply) |

**Hard blocks, in every mode:** `sudo` and other root access · unlocking SteamOS's read-only
partition · formatting or partitioning disks · deleting your home folder · reading your SSH keys,
Claude's credentials or the sign-in secrets folder.

**Always asks** (outside Full trust): deleting files, stopping services, killing processes,
uninstalling Flatpaks, and Steam scripting that uninstalls things or changes settings.

**Saves come first:** before changing a game's Proton version, installing mods or deleting its files,
Claude snapshots the saves and can put them back. Games with anti-cheat are off limits for file changes.

## Built into Steam

- **Ask Claude on every game page:** *Make it run better*, *Fix a problem*, *Mods and tweaks*,
  *Is it worth playing?*, one press from your library.
- **Crash help:** if a game quits within 90 seconds of launching, a notification offers to find out
  why. Nothing is sent unless you tap it.
- **Screenshots:** take one with Steam's screenshot shortcut, then tap the notification to ask about it.
- **Low battery:** at 20% mid-game, a notification offers to stretch what's left.
- **Background jobs:** scheduled work shows up under **Jobs** in the panel, where you can cancel it.
- **Chats:** reopen or delete past conversations. With *A chat per game* on, each game gets its own
  chat, named after the game.
- **Continue on phone:** a QR code opens the same live session in the Claude app.
- **Plan usage:** your 5-hour and weekly limits, with reset times.
- **Model picker:** Default, Fable, Opus, Sonnet or Haiku, switched mid-conversation.
- **Sign in and out:** sign in with a QR code, and paste the code from your phone through a second
  QR code instead of typing it. **Sign out** is in Settings.
- **Themes:** Claude, Midnight, Tokyo, Minecraft and SteamOS, in Settings › Theme.

---

## Install

**You need**

| | |
|---|---|
| A Lenovo Legion Go S running **SteamOS** (tested only on SteamOS, not the Windows version) | in Game Mode |
| [Decky Loader](https://github.com/SteamDeckHomebrew/decky-loader) 3.2.8+ | the plugin loader |
| A Claude account | Pro or Max subscription (or an API key) |

**Then**

1. Download **[`claude-deck.zip`](https://raw.githubusercontent.com/kvncoliat01/claude-deck-legion/master/updates/claude-deck.zip)**
   (always the newest version; every version is in the
   [updates folder](https://github.com/kvncoliat01/claude-deck-legion/tree/master/updates)).
2. Decky › ⚙ Settings › **Developer** › **Install Plugin from ZIP** (or paste the zip's link into
   *Install Plugin from URL*).
3. Open Quick Access › **Claude**. A **Finish setting up** card walks you through the rest, without
   Desktop Mode:
   - **Install Claude Code** (one tap, official installer)
   - **Sign in** (scan a QR code with your phone; a second QR code lets you paste the code back from
     the phone on your home Wi-Fi)
   - **Set up voice** (optional, about 250 MB: Piper, a voice, and the Whisper model)

**Updates:** Settings › **Check for updates**, then confirm Decky's prompt. No zip or Developer mode
needed again. What changed is in the [changelog](CHANGELOG.md).

> The official Decky store doesn't list AI plugins, so downloads live here on GitHub.

It also still runs on a Steam Deck, with the Deck's L4/R4 and L5/R5 buttons, as in the original.

<details>
<summary><b>Prefer the terminal?</b></summary>

```bash
curl -fsSL https://claude.ai/install.sh | bash   # Claude Code for the deck user
~/.local/bin/claude                               # sign in once
bash scripts/setup-voice.sh                       # optional: voice, no root needed
```
</details>

---

## How it works

```mermaid
flowchart LR
  PAD(["Controller<br/>/dev/hidraw"]) -->|"Y1 + Y2"| BE
  subgraph Steam["Steam client · Game Mode"]
    UI["Decky frontend<br/>panel · chat · cards · pop-ups"]
  end
  UI <-->|"callables + events"| BE["Plugin backend<br/>main.py"]
  BE <-->|"stream-json<br/>messages · approvals · usage"| CC["Claude Code<br/>one long-lived process"]
  CC <-->|"MCP"| MCP["steam_mcp.py"]
  MCP -->|"CEF :8080"| Steam
  BE --- VOICE["whisper.cpp · Piper<br/>pw-record · pw-play"]
  CC <-->|"HTTPS"| API(("Claude"))
```

<details>
<summary><b>Under the hood</b></summary>

- **One Claude Code process** stays alive in bidirectional `stream-json` mode, so replies start fast,
  **Stop** interrupts cleanly, and the model or mode can change mid-chat. Permission requests become
  cards; a `PreToolUse` hook callback enforces the hard blocks.
- **Hold to ask** reads the controller's HID reports from `/dev/hidraw`, alongside Steam rather than
  instead of it. On the Legion Go S it reads SteamOS's virtual controller for the Go S (InputPlumber,
  USB `28DE:12FF`, where Y1 and Y2 are the L4 and R4 bits) and falls back to the Go S controller
  itself (USB `1A86:E310`/`E311`, HID interface 6). The layouts come from
  [InputPlumber](https://github.com/ShadowBlip/InputPlumber) and [hhd](https://github.com/hhd-dev/hhd).
- **Answers over games** go out as a Steam notification, and as a Decky global component that asks
  Steam for its notification layer where that works.
- **Screenshots** come from gamescope, so Claude sees the game, not the pop-up.
- **Steam tools** (`steam_mcp.py`) run JavaScript in Steam's UI context: list, launch and stop games,
  performance settings (checked against the handheld's limits), Proton versions, launch options, save
  backups, and sign-in cards.
- **Voice:** `pw-record` at 16 kHz from the built-in or headset mic, whisper.cpp, and Piper reading
  the reply line by line through `pw-play` as it streams.
- **Updates:** the plugin reads `updates/latest.json` in this public repo (no token) and hands the
  checked zip to Decky, which asks you before installing.
- Nothing touches SteamOS's read-only system. Everything lives in your home folder.

| File | What it is |
|---|---|
| `main.py` | Decky backend: Claude session, approvals, voice, shortcuts, chats, setup, updates |
| `steam_mcp.py` | MCP server with the Steam tools |
| `deck_tools.py` | Screenshots, recording, mic choice, Whisper, Piper, controller reading |
| `src/index.tsx` | Panel, chat page, pop-ups, Steam hooks |
| `src/asks.tsx` · `src/setup.tsx` · `src/theme.ts` · `src/icons.tsx` | Cards, onboarding and updates, themes, icons |
| `tests/` | Tests for the Legion Go S controller, mic choice, updates and sign-in page |
| `updates/` | Release zips and `latest.json` |
</details>

---

## FAQ

<details>
<summary><b>Does it work on the Windows version of the Legion Go S?</b></summary>

No. It needs SteamOS, because Decky Loader and Game Mode only run there. On Windows, Claude Code
itself still runs in a terminal, but this plugin and its buttons don't.
</details>

<details>
<summary><b>Is this made by Anthropic, Lenovo or Valve?</b></summary>

No. It's an unofficial, community-built plugin, based on Ryan Reid's Claude Deck. It drives your own
installed Claude Code with your own account.
</details>

<details>
<summary><b>What does it cost?</b></summary>

The plugin is free and MIT-licensed. Claude usage counts against your Claude plan (Pro or Max) or API
key, the same as using Claude Code anywhere else.
</details>

<details>
<summary><b>Does it work offline?</b></summary>

Listening and speaking run on the handheld, but Claude itself needs an internet connection.
</details>

<details>
<summary><b>Could it get me banned in online games?</b></summary>

It doesn't inject anything into games: it reads the controller alongside Steam, takes screenshots the
way gamescope does, and shows answers through Steam's own notifications. Claude is told to leave the
files of anti-cheat games alone. As with any tool, use common sense.
</details>

<details>
<summary><b>My Bluetooth headphones sound worse while I ask</b></summary>

Bluetooth headphones can only use their mic in headset mode, which has lower sound quality. The plugin
switches to it only while you hold the button and switches back right after. To keep music quality
all the time, set Settings › *Microphone* to *Built-in mic only*.
</details>

<details>
<summary><b>Other languages?</b></summary>

Claude understands and answers in your language when you type. The default speech model is
English-only.
</details>

<details>
<summary><b>Can I use it in Desktop Mode?</b></summary>

The plugin lives in Game Mode's Quick Access menu. In Desktop Mode, just run `claude` in a terminal.
</details>

---

## Develop

SteamOS has no Node, so build anywhere and copy the plugin over:

```bash
npm install
npm run build
python3 -m unittest discover -s tests
```

[CONTRIBUTING.md](CONTRIBUTING.md) has the original project's house rules (controller first, no emoji
in the UI, safety rules live in `main.py`).

## Credits

**Based on [Claude Deck](https://github.com/RyanWReid/claude-deck) by
[Ryan Reid](https://github.com/RyanWReid), built with Claude and released under the MIT License.**
Legion Go S version: kvncoliat01, with Claude. Button layouts from
[InputPlumber](https://github.com/ShadowBlip/InputPlumber) and [hhd](https://github.com/hhd-dev/hhd);
the idea of reading InputPlumber's virtual controller from pull request #1 of the original project.
Standing on [Decky Loader](https://github.com/SteamDeckHomebrew/decky-loader),
[whisper.cpp](https://github.com/ggml-org/whisper.cpp), [Piper](https://github.com/rhasspy/piper),
[qrcode-generator](https://github.com/kazuhikoarase/qrcode-generator), and the Decky plugin community.

<sub>Claude is a trademark of Anthropic, PBC. Lenovo and Legion are trademarks of Lenovo. Steam and
Steam Deck are trademarks of Valve Corporation. This project is not affiliated with or endorsed by any
of them. Released under the [MIT License](LICENSE) (copyright Ryan Reid).</sub>
