# Implementation Plan

- [x] 1. Bug-Condition-Explorationstest schreiben
  - **Property 1: Bug Condition** - Amazon-Login/-Abruf und DHL-Sitzungswiederherstellung
  - **WICHTIG**: Diesen Property-Based-Test VOR dem Fix schreiben
  - **KRITISCH**: Der Test MUSS auf unfixed Code FEHLSCHLAGEN. Das Scheitern bestätigt, dass der Fehler existiert
  - **Den Test oder den Code bei Fehlschlag NICHT korrigieren**
  - **ZIEL**: Gegenbeispiele finden, die den Fehler und die Ursachenhypothesen belegen oder widerlegen
  - **Scoped-PBT-Ansatz**: Eigenschaften auf konkrete, deterministische Fehlerfälle eingrenzen (anonymisierte HTML-Fixtures, gemockte `aiohttp`-Antworten, keine echten Zugangsdaten)
  - Testdateien in `tests/` anlegen (z. B. `tests/test_amazon_auth.py`, `tests/test_amazon_client.py`, `tests/test_dhl_auth.py`); Bug Condition `isBugCondition_Amazon` und `isBugCondition_DHL` aus dem Design verwenden
  - Amazon-Testfälle (erwartetes Verhalten laut `expectedBehaviorAmazon`):
    - Login-Seite mit vorgeschaltetem Sprachformular und `name="signIn"`: gewählte Action und Felder müssen die von `signIn` sein (alle `<input>` mit `value`)
    - Seite mit `js-yo-main-content` und verstreuten Teilstrings (`captcha`, `ap/signin`, `otpcode`): `detect_auth_state` muss `None` liefern
    - Unbekannte Zwischenseite mit Cookies: Login darf nicht als Erfolg gelten, keine Sitzung, Zustand `unknown_page`
    - `ClientConnectionError`/`TimeoutError` bei Login und Abruf: Ergebnis muss `ProviderUnavailable` sein
    - Abruf mit gespeicherter Sitzung und `Set-Cookie`: rotierte Cookies müssen in `session_data` stehen; Request muss `User-Agent` enthalten
    - MFA- und CVF-Fixture: Feldmenge und Action passend zur Variante (MFA: `otpCode`, `rememberDevice`, `deviceId`; CVF: `code`, `action=code`)
    - Config-Flow bei CAPTCHA, HTTP-Fehler, abgelehnten Zugangsdaten: konkreter Fehlerschlüssel und Formular mit Eingabefeldern
  - DHL-Testfälle (Hypothesen H1 bis H5 aus dem Design):
    - H3: Refresh-Antwort ohne `id_token`: altes `id_token` muss erhalten bleiben
    - H4: Refresh mit `ClientConnectionError`, `TimeoutError`, HTTP 503: kein `ConfigEntryAuthFailed`, Sitzung unverändert
    - H1: Refresh-Request erfassen und Header/Body dokumentieren (beweist allein keine Ursache; Header darf ohne `client_secret` nicht gesetzt sein)
    - H2/H5: Round-Trip der Persistierung (Refresh, simulierter Folgefehler, neuer Coordinator) und Prüfung von `entry.data[CONF_TOKEN]`
  - Test auf UNFIXED Code ausführen
  - **ERWARTETES ERGEBNIS**: Test SCHLÄGT FEHL (korrekt, belegt den Fehler). Bei H1, H2, H5 kann der Test auch bestehen; das Ergebnis dokumentieren und die Hypothese entsprechend bewerten
  - Gegenbeispiele dokumentieren (z. B. falsche Action, `captcha` bei regulärer Seite, `id_token=None`)
  - Aufgabe als abgeschlossen markieren, wenn Test geschrieben, ausgeführt und Fehlschlag dokumentiert ist
  - _Requirements: 1.1, 1.2, 1.3, 1.4, 1.5, 1.6, 1.7, 1.8, 1.9, 1.10, 1.11_

- [x] 2. Preservation-Property-Tests schreiben (VOR dem Fix)
  - **Property 2: Preservation** - Amazon- und DHL-Verhalten außerhalb der Bug-Bedingung
  - **WICHTIG**: Observation-First-Methodik befolgen
  - Verhalten auf UNFIXED Code für Eingaben mit `NOT isBugCondition` beobachten und festhalten
  - Property-Based-Tests (z. B. mit `hypothesis`) für die beobachteten Muster schreiben:
    - Amazon: einfaches Login-Formular ohne Zwischenschritt führt zu Sitzung und Abruf (3.1)
    - Amazon: TOTP-Code nach RFC 6238 wird bei konfiguriertem Secret erzeugt und gesendet (3.2)
    - Amazon: echte CAPTCHA-Seite führt weiter zu `ProviderUnavailable` ohne Auto-Lösung (3.3)
    - Amazon: `parse_orders` liefert für bestehende Fixtures identische Ergebnisse (3.4); DHL-Parser und Registry unverändert (3.9)
    - Log- und Diagnostics-Maskierung: Passwort, OTP, Cookies, Tokens und HTML erscheinen nicht (3.5)
    - Alle Stores aus `amazon_stores` bilden gültige Basis-URLs (3.6)
    - DHL: `dhllogin://`-Code wird genau einmal eingelöst, danach sind Code und Verifier entfernt (3.7)
    - DHL: gültiges Access-Token führt zu keinem Refresh-Request (3.8)
    - DHL: `invalid_grant` beim Refresh löst weiter Reauth aus (3.10)
    - DHL: Geschäftskunden-Refresh mit `client_id` und `client_secret` funktioniert weiter (3.11)
    - Altes flaches Cookie-Format wird weiter gelesen (Migration)
  - Tests auf UNFIXED Code ausführen
  - **ERWARTETES ERGEBNIS**: Tests BESTEHEN (bestätigt das Basisverhalten, das erhalten bleiben muss)
  - Aufgabe als abgeschlossen markieren, wenn Tests geschrieben, ausgeführt und auf unfixed Code bestanden sind
  - _Requirements: 3.1, 3.2, 3.3, 3.4, 3.5, 3.6, 3.7, 3.8, 3.9, 3.10, 3.11_

- [ ] 3. Fix für Amazon-Verbindung und DHL-Sitzungspersistenz

  - [x] 3.1 Amazon-Parser: eindeutige Zustandserkennung (A2)
    - In `providers/amazon/parser.py` `detect_auth_state` mit Marker-Priorität umbauen: (1) `js-yo-main-content` → authentifiziert, (2) CAPTCHA nur bei `captcha-placeholder`, `validateCaptcha`, `cvf_captcha`, (3) Verifizierung nur bei strukturellen Markern (`auth-mfa`, `cvf`, `otpCode`), (4) `login_required` bei `auth-workflow` oder Formular `signIn`
    - Freie Teilstrings (`email`, `sms`, `telefon`, `captcha`) aus der Zustandsbestimmung entfernen
    - `detect_auth_challenge` rein beschreibend auf Basis von `detect_auth_state` belassen
    - _Bug_Condition: isBugCondition_Amazon(input) mit `js-yo-main-content` und `detect_auth_state != None`_
    - _Expected_Behavior: expectedBehaviorAmazon(result) aus Design (eindeutige Klassifikation)_
    - _Preservation: Preservation Requirements 3.3, 3.4 aus Design_
    - _Requirements: 1.2, 2.2, 3.3, 3.4_

  - [x] 3.2 Amazon-Auth: Formularauswahl, Erfolgserkennung, Fehlerbehandlung, MFA/CVF (A1, A3, A4, A5)
    - In `providers/amazon/auth.py` `_FormParser` auf alle Formulare erweitern (`name`, `id`, `action`, alle `<input>` mit `value`; `submit`, `button`, `image` ausnehmen)
    - Auswahl: `name="signIn"`, sonst Formular mit Passwort-/E-Mail-Feld, sonst erstes Formular mit `action`
    - Erfolg nur bei Marker `js-yo-main-content`; sonst `ProviderAuthError` mit `auth_stage="unknown_page"`, keine Sitzung speichern
    - `ClientError`/`ClientConnectionError` und `TimeoutError` in `async_ensure_session` und `_post_form` auf `ProviderUnavailable` abbilden; keine Zugangsdaten, Cookies oder HTML protokollieren
    - `_prepare_otp_form` nach Variante trennen (MFA: `otpCode`, `rememberDevice`, `deviceId`; CVF: `code`, `action=code` an `/ap/cvf/verify` bzw. Formular-Action); Action aus dem erkannten Formular ableiten
    - TOTP-Automatik und manuelles CAPTCHA unverändert lassen
    - _Bug_Condition: isBugCondition_Amazon(input) mit Mehrfachformular, unbekannter Zwischenseite, Netzwerkfehler oder MFA/CVF-Schritt_
    - _Expected_Behavior: expectedBehaviorAmazon(result) aus Design_
    - _Preservation: Preservation Requirements 3.1, 3.2, 3.3, 3.5 aus Design_
    - _Requirements: 1.1, 1.3, 1.4, 1.8, 2.1, 2.3, 2.4, 2.8, 3.1, 3.2, 3.3, 3.5_

  - [x] 3.3 Amazon-Sitzung und -Client: Cookies, User-Agent, Rotation (A6, A7, A8)
    - `AmazonSession` auf Cookie-Objekte (`name`, `value`, `domain`, `path`, `secure`) umstellen; altes flaches Format weiter lesen (Rückwärtskompatibilität)
    - Hilfsfunktion zur Übernahme in den Cookie-Jar der `ClientSession` statt manuellem `Cookie`-Header
    - In `providers/amazon/client.py` `AmazonClient.async_fetch` Header über `AmazonAuth._headers(base)` (inkl. `User-Agent`) senden
    - Nach erfolgreichem Abruf rotierte Cookies in `auth.session` übernehmen; Coordinator persistiert über `_persist_provider_session`
    - `except (ClientResponseError, ClientError, TimeoutError)` → `ProviderUnavailable`; 401/403 bleiben `ProviderAuthError`
    - Gemeinsame Auswertung für Erst- und Wiederholungsabruf in eine Hilfsmethode auslagern
    - _Bug_Condition: isBugCondition_Amazon(input) mit gespeicherter Sitzung, `Set-Cookie` und nicht persistierten Cookies_
    - _Expected_Behavior: expectedBehaviorAmazon(result) aus Design (User-Agent, volle Cookies, Rotation)_
    - _Preservation: Preservation Requirements 3.4, 3.6 aus Design_
    - _Requirements: 1.4, 1.6, 1.7, 2.4, 2.6, 2.7, 3.4, 3.6_

  - [x] 3.4 Config-Flow: konkrete Ursache und Wiederholung (A9, A10)
    - In `config_flow.py` `_async_amazon_login` (Zweige `ProviderAuthError`, `ProviderUnavailable`) Fehlerschlüssel über `auth_stage`/`auth_challenge` zuordnen
    - Neue Schlüssel in `strings.json` und `translations/de.json` ergänzen: `amazon_captcha_required`, `amazon_credentials_rejected`, `amazon_unavailable`, `amazon_unknown_page`
    - Statt `vol.Schema({})` das Formular mit Benutzername, Passwort, Store und optionalem TOTP-Secret erneut anzeigen, auch im Reauth-Pfad (`_show_amazon_reauth_form`)
    - `ClientError`/`TimeoutError` im Flow abfangen und auf `amazon_unavailable` abbilden
    - _Bug_Condition: isBugCondition_Amazon(input) mit `flowStep == "config_flow"` und CAPTCHA, HTTP-Fehler oder abgelehnten Zugangsdaten_
    - _Expected_Behavior: expectedBehaviorAmazon(result) aus Design (konkrete Ursache, Wiederholungsformular)_
    - _Preservation: Preservation Requirements 3.1, 3.3 aus Design_
    - _Requirements: 1.4, 1.5, 2.4, 2.5, 3.1, 3.3_

  - [x] 3.5 DHL-Refresh: ursachenunabhängige Fixes und Diagnose (D1, D2, D3)
    - In `providers/dhl/auth.py` `async_refresh`: `renewed.id_token = renewed.id_token or self.session.id_token` (D1, H3)
    - Fehlerklassifikation (D2, H4): `invalid_grant` → `ProviderAuthError`; HTTP 5xx, `ClientError`, `TimeoutError` → `ProviderUnavailable` mit unveränderter Sitzung; andere 400/401/403 ohne `invalid_grant` vorläufig als `ProviderUnavailable` mit maskiertem Log behandeln, bis H1 geklärt ist
    - Diagnose-Logging (D3) auf Debug-Ebene, nur Flags und Statuscodes: `refresh_status`, `oauth_error`, `id_token_in_response`, `refresh_token_rotated`, `token_present`, `expires_at_in_past`; keine Tokenwerte
    - Noch gültiges Access-Token weiter ohne Refresh verwenden
    - _Bug_Condition: isBugCondition_DHL(input) mit `SuccessWithoutIdToken` oder `TransientError`_
    - _Expected_Behavior: expectedBehaviorDHL(result) aus Design (id_token erhalten, kein Reauth bei transienten Fehlern)_
    - _Preservation: Preservation Requirements 3.8, 3.10, 3.11 aus Design_
    - _Requirements: 1.9, 1.10, 2.9, 2.10, 2.11, 3.8, 3.10, 3.11_

  - [x] 3.6 Coordinator: Schutz vor Überschreiben der Sitzung (D6)
    - In `coordinator.py` `_persist_provider_session` gespeicherte Sitzungsdaten nicht mit leeren Werten überschreiben (`access_token` und `refresh_token` fehlen)
    - Login-Code und Verifier erst entfernen, wenn eine Sitzung mit `access_token` erfolgreich gespeichert wurde (3.7 erhalten)
    - Transiente Refresh-Fehler als `UpdateFailed` melden, ohne Reauth und ohne Sitzungsverlust
    - _Bug_Condition: isBugCondition_DHL(input) mit `TransientError` und `reauthTriggered`_
    - _Expected_Behavior: expectedBehaviorDHL(result) aus Design_
    - _Preservation: Preservation Requirements 3.7, 3.10 aus Design_
    - _Requirements: 1.11, 2.11, 3.7, 3.10_

  - [x] 3.7 DHL-Hypothesen verifizieren (Voraussetzung für 3.8 bis 3.10)
    - Auswertung der Exploration aus Task 1 (H1, H2, H5) zusammen mit Debug-Logs aus Task 3.5 (D3)
    - Manueller Test: Home Assistant neu starten bei abgelaufenem Access-Token, maskierte Log-Flags auswerten (`refresh_status`, `oauth_error`, `token_present`, `refresh_token_present`, `expires_at_in_past`)
    - Optional H1-Gegenprobe: Refresh einmal mit und einmal ohne `Authorization`-Header gegen den Token-Endpunkt
    - Ergebnis je Hypothese (bestätigt, widerlegt, offen) festhalten; die Nutzerin bzw. den Nutzer um die Logs bitten, falls kein Live-Zugriff besteht
    - Nur bestätigte Hypothesen schalten die zugehörigen Aufgaben 3.8 bis 3.10 frei. Ist keine bestätigt, neu hypothetisieren und den Nutzer informieren
    - _Requirements: 1.9, 1.11, 2.9_

  - [x] 3.8 Bedingt: Refresh-Header an Referenz angleichen (D4, nur bei bestätigtem H1)
    - **Nur ausführen, wenn Task 3.7 H1 bestätigt**
    - `Authorization: Basic ...` nur senden, wenn `dhl_client_secret` nicht leer ist; Body bleibt `client_id`, `grant_type`, `refresh_token`
    - Nach Bestätigung die vorläufige Behandlung von 400/401/403 ohne `invalid_grant` aus 3.5 überprüfen und ggf. anpassen
    - Geschäftskunden-Zugang mit `client_id` und `client_secret` unverändert lassen
    - _Bug_Condition: isBugCondition_DHL(input) mit `Rejected_400_401_403_WithoutInvalidGrant`_
    - _Expected_Behavior: expectedBehaviorDHL(result) aus Design_
    - _Preservation: Preservation Requirement 3.11 aus Design_
    - _Requirements: 1.9, 2.9, 3.11_

  - [~] 3.9 Bedingt: Sofortige Persistierung nach Refresh (D5, nur bei bestätigtem H2)
    - **Nur ausführen, wenn Task 3.7 H2 bestätigt**
    - Nach erfolgreichem Refresh sofort in `entry.data[CONF_TOKEN]` schreiben (Callback oder Aufruf direkt nach `async_get_session`), nicht erst am Ende des Abrufs
    - Rotiertes Refresh-Token darf auch bei Folgefehler im Client nicht verloren gehen
    - _Bug_Condition: isBugCondition_DHL(input) mit rotiertem, nicht persistiertem Refresh-Token_
    - _Expected_Behavior: expectedBehaviorDHL(result) aus Design (rotiertes Refresh-Token persistiert)_
    - _Preservation: Preservation Requirements 3.7, 3.9 aus Design_
    - _Requirements: 1.11, 2.9, 3.7, 3.9_

  - [~] 3.10 Bedingt: Schreibzugriffe auf `entry.data` begrenzen (D7, nur bei bestätigtem H5)
    - **Nur ausführen, wenn Task 3.7 H5 bestätigt**
    - Persistierungspfade (Coordinator und Config-Flow-Reauth) so ändern, dass nur geänderte Schlüssel geschrieben werden und das Token nicht durch veraltete Kopien überschrieben wird
    - _Bug_Condition: isBugCondition_DHL(input) mit fehlendem oder veraltetem `token` beim Start_
    - _Expected_Behavior: expectedBehaviorDHL(result) aus Design_
    - _Preservation: Preservation Requirements 3.7, 3.10 aus Design_
    - _Requirements: 1.11, 2.9, 3.7, 3.10_

  - [~] 3.11 Verifizieren, dass der Bug-Condition-Explorationstest jetzt besteht
    - **Property 1: Expected Behavior** - Amazon-Login/-Abruf und DHL-Sitzungswiederherstellung
    - **WICHTIG**: Denselben Test aus Task 1 erneut ausführen, KEINEN neuen Test schreiben
    - Der Test aus Task 1 kodiert das erwartete Verhalten
    - Bei bestandenem Test ist das erwartete Verhalten erfüllt (für die in 3.7 nicht freigeschalteten Hypothesen ohne bedingte Fixes)
    - **ERWARTETES ERGEBNIS**: Test BESTEHT (bestätigt, dass der Fehler behoben ist)
    - _Requirements: 2.1, 2.2, 2.3, 2.4, 2.5, 2.6, 2.7, 2.8, 2.9, 2.10, 2.11_

  - [~] 3.12 Verifizieren, dass die Preservation-Tests weiterhin bestehen
    - **Property 2: Preservation** - Amazon- und DHL-Verhalten außerhalb der Bug-Bedingung
    - **WICHTIG**: Dieselben Tests aus Task 2 erneut ausführen, KEINE neuen Tests schreiben
    - Zusätzlich vorhandene Tests `tests/test_amazon_parser.py` und `tests/test_dhl_parser.py` ausführen
    - **ERWARTETES ERGEBNIS**: Tests BESTEHEN (bestätigt: keine Regressionen)
    - Prüfen, dass alle Tests nach dem Fix weiterhin bestehen

- [~] 4. Checkpoint - Sicherstellen, dass alle Tests bestehen
  - Alle Tests ausführen (`pytest tests`), bei Fragen den Nutzer einbeziehen
  - Ergebnis der DHL-Hypothesenprüfung (Task 3.7) und Status der bedingten Fixes 3.8 bis 3.10 zusammenfassen
  - `CHANGELOG.md` um die Änderungen ergänzen
