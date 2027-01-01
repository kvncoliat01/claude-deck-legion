# Contributing

Thanks for helping. This is the Legion Go S version (SteamOS only, not the Windows version) of
[Claude Deck](https://github.com/RyanWReid/claude-deck) by Ryan Reid; these house rules come from
the original project. A few things that keep this plugin pleasant on a handheld:

- **Controller first.** Everything must be reachable with the d-pad and A/B. Check focus order.
- **No emoji in the UI.** Use the icon set in `src/icons.tsx`; colors come from `src/theme.ts` variables.
- **Safety rules live in `main.py`** (`SAFE_TOOLS`, `DENY_BASH`, `ASK_BASH`, `deck_policy`). Loosening
  them needs a clear reason in the PR.
- **Test on a real Legion Go S running SteamOS** in Game Mode, and run `python3 -m unittest discover -s tests`.
  Settings › *Show controller input* shows what the plugin reads from the buttons. A change must keep
  the Steam Deck working too. `scripts/deploy.sh` and `scripts/deckctl.py` are the original project's
  Steam Deck tools (they expect `deck@steamdeck`; set `DECK_HOST` for your Legion).
- **Shipping a version:** bump `version` in package.json, build the zip, and update `updates/`
  (see [updates/README.md](updates/README.md)) and [CHANGELOG.md](CHANGELOG.md).
- Keep the backend stdlib-only: Decky runs `main.py` in its own Python.

Bug reports: include your handheld, SteamOS, Decky, plugin and `claude --version`, the text in
*Show controller input* for button problems, and the plugin log
(`journalctl -u plugin_loader | grep -i claude`).
