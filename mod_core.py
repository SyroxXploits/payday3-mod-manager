"""Local library, deployment, and manifest primitives for PD3 Mod Manager.

Packages are intentionally local-first: the manager never downloads or executes
mods.  A package has a mod.json and a payload directory.  The payload is copied
only after collision checks and only while PAYDAY 3 is not running.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import uuid
import zipfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

APP_DIR = Path(os.environ.get("APPDATA", Path.home())) / "PD3ModManager"
DEPLOYMENTS_FILE = APP_DIR / "deployments.json"
SAFE = "safe"
KNOWN_MODES = {"safe", "unknown", "local_only", "unsafe"}
ONLINE_SCOPES = {"client_side", "shared", "offline_only"}
DEPLOY_TYPES = {"pak", "ue4ss"}


@dataclass(frozen=True)
class Mod:
    id: str
    name: str
    version: str
    multiplayer: str
    online_scope: str
    author: str
    description: str
    source_url: str
    icon_path: Path | None
    dependencies: list[str]
    deploy_type: str
    loader_name: str
    path: Path
    payload: Path
    digest: str
    error: str = ""


def sha256_file(file: Path) -> str:
    digest = hashlib.sha256()
    with file.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def hash_folder(folder: Path) -> str:
    digest = hashlib.sha256()
    for file in sorted((item for item in folder.rglob("*") if item.is_file()), key=lambda item: item.relative_to(folder).as_posix().lower()):
        digest.update(file.relative_to(folder).as_posix().encode("utf-8") + b"\0")
        with file.open("rb") as source:
            for chunk in iter(lambda: source.read(1024 * 1024), b""):
                digest.update(chunk)
    return digest.hexdigest()


def _invalid_mod(folder: Path, error: Exception | str) -> Mod:
    mod_id = re.sub(r"[^a-z0-9._-]+", "-", folder.name.lower()).strip("-") or "invalid-mod"
    return Mod(mod_id, folder.name, "?", "unknown", "offline_only", "Unknown", "Could not read this package manifest.", "", None, [], "pak", folder.name, folder, folder / "payload", "", f"{type(error).__name__}: {error}" if isinstance(error, Exception) else error)


def read_mod(folder: Path) -> Mod:
    """Read one package directory. Each package must contain mod.json + payload/."""
    try:
        raw = json.loads((folder / "mod.json").read_text(encoding="utf-8"))
        mod_id = str(raw["id"]).strip()
        name = str(raw.get("name", mod_id)).strip()
        version = str(raw.get("version", "0.0.0")).strip()
        multiplayer = str(raw.get("multiplayer", "unknown")).lower().strip()
        online_scope = str(raw.get("online_scope", "client_side" if multiplayer == SAFE else "offline_only")).lower().strip()
        author = str(raw.get("author", "Unknown")).strip()
        description = str(raw.get("description", "No description supplied.")).strip()
        source_url = str(raw.get("source_url", "")).strip()
        dependencies = raw.get("dependencies", [])
        deploy_type = str(raw.get("deployment", "pak")).lower().strip()
        loader_name = str(raw.get("loader_name", folder.name)).strip()
        payload_relative = Path(str(raw.get("payload", "payload")))
        icon_relative = Path(str(raw.get("icon", "icon.png")))
        if not re.fullmatch(r"[A-Za-z0-9._-]{1,80}", mod_id):
            raise ValueError("id must use letters, numbers, dot, dash, or underscore")
        if not name or not version or multiplayer not in KNOWN_MODES or online_scope not in ONLINE_SCOPES:
            raise ValueError("name, version, multiplayer value, or online_scope is invalid")
        if online_scope != "offline_only" and multiplayer != SAFE:
            raise ValueError("client_side and shared packages must be marked multiplayer safe")
        if not author or len(author) > 120 or len(description) > 1_500:
            raise ValueError("author or description is invalid")
        if source_url and (urlparse(source_url).scheme not in {"http", "https"} or not urlparse(source_url).netloc):
            raise ValueError("source_url must be a valid http(s) URL")
        if not isinstance(dependencies, list) or not all(isinstance(item, str) and item for item in dependencies):
            raise ValueError("dependencies must be a list of mod IDs")
        if deploy_type not in DEPLOY_TYPES:
            raise ValueError("deployment must be pak or ue4ss")
        if not re.fullmatch(r"[A-Za-z0-9._-]{1,80}", loader_name):
            raise ValueError("loader_name is invalid")
        if payload_relative.is_absolute() or ".." in payload_relative.parts:
            raise ValueError("payload must be a folder inside the package")
        if icon_relative.is_absolute() or ".." in icon_relative.parts:
            raise ValueError("icon must be a file inside the package")
        payload = folder / payload_relative
        icon_path = folder / icon_relative
        if not payload.is_dir() or not any(item.is_file() for item in payload.rglob("*")):
            raise ValueError("payload folder is missing or empty")
        return Mod(mod_id, name, version, multiplayer, online_scope, author, description, source_url, icon_path if icon_path.is_file() else None, dependencies, deploy_type, loader_name, folder, payload, hash_folder(folder))
    except Exception as error:
        return _invalid_mod(folder, error)


def scan_library(folder: Path) -> dict[str, Mod]:
    if not folder.is_dir():
        raise ValueError("Choose an existing mod-library folder.")
    found: dict[str, Mod] = {}
    duplicates: set[str] = set()
    for item in folder.iterdir():
        if item.is_dir():
            mod = read_mod(item)
            if mod.id in found:
                duplicates.add(mod.id)
            found[mod.id] = mod
    for mod_id in duplicates:
        mod = found[mod_id]
        found[mod_id] = Mod(**{**mod.__dict__, "error": "Duplicate mod ID in library"})
    return found


def _safe_archive_member(member: zipfile.ZipInfo) -> bool:
    # ZIP names may use either slash. Normalize before checking so Windows
    # separators cannot hide parent-directory traversal.
    name = member.filename.replace("\\", "/")
    path = Path(name)
    unix_mode = member.external_attr >> 16
    if not name or path.is_absolute() or ".." in path.parts or name.startswith("//") or re.match(r"^[A-Za-z]:", name):
        return False
    return not (unix_mode and (unix_mode & 0o170000) == 0o120000)


def import_package_archive(archive: Path, library: Path) -> Mod:
    """Validate and import one manager-ready ZIP without enabling it.

    The ZIP must contain exactly one mod.json and its payload directory. This
    function never runs anything from the archive; deployment stays a separate
    user action.
    """
    if archive.suffix.lower() != ".zip" or not archive.is_file():
        raise ValueError("Choose an existing .zip package archive.")
    if not library.is_dir():
        raise ValueError("Choose an existing package library before importing.")
    try:
        with zipfile.ZipFile(archive) as source:
            members = [member for member in source.infolist() if not member.is_dir()]
            if not members or len(members) > 5_000:
                raise ValueError("archive is empty or contains too many files")
            if sum(member.file_size for member in members) > 700 * 1024 * 1024:
                raise ValueError("archive is too large to import safely")
            if not all(_safe_archive_member(member) for member in members):
                raise ValueError("archive contains an unsafe path or link")
            manifests = [member for member in members if Path(member.filename).name == "mod.json"]
            if len(manifests) != 1:
                raise ValueError("archive must contain exactly one mod.json")
            manifest = manifests[0]
            root = Path(manifest.filename).parent
            try:
                relative_members = [(member, Path(member.filename).relative_to(root)) for member in members]
            except ValueError as error:
                raise ValueError("archive must contain one top-level package folder") from error
            staging = library / f".import-{uuid.uuid4().hex}"
            staging.mkdir()
            try:
                for member, relative in relative_members:
                    destination = _safe_target(staging, relative)
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    with source.open(member) as source_file, destination.open("wb") as destination_file:
                        shutil.copyfileobj(source_file, destination_file, length=1024 * 1024)
                mod = read_mod(staging)
                if mod.error:
                    raise ValueError(f"package manifest is invalid: {mod.error}")
                destination = library / mod.id
                if destination.exists():
                    raise ValueError(f"a package with ID '{mod.id}' is already in this library")
                staging.rename(destination)
                return read_mod(destination)
            except Exception:
                shutil.rmtree(staging, ignore_errors=True)
                raise
    except zipfile.BadZipFile as error:
        raise ValueError("The selected file is not a valid ZIP archive.") from error


def validate_selection(mods: dict[str, Mod], selected_ids: list[str], for_session: bool) -> list[str]:
    selected = set(selected_ids)
    errors: list[str] = []
    for mod_id in selected_ids:
        mod = mods.get(mod_id)
        if mod is None:
            errors.append(f"{mod_id}: not found in library")
            continue
        if mod.error:
            errors.append(f"{mod.name}: {mod.error}")
        if for_session and mod.multiplayer != SAFE:
            errors.append(f"{mod.name}: marked {mod.multiplayer}, not safe for online multiplayer")
        if for_session and mod.online_scope == "offline_only":
            errors.append(f"{mod.name}: marked offline_only and cannot be used in an online profile")
        missing = [dep for dep in mod.dependencies if dep not in selected]
        if missing:
            errors.append(f"{mod.name}: missing dependency {', '.join(missing)}")
    return errors


def build_manifest(mods: dict[str, Mod], selected_ids: list[str]) -> dict[str, Any]:
    errors = validate_selection(mods, selected_ids, for_session=True)
    if errors:
        raise ValueError("\n".join(errors))
    # Client-side packages may differ between players. Only group-required
    # packages are included in the lobby fingerprint.
    entries = [{"id": mods[mod_id].id, "name": mods[mod_id].name, "version": mods[mod_id].version, "sha256": mods[mod_id].digest} for mod_id in sorted(selected_ids) if mods[mod_id].online_scope == "shared"]
    canonical = json.dumps(entries, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return {"format": 1, "created_at": datetime.now(timezone.utc).isoformat(), "mods": entries, "fingerprint": hashlib.sha256(canonical).hexdigest()}


def resolve_game_root(selected: Path) -> tuple[Path, Path, Path]:
    """Return PAYDAY3 root, Paks/~mods, and UE4SS Mods directory."""
    selected = selected.resolve()
    candidates = (selected, selected / "PAYDAY3")
    for root in candidates:
        binary = root / "Binaries" / "Win64"
        if not binary.is_dir():
            binary = root / "Binaries" / "WinGDK"
        if (root / "Content").is_dir() or binary.is_dir():
            return root, root / "Content" / "Paks" / "~mods", binary / "Mods"
    raise ValueError("Choose the PAYDAY3 folder, or the game-install folder that contains PAYDAY3.")


def game_is_running() -> bool:
    try:
        output = subprocess.check_output(["tasklist", "/fo", "csv", "/nh"], text=True, encoding="utf-8", errors="ignore")
    except (OSError, subprocess.CalledProcessError):
        return False
    return any("payday3" in line.lower() for line in output.splitlines())


def _read_deployments() -> dict[str, Any]:
    try:
        data = json.loads(DEPLOYMENTS_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {"games": {}}
    except (OSError, json.JSONDecodeError):
        return {"games": {}}


def _write_deployments(data: dict[str, Any]) -> None:
    APP_DIR.mkdir(parents=True, exist_ok=True)
    temp = DEPLOYMENTS_FILE.with_suffix(".tmp")
    temp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    temp.replace(DEPLOYMENTS_FILE)


def _deployment_hash(record: Any) -> str:
    return str(record.get("sha256", "")) if isinstance(record, dict) else str(record or "")


def package_has_recorded_deployment(mod: Mod) -> bool:
    """Conservatively detect whether a package may still own deployed files."""
    payload_hashes = {sha256_file(file) for file, _relative in _relative_files(mod.payload)}
    for entry in _read_deployments().get("games", {}).values():
        if not isinstance(entry, dict):
            continue
        if mod.loader_name in entry.get("ue4ss_names", []):
            return True
        if any(_deployment_hash(record) in payload_hashes for record in entry.get("files", {}).values()):
            return True
    return False


def _relative_files(source: Path) -> list[tuple[Path, Path]]:
    return [(file, file.relative_to(source)) for file in source.rglob("*") if file.is_file()]


def _safe_target(root: Path, relative: Path) -> Path:
    target = (root / relative).resolve()
    if root.resolve() not in target.parents and target != root.resolve():
        raise ValueError("package contains an unsafe output path")
    return target


def _update_mods_txt(path: Path, enabled_names: set[str], disabled_names: set[str]) -> None:
    if not path.is_file():
        raise ValueError(f"UE4SS is not ready: missing {path}")
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    targets = enabled_names | disabled_names
    written: set[str] = set()
    output: list[str] = []
    pattern = re.compile(r"^(\s*)([^:#\s][^:]*?)(\s*:\s*)([01])(\s*(?:#.*)?)$")
    for line in lines:
        match = pattern.match(line)
        if match and match.group(2).strip() in targets:
            name = match.group(2).strip()
            output.append(f"{match.group(1)}{name} : {1 if name in enabled_names else 0}{match.group(5)}")
            written.add(name)
        else:
            output.append(line)
    for name in sorted(targets - written, key=str.lower):
        output.append(f"{name} : {1 if name in enabled_names else 0}")
    path.write_text("\n".join(output) + "\n", encoding="utf-8")


def apply_profile(mods: dict[str, Mod], selected_ids: list[str], game_selection: Path) -> str:
    """Safely copy the selected local package payloads into PAYDAY 3 locations."""
    errors = validate_selection(mods, selected_ids, for_session=False)
    if errors:
        raise ValueError("\n".join(errors))
    if game_is_running():
        raise ValueError("Close PAYDAY 3 before applying a profile.")
    game_root, pak_root, ue4ss_root = resolve_game_root(game_selection)
    if not (game_root / "Content").is_dir():
        raise ValueError("The selected PAYDAY3 folder is missing Content.")
    selected = [mods[mod_id] for mod_id in selected_ids]
    planned: dict[Path, tuple[Path, str]] = {}
    ue4ss_names: set[str] = set()
    for mod in selected:
        destination_root = pak_root if mod.deploy_type == "pak" else ue4ss_root / mod.loader_name
        if mod.deploy_type == "ue4ss":
            ue4ss_names.add(mod.loader_name)
        for source, relative in _relative_files(mod.payload):
            target = _safe_target(destination_root, relative)
            if target in planned and sha256_file(source) != sha256_file(planned[target][0]):
                raise ValueError(f"Two enabled packages would overwrite each other: {target.name}")
            planned[target] = (source, mod.id)
    state = _read_deployments()
    key = str(game_root).lower()
    previous = state.setdefault("games", {}).get(key, {"files": {}, "ue4ss_names": [], "fingerprint": ""})
    old_files: dict[str, str] = previous.get("files", {})
    if (ue4ss_names or previous.get("ue4ss_names")) and not (ue4ss_root / "mods.txt").is_file():
        raise ValueError(f"UE4SS is not ready: missing {ue4ss_root / 'mods.txt'}")
    desired_paths = {str(path): sha256_file(source) for path, (source, _mod_id) in planned.items()}
    # Never overwrite an unmanaged file, or a manager-owned file changed since
    # the last apply, unless it is already byte-identical to the desired payload.
    collisions: list[str] = []
    for target, (source, _mod_id) in planned.items():
        key_path = str(target)
        if target.exists():
            current_hash = sha256_file(target)
            source_hash = sha256_file(source)
            if key_path not in old_files and current_hash != source_hash:
                collisions.append(str(target))
            elif key_path in old_files and current_hash != old_files[key_path] and current_hash != source_hash:
                collisions.append(str(target))
    if collisions:
        raise ValueError("Refusing to overwrite unmanaged or changed game file(s):\n" + "\n".join(collisions[:8]))
    leftovers: list[str] = []
    for raw_path, expected_hash in old_files.items():
        target = Path(raw_path)
        if raw_path in desired_paths or not target.exists():
            continue
        if target.is_file() and sha256_file(target) == expected_hash:
            target.unlink()
            parent = target.parent
            protected_roots = {game_root, pak_root, ue4ss_root}
            while parent not in protected_roots and parent.exists() and not any(parent.iterdir()):
                parent.rmdir()
                parent = parent.parent
        else:
            leftovers.append(raw_path)
    for target, (source, _mod_id) in planned.items():
        target.parent.mkdir(parents=True, exist_ok=True)
        if not target.exists() or sha256_file(target) != sha256_file(source):
            shutil.copy2(source, target)
    if ue4ss_names or previous.get("ue4ss_names"):
        _update_mods_txt(ue4ss_root / "mods.txt", ue4ss_names, set(previous.get("ue4ss_names", [])) - ue4ss_names)
    manifest_fingerprint = ""
    try:
        manifest_fingerprint = build_manifest(mods, selected_ids)["fingerprint"]
    except ValueError:
        pass  # Local-only profiles are deployable but cannot form a shared session.
    state["games"][key] = {"files": desired_paths, "ue4ss_names": sorted(ue4ss_names), "fingerprint": manifest_fingerprint}
    _write_deployments(state)
    message = f"Applied {len(selected)} package(s) to {game_root}."
    if leftovers:
        message += f" {len(leftovers)} changed file(s) were left untouched for safety."
    return message


def deployment_matches(game_selection: Path, fingerprint: str) -> tuple[bool, str]:
    game_root, _pak_root, _ue4ss_root = resolve_game_root(game_selection)
    entry = _read_deployments().get("games", {}).get(str(game_root).lower())
    if not entry or entry.get("fingerprint") != fingerprint:
        return False, "Apply this profile to the selected game folder before starting or joining a session."
    for raw_path, record in entry.get("files", {}).items():
        expected_hash = _deployment_hash(record)
        file = Path(raw_path)
        if not file.is_file() or sha256_file(file) != expected_hash:
            return False, f"A managed game file changed or is missing: {file.name}. Reapply the profile."
    return True, "Profile is deployed and matches this session manifest."
