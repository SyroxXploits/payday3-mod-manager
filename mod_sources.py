"""Trusted online catalogue and package installation helpers."""

from __future__ import annotations

import html
import json
import os
import re
import shutil
import stat
import subprocess
import tempfile
import urllib.parse
import urllib.error
import urllib.request
import uuid
import zipfile
from pathlib import Path, PurePosixPath
from typing import Any, Callable

from mod_core import Mod, read_mod

API_ROOT = "https://api.modworkshop.net"
STORAGE_ROOT = "https://storage.modworkshop.net"
NEXUS_V1_ROOT = "https://api.nexusmods.com/v1"
NEXUS_V3_ROOT = "https://api.nexusmods.com/v3"
NEXUS_GAME = "payday3"
GAME_ID = 853
USER_AGENT = "PD3ModManager/2.0 (community mod manager)"
MAX_DOWNLOAD = 750 * 1024 * 1024
MAX_EXPANDED = 2 * 1024 * 1024 * 1024
MAX_FILES = 10_000
PAK_EXTENSIONS = {".pak", ".utoc", ".ucas", ".sig", ".ubulk"}
PD3_UE4SS_MOD_ID = "44048"
PD3_UE4SS_REQUIRED = (
    "dxgi.dll",
    "UE4SS.dll",
    "UE4SS-settings.ini",
    "Mods/mods.txt",
    "Mods/AllowModsMod/dlls/main.dll",
)
_NOT_FOUND = object()
ProgressCallback = Callable[[str, int, int], None]


def _request_json(path: str, params: dict[str, Any] | None = None, *, not_found: Any = _NOT_FOUND) -> Any:
    query = urllib.parse.urlencode({key: value for key, value in (params or {}).items() if value not in (None, "")})
    url = API_ROOT + path + ("?" + query if query else "")
    request = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=25) as response:
            body = response.read().decode("utf-8").strip()
            if not body:
                if not_found is not _NOT_FOUND:
                    return not_found
                raise ValueError("ModWorkshop returned an empty response")
            return json.loads(body)
    except urllib.error.HTTPError as error:
        if error.code == 404 and not_found is not _NOT_FOUND:
            return not_found
        raise ValueError(f"ModWorkshop returned HTTP {error.code}: {error.reason}") from error
    except Exception as error:
        raise ValueError(f"ModWorkshop is unavailable: {error}") from error


def _plain_text(value: Any, limit: int = 260) -> str:
    text = html.unescape(str(value or ""))
    text = re.sub(r"!\[[^]]*]\([^)]*\)", "", text)
    text = re.sub(r"\[([^]]+)]\([^)]*\)", r"\1", text)
    text = re.sub(r"https?://\S+", "", text)
    text = re.sub(r"[`*_>#|~-]+", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text[:limit].rstrip() + ("…" if len(text) > limit else "")


def _detail_text(value: Any, limit: int = 6000) -> str:
    """Turn source markdown/HTML into readable, paragraph-preserving drawer text."""
    text = html.unescape(str(value or "")).replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"!\[[^]]*]\([^)]*\)", "", text)
    text = re.sub(r"\[([^]]+)]\([^)]*\)", r"\1", text)
    text = re.sub(r"<br\s*/?>", "\n", text, flags=re.IGNORECASE)
    text = re.sub(r"</(?:p|div|li|h[1-6])>", "\n", text, flags=re.IGNORECASE)
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"\{#[0-9A-Fa-f]{6}\}", "", text)
    text = re.sub(r"[*_`~]+", "", text)
    lines = [re.sub(r"\s+", " ", re.sub(r"^[#>*`~\-\s]+", "", line)).strip() for line in text.split("\n")]
    text = "\n".join(line for index, line in enumerate(lines) if line or (index and lines[index - 1]))
    return text[:limit].strip() + ("…" if len(text) > limit else "")


def _tag_names(item: dict[str, Any]) -> list[str]:
    return [str(tag.get("name", "")).strip() for tag in item.get("tags", []) if isinstance(tag, dict) and tag.get("name")]


def _catalogue_scope(tags: list[str]) -> str:
    normalized = {re.sub(r"[^a-z]", "", tag.lower()) for tag in tags}
    return "multiplayer" if "clientside" in normalized else "offline"


def list_modworkshop(query: str = "", sort: str = "bumped_at", page: int = 1, limit: int = 30) -> dict[str, Any]:
    if sort not in {"bumped_at", "downloads", "likes", "published_at"}:
        sort = "bumped_at"
    payload = _request_json(
        f"/games/{GAME_ID}/mods",
        {"query": query.strip()[:150], "sort": sort, "page": max(1, page), "limit": min(max(limit, 1), 30)},
    )
    mods = []
    for item in payload.get("data", []):
        if not isinstance(item, dict) or not item.get("approved") or item.get("suspended"):
            continue
        thumbnail = item.get("thumbnail") if isinstance(item.get("thumbnail"), dict) else {}
        user = item.get("user") if isinstance(item.get("user"), dict) else {}
        category = item.get("category") if isinstance(item.get("category"), dict) else {}
        tags = _tag_names(item)
        mods.append(
            {
                "source": "modworkshop",
                "source_id": str(item.get("id", "")),
                "package_id": f"mws-{item.get('id')}",
                "name": str(item.get("name", "Untitled mod")),
                "version": str(item.get("version") or "latest"),
                "author": str(user.get("name") or "Unknown"),
                "description": _plain_text(item.get("short_desc") or item.get("desc") or "No description supplied."),
                "category": str(category.get("name") or "Misc"),
                "tags": tags[:6],
                "catalog_scope": _catalogue_scope(tags),
                "downloads": int(item.get("downloads") or 0),
                "likes": int(item.get("likes") or 0),
                "updated_at": str(item.get("updated_at") or ""),
                "thumbnail": str(thumbnail.get("file") or ""),
                "installable": bool(item.get("has_download")) and not bool(item.get("disable_mod_managers")),
                "page_url": f"https://modworkshop.net/mod/{item.get('id')}",
            }
        )
    meta = payload.get("meta") if isinstance(payload.get("meta"), dict) else {}
    return {
        "mods": mods,
        "page": int(meta.get("current_page") or page),
        "pages": int(meta.get("last_page") or 1),
        "total": int(meta.get("total") or len(mods)),
    }


def _nexus_request(path: str, api_key: str = "", *, version: int = 1) -> Any:
    root = NEXUS_V3_ROOT if version == 3 else NEXUS_V1_ROOT
    headers = {
        "Accept": "application/json",
        "User-Agent": USER_AGENT,
        "Application-Name": "PD3 Mod Manager",
        "Application-Version": "2.0.0",
    }
    if api_key:
        headers["apikey"] = api_key
    request = urllib.request.Request(root + path, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=25) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        if path == "/users/validate.json" and error.code in {401, 403}:
            raise ValueError(
                "Nexus Mods rejected this key. Regenerate it in Account Settings > API Access, then copy the complete Personal API Key exactly as shown."
            ) from error
        if error.code == 403 and "download_link" in path:
            raise ValueError("Nexus direct downloads require Premium access. Free users can use Manual Download, then Import ZIP.") from error
        try:
            detail = json.loads(error.read().decode("utf-8")).get("message", error.reason)
        except Exception:
            detail = error.reason
        raise ValueError(f"Nexus returned {error.code}: {detail}") from error
    except Exception as error:
        raise ValueError(f"Nexus Mods is unavailable: {error}") from error


def validate_nexus_key(api_key: str) -> dict[str, Any]:
    api_key = api_key.strip()
    if not re.fullmatch(r"[\x21-\x7e]{24,512}", api_key):
        raise ValueError(
            "That does not look like a complete Nexus Mods Personal API Key. Copy the full value from Account Settings > API Access."
        )
    value = _nexus_request("/users/validate.json", api_key)
    return {
        "name": str(value.get("name") or "Nexus user"),
        "is_premium": bool(value.get("is_premium")),
        "is_supporter": bool(value.get("is_supporter")),
    }


def _nexus_item(item: dict[str, Any], *, authenticated: bool) -> dict[str, Any]:
    raw_id = item.get("mod_id") or item.get("id")
    page_url = str(item.get("mod_page_url") or f"https://www.nexusmods.com/{NEXUS_GAME}/mods/{raw_id}")
    if not raw_id:
        match = re.search(r"/mods/(\d+)", page_url)
        raw_id = match.group(1) if match else ""
    return {
        "source": "nexus",
        "source_id": str(raw_id),
        "package_id": f"nexus-{raw_id}",
        "name": str(item.get("name") or "Untitled mod"),
        "version": str(item.get("version") or "latest"),
        "author": str(item.get("author") or "Unknown"),
        "description": _plain_text(item.get("summary") or item.get("description") or "No description supplied."),
        "category": str(item.get("category_name") or "Nexus Mods"),
        "tags": [],
        "catalog_scope": "offline",
        "downloads": int(item.get("mod_downloads") or item.get("unique_downloads") or 0),
        "likes": int(item.get("endorsement_count") or 0),
        "updated_at": str(item.get("updated_time") or item.get("updated_timestamp") or ""),
        "thumbnail": "",
        "image_url": str(item.get("picture_url") or ""),
        "installable": authenticated and bool(raw_id),
        "auth_required": not authenticated,
        "page_url": page_url,
    }


def list_nexus(query: str = "", sort: str = "bumped_at", api_key: str = "") -> dict[str, Any]:
    authenticated = bool(api_key)
    items: list[dict[str, Any]] = []
    if authenticated:
        endpoints = ["latest_updated", "latest_added", "trending"]
        seen: set[str] = set()
        for endpoint in endpoints:
            feed = _nexus_request(f"/games/{NEXUS_GAME}/mods/{endpoint}.json", api_key)
            for raw in feed if isinstance(feed, list) else []:
                mod = _nexus_item(raw, authenticated=True)
                if mod["source_id"] and mod["source_id"] not in seen:
                    seen.add(mod["source_id"])
                    items.append(mod)
    else:
        payload = _nexus_request(f"/games/{NEXUS_GAME}/trending-mods", version=3)
        raw_items = (payload.get("data") or {}).get("mods", []) if isinstance(payload, dict) else []
        items = [_nexus_item(raw, authenticated=False) for raw in raw_items if isinstance(raw, dict)]

    needle = query.strip().lower()
    if needle:
        items = [item for item in items if needle in " ".join((item["name"], item["author"], item["description"], item["category"])).lower()]
    sort_key = {
        "downloads": lambda item: item["downloads"],
        "likes": lambda item: item["likes"],
        "published_at": lambda item: item["source_id"],
        "bumped_at": lambda item: item["updated_at"],
    }.get(sort, lambda item: item["updated_at"])
    items.sort(key=sort_key, reverse=True)
    return {"mods": items, "page": 1, "pages": 1, "total": len(items), "authenticated": authenticated}


def catalogue_detail(source: str, source_id: str, api_key: str = "") -> dict[str, Any]:
    if not re.fullmatch(r"\d{1,12}", str(source_id)):
        raise ValueError("Invalid mod identifier")
    source_id = str(source_id)
    if source == "nexus":
        if not api_key:
            raise ValueError("Connect Nexus Mods to load the complete description")
        item = _nexus_request(f"/games/{NEXUS_GAME}/mods/{source_id}.json", api_key)
        if not isinstance(item, dict):
            raise ValueError("Nexus returned an invalid mod record")
        detail = _nexus_item(item, authenticated=True)
        picture = str(item.get("picture_url") or detail.get("image_url") or "")
        files_payload = _nexus_request(f"/games/{NEXUS_GAME}/mods/{source_id}/files.json", api_key)
        files = files_payload.get("files", []) if isinstance(files_payload, dict) else []
        supported_files = []
        for file in files:
            if not isinstance(file, dict) or int(file.get("category_id") or 0) == 6:
                continue
            filename = str(file.get("file_name") or "")
            if Path(filename).suffix.lower() not in {".zip", ".rar", ".7z", ".tar", ".gz", *PAK_EXTENSIONS}:
                continue
            size = int(file.get("size_in_bytes") or file.get("file_size_in_bytes") or 0)
            if not size:
                size = int(file.get("size_kb") or file.get("file_size") or 0) * 1024
            supported_files.append({
                "id": str(file.get("file_id") or ""),
                "name": str(file.get("name") or filename or "Download"),
                "description": _plain_text(file.get("description") or "", 300),
                "filename": filename,
                "type": Path(filename).suffix.lstrip(".").upper() or "ARCHIVE",
                "size": size,
                "version": str(file.get("version") or ""),
                "created_at": str(file.get("uploaded_time") or ""),
                "downloads": int(file.get("download_count") or 0),
                "primary": int(file.get("category_id") or 0) == 1,
            })
        return {
            **detail,
            "description": _detail_text(item.get("description") or item.get("summary") or "No description supplied."),
            "instructions": "",
            "changelog": "",
            "images": [picture] if picture.startswith("https://") else [],
            "views": 0,
            "files": supported_files,
            "file_selection": "single",
        }

    item = _request_json(f"/mods/{source_id}")
    if not isinstance(item, dict) or int(item.get("game_id") or 0) != GAME_ID or not item.get("approved") or item.get("suspended"):
        raise ValueError("This PAYDAY 3 mod is not available")
    thumbnail = item.get("thumbnail") if isinstance(item.get("thumbnail"), dict) else {}
    user = item.get("user") if isinstance(item.get("user"), dict) else {}
    category = item.get("category") if isinstance(item.get("category"), dict) else {}
    filenames: list[str] = []
    for image in item.get("images", []):
        filename = str(image.get("file") or "") if isinstance(image, dict) and image.get("visible", True) else ""
        if filename and re.fullmatch(r"[A-Za-z0-9._-]{1,180}\.(?:webp|png|jpe?g)", filename, re.IGNORECASE):
            filenames.append(filename)
    thumbnail_file = str(thumbnail.get("file") or "")
    if not filenames and thumbnail_file:
        filenames.append(thumbnail_file)
    template = item.get("instructs_template") if isinstance(item.get("instructs_template"), dict) else {}
    images = [f"/api/catalog/full-image/{urllib.parse.quote(filename)}" for filename in filenames[:8]]
    files = list_modworkshop_files(source_id) if item.get("has_download") and not item.get("disable_mod_managers") else []
    return {
        "source": "modworkshop",
        "source_id": source_id,
        "package_id": f"mws-{source_id}",
        "name": str(item.get("name") or "Untitled mod"),
        "version": str(item.get("version") or "latest"),
        "author": str(user.get("name") or "Unknown"),
        "description": _detail_text(item.get("desc") or item.get("short_desc") or "No description supplied."),
        "instructions": _detail_text(item.get("instructions") or template.get("instructions") or "", 3500),
        "changelog": _detail_text(item.get("changelog") or "", 3500),
        "category": str(category.get("name") or "Misc"),
        "tags": _tag_names(item)[:10],
        "catalog_scope": _catalogue_scope(_tag_names(item)),
        "downloads": int(item.get("downloads") or 0),
        "likes": int(item.get("likes") or 0),
        "views": int(item.get("views") or 0),
        "updated_at": str(item.get("updated_at") or ""),
        "thumbnail": thumbnail_file,
        "image_url": images[0] if images else "",
        "images": images,
        "installable": bool(item.get("has_download")) and not bool(item.get("disable_mod_managers")),
        "page_url": f"https://modworkshop.net/mod/{source_id}",
        "files": files,
        "file_selection": "multiple",
    }


def _modworkshop_files_raw(source_id: str) -> list[dict[str, Any]]:
    payload = _request_json(f"/mods/{source_id}/files", {"per_page": 100}, not_found={"data": []})
    items = payload.get("data", []) if isinstance(payload, dict) else payload if isinstance(payload, list) else []
    return [item for item in items if isinstance(item, dict)]


def list_modworkshop_files(source_id: str) -> list[dict[str, Any]]:
    """Return safe display metadata for each manager-installable source file."""
    files: list[dict[str, Any]] = []
    for item in _modworkshop_files_raw(source_id):
        filename = _download_filename(item)
        suffix = Path(filename).suffix.lower()
        if suffix not in {".zip", ".rar", ".7z", ".tar", ".gz", *PAK_EXTENSIONS} or not item.get("download_url"):
            continue
        files.append({
            "id": str(item.get("id") or ""),
            "name": str(item.get("name") or filename or "Download"),
            "description": _plain_text(item.get("desc") or "", 300),
            "filename": filename,
            "type": str(item.get("type") or suffix.lstrip(".")).upper(),
            "size": int(item.get("size") or 0),
            "version": str(item.get("version") or ""),
            "created_at": str(item.get("created_at") or ""),
            "downloads": int(item.get("downloads") or 0),
            "primary": str(item.get("label") or "").lower() in {"main", "primary"},
        })
    return files


def _safe_archive_name(name: str) -> bool:
    normalized = name.replace("\\", "/")
    path = PurePosixPath(normalized)
    return bool(normalized) and not path.is_absolute() and ".." not in path.parts and not re.match(r"^[A-Za-z]:", normalized)


def _extract_zip(archive: Path, destination: Path) -> None:
    with zipfile.ZipFile(archive) as source:
        members = source.infolist()
        files = [member for member in members if not member.is_dir()]
        if not files or len(files) > MAX_FILES or sum(member.file_size for member in files) > MAX_EXPANDED:
            raise ValueError("The downloaded archive is empty or too large to install safely")
        for member in members:
            mode = (member.external_attr >> 16) & 0o170000
            if not _safe_archive_name(member.filename) or mode == stat.S_IFLNK or member.flag_bits & 1:
                raise ValueError("The downloaded archive contains an unsafe path, link, or encrypted file")
        for member in files:
            target = destination.joinpath(*PurePosixPath(member.filename.replace("\\", "/")).parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            with source.open(member) as input_file, target.open("wb") as output_file:
                shutil.copyfileobj(input_file, output_file, length=1024 * 1024)


def _extract_with_tar(archive: Path, destination: Path) -> None:
    tar = shutil.which("tar")
    if not tar:
        raise ValueError("This archive needs Windows tar or 7-Zip to extract")
    listing = subprocess.run([tar, "-tf", str(archive)], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
    names = [line.strip() for line in listing.stdout.splitlines() if line.strip()]
    verbose = subprocess.run([tar, "-tvf", str(archive)], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
    if listing.returncode or verbose.returncode or not names or len(names) > MAX_FILES:
        raise ValueError("The downloaded archive could not be inspected safely")
    if any(not _safe_archive_name(name) for name in names):
        raise ValueError("The downloaded archive contains an unsafe path")
    if any(line and line[0] not in {"-", "d"} for line in verbose.stdout.splitlines()):
        raise ValueError("The downloaded archive contains a link or unsupported entry")
    extracted = subprocess.run([tar, "-xf", str(archive), "-C", str(destination)], capture_output=True, text=True, timeout=300)
    if extracted.returncode:
        raise ValueError("The downloaded archive could not be extracted")
    files = [item for item in destination.rglob("*") if item.is_file()]
    if any(item.is_symlink() for item in destination.rglob("*")) or sum(item.stat().st_size for item in files) > MAX_EXPANDED:
        raise ValueError("The extracted archive is unsafe or too large")


def _download_trusted(
    url: str,
    destination: Path,
    allowed_hosts: tuple[str, ...],
    maximum: int = MAX_DOWNLOAD,
    progress: ProgressCallback | None = None,
) -> None:
    parsed = urllib.parse.urlparse(url)
    hostname = (parsed.hostname or "").lower()
    if parsed.scheme != "https" or not any(hostname == host or hostname.endswith("." + host) for host in allowed_hosts):
        raise ValueError("The source returned an untrusted download address")
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=45) as response, destination.open("wb") as output:
        declared = int(response.headers.get("Content-Length", "0") or 0)
        if declared > maximum:
            raise ValueError("The mod download is too large")
        total = 0
        if progress:
            progress("downloading", 0, declared)
        while True:
            chunk = response.read(1024 * 1024)
            if not chunk:
                break
            total += len(chunk)
            if total > maximum:
                raise ValueError("The mod download is too large")
            output.write(chunk)
            if progress:
                progress("downloading", total, declared)
        if progress:
            progress("downloading", total, declared or total)


def _download(url: str, destination: Path, maximum: int = MAX_DOWNLOAD, progress: ProgressCallback | None = None) -> None:
    _download_trusted(url, destination, ("storage.modworkshop.net",), maximum, progress)


def _download_filename(download: dict[str, Any]) -> str:
    filename = Path(str(download.get("file") or download.get("name") or "mod.zip")).name
    download_type = str(download.get("type") or "").lower()
    known_types = {"zip", "rar", "7z", "tar", "gz", *(extension.lstrip(".") for extension in PAK_EXTENSIONS)}
    if not Path(filename).suffix and download_type in known_types:
        filename += "." + download_type
    return filename


def _modworkshop_download(source_id: str) -> dict[str, Any]:
    """Resolve a manager-downloadable file across old and current MWS listings."""
    download = _request_json(f"/mods/{source_id}/files/primary", not_found=None)
    if not isinstance(download, dict) or not download.get("download_url"):
        download = _request_json(f"/mods/{source_id}/files/latest", not_found=None)
    if not isinstance(download, dict) or not download.get("download_url"):
        raise ValueError(
            "This ModWorkshop listing has no direct downloadable file. Click the mod card, open Source page, "
            "and use Manual Download, then Import ZIP."
        )
    return download


def _copy_pak_payload(extracted: Path, payload: Path) -> bool:
    files = [item for item in extracted.rglob("*") if item.is_file() and item.suffix.lower() in PAK_EXTENSIONS]
    if not any(item.suffix.lower() == ".pak" for item in files):
        return False
    seen: set[str] = set()
    for source in files:
        key = source.name.lower()
        target = payload / source.name
        if key in seen or target.exists():
            raise ValueError(f"The archive contains duplicate package file names: {source.name}")
        seen.add(key)
        shutil.copy2(source, target)
    return True


def _copy_ue4ss_payload(extracted: Path, payload: Path) -> str:
    scripts = [item for item in extracted.rglob("Scripts") if item.is_dir() and (item / "main.lua").is_file()]
    if len(scripts) != 1:
        return ""
    root = scripts[0].parent
    loader_name = re.sub(r"[^A-Za-z0-9._-]+", "-", root.name).strip("-")[:80]
    if not loader_name:
        return ""
    for source in root.rglob("*"):
        if source.is_file():
            relative = source.relative_to(root)
            target = payload / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
    return loader_name


def _extract_download(archive: Path, extracted: Path, source_name: str) -> None:
    extracted.mkdir()
    suffix = archive.suffix.lower()
    if suffix == ".zip":
        _extract_zip(archive, extracted)
    elif suffix in {".rar", ".7z", ".tar", ".gz"}:
        _extract_with_tar(archive, extracted)
    elif suffix in PAK_EXTENSIONS:
        shutil.copy2(archive, extracted / archive.name)
    else:
        raise ValueError(f"This {source_name} file uses an unsupported format ({suffix or 'unknown'})")


def _installed_source_file_ids(destination: Path) -> set[str]:
    manifest = destination / "mod.json"
    if not manifest.is_file():
        return set()
    try:
        source = json.loads(manifest.read_text(encoding="utf-8")).get("source", {})
        values = source.get("file_ids", [])
        if source.get("file_id") not in (None, ""):
            values = [*values, source["file_id"]]
        return {str(value) for value in values if str(value)}
    except (OSError, ValueError, TypeError):
        return set()


def _commit_staging(staging: Path, destination: Path) -> None:
    """Atomically add or replace a manager package without leaving a partial install."""
    if not destination.exists():
        staging.rename(destination)
        return
    backup = destination.with_name(f".{destination.name}-backup-{uuid.uuid4().hex}")
    destination.rename(backup)
    try:
        staging.rename(destination)
    except Exception:
        backup.rename(destination)
        raise
    shutil.rmtree(backup, ignore_errors=True)


def install_modworkshop(
    source_id: str,
    library: Path,
    progress: ProgressCallback | None = None,
    file_ids: list[str] | None = None,
) -> Mod:
    if not re.fullmatch(r"\d{1,10}", source_id):
        raise ValueError("Invalid ModWorkshop mod ID")
    if progress:
        progress("preparing", 0, 0)
    detail = _request_json(f"/mods/{source_id}")
    if int(detail.get("game_id") or 0) != GAME_ID or not detail.get("approved") or detail.get("suspended"):
        raise ValueError("This is not an approved PAYDAY 3 mod")
    if detail.get("disable_mod_managers"):
        raise ValueError("The author has disabled mod-manager installation for this mod")
    package_id = f"mws-{source_id}"
    destination = (library / package_id).resolve()
    requested = {str(value) for value in (file_ids or []) if re.fullmatch(r"\d{1,12}", str(value))}
    if file_ids is not None and len(requested) != len({str(value) for value in file_ids}):
        raise ValueError("One of the selected ModWorkshop files is invalid")
    if requested:
        available = _modworkshop_files_raw(source_id)
        by_id = {str(item.get("id") or ""): item for item in available if item.get("download_url")}
        requested |= _installed_source_file_ids(destination)
        missing = requested - set(by_id)
        if missing:
            raise ValueError("One or more selected files are no longer available from ModWorkshop")
        downloads = [by_id[file_id] for file_id in sorted(requested, key=int)]
    else:
        if destination.exists():
            raise ValueError("This mod is already installed")
        downloads = [_modworkshop_download(source_id)]
        requested = {str(downloads[0].get("id") or "")}
    library.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="pd3mod-") as temporary_name:
        temporary = Path(temporary_name)
        staging = library / f".install-{uuid.uuid4().hex}"
        payload = staging / "payload"
        payload.mkdir(parents=True)
        try:
            deploy_type = "pak"
            loader_name = package_id
            total_expected = sum(max(0, int(item.get("size") or 0)) for item in downloads)
            downloaded_before = 0
            found_pak = False
            found_ue4ss = False
            for index, download in enumerate(downloads):
                filename = _download_filename(download)
                archive = temporary / f"{index}-{filename}"

                def combined_progress(stage: str, current: int, _total: int, before: int = downloaded_before) -> None:
                    if progress:
                        progress(stage, before + current, total_expected or before + _total)

                _download(str(download["download_url"]), archive, progress=combined_progress)
                downloaded_before += archive.stat().st_size
                if progress:
                    progress("installing", index + 1, len(downloads))
                extracted = temporary / f"extracted-{index}"
                _extract_download(archive, extracted, "ModWorkshop")
                if _copy_pak_payload(extracted, payload):
                    found_pak = True
                    continue
                if len(downloads) > 1:
                    raise ValueError("UE4SS downloads must be installed as a separate mod package")
                loader_name = _copy_ue4ss_payload(extracted, payload)
                if not loader_name:
                    raise ValueError("No PAYDAY 3 PAK or UE4SS mod payload was found in this download")
                found_ue4ss = True
            if found_pak and found_ue4ss:
                raise ValueError("PAK and UE4SS downloads cannot be combined in one package")
            if found_ue4ss:
                deploy_type = "ue4ss"

            tags = _tag_names(detail)
            client_side = any(tag.lower() == "client-side" for tag in tags)
            dependencies = []
            for dependency in detail.get("dependencies", []):
                if isinstance(dependency, dict) and not dependency.get("optional") and dependency.get("mod_id"):
                    dependencies.append(f"mws-{dependency['mod_id']}")
            thumbnail = detail.get("thumbnail") if isinstance(detail.get("thumbnail"), dict) else {}
            icon_name = ""
            if thumbnail.get("file"):
                icon_name = "icon.webp"
                try:
                    _download(f"{STORAGE_ROOT}/mods/images/thumbnail_{thumbnail['file']}", staging / icon_name, 8 * 1024 * 1024)
                except Exception:
                    icon_name = ""
            metadata = {
                "id": package_id,
                "name": str(detail.get("name") or package_id),
                "version": str(detail.get("version") or downloads[0].get("version") or "latest"),
                "author": str((detail.get("user") or {}).get("name") or "Unknown"),
                "description": _plain_text(detail.get("short_desc") or detail.get("desc") or "No description supplied.", 1400),
                "source_url": f"https://modworkshop.net/mod/{source_id}",
                "icon": icon_name or "icon.png",
                "multiplayer": "safe" if client_side else "unknown",
                "online_scope": "client_side" if client_side else "offline_only",
                "deployment": deploy_type,
                "loader_name": loader_name,
                "dependencies": dependencies,
                "source": {
                    "provider": "modworkshop",
                    "id": source_id,
                    "file_id": downloads[0].get("id") if len(downloads) == 1 else None,
                    "file_ids": sorted(requested),
                },
            }
            (staging / "mod.json").write_text(json.dumps(metadata, indent=2, ensure_ascii=False), encoding="utf-8")
            mod = read_mod(staging)
            if mod.error:
                raise ValueError(f"The generated package is invalid: {mod.error}")
            _commit_staging(staging, destination)
            if progress:
                progress("finalizing", 1, 1)
            return read_mod(destination)
        except Exception:
            shutil.rmtree(staging, ignore_errors=True)
            raise


def install_nexus(
    source_id: str,
    api_key: str,
    library: Path,
    progress: ProgressCallback | None = None,
    file_ids: list[str] | None = None,
) -> Mod:
    if not api_key:
        raise ValueError("Connect your Nexus Mods account before installing")
    if not re.fullmatch(r"\d{1,10}", source_id):
        raise ValueError("Invalid Nexus Mods mod ID")
    if progress:
        progress("preparing", 0, 0)
    detail = _nexus_request(f"/games/{NEXUS_GAME}/mods/{source_id}.json", api_key)
    files_payload = _nexus_request(f"/games/{NEXUS_GAME}/mods/{source_id}/files.json", api_key)
    files = files_payload.get("files", []) if isinstance(files_payload, dict) else []
    supported = [
        item for item in files
        if isinstance(item, dict)
        and Path(str(item.get("file_name") or "")).suffix.lower() in {".zip", ".rar", ".7z", ".tar", ".gz", *PAK_EXTENSIONS}
        and int(item.get("category_id") or 0) != 6
    ]
    if not supported:
        raise ValueError("Nexus does not provide a supported PAK or UE4SS archive for this mod")
    requested = [str(value) for value in (file_ids or []) if re.fullmatch(r"\d{1,12}", str(value))]
    if file_ids is not None and len(requested) != len(file_ids):
        raise ValueError("One of the selected Nexus files is invalid")
    if len(requested) > 1:
        raise ValueError("Choose one Nexus file variant at a time")
    if requested:
        selected_file = next((item for item in supported if str(item.get("file_id") or "") == requested[0]), None)
        if not selected_file:
            raise ValueError("The selected Nexus file is no longer available")
    else:
        primary = [item for item in supported if int(item.get("category_id") or 0) == 1]
        selected_file = max(primary or supported, key=lambda item: int(item.get("uploaded_timestamp") or item.get("file_id") or 0))
    file_id = str(selected_file.get("file_id") or "")
    links = _nexus_request(f"/games/{NEXUS_GAME}/mods/{source_id}/files/{file_id}/download_link.json", api_key)
    download_url = next((str(item.get("URI")) for item in links if isinstance(item, dict) and item.get("URI")), "") if isinstance(links, list) else ""
    if not download_url:
        raise ValueError("Nexus did not return a download mirror")

    package_id = f"nexus-{source_id}"
    destination = (library / package_id).resolve()
    if destination.exists() and not requested:
        raise ValueError("This mod is already installed")
    library.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="pd3nexus-") as temporary_name:
        temporary = Path(temporary_name)
        filename = Path(str(selected_file.get("file_name") or f"nexus-{source_id}.zip")).name
        archive = temporary / filename
        _download_trusted(download_url, archive, ("nexusmods.com", "nexus-cdn.com", "nexusmods.net"), progress=progress)
        if progress:
            progress("installing", archive.stat().st_size, archive.stat().st_size)
        extracted = temporary / "extracted"
        extracted.mkdir()
        suffix = archive.suffix.lower()
        if suffix == ".zip":
            _extract_zip(archive, extracted)
        elif suffix in {".rar", ".7z", ".tar", ".gz"}:
            _extract_with_tar(archive, extracted)
        elif suffix in PAK_EXTENSIONS:
            shutil.copy2(archive, extracted / archive.name)
        else:
            raise ValueError(f"This Nexus file uses an unsupported format ({suffix or 'unknown'})")

        staging = library / f".install-{uuid.uuid4().hex}"
        payload = staging / "payload"
        payload.mkdir(parents=True)
        try:
            deploy_type = "pak"
            loader_name = package_id
            if not _copy_pak_payload(extracted, payload):
                loader_name = _copy_ue4ss_payload(extracted, payload)
                if not loader_name:
                    raise ValueError("No PAYDAY 3 PAK or UE4SS payload was found in this Nexus download")
                deploy_type = "ue4ss"
            icon_name = ""
            picture_url = str(detail.get("picture_url") or "")
            if picture_url:
                extension = Path(urllib.parse.urlparse(picture_url).path).suffix.lower()
                icon_name = "icon" + (extension if extension in {".png", ".jpg", ".jpeg", ".webp"} else ".jpg")
                try:
                    _download_trusted(picture_url, staging / icon_name, ("nexusmods.com", "nexus-cdn.com"), 8 * 1024 * 1024)
                except Exception:
                    icon_name = ""
            metadata = {
                "id": package_id,
                "name": str(detail.get("name") or package_id),
                "version": str(detail.get("version") or selected_file.get("version") or "latest"),
                "author": str(detail.get("author") or "Unknown"),
                "description": _plain_text(detail.get("summary") or detail.get("description") or "No description supplied.", 1400),
                "source_url": f"https://www.nexusmods.com/{NEXUS_GAME}/mods/{source_id}",
                "icon": icon_name or "icon.png",
                "multiplayer": "unknown",
                "online_scope": "offline_only",
                "deployment": deploy_type,
                "loader_name": loader_name,
                "dependencies": [],
                "source": {"provider": "nexus", "id": source_id, "file_id": file_id, "file_ids": [file_id]},
            }
            (staging / "mod.json").write_text(json.dumps(metadata, indent=2, ensure_ascii=False), encoding="utf-8")
            mod = read_mod(staging)
            if mod.error:
                raise ValueError(f"The generated Nexus package is invalid: {mod.error}")
            _commit_staging(staging, destination)
            if progress:
                progress("finalizing", 1, 1)
            return read_mod(destination)
        except Exception:
            shutil.rmtree(staging, ignore_errors=True)
            raise


def install_pd3_ue4ss(
    binary_dir: Path,
    backup_root: Path,
    progress: ProgressCallback | None = None,
) -> dict[str, Any]:
    """Install the approved PAYDAY 3 UE4SS loader from ModWorkshop 44048."""
    binary_dir = binary_dir.resolve()
    if not binary_dir.is_dir() or binary_dir.name.casefold() not in {"win64", "wingdk"}:
        raise ValueError("Choose a valid PAYDAY 3 installation before installing UE4SS")
    if all((binary_dir / PurePosixPath(relative)).is_file() for relative in PD3_UE4SS_REQUIRED):
        return {"installed": True, "version": "detected", "files": 0, "backup": ""}

    if progress:
        progress("preparing", 0, 0)
    detail = _request_json(f"/mods/{PD3_UE4SS_MOD_ID}")
    if int(detail.get("game_id") or 0) != GAME_ID or not detail.get("approved") or detail.get("suspended"):
        raise ValueError("The trusted PD3 UE4SS package is currently unavailable")
    download = _modworkshop_download(PD3_UE4SS_MOD_ID)

    with tempfile.TemporaryDirectory(prefix="pd3-ue4ss-") as temporary_name:
        temporary = Path(temporary_name)
        archive = temporary / _download_filename(download)
        _download(str(download["download_url"]), archive, maximum=64 * 1024 * 1024, progress=progress)
        extracted = temporary / "extracted"
        _extract_download(archive, extracted, "PD3 UE4SS")

        files = [item for item in extracted.rglob("*") if item.is_file()]
        if not files or any(item.relative_to(extracted).parts[0] not in {"Mods", "dxgi.dll", "UE4SS.dll", "UE4SS-settings.ini", "MemberVariableLayout.ini", "VTableLayout.ini"} for item in files):
            raise ValueError("The PD3 UE4SS archive contains an unexpected file layout")
        missing = [relative for relative in PD3_UE4SS_REQUIRED if not (extracted / PurePosixPath(relative)).is_file()]
        if missing:
            raise ValueError("The PD3 UE4SS archive is incomplete: missing " + ", ".join(missing))

        changed: list[tuple[Path, Path]] = []
        for source in files:
            relative = source.relative_to(extracted)
            target = (binary_dir / relative).resolve()
            if binary_dir not in target.parents:
                raise ValueError("The PD3 UE4SS archive contains an unsafe output path")
            try:
                same = target.is_file() and source.read_bytes() == target.read_bytes()
            except OSError:
                same = False
            if not same:
                changed.append((source, target))

        backup = backup_root / f"ue4ss-{uuid.uuid4().hex[:12]}"
        originals: dict[Path, Path | None] = {}
        for _source, target in changed:
            if target.exists():
                saved = backup / target.relative_to(binary_dir)
                saved.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(target, saved)
                originals[target] = saved
            else:
                originals[target] = None
        try:
            for index, (source, target) in enumerate(changed, start=1):
                if progress:
                    progress("installing", index, len(changed))
                target.parent.mkdir(parents=True, exist_ok=True)
                staged = target.with_name(f".{target.name}.pd3mm-{uuid.uuid4().hex}.tmp")
                try:
                    shutil.copy2(source, staged)
                    os.replace(staged, target)
                finally:
                    staged.unlink(missing_ok=True)
        except Exception:
            for target, saved in originals.items():
                if saved and saved.is_file():
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(saved, target)
                else:
                    target.unlink(missing_ok=True)
            raise

        if progress:
            progress("finalizing", 1, 1)
        return {
            "installed": True,
            "version": str(detail.get("version") or download.get("version") or "latest"),
            "files": len(changed),
            "backup": str(backup) if any(originals.values()) else "",
        }


def _catalogue_image(filename: str, *, thumbnail: bool) -> tuple[bytes, str]:
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,180}\.(?:webp|png|jpe?g)", filename, re.IGNORECASE):
        raise ValueError("Invalid thumbnail")
    url = f"{STORAGE_ROOT}/mods/images/{'thumbnail_' if thumbnail else ''}{filename}"
    parsed = urllib.parse.urlparse(url)
    if parsed.hostname != "storage.modworkshop.net":
        raise ValueError("Invalid thumbnail source")
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=20) as response:
        maximum = 8 * 1024 * 1024 if thumbnail else 16 * 1024 * 1024
        body = response.read(maximum + 1)
        if len(body) > maximum:
            raise ValueError("Catalogue image is too large")
        return body, response.headers.get_content_type()


def catalogue_thumbnail(filename: str) -> tuple[bytes, str]:
    return _catalogue_image(filename, thumbnail=True)


def catalogue_full_image(filename: str) -> tuple[bytes, str]:
    return _catalogue_image(filename, thumbnail=False)
