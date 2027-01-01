# Downloads

Claude Deck for the Legion Go S running SteamOS; it doesn't work on the Windows version (based on [Claude Deck](https://github.com/RyanWReid/claude-deck) by
Ryan Reid, MIT). What changed in each version is in the [changelog](../CHANGELOG.md).

- [`claude-deck.zip`](https://raw.githubusercontent.com/kvncoliat01/claude-deck-legion/master/updates/claude-deck.zip): the newest version, for a first install.
- `claude-deck-X.Y.Z.zip`: each version.
- `latest.json`: what the plugin's **Check for updates** reads (`version`, bare `zip` file name, `sha256`, `notes`).

First install: Decky › ⚙ Settings › **Developer** › **Install Plugin from ZIP**, or paste the
`claude-deck.zip` link above into **Install Plugin from URL**. After that, use **Check for updates**
in the plugin's Settings.

To publish a new version: bump `version` in package.json, build the zip, add `claude-deck-X.Y.Z.zip`,
replace `claude-deck.zip` with it, and update `latest.json` (version, zip name, sha256).
