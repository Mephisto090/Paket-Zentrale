# Implementation Plan: Amazon App-Login

## Overview

Die Umsetzung folgt dem Design in drei Abschnitten:

1. **Phase 0 (Aufgaben 1 bis 7):** Das Logging-/Maskierungsmodul entsteht zuerst. Danach folgt ein Diagnose-Prototyp als eigene, releasefähige Version (Anforderung 17, Prüfungen OP-1 und OP-3 laut Design). Der Checkpoint 7 wartet auf das Live-Ergebnis des Nutzers und auf die Entscheidung Weiter oder Abbruch.
2. **Umsetzung (Aufgaben 8 bis 16):** Config-Flow, Migration, Erneuerung im Coordinator, Update-Listener, Diagnostics, Deregistrierung, Preservation-Tests, Entfernen des Probe-Modus und README.
3. **Abschluss (Aufgaben 17 und 18):** Checkpoint mit allen Tests und Release mit Bestätigung des Nutzers.

Die Implementierung ist Python mit `pytest` und `hypothesis`, wie im Projekt üblich (`tests/fakes.py` mit `FakeHttp`/`FakeResponse`, kein Netzwerkzugriff). Jede Property wird mit **einem** Property-Test umgesetzt, mindestens 100 Durchläufe (schwere Szenarien mit Fake-HTTP dürfen auf 50 sinken, mit Begründung im Kommentar). Tag-Format im Test: `# Feature: amazon-app-login, Property <n>: <Titel>`. Der Live-Versuch der Phase 0 ist ein manueller Schritt des Nutzers und steht nur im Checkpoint 7.

## Tasks

- [x] 1. Logging- und Maskierungsmodul (Voraussetzung für alle weiteren Aufgaben)
  - [x] 1.1 `providers/amazon/diagnostics_log.py` implementieren
    - Logger `custom_components.paket_zentrale.providers.amazon`, Ereigniskatalog `EVENTS` mit Schritt-Nummern, erlaubten Feldern und Werttypen (Whitelist), `LoginTrace` (Korrelations-ID aus 8 Kleinbuchstaben, `event`, `failure` mit genau einem WARNING, `http`, `trail`, `register_secret`, Verlauf `deque(maxlen=50)`)
    - Formatierer `fmt_status`, `fmt_seconds`, `fmt_size`, `fmt_count` im Ziffernarmen_Format; `safe_url` (Host, Pfad, Query-Schlüssel ohne Werte); `mask_text` und `finalize_line` in fester Reihenfolge (Geheimnisse ab 4 Zeichen, E-Mail, Ziffernfolgen ab drei Ziffern)
    - `summarize_html` (Titel, Formular-IDs, Feldnamen, maskierte Meldungen, auth-IDs, noscript, Skript-Zähler; Wiederverwendung von `_page_info` und `_FormParser` aus `auth.py`) und `summarize_json` (Schlüsselstruktur, maskierte Codes aus `error` und `error_description`)
    - Ausnahmen nur als Typname protokollieren, nie `str(err)` oder `exc_info`; unbekannte Felder verwerfen (im Test: Fehler)
    - Alle weiteren Aufgaben protokollieren ausschließlich über dieses Modul
    - _Properties: 1, 2, 3, 4, 6_
    - _Requirements: 7.7, 8.4, 9.1, 9.2, 9.3, 9.4, 17.1, 17.2, 17.3, 17.4, 17.5, 17.6, 17.7, 17.8, 17.9, 17.13, 17.14, 17.15, 17.16_

  - [x] 1.2 Property-Test für Maskierungs- und Formatfunktionen
    - **Property 2: Maskierungsfunktionen sind sicher und idempotent**
    - Datei `tests/test_amazon_log_masking.py`; Generatoren mit Geheimnissen ab 8 Zeichen, E-Mail-Adressen, Bestellnummern `\d{3}-\d{7}-\d{7}`, Ziffernfolgen und URLs mit Query
    - **Validates: Requirements 9.2, 17.3, 17.9**

  - [x] 1.3 Property-Test für den Login-Verlauf
    - **Property 4: Login-Verlauf ist begrenzt und geordnet**
    - Datei `tests/test_amazon_log_history.py`
    - **Validates: Requirements 17.11, 17.13**

  - [x] 1.4 Property-Test für Zusammenfassungen
    - **Property 6: Zusammenfassungen enthalten nur Struktur**
    - Datei `tests/test_amazon_log_summaries.py`; HTML und JSON mit Geheimnissen in Formularwerten, Texten und JSON-Werten
    - **Validates: Requirements 17.4, 17.5, 17.6**

- [x] 2. Datenmodelle und Fehlerklassifikation (Phase 0, bereits in endgültiger Form)
  - [x] 2.1 `providers/amazon/app_models.py` implementieren
    - Konstanten `AUTH_METHOD_APP`, `AUTH_METHOD_WEB_LEGACY`, `AUTH_METHOD_BROWSER`, `APP_STATE_VERSION`; `StoreInfo` und `STORES` für die neun Shops; `normalize_stores`
    - `AppRegistration`, `CookieRecord`, `ShopCookies`, `AppState` mit `to_dict` und `from_dict` (nur Domain-passende Cookies, keine Werte wie `adp_token`, `device_private_key`, `customer_info`); unbekannte höhere Schemaversion wird nicht gelesen
    - `build_device_name` (Präfix „Paket-Zentrale“, bereinigter Kontoname bei mehreren Einträgen, höchstens 40 Zeichen)
    - `migrate_legacy_data` (alle Schlüssel erhalten, `auth_method` nur setzen, wenn es fehlt, idempotent)
    - _Properties: 7, 8, 12, 16_
    - _Requirements: 3.2, 4.2, 4.4, 8.1, 10.1, 10.2, 12.4, 12.6, 13.1_

  - [x] 2.2 Property-Test für den Round-Trip des `AppState`
    - **Property 7: Round-Trip der gespeicherten Struktur**
    - Datei `tests/test_amazon_app_models.py`
    - **Validates: Requirements 4.4, 5.3, 5.6, 8.1**

  - [x] 2.3 Property-Test für den Gerätenamen
    - **Property 16: Gerätename**
    - Datei `tests/test_amazon_app_models.py`; Kontonamen mit Unicode, Steuerzeichen und Sonderzeichen
    - **Validates: Requirements 3.2, 10.1, 10.2**

  - [x] 2.4 `providers/amazon/app_errors.py` implementieren
    - `Reason`, `AppAuthFailure` (`error_key`, `permanent`), totale und deterministische `classify_response`, `RejectionTracker` (Zwei-Zyklen-Regel), leere Konstante `PERMANENT_CODES` (wird nach Phase 0 gefüllt)
    - Abbildung auf Fehlerschlüssel gemäß Design (inklusive `APPROVAL_ALERT` → `amazon_approval_required`); nur `TOKEN_REJECTED` ist dauerhaft
    - _Properties: 9, 10_
    - _Requirements: 3.4, 5.4, 5.5, 6.1, 6.2, 7.1, 7.2, 7.3, 7.4, 7.5, 7.8, 16.3_

  - [x] 2.5 Property-Test für die Fehlerklassifikation
    - **Property 9: Fehlerklassifikation ist total und trennt dauerhaft von vorübergehend**
    - Datei `tests/test_amazon_app_errors.py`; enthält den Fall `approval_alert` (nie Reauth)
    - **Validates: Requirements 3.4, 5.4, 5.5, 6.1, 6.2, 7.1, 7.2, 7.3, 7.4, 7.5, 7.8, 16.3**

  - [x] 2.6 Property-Test für die Zwei-Zyklen-Regel
    - **Property 10: Zwei-Zyklen-Regel für Zurückweisung**
    - Datei `tests/test_amazon_app_errors.py`
    - **Validates: Requirements 5.5, 6.1, 6.2**

- [x] 3. Protokollschicht `app_auth.py` (Phase 0)
  - [x] 3.1 Hilfsfunktionen und Profil `alexa_ios` implementieren
    - `build_oauth_url`, `create_code_verifier`, `code_challenge`, `build_client_id`, `is_allowed_url`, `adjacent_window_code` (Nachbarfenster nach Regel im Design), benannte Konstanten für App-Version, OS-Version, User-Agent und Geräte-Typ (Werte aus der aktuellen Referenz lesen, nicht blind übernehmen)
    - Wiederverwendung von `generate_totp` aus `amazon_flow.py`; kein `ssl=False`, nur HTTPS
    - _Properties: 13, 14, 15_
    - _Requirements: 1.1, 2.1, 2.3, 3.1, 8.5_

  - [x] 3.2 Property-Test für PKCE und Client-ID
    - **Property 13: PKCE und Client-ID**
    - Datei `tests/test_amazon_app_protocol.py`
    - **Validates: Requirements 1.1, 3.1, 8.5**

  - [x] 3.3 Property-Test für HTTPS und Host-Allowlist
    - **Property 14: Nur HTTPS und erlaubte Hosts**
    - Datei `tests/test_amazon_app_allowlist.py`
    - **Validates: Requirements 8.5**

  - [x] 3.4 Property-Test für Nachbarfenster und ungültiges Secret
    - **Property 15: Nachbarfenster und ungültiges Secret**
    - Datei `tests/test_amazon_app_totp.py`; Teil „kein Request bei ungültigem Secret“ wird in Aufgabe 5.3 mit dem Flow geprüft
    - **Validates: Requirements 2.1, 2.3, 2.6**

  - [x] 3.5 `classify_login_page` und `PageClass` implementieren
    - Klassen `email_form`, `password_form`, `device_select`, `mfa`, `cvf`, `captcha`, `js_wall`, `approval_alert`, `code_redirect`, `error_message`, `unknown`; feste Reihenfolge `captcha` vor `approval_alert` vor `js_wall` vor `unknown`
    - `approval_alert` bei Element `resend-approval-alert` oder Formular `resend-approval-form` ohne CAPTCHA-Merkmal
    - _Properties: 17_
    - _Requirements: 7.3, 7.5, 7.8_

  - [x] 3.6 `AppAuthClient`: Login-Zustandsautomat
    - `start_login`, `submit_otp`, `resume_after_approval` (Schritt 46, ein GET ohne Passwort), `PendingMfa`, `LoginOutcome`; Weiterleitungen manuell (höchstens 8, Allowlist), Zielseite `/ap/maplanding` nicht abrufen, Code nie protokollieren
    - Automatischer TOTP mit genau einem Nachbarfenster-Versuch, danach `OTP_REJECTED`; Erkennung von Zustellweg, MFA, CVF, Geräteauswahl; Ereignisse 10 bis 50 über `LoginTrace`
    - _Properties: 3, 15, 17_
    - _Requirements: 1.1, 2.1, 2.2, 2.3, 2.4, 2.5, 7.8, 7.9, 7.10, 17.1_

  - [x] 3.7 `AppAuthClient`: Registrierung, Refresh, Cookie-Tausch, Deregistrierung
    - `register` (Ereignisse 60 und 70), `refresh_access_token` (80, Rotation nur über Schlüsselnamen), `exchange_cookies` Variante A (90), `deregister` (98)
    - Timeouts `ClientTimeout(total=30, connect=10, sock_read=20)`, alles `async`, Fehlerabbildung über `classify_response`, keine Wiederholung im Zyklus
    - _Properties: 1, 3, 9_
    - _Requirements: 3.1, 3.3, 3.4, 4.1, 5.1, 5.6, 11.1, 16.1, 16.2, 16.3_

  - [x] 3.8 Property-Test für Freigabehinweis und Wiederholung
    - **Property 17: Erkennung und Wiederholung beim Freigabehinweis**
    - Datei `tests/test_amazon_app_approval.py`
    - **Validates: Requirements 7.8, 7.9, 7.10**

  - [x] 3.9 Property-Test für die Log-Maskierung über alle Szenarien
    - **Property 1: Log-Maskierung über alle Zeilen**
    - Datei `tests/test_amazon_app_log_scenarios.py`; Szenario-Generator mit Erfolg und allen Fehlerpfaden aus dem Design, Auswertung per `caplog` und `record.getMessage()`
    - **Validates: Requirements 7.7, 8.4, 9.1, 9.3, 9.4, 17.8, 17.9, 17.10**

  - [x] 3.10 Property-Test für Zeilenstruktur und WARNING-Regel
    - **Property 3: Struktur der Zeilen, Korrelation und WARNING-Regel**
    - Datei `tests/test_amazon_app_log_scenarios.py` (zweiter Test, gleiche Szenarien)
    - **Validates: Requirements 17.1, 17.2, 17.7, 17.15, 17.16**

- [x] 4. Adapter, Provider und Client verdrahten (Phase 0)
  - [x] 4.1 `providers/amazon/app_session.py` mit `AppAuthAdapter`
    - Schnittstelle von `AmazonAuth` für `AmazonClient`, `begin_cycle`, `async_ensure_session` (höchstens ein Tausch je Shop und Zyklus, danach `EXCHANGE_INSUFFICIENT`), `trace_orders`, `state`, `dirty`, `isolate_store_errors`
    - Cookies je Shop getrennt, nur Cookies mit passender Domain
    - _Properties: 11, 12_
    - _Requirements: 4.1, 4.2, 4.3, 4.6, 13.2, 13.3, 16.4_

  - [x] 4.2 `provider.py` und `client.py` anpassen
    - Provider wählt nach `auth_method` (`app` → Adapter, sonst Legacy `AmazonAuth(session, None, None, None)` ohne stillen Web-Login), Eigenschaft `app_state`, `store_errors`
    - Client: optionaler Trace-Haken für Schritt 95, Fehlerisolierung je Shop nur bei `isolate_store_errors`; `ORDER_HISTORY` und `parse_orders` unverändert
    - _Requirements: 1.5, 4.5, 12.1, 12.3, 13.3, 13.5, 14.1_

  - [x] 4.3 Property-Test für höchstens einen Tausch je Shop und Zyklus
    - **Property 11: Höchstens ein Cookie-Tausch je Shop und Zyklus**
    - Datei `tests/test_amazon_app_adapter.py`
    - **Validates: Requirements 4.1, 4.3, 4.6, 16.4**

  - [x] 4.4 Property-Test für Shop-Zuordnung und Fehlerisolierung
    - **Property 12: Shop-Zuordnung und Fehlerisolierung**
    - Datei `tests/test_amazon_app_stores.py`
    - **Validates: Requirements 4.2, 13.1, 13.2, 13.3, 13.5**

  - [x] 4.5 Bestehende Provider-Tests an den Wegfall des stillen Web-Logins anpassen
    - Nur der Legacy-Client-Test mit automatischem Web-Re-Login im Provider wird geändert; Tests von `AmazonAuth` selbst bleiben unverändert
    - _Requirements: 12.1, 12.3, 14.2_

- [x] 5. Phase-0-Probe-Ablauf und minimaler Config-Flow
  - [x] 5.1 Probe-Ablauf in `app_auth.py` (`PROBE_MODE = True`)
    - Schritte P0-1 bis P0-10: Cookie-Tausch Variante B (91), Cookies aus der Registrierung (92), zweite Bestell-URL (96), Probe mit ungültigem Token (97, nur Status und Fehlercodes), Cleanup-Deregistrierung bei Fehlschlag (98)
    - Der Eintrag wird nur angelegt, wenn mindestens eine Kombination aus Variante und URL die Bestellseite liefert (`js-yo-main-content`, `parse_orders` ohne Fehler)
    - Probe-Schritte sind über `PROBE_MODE` abschaltbar; kein Wegwerfcode
    - _Requirements: 3.3, 4.1, 4.6, 11.1, 17.1_

  - [x] 5.2 Minimaler Config-Flow-Pfad für Phase 0
    - Schritt `credentials` mit App-Login als Standard (TOTP-Secret-Prüfung vor jeder Anfrage), `amazon_otp`, `amazon_approval` (kein Eingabefeld, OK ruft `resume_after_approval`), Anlage des Eintrags mit `auth_method = "app"` und Block `amazon_app`
    - Texte für die in Phase 0 erreichbaren Ursachenschlüssel in `strings.json` und `translations/de.json` (`amazon_credentials_rejected`, `amazon_otp_rejected`, `amazon_captcha_required`, `amazon_unknown_page`, `amazon_approval_required`, `amazon_unavailable`, `amazon_registration_failed`, `amazon_totp_secret_invalid`, `amazon_unknown_error`); Text zu `amazon_approval_required` laut Design
    - Fehlerabbildung über `AppAuthFailure.error_key`, Zeile `amazon_error_shown` (99), Flow-Rand mit `except Exception` → `amazon_unknown_error`
    - _Properties: 3, 15_
    - _Requirements: 1.1, 1.2, 1.3, 1.4, 2.2, 2.6, 7.1, 7.2, 7.3, 7.4, 7.5, 7.7, 7.8, 7.9, 17.7_

  - [x] 5.3 Beispieltests für den Phase-0-Flow
    - Datei `tests/test_amazon_app_config_flow.py`: Credentials mit TOTP (ein OTP-POST), ohne Secret mit manuellem OTP, ungültiges Secret ohne Request, Freigabehinweis und OK, CAPTCHA und `unknown_page` ohne Eintrag, Abbruch bei fehlender Bestellseite mit Cleanup
    - _Requirements: 1.1, 2.2, 2.4, 2.6, 7.3, 7.5, 7.8, 7.9_

- [x] 6. Phase-0-Release vorbereiten
  - [x] 6.1 Version und Dokumentation der Vorabversion
    - `pytest tests` vollständig ausführen, Version in `manifest.json` auf eine Vorabversion setzen, `CHANGELOG.md` mit Phase-0-Eintrag (Diagnose-Release, Zweck, kein Standard-Release)
    - Kurzer README-Hinweis mit der Logger-Konfiguration für den Live-Versuch (`custom_components.paket_zentrale.providers.amazon: debug`)
    - _Requirements: 17.14_

  - [x] 6.2 Vorab-Tag setzen (nur nach ausdrücklicher Bestätigung des Nutzers)
    - Vor Tag und Push den Nutzer um Bestätigung bitten; ohne Bestätigung nichts taggen oder pushen
    - _Requirements: 17.1_

- [x] 7. Checkpoint - Live-Ergebnis Phase 0 auswerten und Weiter/Abbruch entscheiden
  - **Wartet auf den Nutzer.** Keine weitere Aufgabe starten, bevor der Nutzer das Live-Ergebnis geliefert und Weiter oder Abbruch entschieden hat
  - Den Nutzer um das maskierte Debug-Log (Korrelations-ID, Zeilen mit `trail=`) und die Beobachtung der Geräteliste im Amazon-Konto bitten
  - Befunde gegen die Weiter- und Abbruch-Kriterien im Design prüfen (OP-3, OP-1, OP-2, OP-5, OP-6, OP-7, OP-10, OP-15); Ergebnis mit Datum im Abschnitt „Offene Punkte“ des Designs nachtragen
  - Bei einem Stopp-Kriterium (JS-Sperre, Fingerabdruck, alle Kombinationen `login_required`, Sicherheitsereignis im Konto) oder einer Rückfrage-Bedingung: Spec an den Nutzer zurückgeben und nicht weiter umsetzen
  - Bei „Weiter“: gewählte Variante und URL für den Cookie-Tausch sowie `PERMANENT_CODES` aus Schritt 97 festhalten
  - _Requirements: 4.1, 4.5, 4.6, 5.5, 7.5, 15.3_

- [x] 8. Config-Flow vollständig umsetzen
  - [x] 8.1 Schritte und Fehlerabbildung ausbauen
    - Schritt `credentials` mit Browser-Import (nur `token` ohne Zugangsdaten → `auth_method = "browser_cookies"`), `amazon_otp` mit Zustellweg und Option „Neu starten“, automatischer TOTP-Versuch mit Nachbarfenster, Abschlussschritt `amazon_registered` (Gerätename und Widerrufshinweis)
    - Vollständige Fehlerabbildung inklusive Fallback-Formular mit Hinweis auf den Browser-Import für `amazon_captcha_required`, `amazon_unknown_page`, `amazon_registration_failed`, `amazon_cookie_exchange_insufficient`; kein Fallback-Angebot bei `amazon_approval_required`
    - Schritte `amazon_totp` und `amazon_2fa_confirm` entfallen für den App-Login
    - _Properties: 9, 15_
    - _Requirements: 1.2, 1.3, 1.4, 2.1, 2.2, 2.3, 2.4, 2.5, 2.6, 3.4, 4.6, 7.1, 7.2, 7.3, 7.4, 7.5, 7.7, 7.8, 7.9, 10.3, 15.1, 15.3_

  - [x] 8.2 Reauth mit `amazon_approval_required` und Vorbelegung
    - `reauth_confirm` mit gespeicherter E-Mail, Passwort, Shops und TOTP-Secret als Vorgabe, optionalem Feld `token` für den Browser-Import
    - Bei Erfolg alte Registrierung best-effort deregistrieren und ersetzen, `auth_method = "app"`, bei Legacy-Einträgen `token` entfernen, Kontoname, Shops, Optionen, Entitäten und Registry unverändert; bei Fehler `async_update_entry` nicht aufrufen
    - _Requirements: 3.3, 6.3, 6.4, 12.3, 12.4, 12.5, 15.4_

  - [x] 8.3 Texte in `strings.json` und `translations/de.json` vervollständigen
    - Alle Ursachenschlüssel (`amazon_credentials_rejected`, `amazon_otp_rejected`, `amazon_captcha_required`, `amazon_unavailable`, `amazon_unknown_page`, `amazon_unknown_error`, `amazon_totp_secret_invalid`, `amazon_registration_failed`, `amazon_cookie_exchange_insufficient`, `amazon_approval_required`) in Deutsch und Englisch, dazu die Schritte `amazon_otp`, `amazon_approval`, `amazon_registered`
    - Texte für `amazon_approval_required` wörtlich nach Design (Deutsch und Englisch); veraltete Texte der Schritte `amazon_totp` und `amazon_2fa_confirm` entfernen
    - _Requirements: 7.6, 7.8, 10.3_

  - [x] 8.4 Test auf Schlüsselkonsistenz
    - Vergleich der Fehlerschlüssel und Schritte in `strings.json` und `translations/de.json` mit der Menge im Code; `amazon_approval_required` in beiden Dateien vorhanden
    - _Requirements: 7.6, 7.8_

  - [x] 8.5 Beispieltests für den vollständigen Flow
    - Fallback-Formular bei CAPTCHA, `unknown_page`, Registrierung und Tausch; CVF mit Zustellweg; Nachbarfenster; Abschlussschritt mit Gerätename; Browser-Import nur mit Token; Reauth von Legacy- und App-Einträgen (Vorbelegung, Ersetzen der Registrierung, unveränderte Daten bei Fehler)
    - _Requirements: 2.3, 2.5, 3.3, 6.3, 6.4, 10.3, 12.3, 12.5, 15.1, 15.3_

- [x] 9. Migration (`MINOR_VERSION` 2)
  - [x] 9.1 `ConfigFlow.MINOR_VERSION = 2` und `async_migrate_entry`
    - `VERSION` bleibt 1; `async_migrate_entry` (Minor 1 → 2) ruft `migrate_legacy_data` auf und schreibt mit `async_update_entry(..., data=..., minor_version=2)`
    - Keine automatische Umstellung auf den App-Login; Parcel-IDs unverändert
    - _Properties: 8_
    - _Requirements: 12.1, 12.2, 12.4, 12.6, 14.3_

  - [x] 9.2 Property-Test für die Migration
    - **Property 8: Migration erhält Daten und ist idempotent**
    - Datei `tests/test_amazon_app_migration.py`
    - **Validates: Requirements 12.1, 12.2, 12.4, 12.5, 12.6, 14.3**

  - [x] 9.3 Beispieltest für `async_migrate_entry`
    - Legacy-Eintrag mit Zugangsdaten und mit nur `token`, bereits migrierter Eintrag, Minor-Version nach Migration
    - _Requirements: 12.1, 12.2, 12.6_

- [x] 10. Cookie-Erneuerung und Token-Refresh im Coordinator
  - [x] 10.1 Lebenszyklus im `AppAuthAdapter` vervollständigen
    - Tausch bei fehlenden oder innerhalb einer Stunde ablaufenden Cookies, ein Tausch und ein zweiter Abruf bei Login-Seite, Refresh-Token-Rotation übernehmen, Persistenz nur bei Änderung (`dirty`), `RATE_LIMITED` stoppt den Zyklus, `RejectionTracker` für dauerhafte Zurückweisung, `PERMANENT_CODES` laut Phase 0
    - _Properties: 9, 10, 11_
    - _Requirements: 4.1, 4.3, 4.4, 4.6, 5.1, 5.2, 5.3, 5.4, 5.5, 5.6, 16.3, 16.4_

  - [x] 10.2 `coordinator.py`: Persistenz und Fehlerabbildung
    - `_persist_provider_session` schreibt bei gesetztem `provider.app_state` nach `entry.data["amazon_app"]`, sonst wie bisher `CONF_TOKEN`; `CONF_AMAZON_OTP` weiter entfernen
    - `ConfigEntryAuthFailed` nur bei dauerhafter Zurückweisung und ungültigen Web-/Browser-Cookies; sonst `UpdateFailed` mit unveränderten Daten und letzten Paketen
    - _Requirements: 4.4, 5.3, 5.4, 5.5, 5.6, 6.1, 6.2, 12.3, 15.4_

  - [x] 10.3 Beispieltests für Adapter und Coordinator
    - Tausch nur bei Bedarf, Rotation wird persistiert, 429 stoppt den Zyklus, Fehler eines Shops stoppt die anderen nicht, `TOKEN_REJECTED` bricht ab, transiente Fehler lösen keinen Reauth aus, Neustart ohne Passwort-Anmeldung
    - _Requirements: 4.3, 4.4, 5.3, 5.4, 5.5, 6.2, 13.3, 16.3_

- [x] 11. Update-Listener ändern
  - [x] 11.1 `_async_update_listener` in `__init__.py`
    - Nur bei Änderung von `entry.options` neu laden, nicht bei Änderung von `entry.data` (Cookie-Rotation löst keinen Reload aus)
    - _Requirements: 4.4_

  - [x] 11.2 Beispieltest für den Update-Listener
    - Datenänderung lädt nicht neu, Optionsänderung lädt neu
    - _Requirements: 4.4_

- [x] 12. Diagnostics
  - [x] 12.1 `diagnostics.py`: Abschnitt `amazon_app` und `login_history`
    - Ausschließlich Whitelist: Vorhandensein von Tokens, Zeitpunkte, Zähler, Cookie-Minimalablauf je Shop, letzter Zustand und Fehlergrund; höchstens 50 Verlaufseinträge ohne Werte aus `hass.data[DOMAIN]["amazon_trace"][entry_id]`
    - _Properties: 4, 5_
    - _Requirements: 8.3, 17.11, 17.12, 17.13_

  - [x] 12.2 Property-Test für die Diagnose
    - **Property 5: Diagnose enthält keine Geheimnisse**
    - Datei `tests/test_amazon_app_diagnostics.py`
    - **Validates: Requirements 8.3, 17.11, 17.12**

- [x] 13. Deregistrierung bei `async_remove_entry`
  - [x] 13.1 `async_remove_entry` in `__init__.py`
    - Nur bei `auth_method == "app"` mit Registrierung; eigene `ClientSession`, Gesamtzeitgrenze 10 Sekunden, bei Bedarf zuerst Token-Refresh, dann `/auth/deregister`; jeder Fehler nur auf DEBUG (`amazon_deregister`, Schritt 98), blockiert das Entfernen nicht
    - _Requirements: 3.3, 11.1, 11.2, 11.3_

  - [x] 13.2 Beispieltests für das Entfernen
    - Erfolg, Netzwerkfehler und 401 blockieren das Entfernen nicht; kein WARNING; Legacy- und Browser-Einträge lösen keine Deregistrierung aus
    - _Requirements: 11.1, 11.2, 11.3_

- [x] 14. Preservation-Tests für bestehendes Verhalten
  - [x] 14.1 Amazon-Parsing und Legacy-Verhalten
    - `test_parse_orders_fixture_snapshot_is_unchanged`, `test_amazon_parser`, `test_amazon_client` und `test_preservation` laufen unverändert; Property-Test, dass `parse_orders` für alle gespeicherten Fixtures das bisherige Ergebnis liefert (hypothesis)
    - Browser-Cookie-Import ohne App-Login und ohne Registrierung; Legacy-Eintrag liest `token` weiter; Parcel-IDs `www.amazon.<tld>:<bestellnummer>`; kein `ssl=False` im Code der Integration
    - _Requirements: 8.5, 12.1, 14.1, 14.2, 14.3, 15.2_

  - [x] 14.2 DHL-Preservation
    - Bestehende Tests `tests/test_dhl_parser.py`, `tests/test_dhl_auth.py` und Registry-Tests unverändert ausführen; ergänzend Property-Test, dass DHL-Parser und Registry für bestehende Fixtures identische Ergebnisse liefern
    - _Requirements: 14.2_

- [x] 15. Probe-Modus entfernen und Phase-0-Befunde einarbeiten
  - [x] 15.1 `PROBE_MODE` und Probe-Schritte entfernen
    - Ereignisse 91, 92, 96, 97 samt Code entfernen (98 bleibt für Deregistrierung); nicht benötigte Cookie-Variante und Bestell-URL laut Phase-0-Befund entfernen; `EVENTS` und zugehörige Tests anpassen
    - _Requirements: 4.5, 17.1_

  - [x] 15.2 `PERMANENT_CODES` laut Phase-0-Schritt 97 füllen
    - Fehlercodes für dauerhafte Zurückweisung eintragen, Tests zu Klassifikation und Zwei-Zyklen-Regel anpassen
    - _Properties: 9, 10_
    - _Requirements: 5.5, 6.1_

- [x] 16. README-Abschnitt und Ereigniskatalog
  - [x] 16.1 Abschnitt „Inoffizielle Amazon-Schnittstelle und Geräteregistrierung“
    - Offenlegen: inoffizielle, nicht dokumentierte Schnittstelle mit Auftreten als Gerät der Alexa-App; Registrierung als App-Gerät „Paket-Zentrale“; möglicher Verstoß gegen die Nutzungsbedingungen mit möglichen Kontoeinschränkungen; Entfernen des Geräts im Amazon-Konto; Browser-Cookie-Import als Alternative ohne Geräteregistrierung
    - _Requirements: 18.1, 18.2, 18.3, 18.4, 18.5, 18.6_

  - [x] 16.2 Ereigniskatalog in der README
    - Tabelle mit Ereignisname, Schritt-Nummer, Bedeutung sowie je einem maskierten Beispiel für eine DEBUG- und eine WARNING-Zeile (Beispiele aus dem Design); Logger-Konfiguration
    - _Requirements: 17.14, 17.17_

  - [x] 16.3 Smoke-Tests für die README
    - README enthält den Abschnitt aus 16.1 mit den vier Pflichtangaben aus Anforderung 18 und jeden Ereignisnamen aus `EVENTS`; Logger-Name stimmt mit der README überein
    - _Requirements: 17.14, 17.17, 18.1, 18.2, 18.3, 18.4, 18.5, 18.6_

- [x] 17. Checkpoint - Alle Tests grün
  - `pytest tests` vollständig ausführen; alle Tests (Property-, Beispiel-, Preservation- und Smoke-Tests) müssen bestehen
  - Bei Fehlschlägen oder Fragen den Nutzer einbeziehen

- [ ] 18. Release
  - [x] 18.1 Version und CHANGELOG
    - Version in `manifest.json` erhöhen, `CHANGELOG.md` mit den Änderungen ergänzen (App-Login, Migration, Deregistrierung, Diagnose, Hinweis zur inoffiziellen Schnittstelle)
    - _Requirements: 18.1_

  - [-] 18.2 Release-Tag setzen (nur nach ausdrücklicher Bestätigung des Nutzers)
    - Letzter Schritt. Vor Tag und Push die Bestätigung des Nutzers einholen; ohne Bestätigung nichts taggen oder pushen
    - _Requirements: 18.1_

## Notes

- Alle Tests sind Pflichtbestandteil der Spec und nicht als optional markiert, weil der Nutzer die Property-Tests direkt bei der Implementierung verlangt.
- Jede Property des Designs (1 bis 17) hat genau einen Property-Test: 1 (3.9), 2 (1.2), 3 (3.10), 4 (1.3), 5 (12.2), 6 (1.4), 7 (2.2), 8 (9.2), 9 (2.5), 10 (2.6), 11 (4.3), 12 (4.4), 13 (3.2), 14 (3.3), 15 (3.4), 16 (2.3), 17 (3.8).
- Das Logging-Modul (Aufgabe 1) steht vor allen anderen Implementierungsaufgaben; alle späteren Aufgaben protokollieren nur über `LoginTrace`.
- Aufgabe 7 ist kein Coding-Task, sondern ein Entscheidungspunkt: Der Live-Versuch läuft manuell beim Nutzer.
- Annahmen mit Status **[U]** im Design (OP-1 bis OP-3, OP-5 bis OP-7, OP-9, OP-10, OP-13 bis OP-15) werden erst durch Phase 0 geklärt und können Aufgaben 10, 13 und 15 verändern.

## Task Dependency Graph

```json
{
  "waves": [
    { "id": 0, "tasks": ["1.1"] },
    { "id": 1, "tasks": ["1.2", "1.3", "1.4", "2.1", "2.4"] },
    { "id": 2, "tasks": ["2.2", "2.3", "2.5", "2.6", "3.1"] },
    { "id": 3, "tasks": ["3.2", "3.3", "3.4", "3.5"] },
    { "id": 4, "tasks": ["3.6"] },
    { "id": 5, "tasks": ["3.7"] },
    { "id": 6, "tasks": ["3.8", "3.9", "3.10", "4.1", "5.1"] },
    { "id": 7, "tasks": ["4.2"] },
    { "id": 8, "tasks": ["4.3", "4.4", "4.5", "5.2"] },
    { "id": 9, "tasks": ["5.3"] },
    { "id": 10, "tasks": ["6.1"] },
    { "id": 11, "tasks": ["6.2"] },
    { "id": 12, "tasks": ["7"] },
    { "id": 13, "tasks": ["8.1", "10.1", "12.1"] },
    { "id": 14, "tasks": ["8.2", "10.2", "12.2"] },
    { "id": 15, "tasks": ["8.3", "9.1", "10.3"] },
    { "id": 16, "tasks": ["8.4", "8.5", "9.2", "9.3", "11.1"] },
    { "id": 17, "tasks": ["11.2", "13.1"] },
    { "id": 18, "tasks": ["13.2", "14.1", "14.2", "15.1", "15.2"] },
    { "id": 19, "tasks": ["16.1"] },
    { "id": 20, "tasks": ["16.2"] },
    { "id": 21, "tasks": ["16.3"] },
    { "id": 22, "tasks": ["17"] },
    { "id": 23, "tasks": ["18.1"] },
    { "id": 24, "tasks": ["18.2"] }
  ]
}
```
