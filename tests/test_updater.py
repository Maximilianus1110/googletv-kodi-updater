# -*- coding: utf-8 -*-
"""Unit and integration tests for script.googletv.updater."""

import io
import json
import os
import sys
import tempfile
import time
import unittest
from unittest import mock
import urllib.error
import zipfile
import xml.etree.ElementTree as ET

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

import default as default_entry
import service as service_entry
from resources.lib import backup_manager, github_api, installer, state, ui


def _build_sample_repo_zip(zip_path, prefix="googletv-kodi-setup-main/kodi/"):
    """Create a realistic sample GitHub branch ZIP archive matching googletv-kodi-setup."""
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            prefix + "addons/plugin.video.themoviedb.helper/addon.xml",
            "<addon id='plugin.video.themoviedb.helper' version='6.21.2'/>",
        )
        zf.writestr(
            prefix + "addons/skin.arctic.fuse.2/shortcuts/skinvariables-shortcut-powermainmenu.json",
            json.dumps([{"label": "Setup Updater", "path": "RunScript(script.googletv.updater)"}]),
        )
        zf.writestr(
            prefix + "addons/skin.arctic.fuse.2/1080i/Includes.xml",
            "<includes><include name='Test'/></includes>",
        )
        # Should be excluded by installer
        zf.writestr(
            prefix + "addons/skin.arctic.fuse.2/1080i/script-skinvariables-generator-includes--kodiprofile-8c34d.xml",
            "<includes/>",
        )
        zf.writestr(
            prefix + "addons/plugin.video.themoviedb.helper/__pycache__/player.cpython-312.pyc",
            b"compiled",
        )
        zf.writestr(
            prefix + "userdata/keymaps/player_controls.xml",
            "<keymap><global><keyboard><key id='1'>Notification(Keymap,Updated)</key></keyboard></global></keymap>",
        )
        zf.writestr(
            prefix + "userdata/advancedsettings.xml",
            "<advancedsettings><smartredraw>false</smartredraw></advancedsettings>",
        )
        zf.writestr(
            prefix + "userdata/addon_data/plugin.video.themoviedb.helper/settings.xml",
            '<settings>\n    <setting id="trakt_token" default="true" />\n    <setting id="players_url">https://example.com</setting>\n</settings>',
        )
        zf.writestr(
            prefix + "userdata/addon_data/script.skinvariables/nodes/skin.arctic.fuse.2/skinvariables-shortcut-powermainmenu.json",
            json.dumps([{"label": "Setup Updater", "path": "RunScript(script.googletv.updater)"}]),
        )


class TestGitHubAPI(unittest.TestCase):
    @mock.patch("resources.lib.github_api._request_json")
    def test_fetch_branches_sorts_dev_and_main_first(self, mock_req):
        mock_req.return_value = [
            {"name": "feature-test", "commit": {"sha": "11111112222222"}, "protected": False},
            {"name": "main", "commit": {"sha": "abcdef1234567890"}, "protected": True},
            {"name": "dev", "commit": {"sha": "22222223333333"}, "protected": False},
            {"name": "beta", "commit": {"sha": "99999998888888"}, "protected": False},
        ]
        branches = github_api.fetch_branches("Maximilianus1110", "googletv-kodi-setup")
        self.assertEqual([b["name"] for b in branches], ["dev", "main", "beta", "feature-test"])
        self.assertEqual(branches[1]["short_sha"], "abcdef1")
        self.assertTrue(branches[1]["protected"])

    @mock.patch("resources.lib.github_api._request_json")
    def test_fetch_branch_details_parses_commit(self, mock_req):
        mock_req.return_value = {
            "name": "dev-branch",
            "commit": {
                "sha": "1234567890abcdef1234567890abcdef12345678",
                "commit": {
                    "message": "Feat: Neues OSD-Layout\n\nDetails im Text",
                    "author": {"name": "Max", "date": "2026-11-27T10:15:00Z"},
                },
            },
        }
        details = github_api.fetch_branch_details("Maximilianus1110", "googletv-kodi-setup", "dev-branch")
        self.assertEqual(details["name"], "dev-branch")
        self.assertEqual(details["short_sha"], "1234567")
        self.assertEqual(details["message"], "Feat: Neues OSD-Layout")
        self.assertEqual(details["author"], "Max")
        self.assertEqual(details["date"], "2026-11-27 10:15")

    def test_fallback_to_git_refs_and_atom_on_rate_limit(self):
        fake_refs = (
            "001e# service=git-upload-pack\n"
            "00000159cae82a105bedcaea920eb6b9c436d7d6d48f4037 HEAD\x00multi_ack\n"
            "00654302096ed664afd307cab646d77fc377aac94e87 refs/heads/feature/osd-test\n"
            "003dcae82a105bedcaea920eb6b9c436d7d6d48f4037 refs/heads/main\n"
            "0000"
        ).encode("utf-8")
        fake_atom = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<feed xmlns="http://www.w3.org/2005/Atom">'
            "<entry>"
            "<id>tag:github.com,2008:Grit::Commit/4302096ed664afd307cab646d77fc377aac94e87</id>"
            "<title>Truncated title</title>"
            "<updated>2026-11-27T10:54:26Z</updated>"
            "<author><name>Maximilianus1110</name></author>"
            "<content type=\"html\">&lt;pre&gt;Full commit message from Atom feed&lt;/pre&gt;</content>"
            "</entry>"
            "</feed>"
        ).encode("utf-8")

        class FakeHTTPResp:
            def __init__(self, payload):
                self._payload = payload

            def read(self):
                return self._payload

            def __enter__(self):
                return self

            def __exit__(self, *args):
                pass

        with mock.patch(
            "resources.lib.github_api._request_json",
            side_effect=github_api.GitHubAPIError("Rate limit"),
        ):
            with mock.patch("urllib.request.urlopen", return_value=FakeHTTPResp(fake_refs)):
                branches = github_api.fetch_branches("Maximilianus1110", "googletv-kodi-setup")
                self.assertEqual([b["name"] for b in branches], ["main", "feature/osd-test"])
                self.assertEqual(branches[1]["short_sha"], "4302096")

            with mock.patch("urllib.request.urlopen", return_value=FakeHTTPResp(fake_atom)):
                det = github_api.fetch_branch_details(
                    "Maximilianus1110", "googletv-kodi-setup", "feature/osd-test"
                )
                self.assertEqual(det["short_sha"], "4302096")
                self.assertEqual(det["message"], "Full commit message from Atom feed")
                self.assertEqual(det["author"], "Maximilianus1110")
                self.assertEqual(det["date"], "2026-11-27 10:54")

    def test_download_branch_zip_and_cancel(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            sample_zip = os.path.join(tmpdir, "sample.zip")
            _build_sample_repo_zip(sample_zip)
            with open(sample_zip, "rb") as f:
                zip_bytes = f.read()

            class FakeResp:
                def __init__(self, data):
                    self._bio = io.BytesIO(data)
                    self.headers = {"Content-Length": str(len(data))}

                def read(self, sz):
                    return self._bio.read(sz)

                def __enter__(self):
                    return self

                def __exit__(self, *args):
                    pass

            dest_ok = os.path.join(tmpdir, "downloaded.zip")
            progress_calls = []
            with mock.patch("urllib.request.urlopen", return_value=FakeResp(zip_bytes)):
                github_api.download_branch_zip(
                    "Maximilianus1110",
                    "googletv-kodi-setup",
                    "main",
                    dest_ok,
                    progress_cb=lambda d, t: (progress_calls.append((d, t)) or True),
                )
            self.assertTrue(zipfile.is_zipfile(dest_ok))
            self.assertGreaterEqual(len(progress_calls), 1)

            dest_cancel = os.path.join(tmpdir, "cancelled.zip")
            with mock.patch("urllib.request.urlopen", return_value=FakeResp(zip_bytes)):
                with self.assertRaises(github_api.DownloadCancelledError):
                    github_api.download_branch_zip(
                        "Maximilianus1110",
                        "googletv-kodi-setup",
                        "main",
                        dest_cancel,
                        progress_cb=lambda d, t: False,
                    )
            self.assertFalse(os.path.exists(dest_cancel))

    def test_invalid_token_falls_back_on_public_repo_and_raises_401_on_private_repo(self):
        fake_refs = (
            "001e# service=git-upload-pack\n"
            "003dcae82a105bedcaea920eb6b9c436d7d6d48f4037 refs/heads/dev\n"
            "0000"
        ).encode("utf-8")
        fake_atom = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<feed xmlns="http://www.w3.org/2005/Atom"><entry>'
            "<id>tag:github.com,2008:Grit::Commit/cae82a105bedcaea920eb6b9c436d7d6d48f4037</id>"
            "<title>Public commit</title>"
            "<updated>2026-12-01T12:00:00Z</updated>"
            "<author><name>Max</name></author>"
            '</entry></feed>'
        ).encode("utf-8")

        class FakeHTTPResp:
            def __init__(self, payload):
                self._bio = io.BytesIO(payload)
                self.headers = {"Content-Length": str(len(payload))}

            def read(self, sz=-1):
                return self._bio.read(sz)

            def __enter__(self):
                return self

            def __exit__(self, *args):
                pass

        # Case A: Public repo with expired/invalid token falls back to unauthenticated endpoints
        with mock.patch(
            "resources.lib.github_api._request_json",
            side_effect=github_api.GitHubAPIError("GitHub Authentifizierung fehlgeschlagen (HTTP 401 – Token prüfen)."),
        ):
            with mock.patch("urllib.request.urlopen", return_value=FakeHTTPResp(fake_refs)):
                branches = github_api.fetch_branches("Maximilianus1110", "googletv-kodi-setup", token="bad_tok")
                self.assertEqual([b["name"] for b in branches], ["dev"])

            with mock.patch("urllib.request.urlopen", return_value=FakeHTTPResp(fake_atom)):
                det = github_api.fetch_branch_details("Maximilianus1110", "googletv-kodi-setup", "dev", token="bad_tok")
                self.assertEqual(det["short_sha"], "cae82a1")
                self.assertEqual(det["message"], "Public commit")

        with tempfile.TemporaryDirectory() as tmpdir:
            sample_zip = os.path.join(tmpdir, "sample.zip")
            _build_sample_repo_zip(sample_zip)
            with open(sample_zip, "rb") as f:
                zip_bytes = f.read()

            seen_requests = []

            def _dl_urlopen(req, timeout=60):
                seen_requests.append((req.full_url, dict(req.header_items())))
                if "api.github.com" in req.full_url:
                    raise urllib.error.HTTPError(req.full_url, 401, "Unauthorized", {}, None)
                return FakeHTTPResp(zip_bytes)

            dest = os.path.join(tmpdir, "out.zip")
            with mock.patch("urllib.request.urlopen", side_effect=_dl_urlopen):
                github_api.download_branch_zip("Maximilianus1110", "googletv-kodi-setup", "dev", dest, token="bad_tok")
            self.assertTrue(zipfile.is_zipfile(dest))
            self.assertEqual(len(seen_requests), 2)
            self.assertIn("Authorization", seen_requests[0][1])
            self.assertNotIn("Authorization", seen_requests[1][1])

        # Case B: Private repo with invalid token re-raises original HTTP 401 GitHubAPIError
        auth_err = github_api.GitHubAPIError("GitHub Authentifizierung fehlgeschlagen (HTTP 401 – Token prüfen).")
        with mock.patch("resources.lib.github_api._request_json", side_effect=auth_err), mock.patch(
            "urllib.request.urlopen",
            side_effect=urllib.error.HTTPError("https://github.com/org/priv", 404, "Not Found", {}, None),
        ):
            with self.assertRaises(github_api.GitHubAPIError) as ctx_b:
                github_api.fetch_branches("org", "priv", token="bad_tok")
            self.assertIn("401", str(ctx_b.exception))

            with self.assertRaises(github_api.GitHubAPIError) as ctx_d:
                github_api.fetch_branch_details("org", "priv", "main", token="bad_tok")
            self.assertIn("401", str(ctx_d.exception))

        with tempfile.TemporaryDirectory() as tmpdir:
            dest_priv = os.path.join(tmpdir, "priv.zip")

            def _priv_dl_urlopen(req, timeout=60):
                if "api.github.com" in req.full_url:
                    raise urllib.error.HTTPError(req.full_url, 401, "Unauthorized", {}, None)
                raise urllib.error.HTTPError(req.full_url, 404, "Not Found", {}, None)

            with mock.patch("urllib.request.urlopen", side_effect=_priv_dl_urlopen):
                with self.assertRaises(github_api.GitHubAPIError) as ctx_z:
                    github_api.download_branch_zip("org", "priv", "main", dest_priv, token="bad_tok")
                self.assertIn("401", str(ctx_z.exception))


class TestStateAndBackup(unittest.TestCase):
    def test_state_tracking_and_branch_switch_detection(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            s0 = state.load_state(tmpdir)
            self.assertEqual(s0, {})
            self.assertTrue(state.is_update_available(s0, "main", "sha111"))

            details = {
                "name": "main",
                "sha": "sha111222333",
                "message": "Initial commit",
                "date": "2026-11-27 10:00",
                "author": "Max",
            }
            recorded = state.record_installation(tmpdir, "Maximilianus1110", "googletv-kodi-setup", details)
            self.assertEqual(recorded["installed_short_sha"], "sha1112")

            loaded = state.load_state(tmpdir)
            self.assertFalse(state.is_update_available(loaded, "main", "sha111222333"))
            self.assertTrue(state.is_update_available(loaded, "main", "sha999999999"))
            self.assertTrue(state.is_update_available(loaded, "experimental", "sha111222333"))

    def test_credential_preservation_and_backups(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            kodi_home = os.path.join(tmpdir, "kodi")
            backup_root = os.path.join(
                kodi_home, "userdata", "addon_data", "script.googletv.updater", "backups"
            )

            # Populate existing user credentials & cache
            tmdb_dir = os.path.join(kodi_home, "userdata", "addon_data", "plugin.video.themoviedb.helper")
            os.makedirs(os.path.join(tmdb_dir, "crop"), exist_ok=True)
            with open(os.path.join(tmdb_dir, "settings.xml"), "w", encoding="utf-8") as f:
                f.write('<settings><setting id="trakt_token"> SECRET_TRAKT_TOKEN_123 </setting></settings>')
            with open(os.path.join(tmdb_dir, "crop", "cached.png"), "wb") as f:
                f.write(b"ignore_me")

            trakt_sync_dir = os.path.join(kodi_home, "userdata", "addon_data", "script.module.tmdbhelper.sync.trakt")
            os.makedirs(trakt_sync_dir, exist_ok=True)
            with open(os.path.join(trakt_sync_dir, "settings.xml"), "w", encoding="utf-8") as f:
                f.write('<settings><setting id="oauth">SYNC_OK</setting></settings>')

            yt_dir = os.path.join(kodi_home, "userdata", "addon_data", "plugin.video.youtube")
            os.makedirs(yt_dir, exist_ok=True)
            with open(os.path.join(yt_dir, "access_manager.json"), "w", encoding="utf-8") as f:
                f.write('{"access_token": "YT_TV_OAUTH"}')

            xs_dir = os.path.join(kodi_home, "userdata", "addon_data", "script.module.xstreamscraper")
            os.makedirs(xs_dir, exist_ok=True)
            with open(os.path.join(xs_dir, "stream_history.json"), "w", encoding="utf-8") as f:
                f.write('{"movie_1": ["https://hoster/1"]}')

            keymaps_dir = os.path.join(kodi_home, "userdata", "keymaps")
            os.makedirs(keymaps_dir, exist_ok=True)
            with open(os.path.join(keymaps_dir, "player_controls.xml"), "w", encoding="utf-8") as f:
                f.write("<keymap>OLD_KEYMAP</keymap>")

            creds = backup_manager.extract_credentials(kodi_home)
            self.assertEqual(creds["trakt_token"], "SECRET_TRAKT_TOKEN_123")
            self.assertIn("YT_TV_OAUTH", creds["youtube_access_manager"])

            # Create 3 backups with max_backups=2 to verify pruning
            backup_manager.create_backup(kodi_home, backup_root, branch="main", sha="1111111", max_backups=2)
            backup_manager.create_backup(kodi_home, backup_root, branch="dev", sha="2222222", max_backups=2)
            b3 = backup_manager.create_backup(kodi_home, backup_root, branch="test", sha="3333333", max_backups=2)

            listed = backup_manager.list_backups(backup_root)
            self.assertEqual(len(listed), 2)

            # Verify crop cache was excluded from backup ZIP
            with zipfile.ZipFile(b3["path"], "r") as zf:
                names = zf.namelist()
                self.assertFalse(any("crop/" in n for n in names))
                self.assertIn("userdata/keymaps/player_controls.xml", names)

            # Modify keymap and then rollback from backup
            with open(os.path.join(keymaps_dir, "player_controls.xml"), "w", encoding="utf-8") as f:
                f.write("<keymap>CORRUPTED</keymap>")
            backup_manager.restore_backup(kodi_home, b3["path"])
            with open(os.path.join(keymaps_dir, "player_controls.xml"), "r", encoding="utf-8") as f:
                self.assertEqual(f.read(), "<keymap>OLD_KEYMAP</keymap>")


class TestInstaller(unittest.TestCase):
    def test_full_and_quick_install(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            zip_path = os.path.join(tmpdir, "branch.zip")
            _build_sample_repo_zip(zip_path)

            kodi_home = os.path.join(tmpdir, "kodi_home")
            backup_root = os.path.join(tmpdir, "backups")

            # Seed existing Trakt token, legacy files, and guisettings.xml
            tmdb_data = os.path.join(kodi_home, "userdata", "addon_data", "plugin.video.themoviedb.helper")
            os.makedirs(tmdb_data, exist_ok=True)
            with open(os.path.join(tmdb_data, "settings.xml"), "w", encoding="utf-8") as f:
                f.write('<settings><setting id="trakt_token">MY_PERSISTED_TOKEN</setting></settings>')

            legacy_addon = os.path.join(kodi_home, "addons", "plugin.video.adulthideout")
            os.makedirs(legacy_addon, exist_ok=True)
            with open(os.path.join(legacy_addon, "addon.xml"), "w", encoding="utf-8") as f:
                f.write("<addon/>")

            stale_skin_cache = os.path.join(
                kodi_home,
                "addons",
                "skin.arctic.fuse.2",
                "1080i",
                "script-skinvariables-generator-includes--kodiprofile-old123.xml",
            )
            os.makedirs(os.path.dirname(stale_skin_cache), exist_ok=True)
            with open(stale_skin_cache, "w", encoding="utf-8") as f:
                f.write("<includes/>")

            guisettings = os.path.join(kodi_home, "userdata", "guisettings.xml")
            os.makedirs(os.path.dirname(guisettings), exist_ok=True)
            with open(guisettings, "w", encoding="utf-8") as f:
                f.write('<settings version="2">\n    <setting id="general.addonupdates">0</setting>\n</settings>')

            res = installer.install_from_zip(
                zip_path,
                kodi_home,
                mode="full",
                backup_root=backup_root,
                branch="main",
                sha="abcdef1234567",
                do_backup=True,
            )

            self.assertIn("plugin.video.themoviedb.helper", res["addons_updated"])
            self.assertIn("skin.arctic.fuse.2", res["addons_updated"])
            self.assertIn("Trakt-Token (TMDb Helper)", res["restored_credentials"])
            self.assertFalse(os.path.exists(legacy_addon))
            self.assertFalse(os.path.exists(stale_skin_cache))

            # Excluded files must NOT be extracted
            self.assertFalse(
                os.path.exists(
                    os.path.join(
                        kodi_home,
                        "addons",
                        "skin.arctic.fuse.2",
                        "1080i",
                        "script-skinvariables-generator-includes--kodiprofile-8c34d.xml",
                    )
                )
            )

            # Trakt token must be preserved inside the new settings.xml
            with open(os.path.join(tmdb_data, "settings.xml"), "r", encoding="utf-8") as f:
                new_tmdb_xml = f.read()
            self.assertIn("<setting id=\"trakt_token\">MY_PERSISTED_TOKEN</setting>", new_tmdb_xml)
            self.assertIn("https://example.com", new_tmdb_xml)

            # guisettings.xml must have all 5 Kodi 21 optimizations
            with open(guisettings, "r", encoding="utf-8") as f:
                gui_txt = f.read()
            self.assertIn('<setting id="general.addonupdates">1</setting>', gui_txt)
            self.assertIn('<setting id="filecache.memorysize">64</setting>', gui_txt)
            self.assertIn('<setting id="videoplayer.adjustrefreshrate">2</setting>', gui_txt)

            # Quick mode test
            quick_home = os.path.join(tmpdir, "quick_home")
            quick_res = installer.install_from_zip(zip_path, quick_home, mode="quick", do_backup=False)
            self.assertTrue(
                os.path.isfile(os.path.join(quick_home, "userdata", "keymaps", "player_controls.xml"))
            )
            self.assertFalse(
                os.path.exists(os.path.join(quick_home, "addons", "plugin.video.themoviedb.helper"))
            )
            self.assertGreater(quick_res["files_extracted"], 0)

    def test_apply_kodi21_guisettings_rejects_malformed_xml(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            missing_path = os.path.join(tmpdir, "missing.xml")
            self.assertFalse(installer.apply_kodi21_guisettings_xml(missing_path))

            bad_path = os.path.join(tmpdir, "guisettings.xml")
            malformed = '<settings version="2"><setting id="general.addonupdates">0</broken>'
            with open(bad_path, "w", encoding="utf-8") as f:
                f.write(malformed)

            self.assertFalse(installer.apply_kodi21_guisettings_xml(bad_path))
            with open(bad_path, "r", encoding="utf-8") as f:
                self.assertEqual(f.read(), malformed)

            good_path = os.path.join(tmpdir, "valid_guisettings.xml")
            with open(good_path, "w", encoding="utf-8") as f:
                f.write('<settings version="2">\n    <setting id="filecache.buffermode" default="true" />\n</settings>')
            self.assertTrue(installer.apply_kodi21_guisettings_xml(good_path))
            with open(good_path, "r", encoding="utf-8") as f:
                patched = f.read()
            root = ET.fromstring(patched)
            settings_map = {s.get("id"): (s.text or "") for s in root.findall("setting")}
            for key, (str_val, _) in installer.KODI_21_GUISETTINGS.items():
                self.assertEqual(settings_map[key], str_val)

    def test_apply_kodi21_guisettings_xml_edge_cases(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            # 1. Attribute before id=, comments inside & around <setting>, duplicate key, and BOM
            edge_path = os.path.join(tmpdir, "edge_guisettings.xml")
            edge_xml = (
                "\ufeff"
                '<?xml version="1.0" encoding="UTF-8"?>\n'
                '<settings version="2">\n'
                '    <!-- <setting id="general.addonupdates">0</setting> -->\n'
                '    <setting default="true" id="general.addonupdates"><!-- inner -->0</setting>\n'
                '    <setting id="general.addonupdates">99</setting>\n'
                '    <setting id="filecache.readfactor">100<!-- trailing comment --></setting>\n'
                '</settings>\n'
            )
            with open(edge_path, "w", encoding="utf-8") as f:
                f.write(edge_xml)

            self.assertTrue(installer.apply_kodi21_guisettings_xml(edge_path))
            with open(edge_path, "r", encoding="utf-8") as f:
                out_edge = f.read()
            self.assertTrue(out_edge.startswith("\ufeff"))
            root = ET.fromstring(out_edge)
            for key, (str_val, _) in installer.KODI_21_GUISETTINGS.items():
                matches = [s for s in root.iter("setting") if s.get("id") == key]
                self.assertEqual(len(matches), 1, f"Expected exactly 1 element for {key}")
                self.assertEqual(matches[0].text, str_val)
                self.assertNotIn("default", matches[0].attrib)

            # 2. Self-closing <settings version="2" /> root
            self_closing_path = os.path.join(tmpdir, "self_closing.xml")
            with open(self_closing_path, "w", encoding="utf-8") as f:
                f.write('<settings version="2" />')
            self.assertTrue(installer.apply_kodi21_guisettings_xml(self_closing_path))
            with open(self_closing_path, "r", encoding="utf-8") as f:
                out_sc = f.read()
            sc_root = ET.fromstring(out_sc)
            sc_map = {s.get("id"): (s.text or "") for s in sc_root.findall("setting")}
            for key, (str_val, _) in installer.KODI_21_GUISETTINGS.items():
                self.assertEqual(sc_map[key], str_val)

    def test_addon_manifest_and_settings_defaults(self):
        addon_tree = ET.parse(os.path.join(REPO_ROOT, "addon.xml"))
        addon_root = addon_tree.getroot()
        self.assertEqual(addon_root.get("id"), "script.googletv.updater")
        self.assertEqual(addon_root.get("version"), "1.0.1")

        settings_tree = ET.parse(os.path.join(REPO_ROOT, "resources", "settings.xml"))
        settings_map = {
            s.get("id"): s.get("default")
            for s in settings_tree.getroot().iter("setting")
            if s.get("id")
        }
        self.assertEqual(settings_map["active_branch"], "dev")


class TestUIAndServiceWorkflows(unittest.TestCase):
    def test_cli_arg_parsing_and_startup_service(self):
        params = default_entry._parse_args(["default.py", "action=branch,branch=dev"])
        self.assertEqual(params["action"], "branch")
        self.assertEqual(params["branch"], "dev")

        with tempfile.TemporaryDirectory() as tmpdir:
            fake_addon = mock.MagicMock()
            settings_store = {
                "github_owner": "Maximilianus1110",
                "github_repo": "googletv-kodi-setup",
                "active_branch": "feature-x",
                "github_token": "",
                "startup_check_mode": "1",
                "startup_delay_seconds": "3",
                "create_backup": "true",
                "max_backups": "3",
                "preserve_trakt": "true",
                "preserve_youtube": "true",
                "preserve_history": "true",
            }
            fake_addon.getSetting.side_effect = lambda k: settings_store.get(k, "")
            fake_addon.getAddonInfo.return_value = tmpdir

            fake_xbmc = mock.MagicMock()
            fake_xbmc.Player.return_value.isPlaying.return_value = False
            fake_monitor = mock.MagicMock()
            fake_monitor.waitForAbort.return_value = False

            fake_xbmcgui = mock.MagicMock()
            fake_xbmcgui.Dialog.return_value.yesno.return_value = False

            fake_xbmcvfs = mock.MagicMock()
            fake_xbmcvfs.translatePath.return_value = tmpdir

            with mock.patch.multiple(
                ui,
                xbmc=fake_xbmc,
                xbmcgui=fake_xbmcgui,
                xbmcaddon=mock.MagicMock(Addon=mock.MagicMock(return_value=fake_addon)),
                xbmcvfs=fake_xbmcvfs,
            ), mock.patch.multiple(
                service_entry,
                xbmc=fake_xbmc,
                xbmcgui=fake_xbmcgui,
            ), mock.patch(
                "resources.lib.github_api.fetch_branch_details",
                return_value={
                    "name": "feature-x",
                    "sha": "aaaa111122223333",
                    "short_sha": "aaaa111",
                    "message": "Initial commit on feature-x",
                    "date": "2026-11-27 10:00",
                    "author": "Max",
                },
            ):
                # 1st startup run with empty state.json initializes baseline without prompting
                service_entry.run_startup_check(monitor=fake_monitor)
                saved = state.load_state(tmpdir)
                self.assertEqual(saved["installed_sha"], "aaaa111122223333")
                fake_xbmcgui.Dialog.return_value.yesno.assert_not_called()

                # 2nd startup run with a new commit on GitHub prompts the user
                with mock.patch(
                    "resources.lib.github_api.fetch_branch_details",
                    return_value={
                        "name": "feature-x",
                        "sha": "bbbb999988887777",
                        "short_sha": "bbbb999",
                        "message": "New feature commit",
                        "date": "2026-11-27 11:00",
                        "author": "Max",
                    },
                ):
                    service_entry.run_startup_check(monitor=fake_monitor)
                    fake_xbmcgui.Dialog.return_value.yesno.assert_called_once()

    def test_select_branch_and_run_update_e2e(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            sample_zip = os.path.join(tmpdir, "sample.zip")
            _build_sample_repo_zip(sample_zip)

            kodi_home = os.path.join(tmpdir, "kodi_home")
            profile_dir = os.path.join(kodi_home, "userdata", "addon_data", "script.googletv.updater")
            os.makedirs(profile_dir, exist_ok=True)

            settings_store = {
                "github_owner": "Maximilianus1110",
                "github_repo": "googletv-kodi-setup",
                "active_branch": "main",
                "github_token": "",
                "startup_check_mode": "1",
                "startup_delay_seconds": "15",
                "create_backup": "true",
                "max_backups": "3",
                "preserve_trakt": "true",
                "preserve_youtube": "true",
                "preserve_history": "true",
            }
            fake_addon = mock.MagicMock()
            fake_addon.getSetting.side_effect = lambda k: settings_store.get(k, "")
            fake_addon.setSetting.side_effect = lambda k, v: settings_store.__setitem__(k, v)
            fake_addon.getAddonInfo.return_value = profile_dir

            fake_xbmc = mock.MagicMock()
            fake_xbmc.executeJSONRPC.return_value = json.dumps(
                {"jsonrpc": "2.0", "id": 1, "result": {"addon": {"enabled": True}}}
            )
            fake_xbmcgui = mock.MagicMock()
            # Choose index 1 ("beta" branch) in select dialog, then answer Yes to immediate update, then No to Quit()
            fake_xbmcgui.Dialog.return_value.select.return_value = 1
            fake_xbmcgui.Dialog.return_value.yesno.side_effect = [True, False]
            fake_xbmcgui.DialogProgress.return_value.iscanceled.return_value = False

            fake_xbmcvfs = mock.MagicMock()
            fake_xbmcvfs.translatePath.side_effect = (
                lambda p: kodi_home if p == "special://home/" else profile_dir
            )

            def _fake_download(owner, repo, branch, dest_path, token="", progress_cb=None, timeout=60):
                with open(sample_zip, "rb") as src, open(dest_path, "wb") as dst:
                    data = src.read()
                    dst.write(data)
                if progress_cb:
                    progress_cb(len(data), len(data))
                return dest_path

            with mock.patch.multiple(
                ui,
                xbmc=fake_xbmc,
                xbmcgui=fake_xbmcgui,
                xbmcaddon=mock.MagicMock(Addon=mock.MagicMock(return_value=fake_addon)),
                xbmcvfs=fake_xbmcvfs,
            ), mock.patch(
                "resources.lib.github_api.fetch_branches",
                return_value=[
                    {"name": "main", "sha": "1111111", "short_sha": "1111111", "protected": True},
                    {"name": "beta", "sha": "22222229999999", "short_sha": "2222222", "protected": False},
                ],
            ), mock.patch(
                "resources.lib.github_api.fetch_branch_details",
                return_value={
                    "name": "beta",
                    "sha": "22222229999999",
                    "short_sha": "2222222",
                    "message": "Beta branch update",
                    "date": "2026-11-27 12:00",
                    "author": "Max",
                },
            ), mock.patch(
                "resources.lib.github_api.download_branch_zip",
                side_effect=_fake_download,
            ):
                chosen = ui.select_branch_dialog()
                self.assertEqual(chosen, "beta")
                self.assertEqual(settings_store["active_branch"], "beta")

                st = state.load_state(profile_dir)
                self.assertEqual(st["installed_branch"], "beta")
                self.assertEqual(st["installed_sha"], "22222229999999")
                self.assertTrue(
                    os.path.isfile(os.path.join(kodi_home, "userdata", "keymaps", "player_controls.xml"))
                )

            # Test clear_stream_failures
            xs_dir = os.path.join(kodi_home, "userdata", "addon_data", "script.module.xstreamscraper")
            os.makedirs(xs_dir, exist_ok=True)
            fail_file = os.path.join(xs_dir, "stream_failures.json")
            with open(fail_file, "w", encoding="utf-8") as f:
                f.write("{}")
            self.assertTrue(installer.clear_stream_failures(kodi_home))
            self.assertFalse(os.path.exists(fail_file))
            self.assertFalse(installer.clear_stream_failures(kodi_home))

    def test_branch_switch_persists_over_disk_updater_settings_and_cli_override(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            sample_zip = os.path.join(tmpdir, "sample.zip")
            _build_sample_repo_zip(sample_zip)
            with zipfile.ZipFile(sample_zip, "a") as zf:
                zf.writestr(
                    "googletv-kodi-setup-main/kodi/userdata/addon_data/script.googletv.updater/settings.xml",
                    '<settings version="2">\n    <setting id="active_branch">dev</setting>\n</settings>\n',
                )

            kodi_home = os.path.join(tmpdir, "kodi_home")
            profile_dir = os.path.join(kodi_home, "userdata", "addon_data", "script.googletv.updater")
            os.makedirs(profile_dir, exist_ok=True)
            updater_settings_path = os.path.join(profile_dir, "settings.xml")
            with open(updater_settings_path, "w", encoding="utf-8") as f:
                f.write('<settings version="2">\n    <setting id="active_branch" default="true" />\n</settings>\n')

            settings_store = {
                "github_owner": "Maximilianus1110",
                "github_repo": "googletv-kodi-setup",
                "active_branch": "dev",
                "github_token": "",
                "create_backup": "false",
                "preserve_trakt": "true",
                "preserve_youtube": "true",
                "preserve_history": "true",
            }
            fake_addon = mock.MagicMock()
            fake_addon.getSetting.side_effect = lambda k: settings_store.get(k, "")
            fake_addon.setSetting.side_effect = lambda k, v: settings_store.__setitem__(k, v)
            fake_addon.getAddonInfo.return_value = profile_dir

            fake_xbmc = mock.MagicMock()
            fake_xbmc.executeJSONRPC.return_value = json.dumps(
                {"jsonrpc": "2.0", "id": 1, "result": {"addon": {"enabled": True}}}
            )
            fake_xbmcgui = mock.MagicMock()
            fake_xbmcgui.Dialog.return_value.select.return_value = 1
            fake_xbmcgui.Dialog.return_value.yesno.side_effect = [True, False]
            fake_xbmcgui.DialogProgress.return_value.iscanceled.return_value = False
            fake_xbmcvfs = mock.MagicMock()
            fake_xbmcvfs.translatePath.side_effect = (
                lambda p: kodi_home if p == "special://home/" else profile_dir
            )

            def _fake_download(owner, repo, branch, dest_path, token="", progress_cb=None, timeout=60):
                with open(sample_zip, "rb") as src, open(dest_path, "wb") as dst:
                    dst.write(src.read())
                return dest_path

            with mock.patch.multiple(
                ui,
                xbmc=fake_xbmc,
                xbmcgui=fake_xbmcgui,
                xbmcaddon=mock.MagicMock(Addon=mock.MagicMock(return_value=fake_addon)),
                xbmcvfs=fake_xbmcvfs,
            ), mock.patch(
                "resources.lib.github_api.fetch_branches",
                return_value=[
                    {"name": "dev", "sha": "1111111", "short_sha": "1111111", "protected": False},
                    {"name": "beta", "sha": "22222229999999", "short_sha": "2222222", "protected": False},
                ],
            ), mock.patch(
                "resources.lib.github_api.fetch_branch_details",
                return_value={
                    "name": "beta",
                    "sha": "22222229999999",
                    "short_sha": "2222222",
                    "message": "Beta commit",
                    "date": "2026-12-01 12:00",
                    "author": "Max",
                },
            ), mock.patch(
                "resources.lib.github_api.download_branch_zip",
                side_effect=_fake_download,
            ):
                chosen = ui.select_branch_dialog()
                self.assertEqual(chosen, "beta")
                self.assertEqual(settings_store["active_branch"], "beta")
                with open(updater_settings_path, "r", encoding="utf-8") as f:
                    disk_xml = f.read()
                self.assertIn('<setting id="active_branch">beta</setting>', disk_xml)

                # Also verify default.py CLI branch= override persists across update
                fake_xbmcgui.Dialog.return_value.yesno.side_effect = [False]
                with mock.patch(
                    "resources.lib.github_api.fetch_branch_details",
                    return_value={
                        "name": "feature-y",
                        "sha": "33333339999999",
                        "short_sha": "3333333",
                        "message": "Feature commit",
                        "date": "2026-12-01 13:00",
                        "author": "Max",
                    },
                ):
                    default_entry.main(["default.py", "action=update,branch=feature-y"])
                self.assertEqual(settings_store["active_branch"], "feature-y")
                disk_root = ET.parse(updater_settings_path).getroot()
                disk_map = {s.get("id"): (s.text or "") for s in disk_root.findall("setting")}
                self.assertEqual(disk_map["active_branch"], "feature-y")

        # Direct unit checks for ensure_updater_active_branch edge cases (missing file, missing tag, XML escaping)
        with tempfile.TemporaryDirectory() as tmpdir2:
            self.assertFalse(backup_manager.ensure_updater_active_branch(tmpdir2, "dev"))
            s_path = os.path.join(tmpdir2, "userdata", "addon_data", "script.googletv.updater", "settings.xml")
            os.makedirs(os.path.dirname(s_path), exist_ok=True)
            with open(s_path, "w", encoding="utf-8") as f:
                f.write('<settings version="2">\n</settings>\n')
            self.assertTrue(backup_manager.ensure_updater_active_branch(tmpdir2, "feat/a&b"))
            self.assertEqual(
                ET.parse(s_path).getroot().find("setting").text,
                "feat/a&b",
            )

    def test_select_branch_notifies_user_on_fetch_error(self):
        fake_addon = mock.MagicMock()
        fake_addon.getSetting.return_value = ""
        fake_addon.getAddonInfo.return_value = "/tmp/profile"
        fake_xbmc = mock.MagicMock()
        fake_xbmcgui = mock.MagicMock()
        fake_xbmcgui.Dialog.return_value.select.return_value = -1
        fake_xbmcvfs = mock.MagicMock()
        fake_xbmcvfs.translatePath.return_value = "/tmp/kodi"

        with mock.patch.multiple(
            ui,
            xbmc=fake_xbmc,
            xbmcgui=fake_xbmcgui,
            xbmcaddon=mock.MagicMock(Addon=mock.MagicMock(return_value=fake_addon)),
            xbmcvfs=fake_xbmcvfs,
        ), mock.patch(
            "resources.lib.github_api.fetch_branches",
            side_effect=github_api.GitHubAPIError("Rate limit exceeded"),
        ):
            res = ui.select_branch_dialog()

        self.assertIsNone(res)
        fake_xbmcgui.Dialog.return_value.notification.assert_called_once()
        select_items = fake_xbmcgui.Dialog.return_value.select.call_args[0][1]
        self.assertTrue(any("manuell eingeben" in item for item in select_items))

    def test_backup_rollback_syncs_trakt_and_enables_addons(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            kodi_home = os.path.join(tmpdir, "kodi_home")
            profile_dir = os.path.join(kodi_home, "userdata", "addon_data", "script.googletv.updater")
            backup_root = os.path.join(profile_dir, "backups")
            trakt_dir = os.path.join(kodi_home, "userdata", "addon_data", "script.module.tmdbhelper.sync.trakt")
            tmdb_dir = os.path.join(kodi_home, "userdata", "addon_data", "plugin.video.themoviedb.helper")
            os.makedirs(trakt_dir, exist_ok=True)
            os.makedirs(tmdb_dir, exist_ok=True)

            now_ts = int(time.time())
            valid_token = json.dumps({
                "access_token": "rollback_access",
                "refresh_token": "rollback_refresh",
                "created_at": now_ts,
                "expires_in": 7776000,
            })
            with open(os.path.join(trakt_dir, "settings.xml"), "w", encoding="utf-8") as f:
                f.write(backup_manager.build_trakt_sync_settings_xml(valid_token))
            with open(os.path.join(tmdb_dir, "settings.xml"), "w", encoding="utf-8") as f:
                f.write('<settings version="2">\n    <setting id="sync_provider_scrobbling">trakt</setting>\n</settings>\n')

            backup_manager.create_backup(kodi_home, backup_root, branch="dev", sha="abc1234", max_backups=3)

            # Wipe on-disk Trakt token before rollback
            with open(os.path.join(trakt_dir, "settings.xml"), "w", encoding="utf-8") as f:
                f.write('<settings version="2"><setting id="token" default="true" /></settings>')

            fake_addon = mock.MagicMock()
            fake_addon.getSetting.return_value = ""
            fake_addon.getAddonInfo.return_value = profile_dir
            trakt_addon_mock = mock.MagicMock()
            tmdb_addon_mock = mock.MagicMock()

            def _addon_factory(addon_id=ui.ADDON_ID):
                if addon_id == "script.module.tmdbhelper.sync.trakt":
                    return trakt_addon_mock
                if addon_id == "plugin.video.themoviedb.helper":
                    return tmdb_addon_mock
                return fake_addon

            fake_xbmc = mock.MagicMock()
            fake_xbmc.executeJSONRPC.return_value = json.dumps(
                {"jsonrpc": "2.0", "id": 1, "result": "OK"}
            )
            fake_win = mock.MagicMock()
            fake_xbmcgui = mock.MagicMock()
            fake_xbmcgui.Window.return_value = fake_win
            fake_xbmcgui.Dialog.return_value.select.side_effect = [1, 0, 3]
            fake_xbmcgui.Dialog.return_value.yesno.return_value = True
            fake_xbmcvfs = mock.MagicMock()
            fake_xbmcvfs.translatePath.side_effect = (
                lambda p: kodi_home if p == "special://home/" else profile_dir
            )

            with mock.patch.multiple(
                ui,
                xbmc=fake_xbmc,
                xbmcgui=fake_xbmcgui,
                xbmcaddon=mock.MagicMock(Addon=mock.MagicMock(side_effect=_addon_factory)),
                xbmcvfs=fake_xbmcvfs,
            ):
                ui.show_backup_manager_dialog()

            # Restored XML on disk and live Window(10000) + Addon caches synced
            self.assertEqual(
                backup_manager.extract_trakt_sync_token_from_xml(
                    backup_manager._read_file_text(os.path.join(trakt_dir, "settings.xml"))
                ),
                valid_token,
            )
            fake_win.setProperty.assert_any_call("TMDbHelper.TraktUserToken", valid_token)
            fake_win.setProperty.assert_any_call("TMDbHelper.TraktIsAuth", str(now_ts + 7776000))
            trakt_addon_mock.setSetting.assert_any_call("token", valid_token)
            for key in backup_manager.TRAKT_SYNC_PROVIDER_IDS:
                tmdb_addon_mock.setSetting.assert_any_call(key, "trakt")

            rpc_calls = [json.loads(c.args[0]) for c in fake_xbmc.executeJSONRPC.call_args_list]
            enabled_ids = [
                call["params"]["addonid"]
                for call in rpc_calls
                if call.get("method") == "Addons.SetAddonEnabled"
            ]
            for critical_id in ui.CRITICAL_SYNC_ADDONS:
                self.assertIn(critical_id, enabled_ids)


class TestTraktTokenSelfClosingRegression(unittest.TestCase):
    """Regression: self-closing <setting id="trakt_token" ... /> must not swallow following settings."""

    SETTINGS_XML = (
        '<settings version="2">\n'
        '    <setting id="default_player_movies">xstream.json play_movie</setting>\n'
        '    <setting id="trakt_token" default="true" />\n'
        '    <setting id="omdb_apikey" default="true" />\n'
        '    <setting id="omdb_apikey_access" default="true">false</setting>\n'
        '    <setting id="sync_provider_watched">trakt</setting>\n'
        '</settings>'
    )

    def test_extract_returns_empty_for_self_closing(self):
        self.assertEqual(backup_manager.extract_trakt_token_from_xml(self.SETTINGS_XML), "")

    def test_extract_and_inject_real_token(self):
        xml_with_token = self.SETTINGS_XML.replace(
            '<setting id="trakt_token" default="true" />',
            '<setting id="trakt_token">REAL_TOKEN_123</setting>',
        )
        self.assertEqual(backup_manager.extract_trakt_token_from_xml(xml_with_token), "REAL_TOKEN_123")
        injected = backup_manager.inject_trakt_token_into_xml(self.SETTINGS_XML, "REAL_TOKEN_123")
        root = ET.fromstring(injected)
        ids = {s.get("id"): (s.text or "") for s in root.findall("setting")}
        self.assertEqual(ids["trakt_token"], "REAL_TOKEN_123")
        self.assertEqual(ids["omdb_apikey_access"], "false")
        self.assertEqual(ids["default_player_movies"], "xstream.json play_movie")

    def test_inject_rejects_markup_token(self):
        bad = '<setting id="omdb_apikey" default="true" />'
        self.assertEqual(backup_manager.inject_trakt_token_into_xml(self.SETTINGS_XML, bad), self.SETTINGS_XML)

    def test_full_install_keeps_settings_valid(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            zip_path = os.path.join(tmpdir, "branch.zip")
            prefix = "googletv-kodi-setup-dev/kodi/"
            with zipfile.ZipFile(zip_path, "w") as zf:
                zf.writestr(prefix + "userdata/addon_data/plugin.video.themoviedb.helper/settings.xml", self.SETTINGS_XML)
                zf.writestr(prefix + "userdata/keymaps/player_controls.xml", "<keymap/>")
            kodi_home = os.path.join(tmpdir, "kodi_home")
            tmdb_dir = os.path.join(kodi_home, "userdata", "addon_data", "plugin.video.themoviedb.helper")
            os.makedirs(tmdb_dir, exist_ok=True)
            with open(os.path.join(tmdb_dir, "settings.xml"), "w", encoding="utf-8") as f:
                f.write(self.SETTINGS_XML)
            installer.install_from_zip(zip_path, kodi_home, mode="full", do_backup=False)
            with open(os.path.join(tmdb_dir, "settings.xml"), encoding="utf-8") as f:
                result = f.read()
            root = ET.fromstring(result)
            ids = {s.get("id"): (s.text or "") for s in root.findall("setting")}
            self.assertEqual(ids["default_player_movies"], "xstream.json play_movie")
            self.assertEqual(ids["sync_provider_watched"], "trakt")


class TestTraktSyncPreservationAndRuntimeRecovery(unittest.TestCase):
    """Verify Trakt OAuth JSON validation, runtime token fallback, and post-install Kodi sync."""

    OLD_TOKEN = json.dumps({
        "access_token": "old_access_111",
        "refresh_token": "old_refresh_111",
        "created_at": 1700000000,
        "expires_in": 7776000,
    })
    NEW_TOKEN = json.dumps({
        "access_token": "new_access_222",
        "refresh_token": "new_refresh_222",
        "created_at": 1700100000,
        "expires_in": 7776000,
    })

    def test_runtime_token_recovers_missing_or_corrupted_disk_xml(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            zip_path = os.path.join(tmpdir, "branch.zip")
            prefix = "googletv-kodi-setup-dev/kodi/"
            tmdb_settings = (
                '<settings version="2">\n'
                '    <setting id="trakt_token" default="true" />\n'
                '    <setting id="sync_provider_watched" default="true" />\n'
                '    <setting id="sync_provider_scrobbling" default="true" />\n'
                '</settings>'
            )
            with zipfile.ZipFile(zip_path, "w") as zf:
                zf.writestr(prefix + "userdata/addon_data/plugin.video.themoviedb.helper/settings.xml", tmdb_settings)
                zf.writestr(prefix + "userdata/keymaps/player_controls.xml", "<keymap/>")

            kodi_home = os.path.join(tmpdir, "kodi_home")
            trakt_dir = os.path.join(kodi_home, "userdata", "addon_data", "script.module.tmdbhelper.sync.trakt")
            os.makedirs(trakt_dir, exist_ok=True)
            # Simulate a corrupted XML file on disk from an older broken update
            with open(os.path.join(trakt_dir, "settings.xml"), "w", encoding="utf-8") as f:
                f.write('<settings><setting id="token"><broken>')

            res = installer.install_from_zip(
                zip_path,
                kodi_home,
                mode="full",
                do_backup=False,
                runtime_trakt_token=self.NEW_TOKEN,
            )

            self.assertTrue(res["trakt_sync_valid"])
            self.assertEqual(res["trakt_sync_token"], self.NEW_TOKEN)
            self.assertIn("Trakt-Sync OAuth", res["restored_credentials"])

            # Rebuilt Trakt sync settings.xml must be well-formed XML with the live token
            with open(os.path.join(trakt_dir, "settings.xml"), "r", encoding="utf-8") as f:
                rebuilt = f.read()
            root = ET.fromstring(rebuilt)
            settings_map = {s.get("id"): (s.text or "") for s in root.findall("setting")}
            self.assertEqual(settings_map["token"], self.NEW_TOKEN)
            self.assertEqual(settings_map["credentials_migrated"], "true")

            # TMDb Helper settings.xml must enforce sync_provider_* = trakt
            tmdb_path = os.path.join(kodi_home, "userdata", "addon_data", "plugin.video.themoviedb.helper", "settings.xml")
            with open(tmdb_path, "r", encoding="utf-8") as f:
                tmdb_root = ET.fromstring(f.read())
            tmdb_map = {s.get("id"): (s.text or "") for s in tmdb_root.findall("setting")}
            self.assertEqual(tmdb_map["sync_provider_scrobbling"], "trakt")
            self.assertEqual(tmdb_map["sync_provider_watched"], "trakt")
            self.assertEqual(tmdb_map["sync_provider_watchlist"], "trakt")
            self.assertEqual(tmdb_map["sync_provider_collection"], "trakt")

    def test_prefers_newer_runtime_token_over_older_disk_token(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            trakt_dir = os.path.join(tmpdir, "userdata", "addon_data", "script.module.tmdbhelper.sync.trakt")
            os.makedirs(trakt_dir, exist_ok=True)
            disk_xml = backup_manager.build_trakt_sync_settings_xml(self.OLD_TOKEN)
            with open(os.path.join(trakt_dir, "settings.xml"), "w", encoding="utf-8") as f:
                f.write(disk_xml)

            creds = backup_manager.extract_credentials(tmpdir, runtime_trakt_token=self.NEW_TOKEN)
            self.assertTrue(creds["trakt_sync_token_valid"])
            self.assertEqual(creds["trakt_sync_token"], self.NEW_TOKEN)
            self.assertEqual(
                backup_manager.extract_trakt_sync_token_from_xml(creds["trakt_sync_settings"]),
                self.NEW_TOKEN,
            )

    def test_post_install_enables_trakt_sync_and_syncs_runtime_session(self):
        now_ts = int(time.time())
        fresh_token = json.dumps({
            "access_token": "fresh_access_999",
            "refresh_token": "fresh_refresh_999",
            "created_at": now_ts,
            "expires_in": 7776000,
        })

        fake_xbmc = mock.MagicMock()
        poll_attempts = {"count": 0}

        def _fake_jsonrpc(raw_payload):
            req = json.loads(raw_payload)
            method = req.get("method")
            params = req.get("params") or {}
            if method == "Addons.GetAddonDetails" and params.get("addonid") == "script.module.tmdbhelper.sync.trakt":
                poll_attempts["count"] += 1
                if poll_attempts["count"] <= 2:
                    return json.dumps({"jsonrpc": "2.0", "id": 1, "error": {"code": -32602, "message": "Invalid params."}})
                return json.dumps({"jsonrpc": "2.0", "id": 1, "result": {"addon": {"addonid": params["addonid"], "enabled": True}}})
            if method == "Addons.GetAddonDetails":
                return json.dumps({"jsonrpc": "2.0", "id": 1, "result": {"addon": {"addonid": params.get("addonid"), "enabled": True}}})
            return json.dumps({"jsonrpc": "2.0", "id": 1, "result": "OK"})

        fake_xbmc.executeJSONRPC.side_effect = _fake_jsonrpc
        fake_win = mock.MagicMock()
        fake_xbmcgui = mock.MagicMock()
        fake_xbmcgui.Window.return_value = fake_win
        fake_trakt_addon = mock.MagicMock()
        fake_tmdb_addon = mock.MagicMock()
        fake_xbmcaddon = mock.MagicMock()
        fake_xbmcaddon.Addon.side_effect = lambda aid: (
            fake_trakt_addon if aid == "script.module.tmdbhelper.sync.trakt" else fake_tmdb_addon
        )

        with mock.patch.multiple(
            ui,
            xbmc=fake_xbmc,
            xbmcgui=fake_xbmcgui,
            xbmcaddon=fake_xbmcaddon,
        ):
            ui.apply_kodi_runtime_post_install(
                addons_updated=["plugin.video.themoviedb.helper"],
                mode="full",
                trakt_sync_token=fresh_token,
            )

        # Polled Addons.GetAddonDetails with 250ms interval after UpdateLocalAddons()
        self.assertEqual(poll_attempts["count"], 3)
        self.assertEqual(fake_xbmc.sleep.call_args_list, [mock.call(250), mock.call(250)])

        # Enabled script.module.tmdbhelper.sync.trakt and other critical addons via JSON-RPC
        rpc_calls = [json.loads(c.args[0]) for c in fake_xbmc.executeJSONRPC.call_args_list]
        enabled_ids = [
            call["params"]["addonid"]
            for call in rpc_calls
            if call.get("method") == "Addons.SetAddonEnabled"
        ]
        self.assertIn("script.module.tmdbhelper.sync.trakt", enabled_ids)
        self.assertIn("script.module.tmdbhelper.sync.kodi", enabled_ids)
        self.assertIn("service.upnext", enabled_ids)

        # Cleared stale Trakt cooldowns and wrote live token + TraktIsAuth back into Window(10000) & both addons
        cleared_props = [c.args[0] for c in fake_win.clearProperty.call_args_list]
        self.assertIn("TMDbHelper.TraktRefreshTimeStamp", cleared_props)
        self.assertIn("TMDbHelper.TraktIsAuth", cleared_props)
        fake_win.setProperty.assert_any_call("TMDbHelper.TraktUserToken", fresh_token)
        fake_win.setProperty.assert_any_call("TMDbHelper.TraktIsAuth", str(now_ts + 7776000))
        fake_trakt_addon.setSetting.assert_any_call("token", fresh_token)
        fake_trakt_addon.setSetting.assert_any_call("credentials_migrated", "true")
        for key in backup_manager.TRAKT_SYNC_PROVIDER_IDS:
            fake_tmdb_addon.setSetting.assert_any_call(key, "trakt")

        # Expired token must NOT set TMDbHelper.TraktIsAuth (keeps it cleared for refresh)
        fake_win.reset_mock()
        fake_trakt_addon.reset_mock()
        fake_tmdb_addon.reset_mock()
        with mock.patch.multiple(
            ui,
            xbmc=fake_xbmc,
            xbmcgui=fake_xbmcgui,
            xbmcaddon=fake_xbmcaddon,
        ):
            ui._sync_runtime_trakt_session(self.OLD_TOKEN)
        set_prop_names = [c.args[0] for c in fake_win.setProperty.call_args_list]
        self.assertEqual(set_prop_names, ["TMDbHelper.TraktUserToken"])
        fake_trakt_addon.setSetting.assert_any_call("token", self.OLD_TOKEN)
        for key in backup_manager.TRAKT_SYNC_PROVIDER_IDS:
            fake_tmdb_addon.setSetting.assert_any_call(key, "trakt")

    def test_jsonrpc_error_logging_and_retry_without_exception(self):
        fake_xbmc = mock.MagicMock()
        fake_xbmc.LOGWARNING = 2
        set_enabled_calls = {"count": 0}

        def _err_jsonrpc(raw_payload):
            req = json.loads(raw_payload)
            method = req.get("method")
            if method == "Settings.SetSettingValue":
                return json.dumps({"jsonrpc": "2.0", "id": 1, "error": {"code": -32602, "message": "Invalid params."}})
            if method == "Addons.GetAddonDetails":
                return json.dumps({"jsonrpc": "2.0", "id": 1, "result": {"addon": {"enabled": True}}})
            if method == "Addons.SetAddonEnabled":
                set_enabled_calls["count"] += 1
                if set_enabled_calls["count"] == 1:
                    return json.dumps({"jsonrpc": "2.0", "id": 1, "error": {"code": -32602, "message": "Not ready"}})
                return json.dumps({"jsonrpc": "2.0", "id": 1, "result": "OK"})
            return json.dumps({"jsonrpc": "2.0", "id": 1, "result": "OK"})

        fake_xbmc.executeJSONRPC.side_effect = _err_jsonrpc
        with mock.patch.multiple(ui, xbmc=fake_xbmc, xbmcgui=None, xbmcaddon=None):
            ui.apply_kodi_runtime_post_install(mode="full")

        logged_msgs = [c.args[0] for c in fake_xbmc.log.call_args_list]
        self.assertTrue(any("Invalid params." in m for m in logged_msgs))
        self.assertTrue(any("Not ready" in m for m in logged_msgs))
        # One retry sleep for the failed SetAddonEnabled call
        fake_xbmc.sleep.assert_any_call(250)
        self.assertEqual(set_enabled_calls["count"], len(ui.CRITICAL_SYNC_ADDONS) + 1)

    def test_no_false_trakt_sync_oauth_status_when_token_empty_or_malformed(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            trakt_dir = os.path.join(tmpdir, "userdata", "addon_data", "script.module.tmdbhelper.sync.trakt")
            os.makedirs(trakt_dir, exist_ok=True)
            empty_token_xml = '<settings version="2">\n    <setting id="use_calendar">true</setting>\n    <setting id="token" default="true" />\n</settings>'
            with open(os.path.join(trakt_dir, "settings.xml"), "w", encoding="utf-8") as f:
                f.write(empty_token_xml)

            creds = backup_manager.extract_credentials(tmpdir)
            self.assertFalse(creds["trakt_sync_token_valid"])
            self.assertEqual(creds["trakt_sync_token"], "")
            self.assertIsNotNone(creds["trakt_sync_settings"])

            target_home = os.path.join(tmpdir, "restored")
            restored = backup_manager.restore_credentials(target_home, creds)
            self.assertNotIn("Trakt-Sync OAuth", restored)
            restored_xml = backup_manager._read_file_text(
                os.path.join(target_home, "userdata", "addon_data", "script.module.tmdbhelper.sync.trakt", "settings.xml")
            )
            self.assertIn('<setting id="use_calendar">true</setting>', restored_xml)

            # Malformed XML without runtime token must be discarded completely
            with open(os.path.join(trakt_dir, "settings.xml"), "w", encoding="utf-8") as f:
                f.write("<settings><broken>")
            bad_creds = backup_manager.extract_credentials(tmpdir)
            self.assertFalse(bad_creds["trakt_sync_token_valid"])
            self.assertIsNone(bad_creds["trakt_sync_settings"])
            target_bad = os.path.join(tmpdir, "restored_bad")
            self.assertEqual(backup_manager.restore_credentials(target_bad, bad_creds), [])

    def test_jsonrpc_empty_and_invalid_json_handling(self):
        # 1. _execute_jsonrpc logs warning on empty string "" and invalid JSON
        for bad_reply in ("", "   ", "{not-valid-json", "null"):
            fake_xbmc = mock.MagicMock()
            fake_xbmc.LOGWARNING = 2
            fake_xbmc.executeJSONRPC.return_value = bad_reply
            with mock.patch.multiple(ui, xbmc=fake_xbmc):
                res = ui._execute_jsonrpc("Addons.SetAddonEnabled", {"addonid": "a", "enabled": True})
            self.assertIsNone(res)
            self.assertGreaterEqual(fake_xbmc.log.call_count, 1)
            self.assertEqual(fake_xbmc.log.call_args.args[1], 2)

        # 2. _wait_for_critical_addons does NOT treat "" or invalid JSON as ready
        for bad_reply in ("", "{bad-json", "null", "{}"):
            fake_xbmc = mock.MagicMock()
            fake_xbmc.LOGWARNING = 2
            fake_xbmc.executeJSONRPC.return_value = bad_reply
            with mock.patch.multiple(ui, xbmc=fake_xbmc):
                ready = ui._wait_for_critical_addons(["script.module.tmdbhelper.sync.trakt"], max_attempts=3, interval_ms=10)
            self.assertFalse(ready)
            self.assertEqual(fake_xbmc.executeJSONRPC.call_count, 3)
            self.assertEqual(fake_xbmc.sleep.call_count, 2)
            fake_xbmc.log.assert_called_once()

        # 3. _enable_addons retries once when executeJSONRPC returns "" or invalid JSON
        for bad_reply in ("", "{bad-json"):
            fake_xbmc = mock.MagicMock()
            fake_xbmc.LOGWARNING = 2
            fake_xbmc.executeJSONRPC.side_effect = [
                bad_reply,
                json.dumps({"jsonrpc": "2.0", "id": 1, "result": "OK"}),
            ]
            with mock.patch.multiple(ui, xbmc=fake_xbmc):
                ui._enable_addons(["script.module.tmdbhelper.sync.trakt"])
            self.assertEqual(fake_xbmc.executeJSONRPC.call_count, 2)
            fake_xbmc.sleep.assert_called_once_with(250)

    def test_xml_branch_persistence_and_cli_ampersand_edge_cases(self):
        # 1. default.py _parse_args preserves literal & inside branch= for both comma and & styles
        p1 = default_entry._parse_args(["default.py", "action=update,branch=feature/a&b"])
        self.assertEqual(p1, {"action": "update", "branch": "feature/a&b"})
        p2 = default_entry._parse_args(["default.py", "action=update,branch=feature/a%26b"])
        self.assertEqual(p2, {"action": "update", "branch": "feature/a&b"})
        p3 = default_entry._parse_args(["default.py", "action=update&branch=dev"])
        self.assertEqual(p3, {"action": "update", "branch": "dev"})

        with tempfile.TemporaryDirectory() as tmpdir:
            s_path = os.path.join(tmpdir, "userdata", "addon_data", "script.googletv.updater", "settings.xml")
            os.makedirs(os.path.dirname(s_path), exist_ok=True)

            # 2. Attribute before id= does not create duplicate <setting id="active_branch">
            with open(s_path, "w", encoding="utf-8") as f:
                f.write('<settings version="2">\n    <setting default="true" id="active_branch">dev</setting>\n</settings>\n')
            self.assertTrue(backup_manager.ensure_updater_active_branch(tmpdir, "beta"))
            root = ET.parse(s_path).getroot()
            matches = [el for el in root.iter("setting") if el.get("id") == "active_branch"]
            self.assertEqual(len(matches), 1)
            self.assertEqual(matches[0].text, "beta")

            # 3. Self-closing <settings version="2" /> root works cleanly
            with open(s_path, "w", encoding="utf-8") as f:
                f.write('<settings version="2" />')
            self.assertTrue(backup_manager.ensure_updater_active_branch(tmpdir, "feature/a&b"))
            sc_root = ET.parse(s_path).getroot()
            self.assertEqual([el.text for el in sc_root.iter("setting") if el.get("id") == "active_branch"], ["feature/a&b"])

            # 4. Malformed XML on disk is never overwritten even when create_if_missing=True
            with open(s_path, "w", encoding="utf-8") as f:
                f.write("<settings><broken>")
            self.assertFalse(backup_manager.ensure_updater_active_branch(tmpdir, "dev", create_if_missing=True))
            with open(s_path, "r", encoding="utf-8") as f:
                self.assertEqual(f.read(), "<settings><broken>")

        # 5. Missing settings.xml on disk is created by select_branch_dialog save-only and run_update minimal ZIP
        with tempfile.TemporaryDirectory() as tmpdir:
            kodi_home = os.path.join(tmpdir, "kodi_home")
            profile_dir = os.path.join(kodi_home, "userdata", "addon_data", "script.googletv.updater")
            settings_xml_path = os.path.join(profile_dir, "settings.xml")

            settings_store = {
                "github_owner": "Maximilianus1110",
                "github_repo": "googletv-kodi-setup",
                "active_branch": "dev",
                "github_token": "",
                "create_backup": "false",
                "preserve_trakt": "true",
                "preserve_youtube": "true",
                "preserve_history": "true",
            }
            fake_addon = mock.MagicMock()
            fake_addon.getSetting.side_effect = lambda k: settings_store.get(k, "")
            fake_addon.setSetting.side_effect = lambda k, v: settings_store.__setitem__(k, v)
            fake_addon.getAddonInfo.return_value = profile_dir

            fake_xbmc = mock.MagicMock()
            fake_xbmc.executeJSONRPC.return_value = json.dumps({"jsonrpc": "2.0", "id": 1, "result": {"addon": {"enabled": True}}})
            fake_xbmcgui = mock.MagicMock()
            fake_xbmcgui.Dialog.return_value.select.return_value = 0
            fake_xbmcgui.Dialog.return_value.yesno.return_value = False  # Save-only in select_branch_dialog
            fake_xbmcgui.DialogProgress.return_value.iscanceled.return_value = False
            fake_xbmcvfs = mock.MagicMock()
            fake_xbmcvfs.translatePath.side_effect = lambda p: kodi_home if p == "special://home/" else profile_dir

            with mock.patch.multiple(
                ui,
                xbmc=fake_xbmc,
                xbmcgui=fake_xbmcgui,
                xbmcaddon=mock.MagicMock(Addon=mock.MagicMock(return_value=fake_addon)),
                xbmcvfs=fake_xbmcvfs,
            ), mock.patch(
                "resources.lib.github_api.fetch_branches",
                return_value=[{"name": "beta", "sha": "1111111", "short_sha": "1111111", "protected": False}],
            ), mock.patch(
                "resources.lib.github_api.fetch_branch_details",
                return_value={"name": "beta", "sha": "1111111", "short_sha": "1111111", "message": "B", "date": "2026-12-01 12:00", "author": "M"},
            ):
                chosen = ui.select_branch_dialog()
            self.assertEqual(chosen, "beta")
            self.assertTrue(os.path.isfile(settings_xml_path))
            self.assertEqual(ET.parse(settings_xml_path).getroot().find("setting").text, "beta")

            # Now test run_update with minimal ZIP (no updater settings.xml inside ZIP) & missing settings.xml on disk
            os.remove(settings_xml_path)
            minimal_zip = os.path.join(tmpdir, "minimal.zip")
            with zipfile.ZipFile(minimal_zip, "w") as zf:
                zf.writestr("googletv-kodi-setup-dev/kodi/userdata/keymaps/player_controls.xml", "<keymap/>")

            def _fake_dl(owner, repo, branch, dest_path, token="", progress_cb=None, timeout=60):
                with open(minimal_zip, "rb") as src, open(dest_path, "wb") as dst:
                    dst.write(src.read())
                return dest_path

            with mock.patch.multiple(
                ui,
                xbmc=fake_xbmc,
                xbmcgui=fake_xbmcgui,
                xbmcaddon=mock.MagicMock(Addon=mock.MagicMock(return_value=fake_addon)),
                xbmcvfs=fake_xbmcvfs,
            ), mock.patch(
                "resources.lib.github_api.fetch_branch_details",
                return_value={"name": "feature/a&b", "sha": "2222222", "short_sha": "2222222", "message": "F", "date": "2026-12-01 13:00", "author": "M"},
            ), mock.patch(
                "resources.lib.github_api.download_branch_zip",
                side_effect=_fake_dl,
            ):
                ok = ui.run_update(mode="full", interactive=True, branch_override="feature/a&b")
            self.assertTrue(ok)
            self.assertTrue(os.path.isfile(settings_xml_path))
            self.assertEqual(ET.parse(settings_xml_path).getroot().find("setting").text, "feature/a&b")

        # 6. restore_credentials ignores whitespace trakt_token and handles self-closing tmdb settings.xml
        with tempfile.TemporaryDirectory() as tmpdir:
            tmdb_dir = os.path.join(tmpdir, "userdata", "addon_data", "plugin.video.themoviedb.helper")
            os.makedirs(tmdb_dir, exist_ok=True)
            tmdb_settings = os.path.join(tmdb_dir, "settings.xml")
            with open(tmdb_settings, "w", encoding="utf-8") as f:
                f.write('<settings version="2" />')
            self.assertEqual(backup_manager.restore_credentials(tmpdir, {"trakt_token": "   "}), [])
            restored = backup_manager.restore_credentials(tmpdir, {"trakt_token": "TOK_123"})
            self.assertEqual(restored, ["Trakt-Token (TMDb Helper)"])
            root = ET.parse(tmdb_settings).getroot()
            vals = {s.get("id"): s.text for s in root.iter("setting")}
            self.assertEqual(vals["trakt_token"], "TOK_123")
            for k in backup_manager.TRAKT_SYNC_PROVIDER_IDS:
                self.assertEqual(vals[k], "trakt")


if __name__ == "__main__":
    unittest.main()
