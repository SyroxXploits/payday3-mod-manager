"""Private, manifest-only relay for PD3 Mod Manager sessions.

It never accepts mod archives, never connects to PAYDAY 3, and keeps sessions
in memory. Deploy it behind HTTPS and an access-control layer for internet use.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import secrets
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import urlparse

SESSIONS: dict[str, dict[str, Any]] = {}
LOCK = threading.Lock()
TTL_SECONDS = 12 * 60 * 60


def canonical_fingerprint(mods: list[dict[str, Any]]) -> str:
    payload = json.dumps(mods, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def clean_manifest(value: Any) -> dict[str, Any] | None:
    if not isinstance(value, dict) or not isinstance(value.get("mods"), list) or len(value["mods"]) > 250:
        return None
    mods: list[dict[str, str]] = []
    seen: set[str] = set()
    for item in value["mods"]:
        if not isinstance(item, dict):
            return None
        mod_id, name, version, digest = (item.get("id"), item.get("name"), item.get("version"), item.get("sha256"))
        if not all(isinstance(part, str) and part for part in (mod_id, name, version, digest)) or len(mod_id) > 80 or len(name) > 120 or len(version) > 80 or not re.fullmatch(r"[0-9a-fA-F]{64}", digest):
            return None
        if mod_id in seen:
            return None
        seen.add(mod_id)
        mods.append({"id": mod_id, "name": name, "version": version, "sha256": digest.lower()})
    mods.sort(key=lambda item: item["id"])
    return {"format": 1, "mods": mods, "fingerprint": canonical_fingerprint(mods)}


def cleanup_sessions() -> None:
    now = time.time()
    with LOCK:
        for code in [key for key, value in SESSIONS.items() if value["expires_at"] <= now]:
            del SESSIONS[code]


class RelayHandler(BaseHTTPRequestHandler):
    server_version = "PD3ModRelay/2.0"

    def log_message(self, fmt: str, *args: Any) -> None:
        # Do not write query values (which might contain a user-supplied secret)
        # to a relay access log.
        message = re.sub(r"\?[^\s\"]*", "?[redacted]", fmt % args)
        print(f"[{self.log_date_time_string()}] {self.address_string()} {message}")

    def _json(self, status: int, payload: dict[str, Any]) -> None:
        body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self) -> dict[str, Any] | None:
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 128_000:
                raise ValueError("request body must be between 1 and 128000 bytes")
            value = json.loads(self.rfile.read(length).decode("utf-8"))
            if not isinstance(value, dict):
                raise ValueError("request body must be a JSON object")
            return value
        except (ValueError, UnicodeDecodeError, json.JSONDecodeError) as error:
            self._json(HTTPStatus.BAD_REQUEST, {"error": str(error)})
            return None

    def do_GET(self) -> None:
        cleanup_sessions()
        parsed = urlparse(self.path)
        parts = [part for part in parsed.path.split("/") if part]
        if parsed.path == "/health":
            self._json(HTTPStatus.OK, {"ok": True, "service": "pd3-mod-relay", "version": 2})
            return
        if len(parts) < 3 or parts[:2] != ["v1", "sessions"]:
            self._json(HTTPStatus.NOT_FOUND, {"error": "not found"})
            return
        code = parts[2].upper()
        with LOCK:
            session = SESSIONS.get(code)
            if not session:
                result = None
            elif len(parts) == 3:
                result = {"code": code, "manifest": session["manifest"], "expires_at": session["expires_at"], "participant_count": len(session["participants"])}
            elif len(parts) == 4 and parts[3] == "roster":
                token = self.headers.get("X-Host-Token", "")
                if not secrets.compare_digest(token, session["host_token"]):
                    self._json(HTTPStatus.FORBIDDEN, {"error": "host token required"})
                    return
                result = {"code": code, "expires_at": session["expires_at"], "participants": [{"name": player["name"], "status": player["status"], "last_seen": player["last_seen"]} for player in session["participants"].values()]}
            else:
                self._json(HTTPStatus.NOT_FOUND, {"error": "not found"})
                return
        if result is None:
            self._json(HTTPStatus.NOT_FOUND, {"error": "session not found or expired"})
            return
        self._json(HTTPStatus.OK, result)

    def do_POST(self) -> None:
        cleanup_sessions()
        parsed = urlparse(self.path)
        parts = [part for part in parsed.path.split("/") if part]
        request = self._read_json()
        if request is None:
            return
        if parts == ["v1", "sessions"]:
            manifest = clean_manifest(request.get("manifest"))
            if manifest is None:
                self._json(HTTPStatus.BAD_REQUEST, {"error": "invalid manifest"})
                return
            with LOCK:
                code = ""
                while not code or code in SESSIONS:
                    code = secrets.token_urlsafe(7).replace("-", "A").replace("_", "B").upper()[:10]
                now = int(time.time())
                host_token = secrets.token_urlsafe(24)
                SESSIONS[code] = {"manifest": manifest, "host_token": host_token, "participants": {}, "created_at": now, "expires_at": now + TTL_SECONDS}
            self._json(HTTPStatus.CREATED, {"code": code, "host_token": host_token, "expires_at": now + TTL_SECONDS})
            return
        if len(parts) == 4 and parts[:2] == ["v1", "sessions"] and parts[3] == "participants":
            code = parts[2].upper()
            name = request.get("name")
            fingerprint = request.get("fingerprint")
            player_token = request.get("player_token", "")
            if not isinstance(name, str) or not 1 <= len(name.strip()) <= 48 or not isinstance(fingerprint, str) or len(fingerprint) != 64 or not isinstance(player_token, str):
                self._json(HTTPStatus.BAD_REQUEST, {"error": "name and fingerprint are required"})
                return
            with LOCK:
                session = SESSIONS.get(code)
                if not session:
                    self._json(HTTPStatus.NOT_FOUND, {"error": "session not found or expired"})
                    return
                if not player_token or player_token not in session["participants"]:
                    player_token = secrets.token_urlsafe(18)
                session["participants"][player_token] = {"name": name.strip(), "status": "MATCH" if secrets.compare_digest(fingerprint.lower(), session["manifest"]["fingerprint"]) else "MISMATCH", "last_seen": int(time.time())}
                response = {
                    "player_token": player_token,
                    "status": session["participants"][player_token]["status"],
                    "manifest_fingerprint": session["manifest"]["fingerprint"],
                    "participant_count": len(session["participants"]),
                    "expires_at": session["expires_at"],
                }
            self._json(HTTPStatus.OK, response)
            return
        self._json(HTTPStatus.NOT_FOUND, {"error": "not found"})

    def do_DELETE(self) -> None:
        cleanup_sessions()
        parsed = urlparse(self.path)
        parts = [part for part in parsed.path.split("/") if part]
        if len(parts) not in {3, 4} or parts[:2] != ["v1", "sessions"]:
            self._json(HTTPStatus.NOT_FOUND, {"error": "not found"})
            return
        code = parts[2].upper()
        with LOCK:
            session = SESSIONS.get(code)
            if not session:
                self._json(HTTPStatus.NOT_FOUND, {"error": "session not found or expired"})
                return
            if len(parts) == 3:
                token = self.headers.get("X-Host-Token", "")
                if not secrets.compare_digest(token, session["host_token"]):
                    self._json(HTTPStatus.FORBIDDEN, {"error": "host token required"})
                    return
                del SESSIONS[code]
                result = {"closed": True}
            elif parts[3] == "participants":
                token = self.headers.get("X-Player-Token", "")
                if not token or token not in session["participants"]:
                    self._json(HTTPStatus.FORBIDDEN, {"error": "player token required"})
                    return
                del session["participants"][token]
                result = {"left": True, "participant_count": len(session["participants"])}
            else:
                self._json(HTTPStatus.NOT_FOUND, {"error": "not found"})
                return
        self._json(HTTPStatus.OK, result)


def main() -> None:
    parser = argparse.ArgumentParser(description="Run a private PD3 mod manifest relay")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8787)
    args = parser.parse_args()
    server = ThreadingHTTPServer((args.host, args.port), RelayHandler)
    print(f"PD3 Mod Relay listening on http://{args.host}:{args.port}")
    print("Manifest-only relay: use HTTPS plus access controls for public hosting.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping relay.")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
