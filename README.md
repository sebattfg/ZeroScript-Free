Its fork, not product. Original to authors. Ignore master branch, use the release branch (1.6.0)

---

## INSTRUCTION:

1. Download ZIP (Code -> Download ZIP, because no release is made for this)
2. Unpack in any folder, better name the folder "ZeroScript"
3. Install Extension in Chromium (needs dev mode switched on)
4. Windows: double-click the **ZeroScript Bridge** shortcut in the root (it points to `Client\start.bat`; the icon source lives in `assets\icon.ico`) - or run `Client\start.bat` directly. macOS: `Client/MacOS_Start.command`.
5. Open Roblox Studio with a place
6. Switch on / enable the MCP server

Note: the root stays clean - no scripts. Everything lives in `Client\` (the
maintained bridge and launcher) and `Extension\` (the browser extension).
`assets\` holds branding files, `Extension\core\failure_leads.json` is a dev
reference. See `Client/README.md` and `Extension/README.md` for details.
