# PAYDAY 3 Mod Manager

![PAYDAY 3 Mod Manager logo](webui/assets/app-logo.png)

A dependency-free Windows desktop manager for locally stored PAYDAY 3 mod packages. Its modern Steam/Discord-style interface runs locally and opens as a standalone app window. It deploys a selected profile into the game folders, hashes the enabled packages, and lets a group check in to one private session before launching together.

It can download supported packages from its trusted-source catalogue, but it never executes them, injects into the game, modifies matchmaking, or disables anti-cheat. It cannot make an unsafe mod safe: use only mods whose authors explicitly say they support your intended online use.

## Requirements

- Windows 10 or later
- PAYDAY 3 installed through Steam
- Microsoft Edge, used to open the local app window
- Python 3.12 when running from source or building the executable
- The Python standard library only at runtime (`requirements.txt`)
- PyInstaller and Pillow from `requirements-dev.txt` when building a release

## What it supports

- Package libraries with repeatable, named profiles that can be created, duplicated, switched, and deleted from Settings.
- Explicit **Enable** and **Disable** controls for each package in the active profile.
- `.pak` package deployment to `PAYDAY3/Content/Paks/~mods`.
- UE4SS package deployment to `PAYDAY3/Binaries/Win64/Mods` (or `WinGDK/Mods`) and controlled `mods.txt` enablement.
- Collision protection: unmanaged game files are never overwritten; changed manager-owned files are left in place rather than silently deleted.
- **Prepare clean online** removes only the files this manager previously deployed and disables its UE4SS entries; it leaves your package library untouched.
- SHA-256 shared manifests. Every package's ID, version, and full package content must match.
- Private session codes and a host-only readiness roster. The relay stores only manifest data, display names, and status (`MATCH` / `MISMATCH`).

PAYDAY 3’s community documentation describes UE4SS as requiring a PAYDAY 3-specific build and configuration, with its `Mods` directory and loader files under the game binary directory. The manager detects that layout automatically. If it is missing, a startup reminder can install the approved **PD3 UE4SS / Allow Pak Mods** package from ModWorkshop into `Binaries/Win64` or `Binaries/WinGDK`. Existing conflicting files are backed up before replacement, and the required loader files are verified afterward. [Moolah Modding](https://moolah.dev/docs/getting-started/ue4ss/) [ModWorkshop](https://modworkshop.net/mod/44048)

## Start it

For normal use, download `PAYDAY3ModManager.exe` from the latest GitHub release and run it. The executable is portable: it stores profiles, downloaded packages, and encrypted Nexus credentials under `%APPDATA%\PD3ModManager`, not beside the executable.

Windows may show a SmartScreen warning because community releases are not code-signed. Verify the accompanying SHA-256 checksum before running the file.

### Run from source

Double-click [Start Mod Manager.cmd](Start%20Mod%20Manager.cmd), or run:

```powershell
py -3 modern_manager.py
```

### Run tests

```powershell
py -3.12 -m unittest -q
```

### Build the Windows executable

Install the pinned build dependency with Python 3.12, then run the release script:

```powershell
py -3.12 -m pip install -r requirements-dev.txt
powershell -NoProfile -ExecutionPolicy Bypass -File .\build_release.ps1
```

The tested executable and checksum are written to `dist/`.

For a LAN group, start the relay on the host computer and use its LAN address in the app:

```powershell
py -3 relay_server.py --host 0.0.0.0 --port 8787
```

The manager starts its default `127.0.0.1:8787` relay automatically when you test the connection or create a session, so a separate relay window is not required for local testing. Double-click [Start Relay.cmd](Start%20Relay.cmd) only when you want to run it independently. For internet use, deploy `relay_server.py` behind HTTPS and access controls. It is an in-memory reference relay: sessions expire after 12 hours and are lost when it restarts.

## Package format

Create one folder per package in a separate library folder. Each needs `mod.json` and a non-empty `payload` folder.

```
My PD3 Package Library/
  my-hud/
    mod.json
    payload/
      MyHud.pak
      MyHud.utoc
      MyHud.ucas
```

Example `mod.json` for a pak package:

```json
{
  "id": "my-hud",
  "name": "My HUD",
  "version": "1.2.0",
  "author": "Example Author",
  "description": "A client-side HUD enhancement.",
  "source_url": "https://example.com/my-hud",
  "icon": "icon.png",
  "multiplayer": "safe",
  "online_scope": "client_side",
  "deployment": "pak",
  "dependencies": []
}
```

`payload` is the default payload folder. Pak payload files are copied beneath `Content/Paks/~mods`, preserving subfolders. Set `multiplayer` to `safe` only when the mod author expressly supports it. The other accepted values are `unknown`, `local_only`, and `unsafe`; those can be managed locally but cannot be put in an online profile.

`online_scope` describes how the package is expected to work online:

- `client_side` — HUD, cosmetic, audio, or other author-confirmed local changes. It may differ between online players and is not added to the group fingerprint.
- `shared` — a package every player in the group must deploy identically. It is included in the session fingerprint and roster check.
- `offline_only` — never accepted in an online profile.

Existing packages marked `multiplayer: "safe"` default to `client_side` when `online_scope` is omitted.

Use `author`, `description`, `source_url`, and an optional package-root `icon.png` to populate the library’s visual detail panel. Icons are read locally from the imported package; a neutral placeholder is used if an icon cannot be displayed.

For UE4SS packages, use this form. Install and verify UE4SS first; the manager requires its existing `Mods/mods.txt` file and will only change the entries named by its own packages.

```json
{
  "id": "my-ue4ss-mod",
  "name": "My UE4SS Mod",
  "version": "1.2.0",
  "multiplayer": "safe",
  "online_scope": "shared",
  "deployment": "ue4ss",
  "loader_name": "MyUE4SSMod",
  "dependencies": []
}
```

Its `payload` contents are copied to `Binaries/Win64/Mods/MyUE4SSMod` (or `WinGDK`). `loader_name` must match the UE4SS mod name in `mods.txt`.

## In-app mod catalogue

The **Discover** page shows PAYDAY 3 mods from ModWorkshop and Nexus Mods directly in the manager, including thumbnails, authors, versions, descriptions, categories, tags, endorsements or likes, and download counts. Search and sorting happen inside the app, and more cards load automatically as you scroll. Covers load only near the visible area; proxied ModWorkshop animations are frozen into lightweight static thumbnails to keep long catalogues responsive. Click a card for its full description, image gallery, statistics, installation instructions, and changelog. Press **Install** to download and safely convert a supported PAK or UE4SS archive into a local package. Installation never enables or deploys the mod automatically.

Every catalogue card has a conservative compatibility badge. **Multiplayer** is shown only when the source explicitly tags the package as client-side, meaning other players should not need it. Everything else defaults to **Offline** until its author explicitly confirms client-side online support. This is guidance, not an anti-cheat guarantee.

Installed catalogue items expose separate **Enable/Disable** and **Uninstall** controls. Enable changes the active profile, **Apply profile** synchronizes enabled payloads into the game folder, and Uninstall removes the package plus any manager-recorded deployed files. Enabling a package also enables its installed required dependencies; disabling or uninstalling a dependency disables affected dependents so profiles do not become silently invalid. A library-only package with no recorded deployment can be uninstalled even before a game folder is selected. Archives are checked for unsafe paths, links, file-count limits, expanded-size limits, and supported PAYDAY 3 payloads before entering the library.

The Nexus tab starts with its public PAYDAY 3 feed. For the expanded catalogue and supported direct downloads, generate a **Personal API Key** from [Nexus Mods Account Settings → API Access](https://www.nexusmods.com/users/myaccount?tab=api+access) and paste the complete displayed value into Discover. Current Nexus Personal API Keys may contain symbols such as `+`, `=`, and `--`; paste them unchanged. **Remember securely** is enabled by default: after Nexus validates the key, Windows DPAPI encrypts it for the current Windows account and the manager reconnects automatically on later launches. Uncheck it for session-only use, or press **Disconnect & forget** to remove both the saved and in-memory copies. Rejected credentials are never saved. Nexus may restrict direct downloads by account tier; if a download is unavailable, use **Manual Download** on Nexus and then **Import reviewed ZIP** in the manager.

Use **Import reviewed ZIP** only for a manager-ready package archive containing one top-level `mod.json` and `payload/` folder. ZIP imports are checked for unsafe paths, excessive file count, and excessive uncompressed size. An imported package stays disabled until you explicitly enable it in the active profile and press **Apply profile**; importing never deploys or executes it.

## Multiplayer workflow

1. Every player uses author-confirmed `client_side` packages as they choose. Every `shared` package must be the same version and content for the group.
2. Each player chooses their PAYDAY3 folder and presses **Apply profile to game** while the game is closed.
3. Open **Multiplayer** and run the preflight. It checks the game folder, enabled packages, applied deployment, and relay connection.
4. The host presses **Create session**, then uses **Copy invite** to share both the session code and relay address. Recent codes are remembered locally for convenience.
5. Other players enter the code and press **Join and check in**. A mismatch panel lists missing, extra, and changed shared packages so the player knows what to fix.
6. The host roster refreshes automatically, counts ready/mismatched/stale players, and keeps active players fresh with a quiet heartbeat. Use **Re-check mods** after changing and applying a profile.
7. The host can close the session for everyone. Other players can leave without leaving a stale roster entry.

A `MATCH` proves the checked **shared** package list, versions, and package content match. It does not guarantee the game version, the loader version, other manually installed files, or a mod’s online safety. Keep the game and loader versions aligned and follow the mod author’s instructions.

## Clean online play

If you want to play without manager-deployed packages, close the game and press **Prepare clean online**. This safely removes only the manager's recorded package files and turns off its UE4SS package entries. It does not remove a separately installed loader, manually installed mods, overlays, or any other third-party software, and it cannot promise what any anti-cheat service will permit. Use a clean, supported game installation and the game publisher's rules for online play.

## Safety and scope

The manager does not touch game networking, lobbies, achievements, anti-cheat, or credentials. The relay transfers no game data or mod files. It is built for consenting groups synchronizing allowed client-side content; it is not a way to force incompatible or unsafe mods into public multiplayer.

## Project structure

```
modern_manager.py          Current local web UI and Windows launcher
payday3_mod_manager.py     Legacy Tk desktop UI
mod_core.py                Library scan, ZIP import, and safe deployment
mod_sources.py             ModWorkshop / Nexus catalogue and installers
relay_server.py            In-memory multiplayer manifest relay
secure_store.py            Windows DPAPI storage for a saved Nexus key
webui/                     HTML, CSS, JS, and app logo
test_manager.py            Unit tests
requirements.txt           Runtime dependency note (stdlib only)
requirements-dev.txt       Pinned build dependencies
PAYDAY3ModManager.spec     PyInstaller build spec
build_release.ps1          Windows release build script
```

## License

This repository does not currently include a license file on `main`. Until a license is added, reuse of the source is not granted by default.
