# Changelog

This fork of [Claude Deck](https://github.com/RyanWReid/claude-deck) by Ryan Reid adds Legion Go S
support. Downloads are in the [updates folder](updates/).

## v1.0.21
- The FPS slider now follows Claude's cap on the Legion Go S (Kevin confirmed on v1.0.20: 90 FPS in the game and on the slider).
- FPS caps work the way Quick Access sets them on the Legion Go S. There, the frame-limit slider and switch are Steam's gamescope_app_target_framerate and gamescope_disable_framelimit settings; the older per-game FPS setting and gamescope's property don't follow them (Kevin's game ran at 120 FPS while the old property read 60). Claude now sets, removes and reads the cap there, reports no cap when the limit is off, and doesn't wait for Steam's performance store, which can take minutes to load after Decky restarts. When a TDP limit is on, Claude mentions it can hold the FPS below the cap.
- After switching games, SteamOS can keep the last game's TDP limit in the hardware while Steam shows the new one (Silksong showed 15 W, the Legion stayed at 11). Claude now checks the hardware too: if you ask for the limit Steam already shows and the hardware differs, it switches the limit off and on so it really applies. Claude also mentions the mismatch when it sees one.
- Claude stops cleanly when Decky restarts after Claude has been used, within about 2 seconds. It asks Claude's process to close right away, sends nothing to Decky while it stops, and a timer on its own thread ends anything left after 2 seconds, even if the rest of the plugin has stalled.
- Steam saves the TDP limit per game, so Claude always says which game a TDP limit applies to, or that it went into the general profile that every game without its own profile uses.
- Claude no longer runs its own command to check the power limit after a TDP change, which needed an extra approval. The change's result already includes it.
- Y1 + A and Y1 + B do nothing for the first 1.5 seconds after an approval appears, so a second press meant for the previous approval can't answer the next one (Kevin saw one allowed a second after it showed). The card says "One moment" until the buttons are ready.
- Approve with the controller. Over a game, the Allow or Deny pop-up showed but taps went through to the game. Now hold Y1 and press A to allow, or hold Y1 and press B to deny. The back paddle has to be held, so a plain A or B meant for the game never answers it, and only a press made after the pop-up appears counts. The pop-up says so. Questions and plans still wait in the Claude panel.
- If an approval comes while the Claude panel is open, its pop-up now shows as soon as the panel closes, so a change never sits waiting with no pop-up. The Decky log now says when an approval arrives, when its pop-up shows and why one didn't.
- Fixed the real reason the pop-up didn't show over games: the game's own library page, which stays open behind a running game, counted as looking at Claude, so every approval (and its notification) waited in the panel. Over a game the pop-up now always shows, even with the panel open; answering either one closes both.
- While an approval pop-up is up over a game, the game gets no controller input, so Y1 + A only answers the pop-up. Claude takes Steam's virtual gamepad for itself until the approval is answered, closed or 3 minutes pass, and always lets go when it stops. The pop-up also asks Steam for input focus another way when Steam's usual over-game hook isn't found.
- No notifications while an approval waits over a game. Where Steam's over-game hook isn't found (the Legion), the approval opens in the Quick Access menu on Claude's panel instead, so it stays on screen until you answer it and the game gets no buttons. Focus starts on a hint line, so a plain A does nothing; Y1 + A allows, B or Y1 + B denies, you can tap Allow or Deny, and the menu closes by itself after the answer.
- Turning on the per-game profile works. On the Legion, Claude said it was already on when it wasn't, because Steam leaves that switch out of the profile it reports. Claude now checks which profile Steam is using.
- TDP fixes for the Legion Go S. Claude no longer refuses TDP changes because Docky is installed: Docky only counts as in charge when its TDP enforce setting is on. TDP limits use the Legion's real range, 5 to 33 W (from the firmware where it says), not the 15 W cap of an older setting. Claude reads and changes the TDP limit switch Steam actually uses, can turn it on or off with or without a wattage, and counts it done only once Steam shows it. When the switch is off, Claude says there's no TDP limit instead of quoting the saved watts. After a change, Claude checks that the firmware's power limit followed. Right after Decky restarts, when Steam's settings aren't loaded yet, Claude waits a few seconds and then says to try again, instead of using the wrong setting. get_performance also shows the power limit the firmware is applying right now. On the Legion, Steam keeps these settings somewhere other than where older Steam did, so Claude reads them there and writes them the way Steam's own settings do. Claude's status line for each message shows the TDP limit from the same switch, and the result of a TDP change includes the Legion's power limit, so Claude doesn't need an extra command to check it.
- Claude stops within about 3 seconds when Decky restarts or installs an update, so Decky no longer force-closes it after 5 seconds. The Decky log shows how long each part took to stop.

## v1.0.20
- Teach the FPS slider found where the slider saves. Kevin's Legion Go S report (slider moved from 77 to 63) showed it: the Quick Access slider saves the frame limit with Steam's client settings call, as a one-field settings message that held 63. Teach now learns that message, and when Claude sets an FPS cap it sends the same message with its number, so the slider shows Claude's cap. Teach once more after updating.
- Remote debug (SSH) one-time setup is now a short command: the rule is saved as a small script in your home folder, so it's `sudo bash ~/.local/share/claude-deck/ssh-setup.sh`. When SSH is already on, Settings shows the easiest way first: one command to run on your PC (`ssh -t deck@<address> 'sudo bash ...'`), typing your Legion password when asked. Konsole stays as the other way.

## v1.0.19
- Remote debug (SSH) works from Game Mode. v1.0.18's switch was refused ("Access is denied") because the plugin doesn't run as root, and it won't ask for root. Now, the first time you turn it on, Settings shows one line to paste once in Konsole (Desktop Mode, with your own sudo password). It adds a polkit rule that lets your user start and stop the SSH service, and nothing else. After that the switch turns SSH on and off from Game Mode and shows the address to connect to. Off only stops SSH; it never changes whether SSH starts at boot. The rule lives in `/etc/polkit-1/rules.d/49-claude-deck-sshd.rules`, which survives reboots; a SteamOS reset or reinstall removes it, and then the switch shows the line again.

## v1.0.18
- Teach the FPS slider, third try. On the Legion Go S the slider changed the game's FPS while Steam's performance settings, its state updates and gamescope's property all stayed at 60, so none of v1.0.17's watchers saw it. Teach now also reads what the Quick Access sliders show on screen (so it knows the number you picked, like 77) and watches every Steam client call, not only the performance ones. If one of them carries your number, Claude learns it and replays it with its own cap. If nothing does, the failure says what the slider showed, and Send report includes the on-screen slider values and every call seen, so the next fix can aim at the right place.
- Performance check moved lower in Settings, under Send report and Report uploads.
- Remote debug (SSH) in Settings, for testing: turns SteamOS's SSH server on so a PC on your home network can watch Steam live, and shows the address to connect to. It's off by default, and turning it off stops and disables SSH again. Claude Deck never sets or stores a password; if none is set, it says to run `passwd` once in Konsole in Desktop Mode.

## v1.0.17
- Report uploads: when you save the token from your phone, the Report uploads window on the handheld closes by itself and says "Report token saved". Before, it stayed open with the old status until you closed and reopened it.
- Teach the FPS slider also watches the store's raw state (`m_msgState`), where the Legion Go S report showed the frame limit living. On the Legion, Steam's own slider calls can't be watched directly, so v1.0.16's teach saw only a state update and learned nothing. Now a frame limit that changes in the state is enough: Claude then moves the slider through Steam's own setter and checks the state reads back the new cap. The report also lists the numbers in Steam's state updates during teaching.

## v1.0.16
- Teach the FPS slider now works when the slider doesn't go through the settings call v1.0.15 watched (on the Legion Go S it saw nothing while the slider set the real cap to 43). For 30 seconds it watches every Steam page, the Quick Access menu's included: performance calls, the performance store's setters and its settings. Any number you set counts, not only 43. If it still sees nothing, it says what it watched and saves a log in `~/.local/share/claude-deck/teach-slider.json`.
- Teaching stays one-time: what Claude learns is saved in your home folder (`~/.local/share/claude-deck/fps-slider.json`), which plugin updates don't touch. If Steam stops taking the saved setting (a Steam update may have moved it), Claude says so and asks you to teach the slider again.
- Performance change log and Send report: every FPS cap, refresh rate or TDP change Claude makes is logged with the time, what was asked, the routes tried, what Steam and gamescope read back, and the result (`~/.local/share/claude-deck/perf-changes.jsonl`, newest 200). One tap on Settings > Send report runs a fresh performance check, puts it together with the log and the FPS slider teaching, copies the report to the clipboard and saves it to `~/.local/share/claude-deck/report.json`. If the clipboard doesn't take it, the report opens with a Copy button. With a token set in Settings > Report uploads, the report is also uploaded to a private reports repo (see the README); the token needs Contents: Read and write on that repo only, stays on the handheld and never goes into a report. Nothing is uploaded, and tokens and personal details are left out.
- Low-battery notice fixed: it kept coming back and a tap did nothing. It now shows once each time the battery drops to 20% or below on battery power, and comes back only after charging or going above 25%. A tap sends Claude the request to stretch the battery right away; any FPS, refresh or TDP change still asks first with the Allow or Deny pop-up.
- The Allow or Deny pop-up for Claude's performance changes now shows over the game, drawn the same way as the answer caption, and takes the controller while it's up. Focus starts on Deny, B denies, and nothing is allowed without pressing Allow. Outside a game it still opens as a Steam dialog.

## v1.0.15
- **Permission pop-up:** when Claude needs your OK for a step (like an FPS cap or TDP change), a pop-up with **Deny** and **Allow** shows where you are, over the game too, so you can answer with the controller. Focus starts on Deny, B denies, and nothing is allowed unless you press Allow. If you leave it, nothing happens and the card still waits in the Claude panel. Questions and plans stay in the panel. Turn it off in Settings > Permission pop-up.
- **Teach the FPS slider** (Settings): tap it, then set the Quick Access frame-limit slider to the number shown within 30 seconds. Claude learns which Steam setting the slider uses, and from then on an FPS cap Claude sets also moves the slider, so it shows Claude's number and doesn't send its old one back.

## v1.0.14
- The FPS cap now also goes to gamescope the way Steam sends it: gamescope's app frame-rate override (the call behind the Quick Access slider, via `gamescopectl debug_set_fps_limit`). v1.0.13 only set gamescope's older GAMESCOPE_FPS_LIMIT property, which Steam's own override replaces whenever Steam re-applies its settings. The property is still set too, as a fallback and for reading back.
- Steam can put its own slider value back when it re-applies its settings, for example when the Quick Access menu opens. If the game goes back to the slider's number, Claude says so instead of blaming the game.
- The Performance check now lists every FPS and frame-rate value it finds in Steam's settings, to find where the Quick Access slider keeps its number on this SteamOS.

## v1.0.13
- Hold to ask and dictate now show a mic in the bottom-right corner of the screen, over the game, in place of the "Listening…" text bar:
  - **Ready** (grey ring): the buttons are down and the mic is starting.
  - **Listening** or **Dictating** (filled and pulsing): talk now, let go to send.
  - **Sending** (blinking): Claude got it and is working on it.
- If this Steam version can't draw over the game, a short notification with the mic shows instead.
- Fixed: the FPS cap could read as "already set" from Steam's settings while the game kept another cap (seen on the Legion Go S: Steam said 60, the game stayed at 57). The cap the game gets is gamescope's own frame limiter (Game Mode's compositor), so Claude now also sets that limiter and reads it back, and it decides whether the change worked and whether it was already set. Steam's settings are still updated the way the Quick Access menu does it.
- get_performance and the Performance check now show gamescope's frame limiter next to Steam's setting.

## v1.0.12
- Version bump only: the same code as v1.0.11, released as v1.0.12.

## v1.0.11
Built from a Performance check report from a Legion Go S (VRR on, default profile, 15/30/60 FPS steps, TDP 3-15 W, no manual refresh rate).
- An FPS cap, refresh rate or TDP change only counts once Steam itself sends a state update after the change that shows the new value. If only Steam's local copy changed, Claude says Steam didn't confirm applying it.
- With variable refresh rate (VRR) on, any FPS cap from 10 up is allowed, as on the Quick Access slider (it was limited to 15, 30 and 60).
- On handhelds where Steam reports manual refresh rate as unavailable (the Legion Go S), Claude says so up front instead of trying.
- Automatic fallback for the FPS cap and TDP: Claude first uses the same setter as the Quick Access slider. If Steam doesn't confirm the new value, it quietly sends Steam a settings update directly (SteamClient.System.Perf.UpdateSettings) and tries again. It only reports a failure when both routes fail, and then says what Steam still shows. The result says which route worked.
- A value that's already set is reported as already set, with nothing sent.
- The result names the running game and the profile Steam uses (default or per-game).

## v1.0.10
- Fixed: an FPS cap set by Claude could show as done while the Quick Access menu and the game kept the old cap (seen on the Legion Go S). Newer Steam builds run several UI contexts with the same name, each with its own copy of the performance settings; Claude could write to one the Quick Access menu doesn't use. Steam tools now run in the context where Decky and the Quick Access menu run, so a change is made, and read back, where the menu reads it.
- New **Performance check** button in Settings (and a read-only `perf_check` tool): Claude lists what each Steam UI context shows for the running game's performance profile, global settings, limits and the store's methods, and saves it to `~/.local/share/claude-deck/perf-check.json`. Use it when a setting doesn't stick.

## v1.0.9
- Fixed: changing the FPS cap could say it worked while the game kept its old cap (seen on the Legion Go S at 50 FPS). Every FPS cap, refresh rate and TDP change is now read back from Steam, and Claude only says it worked when Steam shows the new value; otherwise it says plainly that it didn't take and what Steam still shows.
- When Steam's usual call doesn't take, the other form of it is tried once.
- The FPS cap must be one Steam offers at the current refresh rate (the same list as the Quick Access slider); Claude now says which caps are on offer instead of sending one Steam ignores. The refresh rate is set before the FPS cap when both change.

## v1.0.8
- Fixed: changing the FPS cap (and every other Steam tool) failed on newer SteamOS with "Cannot read properties of undefined (reading 'push')". Newer Steam builds no longer have the webpack global the tools looked up first; they now look it up only when it exists and fall back to Decky's own module search.
- Claude connects to the same Steam UI tab Decky uses, when Steam shows more than one.
- Each performance change checks that this Steam build has the control first, and errors now say what's missing in plain words, with the Quick Access Performance tab as the way to do it by hand.
- Steam's battery, game start/stop and screenshot hooks start one by one, so one missing hook no longer turns off the others.

## v1.0.7
- New **Make it smoother** button under Now playing. When a game feels laggy, tap it: Claude reads the game's performance settings, looks up recommended Legion Go S / SteamOS settings for that game online (in-game graphics too), and suggests a short list with where each tip came from. FPS cap, refresh rate and TDP changes still ask you first; in-game settings are listed for you to set. A TDP plugin's settings are left alone.

## v1.0.6
- Changing the TDP, FPS cap or refresh rate always asks you first with an approval card (Full trust aside), also from the low-battery offer.
- If a TDP plugin like SimpleDeckyTDP or PowerTools is installed, Claude reads what it has set for the game, tells you, and doesn't override it. Changes go through that plugin's own panel. With no TDP plugin installed, nothing else changes.

## v1.0.5
- Signing out clears the Session and Week usage, your account info and the phone link. They stay gone after you reopen the panel.
- While signed out, the panel shows only the sign-in card, Theme, Show controller input and Check for updates. Everything else comes back after you sign in.

## v1.0.4
- The Update button goes away once that version is installed.
- Pressing Update when you're already up to date checks again instead of showing "No update to install".
- Check for updates reads GitHub's latest version directly, so a new release shows up right away.

## v1.0.3
- Refresh rate and TDP changes are checked against the Legion Go S's own limits, not the Steam Deck's.
- The battery is found even if it isn't named like the Deck's, and the low-battery alert works either way.
- Claude knows it's on a Legion Go S: its screen, TDP limits and buttons.

## v1.0.2
- Answers from hold to ask pop up over your game as a Steam notification, with no need to open the side panel.
- New setting: Answer pop-up in games (caption, notification, or both).
- Other pop-ups, like approval requests, now show during games too.

## v1.0.1
- New Sign out button in Settings. It asks you to confirm, signs Claude out and shows the sign-in screen again.

## v1.0.0
- First release of the fork, for the Lenovo Legion Go S on SteamOS.
- Hold to ask (Y1 + Y2), dictation (Y1 + View) and Record new combo work with the Go S buttons.
- Check for updates in the plugin's Settings; installs only after you confirm Decky's prompt.
- Show controller input: live readout of the buttons the plugin sees.
- Microphone: Bluetooth headset mic only while you hold the button, built-in mic otherwise.
- Sign in from your phone with a second QR code.
- Each game's chat is named after the game.
- On a Steam Deck it works as before.
