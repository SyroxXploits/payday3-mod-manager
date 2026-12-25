from __future__ import annotations

import json
import os
import tempfile
import types
import unittest
import zipfile
from pathlib import Path
from unittest.mock import MagicMock, patch

import mod_core
import modern_manager
from mod_core import Mod, apply_profile, import_package_archive, package_has_recorded_deployment, sha256_file
from mod_sources import PD3_UE4SS_REQUIRED, _catalogue_scope, _download_filename, _download_trusted, _modworkshop_download, install_pd3_ue4ss, list_modworkshop_files
from modern_manager import Service
from modern_manager import Handler
from secure_store import load_secret


def package(root: Path, mod_id: str, *, dependencies: list[str] | None = None, error: str = "") -> Mod:
    folder = root / mod_id
    payload = folder / "payload"
    payload.mkdir(parents=True)
    (payload / f"{mod_id}.pak").write_bytes(mod_id.encode("utf-8"))
    return Mod(
        mod_id,
        mod_id.replace("-", " ").title(),
        "1.0",
        "safe",
        "client_side",
        "Tester",
        "Test package",
        "",
        None,
        dependencies or [],
        "pak",
        mod_id,
        folder,
        payload,
        mod_id,
        error,
    )


def service_with(mods: dict[str, Mod], selected: list[str] | None = None) -> Service:
    service = object.__new__(Service)
    service.mods = mods
    service.state = {"active_profile": "Default", "profiles": {"Default": selected or []}}
    service.save = lambda: None  # type: ignore[method-assign]
    return service


class ProfileLifecycleTests(unittest.TestCase):
    def test_launch_warning_preference_persists_across_service_restart(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            state_file = Path(temporary) / "state.json"
            service = object.__new__(Service)
            service.state = {"profiles": {"Default": []}, "active_profile": "Default", "player_tokens": {}, "hide_launch_warning": True}
            with patch.object(modern_manager, "STATE_FILE", state_file):
                service.save()
                restarted = object.__new__(Service)
                loaded = restarted.load_state()
            self.assertTrue(loaded["hide_launch_warning"])

    def test_named_profiles_can_be_created_duplicated_switched_and_deleted(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            base = package(root, "base")
            service = service_with({base.id: base}, [base.id])

            service.create_profile("Multiplayer", copy_current=True)
            self.assertEqual(service.active_profile, "Multiplayer")
            self.assertEqual(service.selected_ids(), ["base"])
            service.create_profile("Offline", copy_current=False)
            self.assertEqual(service.selected_ids(), [])
            service.switch_profile("Default")
            self.assertEqual(service.selected_ids(), ["base"])
            service.delete_profile("Offline")
            self.assertNotIn("Offline", service.state["profiles"])
            with self.assertRaisesRegex(ValueError, "already exists"):
                service.create_profile("multiplayer")

    def test_enabling_adds_transitive_dependencies_and_disabling_cascades(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            base = package(root, "base")
            addon = package(root, "addon", dependencies=["base"])
            feature = package(root, "feature", dependencies=["addon"])
            service = service_with({item.id: item for item in (base, addon, feature)})

            message = service.toggle("feature", True)
            self.assertEqual(service.selected_ids(), ["addon", "base", "feature"])
            self.assertIn("2 required dependencies", message)

            message = service.toggle("base", False)
            self.assertEqual(service.selected_ids(), [])
            self.assertIn("2 dependent packages", message)

    def test_missing_dependency_does_not_change_profile(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            addon = package(root, "addon", dependencies=["missing"])
            service = service_with({addon.id: addon})

            with self.assertRaisesRegex(ValueError, "not installed"):
                service.toggle("addon", True)
            self.assertEqual(service.selected_ids(), [])

    def test_enable_all_skips_invalid_dependency_chains(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            base = package(root, "base")
            broken = package(root, "broken", dependencies=["missing"])
            child = package(root, "child", dependencies=["broken"])
            service = service_with({item.id: item for item in (base, broken, child)})

            message = service.set_all(True)
            self.assertEqual(service.selected_ids(), ["base"])
            self.assertIn("skipped 2 packages", message)

    def test_library_only_package_can_be_uninstalled_without_game_path(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            library = root / "library"
            mod = package(library, "unused")
            service = service_with({mod.id: mod}, [mod.id])
            service.state["library_folder"] = str(library)
            service.state["game_folder"] = ""
            service.catalog_cache = {}
            service.scan = lambda: service.mods.clear()  # type: ignore[method-assign]

            with patch.object(mod_core, "DEPLOYMENTS_FILE", root / "deployments.json"):
                message = service.uninstall(mod.id)
            self.assertFalse(mod.path.exists())
            self.assertEqual(service.selected_ids(), [])
            self.assertIn("no recorded deployment", message)


class DeploymentSafetyTests(unittest.TestCase):
    def test_apply_then_disable_removes_only_managed_file(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            game = root / "PAYDAY3"
            (game / "Content").mkdir(parents=True)
            (game / "Binaries" / "Win64").mkdir(parents=True)
            mod = package(root / "library", "hud")
            deployments = root / "deployments.json"
            with patch.object(mod_core, "DEPLOYMENTS_FILE", deployments), patch.object(mod_core, "game_is_running", return_value=False):
                apply_profile({mod.id: mod}, [mod.id], game)
                deployed = game / "Content" / "Paks" / "~mods" / "hud.pak"
                self.assertTrue(deployed.is_file())
                unmanaged = deployed.parent / "manual.pak"
                unmanaged.write_bytes(b"manual")

                apply_profile({mod.id: mod}, [], game)
                self.assertFalse(deployed.exists())
                self.assertEqual(unmanaged.read_bytes(), b"manual")

    def test_apply_refuses_to_overwrite_unmanaged_file(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            game = root / "PAYDAY3"
            target = game / "Content" / "Paks" / "~mods" / "hud.pak"
            target.parent.mkdir(parents=True)
            (game / "Binaries" / "Win64").mkdir(parents=True)
            target.write_bytes(b"unmanaged")
            mod = package(root / "library", "hud")
            with patch.object(mod_core, "DEPLOYMENTS_FILE", root / "deployments.json"), patch.object(mod_core, "game_is_running", return_value=False):
                with self.assertRaisesRegex(ValueError, "Refusing to overwrite"):
                    apply_profile({mod.id: mod}, [mod.id], game)
            self.assertEqual(target.read_bytes(), b"unmanaged")

    def test_recorded_payload_prevents_pathless_uninstall(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            mod = package(root / "library", "hud")
            payload_hash = sha256_file(next(mod.payload.iterdir()))
            deployments = root / "deployments.json"
            deployments.write_text(json.dumps({"games": {"missing-game": {"files": {"somewhere/hud.pak": payload_hash}, "ue4ss_names": []}}}), encoding="utf-8")
            with patch.object(mod_core, "DEPLOYMENTS_FILE", deployments):
                self.assertTrue(package_has_recorded_deployment(mod))


class ImportAndCatalogueTrustTests(unittest.TestCase):
    def test_catalogue_recognizes_an_installed_package_by_source_metadata(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            legacy = package(root, "legacy-phone")
            (legacy.path / "mod.json").write_text(json.dumps({"id": legacy.id, "source": {"provider": "modworkshop", "id": "53964"}}), encoding="utf-8")
            service = service_with({legacy.id: legacy}, [legacy.id])
            service.catalog_cache = {}
            service.nexus_key = ""
            listing = {"mods": [{"source": "modworkshop", "source_id": "53964", "package_id": "mws-53964", "name": "Phone", "thumbnail": ""}], "page": 1, "pages": 1, "total": 1}
            with patch.object(modern_manager, "list_modworkshop", return_value=listing):
                result = service.catalogue("modworkshop", "phone", "bumped_at", 1)
            self.assertTrue(result["mods"][0]["installed"])
            self.assertTrue(result["mods"][0]["enabled"])
            self.assertEqual(result["mods"][0]["package_id"], "legacy-phone")

    def test_pd3_ue4ss_installer_uses_the_approved_package_and_backs_up_conflicts(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            binary = root / "PAYDAY3" / "Binaries" / "Win64"
            binary.mkdir(parents=True)
            (binary / "dxgi.dll").write_bytes(b"old-proxy")

            def download(_url, destination, **_kwargs) -> None:
                with zipfile.ZipFile(destination, "w") as output:
                    for relative in PD3_UE4SS_REQUIRED:
                        output.writestr(relative, f"new:{relative}".encode())

            with patch("mod_sources._request_json", return_value={"game_id": 853, "approved": True, "suspended": False, "version": "0.4.0"}), patch("mod_sources._modworkshop_download", return_value={"download_url": "https://storage.modworkshop.net/mods/files/ue4ss.zip", "file": "ue4ss.zip", "type": "zip"}), patch("mod_sources._download", side_effect=download):
                result = install_pd3_ue4ss(binary, root / "backups")

            self.assertEqual(result["version"], "0.4.0")
            self.assertTrue(all((binary / Path(relative)).is_file() for relative in PD3_UE4SS_REQUIRED))
            self.assertEqual((Path(result["backup"]) / "dxgi.dll").read_bytes(), b"old-proxy")

    def test_pd3_ue4ss_installer_returns_without_network_when_already_installed(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            binary = Path(temporary) / "Win64"
            for relative in PD3_UE4SS_REQUIRED:
                path = binary / Path(relative)
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"installed")
            with patch("mod_sources._request_json") as request:
                result = install_pd3_ue4ss(binary, Path(temporary) / "backups")
            request.assert_not_called()
            self.assertEqual(result["files"], 0)

    def test_trusted_download_reports_byte_progress(self) -> None:
        class Response:
            headers = {"Content-Length": "6"}

            def __init__(self) -> None:
                self.remaining = b"modpak"

            def __enter__(self):
                return self

            def __exit__(self, *_args) -> None:
                return None

            def read(self, _size: int) -> bytes:
                chunk, self.remaining = self.remaining, b""
                return chunk

        with tempfile.TemporaryDirectory() as temporary:
            destination = Path(temporary) / "package.pak"
            updates: list[tuple[str, int, int]] = []
            with patch("mod_sources.urllib.request.urlopen", return_value=Response()):
                _download_trusted(
                    "https://storage.modworkshop.net/mods/files/package.pak",
                    destination,
                    ("storage.modworkshop.net",),
                    progress=lambda stage, current, total: updates.append((stage, current, total)),
                )
            self.assertEqual(destination.read_bytes(), b"modpak")
            self.assertEqual(updates[0], ("downloading", 0, 6))
            self.assertEqual(updates[-1], ("downloading", 6, 6))

    @unittest.skipUnless(os.name == "nt", "Windows DPAPI test")
    def test_nexus_key_is_encrypted_saved_loaded_and_forgotten(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            key_path = Path(temporary) / "nexus-key.dat"
            service = object.__new__(Service)
            service.nexus_key = ""
            service.nexus_user = {}
            service.catalog_cache = {}
            service.catalog_detail_cache = {}
            with patch.object(modern_manager, "NEXUS_KEY_FILE", key_path), patch.object(modern_manager, "validate_nexus_key", return_value={"name": "Tester", "is_premium": False, "is_supporter": False}):
                service.connect_nexus("personal+key==--", remember=True)
                self.assertNotEqual(key_path.read_bytes(), b"personal+key==--")
                self.assertEqual(load_secret(key_path), "personal+key==--")
                service.disconnect_nexus()
                self.assertFalse(key_path.exists())

    def test_modworkshop_uses_stored_filename_for_direct_pak_downloads(self) -> None:
        self.assertEqual(_download_filename({"name": "Pretty display name", "file": "stored-file.pak", "type": "pak"}), "stored-file.pak")
        self.assertEqual(_download_filename({"name": "No extension", "type": "pak"}), "No extension.pak")

    def test_modworkshop_falls_back_to_latest_when_primary_is_missing(self) -> None:
        latest = {"id": 90765, "file": "stored.pak", "type": "pak", "download_url": "https://storage.modworkshop.net/mods/files/stored.pak"}
        with patch("mod_sources._request_json", side_effect=[None, latest]) as request:
            self.assertEqual(_modworkshop_download("54557"), latest)
        self.assertEqual(request.call_args_list[0].args[0], "/mods/54557/files/primary")
        self.assertEqual(request.call_args_list[1].args[0], "/mods/54557/files/latest")

    def test_modworkshop_empty_listing_explains_manual_download(self) -> None:
        with patch("mod_sources._request_json", side_effect=[None, None]):
            with self.assertRaisesRegex(ValueError, "Manual Download"):
                _modworkshop_download("47677")

    def test_modworkshop_file_picker_normalizes_installable_downloads(self) -> None:
        payload = {
            "data": [{
                "id": 89102,
                "name": "Erotic Barber Voicelines",
                "desc": "Optional voice pack",
                "file": "voice-pack.pak",
                "type": "pak",
                "size": 22_000_000,
                "downloads": 71,
                "created_at": "2025-10-02T00:00:00Z",
                "download_url": "https://storage.modworkshop.net/mods/files/voice-pack.pak",
                "label": "main",
            }]}
        with patch("mod_sources._request_json", return_value=payload) as request:
            files = list_modworkshop_files("53946")

        request.assert_called_once_with("/mods/53946/files", {"per_page": 100}, not_found={"data": []})
        self.assertEqual(files, [{
            "id": "89102",
            "name": "Erotic Barber Voicelines",
            "description": "Optional voice pack",
            "filename": "voice-pack.pak",
            "type": "PAK",
            "size": 22_000_000,
            "version": "",
            "created_at": "2025-10-02T00:00:00Z",
            "downloads": 71,
            "primary": True,
        }])

    def test_reviewed_zip_imports_without_enabling_or_deploying(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            library = root / "library"
            library.mkdir()
            archive = root / "reviewed.zip"
            manifest = {"id": "reviewed", "name": "Reviewed", "version": "1", "multiplayer": "unknown", "online_scope": "offline_only"}
            with zipfile.ZipFile(archive, "w") as output:
                output.writestr("reviewed/mod.json", json.dumps(manifest))
                output.writestr("reviewed/payload/reviewed.pak", b"pak")

            imported = import_package_archive(archive, library)
            self.assertEqual(imported.id, "reviewed")
            self.assertTrue((library / "reviewed" / "payload" / "reviewed.pak").is_file())

    def test_zip_path_traversal_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            library = root / "library"
            library.mkdir()
            archive = root / "unsafe.zip"
            with zipfile.ZipFile(archive, "w") as output:
                output.writestr("package/mod.json", "{}")
                output.writestr("../escape.txt", "no")
            with self.assertRaisesRegex(ValueError, "unsafe path"):
                import_package_archive(archive, library)
            self.assertFalse((root / "escape.txt").exists())

    def test_zip_backslash_and_drive_paths_are_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            library = root / "library"
            library.mkdir()
            for index, member in enumerate((r"..\escape.txt", r"C:\Windows\escape.txt")):
                archive = root / f"unsafe-{index}.zip"
                with zipfile.ZipFile(archive, "w") as output:
                    output.writestr("package/mod.json", "{}")
                    output.writestr(member, "no")
                    output.writestr("package/payload/reviewed.pak", b"pak")
                with self.assertRaisesRegex(ValueError, "unsafe path"):
                    import_package_archive(archive, library)
            self.assertFalse((root / "escape.txt").exists())

    def test_multiplayer_badge_requires_explicit_client_side_tag(self) -> None:
        self.assertEqual(_catalogue_scope(["PAK Mod", "Client-side"]), "multiplayer")
        self.assertEqual(_catalogue_scope(["PAK Mod", "Quality of Life"]), "offline")


class GameControlTests(unittest.TestCase):
    def test_ue4ss_status_detects_complete_and_partial_installations(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            game = Path(temporary) / "PAYDAY3"
            (game / "Content").mkdir(parents=True)
            binary = game / "Binaries" / "Win64"
            binary.mkdir(parents=True)
            service = object.__new__(Service)
            service.state = {"game_folder": str(game)}
            self.assertFalse(service.ue4ss_status()["installed"])
            for relative in PD3_UE4SS_REQUIRED:
                path = binary / Path(relative)
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"ready")
            self.assertTrue(service.ue4ss_status()["installed"])

    def test_mod_health_blocks_missing_enabled_dependency(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            addon = package(root, "addon", dependencies=["base"])
            service = service_with({addon.id: addon}, [addon.id])
            with patch.object(Service, "previous_signature_crash", return_value=""):
                health = service.mod_health()
            self.assertFalse(health["ready"])
            self.assertIn("Required dependency is not enabled", health["issues"][0]["message"])

    def test_mod_health_blocks_conflicting_deployment_targets(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            first = package(root, "first")
            second = package(root, "second")
            for mod, content in ((first, b"one"), (second, b"two")):
                next(mod.payload.glob("*.pak")).unlink()
                (mod.payload / "shared.pak").write_bytes(content)
            service = service_with({first.id: first, second.id: second}, [first.id, second.id])
            with patch.object(Service, "previous_signature_crash", return_value=""), patch.object(Service, "validate_pak", return_value=""):
                health = service.mod_health()
            self.assertFalse(health["ready"])
            self.assertTrue(any("both deploy different versions of shared.pak" in issue["message"] for issue in health["issues"]))

    def test_play_applies_profile_then_launches_the_steam_game(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            game = root / "PAYDAY3"
            (game / "Content").mkdir(parents=True)
            (game / "Binaries").mkdir()
            steam = root / "steam.exe"
            steam.write_bytes(b"")
            service = object.__new__(Service)
            service.state = {"game_folder": str(game)}
            service.game_starting_until = 0.0
            service.apply = MagicMock(return_value="Applied Default profile.")  # type: ignore[method-assign]
            with patch.object(Service, "game_status", return_value="stopped"), patch.object(Service, "steam_executable", return_value=steam), patch.object(Service, "ue4ss_status", return_value={"installed": True}), patch.object(Service, "mod_health", return_value={"ready": True, "errors": 0, "issues": []}), patch("modern_manager.subprocess.Popen") as launch:
                message = service.launch_game()
            service.apply.assert_called_once_with(False)
            self.assertEqual(launch.call_args.args[0], [str(steam), "-applaunch", "1272080", "-fileopenlog"])
            self.assertIn("Launching PAYDAY 3", message)
            self.assertGreater(service.game_starting_until, 0)

    def test_clean_launch_removes_managed_mods_and_omits_mod_flag(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            game = root / "PAYDAY3"
            (game / "Content").mkdir(parents=True)
            (game / "Binaries").mkdir()
            steam = root / "steam.exe"
            steam.write_bytes(b"")
            service = object.__new__(Service)
            service.state = {"game_folder": str(game)}
            service.game_starting_until = 0.0
            service.apply = MagicMock(return_value="Removed managed mods.")  # type: ignore[method-assign]
            with patch.object(Service, "game_status", return_value="stopped"), patch.object(Service, "steam_executable", return_value=steam), patch("modern_manager.subprocess.Popen") as launch:
                message = service.launch_game(False)
            service.apply.assert_called_once_with(True)
            self.assertEqual(launch.call_args.args[0], [str(steam), "-applaunch", "1272080"])
            self.assertIn("without managed mods", message)

    def test_stop_terminates_the_payday_process_tree(self) -> None:
        service = object.__new__(Service)
        service.game_starting_until = 0.0
        completed = MagicMock(returncode=0)
        with patch.object(Service, "game_processes", return_value=[4321]), patch("modern_manager.subprocess.run", return_value=completed) as run:
            self.assertEqual(service.stop_game(), "Stopped PAYDAY 3.")
        self.assertEqual(run.call_args.args[0], ["taskkill", "/PID", "4321", "/T"])

    def test_invalid_pak_is_detected_before_launch(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            bad_pak = Path(temporary) / "broken.pak"
            bad_pak.write_bytes(b"not an unreal pak")
            self.assertEqual(Service.validate_pak(bad_pak), "PAK file is incomplete")

    def test_game_process_lookup_survives_missing_windows_tools(self) -> None:
        service = object.__new__(Service)
        service.game_starting_until = 0.0
        with patch("modern_manager.subprocess.run", side_effect=FileNotFoundError("tasklist")):
            self.assertEqual(Service.game_processes(), [])
            self.assertEqual(service.game_status(), "stopped")


class LocalServerSecurityTests(unittest.TestCase):
    @staticmethod
    def request(origin: str = "", fetch_site: str = "") -> types.SimpleNamespace:
        headers = {"Origin": origin, "Sec-Fetch-Site": fetch_site}
        return types.SimpleNamespace(headers=headers, server=types.SimpleNamespace(server_port=43123))

    def test_same_origin_browser_write_is_allowed(self) -> None:
        request = self.request("http://127.0.0.1:43123", "same-origin")
        self.assertTrue(Handler.browser_request_is_local(request))

    def test_cross_site_browser_write_is_rejected(self) -> None:
        request = self.request("https://example.invalid", "cross-site")
        self.assertFalse(Handler.browser_request_is_local(request))

    def test_wrong_loopback_port_is_rejected(self) -> None:
        request = self.request("http://127.0.0.1:9999", "same-site")
        self.assertFalse(Handler.browser_request_is_local(request))

    def test_native_client_without_browser_headers_is_allowed(self) -> None:
        self.assertTrue(Handler.browser_request_is_local(self.request()))

    def test_negative_content_length_is_rejected(self) -> None:
        handler = object.__new__(Handler)
        handler.headers = {"Content-Length": "-1"}
        handler.rfile = types.SimpleNamespace(read=lambda _length: b"{}")
        with self.assertRaisesRegex(ValueError, "Invalid Content-Length"):
            handler.read_json()


if __name__ == "__main__":
    unittest.main()
