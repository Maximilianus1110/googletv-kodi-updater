# -*- coding: utf-8 -*-
"""Credential preservation and local ZIP backup/rollback manager."""

import datetime
import json
import os
import re
import zipfile

import xml.etree.ElementTree as ET
from xml.sax.saxutils import escape as xml_escape

MANIFEST_NAME = "_backup_manifest.json"
TRAKT_SYNC_PROVIDER_IDS = (
    "sync_provider_watched",
    "sync_provider_watchlist",
    "sync_provider_collection",
    "sync_provider_scrobbling",
)
EXCLUDED_ADDON_DATA_DIRS = {
    "crop",
    "blur",
    "simplecache",
    "cache",
    "__pycache__",
    "backups",
}


def _read_file_text(path):
    if not os.path.isfile(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            return f.read()
    except Exception:
        return None


def _write_file_text(path, content):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(content)


def is_valid_trakt_token_json(token_str):
    """Return True if token_str is a valid Trakt OAuth JSON payload with access or refresh token."""
    if not token_str or not isinstance(token_str, str):
        return False
    raw = token_str.strip()
    if not raw.startswith("{"):
        return False
    try:
        data = json.loads(raw)
    except (ValueError, TypeError):
        return False
    if not isinstance(data, dict):
        return False
    return bool(data.get("access_token") or data.get("refresh_token"))


def _trakt_token_timestamp(token_str):
    """Return created_at timestamp from a valid Trakt OAuth JSON token, or 0."""
    if not is_valid_trakt_token_json(token_str):
        return 0
    try:
        data = json.loads(token_str)
        return float(data.get("created_at") or 0)
    except (ValueError, TypeError):
        return 0


def pick_best_trakt_token(*candidates):
    """Pick the freshest valid Trakt OAuth JSON string among candidates (or empty string)."""
    valid = []
    for idx, cand in enumerate(candidates):
        if is_valid_trakt_token_json(cand):
            cleaned = cand.strip()
            valid.append((_trakt_token_timestamp(cleaned), -idx, cleaned))
    if not valid:
        return ""
    valid.sort(reverse=True)
    return valid[0][2]


def _is_well_formed_xml(xml_text):
    if not xml_text or not isinstance(xml_text, str):
        return False
    try:
        ET.fromstring(xml_text)
        return True
    except ET.ParseError:
        return False


def extract_trakt_token_from_xml(xml_text):
    """Extract the value inside <setting id="trakt_token">...</setting> (ignoring self-closing tags)."""
    if not xml_text:
        return ""
    try:
        root = ET.fromstring(xml_text)
        for setting in root.iter("setting"):
            if setting.get("id") == "trakt_token":
                val = (setting.text or "").strip()
                if val and "<" not in val and ">" not in val:
                    return val
        return ""
    except ET.ParseError:
        match = re.search(r'<setting\s+id="trakt_token"[^/>]*>([^<]+)</setting>', xml_text, flags=re.DOTALL)
        if not match:
            return ""
        val = match.group(1).strip()
        if not val or "<" in val or ">" in val:
            return ""
        return val


def extract_trakt_sync_token_from_xml(xml_text):
    """Extract the OAuth JSON token from script.module.tmdbhelper.sync.trakt/settings.xml."""
    if not xml_text:
        return ""
    try:
        root = ET.fromstring(xml_text)
        for setting in root.iter("setting"):
            if setting.get("id") == "token":
                val = (setting.text or "").strip()
                if val:
                    return val
    except ET.ParseError:
        match = re.search(r'<setting\s+id="token"[^/>]*>([^<]+)</setting>', xml_text, flags=re.DOTALL)
        if match:
            val = match.group(1).strip()
            if val:
                return val
    return ""


def build_trakt_sync_settings_xml(token_str, existing_xml=None):
    """Build a clean, valid Kodi v2 settings.xml for script.module.tmdbhelper.sync.trakt."""
    token_str = (token_str or "").strip()
    if not token_str:
        return existing_xml or ""

    preserved_lines = []
    if existing_xml and _is_well_formed_xml(existing_xml):
        try:
            root = ET.fromstring(existing_xml)
            for setting in root.findall("setting"):
                sid = setting.get("id")
                if not sid or sid in ("token", "credentials_migrated"):
                    continue
                val = setting.text or ""
                is_default = setting.get("default") == "true"
                if val:
                    default_attr = ' default="true"' if is_default else ""
                    preserved_lines.append(f'    <setting id="{xml_escape(sid)}"{default_attr}>{xml_escape(val)}</setting>')
                else:
                    default_attr = ' default="true"' if is_default else ""
                    preserved_lines.append(f'    <setting id="{xml_escape(sid)}"{default_attr} />')
        except ET.ParseError:
            preserved_lines = []

    lines = [
        '<settings version="2">',
        f'    <setting id="token">{xml_escape(token_str)}</setting>',
        '    <setting id="credentials_migrated">true</setting>',
    ]
    lines.extend(preserved_lines)
    lines.append("</settings>\n")
    return "\n".join(lines)


def _upsert_xml_settings(xml_text, updates):
    """Update or insert <setting id="..."> elements inside a well-formed Kodi XML document."""
    has_bom = xml_text.startswith("\ufeff")
    body = xml_text[1:] if has_bom else xml_text
    root = ET.fromstring(body)
    parent_map = {child: parent for parent in root.iter() for child in parent}

    for key, val in updates:
        matches = [el for el in root.iter("setting") if el.attrib.get("id") == key]
        if matches:
            first = matches[0]
            for child in list(first):
                first.remove(child)
            first.attrib.pop("default", None)
            first.text = val
            for extra in matches[1:]:
                parent = parent_map.get(extra)
                if parent is not None:
                    parent.remove(extra)
        else:
            el = ET.SubElement(root, "setting", {"id": key})
            el.text = val

    if hasattr(ET, "indent"):
        ET.indent(root, space="    ")
    out_txt = ("\ufeff" if has_bom else "") + ET.tostring(root, encoding="unicode") + "\n"
    return out_txt


def ensure_tmdb_trakt_sync_providers(xml_text):
    """Ensure sync_provider_* settings point to 'trakt' in plugin.video.themoviedb.helper/settings.xml."""
    if not xml_text or not _is_well_formed_xml(xml_text):
        return xml_text
    try:
        updated = _upsert_xml_settings(xml_text, [(key, "trakt") for key in TRAKT_SYNC_PROVIDER_IDS])
        return updated if _is_well_formed_xml(updated) else xml_text
    except Exception:
        return xml_text


def ensure_updater_active_branch(kodi_home, branch, create_if_missing=False):
    """Ensure active_branch in script.googletv.updater/settings.xml on disk matches branch."""
    branch = (branch or "").strip()
    if not branch:
        return False
    settings_path = os.path.join(
        kodi_home, "userdata", "addon_data", "script.googletv.updater", "settings.xml"
    )
    if not os.path.exists(settings_path):
        if not create_if_missing:
            return False
        root = ET.Element("settings", {"version": "2"})
        el = ET.SubElement(root, "setting", {"id": "active_branch"})
        el.text = branch
        if hasattr(ET, "indent"):
            ET.indent(root, space="    ")
        out_txt = ET.tostring(root, encoding="unicode") + "\n"
        if not _is_well_formed_xml(out_txt):
            return False
        _write_file_text(settings_path, out_txt)
        return True

    xml_text = _read_file_text(settings_path)
    if not xml_text or not _is_well_formed_xml(xml_text):
        return False
    try:
        updated = _upsert_xml_settings(xml_text, [("active_branch", branch)])
    except Exception:
        return False
    if not _is_well_formed_xml(updated):
        return False
    if updated != xml_text:
        _write_file_text(settings_path, updated)
    return True


def inject_trakt_token_into_xml(xml_text, token):
    """Inject token into <setting id="trakt_token">...</setting> in settings.xml."""
    if not xml_text or not token:
        return xml_text
    token = token.strip()
    if not token or "<" in token or ">" in token:
        return xml_text
    if not _is_well_formed_xml(xml_text):
        return xml_text
    try:
        updated = _upsert_xml_settings(xml_text, [("trakt_token", token)])
        return updated if _is_well_formed_xml(updated) else xml_text
    except Exception:
        return xml_text


def extract_credentials(kodi_home, runtime_trakt_token=None):
    """Read existing OAuth tokens, logins, stream history, and updater settings from kodi_home."""
    addon_data = os.path.join(kodi_home, "userdata", "addon_data")
    tmdb_settings_path = os.path.join(addon_data, "plugin.video.themoviedb.helper", "settings.xml")
    trakt_sync_path = os.path.join(addon_data, "script.module.tmdbhelper.sync.trakt", "settings.xml")
    yt_dir = os.path.join(addon_data, "plugin.video.youtube")
    history_path = os.path.join(addon_data, "script.module.xstreamscraper", "stream_history.json")
    updater_dir = os.path.join(addon_data, "script.googletv.updater")

    tmdb_xml = _read_file_text(tmdb_settings_path)
    trakt_token = extract_trakt_token_from_xml(tmdb_xml)
    trakt_sync_xml = _read_file_text(trakt_sync_path)

    disk_sync_token = extract_trakt_sync_token_from_xml(trakt_sync_xml)
    best_sync_token = pick_best_trakt_token(disk_sync_token, runtime_trakt_token, trakt_token)
    trakt_sync_token_valid = bool(best_sync_token)

    if best_sync_token:
        # Rebuild clean settings.xml whenever disk XML was missing, corrupted, or held an older token
        if (not _is_well_formed_xml(trakt_sync_xml)) or (disk_sync_token != best_sync_token):
            trakt_sync_xml = build_trakt_sync_settings_xml(best_sync_token, existing_xml=trakt_sync_xml)
    elif trakt_sync_xml and not _is_well_formed_xml(trakt_sync_xml):
        # Never carry over malformed XML from a corrupted previous state
        trakt_sync_xml = None

    creds = {
        "trakt_token": trakt_token,
        "trakt_sync_settings": trakt_sync_xml,
        "trakt_sync_token": best_sync_token,
        "trakt_sync_token_valid": trakt_sync_token_valid,
        "youtube_access_manager": _read_file_text(os.path.join(yt_dir, "access_manager.json")),
        "youtube_api_keys": _read_file_text(os.path.join(yt_dir, "api_keys.json")),
        "youtube_settings": _read_file_text(os.path.join(yt_dir, "settings.xml")),
        "stream_history": _read_file_text(history_path),
        "updater_settings": _read_file_text(os.path.join(updater_dir, "settings.xml")),
        "updater_state": _read_file_text(os.path.join(updater_dir, "state.json")),
    }
    return creds


def restore_credentials(
    kodi_home,
    creds,
    preserve_trakt=True,
    preserve_youtube=True,
    preserve_history=True,
):
    """Restore preserved credentials into kodi_home after an update."""
    if not creds:
        return []

    restored = []
    addon_data = os.path.join(kodi_home, "userdata", "addon_data")

    if preserve_trakt:
        token = (creds.get("trakt_token") or "").strip()
        tmdb_settings_path = os.path.join(addon_data, "plugin.video.themoviedb.helper", "settings.xml")
        if os.path.isfile(tmdb_settings_path):
            current_xml = _read_file_text(tmdb_settings_path)
            if current_xml and _is_well_formed_xml(current_xml):
                updated_xml = current_xml
                if token:
                    updated_xml = inject_trakt_token_into_xml(updated_xml, token)
                if creds.get("trakt_sync_token_valid") or token:
                    updated_xml = ensure_tmdb_trakt_sync_providers(updated_xml)
                if updated_xml != current_xml and _is_well_formed_xml(updated_xml):
                    _write_file_text(tmdb_settings_path, updated_xml)
                if token and extract_trakt_token_from_xml(updated_xml) == token:
                    restored.append("Trakt-Token (TMDb Helper)")

        trakt_sync_xml = creds.get("trakt_sync_settings")
        if trakt_sync_xml and _is_well_formed_xml(trakt_sync_xml):
            trakt_sync_path = os.path.join(addon_data, "script.module.tmdbhelper.sync.trakt", "settings.xml")
            _write_file_text(trakt_sync_path, trakt_sync_xml)
            if creds.get("trakt_sync_token_valid"):
                restored.append("Trakt-Sync OAuth")

    if preserve_youtube:
        yt_dir = os.path.join(addon_data, "plugin.video.youtube")
        yt_restored = False
        if creds.get("youtube_access_manager"):
            _write_file_text(os.path.join(yt_dir, "access_manager.json"), creds["youtube_access_manager"])
            yt_restored = True
        if creds.get("youtube_api_keys"):
            _write_file_text(os.path.join(yt_dir, "api_keys.json"), creds["youtube_api_keys"])
            yt_restored = True
        if creds.get("youtube_settings"):
            _write_file_text(os.path.join(yt_dir, "settings.xml"), creds["youtube_settings"])
            yt_restored = True
        if yt_restored:
            restored.append("YouTube TV-OAuth Login")

    if preserve_history and creds.get("stream_history"):
        history_path = os.path.join(addon_data, "script.module.xstreamscraper", "stream_history.json")
        _write_file_text(history_path, creds["stream_history"])
        restored.append("xStream Stream-Historie")

    updater_dir = os.path.join(addon_data, "script.googletv.updater")
    if creds.get("updater_settings"):
        _write_file_text(os.path.join(updater_dir, "settings.xml"), creds["updater_settings"])
    if creds.get("updater_state"):
        _write_file_text(os.path.join(updater_dir, "state.json"), creds["updater_state"])

    return restored


def _should_skip_backup_path(rel_parts):
    for part in rel_parts:
        if part in EXCLUDED_ADDON_DATA_DIRS:
            return True
        if part.startswith("database_v") or part.endswith(".db-shm") or part.endswith(".db-wal"):
            return True
        if part.endswith(".pyc"):
            return True
    return False


def create_backup(kodi_home, backup_root, branch="", sha="", max_backups=3):
    """Create a compressed ZIP backup of userdata (keymaps, addon_data, advancedsettings.xml)."""
    os.makedirs(backup_root, exist_ok=True)
    now = datetime.datetime.now()
    stamp = now.strftime("%Y%m%d_%H%M%S_%f")
    zip_filename = f"kodi_backup_{now.strftime('%Y%m%d_%H%M%S')}.zip"
    zip_path = os.path.join(backup_root, zip_filename)
    if os.path.exists(zip_path):
        zip_filename = f"kodi_backup_{stamp}.zip"
        zip_path = os.path.join(backup_root, zip_filename)

    userdata_dir = os.path.join(kodi_home, "userdata")
    files_added = 0

    manifest = {
        "created_at": now.strftime("%Y-%m-%d %H:%M:%S"),
        "branch": branch or "unbekannt",
        "sha": sha or "",
        "short_sha": sha[:7] if sha else "",
        "filename": zip_filename,
    }

    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(MANIFEST_NAME, json.dumps(manifest, indent=2, ensure_ascii=False))

        adv_xml = os.path.join(userdata_dir, "advancedsettings.xml")
        if os.path.isfile(adv_xml):
            zf.write(adv_xml, "userdata/advancedsettings.xml")
            files_added += 1

        for subdir in ("keymaps", "addon_data"):
            target_dir = os.path.join(userdata_dir, subdir)
            if not os.path.isdir(target_dir):
                continue
            for root, dirs, files in os.walk(target_dir):
                rel_root = os.path.relpath(root, kodi_home)
                rel_parts = rel_root.split(os.sep)
                dirs[:] = [d for d in dirs if not _should_skip_backup_path(rel_parts + [d])]
                if _should_skip_backup_path(rel_parts):
                    continue
                for fname in files:
                    if _should_skip_backup_path(rel_parts + [fname]):
                        continue
                    full_path = os.path.join(root, fname)
                    if os.path.abspath(full_path) == os.path.abspath(zip_path):
                        continue
                    arcname = os.path.relpath(full_path, kodi_home).replace(os.sep, "/")
                    try:
                        zf.write(full_path, arcname)
                        files_added += 1
                    except OSError:
                        pass

    prune_backups(backup_root, max_backups=max_backups)
    return {
        "path": zip_path,
        "filename": zip_filename,
        "files_added": files_added,
        "manifest": manifest,
    }


def list_backups(backup_root):
    """Return a list of backup metadata dicts sorted newest first."""
    if not os.path.isdir(backup_root):
        return []

    backups = []
    for fname in os.listdir(backup_root):
        if not (fname.startswith("kodi_backup_") and fname.endswith(".zip")):
            continue
        fpath = os.path.join(backup_root, fname)
        if not os.path.isfile(fpath) or not zipfile.is_zipfile(fpath):
            continue

        manifest = {}
        try:
            with zipfile.ZipFile(fpath, "r") as zf:
                if MANIFEST_NAME in zf.namelist():
                    manifest = json.loads(zf.read(MANIFEST_NAME).decode("utf-8"))
        except Exception:
            manifest = {}

        size_bytes = os.path.getsize(fpath)
        mtime = os.path.getmtime(fpath)
        created_at = manifest.get("created_at") or datetime.datetime.fromtimestamp(mtime).strftime("%Y-%m-%d %H:%M:%S")

        backups.append({
            "filename": fname,
            "path": fpath,
            "created_at": created_at,
            "branch": manifest.get("branch", ""),
            "sha": manifest.get("sha", ""),
            "short_sha": manifest.get("short_sha", ""),
            "size_bytes": size_bytes,
            "size_mb": round(size_bytes / (1024 * 1024), 2),
            "mtime": mtime,
        })

    backups.sort(key=lambda b: (b["created_at"], b["mtime"], b["filename"]), reverse=True)
    return backups


def prune_backups(backup_root, max_backups=3):
    """Delete oldest backups if count exceeds max_backups."""
    if max_backups is None or int(max_backups) < 1:
        return []
    backups = list_backups(backup_root)
    removed = []
    for old in backups[int(max_backups):]:
        try:
            os.remove(old["path"])
            removed.append(old["filename"])
        except OSError:
            pass
    return removed


def restore_backup(kodi_home, backup_zip_path):
    """Restore userdata files from a backup ZIP archive into kodi_home."""
    if not os.path.isfile(backup_zip_path) or not zipfile.is_zipfile(backup_zip_path):
        raise ValueError(f"Ungültige Backup-Datei: {backup_zip_path}")

    restored_count = 0
    manifest = {}
    kodi_home_abs = os.path.abspath(kodi_home)

    with zipfile.ZipFile(backup_zip_path, "r") as zf:
        for member in zf.infolist():
            if member.filename == MANIFEST_NAME:
                try:
                    manifest = json.loads(zf.read(MANIFEST_NAME).decode("utf-8"))
                except Exception:
                    pass
                continue
            if member.is_dir():
                continue
            norm_rel = os.path.normpath(member.filename)
            if norm_rel.startswith("..") or os.path.isabs(norm_rel):
                continue
            if not norm_rel.startswith("userdata" + os.sep) and not norm_rel.startswith("userdata/"):
                continue

            dest_path = os.path.abspath(os.path.join(kodi_home_abs, norm_rel))
            if not dest_path.startswith(kodi_home_abs + os.sep):
                continue

            os.makedirs(os.path.dirname(dest_path), exist_ok=True)
            with zf.open(member, "r") as src, open(dest_path, "wb") as dst:
                dst.write(src.read())
            restored_count += 1

    return {
        "restored_count": restored_count,
        "manifest": manifest,
    }
