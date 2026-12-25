"""Modern local web front end for PAYDAY 3 Mod Manager."""

from __future__ import annotations

import argparse
import csv
import hashlib
import html
import json
import mimetypes
import os
import re
import shutil
import subprocess
import struct
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from mod_core import APP_DIR, Mod, apply_profile, build_manifest, deployment_matches, import_package_archive, package_has_recorded_deployment, resolve_game_root, scan_library, sha256_file
from mod_sources import catalogue_detail as source_catalogue_detail
from mod_sources import PD3_UE4SS_MOD_ID, PD3_UE4SS_REQUIRED, catalogue_full_image, catalogue_thumbnail, install_modworkshop, install_nexus, install_pd3_ue4ss, list_modworkshop, list_nexus, validate_nexus_key
from relay_server import RelayHandler
from secure_store import delete_secret, load_secret, save_secret

APP_VERSION = "1.0.0"
ROOT = Path(__file__).resolve().parent
WEB_ROOT = ROOT / "webui"
STATE_FILE = APP_DIR / "state.json"
NEXUS_KEY_FILE = APP_DIR / "nexus-key.dat"


def json_bytes(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


class Service:
    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.state = self.load_state()
        self.mods: dict[str, Mod] = {}
        self.host_token = ""
        self.active_code = ""
        self.nexus_key = load_secret(NEXUS_KEY_FILE)
        self.nexus_user: dict[str, Any] = {}
        self.catalog_cache: dict[tuple[str, str, str, int], tuple[float, dict[str, Any]]] = {}
        self.catalog_detail_cache: dict[tuple[str, str], tuple[float, dict[str, Any]]] = {}
        self.install_jobs: dict[str, dict[str, Any]] = {}
        self.game_starting_until = 0.0
        self.local_relay: ThreadingHTTPServer | None = None
        self.local_relay_thread: threading.Thread | None = None
        self.session_role = ""
        self.session_status = ""
        self.session_expires_at = 0
        self.session_participant_count = 0
        self.session_compatibility: dict[str, Any] = {}
        self.session_fingerprint = ""
        self.last_heartbeat = time.time()
        self.heartbeat_seen = False
        self.initialize_paths()
        self.scan()

    def load_state(self) -> dict[str, Any]:
        try:
            value = json.loads(STATE_FILE.read_text(encoding="utf-8"))
            if isinstance(value, dict):
                value.setdefault("profiles", {"Default": []})
                value.setdefault("active_profile", "Default")
                value.setdefault("player_tokens", {})
                value.setdefault("hide_launch_warning", False)
                return value
        except (OSError, json.JSONDecodeError):
            pass
        return {"profiles": {"Default": []}, "active_profile": "Default", "player_tokens": {}, "relay_url": "http://127.0.0.1:8787", "hide_launch_warning": False}

    def save(self) -> None:
        APP_DIR.mkdir(parents=True, exist_ok=True)
        temporary = STATE_FILE.with_suffix(".tmp")
        temporary.write_text(json.dumps(self.state, indent=2), encoding="utf-8")
        temporary.replace(STATE_FILE)

    @staticmethod
    def valid_game(path: Path) -> bool:
        return any((candidate / "Content").is_dir() and (candidate / "Binaries").is_dir() for candidate in (path, path / "PAYDAY3"))

    @staticmethod
    def game_processes() -> list[int]:
        process_names = ("PAYDAY3-Win64-Shipping.exe", "PAYDAY3Client-Win64-Shipping.exe")
        found: set[int] = set()
        for name in process_names:
            try:
                result = subprocess.run(
                    ["tasklist", "/FI", f"IMAGENAME eq {name}", "/FO", "CSV", "/NH"],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=8,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
            except (OSError, subprocess.TimeoutExpired):
                continue
            for row in csv.reader(result.stdout.splitlines()):
                if len(row) >= 2 and row[0].casefold() == name.casefold():
                    try:
                        found.add(int(row[1].replace(",", "")))
                    except ValueError:
                        pass
        return sorted(found)

    def game_status(self) -> str:
        if self.game_processes():
            self.game_starting_until = 0.0
            return "running"
        return "starting" if time.time() < getattr(self, "game_starting_until", 0.0) else "stopped"

    def steam_executable(self) -> Path | None:
        candidates = [
            Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Steam" / "steam.exe",
            Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Steam" / "steam.exe",
        ]
        return next((candidate for candidate in candidates if candidate.is_file()), None)

    @staticmethod
    def validate_pak(path: Path) -> str:
        try:
            length = path.stat().st_size
            if length < 204:
                return "PAK file is incomplete"
            with path.open("rb") as stream:
                stream.seek(-204, os.SEEK_END)
                footer = stream.read(204)
                magic, version, index_offset, index_size, expected_hash = struct.unpack("<IIqq20s", footer[:44])
                if magic != 0x5A6F12E1:
                    return "PAK footer is invalid or unsupported"
                if not 1 <= version <= 12:
                    return f"PAK version {version} is not supported"
                if index_offset < 0 or index_size <= 0 or index_offset + index_size > length - 204:
                    return "PAK index points outside the file"
                stream.seek(index_offset)
                digest = hashlib.sha1()
                remaining = index_size
                while remaining:
                    chunk = stream.read(min(1024 * 1024, remaining))
                    if not chunk:
                        return "PAK index is truncated"
                    digest.update(chunk)
                    remaining -= len(chunk)
                if digest.digest() != expected_hash:
                    return "PAK index checksum failed"
        except OSError as error:
            return f"PAK file cannot be read: {error}"
        return ""

    @staticmethod
    def previous_signature_crash() -> str:
        crash_root = Path(os.environ.get("LOCALAPPDATA", "")) / "PAYDAY3" / "Saved" / "Crashes"
        try:
            contexts = sorted(crash_root.glob("*/CrashContext.runtime-xml"), key=lambda item: item.stat().st_mtime, reverse=True)
            if not contexts:
                return ""
            text = html.unescape(contexts[0].read_text(encoding="utf-8", errors="ignore"))
            match = re.search(r"Pak master signature table check failed for pak ['\"]?([^<'\"]+\.pak)", text, re.IGNORECASE)
            return Path(match.group(1).replace("\\", "/")).name if match else ""
        except OSError:
            return ""

    def ue4ss_status(self) -> dict[str, Any]:
        game_value = str(self.state.get("game_folder", ""))
        game = Path(game_value) if game_value else Path()
        if not game_value or not self.valid_game(game):
            return {"installed": False, "game_ready": False, "version": "", "binary_folder": "", "missing": list(PD3_UE4SS_REQUIRED), "source_id": PD3_UE4SS_MOD_ID}
        try:
            _root, _pak_root, mods_root = resolve_game_root(game)
            binary = mods_root.parent
        except ValueError:
            return {"installed": False, "game_ready": False, "version": "", "binary_folder": "", "missing": list(PD3_UE4SS_REQUIRED), "source_id": PD3_UE4SS_MOD_ID}
        missing = [relative for relative in PD3_UE4SS_REQUIRED if not (binary / Path(relative)).is_file()]
        return {
            "installed": not missing,
            "game_ready": True,
            "version": str(self.state.get("ue4ss_version", "detected" if not missing else "")),
            "binary_folder": str(binary),
            "missing": missing,
            "source_id": PD3_UE4SS_MOD_ID,
        }

    def mod_health(self) -> dict[str, Any]:
        issues: list[dict[str, str]] = []
        selected = set(self.selected_ids())
        planned_files: dict[tuple[str, str, str], tuple[str, str, str]] = {}
        reported_conflicts: set[tuple[str, str]] = set()
        for mod_id in sorted(selected):
            mod = self.mods.get(mod_id)
            if not mod:
                issues.append({"mod_id": mod_id, "name": mod_id, "severity": "error", "message": "Enabled package is missing from the library"})
                continue
            if mod.error:
                issues.append({"mod_id": mod.id, "name": mod.name, "severity": "error", "message": mod.error})
                continue
            payload_files = [item for item in mod.payload.rglob("*") if item.is_file()]
            if not payload_files:
                issues.append({"mod_id": mod.id, "name": mod.name, "severity": "error", "message": "Package payload is empty"})
                continue
            missing_dependencies = [dependency for dependency in mod.dependencies if dependency not in selected]
            if missing_dependencies:
                names = [self.mods[dependency].name if dependency in self.mods else dependency for dependency in missing_dependencies]
                issues.append({"mod_id": mod.id, "name": mod.name, "severity": "error", "message": f"Required dependency is not enabled: {', '.join(names)}"})
            for payload_file in payload_files:
                relative = payload_file.relative_to(mod.payload).as_posix().casefold()
                deployment_group = mod.loader_name.casefold() if mod.deploy_type == "ue4ss" else "~mods"
                target_key = (mod.deploy_type, deployment_group, relative)
                digest = sha256_file(payload_file)
                previous = planned_files.get(target_key)
                if previous and previous[1] != digest:
                    pair = tuple(sorted((previous[0], mod.id)))
                    if pair not in reported_conflicts:
                        reported_conflicts.add(pair)
                        issues.append({
                            "mod_id": mod.id,
                            "name": mod.name,
                            "severity": "error",
                            "message": f"Conflicts with {previous[2]}: both deploy different versions of {payload_file.name}",
                        })
                else:
                    planned_files[target_key] = (mod.id, digest, mod.name)
            if mod.deploy_type == "pak":
                pak_files = [item for item in payload_files if item.suffix.lower() == ".pak"]
                if not pak_files:
                    issues.append({"mod_id": mod.id, "name": mod.name, "severity": "error", "message": "Package does not contain a PAK file"})
                    continue
                for pak in pak_files:
                    error = self.validate_pak(pak)
                    if error:
                        issues.append({"mod_id": mod.id, "name": mod.name, "severity": "error", "message": f"{pak.name}: {error}"})
                for container in [item for item in payload_files if item.suffix.lower() in {".utoc", ".ucas"}]:
                    companion = container.with_suffix(".ucas" if container.suffix.lower() == ".utoc" else ".utoc")
                    if not companion.is_file():
                        issues.append({"mod_id": mod.id, "name": mod.name, "severity": "error", "message": f"{container.name} is missing its {companion.suffix.upper()} companion in the same folder"})
        previous_crash = self.previous_signature_crash()
        if previous_crash and selected:
            issues.append({
                "mod_id": "",
                "name": "PAK loading support",
                "severity": "warning",
                "message": f"A previous launch rejected {previous_crash}. Manager Play now adds -fileopenlog automatically.",
            })
        errors = sum(issue["severity"] == "error" for issue in issues)
        warnings = sum(issue["severity"] == "warning" for issue in issues)
        return {"ready": errors == 0, "errors": errors, "warnings": warnings, "issues": issues, "checked_at": int(time.time())}

    def disable_error_mods(self) -> str:
        health = self.mod_health()
        problem_ids = {issue["mod_id"] for issue in health["issues"] if issue["severity"] == "error" and issue["mod_id"]}
        if not problem_ids:
            return "No broken enabled mods were found."
        selected = set(self.selected_ids()) - problem_ids
        self.state["profiles"][self.active_profile] = sorted(selected)
        self.save()
        return f"Disabled {len(problem_ids)} broken mod{'s' if len(problem_ids) != 1 else ''}. Apply the profile before playing."

    def launch_game(self, modded: bool = True) -> str:
        if self.game_status() != "stopped":
            return "PAYDAY 3 is already running."
        game = Path(str(self.state.get("game_folder", "")))
        if not self.valid_game(game):
            raise ValueError("Choose your PAYDAY 3 folder in Settings before playing")
        steam = self.steam_executable()
        if not steam:
            raise ValueError("Steam could not be found. Start PAYDAY 3 from Steam once, then try again")
        if modded and not self.ue4ss_status()["installed"]:
            raise ValueError("Install PD3 UE4SS / Allow Pak Mods before launching with mods")
        health = self.mod_health() if modded else {"ready": True, "errors": 0, "issues": []}
        if modded and not health["ready"]:
            names = ", ".join(issue["name"] for issue in health["issues"] if issue["severity"] == "error")
            raise ValueError(f"Launch blocked: disable or reinstall the broken mod{'s' if health['errors'] != 1 else ''}: {names}")
        applied = self.apply(not modded)
        command = [str(steam), "-applaunch", "1272080"]
        if modded:
            command.append("-fileopenlog")
        subprocess.Popen(
            command,
            cwd=str(steam.parent),
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        self.game_starting_until = time.time() + 30
        mode = "with the active mod profile" if modded else "without managed mods"
        return f"{applied} Launching PAYDAY 3 {mode}."

    def stop_game(self) -> str:
        processes = self.game_processes()
        if not processes and time.time() < self.game_starting_until:
            deadline = time.time() + 10
            while not processes and time.time() < deadline:
                time.sleep(0.25)
                processes = self.game_processes()
        if not processes:
            self.game_starting_until = 0.0
            return "PAYDAY 3 is not running."
        for process_id in processes:
            try:
                result = subprocess.run(
                    ["taskkill", "/PID", str(process_id), "/T"],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=12,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
            except (OSError, subprocess.TimeoutExpired):
                continue
            if result.returncode and process_id in self.game_processes():
                try:
                    subprocess.run(
                        ["taskkill", "/PID", str(process_id), "/T", "/F"],
                        capture_output=True,
                        timeout=12,
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    )
                except (OSError, subprocess.TimeoutExpired):
                    continue
        self.game_starting_until = 0.0
        return "Stopped PAYDAY 3."

    def steam_libraries(self) -> list[Path]:
        roots = [Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Steam", Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Steam"]
        libraries: list[Path] = []
        for steam in roots:
            if steam.is_dir() and steam not in libraries:
                libraries.append(steam)
            try:
                text = (steam / "steamapps" / "libraryfolders.vdf").read_text(encoding="utf-8", errors="ignore")
                for raw in re.findall(r'"path"\s+"([^"]+)"', text):
                    path = Path(raw.replace("\\\\", "\\"))
                    if path.is_dir() and path not in libraries:
                        libraries.append(path)
            except OSError:
                pass
        return libraries

    def find_game(self) -> Path | None:
        for library in self.steam_libraries():
            path = library / "steamapps" / "common" / "PAYDAY3" / "PAYDAY3"
            if self.valid_game(path):
                return path
        return None

    def initialize_paths(self) -> None:
        library = Path(str(self.state.get("library_folder", ""))) if self.state.get("library_folder") else APP_DIR / "Packages"
        if not library.is_dir():
            library = APP_DIR / "Packages"
            library.mkdir(parents=True, exist_ok=True)
        self.state["library_folder"] = str(library)
        game_value = str(self.state.get("game_folder", ""))
        game = Path(game_value) if game_value else None
        if not game or not self.valid_game(game):
            found = self.find_game()
            self.state["game_folder"] = str(found) if found else ""
        self.save()

    @property
    def active_profile(self) -> str:
        return str(self.state.get("active_profile", "Default"))

    def selected_ids(self) -> list[str]:
        return sorted(str(item) for item in self.state.setdefault("profiles", {}).setdefault(self.active_profile, []))

    @staticmethod
    def clean_profile_name(value: str) -> str:
        name = re.sub(r"\s+", " ", value).strip()
        if not 1 <= len(name) <= 40 or any(ord(character) < 32 for character in name):
            raise ValueError("Profile names must contain 1 to 40 visible characters")
        return name

    def create_profile(self, name: str, copy_current: bool = False) -> str:
        name = self.clean_profile_name(name)
        profiles = self.state.setdefault("profiles", {})
        if any(existing.casefold() == name.casefold() for existing in profiles):
            raise ValueError("A profile with that name already exists")
        profiles[name] = list(self.selected_ids()) if copy_current else []
        self.state["active_profile"] = name
        self.save()
        return f"Created and switched to {name}"

    def switch_profile(self, name: str) -> str:
        if name not in self.state.setdefault("profiles", {}):
            raise ValueError("Profile not found")
        self.state["active_profile"] = name
        self.save()
        return f"Switched to {name}"

    def delete_profile(self, name: str) -> str:
        profiles = self.state.setdefault("profiles", {})
        if name not in profiles:
            raise ValueError("Profile not found")
        if len(profiles) <= 1:
            raise ValueError("Keep at least one profile")
        del profiles[name]
        if self.active_profile == name:
            self.state["active_profile"] = next(iter(profiles))
        self.save()
        return f"Deleted {name}"

    def scan(self) -> None:
        folder = Path(str(self.state["library_folder"]))
        self.mods = scan_library(folder)
        valid = [mod_id for mod_id in self.selected_ids() if mod_id in self.mods]
        self.state["profiles"][self.active_profile] = valid
        self.save()

    def mod_json(self, mod: Mod) -> dict[str, Any]:
        return {
            "id": mod.id,
            "name": mod.name,
            "version": mod.version,
            "author": mod.author,
            "description": mod.description,
            "source_url": mod.source_url,
            "multiplayer": mod.multiplayer,
            "online_scope": mod.online_scope,
            "deploy_type": mod.deploy_type,
            "dependencies": mod.dependencies,
            "enabled": mod.id in self.selected_ids(),
            "error": mod.error,
            "has_icon": bool(mod.icon_path),
        }

    def source_package(self, provider: str, source_id: str, package_id: str = "") -> Mod | None:
        """Find an installed catalogue package even if an older manifest used another package ID."""
        if package_id and package_id in self.mods:
            return self.mods[package_id]
        for mod in self.mods.values():
            try:
                manifest = json.loads((mod.path / "mod.json").read_text(encoding="utf-8"))
                source = manifest.get("source", {}) if isinstance(manifest, dict) else {}
                if isinstance(source, dict) and str(source.get("provider", "")).casefold() == provider.casefold() and str(source.get("id", "")) == str(source_id):
                    return mod
            except (OSError, ValueError, TypeError):
                continue
        return None

    def snapshot(self) -> dict[str, Any]:
        selected = self.selected_ids()
        client = sum(1 for item in selected if item in self.mods and self.mods[item].online_scope == "client_side")
        shared = sum(1 for item in selected if item in self.mods and self.mods[item].online_scope == "shared")
        game_status = self.game_status()
        return {
            "app_version": APP_VERSION,
            "profile": self.active_profile,
            "profiles": list(self.state.get("profiles", {})),
            "library_folder": self.state.get("library_folder", ""),
            "game_folder": self.state.get("game_folder", ""),
            "game_status": game_status,
            "game_running": game_status != "stopped",
            "hide_launch_warning": bool(self.state.get("hide_launch_warning", False)),
            "ue4ss": self.ue4ss_status(),
            "relay_url": self.state.get("relay_url", "http://127.0.0.1:8787"),
            "player_name": self.state.get("player_name", os.environ.get("USERNAME", "Player")),
            "nexus_connected": bool(self.nexus_key),
            "nexus_key_saved": bool(self.nexus_key and NEXUS_KEY_FILE.is_file()),
            "nexus_user": self.nexus_user.get("name", ""),
            "session": self.session_snapshot(),
            "mod_health": self.mod_health(),
            "mods": [self.mod_json(mod) for mod in sorted(self.mods.values(), key=lambda item: item.name.lower())],
            "stats": {"total": len(self.mods), "enabled": len(selected), "client": client, "shared": shared},
        }

    def dependent_closure(self, selected: set[str], roots: set[str]) -> set[str]:
        removed = set(roots)
        changed = True
        while changed:
            changed = False
            for selected_id in selected - removed:
                mod = self.mods.get(selected_id)
                if mod and any(dependency in removed for dependency in mod.dependencies):
                    removed.add(selected_id)
                    changed = True
        return removed

    def toggle(self, mod_id: str, enabled: bool) -> str:
        if mod_id not in self.mods:
            raise ValueError("Package not found")
        selected = set(self.selected_ids())
        if enabled:
            pending = [mod_id]
            added: set[str] = set()
            while pending:
                current_id = pending.pop()
                if current_id in added:
                    continue
                current = self.mods.get(current_id)
                if not current:
                    owner = self.mods[mod_id].name
                    raise ValueError(f"{owner} needs dependency '{current_id}', which is not installed")
                if current.error:
                    raise ValueError(f"Cannot enable {current.name}: {current.error}")
                added.add(current_id)
                pending.extend(current.dependencies)
            newly_added = added - selected
            selected.update(added)
            dependency_count = len(newly_added - {mod_id})
            message = f"Enabled {self.mods[mod_id].name}"
            if dependency_count:
                message += f" and {dependency_count} required dependenc{'y' if dependency_count == 1 else 'ies'}"
        else:
            removed = self.dependent_closure(selected, {mod_id})
            selected.difference_update(removed)
            dependent_count = len(removed - {mod_id})
            message = f"Disabled {self.mods[mod_id].name}"
            if dependent_count:
                message += f" and {dependent_count} dependent package{'s' if dependent_count != 1 else ''}"
        self.state["profiles"][self.active_profile] = sorted(selected)
        self.save()
        return message

    def set_all(self, enabled: bool) -> str:
        if not enabled:
            count = len(self.selected_ids())
            self.state["profiles"][self.active_profile] = []
            self.save()
            return f"Disabled {count} package{'s' if count != 1 else ''}"
        eligible = {mod_id for mod_id, mod in self.mods.items() if not mod.error}
        changed = True
        while changed:
            changed = False
            for mod_id in list(eligible):
                if any(dependency not in eligible for dependency in self.mods[mod_id].dependencies):
                    eligible.remove(mod_id)
                    changed = True
        skipped = len(self.mods) - len(eligible)
        self.state["profiles"][self.active_profile] = sorted(eligible)
        self.save()
        message = f"Enabled {len(eligible)} package{'s' if len(eligible) != 1 else ''}"
        if skipped:
            message += f"; skipped {skipped} package{'s' if skipped != 1 else ''} with errors or missing dependencies"
        return message

    def catalogue(self, source: str, query: str, sort: str, page: int, refresh: bool = False) -> dict[str, Any]:
        source = "nexus" if source == "nexus" else "modworkshop"
        key = (source, query.strip().lower(), sort, max(1, page))
        cached = self.catalog_cache.get(key)
        if not refresh and cached and time.time() - cached[0] < 300:
            result = cached[1]
        else:
            result = list_nexus(query=query, sort=sort, api_key=self.nexus_key) if source == "nexus" else list_modworkshop(query=query, sort=sort, page=page)
            self.catalog_cache[key] = (time.time(), result)
        selected = set(self.selected_ids())
        mods = []
        for item in result["mods"]:
            current = self.source_package(source, str(item["source_id"]), str(item["package_id"]))
            image_url = item.get("image_url", "")
            if source == "modworkshop" and item.get("thumbnail"):
                image_url = f"/api/catalog/image/{urllib.parse.quote(str(item['thumbnail']))}"
            mods.append({**item, "package_id": current.id if current else item["package_id"], "image_url": image_url, "installed": current is not None, "enabled": bool(current and current.id in selected), "error": current.error if current else ""})
        return {**result, "source": source, "mods": mods, "authenticated": bool(self.nexus_key) if source == "nexus" else True}

    def catalogue_mod_detail(self, source: str, source_id: str) -> dict[str, Any]:
        source = "nexus" if source == "nexus" else "modworkshop"
        key = (source, str(source_id))
        cached = self.catalog_detail_cache.get(key)
        if cached and time.time() - cached[0] < 300:
            detail = cached[1]
        else:
            detail = source_catalogue_detail(source, str(source_id), self.nexus_key)
            self.catalog_detail_cache[key] = (time.time(), detail)
        current = self.source_package(source, str(source_id), str(detail["package_id"]))
        installed_file_ids: set[str] = set()
        if current:
            try:
                manifest = json.loads((current.path / "mod.json").read_text(encoding="utf-8"))
                source_meta = manifest.get("source", {}) if isinstance(manifest, dict) else {}
                values = source_meta.get("file_ids", []) if isinstance(source_meta, dict) else []
                if isinstance(source_meta, dict) and source_meta.get("file_id") not in (None, ""):
                    values = [*values, source_meta["file_id"]]
                installed_file_ids = {str(value) for value in values}
            except (OSError, ValueError, TypeError):
                pass
        files = [{**item, "installed": str(item.get("id", "")) in installed_file_ids} for item in detail.get("files", [])]
        return {
            **detail,
            "files": files,
            "installed": current is not None,
            "package_id": current.id if current else detail["package_id"],
            "enabled": bool(current and current.id in set(self.selected_ids())),
            "error": current.error if current else "",
            "auth_required": source == "nexus" and not bool(self.nexus_key),
        }

    def install_catalogue_mod(self, source: str, source_id: str) -> str:
        library = Path(str(self.state["library_folder"]))
        mod = install_nexus(source_id, self.nexus_key, library) if source == "nexus" else install_modworkshop(source_id, library)
        self.scan()
        self.catalog_cache.clear()
        self.catalog_detail_cache.clear()
        return f"Installed {mod.name}. Enable it when you are ready."

    def start_catalogue_install(self, source: str, source_id: str, file_ids: list[str] | None = None) -> dict[str, Any]:
        source = "nexus" if source == "nexus" else "modworkshop"
        if not re.fullmatch(r"\d{1,10}", source_id):
            raise ValueError("Invalid mod ID")
        if source == "nexus" and not self.nexus_key:
            raise ValueError("Connect your Nexus Mods account before installing")
        file_ids = [str(value) for value in (file_ids or [])]
        if len(file_ids) > 50 or any(not re.fullmatch(r"\d{1,12}", value) for value in file_ids):
            raise ValueError("Invalid source file selection")
        with self.lock:
            for existing in self.install_jobs.values():
                if existing["source"] == source and existing["source_id"] == source_id and existing["status"] not in {"completed", "error"}:
                    return dict(existing)
            job_id = uuid.uuid4().hex
            job = {
                "id": job_id,
                "source": source,
                "source_id": source_id,
                "file_ids": file_ids,
                "status": "queued",
                "stage": "Preparing download",
                "progress": 1,
                "downloaded": 0,
                "total": 0,
                "name": "Nexus Mods package" if source == "nexus" else "ModWorkshop package",
                "package_id": f"{'nexus' if source == 'nexus' else 'mws'}-{source_id}",
                "message": "",
                "updated_at": time.time(),
            }
            self.install_jobs[job_id] = job
            finished = [key for key, value in self.install_jobs.items() if value["status"] in {"completed", "error"}]
            for old_id in finished[:-50]:
                self.install_jobs.pop(old_id, None)
        threading.Thread(target=self._run_catalogue_install, args=(job_id,), daemon=True).start()
        return dict(job)

    def _update_install_job(self, job_id: str, **values: Any) -> None:
        with self.lock:
            job = self.install_jobs.get(job_id)
            if job:
                job.update(values, updated_at=time.time())

    def _run_catalogue_install(self, job_id: str) -> None:
        with self.lock:
            job = dict(self.install_jobs[job_id])

        def progress(stage: str, current: int, total: int) -> None:
            labels = {"preparing": "Checking package", "downloading": "Downloading", "installing": "Installing files", "finalizing": "Finishing up"}
            percentages = {"preparing": 3, "installing": 94, "finalizing": 98}
            percent = percentages.get(stage, 5)
            if stage == "downloading" and total > 0:
                percent = 5 + min(85, round((current / total) * 85))
            self._update_install_job(
                job_id,
                status=stage,
                stage=labels.get(stage, "Working"),
                progress=percent,
                downloaded=current,
                total=total,
            )

        try:
            library = Path(str(self.state["library_folder"]))
            selected_files = job.get("file_ids") or None
            mod = install_nexus(job["source_id"], self.nexus_key, library, progress, selected_files) if job["source"] == "nexus" else install_modworkshop(job["source_id"], library, progress, selected_files)
            with self.lock:
                self.scan()
                self.catalog_cache.clear()
                self.catalog_detail_cache.clear()
            self._update_install_job(
                job_id,
                status="completed",
                stage="Installed",
                progress=100,
                package_id=mod.id,
                name=mod.name,
                message=f"Installed {mod.name}. Enable it when you are ready.",
            )
        except Exception as error:
            self._update_install_job(job_id, status="error", stage="Install failed", message=str(error))

    def start_ue4ss_install(self) -> dict[str, Any]:
        status = self.ue4ss_status()
        if not status["game_ready"]:
            raise ValueError("Choose your PAYDAY 3 folder in Settings before installing UE4SS")
        if self.game_status() != "stopped":
            raise ValueError("Close PAYDAY 3 before installing UE4SS")
        with self.lock:
            for existing in self.install_jobs.values():
                if existing.get("source") == "ue4ss" and existing["status"] not in {"completed", "error"}:
                    return dict(existing)
            job_id = uuid.uuid4().hex
            job = {
                "id": job_id,
                "source": "ue4ss",
                "source_id": PD3_UE4SS_MOD_ID,
                "status": "completed" if status["installed"] else "queued",
                "stage": "Installed" if status["installed"] else "Preparing download",
                "progress": 100 if status["installed"] else 1,
                "downloaded": 0,
                "total": 0,
                "name": "PD3 UE4SS / Allow Pak Mods",
                "package_id": "pd3-ue4ss",
                "message": "PD3 UE4SS is already installed." if status["installed"] else "",
                "updated_at": time.time(),
            }
            self.install_jobs[job_id] = job
        if not status["installed"]:
            threading.Thread(target=self._run_ue4ss_install, args=(job_id,), daemon=True).start()
        return dict(job)

    def _run_ue4ss_install(self, job_id: str) -> None:
        def progress(stage: str, current: int, total: int) -> None:
            labels = {"preparing": "Checking trusted package", "downloading": "Downloading UE4SS", "installing": "Installing loader files", "finalizing": "Verifying installation"}
            percentages = {"preparing": 3, "installing": 92, "finalizing": 98}
            percent = percentages.get(stage, 5)
            if stage == "downloading" and total > 0:
                percent = 5 + min(82, round((current / total) * 82))
            self._update_install_job(job_id, status=stage, stage=labels.get(stage, "Working"), progress=percent, downloaded=current, total=total)

        try:
            status = self.ue4ss_status()
            if status["installed"]:
                result = {"version": status["version"], "files": 0, "backup": ""}
            else:
                result = install_pd3_ue4ss(Path(status["binary_folder"]), APP_DIR / "Backups", progress)
            self.state["ue4ss_version"] = str(result.get("version") or "detected")
            self.save()
            verified = self.ue4ss_status()
            if not verified["installed"]:
                raise ValueError("UE4SS installation did not pass its file check")
            message = "PD3 UE4SS is already installed." if not result.get("files") else "Installed PD3 UE4SS. Modded launch is ready."
            self._update_install_job(job_id, status="completed", stage="Installed", progress=100, message=message, version=verified["version"], backup=result.get("backup", ""))
        except Exception as error:
            self._update_install_job(job_id, status="error", stage="Install failed", message=str(error))

    def catalogue_install_status(self, job_id: str) -> dict[str, Any]:
        if not re.fullmatch(r"[0-9a-f]{32}", job_id):
            raise ValueError("Invalid download job")
        with self.lock:
            job = self.install_jobs.get(job_id)
            if not job:
                raise ValueError("Download job not found")
            return dict(job)

    def connect_nexus(self, api_key: str, remember: bool = True) -> str:
        user = validate_nexus_key(api_key)
        self.nexus_key = api_key.strip()
        self.nexus_user = user
        if remember:
            save_secret(NEXUS_KEY_FILE, self.nexus_key)
        else:
            delete_secret(NEXUS_KEY_FILE)
        self.catalog_cache.clear()
        self.catalog_detail_cache.clear()
        suffix = "Premium" if user["is_premium"] else "Free account"
        storage = "saved securely for this Windows account" if remember else "kept for this app session only"
        return f"Connected to Nexus Mods as {user['name']} ({suffix}); key {storage}."

    def disconnect_nexus(self) -> str:
        self.nexus_key = ""
        self.nexus_user = {}
        delete_secret(NEXUS_KEY_FILE)
        self.catalog_cache.clear()
        self.catalog_detail_cache.clear()
        return "Disconnected from Nexus Mods and cleared the session key."

    def uninstall(self, mod_id: str) -> str:
        mod = self.mods.get(mod_id)
        if not mod:
            raise ValueError("Installed mod not found")
        library = Path(str(self.state["library_folder"])).resolve()
        package = mod.path.resolve()
        if package.parent != library or not package.is_dir():
            raise ValueError("Refusing to remove a package outside the configured library")
        game = str(self.state.get("game_folder", ""))
        game_ready = bool(game and self.valid_game(Path(game)))
        if not game_ready and package_has_recorded_deployment(mod):
            raise ValueError("This package may still have managed files in PAYDAY 3. Choose that game folder before uninstalling so they can be removed safely")
        original_profiles = json.loads(json.dumps(self.state.get("profiles", {})))
        disabled_dependents: set[str] = set()
        for profile, profile_items in self.state.setdefault("profiles", {}).items():
            selected = {str(item) for item in profile_items}
            removed = self.dependent_closure(selected, {mod_id})
            disabled_dependents.update(removed - {mod_id})
            self.state["profiles"][profile] = sorted(selected - removed)
        try:
            if game_ready:
                apply_profile(self.mods, self.selected_ids(), Path(game))
            shutil.rmtree(package)
            self.scan()
            self.catalog_cache.clear()
            message = f"Uninstalled {mod.name}"
            message += " and removed its managed game files." if game_ready else " from the library. It had no recorded deployment."
            if disabled_dependents:
                message += f" Disabled {len(disabled_dependents)} dependent package{'s' if len(disabled_dependents) != 1 else ''}."
            return message
        except Exception:
            self.state["profiles"] = original_profiles
            self.save()
            raise

    def apply(self, clean: bool = False) -> str:
        game = str(self.state.get("game_folder", ""))
        if not game:
            raise ValueError("Choose the PAYDAY 3 folder first")
        ids = [] if clean else self.selected_ids()
        return apply_profile(self.mods, ids, Path(game))

    def online_manifest(self) -> dict[str, Any]:
        manifest = build_manifest(self.mods, self.selected_ids())
        game = str(self.state.get("game_folder", ""))
        if not game:
            raise ValueError("Choose and apply the game profile first")
        matched, reason = deployment_matches(Path(game), manifest["fingerprint"])
        if not matched:
            raise ValueError(reason)
        return manifest

    def relay_request(self, path: str, method: str = "GET", payload: dict[str, Any] | None = None, headers: dict[str, str] | None = None) -> dict[str, Any]:
        base = str(self.state.get("relay_url", "http://127.0.0.1:8787")).rstrip("/")
        parsed_base = urllib.parse.urlsplit(base)
        if parsed_base.scheme not in {"http", "https"} or not parsed_base.hostname:
            raise ValueError("Enter a valid Relay URL beginning with http:// or https://")
        data = json_bytes(payload) if payload is not None else None
        request_headers = {"Content-Type": "application/json", **(headers or {})}
        for attempt in range(2):
            request = urllib.request.Request(base + path, data=data, method=method, headers=request_headers)
            try:
                with urllib.request.urlopen(request, timeout=12) as response:
                    return json.loads(response.read().decode("utf-8"))
            except urllib.error.HTTPError as error:
                try:
                    detail = json.loads(error.read().decode("utf-8")).get("error", error.reason)
                except Exception:
                    detail = error.reason
                raise ValueError(f"Relay returned {error.code}: {detail}") from error
            except (urllib.error.URLError, TimeoutError) as error:
                if attempt == 0 and self.start_local_relay(base):
                    continue
                raise ValueError("Relay is offline or unreachable. Check the Relay URL, or use the default local relay which starts automatically.") from error
        raise ValueError("Relay is offline or unreachable")

    def start_local_relay(self, base: str) -> bool:
        parsed = urllib.parse.urlsplit(base)
        if parsed.scheme != "http" or parsed.hostname not in {"127.0.0.1", "localhost"}:
            return False
        port = parsed.port or 80
        with self.lock:
            if self.local_relay and self.local_relay_thread and self.local_relay_thread.is_alive():
                return self.local_relay.server_port == port
            try:
                server = ThreadingHTTPServer(("127.0.0.1", port), RelayHandler)
            except OSError:
                return False
            thread = threading.Thread(target=server.serve_forever, name="PD3LocalRelay", daemon=True)
            thread.start()
            self.local_relay = server
            self.local_relay_thread = thread
            return True

    def stop_local_relay(self) -> None:
        with self.lock:
            server = self.local_relay
            self.local_relay = None
            self.local_relay_thread = None
        if server:
            server.shutdown()
            server.server_close()

    def local_relay_is_active(self) -> bool:
        parsed = urllib.parse.urlsplit(str(self.state.get("relay_url", "")))
        return bool(
            self.local_relay
            and self.local_relay_thread
            and self.local_relay_thread.is_alive()
            and parsed.hostname in {"127.0.0.1", "localhost"}
            and self.local_relay.server_port == (parsed.port or 80)
        )

    def session_snapshot(self) -> dict[str, Any]:
        return {
            "active": bool(self.active_code),
            "code": self.active_code,
            "role": self.session_role,
            "status": self.session_status or "NOT CONNECTED",
            "expires_at": self.session_expires_at,
            "participant_count": self.session_participant_count,
            "can_view_roster": bool(self.active_code and self.host_token),
            "compatibility": self.session_compatibility,
        }

    @staticmethod
    def compare_manifests(local: dict[str, Any], remote: dict[str, Any]) -> dict[str, Any]:
        ours = {str(item["id"]): item for item in local.get("mods", [])}
        theirs = {str(item["id"]): item for item in remote.get("mods", [])}
        missing = [theirs[mod_id] for mod_id in sorted(theirs.keys() - ours.keys())]
        extra = [ours[mod_id] for mod_id in sorted(ours.keys() - theirs.keys())]
        changed = []
        for mod_id in sorted(ours.keys() & theirs.keys()):
            local_mod, remote_mod = ours[mod_id], theirs[mod_id]
            if local_mod.get("version") != remote_mod.get("version") or local_mod.get("sha256") != remote_mod.get("sha256"):
                changed.append({
                    "id": mod_id,
                    "name": remote_mod.get("name") or local_mod.get("name") or mod_id,
                    "local_version": local_mod.get("version", "unknown"),
                    "remote_version": remote_mod.get("version", "unknown"),
                })
        return {
            "match": not missing and not extra and not changed,
            "missing": missing,
            "extra": extra,
            "changed": changed,
            "local_count": len(ours),
            "remote_count": len(theirs),
        }

    def reset_session(self) -> None:
        self.active_code = ""
        self.host_token = ""
        self.session_role = ""
        self.session_status = ""
        self.session_expires_at = 0
        self.session_participant_count = 0
        self.session_compatibility = {}
        self.session_fingerprint = ""

    def preflight(self) -> dict[str, Any]:
        checks: list[dict[str, Any]] = []
        game_value = str(self.state.get("game_folder", ""))
        game_ok = bool(game_value and self.valid_game(Path(game_value)))
        checks.append({"id": "game", "label": "Game folder", "ok": game_ok, "detail": "PAYDAY 3 detected" if game_ok else "Choose the PAYDAY 3 folder"})
        selected = self.selected_ids()
        invalid = [self.mods[mod_id].name for mod_id in selected if mod_id in self.mods and self.mods[mod_id].error]
        checks.append({"id": "packages", "label": "Enabled packages", "ok": not invalid, "detail": f"{len(selected)} enabled, no package errors" if not invalid else f"Fix {len(invalid)} invalid package(s)"})
        deployment_ok = False
        deployment_detail = "Apply the active profile before going online"
        shared_mods = 0
        try:
            manifest = self.online_manifest()
            shared_mods = len(manifest["mods"])
            deployment_ok = True
            deployment_detail = f"Profile applied · {shared_mods} shared mod(s)"
        except Exception as error:
            deployment_detail = str(error)
        checks.append({"id": "deployment", "label": "Deployment", "ok": deployment_ok, "detail": deployment_detail})
        relay_ok = False
        relay_detail = "Relay is offline or unreachable"
        relay_host = urllib.parse.urlsplit(str(self.state.get("relay_url", ""))).hostname
        local_only = relay_host in {"127.0.0.1", "localhost", "::1"}
        try:
            relay = self.relay_request("/health")
            relay_ok = bool(relay.get("ok"))
            relay_detail = "Local test relay · this PC only" if local_only else "Remote relay ready"
        except Exception as error:
            relay_detail = str(error)
        checks.append({"id": "relay", "label": "Relay", "ok": relay_ok, "detail": relay_detail})
        ready = all(item["ok"] for item in checks)
        return {"ready": ready, "internet_ready": ready and not local_only, "local_only": local_only, "checks": checks, "shared_mods": shared_mods}

    def check_in(self, code: str, manifest: dict[str, Any], name: str) -> dict[str, Any]:
        tokens = self.state.setdefault("player_tokens", {})
        result = self.relay_request(f"/v1/sessions/{urllib.parse.quote(code)}/participants", "POST", {"name": name or "Player", "fingerprint": manifest["fingerprint"], "player_token": tokens.get(code, "")})
        tokens[code] = result["player_token"]
        self.save()
        return result

    def create_session(self, name: str) -> dict[str, Any]:
        manifest = self.online_manifest()
        created = self.relay_request("/v1/sessions", "POST", {"manifest": manifest})
        checked = self.check_in(created["code"], manifest, name)
        self.active_code, self.host_token = created["code"], created["host_token"]
        self.session_role = "host"
        self.session_status = checked["status"]
        self.session_expires_at = int(created.get("expires_at", 0))
        self.session_participant_count = int(checked.get("participant_count", 1))
        self.session_compatibility = {"match": True, "missing": [], "extra": [], "changed": [], "local_count": len(manifest["mods"]), "remote_count": len(manifest["mods"])}
        self.session_fingerprint = manifest["fingerprint"]
        return {**self.session_snapshot(), "shared_mods": len(manifest["mods"])}

    def join_session(self, code: str, name: str) -> dict[str, Any]:
        code = code.upper().strip()
        manifest = self.online_manifest()
        remote = self.relay_request(f"/v1/sessions/{urllib.parse.quote(code)}")["manifest"]
        checked = self.check_in(code, manifest, name)
        self.active_code = code
        self.host_token = ""
        self.session_role = "player"
        self.session_status = checked["status"]
        self.session_expires_at = int(checked.get("expires_at", 0))
        self.session_participant_count = int(checked.get("participant_count", 1))
        self.session_compatibility = self.compare_manifests(manifest, remote)
        self.session_fingerprint = manifest["fingerprint"]
        return self.session_snapshot()

    def recheck_session(self, name: str) -> dict[str, Any]:
        if not self.active_code:
            raise ValueError("Create or join a session first")
        manifest = self.online_manifest()
        remote_info = self.relay_request(f"/v1/sessions/{urllib.parse.quote(self.active_code)}")
        checked = self.check_in(self.active_code, manifest, name)
        self.session_status = checked["status"]
        self.session_expires_at = int(remote_info.get("expires_at", self.session_expires_at))
        self.session_participant_count = int(checked.get("participant_count", self.session_participant_count))
        self.session_compatibility = self.compare_manifests(manifest, remote_info["manifest"])
        self.session_fingerprint = manifest["fingerprint"]
        return self.session_snapshot()

    def heartbeat_session(self, name: str) -> dict[str, Any]:
        if not self.active_code or not self.session_fingerprint:
            raise ValueError("No active session")
        tokens = self.state.setdefault("player_tokens", {})
        result = self.relay_request(
            f"/v1/sessions/{urllib.parse.quote(self.active_code)}/participants",
            "POST",
            {"name": name or "Player", "fingerprint": self.session_fingerprint, "player_token": tokens.get(self.active_code, "")},
        )
        tokens[self.active_code] = result["player_token"]
        self.session_status = result["status"]
        self.session_expires_at = int(result.get("expires_at", self.session_expires_at))
        self.session_participant_count = int(result.get("participant_count", self.session_participant_count))
        self.save()
        return self.session_snapshot()

    def roster(self) -> dict[str, Any]:
        if not self.active_code or not self.host_token:
            raise ValueError("Only the creator can view this roster")
        result = self.relay_request(f"/v1/sessions/{urllib.parse.quote(self.active_code)}/roster", headers={"X-Host-Token": self.host_token})
        self.session_expires_at = int(result.get("expires_at", self.session_expires_at))
        self.session_participant_count = len(result.get("participants", []))
        return result

    def leave_session(self) -> str:
        if not self.active_code:
            raise ValueError("No active session")
        code, role = self.active_code, self.session_role
        relay_error = False
        try:
            if self.host_token:
                self.relay_request(f"/v1/sessions/{urllib.parse.quote(code)}", "DELETE", headers={"X-Host-Token": self.host_token})
            else:
                token = str(self.state.setdefault("player_tokens", {}).get(code, ""))
                if token:
                    self.relay_request(f"/v1/sessions/{urllib.parse.quote(code)}/participants", "DELETE", headers={"X-Player-Token": token})
                    self.state["player_tokens"].pop(code, None)
                    self.save()
        except ValueError:
            relay_error = True
        finally:
            self.state.setdefault("player_tokens", {}).pop(code, None)
            self.save()
            self.reset_session()
        if relay_error:
            return "Disconnected locally; the relay could not be reached"
        return "Session closed for everyone" if role == "host" else "Left the session"


SERVICE = Service()


class Handler(BaseHTTPRequestHandler):
    server_version = f"PD3ModManager/{APP_VERSION}"
    sys_version = ""

    def log_message(self, _format: str, *_args: Any) -> None:
        pass

    def end_headers(self) -> None:
        self.send_header("Content-Security-Policy", "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; script-src 'self'; connect-src 'self'; frame-ancestors 'none'")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        super().end_headers()

    def browser_request_is_local(self) -> bool:
        """Reject cross-site browser writes while preserving native/local API clients."""
        if self.headers.get("Sec-Fetch-Site", "").casefold() == "cross-site":
            return False
        origin = self.headers.get("Origin", "").strip()
        if not origin:
            return True
        try:
            parsed = urllib.parse.urlparse(origin)
            return parsed.scheme == "http" and parsed.hostname == "127.0.0.1" and parsed.port == self.server.server_port
        except ValueError:
            return False

    def send_json(self, status: int, value: Any) -> None:
        body = json_bytes(value)
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def read_json(self) -> dict[str, Any]:
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError as error:
            raise ValueError("Invalid Content-Length") from error
        if length < 0:
            raise ValueError("Invalid Content-Length")
        if length > 2_000_000:
            raise ValueError("Request is too large")
        value = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
        if not isinstance(value, dict):
            raise ValueError("Expected a JSON object")
        return value

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path == "/api/state":
            try:
                self.send_json(HTTPStatus.OK, {"ok": True, "data": SERVICE.snapshot()})
            except Exception as error:
                self.send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(error)})
            return
        if parsed.path == "/api/heartbeat":
            SERVICE.last_heartbeat = time.time()
            SERVICE.heartbeat_seen = True
            self.send_json(HTTPStatus.OK, {"ok": True})
            return
        if parsed.path == "/api/game/status":
            try:
                status = SERVICE.game_status()
                self.send_json(HTTPStatus.OK, {"ok": True, "game_status": status, "game_running": status != "stopped"})
            except Exception as error:
                self.send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(error)})
            return
        if parsed.path == "/api/catalog":
            query = urllib.parse.parse_qs(parsed.query)
            try:
                result = SERVICE.catalogue(
                    query.get("source", ["modworkshop"])[0],
                    query.get("query", [""])[0],
                    query.get("sort", ["bumped_at"])[0],
                    int(query.get("page", ["1"])[0]),
                    query.get("refresh", ["0"])[0] == "1",
                )
                self.send_json(HTTPStatus.OK, {"ok": True, "catalog": result["mods"], "meta": {"page": result["page"], "pages": result["pages"], "total": result["total"], "source": result["source"], "authenticated": result["authenticated"], "nexus_user": SERVICE.nexus_user.get("name", "")}})
            except Exception as error:
                self.send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(error)})
            return
        if parsed.path == "/api/catalog/detail":
            query = urllib.parse.parse_qs(parsed.query)
            try:
                detail = SERVICE.catalogue_mod_detail(query.get("source", ["modworkshop"])[0], query.get("id", [""])[0])
                self.send_json(HTTPStatus.OK, {"ok": True, "mod": detail})
            except Exception as error:
                self.send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(error)})
            return
        if parsed.path == "/api/catalog/install/status":
            query = urllib.parse.parse_qs(parsed.query)
            try:
                job = SERVICE.catalogue_install_status(query.get("job", [""])[0])
                self.send_json(HTTPStatus.OK, {"ok": True, "job": job})
            except Exception as error:
                self.send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(error)})
            return
        if parsed.path.startswith("/api/catalog/full-image/"):
            try:
                filename = urllib.parse.unquote(parsed.path.rsplit("/", 1)[-1])
                body, content_type = catalogue_full_image(filename)
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "public, max-age=86400")
                self.end_headers()
                self.wfile.write(body)
            except Exception:
                self.send_error(HTTPStatus.NOT_FOUND)
            return
        if parsed.path.startswith("/api/catalog/image/"):
            try:
                filename = urllib.parse.unquote(parsed.path.rsplit("/", 1)[-1])
                body, content_type = catalogue_thumbnail(filename)
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "public, max-age=86400")
                self.end_headers()
                self.wfile.write(body)
            except Exception:
                self.send_error(HTTPStatus.NOT_FOUND)
            return
        if parsed.path.startswith("/api/icon/"):
            mod_id = urllib.parse.unquote(parsed.path.rsplit("/", 1)[-1])
            mod = SERVICE.mods.get(mod_id)
            if not mod or not mod.icon_path or not mod.icon_path.is_file():
                self.send_error(HTTPStatus.NOT_FOUND)
                return
            body = mod.icon_path.read_bytes()
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", mimetypes.guess_type(mod.icon_path.name)[0] or "application/octet-stream")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        target = WEB_ROOT / ("index.html" if parsed.path == "/" else parsed.path.lstrip("/"))
        try:
            target = target.resolve()
            if WEB_ROOT.resolve() not in target.parents and target != WEB_ROOT.resolve():
                raise FileNotFoundError
            body = target.read_bytes()
        except OSError:
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", mimetypes.guess_type(target.name)[0] or "application/octet-stream")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(body)

    def browse_folder(self, title: str) -> str:
        from tkinter import Tk, filedialog
        root = Tk()
        root.withdraw()
        root.wm_attributes("-topmost", True)
        try:
            return filedialog.askdirectory(title=title, parent=root)
        finally:
            root.destroy()

    def do_POST(self) -> None:
        if not self.browser_request_is_local():
            self.send_json(HTTPStatus.FORBIDDEN, {"ok": False, "error": "Cross-site requests are not allowed"})
            return
        parsed = urllib.parse.urlparse(self.path)
        try:
            if parsed.path == "/api/import":
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= 750 * 1024 * 1024:
                    raise ValueError("ZIP is empty or too large")
                filename = Path(urllib.parse.parse_qs(parsed.query).get("filename", ["package.zip"])[0]).name
                APP_DIR.mkdir(parents=True, exist_ok=True)
                temporary = APP_DIR / f"upload-{time.time_ns()}-{filename}"
                with temporary.open("wb") as output:
                    remaining = length
                    while remaining:
                        chunk = self.rfile.read(min(1024 * 1024, remaining))
                        if not chunk:
                            raise ValueError("Upload ended early")
                        output.write(chunk)
                        remaining -= len(chunk)
                try:
                    mod = import_package_archive(temporary, Path(str(SERVICE.state["library_folder"])))
                    SERVICE.scan()
                finally:
                    temporary.unlink(missing_ok=True)
                result = {"message": f"Imported {mod.name}. It remains disabled until you enable it."}
            else:
                payload = self.read_json()
                if parsed.path == "/api/toggle":
                    result = {"message": SERVICE.toggle(str(payload.get("id", "")), bool(payload.get("enabled")))}
                elif parsed.path == "/api/all":
                    result = {"message": SERVICE.set_all(bool(payload.get("enabled")))}
                elif parsed.path == "/api/profile/create":
                    result = {"message": SERVICE.create_profile(str(payload.get("name", "")), bool(payload.get("copy_current")))}
                elif parsed.path == "/api/profile/switch":
                    result = {"message": SERVICE.switch_profile(str(payload.get("name", "")))}
                elif parsed.path == "/api/profile/delete":
                    result = {"message": SERVICE.delete_profile(str(payload.get("name", "")))}
                elif parsed.path == "/api/catalog/install":
                    result = {"message": SERVICE.install_catalogue_mod(str(payload.get("source", "modworkshop")), str(payload.get("source_id", "")))}
                elif parsed.path == "/api/catalog/install/start":
                    file_ids = payload.get("file_ids", [])
                    if not isinstance(file_ids, list):
                        raise ValueError("Invalid source file selection")
                    result = {"job": SERVICE.start_catalogue_install(str(payload.get("source", "modworkshop")), str(payload.get("source_id", "")), file_ids)}
                elif parsed.path == "/api/ue4ss/install/start":
                    result = {"job": SERVICE.start_ue4ss_install()}
                elif parsed.path == "/api/nexus/connect":
                    result = {"message": SERVICE.connect_nexus(str(payload.get("api_key", "")), bool(payload.get("remember", True)))}
                elif parsed.path == "/api/nexus/disconnect":
                    result = {"message": SERVICE.disconnect_nexus()}
                elif parsed.path == "/api/uninstall":
                    result = {"message": SERVICE.uninstall(str(payload.get("id", "")))}
                elif parsed.path == "/api/scan":
                    SERVICE.scan()
                    result = {"message": f"Scanned {len(SERVICE.mods)} packages"}
                elif parsed.path == "/api/apply":
                    result = {"message": SERVICE.apply(False)}
                elif parsed.path == "/api/clean":
                    result = {"message": SERVICE.apply(True)}
                elif parsed.path == "/api/game/play":
                    result = {"message": SERVICE.launch_game()}
                elif parsed.path == "/api/game/play-modded":
                    result = {"message": SERVICE.launch_game(True)}
                elif parsed.path == "/api/game/play-clean":
                    result = {"message": SERVICE.launch_game(False)}
                elif parsed.path == "/api/game/stop":
                    result = {"message": SERVICE.stop_game()}
                elif parsed.path == "/api/mods/disable-errors":
                    result = {"message": SERVICE.disable_error_mods()}
                elif parsed.path == "/api/path/game":
                    path = self.browse_folder("Choose PAYDAY3 or its game install folder")
                    if path:
                        if not SERVICE.valid_game(Path(path)):
                            raise ValueError("That folder is not a PAYDAY 3 installation")
                        SERVICE.state["game_folder"] = path
                        SERVICE.save()
                    result = {"message": "Game folder updated" if path else "No change"}
                elif parsed.path == "/api/path/library":
                    path = self.browse_folder("Choose package library")
                    if path:
                        SERVICE.state["library_folder"] = path
                        SERVICE.save()
                        SERVICE.scan()
                    result = {"message": "Library updated" if path else "No change"}
                elif parsed.path == "/api/open":
                    kind = str(payload.get("kind", ""))
                    path = SERVICE.state.get("game_folder" if kind == "game" else "library_folder", "")
                    if not path or not Path(str(path)).is_dir():
                        raise ValueError("Folder is not set")
                    os.startfile(str(path))  # type: ignore[attr-defined]
                    result = {"message": "Folder opened"}
                elif parsed.path == "/api/settings":
                    for key in ("relay_url", "player_name"):
                        if key in payload:
                            SERVICE.state[key] = str(payload[key]).strip()
                    if "hide_launch_warning" in payload:
                        SERVICE.state["hide_launch_warning"] = bool(payload["hide_launch_warning"])
                    SERVICE.save()
                    result = {"message": "Settings saved"}
                elif parsed.path == "/api/relay/test":
                    relay = SERVICE.relay_request("/health")
                    message = "Local relay started automatically and is online" if SERVICE.local_relay_is_active() else "Relay is online"
                    result = {"message": message, "relay": relay}
                elif parsed.path == "/api/session/create":
                    result = {"message": "Session created", **SERVICE.create_session(str(payload.get("name", "Player")))}
                elif parsed.path == "/api/session/join":
                    result = {"message": "Check-in recorded", **SERVICE.join_session(str(payload.get("code", "")), str(payload.get("name", "Player")))}
                elif parsed.path == "/api/session/recheck":
                    session = SERVICE.recheck_session(str(payload.get("name", "Player")))
                    result = {"message": "Compatibility re-checked", **session}
                elif parsed.path == "/api/session/heartbeat":
                    result = SERVICE.heartbeat_session(str(payload.get("name", "Player")))
                elif parsed.path == "/api/session/roster":
                    result = {"message": "Roster refreshed", **SERVICE.roster()}
                elif parsed.path == "/api/session/preflight":
                    preflight = SERVICE.preflight()
                    message = "Review the highlighted checks"
                    if preflight["internet_ready"]:
                        message = "Ready for online multiplayer"
                    elif preflight["ready"]:
                        message = "Ready for local testing; use a remote HTTPS relay for internet groups"
                    result = {"message": message, "preflight": preflight}
                elif parsed.path == "/api/session/leave":
                    result = {"message": SERVICE.leave_session()}
                else:
                    self.send_error(HTTPStatus.NOT_FOUND)
                    return
            self.send_json(HTTPStatus.OK, {"ok": True, "data": SERVICE.snapshot(), **result})
        except Exception as error:
            self.send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(error)})


def find_edge() -> Path | None:
    candidates = [
        Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Microsoft" / "Edge" / "Application" / "msedge.exe",
        Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Microsoft" / "Edge" / "Application" / "msedge.exe",
    ]
    return next((path for path in candidates if path.is_file()), None)


def main() -> None:
    parser = argparse.ArgumentParser(description="PAYDAY 3 Mod Manager")
    parser.add_argument("--port", type=int, default=0, help="Local UI port (0 chooses an available port)")
    parser.add_argument("--no-launch", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    url = f"http://127.0.0.1:{server.server_port}/"
    if not args.no_launch:
        edge = find_edge()
        if edge:
            subprocess.Popen([str(edge), f"--app={url}", "--start-maximized"])
        else:
            webbrowser.open_new(url)

    def monitor() -> None:
        while True:
            time.sleep(5)
            if SERVICE.heartbeat_seen and time.time() - SERVICE.last_heartbeat > 25:
                server.shutdown()
                return

    threading.Thread(target=monitor, daemon=True).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        SERVICE.stop_local_relay()


if __name__ == "__main__":
    main()
