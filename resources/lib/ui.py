# -*- coding: utf-8 -*-
"""Kodi GUI dialogs, runtime JSON-RPC integration, and user workflows."""

import json
import os
import tempfile
import time

try:
    import xbmc
    import xbmcaddon
    import xbmcgui
    import xbmcvfs
except ImportError:
    xbmc = None
    xbmcaddon = None
    xbmcgui = None
    xbmcvfs = None

from resources.lib import backup_manager, github_api, installer, state

ADDON_ID = "script.googletv.updater"
ADDON_TITLE = "Google TV – Kodi Setup Updater"


def log(msg, level=None):
    if xbmc is not None:
        lvl = level if level is not None else xbmc.LOGINFO
        xbmc.log(f"[{ADDON_ID}] {msg}", lvl)


def get_addon():
    if xbmcaddon is None:
        raise RuntimeError("Kodi xbmcaddon Modul ist außerhalb von Kodi nicht verfügbar.")
    return xbmcaddon.Addon(ADDON_ID)


def get_kodi_paths(addon=None):
    if addon is None:
        addon = get_addon()
    kodi_home = xbmcvfs.translatePath("special://home/")
    profile_dir = xbmcvfs.translatePath(addon.getAddonInfo("profile"))
    backup_root = os.path.join(profile_dir, "backups")
    return {
        "kodi_home": kodi_home,
        "profile_dir": profile_dir,
        "backup_root": backup_root,
    }


def get_config(addon=None):
    if addon is None:
        addon = get_addon()

    def _bool(key, default=True):
        val = addon.getSetting(key)
        if not val:
            return default
        return val.lower() == "true"

    def _int(key, default=0):
        val = addon.getSetting(key)
        try:
            return int(float(val))
        except (TypeError, ValueError):
            return default

    return {
        "owner": (addon.getSetting("github_owner") or "Maximilianus1110").strip(),
        "repo": (addon.getSetting("github_repo") or "googletv-kodi-setup").strip(),
        "branch": (addon.getSetting("active_branch") or "dev").strip(),
        "token": (addon.getSetting("github_token") or "").strip(),
        "startup_check_mode": _int("startup_check_mode", 1),
        "startup_delay_seconds": max(3, _int("startup_delay_seconds", 15)),
        "create_backup": _bool("create_backup", True),
        "max_backups": max(1, _int("max_backups", 3)),
        "preserve_trakt": _bool("preserve_trakt", True),
        "preserve_youtube": _bool("preserve_youtube", True),
        "preserve_history": _bool("preserve_history", True),
    }


def notify(message, heading=ADDON_TITLE, icon=None, time_ms=4500):
    if xbmcgui is None:
        return
    dlg = xbmcgui.Dialog()
    if icon is None:
        icon = xbmcgui.NOTIFICATION_INFO
    dlg.notification(heading, message, icon, time_ms)


CRITICAL_SYNC_ADDONS = (
    "script.module.tmdbhelper.sync.trakt",
    "script.module.tmdbhelper.sync.kodi",
    "plugin.video.themoviedb.helper",
    "service.upnext",
    "script.module.xstreamscraper",
)

TRAKT_SESSION_PROPERTIES = (
    "TMDbHelper.TraktUserToken",
    "TMDbHelper.TraktIsAuth",
    "TMDbHelper.TraktRefreshAttempts",
    "TMDbHelper.TraktRefreshTimeStamp",
    "TMDbHelper.TraktAttemptedLogin",
)


def _read_runtime_trakt_token():
    """Capture the freshest valid Trakt OAuth JSON token from Kodi runtime memory or addon settings."""
    candidates = []
    if xbmcgui is not None:
        try:
            win_tok = xbmcgui.Window(10000).getProperty("TMDbHelper.TraktUserToken")
            if win_tok:
                candidates.append(win_tok)
        except Exception:
            pass
    if xbmcaddon is not None:
        try:
            sync_addon = xbmcaddon.Addon("script.module.tmdbhelper.sync.trakt")
            addon_tok = sync_addon.getSetting("token")
            if addon_tok:
                candidates.append(addon_tok)
        except Exception:
            pass
    return backup_manager.pick_best_trakt_token(*candidates)


def _sync_runtime_trakt_session(trakt_sync_token=""):
    """Clear stale Trakt auth cooldowns and sync the restored token into Kodi's live addon cache."""
    is_valid_token = bool(trakt_sync_token and backup_manager.is_valid_trakt_token_json(trakt_sync_token))

    if xbmcgui is not None:
        try:
            home_win = xbmcgui.Window(10000)
            for prop in TRAKT_SESSION_PROPERTIES:
                home_win.clearProperty(prop)
            if is_valid_token:
                home_win.setProperty("TMDbHelper.TraktUserToken", trakt_sync_token)
                try:
                    token_data = json.loads(trakt_sync_token)
                    created_at = int(float(token_data.get("created_at") or 0))
                    expires_in = int(float(token_data.get("expires_in") or 0))
                    expires_ts = created_at + expires_in
                    if token_data.get("access_token") and expires_ts > int(time.time()):
                        home_win.setProperty("TMDbHelper.TraktIsAuth", str(expires_ts))
                except (ValueError, TypeError):
                    pass
        except Exception as exc:
            log(f"Trakt Window-Cache Reset fehlgeschlagen: {exc}")

    if is_valid_token and xbmcaddon is not None:
        try:
            sync_addon = xbmcaddon.Addon("script.module.tmdbhelper.sync.trakt")
            sync_addon.setSetting("token", trakt_sync_token)
            sync_addon.setSetting("credentials_migrated", "true")
        except Exception as exc:
            log(f"Trakt Live-Addon-Sync fehlgeschlagen: {exc}")

        try:
            tmdb_addon = xbmcaddon.Addon("plugin.video.themoviedb.helper")
            for key in backup_manager.TRAKT_SYNC_PROVIDER_IDS:
                tmdb_addon.setSetting(key, "trakt")
        except Exception as exc:
            log(f"TMDbHelper Sync-Provider Live-Sync fehlgeschlagen: {exc}")


def _execute_jsonrpc(method, params=None, log_error=True):
    """Execute a Kodi JSON-RPC call, parse the JSON reply, and log any 'error' payload."""
    if xbmc is None:
        return None
    payload = {
        "jsonrpc": "2.0",
        "method": method,
        "params": params or {},
        "id": 1,
    }
    try:
        raw = xbmc.executeJSONRPC(json.dumps(payload))
    except Exception as exc:
        if log_error:
            log(f"JSON-RPC {method}({params}) fehlgeschlagen: {exc}", level=getattr(xbmc, "LOGWARNING", None))
        return None
    if not isinstance(raw, str) or not raw.strip():
        if log_error:
            log(
                f"JSON-RPC {method}({params}) lieferte leere Antwort: {raw!r}",
                level=getattr(xbmc, "LOGWARNING", None),
            )
        return None
    try:
        resp = json.loads(raw)
    except (ValueError, TypeError):
        if log_error:
            log(f"JSON-RPC {method} lieferte ungültiges JSON: {raw!r}", level=getattr(xbmc, "LOGWARNING", None))
        return None
    if not isinstance(resp, dict):
        if log_error:
            log(
                f"JSON-RPC {method} lieferte unerwarteten Antworttyp: {type(resp).__name__}",
                level=getattr(xbmc, "LOGWARNING", None),
            )
        return None
    if resp.get("error"):
        if log_error:
            log(
                f"JSON-RPC {method}({params}) Fehler: {resp['error']}",
                level=getattr(xbmc, "LOGWARNING", None),
            )
    return resp


def _wait_for_critical_addons(addon_ids=CRITICAL_SYNC_ADDONS, max_attempts=20, interval_ms=250):
    """Poll Addons.GetAddonDetails after UpdateLocalAddons() until critical addons are registered."""
    if xbmc is None:
        return False
    pending = list(addon_ids)
    for attempt in range(max_attempts):
        still_pending = []
        for addon_id in pending:
            resp = _execute_jsonrpc(
                "Addons.GetAddonDetails",
                {"addonid": addon_id, "properties": ["enabled"]},
                log_error=False,
            )
            if not isinstance(resp, dict) or resp.get("error") or "result" not in resp:
                still_pending.append(addon_id)
        if not still_pending:
            return True
        pending = still_pending
        if attempt < max_attempts - 1:
            try:
                xbmc.sleep(interval_ms)
            except Exception:
                break
    for addon_id in pending:
        log(
            f"Add-on '{addon_id}' nach UpdateLocalAddons() noch nicht via GetAddonDetails verfügbar.",
            level=getattr(xbmc, "LOGWARNING", None),
        )
    return False


def _enable_addons(addon_ids):
    """Enable addons via Addons.SetAddonEnabled with error logging and a single retry on failure."""
    for addon_id in addon_ids:
        params = {"addonid": addon_id, "enabled": True}
        resp = _execute_jsonrpc("Addons.SetAddonEnabled", params)
        if not isinstance(resp, dict) or resp.get("error") or "result" not in resp:
            try:
                xbmc.sleep(250)
            except Exception:
                pass
            _execute_jsonrpc("Addons.SetAddonEnabled", params)


def apply_kodi_runtime_post_install(addons_updated=None, mode="full", trakt_sync_token=""):
    """Apply live Kodi JSON-RPC settings, enable addons, sync Trakt session, and reload keymaps/skin."""
    if xbmc is None:
        return

    if mode == "full":
        for setting_id, (_, rpc_val) in installer.KODI_21_GUISETTINGS.items():
            _execute_jsonrpc(
                "Settings.SetSettingValue",
                {"setting": setting_id, "value": rpc_val},
            )

        xbmc.executebuiltin("UpdateLocalAddons()")
        _wait_for_critical_addons(CRITICAL_SYNC_ADDONS)

        to_enable = list(dict.fromkeys(list(addons_updated or []) + list(CRITICAL_SYNC_ADDONS)))
        _enable_addons(to_enable)
        _sync_runtime_trakt_session(trakt_sync_token=trakt_sync_token)
    elif mode == "rollback":
        _enable_addons(list(CRITICAL_SYNC_ADDONS))
        _sync_runtime_trakt_session(trakt_sync_token=trakt_sync_token)

    xbmc.executebuiltin("Action(reloadkeymaps)")
    xbmc.executebuiltin("Skin.Reset(script-skinvariables-generator-hash)")
    xbmc.executebuiltin("RunScript(script.skinvariables,action=buildtemplate,force)")
    xbmc.executebuiltin("ReloadSkin()")


def run_update(mode="full", interactive=True, branch_override=None):
    """Download the configured branch from GitHub and install it (full or quick)."""
    addon = get_addon()
    cfg = get_config(addon)
    paths = get_kodi_paths(addon)
    branch = (branch_override or cfg["branch"]).strip()
    owner = cfg["owner"]
    repo = cfg["repo"]
    token = cfg["token"]

    progress = None
    if interactive and xbmcgui is not None:
        progress = xbmcgui.DialogProgress()
        mode_title = "Voll-Update" if mode == "full" else "Schnell-Update (Keymaps & Skin)"
        progress.create(
            ADDON_TITLE,
            f"Prüfe Branch '{branch}' auf GitHub ({owner}/{repo})...",
        )

    tmp_zip = None
    try:
        details = github_api.fetch_branch_details(owner, repo, branch, token=token)
        sha = details["sha"]
        short_sha = details["short_sha"]
        commit_msg = details["message"]

        if progress is not None:
            if progress.iscanceled():
                progress.close()
                notify("Update abgebrochen.")
                return False
            progress.update(
                5,
                f"Lade Branch '{branch}' ({short_sha}) herunter...\n{commit_msg[:75]}",
            )

        fd, tmp_zip = tempfile.mkstemp(prefix="kodi_setup_branch_", suffix=".zip")
        os.close(fd)

        def _dl_progress(downloaded, total):
            if progress is None:
                return True
            if progress.iscanceled():
                return False
            mb_done = downloaded / (1024 * 1024)
            if total > 0:
                mb_total = total / (1024 * 1024)
                pct = 5 + int((downloaded / total) * 50)
                progress.update(
                    min(55, pct),
                    f"Lade Branch '{branch}' ({short_sha}) herunter...\n{mb_done:.1f} MB / {mb_total:.1f} MB",
                )
            else:
                progress.update(
                    30,
                    f"Lade Branch '{branch}' ({short_sha}) herunter...\n{mb_done:.1f} MB geladen",
                )
            return True

        github_api.download_branch_zip(
            owner,
            repo,
            branch,
            tmp_zip,
            token=token,
            progress_cb=_dl_progress,
        )

        if progress is not None:
            progress.update(60, "Sichere Zugangsdaten (Trakt, YouTube, Historie) & erstelle Backup...")

        def _extract_progress(idx, total_files, rel_path):
            if progress is not None:
                pct = 60 + int((idx / max(1, total_files)) * 35)
                progress.update(
                    min(95, pct),
                    f"Installiere Dateien ({idx}/{total_files})...\n{rel_path[:70]}",
                )

        runtime_trakt_token = _read_runtime_trakt_token() if cfg["preserve_trakt"] else ""

        result = installer.install_from_zip(
            tmp_zip,
            paths["kodi_home"],
            mode=mode,
            backup_root=paths["backup_root"],
            branch=branch,
            sha=sha,
            do_backup=cfg["create_backup"] and mode == "full",
            max_backups=cfg["max_backups"],
            preserve_trakt=cfg["preserve_trakt"],
            preserve_youtube=cfg["preserve_youtube"],
            preserve_history=cfg["preserve_history"],
            progress_cb=_extract_progress,
            runtime_trakt_token=runtime_trakt_token,
        )

        state.record_installation(paths["profile_dir"], owner, repo, details, mode=mode)
        backup_manager.ensure_updater_active_branch(paths["kodi_home"], branch, create_if_missing=True)
        addon.setSetting("active_branch", branch)

        if progress is not None:
            progress.update(98, "Aktiviere Add-ons, lade Tastenbelegung & Skin neu...")

        apply_kodi_runtime_post_install(
            result.get("addons_updated"),
            mode=mode,
            trakt_sync_token=result.get("trakt_sync_token", "") if cfg["preserve_trakt"] else "",
        )
        try:
            get_addon().setSetting("active_branch", branch)
        except Exception:
            addon.setSetting("active_branch", branch)

        if progress is not None:
            progress.update(100, "Update erfolgreich abgeschlossen!")
            progress.close()
            progress = None

        restored_list = result.get("restored_credentials") or []
        restored_str = ", ".join(restored_list) if restored_list else "Keine vorhandenen Logins gefunden"

        if interactive and xbmcgui is not None:
            if mode == "full":
                trakt_hint = ""
                if cfg["preserve_trakt"] and not result.get("trakt_sync_valid"):
                    trakt_hint = (
                        "[COLOR fffbc02d]Hinweis: Kein gültiges Trakt-Login auf dem Gerät gefunden – "
                        "falls Trakt nicht trackt, bitte einmalig unter Add-ons → TMDbHelper Sync - Trakt neu anmelden.[/COLOR]\n\n"
                    )
                msg = (
                    f"[B]Branch:[/B] {branch} ([COLOR ff00bfa5]{short_sha}[/COLOR])\n"
                    f"[B]Commit:[/B] {commit_msg}\n"
                    f"[B]Dateien aktualisiert:[/B] {result['files_extracted']}\n"
                    f"[B]Erhaltene Daten:[/B] {restored_str}\n\n"
                    f"{trakt_hint}"
                    "Skin & Keymaps wurden bereits neu geladen. Möchtest du Kodi jetzt sauber beenden/neu starten, "
                    "damit auch alle Hintergrund-Services neu geladen werden?"
                )
                if xbmcgui.Dialog().yesno(
                    f"{ADDON_TITLE} – Update erfolgreich",
                    msg,
                    nolabel="Später (Weiter schauen)",
                    yeslabel="Kodi jetzt beenden",
                ):
                    xbmc.executebuiltin("Quit()")
            else:
                notify(
                    f"Schnell-Update ({branch} @ {short_sha}) geladen ({result['files_extracted']} Dateien).",
                    heading="Keymaps & Skin aktualisiert",
                )
        else:
            notify(
                f"Setup auf Branch '{branch}' ({short_sha}) aktualisiert!",
                heading=ADDON_TITLE,
            )
        return True

    except github_api.DownloadCancelledError:
        if progress is not None:
            progress.close()
        notify("Download vom Benutzer abgebrochen.")
        return False
    except Exception as exc:
        if progress is not None:
            progress.close()
        log(f"Update-Fehler: {exc}", level=xbmc.LOGERROR if xbmc else None)
        if interactive and xbmcgui is not None:
            xbmcgui.Dialog().ok(
                f"{ADDON_TITLE} – Fehler",
                f"Das Update konnte nicht durchgeführt werden:\n[COLOR ffff5252]{exc}[/COLOR]",
            )
        else:
            notify(f"Update fehlgeschlagen: {exc}", icon=xbmcgui.NOTIFICATION_ERROR if xbmcgui else None)
        return False
    finally:
        if tmp_zip and os.path.exists(tmp_zip):
            try:
                os.remove(tmp_zip)
            except OSError:
                pass


def select_branch_dialog():
    """Fetch branches from GitHub and allow the user to select or type a branch."""
    if xbmcgui is None:
        return None
    addon = get_addon()
    cfg = get_config(addon)
    paths = get_kodi_paths(addon)
    cur_state = state.load_state(paths["profile_dir"])
    active_branch = cfg["branch"]
    installed_branch = cur_state.get("installed_branch", "")
    installed_short_sha = cur_state.get("installed_short_sha", "")

    dlg = xbmcgui.Dialog()
    branches = []
    try:
        branches = github_api.fetch_branches(cfg["owner"], cfg["repo"], token=cfg["token"])
    except Exception as exc:
        log(
            f"Konnte Branch-Liste nicht abrufen: {exc}",
            level=xbmc.LOGWARNING if xbmc else None,
        )
        notify(
            f"Branch-Liste konnte nicht geladen werden ({exc}) – manuelle Eingabe möglich.",
            icon=getattr(xbmcgui, "NOTIFICATION_WARNING", None),
        )

    items = []
    branch_names = []
    preselect_idx = 0

    for idx, b in enumerate(branches):
        bname = b["name"]
        bsha = b["short_sha"]
        badges = []
        if bname == active_branch:
            badges.append("[COLOR ff00bfa5]AKTIV[/COLOR]")
            preselect_idx = idx
        if bname == installed_branch:
            badges.append(f"[COLOR ff0091ea]Installiert: {installed_short_sha or bsha}[/COLOR]")
        badge_str = f"  ({' • '.join(badges)})" if badges else ""
        items.append(f"🌿 {bname}  [COLOR grey]({bsha})[/COLOR]{badge_str}")
        branch_names.append(bname)

    items.append("✏️ Eigenen Branch-Namen manuell eingeben...")

    choice = dlg.select(
        f"GitHub Branch auswählen ({cfg['owner']}/{cfg['repo']})",
        items,
        preselect=preselect_idx,
    )
    if choice < 0:
        return None

    if choice == len(branch_names):
        typed = dlg.input("Branch-Namen eingeben", defaultt=active_branch)
        if not typed or not typed.strip():
            return None
        selected_branch = typed.strip()
    else:
        selected_branch = branch_names[choice]

    try:
        details = github_api.fetch_branch_details(
            cfg["owner"],
            cfg["repo"],
            selected_branch,
            token=cfg["token"],
        )
    except Exception as exc:
        dlg.ok(
            f"{ADDON_TITLE} – Branch nicht gefunden",
            f"Der Branch '[B]{selected_branch}[/B]' konnte auf GitHub nicht geladen werden:\n[COLOR ffff5252]{exc}[/COLOR]",
        )
        return None

    addon.setSetting("active_branch", selected_branch)
    backup_manager.ensure_updater_active_branch(paths["kodi_home"], selected_branch, create_if_missing=True)

    prompt_msg = (
        f"[B]Ausgewählter Branch:[/B] [COLOR ff00bfa5]{selected_branch}[/COLOR]\n"
        f"[B]Neuester Commit:[/B] {details['short_sha']} ({details['date']})\n"
        f"[B]Nachricht:[/B] {details['message']}\n\n"
        f"Möchtest du das Setup jetzt direkt auf den Branch '[B]{selected_branch}[/B]' aktualisieren?"
    )
    if dlg.yesno(
        f"{ADDON_TITLE} – Branch gewechselt",
        prompt_msg,
        nolabel="Nur Branch speichern",
        yeslabel="Jetzt installieren",
    ):
        run_update(mode="full", interactive=True, branch_override=selected_branch)

    return selected_branch


def check_for_updates_dialog():
    """Compare installed state against latest remote commit on the active branch."""
    if xbmcgui is None:
        return
    addon = get_addon()
    cfg = get_config(addon)
    paths = get_kodi_paths(addon)
    cur_state = state.load_state(paths["profile_dir"])
    dlg = xbmcgui.Dialog()

    try:
        details = github_api.fetch_branch_details(
            cfg["owner"],
            cfg["repo"],
            cfg["branch"],
            token=cfg["token"],
        )
    except Exception as exc:
        dlg.ok(
            f"{ADDON_TITLE} – Fehler bei Update-Prüfung",
            f"GitHub konnte nicht erreicht werden:\n[COLOR ffff5252]{exc}[/COLOR]",
        )
        return

    installed_branch = cur_state.get("installed_branch") or "Unbekannt"
    installed_sha = cur_state.get("installed_short_sha") or "Kein Stand gespeichert"
    installed_date = cur_state.get("last_update_time") or "-"
    has_update = state.is_update_available(cur_state, cfg["branch"], details["sha"])

    status_line = (
        "[COLOR fffbc02d][B]⚡ Neues Update / anderer Branch verfügbar![/B][/COLOR]"
        if has_update
        else "[COLOR ff00bfa5][B]✓ Dein Kodi-Setup ist auf dem neuesten Stand![/B][/COLOR]"
    )

    msg = (
        f"{status_line}\n\n"
        f"[B]Lokal installiert:[/B] Branch '{installed_branch}' • Commit {installed_sha} (Update: {installed_date})\n"
        f"[B]GitHub ({cfg['branch']}):[/B] Commit {details['short_sha']} vom {details['date']} ({details['author']})\n"
        f"[B]Commit-Info:[/B] {details['message']}"
    )

    yes_label = "Jetzt aktualisieren" if has_update else "Trotzdem neu installieren"
    if dlg.yesno(
        f"{ADDON_TITLE} – Update-Status",
        msg,
        nolabel="Schließen",
        yeslabel=yes_label,
    ):
        run_update(mode="full", interactive=True)


def show_backup_manager_dialog():
    """Interactive submenu to create, restore (rollback), or prune local backups."""
    if xbmcgui is None:
        return
    addon = get_addon()
    cfg = get_config(addon)
    paths = get_kodi_paths(addon)
    dlg = xbmcgui.Dialog()

    while True:
        cur_state = state.load_state(paths["profile_dir"])
        backups = backup_manager.list_backups(paths["backup_root"])
        options = [
            "➕ Neues lokales Backup jetzt erstellen",
            f"⏪ Backup wiederherstellen / Rollback ({len(backups)} verfügbar)",
            "🗑️ einzelnes Backup löschen",
            "⬅️ Zurück zum Hauptmenü",
        ]
        sel = dlg.select(f"{ADDON_TITLE} – Backup & Rollback Manager", options)
        if sel < 0 or sel == 3:
            return

        if sel == 0:
            try:
                info = backup_manager.create_backup(
                    paths["kodi_home"],
                    paths["backup_root"],
                    branch=cur_state.get("installed_branch") or cfg["branch"],
                    sha=cur_state.get("installed_sha", ""),
                    max_backups=cfg["max_backups"],
                )
                notify(
                    f"Backup erstellt: {info['filename']} ({info['files_added']} Dateien)",
                    heading="Backup erfolgreich",
                )
            except Exception as exc:
                dlg.ok("Backup-Fehler", f"Backup konnte nicht erstellt werden:\n{exc}")

        elif sel == 1:
            if not backups:
                dlg.ok("Keine Backups", "Es wurden noch keine lokalen Backups auf diesem Gerät angelegt.")
                continue
            b_items = [
                f"📦 {b['created_at']}  •  Branch: {b['branch'] or '-'} ({b['short_sha'] or '-'})  •  {b['size_mb']} MB"
                for b in backups
            ]
            b_idx = dlg.select("Backup zum Wiederherstellen auswählen", b_items)
            if b_idx < 0:
                continue
            chosen = backups[b_idx]
            if dlg.yesno(
                "Backup wiederherstellen (Rollback)",
                f"Möchtest du die Einstellungen & Keymaps vom [B]{chosen['created_at']}[/B] "
                f"(Branch: {chosen['branch'] or '-'}) jetzt wiederherstellen?",
                nolabel="Abbrechen",
                yeslabel="Wiederherstellen",
            ):
                try:
                    res = backup_manager.restore_backup(paths["kodi_home"], chosen["path"])
                    restored_creds = backup_manager.extract_credentials(paths["kodi_home"])
                    apply_kodi_runtime_post_install(
                        mode="rollback",
                        trakt_sync_token=restored_creds.get("trakt_sync_token", ""),
                    )
                    notify(
                        f"Backup wiederhergestellt ({res['restored_count']} Dateien).",
                        heading="Rollback erfolgreich",
                    )
                except Exception as exc:
                    dlg.ok("Rollback-Fehler", f"Wiederherstellung fehlgeschlagen:\n{exc}")

        elif sel == 2:
            if not backups:
                dlg.ok("Keine Backups", "Keine lokalen Backups zum Löschen vorhanden.")
                continue
            b_items = [
                f"🗑️ {b['created_at']}  •  {b['filename']} ({b['size_mb']} MB)"
                for b in backups
            ]
            b_idx = dlg.select("Backup zum Löschen auswählen", b_items)
            if b_idx >= 0:
                try:
                    os.remove(backups[b_idx]["path"])
                    notify(f"Backup gelöscht: {backups[b_idx]['filename']}")
                except OSError as exc:
                    dlg.ok("Fehler", f"Konnte Datei nicht löschen:\n{exc}")


def show_main_menu():
    """Display the main TV-friendly updater dialog menu."""
    if xbmcgui is None:
        return
    addon = get_addon()
    dlg = xbmcgui.Dialog()

    while True:
        cfg = get_config(addon)
        paths = get_kodi_paths(addon)
        cur_state = state.load_state(paths["profile_dir"])
        backups = backup_manager.list_backups(paths["backup_root"])

        branch = cfg["branch"]
        inst_branch = cur_state.get("installed_branch", "")
        inst_sha = cur_state.get("installed_short_sha", "")
        status_badge = (
            f"Installiert: {inst_branch}@{inst_sha}"
            if inst_branch and inst_sha
            else "Noch kein Update-Stand gespeichert"
        )

        menu_items = [
            f"🚀 Voll-Update starten  [COLOR ff00bfa5](Branch: {branch})[/COLOR]",
            f"🌿 Branch auswählen / wechseln  [COLOR grey](Aktiv: {branch})[/COLOR]",
            f"⚡ Schnell-Update: Nur Keymaps & Skin-Menüs  [COLOR grey](Branch: {branch})[/COLOR]",
            f"🔍 Auf Updates prüfen & Commit-Vergleich  [COLOR grey]({status_badge})[/COLOR]",
            f"💾 Backup & Rollback Manager  [COLOR grey]({len(backups)} Sicherungen)[/COLOR]",
            "🛠️ Wartung: Hoster-Fehlersperre (stream_failures.json) zurücksetzen",
            "⚙️ Add-on Einstellungen öffnen",
        ]

        choice = dlg.select(f"{ADDON_TITLE} ({cfg['owner']}/{cfg['repo']})", menu_items)
        if choice < 0:
            break
        elif choice == 0:
            if dlg.yesno(
                f"{ADDON_TITLE} – Voll-Update starten",
                f"Möchtest du dein Kodi-Setup jetzt vom GitHub-Branch '[B][COLOR ff00bfa5]{branch}[/COLOR][/B]' "
                f"({cfg['owner']}/{cfg['repo']}) aktualisieren?\n\n"
                "Trakt-Tokens, YouTube-Logins und Stream-Historie bleiben automatisch erhalten.",
                nolabel="Abbrechen",
                yeslabel="Update starten",
            ):
                run_update(mode="full", interactive=True)
                break
        elif choice == 1:
            select_branch_dialog()
        elif choice == 2:
            run_update(mode="quick", interactive=True)
            break
        elif choice == 3:
            check_for_updates_dialog()
        elif choice == 4:
            show_backup_manager_dialog()
        elif choice == 5:
            cleared = installer.clear_stream_failures(paths["kodi_home"])
            if cleared:
                notify("stream_failures.json gelöscht – alle Hoster sind wieder freigegeben!")
            else:
                notify("Keine Hoster-Fehlersperre aktiv (stream_failures.json nicht vorhanden).")
        elif choice == 6:
            addon.openSettings()
