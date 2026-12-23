# Parcel Hub
*Formerly "Paket-Zentrale"; the integration domain changed from `paket_zentrale` to `parcel_hub`.*

[Changelog](CHANGELOG.md)

## English

### Development status

**This project is currently unfinished and not suitable for production use.** It is under active development. DHL and Amazon are currently implemented only on an experimental basis; complete live testing with real accounts, stable provider coverage, and a reliable update/migration strategy are still outstanding. Do not use this integration in a production Home Assistant environment.

### Current functionality

Version 0.1.0 contains the secure Home Assistant foundation:

- Config Flow and Options Flow
- one config entry per provider account
- persistent provider-independent parcel registry
- conservative deduplication
- English status text and entity attributes
- archiving of delivered parcels
- diagnostics without secrets
- isolated provider structure for DHL, Amazon, DPD, GLS, Hermes, and UPS

DHL and Amazon are currently the only actively developed providers. The other providers are not production-ready. 17TRACK and Mail and Packages are explicitly not part of this project. Tracking numbers are not accepted as a manual discovery source. Captchas are never bypassed, and TLS certificate verification is never disabled.

### Security

Never commit Home Assistant config entries, passwords, OTPs, cookies, tokens, or provider API keys to Git. Provider modules must use certificate verification, timeouts, bounded retries, redacted diagnostics, and explicit reauthentication.

This integration is not affiliated with or endorsed by DHL, Amazon, DPD, GLS, Hermes, or UPS.

### DHL browser login

The guided DHL login generates the PKCE verifier and authorization URL inside Home Assistant. Enter a valid DHL OAuth client ID from an authorized application, open the generated URL in a normal browser, complete the DHL login including SMS or e-mail verification, and paste the returned dhllogin://... URL into the next form. The PKCE verifier and one-time browser URL are removed from the config entry after a successful token exchange. No third-party DHL app credentials are bundled.

### DHL-Browseranmeldung

Die geführte DHL-Anmeldung erzeugt PKCE-Verifier und Anmelde-URL innerhalb von Home Assistant. Trage eine gültige DHL-OAuth-Client-ID aus einer autorisierten Anwendung ein, öffne die erzeugte URL in einem normalen Browser, schließe die DHL-Anmeldung einschließlich SMS- oder E-Mail-Bestätigung ab und füge die zurückgegebene dhllogin://... URL im nächsten Formular ein. PKCE-Verifier und einmalige Browser-URL werden nach erfolgreichem Token-Austausch aus dem Config-Eintrag entfernt. Es werden keine fremden DHL-App-Zugangsdaten mitgeliefert.

### Amazon

Amazon is implemented as a guarded private-web-session connector for configured EU stores, with amazon.de as the default. It supports username/password credentials and importing a session as JSON containing cookies. Order-history pages are parsed and order, item, shipment, and status data are normalized into the common parcel registry.

Amazon OTP/2SV and Captcha pages are detected. Captchas are never bypassed. An expired or challenged session requires reauthentication or importing a fresh session. Amazon's private HTML endpoints are not a stable public API and may change or restrict automated access. Use is subject to Amazon's terms and account security checks. No Amazon app keys or undocumented API credentials are included.

#### Unofficial Amazon interface and device registration

The experimental Amazon app login uses an **unofficial interface that Amazon does not document**. Parcel Hub presents itself to Amazon as a device of the Alexa app. This interface may change or stop working at any time without notice.

- **Sign-in:** The sign-in runs globally through `www.amazon.com`, even if you use another store such as amazon.de. The same account credentials apply. If the account uses two-step verification, the one-time code is requested in the setup flow.
- **Device registration:** During setup, Parcel Hub registers itself in your Amazon account as an app device named "Parcel Hub". The name is shown in the account only as far as Amazon allows it. Afterwards, the integration refreshes its session with the stored registration data instead of asking for your password again.
- **Terms of use:** Using this interface may violate Amazon's terms of use and may lead to restrictions on your Amazon account. No legal assessment has been made. Use it at your own risk.
- **Removing the device:** You can revoke the registration at any time in your Amazon account under Account → Devices (look for the device "Parcel Hub"). When you remove the Amazon entry from Parcel Hub, the integration tries to deregister the device. Amazon may refuse this, so check the device list afterwards and remove the device manually if it is still listed.
- **Alternative without device registration:** The browser cookie import (a session as JSON containing cookies, see above) does not register a device in your Amazon account. Use it if you do not want to accept the risks described here. The session has to be renewed regularly.

Passwords, one-time codes, tokens, and cookies are never written to the log. Log lines are masked.

#### Logging and event catalog

The Amazon provider logs through the standard logger `custom_components.parcel_hub.providers.amazon`. By default, only failures appear (one WARNING per failed step). To see every step, enable debug logging in `configuration.yaml`:

```yaml
logger:
  default: warning
  logs:
    custom_components.parcel_hub.providers.amazon: debug
```

Every line starts with `amazon` and contains `event=`, `step=`, `cid=` (correlation ID of one attempt) and `status=` (`ok`, `fail` or `info`). A step that runs without error writes one DEBUG line. A failed step writes the DEBUG line with `status=fail` and exactly one WARNING with `reason=`, `error_key=` and `trail=` (the sequence of steps so far, for example `10:ok,20:ok,31:fail`). Lines are masked: no passwords, one-time codes, tokens, cookies, e-mail addresses or digit runs of three or more digits. URLs appear only as host, path and query keys.

Common optional fields of every event: `reason`, `error_key`, `exc` (exception type only), `summary` (structure of an unexpected page, without values). Events with an HTTP request additionally carry `method`, `host`, `path`, `query_keys`, `http`, `class`, `dur`, `size`, `ctype`, `redirects`, `set_cookies`, `json_keys`. The sign-in form events (20, 30, 31, 40, 42, 43, 44, 46) also carry `form_path`, `form_query_keys`, `form_fields` and `req_fields` (names only).

| Event | Step | Meaning | Event-specific fields |
|-------|------|---------|-----------------------|
| `amazon_login_start` | 10 | Login attempt starts | `profile`, `stores`, `has_totp`, `flow` |
| `amazon_login_signin_page` | 20 | Sign-in page with app parameters loaded | `page`, `forms`, `req_headers`, `start_cookies`, `language`, `assoc_handle`, `query_values`, `code_challenge_len`, `client_id_len` |
| `amazon_login_email_submit` | 30 | E-mail sent | `page` |
| `amazon_login_password_submit` | 31 | Password sent | `page` |
| `amazon_login_device_select` | 40 | Verification method selected | `kind` |
| `amazon_login_otp_detect` | 41 | One-time code request detected | `otp_kind`, `method`, `delivery` |
| `amazon_login_otp_submit` | 42 | One-time code sent | `attempt`, `window`, `page` |
| `amazon_login_cvf_start` | 43 | Additional verification (CVF) started | `page` |
| `amazon_login_cvf_code` | 44 | CVF code sent | `page` |
| `amazon_login_approval_required` | 45 | Amazon asks to approve the sign-in in the app or by e-mail | `page`, `after_step`, `markers` |
| `amazon_login_approval_retry` | 46 | Continuation after the approval | `page`, `outcome` |
| `amazon_login_authcode` | 50 | Authorization code read from the redirect | `authcode`, `source` |
| `amazon_register` | 60 | Device registration | `cookies_in_response`, `token_keys` |
| `amazon_token_received` | 70 | Tokens received | `has_refresh`, `has_access`, `expires_class` |
| `amazon_token_refresh` | 80 | Access token refreshed | `rotated_refresh` |
| `amazon_cookie_exchange` | 90 | Token exchanged for shop cookies (one line per shop) | `store`, `variant`, `cookie_count`, `cookie_names` |
| `amazon_entry_created` | 94 | Config entry created | `stores` |
| `amazon_orders_fetch` | 95 | Order history fetched (one line per shop) | `store`, `auth_state`, `parcels` |
| `amazon_order_structure` | 96 | Masked structure of the order cards incl. detection sources per card (`title_source`, `tracking_source`, `delivery_source`, `window_source`, `status_marker`, `status_time_source`, product link counts `product_links`, `product_links_text`, `product_links_attr_only`, ID-free path patterns `link_patterns` (known Amazon path words stay readable, everything else is `*`), the most frequent class names with counts `class_counts` (at most 10), number of images with `alt` `img_alt_count`, shipment block markers `blocks`, and `digital_skipped` for skipped digital orders; debug mode only, WARNING level) | `store`, `cards`, `summary` |
| `amazon_tracking_structure` | 97 | Masked presence flags of the tracking page of at most 2 active cards per cycle (`tracking_url_source`, `url_pattern` where `*` appears as `_`, `http_class`, `body_size`, `auth_state`, `has_stops_text`, `stops_number_present`, `has_map_marker`, `script_json_keys`, `xhr_hints`, `class_counts`; debug mode and app login only, WARNING level) | `store`, `card_status`, `tracking_url_source`, `url_pattern`, `http_class`, `body_size`, `auth_state`, `has_stops_text`, `stops_number_present`, `has_map_marker`, `script_json_keys`, `xhr_hints`, `class_counts` |
| `amazon_deregister` | 98 | Device deregistered | `purpose` |
| `amazon_error_shown` | 99 | Error shown in the setup flow | `from_step`, `http`, `class` |

With debug logging enabled, the coordinator also writes one `Parcel Hub debug: … event=registry_merge` line per refresh. It contains counters only (`new`, `updated`, `unchanged`, `cleaned`, `duplicate_groups`, `max_group_size`, `identity_types`), no identities or IDs. It is not part of the Amazon event catalog.

Example DEBUG line (step 31, masked):

```
amazon event=amazon_login_password_submit step=31 cid=kbqtfmrx status=ok method=POST host=www.amazon.de path=/ap/signin query_keys=- http=OK class=2xx dur=0.6s size=3.1e4B ctype=text/html redirects=/ap/mfa set_cookies=session-id,ubid-acbde json_keys=- page=mfa
```

Example WARNING line (approval requested after the password):

```
amazon event=amazon_login_approval_required step=45 cid=kbqtfmrx status=fail reason=approval_alert error_key=amazon_approval_required after_step=31 page=approval_alert markers=both trail=10:ok,20:ok,30:ok,31:ok,45:fail
```

> Deutscher Text weiter unten. / German text below.

---

## Deutsch

### Entwicklungsstand

**Dieses Projekt ist aktuell unfertig und nicht zur produktiven Nutzung geeignet.** Es befindet sich in aktiver Entwicklung. DHL und Amazon sind derzeit nur experimentell implementiert; ein vollständiger Live-Test mit echten Konten, eine stabile Anbieterabdeckung und eine belastbare Update-/Migrationsstrategie stehen noch aus. Bitte nicht in einer produktiven Home-Assistant-Umgebung einsetzen.

### Aktueller Funktionsumfang

Version 0.1.0 enthält das sichere Grundgerüst der Home-Assistant-Integration:

- Config Flow und Options Flow
- ein Config-Eintrag pro Anbieter-Konto
- dauerhaftes, anbieterübergreifendes Paketregister
- vorsichtige Deduplizierung
- deutsche Status- und Entitätsattribute
- Archivierung zugestellter Sendungen
- Diagnoseinformationen ohne Geheimnisse
- getrennte Provider-Struktur für DHL, Amazon, DPD, GLS, Hermes und UPS

DHL und Amazon sind derzeit die einzigen aktiv entwickelten Anbieter. Die übrigen Anbieter sind noch nicht produktiv implementiert. 17TRACK und Mail and Packages sind ausdrücklich nicht Bestandteil dieses Projekts. Sendungsnummern werden nicht als manuelle Erkennungsquelle unterstützt. Captchas werden nicht umgangen und die TLS-Zertifikatsprüfung wird nicht deaktiviert.

### Sicherheit

Niemals Home-Assistant-Konfigurationseinträge, Passwörter, OTPs, Cookies, Tokens oder Anbieter-API-Schlüssel in Git committen. Anbieter-Module müssen Zertifikatsprüfung, Zeitlimits, begrenzte Wiederholungen, bereinigte Diagnoseinformationen und eine ausdrückliche erneute Anmeldung verwenden.

Die Integration ist nicht mit DHL, Amazon, DPD, GLS, Hermes oder UPS verbunden oder von diesen autorisiert.

### Amazon

Amazon ist als vorsichtiger Connector für private Web-Sitzungen der konfigurierten EU-Shops implementiert; Standard ist amazon.de. Unterstützt werden Benutzername/Passwort sowie der Import einer Sitzung als JSON mit Cookies. Bestellverlaufsseiten werden geparst und Bestell-, Artikel-, Sendungs- und Statusdaten in das gemeinsame Paketregister übernommen.

Amazon-OTP/2SV und Captchas werden erkannt. Captchas werden niemals umgangen. Bei einer abgelaufenen oder angeforderten Sitzung ist eine erneute Anmeldung oder der Import einer neuen Sitzung erforderlich. Amazon-interne HTML-Endpunkte sind keine stabile öffentliche API und können sich ändern oder automatisierten Zugriff einschränken. Die Nutzung unterliegt den Amazon-Nutzungsbedingungen und den Sicherheitsprüfungen des Kontos. Es werden keine Amazon-App-Schlüssel oder undokumentierten API-Zugangsdaten mitgeliefert.

#### Inoffizielle Amazon-Schnittstelle und Geräteregistrierung

Der experimentelle Amazon-App-Login verwendet eine **inoffizielle, von Amazon nicht dokumentierte Schnittstelle**. Paketzentrale gibt sich dabei gegenüber Amazon als Gerät der Alexa-App aus. Die Schnittstelle kann sich jederzeit ohne Vorankündigung ändern oder wegfallen.

- **Anmeldung:** Die Anmeldung läuft global über `www.amazon.com`, auch wenn du einen anderen Shop wie amazon.de nutzt. Es gelten dieselben Kontodaten. Bei aktivierter Bestätigung in zwei Schritten wird der Einmalcode im Einrichtungsdialog abgefragt.
- **Geräteregistrierung:** Bei der Einrichtung registriert sich Paketzentrale in deinem Amazon-Konto als App-Gerät mit dem Namen „Parcel Hub“. Der Name wird im Konto nur angezeigt, soweit Amazon dies zulässt. Danach erneuert die Integration ihre Sitzung mit den gespeicherten Registrierungsdaten, ohne erneut nach dem Passwort zu fragen.
- **Nutzungsbedingungen:** Die Nutzung kann gegen die Nutzungsbedingungen von Amazon verstoßen und zu Einschränkungen deines Amazon-Kontos führen. Eine rechtliche Bewertung liegt nicht vor. Die Nutzung erfolgt auf eigenes Risiko.
- **Gerät entfernen:** Du kannst die Registrierung jederzeit in deinem Amazon-Konto unter Konto → Geräte widerrufen (Gerät „Parcel Hub“). Wenn du den Amazon-Eintrag aus Paketzentrale entfernst, versucht die Integration, das Gerät zu deregistrieren. Amazon kann das ablehnen. Prüfe danach die Geräteliste und entferne das Gerät bei Bedarf manuell.
- **Alternative ohne Geräteregistrierung:** Der Browser-Cookie-Import (Sitzung als JSON mit Cookies, siehe oben) registriert kein Gerät in deinem Amazon-Konto. Nutze ihn, wenn du die hier beschriebenen Risiken nicht eingehen möchtest. Die Sitzung muss regelmäßig erneuert werden.

Passwörter, Einmalcodes, Tokens und Cookies werden nie ins Log geschrieben. Logzeilen sind maskiert.

#### Logging und Ereigniskatalog

Der Amazon-Provider schreibt über den Standard-Logger `custom_components.parcel_hub.providers.amazon`. Standardmäßig erscheinen nur Fehler (ein WARNING je fehlgeschlagenem Schritt). Um jeden Schritt zu sehen, das Debug-Logging in der `configuration.yaml` aktivieren:

```yaml
logger:
  default: warning
  logs:
    custom_components.parcel_hub.providers.amazon: debug
```

Jede Zeile beginnt mit `amazon` und enthält `event=`, `step=`, `cid=` (Korrelations-ID eines Versuchs) und `status=` (`ok`, `fail` oder `info`). Ein fehlerfreier Schritt schreibt eine DEBUG-Zeile. Ein fehlgeschlagener Schritt schreibt die DEBUG-Zeile mit `status=fail` und genau ein WARNING mit `reason=`, `error_key=` und `trail=` (bisherige Schrittfolge, zum Beispiel `10:ok,20:ok,31:fail`). Die Zeilen sind maskiert: keine Passwörter, Einmalcodes, Tokens, Cookies, E-Mail-Adressen oder Ziffernfolgen ab drei Ziffern. URLs erscheinen nur als Host, Pfad und Query-Schlüssel.

Gemeinsame optionale Felder aller Ereignisse: `reason`, `error_key`, `exc` (nur Ausnahmetyp), `summary` (Struktur einer unerwarteten Seite, ohne Werte). Ereignisse mit HTTP-Anfrage tragen zusätzlich `method`, `host`, `path`, `query_keys`, `http`, `class`, `dur`, `size`, `ctype`, `redirects`, `set_cookies`, `json_keys`. Die Ereignisse der Anmeldeformulare (20, 30, 31, 40, 42, 43, 44, 46) tragen außerdem `form_path`, `form_query_keys`, `form_fields` und `req_fields` (nur Namen).

| Ereignis | Schritt | Bedeutung | Ereignisspezifische Felder |
|----------|---------|-----------|----------------------------|
| `amazon_login_start` | 10 | Anmeldeversuch beginnt | `profile`, `stores`, `has_totp`, `flow` |
| `amazon_login_signin_page` | 20 | Anmeldeseite mit App-Parametern geladen | `page`, `forms`, `req_headers`, `start_cookies`, `language`, `assoc_handle`, `query_values`, `code_challenge_len`, `client_id_len` |
| `amazon_login_email_submit` | 30 | E-Mail gesendet | `page` |
| `amazon_login_password_submit` | 31 | Passwort gesendet | `page` |
| `amazon_login_device_select` | 40 | Bestätigungsmethode gewählt | `kind` |
| `amazon_login_otp_detect` | 41 | Einmalcode-Abfrage erkannt | `otp_kind`, `method`, `delivery` |
| `amazon_login_otp_submit` | 42 | Einmalcode gesendet | `attempt`, `window`, `page` |
| `amazon_login_cvf_start` | 43 | Zusätzliche Verifizierung (CVF) gestartet | `page` |
| `amazon_login_cvf_code` | 44 | CVF-Code gesendet | `page` |
| `amazon_login_approval_required` | 45 | Amazon verlangt die Freigabe der Anmeldung in der App oder per E-Mail | `page`, `after_step`, `markers` |
| `amazon_login_approval_retry` | 46 | Fortsetzung nach der Freigabe | `page`, `outcome` |
| `amazon_login_authcode` | 50 | Autorisierungscode aus der Weiterleitung gelesen | `authcode`, `source` |
| `amazon_register` | 60 | Geräteregistrierung | `cookies_in_response`, `token_keys` |
| `amazon_token_received` | 70 | Tokens erhalten | `has_refresh`, `has_access`, `expires_class` |
| `amazon_token_refresh` | 80 | Zugriffstoken erneuert | `rotated_refresh` |
| `amazon_cookie_exchange` | 90 | Token gegen Shop-Cookies getauscht (eine Zeile je Shop) | `store`, `variant`, `cookie_count`, `cookie_names` |
| `amazon_entry_created` | 94 | Config-Eintrag angelegt | `stores` |
| `amazon_orders_fetch` | 95 | Bestellverlauf abgerufen (eine Zeile je Shop) | `store`, `auth_state`, `parcels` |
| `amazon_order_structure` | 96 | Maskierte Struktur der Bestellkarten inkl. Erkennungsquellen je Karte (`title_source`, `tracking_source`, `delivery_source`, `window_source`, `status_marker`, `status_time_source`, Produktlink-Zähler `product_links`, `product_links_text`, `product_links_attr_only`, ID-freie Pfadmuster `link_patterns` (bekannte Amazon-Pfadwörter bleiben lesbar, alles andere ist `*`), häufigste Klassennamen mit Anzahl `class_counts` (höchstens 10), Anzahl der Bilder mit `alt` `img_alt_count`, Statusmarker je Sendungsblock `blocks` und `digital_skipped` für übersprungene digitale Bestellungen; nur Debug-Modus, WARNING-Ebene) | `store`, `cards`, `summary` |
| `amazon_tracking_structure` | 97 | Maskierte Präsenz-Merkmale der Tracking-Seite von höchstens 2 aktiven Karten je Zyklus (`tracking_url_source`, `url_pattern` mit `*` als `_`, `http_class`, `body_size`, `auth_state`, `has_stops_text`, `stops_number_present`, `has_map_marker`, `script_json_keys`, `xhr_hints`, `class_counts`; nur mit `debug_logging` und App-Login, Stufe WARNING) | `store`, `card_status`, `tracking_url_source`, `url_pattern`, `http_class`, `body_size`, `auth_state`, `has_stops_text`, `stops_number_present`, `has_map_marker`, `script_json_keys`, `xhr_hints`, `class_counts` |
| `amazon_deregister` | 98 | Gerät deregistriert | `purpose` |
| `amazon_error_shown` | 99 | Fehler im Einrichtungsdialog angezeigt | `from_step`, `http`, `class` |

Bei aktivem Debug-Logging schreibt der Koordinator je Abruf zusätzlich eine Zeile `Parcel Hub debug: … event=registry_merge`. Sie enthält nur Zähler (`new`, `updated`, `unchanged`, `cleaned`, `duplicate_groups`, `max_group_size`, `identity_types`), keine Identitäten oder IDs. Sie gehört nicht zum Amazon-Ereigniskatalog.

Beispiel einer DEBUG-Zeile (Schritt 31, maskiert):

```
amazon event=amazon_login_password_submit step=31 cid=kbqtfmrx status=ok method=POST host=www.amazon.de path=/ap/signin query_keys=- http=OK class=2xx dur=0.6s size=3.1e4B ctype=text/html redirects=/ap/mfa set_cookies=session-id,ubid-acbde json_keys=- page=mfa
```

Beispiel einer WARNING-Zeile (Freigabe nach dem Passwort verlangt):

```
amazon event=amazon_login_approval_required step=45 cid=kbqtfmrx status=fail reason=approval_alert error_key=amazon_approval_required after_step=31 page=approval_alert markers=both trail=10:ok,20:ok,30:ok,31:ok,45:fail
```
