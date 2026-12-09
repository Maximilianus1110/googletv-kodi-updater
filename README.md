# 🔄 Google TV – Kodi Setup Updater (`script.googletv.updater`)

[![Kodi](https://img.shields.io/badge/Kodi-21.2%20Omega-blue.svg)](https://kodi.tv)
[![Version](https://img.shields.io/badge/Version-1.0.1-orange.svg)](addon.xml)
[![Platform](https://img.shields.io/badge/Platform-Google%20TV%20%7C%20Android%20TV-green.svg)](https://android.com/tv)
[![Target Repo](https://img.shields.io/badge/Setup%20Repo-googletv--kodi--setup-00bfa5.svg)](https://github.com/Maximilianus1110/googletv-kodi-setup)

Ein eigenständiges Kodi 21 (Omega) Programm- und Service-Add-on (`script.googletv.updater`), mit dem das komplette [**`googletv-kodi-setup`**](https://github.com/Maximilianus1110/googletv-kodi-setup) **direkt am Fernseher per Fernbedienung** über GitHub aktualisiert werden kann – ganz ohne PC oder ADB-Verbindung.

---

## ✨ Kernfunktionen

1. **🌿 Freie GitHub-Branch-Auswahl direkt am TV:**
   * Ruft über die GitHub REST API (`api.github.com/repos/<owner>/<repo>/branches`) live alle verfügbaren Branches inklusive des aktuellen Commit-Hashes (`short_sha`), Datums und der Commit-Nachricht ab. Bei API-Rate-Limits (HTTP 403) oder falls ein hinterlegter Token bei einem öffentlichen Repository fehlschlägt, greift automatisch ein rate-limit-freier Fallback auf **Git Smart-HTTP** (`info/refs?service=git-upload-pack`), den **Atom Commit Feed** (`commits/<branch>.atom`) und `codeload.github.com` (ohne alten `Authorization`-Header; bei privaten Repositories bleibt die ursprüngliche `HTTP 401`-Fehlermeldung erhalten). Schlägt der Abruf der Branch-Liste fehl, wird der Benutzer per Benachrichtigung gewarnt; die manuelle Branch-Eingabe bleibt weiterhin verfügbar.
   * Standardmäßig ist **`dev`** als aktiver Branch vorkonfiguriert (`active_branch = dev`). Die Branch-Liste wird in der Reihenfolge **`dev` → `main` → `master` → alphabetisch** sortiert. Ein gewählter Branch (auch per CLI-Parameter `branch=...`) wird über `addon.setSetting` und `ensure_updater_active_branch()` sowohl im Speicher als auch in `userdata/addon_data/script.googletv.updater/settings.xml` dauerhaft über `restore_credentials()` hinweg gespeichert.
2. **🚀 Zwei Update-Modi (Voll-Update & Schnell-Update):**
   * **Voll-Update (`mode="full"`):** Lädt das gesamte Branch-Archiv mit Live-Fortschrittsbalken (`MB / MB`) herunter, sichert vorab die bestehende Konfiguration, entpackt `kodi/addons` & `kodi/userdata`, räumt archivierte Alt-Komponenten auf, prüft `guisettings.xml` per `_is_well_formed_xml()` vor und nach dem Patchen und setzt alle 5 Kodi-21-Parameter (`general.addonupdates = 1`, `filecache.buffermode = 4`, `filecache.memorysize = 64` [64 MB], `filecache.readfactor = 400`, `videoplayer.adjustrefreshrate = 2`) per `guisettings.xml` + JSON-RPC (`Settings.SetSettingValue`). Danach werden Add-ons via `UpdateLocalAddons()` aktualisiert, mit `_wait_for_critical_addons()` gepollt, aktiviert und Keymaps sowie Skin (`Action(reloadkeymaps)`, `Skin.Reset(script-skinvariables-generator-hash)`, `RunScript(script.skinvariables,action=buildtemplate,force)`, `ReloadSkin()`) neu geladen.
   * **Schnell-Update (`mode="quick"`):** Aktualisiert in wenigen Sekunden ausschließlich die Fernbedienungs-Keymaps (`userdata/keymaps/`), `advancedsettings.xml` sowie die Arctic-Fuse-2-Shortcuts/Menüs und lädt Tastenbelegung (`Action(reloadkeymaps)`), Skin-Variablen (`Skin.Reset(script-skinvariables-generator-hash)`, `RunScript(script.skinvariables,action=buildtemplate,force)`) und Skin (`ReloadSkin()`) ohne Kodi-Neustart sofort neu.
3. **🔒 Automatischer Schutz deiner Logins & Daten (wie in `install.sh`):**
   * **Trakt.tv (inkl. Laufzeit-Recovery & Selbstheilung):** Liest sowohl `script.module.tmdbhelper.sync.trakt/settings.xml` als auch den Live-Token aus Kodis `Window(10000)` (`TMDbHelper.TraktUserToken`) bzw. der laufenden Add-on-Instanz aus, wählt den neuesten gültigen OAuth-JSON-Token, repariert beschädigtes XML (oder verwirft ungültiges XML ohne gültigen Token), erzwingt `sync_provider_* = trakt` (`sync_provider_watched`, `sync_provider_watchlist`, `sync_provider_collection`, `sync_provider_scrobbling`), meldet `"Trakt-Sync OAuth"` nur bei tatsächlich gültigem Token (`trakt_sync_token_valid`), pollt nach `UpdateLocalAddons()` aktiv per JSON-RPC (`Addons.GetAddonDetails` im 250-ms-Intervall, bis zu 20 Versuche) und aktiviert `CRITICAL_SYNC_ADDONS` über `Addons.SetAddonEnabled` inkl. Fehler-Logging (`_execute_jsonrpc`) und Retry. Anschließend leert `_sync_runtime_trakt_session()` veraltete Auth-Cooldowns und synchronisiert `TMDbHelper.TraktUserToken`, `TMDbHelper.TraktIsAuth` (bei nicht abgelaufenem Access-Token mit `created_at + expires_in > now`), `script.module.tmdbhelper.sync.trakt` (`token`, `credentials_migrated`) sowie `plugin.video.themoviedb.helper` (`sync_provider_* = trakt`) direkt in die laufende Kodi-Sitzung.
   * **YouTube TV-OAuth:** Bewahrt `access_manager.json`, `api_keys.json` und `settings.xml` von `plugin.video.youtube`.
   * **xStream Stream-Historie & Updater-Stand:** Bewahrt `stream_history.json` von `script.module.xstreamscraper` sowie `settings.xml` & `state.json` von `script.googletv.updater` (unter Beibehaltung eines neu ausgewählten `active_branch`).
4. **💾 Integrierter Backup- & Rollback-Manager:**
   * Erstellt vor jedem Voll-Update (oder manuell per Klick) ein komprimiertes lokales ZIP-Backup (`userdata/keymaps`, `userdata/addon_data`, `userdata/advancedsettings.xml` – unter Ausschluss von `crop/`, `blur/`, `simplecache/`, `cache/`, `__pycache__/`, `backups/`, `database_v*`, `*.db-shm`, `*.db-wal` und `*.pyc`) unter `special://profile/addon_data/script.googletv.updater/backups/`.
   * Behält automatisch die letzten `N` Backups (Standard: `3`) und erlaubt per 1-Klick-Rollback die sofortige Wiederherstellung am Fernseher – inklusive Live-Synchronisation des wiederhergestellten Trakt-Tokens in `Window(10000)` + Add-on-Einstellungen, Re-Aktivierung aller `CRITICAL_SYNC_ADDONS` (`mode="rollback"`) sowie Keymap-/Skin-Reload.
5. **🔔 Hintergrund-Update-Prüfung beim Kodi-Start (`service.py`):**
   * Prüft nach dem Kodi-Start (Standard: `15` Sekunden Verzögerung, Mindestwert `3` s, nur wenn kein Video abgespielt wird) den gewählten Branch auf neue Commits. Beim allerersten Start ohne vorhandene `state.json` wird automatisch ein initialer Basis-Stand (`mode="baseline"`) gespeichert, um Fehlalarme zu vermeiden.
   * Drei einstellbare Modi:
     * `Aus (Nur manuell)`
     * `Prüfen & Hinweis anzeigen` (Standard: zeigt Commit-Vergleich und fragt, ob aktualisiert werden soll)
     * `Automatisch installieren` (installiert neue Commits auf dem aktiven Branch automatisch im Hintergrund)
6. **🛠️ On-TV Wartung:**
   * Löscht per 1-Klick die 60-Minuten-Hoster-Fehlersperre (`stream_failures.json`), wofür bisher ein ADB-Befehl vom PC nötig war.

---

## 🎮 Bedienung am Fernseher (Arctic Fuse 2)

Das Add-on ist direkt in [**`googletv-kodi-setup`**](https://github.com/Maximilianus1110/googletv-kodi-setup) vorinstalliert und an zwei Stellen erreichbar:

1. **Über das Power-/System-Menü von Arctic Fuse 2:**
   * Auf der Startseite links unten auf das **Power-Symbol (`⏻`)** klicken → **`Setup Updater`** auswählen.
2. **Über die Programm-Add-ons:**
   * *Einstellungen → Add-ons → Programm-Add-ons → **Google TV Setup Updater***.

### Unterstützte `RunScript`-Parameter (für eigene Skin-Shortcuts / Keymaps)

```xml
<!-- Hauptmenü öffnen -->
<onclick>RunScript(script.googletv.updater)</onclick>

<!-- Direkt Voll-Update des aktiven Branches (oder optional mit branch=...) starten -->
<onclick>RunScript(script.googletv.updater,action=update)</onclick>

<!-- Direkt Schnell-Update (nur Keymaps & Skin) starten -->
<onclick>RunScript(script.googletv.updater,action=quick)</onclick>

<!-- Direkt die GitHub Branch-Auswahl öffnen -->
<onclick>RunScript(script.googletv.updater,action=branch)</onclick>

<!-- Direkt auf neue Commits prüfen -->
<onclick>RunScript(script.googletv.updater,action=check)</onclick>

<!-- Direkt den Backup & Rollback Manager öffnen -->
<onclick>RunScript(script.googletv.updater,action=backups)</onclick>
```

---

## ⚙️ Einstellungen (`resources/settings.xml`)

| Einstellung (`id`) | Typ | Standardwert | Beschreibung |
| :--- | :--- | :--- | :--- |
| `github_owner` | `text` | `Maximilianus1110` | GitHub Besitzer / Organisation |
| `github_repo` | `text` | `googletv-kodi-setup` | GitHub Repository-Name |
| `active_branch` | `text` | `dev` | Aktiver Branch für Updates & Start-Prüfung |
| `github_token` | `text` (versteckt) | `""` | Optionales GitHub-Token (für private Repos / höhere API-Limits) |
| `startup_check_mode` | `enum` | `1` | Update-Prüfung beim Kodi-Start (`0` = Aus, `1` = Prüfen & Hinweis anzeigen, `2` = Automatisch installieren) |
| `startup_delay_seconds` | `number` (`int`) | `15` | Verzögerung nach Kodi-Start in Sekunden (Minimum `3` s) |
| `create_backup` | `bool` | `true` | Vor jedem Voll-Update lokales ZIP-Backup anlegen |
| `max_backups` | `number` (`int`) | `3` | Maximale Anzahl lokaler Backups (Minimum `1`) |
| `preserve_trakt` | `bool` | `true` | Trakt-Login, OAuth-Tokens & Sync-Provider beim Update erhalten |
| `preserve_youtube` | `bool` | `true` | YouTube-Login & OAuth-Tokens beim Update erhalten |
| `preserve_history` | `bool` | `true` | xStream Stream-Historie (`stream_history.json`) beim Update erhalten |

---

## 🗂️ Projektstruktur

| Datei | Aufgabe |
| :--- | :--- |
| [`addon.xml`](addon.xml) | Add-on-Manifest (`script.googletv.updater`, Version `1.0.1`, Programm-Add-on + Startup-Service, reine Python-3-Standardbibliothek ohne Drittanbieter-Abhängigkeiten). |
| [`default.py`](default.py) | Haupteinstiegspunkt für Menü-Aufrufe und `RunScript(script.googletv.updater,action=...)`-Parameter (inkl. optionalem `branch=`). |
| [`service.py`](service.py) | Hintergrund-Service beim Kodi-Start (`run_startup_check`) mit Baseline-Initialisierung und Abspiel-Schutz (`!Player().isPlaying()`). |
| [`resources/settings.xml`](resources/settings.xml) | Kodi-Einstellungen für GitHub-Owner/Repo, aktiven Branch (`dev`), optionales GitHub-Token, Startup-Modus und Backup-/Login-Schutz. |
| [`resources/lib/github_api.py`](resources/lib/github_api.py) | GitHub REST API Client (`fetch_branches`, `fetch_branch_details`) + Git Smart-HTTP & Atom-Feed-Fallback (inkl. Fallback auf öffentliche Endpunkte bei ungültigem Token) & gestreamter ZIP-Downloader (`download_branch_zip`). |
| [`resources/lib/installer.py`](resources/lib/installer.py) | Entpackt `kodi/addons` & `kodi/userdata` im Voll- oder Schnell-Modus, bereinigt Altlasten und patcht `guisettings.xml` nach XML-Wohlgeformtheitsprüfung (`_is_well_formed_xml`). |
| [`resources/lib/backup_manager.py`](resources/lib/backup_manager.py) | Extrahiert und restauriert Trakt-/YouTube-Logins, Stream-Historie & `active_branch` (`ensure_updater_active_branch`), prüft `trakt_sync_token_valid` und verwaltet komprimierte lokale Rollback-Archive. |
| [`resources/lib/state.py`](resources/lib/state.py) | Speichert den aktuell installierten Branch, Commit-Hash (`SHA`) und Zeitstempel in `addon_data/script.googletv.updater/state.json`. |
| [`resources/lib/ui.py`](resources/lib/ui.py) | Kodi-Dialogführung (`xbmcgui.Dialog`, `DialogProgress`), JSON-RPC-Fehlerprüfung/-Logging (`_execute_jsonrpc`), Add-on-Polling (`_wait_for_critical_addons`), Trakt-Runtime-Sync (`TraktIsAuth` + `plugin.video.themoviedb.helper`), `Skin.Reset` + `script.skinvariables` vor `ReloadSkin()` sowie Rollback-Sync. |
| [`tests/test_updater.py`](tests/test_updater.py) | Automatisierte Unit- und Integrations-Tests für GitHub-API, Smart-HTTP/Atom-Fallback, Token-Fallback, Trakt-Recovery & XML-Validierung, Branch-Persistenz, JSON-RPC-Polling/-Logging sowie Backup/Rollback-Sync. |

---

## 🧪 Tests ausführen

```bash
python3 -m unittest discover -s tests -v
```
