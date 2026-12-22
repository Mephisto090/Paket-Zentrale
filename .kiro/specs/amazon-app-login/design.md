# Design Document: Amazon App-Login

## Overview

Der Amazon-Provider meldet sich heute über einen Nachbau von `/ap/signin` an (`providers/amazon/auth.py`). Der Login scheitert live nach dem OTP-POST an der Seite „Diese Website benötigt JavaScript“. Dieses Design ergänzt einen zweiten Anmeldeweg nach dem Vorbild der Amazon-Apps: Die Integration meldet sich einmalig per OAuth/OpenID-Seite mit Gerätekennung an, registriert sich als Gerät, speichert ein Refresh-Token und tauscht daraus bei Bedarf Website-Cookies je Shop. Der Bestellabruf (`AmazonClient`, `parse_orders`) bleibt unverändert.

Kernentscheidungen:

1. **Phase 0 zuerst.** Zwei Annahmen tragen den ganzen Nutzen und sind unbelegt: OP-3 (Der App-Weg trifft nicht dieselbe JS-Sperre) und OP-1 (getauschte Cookies schalten die Bestellübersicht frei). Ein Diagnose-Release prüft beides in einem einzigen Live-Versuch, bevor der Rest ausgebaut wird.
2. **Eigene, schlanke Implementierung statt Abhängigkeit.** Der Protokollablauf wird aus den Referenzen abgeleitet und neu geschrieben (Abschnitt „Abhängigkeit oder Eigenbau“). Kein Code wird kopiert.
3. **Einbindung über einen Adapter.** `AmazonClient` und `parse_orders` bleiben unverändert (bis auf eine Fehlerisolierung je Shop und einen optionalen Trace-Haken). Ein `AppAuthAdapter` liefert `AmazonClient` dieselbe Schnittstelle wie `AmazonAuth`.
4. **Logging als Teil des Entwurfs.** Ein fester Ereigniskatalog mit Schritt-Nummern, Korrelations-ID und zentraler Maskierung (`diagnostics_log.py`) macht einen Live-Versuch auswertbar (Anforderung 17).
5. **Rückwärtskompatibel.** Alte Einträge laufen unverändert weiter. Die Config-Entry-Version bleibt `1`, die `MINOR_VERSION` steigt auf `2`.

Kennzeichnung im Dokument: **[B]** belegt durch eine gelesene Quelle, **[U]** unbelegt (Annahme oder Hypothese, wird durch Phase 0 geklärt), **[D]** Design-Entscheidung ohne externe Quelle.

## Recherche der Referenzen

Gelesen wurden die Quelltexte am Stand der Recherche (`aioamazondevices` 18.4.0 auf `main`, in Home Assistant `dev` gepinnt auf 18.3.1). Es wurde nichts kopiert. Die Tabelle dient nur zur Ableitung.

### Quellen und Lizenzen

| Kürzel | Bibliothek | Lizenz | Nutzbar als |
|--------|-----------|--------|-------------|
| AAD | [aioamazondevices](https://github.com/chemelli74/aioamazondevices) (`login.py`, `http_wrapper.py`, `const/http.py`) | Apache-2.0 [B] (`pyproject.toml`, Dateikopf) | Referenz; Abhängigkeit technisch möglich, nicht empfohlen |
| ALP | [alexapy](https://gitlab.com/keatontaylor/alexapy) (`alexalogin.py`) | Apache-2.0 [B] (`LICENSE`) | Referenz |
| AUD | [audible](https://github.com/mkb79/Audible) (`login.py`, `register.py`, `auth.py`, `localization.py`) | AGPL-3.0 [B] (`LICENSE`) | Nur zum Lesen. Kein Code, keine Abhängigkeit (Copyleft, das Projekt steht unter MIT) |

### Protokollpunkte

| # | Punkt | Befund | Quelle | Status |
|---|-------|--------|--------|--------|
| R1 | Anmeldeseite: `GET https://www.amazon.<tld>/ap/signin` mit OpenID-Parametern (`openid.mode=checkid_setup`, `openid.claimed_id`/`openid.identity=identifier_select`, `openid.ns`, `openid.ns.pape`, `openid.pape.max_auth_age=0`, `accountStatusPolicy=P1`) | AAD und AUD verwenden diese Parameter. | AAD `_build_oauth_url`; AUD `build_oauth_url` | [B] |
| R2 | App-Kennung `openid.assoc_handle` und `pageId` | AAD: `amzn_dp_project_dee_ios` (beides). AUD: `amzn_audible_ios_<land>` und `amzn_audible_ios`. Der Wert gehört zur jeweiligen App. Ob ein Wert für ein anderes Konto-Merkmal nötig ist, ist offen. | AAD; AUD | [B] je App, [U] für unsere Identität |
| R3 | OAuth2-Erweiterung: `openid.ns.oa2`, `openid.oa2.response_type=code`, `openid.oa2.scope=device_auth_access`, `openid.oa2.client_id=device:<client_id>`, `openid.oa2.code_challenge`, `openid.oa2.code_challenge_method=S256` | Beide Bibliotheken. | AAD; AUD | [B] |
| R4a | Host der Anmeldeseite: AAD rief bis zur Änderung #885 (2026-06-16, Commit 5f3178ea) fest `https://www.amazon.com/ap/signin` für alle Länder auf (`urlencode`, Quelle `login.py` `_build_oauth_url`). Seit #885 nutzt AAD `www.amazon.<tld>` des Landes und erwartet bei `/ap/signin` einen 404 **nach** einer Weiterleitung (`http_wrapper._ignore_ap_signin_error`). Live-Befund alpha.2: `www.amazon.de/ap/signin` antwortet 404 ohne Weiterleitung. Umsetzung ab alpha.3: `StoreInfo.signin_host = www.amazon.com`. Offene Kandidaten, falls das nicht reicht: (1) Länderhost mit Weiterleitung auf `/ax/claim` (neuer Ablauf, Formular-Action relativ auflösen), (2) `en-US` vs. Länder-`language`, (3) yarl-Query-Kodierung (`:` und `/` unkodiert) statt `urlencode`, (4) Header `Accept-Encoding: gzip`, `Connection: keep-alive`, Cookies für `.amazon.com` und Landesdomain. | AAD `login.py`, Commit 5f3178ea | [B] Referenz, [U] Wirkung |
| R4 | `openid.return_to`: AAD nutzt `https://www.amazon.com/ap/maplanding` auch für andere Länder, AUD nutzt `https://www.amazon.<tld>/ap/maplanding`. | Der Code kommt als Query-Parameter `openid.oa2.authorization_code` in der Zielseite. | AAD; AUD `extract_code_from_url` | [B] |
| R5 | PKCE: `code_verifier` = base64url (ohne Padding) von 32 Zufallsbytes, `code_challenge` = base64url (ohne Padding) von SHA-256 des Verifiers | Beide Bibliotheken. | AAD `_create_*`; AUD `create_*` | [B] |
| R6 | `client_id` = Hex-Kodierung von `<seriennummer>#<geräte-typ>`. AAD: Seriennummer `uuid4().hex.upper()`, Typ `A2IVLV5VM2W81`. AUD: 40 Zeichen alphanumerisch, Typ `A2CZJZGLK2JJVM`. | Der Geräte-Typ gehört zur nachgeahmten App. | AAD; AUD | [B] |
| R7 | Start-Cookies `frc` (313 Zufallsbytes, base64 ohne Padding) und `map-md` (base64 eines JSON mit `app_identifier`, `device_registration_data`). Der Kommentar in beiden Quellen nennt den Zweck „CAPTCHA in den meisten Fällen verhindern“. AUD setzt zusätzlich `amzn-app-id`. | Beide Bibliotheken. | AAD `_build_init_cookies`; AUD `build_init_cookies` | [B] |
| R8 | AUD sendet beim Passwort-POST ein Feld `metadata1` (verschlüsselter Geräte-Fingerabdruck, `encrypt_metadata`). AAD sendet es nicht. | Dieses Feld ist der einzige bekannte Ersatz für einen JavaScript-Fingerabdruck. Die Wirkung für amazon.de ist nicht belegt. Es wird nicht implementiert (AGPL-Quelle, Umfang). | AUD `login`; AAD `_oauth_login` | [B] Existenz, [U] Wirkung |
| R9 | Formularablauf: E-Mail- und Passwortseite sind getrennt. Pro Seite werden alle `hidden`-Felder des Formulars `signIn` (ersatzweise erstes Formular) plus `email` bzw. `password` per POST an die `action` gesendet. Die Schleife bricht ab, wenn die Seite das Feld nicht anbietet. | AAD. AUD sendet E-Mail und Passwort in einem POST. Beide Varianten kommen vor. | AAD `_oauth_login`; AUD `login` | [B] |
| R10 | Erkennung auf der Seite: CAPTCHA über `img` mit `alt` „CAPTCHA“ (AUD) bzw. Formular `cvf-aamation-challenge-form` (AAD); MFA über Formular-ID `auth-mfa-form`/`verification-code-form` bzw. Eingabe `auth-mfa-otpcode`; Geräteauswahl über Formular `auth-select-device-form` (Knoten `div[data-a-input-name=otpDeviceContext]` mit Klasse `auth-TOTP`, `auth-SMS`, `auth-VOICE`); CVF über `div#cvf-page-content`; Freigabehinweis über `resend-approval-alert`/`resend-approval-form`; Fehlertexte in `auth-error-message-box`, `auth-warning-message-box`, `ap_error_page_message`. | AAD und AUD. | AAD; AUD | [B] |
| R11 | MFA-POST: alle `hidden`-Felder plus `otpCode`, `mfaSubmit=Submit`, `rememberDevice=false`. AAD verlangt eine MFA-Seite und bricht ohne sie ab (`expected OTP code entry`). AUD durchläuft MFA nur, wenn die Seite erscheint. | Konten ohne zweiten Faktor sind in AAD nicht vorgesehen, in AUD schon. | AAD `_login_mode_interactive_oauth`; AUD `login` | [B] |
| R12 | CVF (E-Mail/SMS-Code): zwei POSTs; im zweiten `action=code` und `code=<Code>`. | AUD. | AUD `login` | [B] |
| R13 | Ende des Logins: Der Code steht in der letzten oder einer Redirect-URL (`openid.oa2.authorization_code`). Die Zielseite `/ap/maplanding` antwortet 404; beide Bibliotheken tolerieren das und lesen die URL. | AAD `_ignore_ap_signin_error`; AUD (History-Suche) | [B] |
| R14 | Registrierung: `POST /auth/register` als JSON mit `requested_token_type` = `bearer`, `mac_dms`, `website_cookies`, `store_authentication_cookie`; `cookies` = `{website_cookies: [], domain: ".amazon.<tld>"}`; `registration_data` (`domain: "Device"`, `app_version`, `device_type`, `device_name`, `os_version`, `device_serial`, `device_model: "iPhone"`, `app_name`, `software_version: "1"`); `auth_data` (`client_id`, `authorization_code`, `code_verifier`, `code_algorithm: "SHA-256"`, `client_domain: "DeviceLegacy"`); `requested_extensions` = `device_info`, `customer_info`. AAD ergänzt `use_global_authentication: "true"` und `user_context_map: {frc: <frc-cookie>}`. | Host: AAD `https://api.amazon.com`, AUD `https://api.amazon.<tld>`. | AAD `_register_device`; AUD `register` | [B] |
| R15 | Gerätename als Vorlage mit Platzhaltern (`%FIRST_NAME%`, `%DUPE_STRATEGY_1ST%`). Ob Amazon einen frei gewählten Namen unverändert anzeigt, ist nicht belegt. | AAD, AUD. | AAD; AUD | [B] Vorlage, [U] Anzeige (OP-6) |
| R16 | Antwort der Registrierung: `response.success.tokens.bearer.{access_token, refresh_token, expires_in}`, `tokens.mac_dms.{adp_token, device_private_key}`, `tokens.website_cookies[]` (`Name`, `Value`), `tokens.store_authentication_cookie`, `extensions.device_info`, `extensions.customer_info` (mit `home_region`). Fehler: `response.error.message`. Cookie-Werte enthalten Anführungszeichen, die entfernt werden. | AAD, AUD. | AAD; AUD | [B] |
| R17 | Zugriffstoken erneuern: `POST /auth/token` (Formular) mit `source_token=<refresh_token>`, `source_token_type=refresh_token`, `requested_token_type=access_token`, `app_name`, `app_version`. Die Antwort enthält `access_token` und `expires_in` (60 Minuten laut AUD). Host: AAD `api.amazon.com`, AUD `api.amazon.<tld>`. | Ein neues `refresh_token` in der Antwort wird von keiner Bibliothek gelesen. | AAD `refresh_data`; AUD `refresh_access_token` | [B], Rotation [U] |
| R18 | Cookie-Tausch, Variante A: `POST https://www.amazon.<tld>/ap/exchangetoken/cookies` (Formular) mit `app_name`, `app_version`, `source_token`, `requested_token_type=auth_cookies`, `source_token_type=refresh_token`, `domain=".amazon.<tld>"` (ALP zusätzlich `di.sdk.version`, `package_name`, `platform` u. a.). Antwort: `response.tokens.cookies.<domain>[]` mit `Name`, `Value`, `Path`, `Secure`, `Expires`, `HttpOnly`. | ALP und AUD. | ALP `exchange_token_for_cookies`; AUD `refresh_website_cookies` | [B] |
| R19 | Cookie-Tausch, Variante B: `POST https://api.amazon.com/auth/token` mit `requested_token_type=auth_cookies` und `domain=www.amazon.<tld>` (plus App-Metadaten). Antwortstruktur wie Variante A. | AAD `refresh_data(auth_cookies)`. | AAD | [B] |
| R20 | Cookie-Verwendung: AAD setzt `session-token` aus `store_authentication_cookie` und `lc-acbit` (Sprache) zusätzlich zu den Website-Cookies und setzt sie für `.amazon.<tld>` und `.amazon.com`. | Ob für die Bestellübersicht nötig, ist offen. | AAD `_load_website_cookies` | [B] Vorgehen, [U] Nutzen für Bestellseite |
| R21 | Alle Bibliotheken nutzen die Cookies für andere Dienste (Alexa, Audible), nicht für `/gp/css/order-history`. | Aussage über die Bestellseite fehlt. | AAD, ALP, AUD | [U] (= OP-1) |
| R22 | Deregistrierung: `POST https://api.amazon.<tld>/auth/deregister`, JSON `{"deregister_all_existing_accounts": false}`, Header `x-amz-access-token`. | Nur AUD. In den gelesenen AAD-Dateien nicht gefunden. | AUD `deregister`, `build_access_token_header` | [B] AUD, [U] für amazon.de/unsere Identität (OP-5) |
| R23 | Shop-Zuordnung: AAD leitet Domain aus `https://www.amazon.<domain>` ab und die Sprache per Ländercode. AUD hat eine feste Tabelle mit Marketplace-IDs, aber nur für Audible-Märkte (de `AN7V1F1VY261K`, fr, it, es u. a.). Für `pl`, `se`, `nl`, `com.be` gibt es keine Einträge. Das AAD-Profil sendet keine Marketplace-ID. | Marketplace-IDs gehören zu Audible und werden hier nicht gebraucht. | AAD `country_specific_data`; AUD `localization.py` | [B] |
| R24 | Ein Refresh-Token für mehrere Shops: AUD trennt die Parameter `domain` (API-Host) und `cookies_domain` (Geltungsbereich der Cookies). AAD wechselt bei Konten mit anderer Heimat-Region die Domain. Ob ein `.de`-Token Cookies für `.fr` liefert, ist nicht belegt. | Nur die Signatur deutet es an. | AUD `refresh_website_cookies` | [U] (= OP-2) |
| R25 | Wiederholungen: AAD wiederholt bei 429, 500 und 503 nach 0, 2 und 5 Sekunden. | Dieses Design wiederholt nicht (Anforderung 16.3). | AAD `session_request` | [B] |

### Abhängigkeit oder Eigenbau (OP-8)

| Kriterium | `aioamazondevices` als Abhängigkeit | Eigenbau (gewählt) |
|-----------|--------------------------------------|--------------------|
| Lizenz | Apache-2.0, mit MIT vereinbar | nicht relevant |
| Vorhandensein | In Home Assistant Core für „Alexa Devices“ gepinnt (18.3.1 auf `dev`). Ein Custom Component muss die Version selbst in `manifest.json` nennen und kann mit anderen Integrationen kollidieren. | keine neue Abhängigkeit (`requirements: []`) |
| Python/Pakete | `requires-python >=3.13`, `aiohttp >=3.14.5`, `httpx[http2]`, `beautifulsoup4`, `langcodes`, `meteorjson`, `anyio` | nur `aiohttp` und Standardbibliothek (HTML-Parser sind schon vorhanden) |
| Passung zur Aufgabe | Die Klasse `AmazonLogin` registriert zusätzlich Alexa-Fähigkeiten, sucht den Alexa-Host und bricht ohne MFA-Seite ab (R11). Es gibt keinen öffentlichen Zugriff auf Cookie-Tausch je Shop und keine Deregistrierung (R22). | genau die benötigten Schritte |
| Kontrolle über Logging/Maskierung | Eigenes Logging der Bibliothek (`scrub_fields`), kein Einfluss auf Ereigniskatalog und Zeilenformat | volle Kontrolle (Anforderung 17) |
| Wartung | Aktiv, aber API intern und häufig geändert (Hauptversion 18) | Pflegeaufwand beim Projekt |
| Risiko Pin-Konflikt | hoch (Home-Assistant-Versionsvorgaben, Python 3.13) | keines |

**Entscheidung [D]:** Eigenbau, orientiert am Ablauf von AAD (Apache-2.0, aktiv gepflegt, in HA im Einsatz). Falls Phase 0 zeigt, dass die Bibliothek den Login erfolgreich ausführt, wo der Eigenbau scheitert, wird die Entscheidung neu bewertet (Abschnitt „Offene Punkte“). Für AUD gilt: nur Lesen.

## Phase 0: Prototyp als Diagnose-Release

**Zweck.** Beantwortet OP-3 und OP-1 sowie Teile von OP-2, OP-5, OP-6, OP-7 mit **einem** Live-Versuch, bevor Reauth-Logik, Migration und Deregistrierung gebaut werden.

**Form.** Ein Vorab-Release der Integration. Der Code ist kein Wegwerfcode: `app_auth.py` und `diagnostics_log.py` entstehen in ihrer endgültigen Form. Zusätzlich gibt es eine Konstante `PROBE_MODE = True`. Sie schaltet nur zusätzliche Probe-Schritte frei (Varianten B und C des Cookie-Tauschs, zweite Bestell-URL, Probe mit absichtlich ungültigem Token). Im Endrelease wird `PROBE_MODE` entfernt.

**Vorbereitung für den Nutzer.** Vor dem Versuch Debug-Protokollierung der Integration einschalten, weil ein fehlgeschlagener Config-Flow keinen Eintrag und damit keinen Diagnose-Download hat:

```yaml
logger:
  logs:
    custom_components.paket_zentrale.providers.amazon: debug
```

Die WARNING-Zeile bei einem Fehler enthält zusätzlich eine kompakte Schrittfolge (`trail=`), sodass auch ohne Debug-Stufe erkennbar ist, bis zu welchem Schritt der Ablauf kam.

### Ablauf des Versuchs

| Schritt | Ereignis (Nr.) | Ziel | Befund für |
|---------|----------------|------|-----------|
| P0-1 | `amazon_login_signin_page` (20) | Anmeldeseite mit App-Parametern laden und klassifizieren | OP-3 (JS-Sperre schon hier?) |
| P0-2 | `amazon_login_email_submit` (30), `amazon_login_password_submit` (31) | Zugangsdaten senden | OP-3 (Sperre nach Passwort?) |
| P0-3 | `amazon_login_otp_detect`/`device_select`/`otp_submit` (40 bis 42) | TOTP automatisch senden | OP-3 (Sperre nach OTP, so wie beim Web-Login?) |
| P0-4 | `amazon_login_authcode` (50) | Code aus der Redirect-URL lesen | OP-3 erfüllt |
| P0-5 | `amazon_register` (60), `amazon_token_received` (70) | Registrierung, Refresh-Token | OP-2 (globaler Host), OP-6 (Gerätename im Konto prüft der Nutzer von Hand), OP-7 (`expires_in`) |
| P0-6 | `amazon_token_refresh` (80) | Zugriffstoken erneuern | Refresh-Token gültig; Rotation sichtbar (nur Schlüsselnamen) |
| P0-7 | `amazon_cookie_exchange` (90), `amazon_probe_cookie_exchange_b` (91), `amazon_probe_cookies_from_register` (92) je konfiguriertem Shop | Varianten A (R18), B (R19) und C (Cookies aus der Registrierung samt `session-token`, R16/R20) | OP-2 (Zweit-Shops), OP-1 |
| P0-8 | `amazon_orders_fetch` (95), `amazon_probe_orders_alt_url` (96) | Bestellseite je Variante mit `ORDER_HISTORY` und mit `/gp/your-account/order-history` abrufen, `detect_auth_state` und `parse_orders` (nur Anzahl) | OP-1 |
| P0-9 | `amazon_probe_invalid_token` (97) | Austausch und Refresh einmal mit absichtlich ungültigem Token, nur Status und Fehlercodes protokollieren | Form der Zurückweisung (Grundlage für Anforderung 5.5/6.1) |
| P0-10 | `amazon_deregister` (98) | Falls kein Eintrag angelegt wird: Registrierung wieder entfernen | OP-5, Anforderung 3.3 |

Der Eintrag wird angelegt, wenn mindestens eine Kombination aus Variante und URL die Bestellseite liefert. Andernfalls bricht der Flow mit dem passenden Ursachenschlüssel ab, räumt die Registrierung auf und bietet den Browser-Cookie-Import an.

### Abbruch- und Weiter-Kriterien

| Befund | Kriterium | Entscheidung |
|--------|-----------|--------------|
| OP-3 | Schritte 20 bis 50 ohne `js_wall`, Code vorhanden | **Weiter.** |
| OP-3 | `js_wall` in Schritt 20 | Die Sperre hängt an Anfrage-Merkmalen (Header, Cookies, Parameter), nicht am Konto. **Stopp**, Rückmeldung an den Nutzer. Erst nach Freigabe ein Phase-0b-Versuch mit abgeänderter Identität (zweites Profil nach AUD/R2, R6, R8). |
| OP-3 | `js_wall` in Schritt 31 oder 42 | Die Sperre hängt am Fingerabdruck der Formular-POSTs (R8). **Stopp**, Rückmeldung. Phase 0b nur nach Freigabe. |
| OP-3 | `captcha` | Kein Abbruch der Spec. Der Fallback greift (Anforderung 7.3). **Ein** weiterer Versuch frühestens nach 24 Stunden. Tritt CAPTCHA wieder auf: Stopp. |
| OP-3 | `credentials_rejected` oder `otp_rejected` | Kein Befund zu OP-3. Eingaben prüfen und den Versuch einmal wiederholen. |
| OP-1 | Mindestens eine Kombination liefert `js-yo-main-content` und `parse_orders` ohne Fehler | **Weiter.** Variante und URL für die Umsetzung festlegen. Eine leere Bestellliste mit gültiger Seite gilt als Erfolg. |
| OP-1 | Nur die alternative URL funktioniert und `parse_orders` findet nichts | Anforderung 4.5/14.1 (unveränderter Parser) kollidiert. **Rückfrage** an den Nutzer. |
| OP-1 | Alle Kombinationen liefern `login_required` | Der App-Weg bringt für den Bestellabruf keinen Nutzen. **Stopp.** Spec zurück an den Nutzer. Browser-Import bleibt. |
| OP-2 | Cookies für einen Zweit-Shop scheitern, für den Erst-Shop nicht | **Weiter.** Zusätzliche Registrierungen je Shop (Anforderung 13.4) werden Teil der Umsetzung. |
| OP-5 | Deregistrierung liefert Erfolg | Anforderung 11 aktiv. Sonst im Config-Flow-Abschluss darauf hinweisen, dass das Gerät von Hand zu entfernen ist. |
| OP-3/OP-12 | `approval_alert` (Schritt 45) | Kein Befund zu OP-3. Der Nutzer bestätigt in der Amazon-App oder per E-Mail-Link und klickt auf OK (Schritt 46). Ein neuer Login-Versuch ist dafür nicht nötig. Ergebnis von Schritt 46 in OP-15 eintragen. |
| Konto | Amazon meldet Sicherheitsereignis, E-Mail oder Sperrhinweis nach dem Versuch | **Stopp**, keine weiteren Versuche (OP-4, OP-9). |

Das Ergebnis wird im Dokument „Offene Punkte“ nachgetragen. Erst danach beginnt die vollständige Umsetzung (Phase 1).

### Ergebnis Phase 0 (Live-Versuch)

**Rahmen.** Version 0.2.0-alpha.5, Shop amazon.de, Konto mit TOTP, ein Versuch. Quelle ist das maskierte Live-Log. **Entscheidung des Nutzers: WEITER.** Begründung: Kein `js_wall`, kein CAPTCHA, kein Freigabehinweis; die Bestellseite liefert mit getauschten Cookies Pakete.

| Schritt (Nr.) | Befund |
|---------------|--------|
| Login (20 bis 50) | Anmeldung über `www.amazon.com/ax/claim` (globale Anmeldung): E-Mail-Seite, Passwortseite (`/ap/signin`), `/ap/mfa` (Felder `otpCode`, `deviceId`, `rememberDevice`). Der automatisch erzeugte TOTP des aktuellen Fensters wurde akzeptiert. Redirect auf `/ap/maplanding` (HTTP 404, Code in der URL) liefert den `authorization_code` (Schritt 50). |
| Register (60) | `api.amazon.com/auth/register` mit 2xx. `token_keys` = `website_cookies`, `store_authentication_cookie`, `mac_dms`, `bearer`, `website_cookies_ttl`; `cookies_in_response` = 5. |
| Token (70) | `has_refresh` und `has_access` vorhanden, `expires_class` = short. |
| Cookie-Tausch A (90) | `POST www.amazon.de/ap/exchangetoken/cookies` mit 2xx. `json_keys` = `secureSessionToken`, `response`, `request_id`. Sechs Cookies: `session-id`, `ubid-acbde`, `session-token`, `x-acbde`, `at-acbde`, `sess-at-acbde`. |
| Cookie-Tausch B (91) | Über `api.amazon.com/auth/token` mit 2xx und denselben sechs Cookies. |
| Registrierungs-Cookies (92) | `session-id`, `ubid-acbde`, `x-acbde`, `at-acbde`, `sess-at-acbde`, `session-token`, `lc-acbit`. Die Bestellseite mit **nur** diesen Cookies liefert `login_required` (nicht ausreichend). |
| Bestellseite (95) | `/gp/css/order-history`: `auth_state` = authenticated, `parcels` = 6. |
| Alternative URL (96) | `/gp/your-account/order-history`: ebenfalls authenticated, `parcels` = 6. |
| Ungültiger Token (97) | `POST exchangetoken/cookies` liefert 400 Bad_Request mit `error_codes` = `InvalidToken`. |
| Gesamtergebnis (93, 94) | `combos` = 6, `ok_count` = 4, `winner` = A, `alt_url` = false. Eintrag angelegt (94). Folgeabruf im Coordinator: 6 Pakete, success. |

**Folgerungen für die Umsetzung.**
- Gewählt wird Variante A (Cookie-Tausch über `www.amazon.<tld>/ap/exchangetoken/cookies`) mit der Standard-URL `/gp/css/order-history`. Die alternative URL ist nicht nötig.
- Die Cookies aus der Registrierung genügen allein nicht. Der Austausch ist Pflicht.
- Task 15.2: `PERMANENT_CODES` enthält `InvalidToken`. Er gilt nur für Refresh und Austausch bei HTTP 400, 401 oder 403 mit genau diesem Code.
- Bereits im Code umgesetzte Abweichungen vom ursprünglichen Entwurf: Anmeldung auf `www.amazon.com`, neuer `/ax/claim`-Ablauf, Auth-Code wird vor der Statusprüfung ausgewertet (die Redirect-Seite `/ap/maplanding` liefert 404).
- Nicht geprüft in diesem Lauf: Zweit-Shops (OP-2), Deregistrierung (OP-5, Schritt 98 läuft nur ohne angelegten Eintrag), Lebensdauer des Refresh-Tokens (OP-7), Schritt 80 (Rotation) ist hier nicht berichtet.

## Architecture

### Überblick

```mermaid
flowchart LR
    CF[config_flow.py] --> AA[app_auth.py<br/>AppAuthClient]
    CF --> DL[diagnostics_log.py<br/>LoginTrace]
    AA --> DL
    AA --> AM[app_models.py<br/>AppState, Migration]
    AA --> AE[app_errors.py<br/>Reason, Klassifikation]
    CO[coordinator.py] --> PR[provider.py<br/>AmazonProvider]
    PR -->|auth_method=app| AS[app_session.py<br/>AppAuthAdapter]
    PR -->|sonst| LA[auth.py<br/>AmazonAuth Legacy]
    AS --> AA
    AS --> AM
    PR --> CL[client.py<br/>AmazonClient]
    CL --> PA[parser.py<br/>parse_orders]
    CL -->|Adapter oder AmazonAuth| AS
    DG[diagnostics.py] --> AM
    DG --> DL
    IN[__init__.py<br/>async_remove_entry] --> AA
```

### Neue und geänderte Module

| Datei | Status | Aufgabe |
|-------|--------|---------|
| `providers/amazon/app_models.py` | neu | Datenmodelle (`AppRegistration`, `CookieRecord`, `ShopCookies`, `AppState`), Shop-Tabelle, Gerätename, Migration `migrate_legacy_data`. Reine Funktionen, keine I/O. |
| `providers/amazon/app_errors.py` | neu | `Reason`, `AppAuthFailure`, Klassifikation von Status/Fehlercode/Seite, Zuordnung zu Fehlerschlüsseln, Strike-Zähler für Zurückweisungen. |
| `providers/amazon/diagnostics_log.py` | neu | Ereigniskatalog, `LoginTrace`, Maskierung, URL- und Antwortzusammenfassungen, Zahlenformate. |
| `providers/amazon/app_auth.py` | neu | Protokoll: OAuth-URL, PKCE, Seitenklassifikation, Login-Zustandsautomat, Registrierung, Token-Refresh, Cookie-Tausch, Deregistrierung. Wiederverwendet `_FormParser`, `_HiddenParser`, `_page_info` aus `auth.py`. |
| `providers/amazon/app_session.py` | neu | `AppAuthAdapter`: Lebenszyklus (Cookies je Shop, Tausch je Zyklus höchstens einmal, Persistenz-Zustand). Stellt `AmazonClient` die Schnittstelle von `AmazonAuth` bereit. |
| `providers/amazon/provider.py` | geändert | Wahl nach `auth_method`; Eigenschaft `app_state` für den Coordinator. Legacy-Pfad ohne Zugangsdaten (kein stiller Web-Re-Login, siehe „Lebenszyklus“). |
| `providers/amazon/client.py` | geändert (klein) | Optionaler Trace-Haken für Schritt 95; Fehlerisolierung je Shop, nur wenn der Adapter sie anfordert (`isolate_store_errors`). `ORDER_HISTORY` und Parser bleiben. |
| `config_flow.py` | geändert | App-Login-Ablauf, Fehlerabbildung, Reauth, Abschlussschritt, `MINOR_VERSION = 2`. |
| `__init__.py` | geändert | `async_migrate_entry`, `async_remove_entry` (Deregistrierung), Update-Listener lädt nur bei Änderung der Optionen neu. |
| `coordinator.py` | geändert (klein) | Persistenz von `app_state`; Abbildung der Fehlerklassen (ProviderAuthError nur bei dauerhafter Zurückweisung). |
| `diagnostics.py` | geändert | Abschnitt `amazon_app` ohne Werte, Login-Verlauf. |
| `strings.json`, `translations/de.json` | geändert | Neue Fehlerschlüssel, Abschlussschritt. |
| `README.md` | geändert | Ereigniskatalog (Anforderung 17.17) und Abschnitt „Inoffizielle Amazon-Schnittstelle und Geräteregistrierung“ (Anforderung 18, OP-4). |

`auth.py` (Web_Login), `parser.py` und `amazon_flow.py` (TOTP-Erzeugung) bleiben fachlich unverändert.

### Ablauf des App-Logins

```mermaid
sequenceDiagram
    participant U as Nutzer
    participant F as Config-Flow
    participant A as AppAuthClient
    participant Z as Amazon
    U->>F: E-Mail, Passwort, TOTP-Secret, Shops
    F->>F: TOTP-Secret prüfen (kein Netz)
    F->>A: start_login()
    A->>Z: GET /ap/signin (OAuth, PKCE, frc, map-md) [20]
    Z-->>A: Formular
    A->>Z: POST E-Mail [30], POST Passwort [31]
    Z-->>A: MFA-Seite oder Geräteauswahl
    A->>Z: POST Geräteauswahl [40] (optional)
    A->>Z: POST otpCode [42] (TOTP automatisch)
    Z-->>A: Redirect mit authorization_code
    A->>Z: POST /auth/register [60]
    Z-->>A: refresh_token, access_token, website_cookies
    loop je Shop
        A->>Z: Cookie-Tausch [90]
        A->>Z: GET Bestellübersicht [95] (nur Flow-Prüfung)
    end
    A-->>F: AppState
    F->>U: Abschlussschritt mit Gerätename
    F->>F: Config_Entry anlegen
```

Ohne TOTP-Secret oder bei CVF liefert `start_login()` den Zustand `NeedOtp`. Der Flow zeigt das OTP-Formular und ruft danach `submit_otp()` auf. Die laufende Anmeldung wird fortgesetzt, ohne bei Schritt 20 neu zu beginnen (Anforderung 2.4).

## Components and Interfaces

### `app_models.py`

```python
AUTH_METHOD_APP = "app"
AUTH_METHOD_WEB_LEGACY = "web_legacy"
AUTH_METHOD_BROWSER = "browser_cookies"
APP_STATE_VERSION = 1

@dataclass(frozen=True, slots=True)
class StoreInfo:
    store: str          # "amazon.de"
    domain: str         # ".amazon.de"
    host: str           # "www.amazon.de"
    language: str       # "de-DE"

STORES: dict[str, StoreInfo]            # neun Shops aus amazon_stores
def normalize_stores(value: str) -> list[str]   # wie AmazonProvider._stores, ohne "www."

def build_device_name(account_name: str, *, multiple_entries: bool) -> str
def migrate_legacy_data(data: Mapping[str, Any]) -> dict[str, Any]
```

`StoreInfo.language` ist eine [D]-Tabelle (de-DE, de-AT, fr-FR, it-IT, es-ES, nl-NL, pl-PL, sv-SE, nl-BE). Die Sprache wird nur für `Accept-Language` und den Cookie `lc-acbit` benutzt. Eine Marketplace-ID ist nicht Teil des Profils (R23).

### `app_errors.py`

```python
class Reason(StrEnum):
    CREDENTIALS_REJECTED, OTP_REJECTED, CAPTCHA, JS_WALL, APPROVAL_ALERT,
    UNKNOWN_PAGE, UNAVAILABLE, RATE_LIMITED, REGISTRATION_FAILED,
    TOKEN_REJECTED, EXCHANGE_INSUFFICIENT, TOTP_SECRET_INVALID, UNKNOWN_ERROR

class AppAuthFailure(Exception):
    reason: Reason
    step: int
    http_status: int | None
    @property
    def error_key(self) -> str: ...      # Abbildung siehe „Error Handling“
    @property
    def permanent(self) -> bool: ...     # nur TOKEN_REJECTED

def classify_response(context: Literal["login","register","refresh","exchange","orders"],
                      status: int | None, content_type: str, error_code: str | None,
                      page_class: str | None) -> Reason | None
class RejectionTracker:       # Strike-Zähler, siehe „Lebenszyklus“
    def record(self, rejected: bool) -> bool   # True = dauerhaft zurückgewiesen
```

`classify_response` ist eine totale, deterministische Funktion (Eigenschaft 8).

### `diagnostics_log.py`

```python
LOGGER = logging.getLogger("custom_components.paket_zentrale.providers.amazon")
EVENTS: dict[str, EventSpec]    # Name -> Schritt-Nummer, HTTP ja/nein, erlaubte Felder
def new_correlation_id() -> str                    # 8 Kleinbuchstaben, keine Ziffern
def mask_text(text: str, secrets: Iterable[str] = ()) -> str
def safe_url(url: str) -> SafeUrl                  # host, path, query_keys
def fmt_status(code: int) -> str                   # "OK", "Found", "Forbidden" ...
def fmt_seconds(value: float) -> str               # "0.4s", ab 100 s ">99s"
def fmt_size(num_bytes: int) -> str                # "48B", "4.8e4B", ab 1e10 ">9.9e9B"
def fmt_count(n: int) -> str                       # "7", "99+"
def summarize_html(html: str) -> dict[str, object] # Anforderung 17.5
def summarize_json(data: object) -> dict[str, object]  # Anforderung 17.6

class LoginTrace:
    cid: str
    history: deque[HistoryItem]                    # maxlen=50
    def register_secret(self, value: str | None) -> None
    def event(self, name: str, status: str = "ok", **fields: object) -> None   # DEBUG
    def failure(self, name: str, reason: Reason, **fields: object) -> None     # DEBUG + genau ein WARNING
    def http(self, name: str, request: ..., response: ..., body: ...) -> None
    def trail(self) -> str                         # "10:ok,20:ok,31:fail"
```

### `app_auth.py`

```python
@dataclass
class PendingMfa:               # nur im Speicher des Flows, nie in entry.data
    kind: Literal["mfa", "cvf", "device_select", "approval"]
    post_url: str; referer: str; form: dict[str, str]
    cookies: dict[str, str]; code_verifier: str; serial: str
    delivery: Literal["totp", "sms", "voice", "email", "unknown"]

@dataclass
class LoginOutcome:
    state: AppState | None          # gesetzt bei Erfolg
    pending: PendingMfa | None      # gesetzt bei NeedOtp und bei NeedApproval (kind="approval")
    rejected: bool = False          # letzter OTP wurde abgelehnt
    approval_required: bool = False # Freigabehinweis erkannt (Reason.APPROVAL_ALERT, OP-12)

class AppAuthClient:
    def __init__(self, http: ClientSession, store: str, trace: LoginTrace, *, probe: bool = False): ...
    async def start_login(self, email: str, password: str, totp_secret: str | None,
                          device_name: str) -> LoginOutcome
    async def submit_otp(self, pending: PendingMfa, code: str, *, window: str = "manual") -> LoginOutcome
    async def resume_after_approval(self, pending: PendingMfa) -> LoginOutcome   # Schritt 46, siehe „Freigabehinweis“
    async def register(self, authorization_code: str, code_verifier: str, serial: str,
                       device_name: str) -> AppRegistration
    async def refresh_access_token(self, reg: AppRegistration) -> AppRegistration
    async def exchange_cookies(self, reg: AppRegistration, store: str, *, variant: str = "A") -> ShopCookies
    async def deregister(self, reg: AppRegistration) -> None

def build_oauth_url(store: StoreInfo, serial: str, code_verifier: str, language: str) -> str
def create_code_verifier() -> str
def code_challenge(verifier: str) -> str
def build_client_id(serial: str) -> str            # hex(serial + "#" + DEVICE_TYPE)
def adjacent_window_code(secret: str, now: float) -> str
def is_allowed_url(url: str) -> bool               # https und Host in Allowlist
def classify_login_page(html: str, url: str) -> PageClass
```

Seitenklassen (`PageClass`): `email_form`, `password_form`, `device_select`, `mfa`, `cvf`, `captcha`, `js_wall`, `approval_alert`, `code_redirect`, `error_message`, `unknown`. Die Regeln stützen sich auf R10 und, für `js_wall`, auf die live beobachtete Seite (`auth-js-alert-box`, kein Formular, Hinweis „benötigt JavaScript“, [B] durch die Anforderungen). Jede Klassifikation protokolliert die strukturelle Zusammenfassung nur, wenn die Klasse nicht dem Schritt entspricht (Anforderung 17.4).

### Freigabehinweis (OP-12, entschieden)

**Erkennung [B R10].** Die Seitenklasse `approval_alert` gilt, wenn die Seite ein Element mit der ID `resend-approval-alert` oder ein Formular mit der ID `resend-approval-form` enthält und kein CAPTCHA-Merkmal vorliegt. Die Reihenfolge der Klassen ist fest: `captcha` vor `approval_alert` vor `js_wall` vor `unknown`. Die Erkennung läuft nach jedem POST der Schritte 30, 31, 40, 42 und 44 und nach jedem Abruf in Schritt 46. Weitere Merkmale (z. B. ein bestimmter Pfad der Freigabeseite) sind nicht belegt **[U]** und werden erst nach einer Beobachtung ergänzt. Die strukturelle Zusammenfassung (Anforderung 17.4) liefert dafür die Daten.

**Ablauf.**

1. Die Klasse tritt auf. Der Client legt eine `PendingMfa(kind="approval")` an (Seiten-URL, Formularfelder, Cookies, `code_verifier`, Seriennummer), setzt `LoginOutcome.approval_required = True` und protokolliert Schritt 45 (`amazon_login_approval_required`, `status=fail`, `reason=approval_alert`) als den einen WARNING des Fehlschritts.
2. Der Config-Flow zeigt den Schritt `amazon_approval` mit dem Fehlerschlüssel `amazon_approval_required`. Der Text bittet den Nutzer, die Anmeldung in der Amazon-App oder über den Link in der E-Mail von Amazon zu bestätigen und danach erneut auf OK zu klicken. Es gibt kein Eingabefeld.
3. Klickt der Nutzer auf OK, ruft der Flow `resume_after_approval(pending)` auf (Schritt 46, `amazon_login_approval_retry`, ein GET der gespeicherten Seiten-URL mit den gespeicherten Cookies). Die Antwort läuft durch dieselbe Klassifikation wie jede Anmeldeseite:
   - Der Ablauf geht dort weiter, wo er stand (Passwort-, MFA- oder `code_redirect`-Seite). Eine MFA-Seite wird mit dem TOTP beantwortet oder als OTP-Formular angezeigt (Schritt 41).
   - Die Seite zeigt weiter den Freigabehinweis: der Flow zeigt `amazon_approval_required` erneut. Es gibt keine automatische Wiederholung und kein Warten auf Amazon.
4. **Ohne erneute Passworteingabe.** Die Zugangsdaten liegen für die Dauer des Flows im Flow-Objekt (siehe „Flow-Zustand“). Der Schritt 46 setzt die laufende Anmeldung fort und sendet das Passwort nicht erneut. Ob Amazon die laufende Sitzung nach der Freigabe fortsetzt, ist **[U]** (OP-15). Ist die Sitzung ungültig geworden (Seite verlangt die Anmeldung von vorn), startet der Flow mit den Zugangsdaten aus dem Flow-Objekt eine neue Anmeldung (neue Korrelations-ID, Schritt 10) und der Nutzer gibt das Passwort nicht erneut ein. Eine zweite Freigabe kann dabei erneut verlangt werden.
5. Der Nutzer kann den Flow jederzeit abbrechen. Es entsteht kein Config-Entry.

Das Browser-Cookie-Angebot gehört nicht zu `amazon_approval_required`, weil die Wiederholung der erwartete Weg ist.

**Protokollparameter [D].** Profil „alexa_ios“ nach AAD: `assoc_handle`/`pageId` `amzn_dp_project_dee_ios`, Geräte-Typ `A2IVLV5VM2W81`, Registrierung und Token-Refresh gegen `https://api.amazon.com`, `use_global_authentication: "true"`, Start-Cookies `frc` und `map-md`. App-Version, OS-Version und User-Agent werden als benannte Konstanten in `app_auth.py` gepflegt (Werte beim Umsetzen aus der aktuellen AAD-Version lesen und nicht blind übernehmen). Es werden keine Alexa-Fähigkeiten registriert und kein `metadata1` gesendet.

**Weiterleitungen [D].** Der Client folgt Weiterleitungen selbst (`allow_redirects=False`, höchstens 8 Schritte). Jedes Ziel muss `is_allowed_url` erfüllen (https, Host `amazon.<tld>`-Familie der konfigurierten Shops, `amazon.com`, `api.amazon.com`). Beim ersten Ziel mit `openid.oa2.authorization_code` wird der Code gelesen und die Zielseite (`/ap/maplanding`, antwortet 404, R13) **nicht** abgerufen. So fließt der Code nie in eine Fehlerantwort oder einen Log.

### `app_session.py` (`AppAuthAdapter`)

Die Attribute und Methoden, die `AmazonClient` von `AmazonAuth` nutzt, sind: `debug`, `session`, `auth_stage`, `_headers(base, ...)`, `async_ensure_session(http, store, otp)`. Der Adapter stellt sie bereit:

```python
class AppAuthAdapter:
    isolate_store_errors = True
    session: AmazonSession          # Sitzung des gerade bearbeiteten Shops
    auth_stage: str
    trace: LoginTrace
    def __init__(self, state: AppState, stores: list[str], trace: LoginTrace): ...
    def begin_cycle(self) -> None                       # setzt Tausch-Zähler zurück
    async def async_ensure_session(self, http, store, otp=None) -> AmazonSession
    def trace_orders(self, store, response, html, auth_state, parcel_count) -> None
    @property
    def state(self) -> AppState                         # aktueller, persistierbarer Zustand
    @property
    def dirty(self) -> bool                             # Zustand hat sich seit Laden geändert
```

`async_ensure_session` gibt gespeicherte Cookies des Shops zurück, solange sie nicht abgelaufen sind. Setzt `AmazonClient` bei einer Login-Seite `auth.session = AmazonSession({})` und ruft die Methode erneut auf (das tut er heute schon, `client.py`), führt der Adapter genau einen Austausch aus. Wurde im selben Zyklus für diesen Shop bereits getauscht, wirft er `AppAuthFailure(EXCHANGE_INSUFFICIENT)` statt ein zweites Mal zu tauschen (Anforderungen 4.3, 4.6, 16.4).

### Provider, Coordinator und Update-Listener

- `AmazonProvider.async_fetch`: bei `auth_method == "app"` Adapter und `AmazonClient`; sonst Legacy mit `AmazonAuth(session, None, None, None)`. Ohne Zugangsdaten wirft `async_ensure_session` bei leerer Sitzung `ProviderAuthError` (Code in `auth.py`, unverändert). Damit löst ein ungültiger Web-Cookie direkt Reauth aus (Anforderungen 12.3, 15.4) und es gibt keinen stillen Web-Login mehr, der live an der JS-Sperre scheitert.
- `AmazonProvider.app_state` liefert `AppState.to_dict()`, wenn `adapter.dirty`.
- `Coordinator._persist_provider_session`: Wenn `provider.app_state` gesetzt ist, wird `entry.data["amazon_app"]` aktualisiert, sonst wie bisher `CONF_TOKEN`. `CONF_AMAZON_OTP` wird weiterhin entfernt.
- `_async_update_listener` lädt den Eintrag nur neu, wenn sich `entry.options` geändert haben. Hintergrund: Der bestehende Listener lädt bei jeder Änderung von `entry.data` neu. Mit Cookie-Persistenz (Anforderung 4.4) würde jede Rotation einen Reload auslösen.
- `AmazonClient`: Bei `isolate_store_errors` werden Fehler eines Shops gesammelt und die übrigen Shops weiter abgerufen (Anforderung 13.3). Sofort abgebrochen wird nur bei `TOKEN_REJECTED` (betrifft alle Shops) und `RATE_LIMITED` (Anforderung 16.3). Schlug jeder Shop fehl, wird der schwerste Fehler geworfen. Der Fehler wird dem Shop in `provider.store_errors` zugeordnet.

## Data Models

### Gespeicherte Struktur in `entry.data`

Bestehende Schlüssel (`provider`, `account_name`, `username`, `password`, `amazon_totp_secret`, `amazon_stores`, `token`) bleiben. Neu:

```json
{
  "auth_method": "app",
  "amazon_app": {
    "version": 1,
    "registrations": {
      "amazon.de": {
        "device_serial": "…",
        "device_name": "Paket-Zentrale",
        "refresh_token": "…",
        "access_token": "…",
        "access_expires_at": 0.0,
        "registered_at": 0.0,
        "last_token_refresh_ok": null
      }
    },
    "shops": {
      "amazon.de": {
        "registration": "amazon.de",
        "obtained_at": 0.0,
        "variant": "A",
        "cookies": [
          {"name": "…", "value": "…", "domain": ".amazon.de", "path": "/",
           "secure": true, "expires": 0.0}
        ]
      }
    }
  }
}
```

| Feld | Regel |
|------|-------|
| `auth_method` | `"app"`, `"web_legacy"` oder `"browser_cookies"` (Anforderung 12.6). Fehlt das Feld, gilt der Eintrag als Legacy und wird beim Laden migriert. |
| `amazon_app.version` | Schemaversion des Blocks (`1`). Eine unbekannte höhere Version wird nicht gelesen, der Eintrag meldet Reauth. |
| `registrations` | Schlüssel ist der Heimat-Shop der Registrierung. Standardfall: ein Eintrag (Erst-Shop). Weitere Einträge nur, wenn Phase 0 OP-2 so beantwortet (Anforderung 13.4). |
| `shops[...].registration` | Verweist auf die zuständige Registrierung. |
| `shops[...].cookies` | Cookie-Datensätze mit Domain, Pfad, Secure und Ablauf; Werte ohne Anführungszeichen (R16). Nur Cookies, deren Domain zur Shop-Domain gehört, werden gespeichert (Eigenschaft 9). |

Nicht gespeichert werden `adp_token`, `device_private_key`, `device_info` und `customer_info` (Datensparsamkeit; für Refresh und Cookie-Tausch nicht nötig, R17 bis R19). Die Client-ID ist aus `device_serial` ableitbar.

Zeitstempel für Diagnose (`obtained_at`, `registered_at`, `last_token_refresh_ok`) ändern sich nur bei einem Austausch oder Refresh. Letzte Abrufzeiten je Shop bleiben im Speicher (Diagnose „seit dem letzten Start“), damit nicht bei jedem Zyklus geschrieben wird.

### Login-Verlauf (im Speicher)

```python
@dataclass(frozen=True, slots=True)
class HistoryItem:
    event: str; step: int; status: Literal["ok", "fail", "info"]
    at: float; reason: str | None
```

Maximal 50 Einträge, ältester wird verworfen (Anforderung 17.13). Ablage: `hass.data[DOMAIN]["amazon_trace"][entry_id]`, für laufende Flows `["flow"]`. Der Verlauf wird nicht persistiert.

### Flow-Zustand (nur im Speicher)

`PendingMfa` (siehe oben), `LoginTrace` und die laufenden Zugangsdaten bleiben im Flow-Objekt und gelangen erst mit `async_create_entry` in `entry.data`. Das OTP wird nie gespeichert.

## Config-Flow

### Felder und Schritte

Die Felder der Einrichtung bleiben (`username`, `password`, `token`, `amazon_totp_secret`, `amazon_stores`; Anforderung 1.3, 1.4). Schritte:

| Schritt | Verhalten |
|---------|-----------|
| `user` | unverändert (Kontoname, Anbieter) |
| `credentials` | Eingabeformular. Prüfung in dieser Reihenfolge: (1) Secret nicht leer und `generate_totp` wirft `ValueError` → `amazon_totp_secret_invalid`, **ohne** Anfrage (Anforderung 2.6). (2) Nur `token` ohne Zugangsdaten → Browser-Import, Eintrag mit `auth_method = "browser_cookies"`. (3) Sonst App-Login. Ein `token` neben Zugangsdaten wird ignoriert. |
| `amazon_otp` | OTP-Formular für `NeedOtp`. Beschreibungsplatzhalter `delivery` nennt den Zustellweg (Authenticator, SMS, Sprachanruf, E-Mail, unbekannt; Anforderung 2.5). Option „No code received – restart login“ startet mit neuer Korrelations-ID neu. |
| `amazon_approval` | Schritt ohne Eingabefeld für `amazon_approval_required` (Anforderungen 7.8, 7.9). Der Absenden-Knopf („OK“) ruft `resume_after_approval` auf. Ergebnisse: Anmeldung läuft weiter (zu `amazon_otp` oder `amazon_registered`), Hinweis erneut, oder neue Anmeldung mit den Zugangsdaten aus dem Flow-Objekt. |
| `amazon_registered` | Abschlussschritt ohne Eingabe. Zeigt den Gerätenamen und den Hinweis, dass die Registrierung im Amazon-Konto widerrufen werden kann (Anforderung 10.3). Danach `async_create_entry`. |
| `reauth`, `reauth_confirm` | siehe unten |

Die Schritte `amazon_totp` und `amazon_2fa_confirm` entfallen für den App-Login: Sie dienten dem Web-Login (Anzeige des Codes für die Einrichtung, Bestätigung vor dem Start). Mit hinterlegtem Secret startet der Login direkt. Ihre Texte werden entfernt.

Bricht der Nutzer den Flow im Schritt `amazon_registered` ab, bleibt die Registrierung im Konto bestehen. Ob Home Assistant dafür einen Hook bietet (`async_remove` am Flow), ist **[U]** und wird beim Umsetzen geprüft. Bis dahin steht der Hinweis im README.

### Automatischer TOTP-Versuch

1. Code für das aktuelle 30-Sekunden-Fenster senden (`window=current`).
2. Wird er abgelehnt: genau **einen** weiteren Code mit `adjacent_window_code(secret, now)` senden. Der Nachbar ist das **nächste** Fenster, wenn die Sekunde im Fenster ≥ 15 ist, sonst das **vorherige** [D]. Bei Amazon bereits verbrauchte Codes werden möglicherweise abgelehnt [U].
3. Wird auch dieser abgelehnt: `amazon_otp_rejected` auf dem OTP-Formular anzeigen und manuelle Eingabe erlauben (Anforderungen 2.3, 7.2).

Es entstehen höchstens zwei OTP-POSTs je automatischem Login.

### Abbildung auf Fehlerschlüssel

| Ursache (`Reason`) | Schlüssel | Fallback-Angebot Browser-Import |
|--------------------|-----------|-------------------------------|
| `CREDENTIALS_REJECTED` | `amazon_credentials_rejected` | nein |
| `OTP_REJECTED` | `amazon_otp_rejected` | nein |
| `CAPTCHA` | `amazon_captcha_required` | ja |
| `JS_WALL`, `UNKNOWN_PAGE` | `amazon_unknown_page` | ja |
| `APPROVAL_ALERT` | `amazon_approval_required` | nein (Wiederholung über `amazon_approval`) |
| `UNAVAILABLE`, `RATE_LIMITED` | `amazon_unavailable` | nein |
| `REGISTRATION_FAILED` | `amazon_registration_failed` | ja |
| `EXCHANGE_INSUFFICIENT` | `amazon_cookie_exchange_insufficient` | ja |
| `TOTP_SECRET_INVALID` | `amazon_totp_secret_invalid` | nein |
| `UNKNOWN_ERROR` (unbehandelte Ausnahme) | `amazon_unknown_error` | nein |

Das Fallback-Angebot (Anforderungen 7.3, 15.3, 4.6) ist das erneut angezeigte Formular `credentials` (enthält das Feld `token`) plus ein Hinweistext, der den Browser-Import nennt. Der Nutzer muss den Flow nicht abbrechen. Jeder angezeigte Schlüssel erzeugt die Zeile `amazon_error_shown` (Schritt 99).

### Reauth

`async_step_reauth` wird nur ausgelöst, wenn der Coordinator `ConfigEntryAuthFailed` wirft, also bei dauerhafter Zurückweisung (`TOKEN_REJECTED`) oder bei ungültigen Web-/Browser-Cookies. Das Formular `reauth_confirm` bleibt wie heute („leer lassen = gespeicherten Wert behalten“) und verwendet gespeicherte E-Mail, Passwort, Shops und TOTP-Secret als Vorgabe (Anforderung 6.3). Neu ist ein optionales Feld `token` für den Browser-Import.

Bei Erfolg des App-Logins:
1. Die alte Registrierung wird best-effort deregistriert (Anforderung 3.3), danach durch die neue ersetzt.
2. `auth_method = "app"`, `amazon_app` gesetzt, bei Legacy-Einträgen der Schlüssel `token` entfernt (die Cookies waren ungültig).
3. Kontoname, Shops, Optionen, Entitäten und Registry bleiben unverändert (Anforderungen 6.4, 12.4).

Bei einem Fehler bleiben die bisherigen Daten **unverändert** (Anforderung 12.5): `async_update_entry` wird erst nach vollständigem Erfolg aufgerufen.

## Lebenszyklus

### Zustände je Shop

```mermaid
stateDiagram-v2
    [*] --> OhneCookies
    OhneCookies --> CookiesGültig: Tausch ok
    CookiesGültig --> Abgelehnt: Bestellseite zeigt Login
    Abgelehnt --> CookiesGültig: genau ein Tausch, Seite ok
    Abgelehnt --> Unzureichend: Tausch ok, Seite zeigt Login
    OhneCookies --> Fehler: Tausch scheitert
    Fehler --> OhneCookies: nächster Zyklus
    Unzureichend --> OhneCookies: nächster Zyklus
```

### Regeln

| Ereignis | Verhalten |
|----------|-----------|
| Start von Home Assistant | `AppState` aus `entry.data` laden. Keine Passwort-Anmeldung (Anforderung 5.3). |
| Zyklusbeginn | `adapter.begin_cycle()`: Tausch-Zähler auf 0. |
| Cookies des Shops fehlen oder `expires` liegt innerhalb der nächsten Stunde | genau ein Tausch (höchstens einer je Shop und Zyklus, Anforderung 16.4) |
| Bestellseite zeigt Login | genau ein Tausch und ein zweiter Abruf (Anforderung 4.3) |
| Zweiter Abruf zeigt weiter Login | `EXCHANGE_INSUFFICIENT`, kein weiterer Tausch im Zyklus, kein Reauth (Anforderungen 4.6, 6.2) |
| Zugriffstoken abgelaufen und benötigt | `refresh_access_token`. Das Zugriffstoken wird nur für die Deregistrierung gebraucht [B R22]. Der Tausch nutzt direkt das Refresh-Token [B R18/R19]. Anforderung 5.1 gilt daher bei Bedarf; ein Refresh „auf Vorrat“ unterbleibt, um Anfragen zu sparen (OP-9) [D]. |
| Antwort enthält ein neues `refresh_token` | im Eintrag ersetzen (Anforderung 5.6). Ob Amazon rotiert, ist **[U]**. |
| Rotierte Cookies | `AmazonClient` übernimmt sie nach jedem Abruf in `adapter.session`; der Adapter schreibt sie in `shops[...]` (Anforderung 4.4). Persistiert wird nur bei Änderung gegenüber dem gespeicherten Stand. |

### Fehlerklassen

| Klasse | Auslöser | Wirkung |
|--------|----------|---------|
| dauerhaft (`TOKEN_REJECTED`) | Tausch oder Refresh liefert 400/401/403 und ein Fehlercode aus `PERMANENT_CODES`, oder zwei aufeinanderfolgende Zyklen liefern 400/401/403 mit dem Refresh-Token | `ProviderAuthError` → `ConfigEntryAuthFailed` → Reauth |
| vorübergehend (`UNAVAILABLE`) | Verbindungsfehler, Timeout über 30 s, HTTP 5xx, unbekannte Antwortseite beim Bestellabruf, CAPTCHA | `ProviderUnavailable`, Daten unverändert, nächster Zyklus (Anforderungen 5.4, 6.2) |
| Rate-Limit (`RATE_LIMITED`) | HTTP 429 oder Header `Retry-After` | `ProviderUnavailable`, keine weitere Anfrage in diesem Zyklus (Anforderung 16.3) |
| unzureichend (`EXCHANGE_INSUFFICIENT`) | Getauschte Cookies schalten die Bestellseite nicht frei | `ProviderUnavailable` mit Ursache; Sensor „Provider error“, Diagnose; kein Reauth |

**Warum zwei Zyklen [D].** Die Form einer echten Zurückweisung ist nicht belegt: Die Referenzen werten Nicht-200-Antworten nur als „fehlgeschlagen“ (R17, R18). `PERMANENT_CODES` bleibt deshalb leer, bis Phase 0 (Schritt 97, ungültiges Token) die reale Antwort zeigt. Bis dahin verhindert die Zwei-Zyklen-Regel einen irrtümlichen Reauth durch eine einmalige 403-Antwort einer Bot-Abwehr. Eine Zurückweisung wird nach spätestens zwei Poll-Intervallen als dauerhaft behandelt (Anforderung 5.5).

### Timeouts

Jede einzelne Anfrage hat `ClientTimeout(total=30, connect=10, sock_read=20)` (wie `ProviderClient.timeout()`). Alle Netzwerkzugriffe sind `async` über `aiohttp` (Anforderung 16.2). Der Config-Flow nutzt dieselbe Zeitgrenze je Anfrage statt einer Gesamtgrenze von 60 Sekunden.

## Migration bestehender Einträge

- `ConfigFlow.VERSION` bleibt `1`, `MINOR_VERSION` wird `2`. Eine höhere Minor-Version ist laut Home-Assistant-Entwicklerdokumentation abwärtskompatibel, eine höhere Hauptversion nicht ([Config entry now supports minor versions](https://contributors.home-assistant.io/blog/2023/12/18/config-entry-minor-version/)) [B]. Ein Rückbau der Integration lädt Einträge damit weiter.
- `async_migrate_entry` (Minor 1 → 2) ruft `migrate_legacy_data` auf und schreibt das Ergebnis mit `async_update_entry(..., data=..., minor_version=2)`. Der Rückgabewert folgt der installierten Home-Assistant-Version.
- `migrate_legacy_data(data)`: erhält **alle** vorhandenen Schlüssel unverändert, setzt `auth_method` nur wenn es fehlt: `"web_legacy"`, wenn `username` und `password` vorhanden sind, sonst `"browser_cookies"`. Das Ergebnis ist idempotent. `token`, Optionen, Archiv-Einstellungen und `account_name` bleiben (Anforderungen 12.1, 12.2, 12.4, 12.6).
- Parcel-IDs bleiben `www.amazon.<tld>:<bestellnummer>` (Parser unverändert). Dadurch erscheinen Sendungen nach der Umstellung nicht doppelt (Anforderung 14.3).
- Es gibt keine automatische Umstellung auf den App-Login (Anforderung 12.2). Der Wechsel geschieht über Reauth (Anforderung 12.3).

## Deregistrierung beim Entfernen

`async_remove_entry(hass, entry)` in `__init__.py`:

1. Nur bei `auth_method == "app"` und vorhandener Registrierung.
2. Eigene `aiohttp.ClientSession`, Gesamtzeitgrenze 10 Sekunden.
3. Bei abgelaufenem Zugriffstoken zuerst `refresh_access_token`, dann `POST /auth/deregister` (R22).
4. Jeder Fehler (Netzwerk, 401, unbekannte Antwort) wird als Zeile `amazon_deregister` mit Status `fail` und Grund auf **DEBUG** protokolliert (kein WARNING, das Entfernen ist kein Betriebsfehler) und blockiert das Entfernen nicht (Anforderung 11.2).
5. Nach dem Entfernen existiert der Eintrag samt allen Geheimnissen nicht mehr (Anforderung 11.3).

Die Aufgabe ist an die Phase-0-Antwort zu OP-5 gebunden (Anforderung 11.1 ist optional formuliert).

## Logging-Design

### Zeilenformat

Ein Logger: `custom_components.paket_zentrale.providers.amazon` (Anforderung 17.14). Die Option „Debug-Protokollierung“ setzt beim Einrichten dieses Loggers dessen Stufe auf DEBUG und stellt sie beim Entladen zurück. Zusätzlich ist der Logger über die Home-Assistant-Konfiguration `logger:` steuerbar. Keine Zeile gelangt auf WARNING, solange ein Schritt gelingt (Anforderung 17.16).

Format (logfmt, `Schlüssel=Wert`):

```
amazon event=<name> step=<nn> cid=<id> status=<ok|fail|info> <felder…>
```

### Zahlen und Maskierung (Anforderungskonflikt 17.3 und 17.9)

**Entschieden (OP-11).** Anforderung 17.9 maskiert jede Ziffernfolge ab drei Ziffern. Anforderung 17.3 verlangte ursprünglich HTTP-Status, Dauer in Millisekunden und Länge in Bytes, also Zahlen wie `200`, `403` oder `48213`, die 17.9 löschen würde. Der Konflikt ist in den Anforderungen aufgelöst: 17.3 schreibt jetzt ein Format ohne Ziffernfolge ab drei Ziffern vor, 17.9 bleibt unverändert. Die eine Form je Größe ist [D]:

| Größe | Feld | Format | Beispiel |
|-------|------|--------|----------|
| HTTP-Status | `http` und `class` | Reason-Phrase (Text, Leerzeichen als `_`) plus Klasse `1xx` bis `5xx`. Unbekannter Code: `Unknown` plus Klasse. | `http=OK class=2xx`, `Forbidden`, `Too_Many_Requests` |
| Dauer | `dur` | Sekunden, auf eine Nachkommastelle gerundet, Suffix `s`. Ab 100 s: `>99s`. | `0.4s`, `1.2s` |
| Länge in Bytes | `size` | Unter 100 Bytes: ganze Zahl plus `B`. Ab 100 Bytes: Mantisse mit einer Nachkommastelle (zwei signifikante Stellen), `e`, einstelliger Exponent, `B`. Rundet die Mantisse auf `10.0`, wird sie auf `1.0` normiert und der Exponent um 1 erhöht. Ab 1e10 Bytes: `>9.9e9B`. | `0B`, `48B`, `4.8e4B` für 48213 Bytes, `1.0e2B` für 100 Bytes |
| Zähler | je Feld | 0 bis 99, darüber `99+` | `7`, `99+` |
| Schritt-Nummer | `step` | Zweistellig (10 bis 99) | `42` |
| Korrelations-ID | `cid` | 8 Kleinbuchstaben ohne Ziffern | `kbqtfmrx` |

Größenklassen wie `100-200KB` und gerundete KB-Werte wie `146KB` sind verworfen: Sie erzeugen bei größeren Seiten Ziffernfolgen ab drei Ziffern oder verlieren bei kleinen Antworten die Auflösung. Die Exponentialform liefert für jede Länge höchstens zwei Ziffern in Folge.

Die Zeile durchläuft danach `finalize_line` als letzte Absicherung (Reihenfolge fest):

1. Alle über `register_secret` hinterlegten Werte mit mindestens 4 Zeichen (Passwort, OTP, TOTP-Secret, Tokens, Cookie-Werte, E-Mail, Seriennummer, Kundennummer) ersetzen durch `[redacted]`. Kürzere Werte lassen sich nicht textuell maskieren, ohne normale Wörter zu zerstören. Sie gelangen nie in Felder, weil nur Whitelist-Felder ausgegeben werden.
2. E-Mail-Muster ersetzen durch `[email]`.
3. Jede Ziffernfolge ab drei Ziffern ersetzen durch `#`.

### Whitelist statt Filter

`EVENTS` legt je Ereignis die erlaubten Feldnamen und Werttypen fest (`int`, `bool`, feste Aufzählung, `masked_text`). `LoginTrace.event` verwirft unbekannte Felder (im Test: Fehler). Freitext (Amazon-Meldungstexte) läuft immer über `mask_text`. Ausnahmen werden nur als Typname protokolliert (`exc=ClientConnectorError`), nie mit `str(err)` oder `exc_info`: `aiohttp`-Fehlertexte enthalten die URL samt Query und damit den Autorisierungscode (Anforderung 7.7). URLs erscheinen nur als Host, Pfad (mit maskierten Ziffern) und Query-Schlüssel (Anforderung 9.2).

### Ereigniskatalog

Jeder Schritt umfasst genau eine Anfrage oder keine. So trägt die eine Schrittzeile die HTTP-Felder aus Anforderung 17.3. Der Cookie-Tausch und der Bestellabruf erzeugen je Shop eine Zeile (Feld `store`).

| Nr. | Ereignis | HTTP | Zusätzliche Felder |
|-----|----------|------|--------------------|
| 10 | `amazon_login_start` | nein | `profile`, `stores` (Anzahl), `has_totp`, `flow` (`user`/`reauth`/`migration`), `probe` |
| 20 | `amazon_login_signin_page` | GET | `page` (Seitenklasse), `forms` (IDs) |
| 30 | `amazon_login_email_submit` | POST | `page` |
| 31 | `amazon_login_password_submit` | POST | `page` |
| 40 | `amazon_login_device_select` | POST | `kind` (`totp`/`sms`/`voice`/`unknown`) |
| 41 | `amazon_login_otp_detect` | nein | `otp_kind` (`mfa`/`cvf`), `method` (`auto_totp`/`manual`), `delivery` |
| 42 | `amazon_login_otp_submit` | POST | `attempt` (1 oder 2), `window` (`current`/`adjacent`/`manual`), `page` |
| 43 | `amazon_login_cvf_start` | POST | `page` |
| 44 | `amazon_login_cvf_code` | POST | `page` |
| 45 | `amazon_login_approval_required` | nein | `page` (`approval_alert`), `after_step` (Nummer des vorangegangenen Schritts), `markers` (`alert`/`form`/`both`). Status `fail`, `reason=approval_alert`, `error_key=amazon_approval_required` (OP-12). |
| 46 | `amazon_login_approval_retry` | GET | `page` (Seitenklasse der Antwort), `outcome` (`continued`/`still_pending`/`session_lost`) |
| 50 | `amazon_login_authcode` | nein | `authcode` (`present`/`absent`), `source` (`location`/`history`) |
| 60 | `amazon_register` | POST | `cookies_in_response` (Zähler), `token_keys` (Namen) |
| 70 | `amazon_token_received` | nein | `has_refresh`, `has_access`, `expires_class` |
| 80 | `amazon_token_refresh` | POST | `rotated_refresh` |
| 90 | `amazon_cookie_exchange` | POST | `store`, `variant`, `cookie_count`, `cookie_names` |
| 91 | `amazon_probe_cookie_exchange_b` | POST | wie 90 (nur Phase 0) |
| 92 | `amazon_probe_cookies_from_register` | nein | `cookie_names` (nur Phase 0) |
| 95 | `amazon_orders_fetch` | GET | `store`, `auth_state`, `parcels` (Zähler) |
| 96 | `amazon_probe_orders_alt_url` | GET | wie 95 (nur Phase 0) |
| 97 | `amazon_probe_invalid_token` | POST | `target` (`exchange`/`refresh`), `error_codes` (maskiert; nur Phase 0) |
| 98 | `amazon_deregister` | POST | `purpose` (`remove`/`cleanup`/`replace`) |
| 99 | `amazon_error_shown` | nein | `error_key`, `from_step`, `reason` |

Die Zeile `amazon_error_shown` (Anforderung 17.7) steht auf DEBUG. Das WARNING des fehlgeschlagenen Schritts enthält bereits `error_key`. So entsteht je Fehlschlag genau **ein** WARNING (Anforderung 17.15).

### HTTP-Felder (Anforderung 17.3)

Jede Schrittzeile mit Anfrage enthält: `method`, `host`, `path`, `query_keys` (sortierte Schlüssel, `-` falls keine), `http` (Reason-Phrase), `dur`, `size`, `ctype`, `redirects` (Pfade), `set_cookies` (Namen), `json_keys` (Schlüsselnamen, `-` falls keine JSON-Antwort).

Bei einer Abweichung vom erwarteten Ergebnis des Schritts kommt `summary=` dazu (Anforderung 17.4). Für HTML (`summarize_html`, Wiederverwendung von `_page_info` und `_FormParser`): `title`, `form_ids`, `form_fields` (Namen ohne Werte), `messages` (maskierter Amazon-Text), `auth_ids`, `noscript`, `scripts` (Zähler). Für JSON (`summarize_json`): Schlüsselstruktur ohne Werte und die maskierten Codes aus `error` und `error_description`.

### WARNING und DEBUG

| Situation | Stufe | Inhalt |
|-----------|-------|--------|
| Schritt verläuft ohne Fehler | DEBUG | Schrittzeile |
| Schritt schlägt fehl | DEBUG (Schrittzeile mit `status=fail`) **und** genau ein WARNING | `event`, `step`, `cid`, `reason`, `error_key`, `trail=` (Schrittfolge `10:ok,20:ok,31:fail`) |
| Amazon-Seite entspricht dem Schritt nicht | DEBUG | `summary=` am Fehlschritt |
| Deregistrierung scheitert | DEBUG | `amazon_deregister` mit `status=fail` |

### Beispielzeilen

```
amazon event=amazon_login_password_submit step=31 cid=kbqtfmrx status=ok method=POST host=www.amazon.de path=/ap/signin query_keys=- http=OK class=2xx dur=0.6s size=3.1e4B ctype=text/html redirects=/ap/mfa set_cookies=session-id,ubid-acbde json_keys=- page=mfa
amazon event=amazon_login_otp_detect step=41 cid=kbqtfmrx status=info otp_kind=mfa method=auto_totp delivery=totp
amazon event=amazon_login_otp_submit step=42 cid=kbqtfmrx status=ok attempt=1 window=current method=POST host=www.amazon.de path=/ap/signin query_keys=- http=Found class=3xx dur=0.5s size=0B ctype=- redirects=/ap/maplanding set_cookies=- json_keys=- page=code_redirect
amazon event=amazon_cookie_exchange step=90 cid=kbqtfmrx status=ok store=amazon.de variant=A cookie_count=9 cookie_names=session-id,session-token,ubid-acbde http=OK class=2xx dur=0.7s size=2.3e3B
amazon event=amazon_orders_fetch step=95 cid=kbqtfmrx status=ok store=amazon.de auth_state=authenticated parcels=4 http=OK class=2xx dur=1.2s size=3.8e5B
```

WARNING bei JS-Sperre nach dem OTP (Phase-0-Befund OP-3):

```
amazon event=amazon_login_otp_submit step=42 cid=kbqtfmrx status=fail reason=js_wall error_key=amazon_unknown_page http=OK class=2xx page=js_wall trail=10:ok,20:ok,30:ok,31:ok,41:ok,42:fail
```

WARNING bei erkanntem Freigabehinweis nach dem Passwort (OP-12):

```
amazon event=amazon_login_approval_required step=45 cid=kbqtfmrx status=fail reason=approval_alert error_key=amazon_approval_required after_step=31 page=approval_alert markers=both trail=10:ok,20:ok,30:ok,31:ok,45:fail
```

Die anschließende Wiederholung nach „OK“ (DEBUG):

```
amazon event=amazon_login_approval_retry step=46 cid=kbqtfmrx status=ok method=GET host=www.amazon.de path=/ap/signin query_keys=- http=OK class=2xx dur=0.5s size=2.4e4B ctype=text/html redirects=- set_cookies=- json_keys=- page=mfa outcome=continued
```

(Der Pfad der Freigabeseite im Beispiel ist nicht belegt.)

DEBUG-Zeile zur JS-Sperre mit Zusammenfassung:

```
amazon event=amazon_login_otp_submit step=42 cid=kbqtfmrx status=fail reason=js_wall http=OK summary={title: "Anmelden", form_ids: [], form_fields: [], messages: ["Diese Website benötigt JavaScript"], auth_ids: [auth-js-alert-box], noscript: true, scripts: 12}
```

### Diagnostics (`diagnostics.py`)

Zusätzlich zum bestehenden Inhalt, ausschließlich aus einer Whitelist aufgebaut:

```json
{
  "amazon_app": {
    "auth_method": "app",
    "registration": {
      "has_refresh_token": true,
      "has_access_token": true,
      "access_expires_at": "2026-01-01T10:00:00+00:00",
      "last_token_refresh_ok": "2026-01-01T09:00:00+00:00",
      "registered_at": "2025-12-01T08:00:00+00:00"
    },
    "shops": {
      "amazon.de": {
        "has_cookies": true,
        "last_cookie_exchange_ok": "2026-01-01T09:05:00+00:00",
        "cookies_min_expires": "2026-02-01T00:00:00+00:00",
        "last_fetch_state": "ok",
        "last_error_reason": null
      }
    }
  },
  "login_history": [
    {"event": "amazon_login_start", "step": 10, "status": "ok", "at": "…", "reason": null}
  ]
}
```

`login_history` enthält höchstens 50 Einträge ohne Werte (Anforderungen 17.11, 17.13). Das Diagnostics-Modul liest nie Werte aus `amazon_app`, sondern nur Vorhandensein, Zeitpunkte und Zähler (Anforderungen 8.3, 17.12). Für einen Flow ohne Eintrag (Phase-0-Fehlschlag) gilt die WARNING-Zeile mit `trail=` und das DEBUG-Log.

### Dokumentation (Anforderung 17.17)

Das README erhält die Tabelle „Ereigniskatalog“ mit Nummer, Bedeutung und je einem maskierten Beispiel für eine DEBUG- und eine WARNING-Zeile. Ein Test prüft, dass jeder Name aus `EVENTS` im README vorkommt.

## Correctness Properties

*A property is a characteristic or behavior that should hold true across all valid executions of a system-essentially, a formal statement about what the system should do. Properties serve as the bridge between human-readable specifications and machine-verifiable correctness guarantees.*

Nach der Reflexion wurden redundante Eigenschaften zusammengeführt: Die Maskierung von Zeilen, Ausnahmetexten und Zusammenfassungen ist in Eigenschaft 1 und 2 gebündelt, die Struktur der Zeilen und die WARNING-Regel in Eigenschaft 3.

### Property 1: Log-Maskierung über alle Zeilen

*For any* Login-, Erneuerungs- oder Tausch-Szenario (Erfolg und jeder Fehlerpfad) mit beliebigen Geheimnissen (Passwort, OTP, TOTP-Secret, Tokens, Cookie-Werte, Seriennummer), beliebiger E-Mail-Adresse, Kundennummer, Bestell- und Sendungsnummern, beliebigen Ziffernfolgen und beliebigen Ausnahmetexten, enthält keine Meldung des Loggers `custom_components.paket_zentrale.providers.amazon` ein Geheimnis, eine E-Mail-Adresse oder eine Ziffernfolge ab drei Ziffern.

**Validates: Requirements 7.7, 8.4, 9.1, 9.3, 9.4, 17.8, 17.9, 17.10**

### Property 2: Maskierungsfunktionen sind sicher und idempotent

*For any* Text und jede Menge registrierter Geheimnisse (Länge ≥ 4) enthält `mask_text` weder ein Geheimnis noch eine E-Mail noch drei aufeinanderfolgende Ziffern, und `mask_text(mask_text(x)) == mask_text(x)`. *For any* URL mit Query liefert `safe_url` nur Host, Pfad und Query-Schlüssel, nie Query-Werte. *For any* HTTP-Status von 100 bis 599 liefert `fmt_status` eine Reason-Phrase aus Buchstaben und `_` (ohne Ziffern). *For any* nichtnegative Dauer passt `fmt_seconds` auf `^\d{1,2}\.\ds$` oder ist `>99s`. *For any* nichtnegative Länge passt `fmt_size` auf `^\d{1,2}B$`, `^\d\.\de\dB$` oder ist `>9.9e9B`, und die Mantisse entspricht der auf zwei signifikante Stellen gerundeten Länge. *For any* Zahl erzeugt `fmt_count` höchstens zwei Ziffern in Folge. Damit enthält keine dieser Ausgaben eine Ziffernfolge ab drei Ziffern (OP-11).

**Validates: Requirements 9.2, 17.3, 17.9**

### Property 3: Struktur der Zeilen, Korrelation und WARNING-Regel

*For any* Szenario gilt: Jede Zeile trägt einen Ereignisnamen aus dem Katalog mit der zugehörigen Schrittnummer und dieselbe Korrelations-ID; bei Erfolg gibt es keine Zeile ab WARNING; bei einem fehlgeschlagenen Schritt gibt es genau ein WARNING mit `reason`, `error_key` und `step`; zwei Versuche haben verschiedene Korrelations-IDs.

**Validates: Requirements 17.1, 17.2, 17.7, 17.15, 17.16**

### Property 4: Login-Verlauf ist begrenzt und geordnet

*For any* Folge von n Ereignissen enthält der Verlauf genau `min(n, 50)` Einträge, und zwar die letzten in ursprünglicher Reihenfolge.

**Validates: Requirements 17.11, 17.13**

### Property 5: Diagnose enthält keine Geheimnisse

*For any* `entry.data` mit beliebigen Geheimnissen in Passwort, TOTP-Secret, Tokens, Cookies, Seriennummer und E-Mail enthält die serialisierte Diagnose keines davon, zeigt aber Vorhandensein, Zeitpunkte und höchstens 50 Verlaufseinträge.

**Validates: Requirements 8.3, 17.11, 17.12**

### Property 6: Zusammenfassungen enthalten nur Struktur

*For any* HTML- oder JSON-Dokument, deren Formularwerte, Textinhalte und JSON-Werte Geheimnisse enthalten, enthalten `summarize_html` und `summarize_json` keinen dieser Werte, sondern nur Titel, Formular-IDs, Feldnamen, maskierte Meldungen, Schlüsselstruktur und Zähler.

**Validates: Requirements 17.4, 17.5, 17.6**

### Property 7: Round-Trip der gespeicherten Struktur

*For any* gültigen `AppState` mit beliebigen Registrierungen, Shops und Cookie-Datensätzen gilt `AppState.from_dict(state.to_dict()) == state`, und die Serialisierung ist JSON-fähig.

**Validates: Requirements 4.4, 5.3, 5.6, 8.1**

### Property 8: Migration erhält Daten und ist idempotent

*For any* Legacy-`entry.data` bleiben nach `migrate_legacy_data` alle ursprünglichen Schlüssel mit gleichen Werten erhalten; `auth_method` ist `web_legacy` (Zugangsdaten vorhanden) oder `browser_cookies`; ein zweiter Aufruf ändert das Ergebnis nicht; ein bereits gesetztes `auth_method` wird nicht überschrieben.

**Validates: Requirements 12.1, 12.2, 12.4, 12.5, 12.6, 14.3**

### Property 9: Fehlerklassifikation ist total und trennt dauerhaft von vorübergehend

*For any* Kombination aus Kontext, HTTP-Status, Content-Type, Fehlercode und Seitenklasse liefert `classify_response` höchstens einen `Reason` aus der festen Menge, jeder `Reason` hat genau einen Fehlerschlüssel aus der festen Menge, und nur `TOKEN_REJECTED` ist dauerhaft. *For any* Folge von Ausfällen aus Netzwerkfehler, Timeout, 5xx, 429, CAPTCHA und unbekannter Seite wird nie Reauth ausgelöst und der gespeicherte Zustand bleibt unverändert.

*For any* Seitenklasse `approval_alert` ist der Ursachenschlüssel `amazon_approval_required`; dieser Fall ist vorübergehend und löst nie Reauth aus.

**Validates: Requirements 3.4, 5.4, 5.5, 6.1, 6.2, 7.1, 7.2, 7.3, 7.4, 7.5, 7.8, 16.3**

### Property 10: Zwei-Zyklen-Regel für Zurückweisung

*For any* Folge von Zyklen mit Zurückweisung (400/401/403 ohne bekannten Code) oder Erfolg wird `RejectionTracker.record` genau dann wahr, wenn zwei Zurückweisungen unmittelbar aufeinander folgen. Ein Erfolg setzt den Zähler zurück.

**Validates: Requirements 5.5, 6.1, 6.2**

### Property 11: Höchstens ein Cookie-Tausch je Shop und Zyklus

*For any* Folge von Abrufergebnissen (gültig, Login-Seite, Fehler) und *for any* Shop-Menge führt der Adapter je Shop und Zyklus höchstens einen Tausch aus. Ein zweiter Bedarf im selben Zyklus endet mit `EXCHANGE_INSUFFICIENT`.

**Validates: Requirements 4.1, 4.3, 4.6, 16.4**

### Property 12: Shop-Zuordnung und Fehlerisolierung

*For any* Teilmenge der neun Shops und *for any* Austauschergebnisse (Erfolg, Fehler, Cookies mit gemischten Domains) enthält `shops[s].cookies` nur Cookies, deren Domain zur Domain von Shop `s` gehört; der Fehler eines Shops verändert weder die Cookies noch die Ergebnisse der übrigen Shops; die Normalisierung von `amazon_stores` ergibt nur Shops aus der festen Menge und ist idempotent.

**Validates: Requirements 4.2, 13.1, 13.2, 13.3, 13.5**

### Property 13: PKCE und Client-ID

*For any* erzeugten `code_verifier` gilt `code_challenge(verifier) == base64url_ohne_padding(sha256(verifier))`; der Verifier enthält nur Zeichen aus dem base64url-Alphabet. *For any* Seriennummer gilt: `bytes.fromhex(build_client_id(serial)).decode() == serial + "#" + DEVICE_TYPE`. Die OAuth-URL enthält alle erforderlichen Parameter (R1 bis R3) und die passende Challenge.

**Validates: Requirements 1.1, 3.1, 8.5**

### Property 14: Nur HTTPS und erlaubte Hosts

*For any* URL gilt `is_allowed_url(url)` genau dann, wenn das Schema `https` ist und der Host zu den Amazon-Hosts der konfigurierten Shops, `amazon.com` oder `api.amazon.com` gehört. Weiterleitungen zu anderen Hosts werden nie verfolgt.

**Validates: Requirements 8.5**

### Property 15: Nachbarfenster und ungültiges Secret

*For any* gültiges Secret und jeden Zeitpunkt entspricht `adjacent_window_code` dem Code des Nachbarfensters (`generate_totp(secret, now ± 30)`) und unterscheidet sich im Fenster vom aktuellen; ein automatischer Login sendet höchstens zwei OTP-POSTs. *For any* Secret, das kein gültiges Base32 ist, endet der Flow mit `amazon_totp_secret_invalid`, bevor eine Anfrage gesendet wird.

**Validates: Requirements 2.1, 2.3, 2.6**

### Property 16: Gerätename

*For any* Kontoname (auch mit Unicode, Steuerzeichen und Sonderzeichen) beginnt `build_device_name` mit „Paket-Zentrale“, besteht nur aus erlaubten Zeichen, ist höchstens 40 Zeichen lang, und der Kontoname erscheint bereinigt angehängt, wenn mehrere Einträge existieren.

**Validates: Requirements 3.2, 10.1, 10.2**

### Property 17: Erkennung und Wiederholung beim Freigabehinweis

*For any* HTML-Seite, die ein Element `resend-approval-alert` oder ein Formular `resend-approval-form` enthält, kein CAPTCHA-Merkmal trägt und beliebige weitere Elemente, Texte und Skripte enthält, liefert `classify_login_page` die Klasse `approval_alert`. *For any* Seite mit CAPTCHA-Merkmal bleibt die Klasse `captcha`. *For any* Folge aus Klick auf OK und Antwortseite ruft `resume_after_approval` höchstens einen GET je Klick ab, sendet kein Passwort und erzeugt bei weiterem Freigabehinweis wieder genau ein `amazon_approval_required` ohne Wartezeit.

**Validates: Requirements 7.8, 7.9, 7.10**

## Error Handling

| Situation | Erkennung | Ergebnis |
|-----------|-----------|----------|
| E-Mail oder Passwort falsch | Passwortseite erscheint erneut mit `auth-error-message-box` | `amazon_credentials_rejected`, Formular erneut |
| OTP falsch | MFA-Seite erscheint erneut mit Fehlerbox, nach Nachbarfenster-Versuch | `amazon_otp_rejected`, OTP-Formular, manuelle Eingabe |
| CAPTCHA | Seitenklasse `captcha` (R10) | `amazon_captcha_required`, kein automatisches Lösen, Hinweis Browser-Import |
| JS-Sperre, andere unbekannte Seite | Klassen `js_wall`, `unknown` | `amazon_unknown_page`, maskierte Zusammenfassung im Debug-Log, kein Eintrag, Hinweis Browser-Import |
| Freigabehinweis von Amazon | Klasse `approval_alert` (`resend-approval-alert`, `resend-approval-form`, R10) | `amazon_approval_required` im Schritt `amazon_approval`; Nutzer bestätigt in der Amazon-App oder per E-Mail-Link und klickt auf OK; Fortsetzung ohne erneute Passworteingabe (Schritt 46), kein Eintrag bis zum Erfolg |
| Verbindungsfehler, Timeout > 30 s, HTTP 5xx, HTTP 429 | `aiohttp`-Fehler bzw. Status | `amazon_unavailable`, keine Wiederholung innerhalb des Zyklus, Zustand unverändert |
| Registrierung nicht 200 oder Antwort ohne `tokens.bearer.refresh_token` | Status und Struktur | `amazon_registration_failed`, kein Eintrag, best-effort-Deregistrierung falls eine Registrierung entstanden war |
| Cookies reichen nicht | Bestellseite zeigt Login nach genau einem Tausch | `amazon_cookie_exchange_insufficient`, Browser-Import angeboten |
| Refresh-Token dauerhaft zurückgewiesen | Regeln unter „Fehlerklassen“ | Reauth |
| Unbehandelte Ausnahme im Flow | `except Exception` am Flow-Rand | `amazon_unknown_error`, nur Typname protokolliert |
| Abgelaufene oder fehlende Cookies eines Legacy-Eintrags | Login-Seite ohne Zugangsdaten im Legacy-Pfad | `ProviderAuthError` → Reauth mit App-Login |
| Unbekannte `amazon_app.version` | Versionsfeld | keine Verwendung, Reauth |

Zeitgrenze, Wiederholungen und Zustand: Es gibt keine Wiederholung innerhalb eines Zyklus. Persistiert wird erst nach einem vollständigen Erfolg des Teilschritts (Registrierung, Tausch). Ein fehlgeschlagener Tausch verändert die gespeicherten Cookies nicht. Der Coordinator behält bei `ProviderUnavailable` die letzten Pakete (bestehendes Verhalten).

Die Übersetzungen der neuen Schlüssel (`amazon_totp_secret_invalid`, `amazon_registration_failed`, `amazon_cookie_exchange_insufficient`, `amazon_approval_required`, `amazon_unknown_error`) und der Schritte `amazon_registered` und `amazon_approval` kommen in `strings.json` (Englisch) und `translations/de.json` (Deutsch). Texte für `amazon_approval_required`:

- Deutsch: „Amazon verlangt eine Freigabe. Bestätige die Anmeldung in der Amazon-App oder über den Link in der E-Mail von Amazon und klicke danach erneut auf OK.“
- Englisch: „Amazon requires approval. Confirm the sign-in in the Amazon app or via the link in the email from Amazon, then click OK again.“

 Ein Test vergleicht die Schlüsselmenge in beiden Dateien mit der Menge im Code (Anforderung 7.6).

## Sicherheit, Datenschutz und Risiken

### Maßnahmen

- Geheimnisse liegen nur in `entry.data` (Anforderung 8.1). `entry.options`, Entitätsattribute und Zustände enthalten keine Geheimnisse. `entry.data` liegt im Home-Assistant-Speicher unverschlüsselt. Das gilt heute schon für Passwort und Cookies. Das Passwort bleibt gespeichert, weil Reauth es vorbelegen muss (Anforderung 6.3).
- Datensparsamkeit: kein `adp_token`, kein privater Geräteschlüssel, keine Kundendaten aus `customer_info`.
- Nur HTTPS, Zertifikatsprüfung bleibt an (kein `ssl=False`), Host-Allowlist für Weiterleitungen (Eigenschaft 14).
- Der Autorisierungscode wird nie protokolliert und die Zielseite der Weiterleitung nicht abgerufen.
- Eine eigene `ClientSession` mit eigenem Cookie-Speicher je Login. Login-Cookies gelangen nicht in andere Sessions.
- Ausnahmen nur als Typname im Log (Anforderung 7.7); keine `exc_info`.
- Maskierung zentral und mit letzter Absicherung (`finalize_line`), getestet über alle Pfade (Eigenschaft 1).

### Risiken

| Risiko | Einschätzung | Gegenmaßnahme |
|--------|--------------|---------------|
| Inoffizielle Schnittstelle, Änderungen durch Amazon | hoch | Klassifikation mit `unknown_page`-Pfad, Phase 0, Fallback Browser-Import |
| Nutzungsbedingungen (OP-4): Die Integration gibt sich als Amazon-App (Geräte-Typ der Alexa-App, R6) aus | hoch, rechtlich nicht bewertet | Entschieden (OP-4): Der Nutzer akzeptiert den Geräte-Typ der Alexa-App. Offenlegung im README-Abschnitt (Anforderung 18) und im Abschlussschritt |
| Kontosperre oder Sicherheitswarnung durch Anmeldungen | mittel | Ein Versuch in Phase 0; kein automatischer Wiederholungsversuch; höchstens ein Tausch je Shop und Zyklus; 429 stoppt den Zyklus |
| Verwaiste Registrierungen im Konto | niedrig | Deregistrierung bei Entfernen, Cleanup nach Fehlschlag, Hinweis im README |
| Geheimnisse in Logs | mittel | Whitelist-Felder, `finalize_line`, Eigenschaft 1 |
| Klartext-Speicherung der Zugangsdaten in `entry.data` | wie bisher | dokumentiert; nicht Teil dieser Spec |

## Testing Strategy

**Doppelter Ansatz.** Property-Tests (Hypothesis, wie im Projekt in `tests/test_preservation.py`) prüfen die Eigenschaften oben. Beispieltests prüfen Abläufe mit festen Szenarien. Alle Tests nutzen `FakeHttp`/`FakeResponse` aus `tests/fakes.py`; es gibt keinen Netzwerkzugriff.

**Property-Tests.**
- Bibliothek: Hypothesis (bereits im Projekt, `PBT = settings(max_examples=…)`). Es wird keine eigene PBT-Implementierung gebaut.
- Mindestens 100 Durchläufe je Eigenschaft (`max_examples=100`); schwere Szenarien mit Fake-HTTP dürfen auf 50 sinken, wenn die Laufzeit es verlangt, und müssen das im Kommentar begründen. Der bestehende Wert 12 reicht nicht aus.
- Jede Eigenschaft ist **ein** Test, getaggt mit `# Feature: amazon-app-login, Property <n>: <Titel>`.
- Generatoren für Geheimnisse enthalten mindestens 8 Zeichen aus Buchstaben, Ziffern und Sonderzeichen sowie Werte mit Ziffernfolgen ab drei Ziffern. Für Eigenschaft 1 und 2 gibt es dazu E-Mail-Adressen, Bestellnummern im Format `\d{3}-\d{7}-\d{7}` und Sendungsnummern.
- Eigenschaft 1 und 3 verwenden `caplog` auf dem Logger-Namen und werten `record.getMessage()` aus. Das Format des Handlers (Zeitstempel) liegt außerhalb der Eigenschaft.
- Szenario-Generator für Eigenschaft 1 und 3: wählt einen Pfad (Erfolg, `credentials_rejected`, `otp_rejected`, CAPTCHA, `js_wall`, unbekannte Seite, Timeout, 5xx, 429, Registrierungsfehler, unzureichende Cookies, Ausnahme mit geheimnishaltigem Text) und füllt die Fake-Antworten mit den generierten Geheimnissen.

**Beispieltests.**
- Config-Flow: Credentials mit TOTP (ein OTP-POST), ohne Secret mit manuellem OTP (kein zweiter Aufruf der Anmeldeseite), CVF mit Zustellweg, Nachbarfenster-Versuch, Fallback-Formular bei CAPTCHA/`unknown_page`/Registrierung/Tausch, Abschlussschritt mit Gerätename, Browser-Import nur mit Token, Reauth von Legacy- und App-Einträgen (Vorbelegung, Ersetzen der Registrierung, unveränderte Daten bei Fehler).
- Adapter: Tausch nur bei Bedarf, Cookie-Rotation wird persistiert, 429 stoppt den Zyklus, Fehler eines Shops stoppt die anderen nicht, `TOKEN_REJECTED` bricht ab.
- `async_remove_entry`: Erfolg, Netzwerkfehler und 401 blockieren das Entfernen nicht.
- Update-Listener: Datenänderung lädt nicht neu, Optionsänderung schon.
- Minor-Version-Migration über `async_migrate_entry`.
- Smoke: Fehlerschlüssel in `strings.json` und `translations/de.json`, Logger-Name, README enthält alle Ereignisnamen, README enthält den Abschnitt „Inoffizielle Amazon-Schnittstelle und Geräteregistrierung“ mit den vier Pflichtangaben aus Anforderung 18, kein `ssl=False` im Code.
- Regression: `test_parse_orders_fixture_snapshot_is_unchanged`, `test_amazon_parser`, `test_amazon_client` und `test_preservation` laufen unverändert weiter (Anforderung 14.2). Der Legacy-Client-Test mit automatischem Web-Re-Login im Provider wird an den Wegfall des stillen Web-Logins angepasst; Tests von `AmazonAuth` selbst bleiben unverändert.

**Phase-0-Prüfung.** Ein manueller Live-Versuch mit dem Diagnose-Release gemäß Abschnitt „Phase 0“. Das Ergebnis wird im Abschnitt „Offene Punkte“ mit Datum nachgetragen. Dieser Versuch ist keine Automatisierung und kein Task für einen Coding-Agenten.

## Offene Punkte

| ID | Punkt | Klärung | Stand |
|----|-------|---------|-------|
| OP-1 | Genügen getauschte Cookies für die Bestellübersicht? | Phase 0, Schritte 90 bis 96 | **Beantwortet (Live, amazon.de):** Ja, mit Cookie-Tausch (Variante A und B, je 6 Cookies); Bestellseite authenticated, 6 Pakete. Registrierungs-Cookies allein genügen nicht (`login_required`). Siehe „Ergebnis Phase 0“. |
| OP-2 | Gilt ein Refresh-Token für alle Shops? Brauchen Zweit-Shops eine eigene Registrierung? Welche Parameter braucht amazon.de? | Phase 0 mit mehreren Shops (Schritte 90 und 91). Marketplace-ID ist im gewählten Profil nicht nötig (R23). | **Teilweise beantwortet (Live):** amazon.de funktioniert mit der Registrierung auf `api.amazon.com` (globaler Host) und Anmeldung über `www.amazon.com`; keine Marketplace-ID nötig. Zweit-Shops nicht geprüft, offen [U]. |
| OP-3 | Trifft der App-Weg dieselbe JS-Sperre? | Phase 0, Schritte 20 bis 50. Die Position der Sperre entscheidet über Phase 0b. | **Beantwortet (Live):** Keine JS-Sperre, kein CAPTCHA, kein Freigabehinweis in den Schritten 20 bis 50; Code erhalten. Entscheidung: Weiter. Phase 0b entfällt. |
| OP-4 | Rechts- und ToS-Risiko | **Entschieden.** Der Nutzer akzeptiert den Geräte-Typ der Alexa-App (R6, Profil `alexa_ios`). Offenlegung im README-Abschnitt „Inoffizielle Amazon-Schnittstelle und Geräteregistrierung“ (Anforderung 18): inoffizielle Schnittstelle, Registrierung als App-Gerät „Paket-Zentrale“, möglicher Verstoß gegen die Nutzungsbedingungen, Entfernen des Geräts im Amazon-Konto. Zusätzlich der Hinweis im Abschlussschritt (Anforderung 10.3). Keine Rechtsbewertung. | entschieden [D] |
| OP-5 | Deregistrierung | Phase 0, Schritt 98 (Cleanup nach Fehlschlag). Quelle nur AUD (R22). | offen [U] |
| OP-6 | Gerätename im Konto | Der Nutzer prüft die Geräteliste nach Phase 0 von Hand. Vorlage mit Platzhaltern aus R15. | offen [U] |
| OP-7 | Lebensdauer des Refresh-Tokens | Aus `expires_in` ist nur die Lebensdauer des Zugriffstokens bekannt (60 Minuten laut AUD). Das Refresh-Token zeigt sich nur über längere Beobachtung. | offen [U] |
| OP-8 | Abhängigkeit | Entschieden: Eigenbau. Neubewertung nur bei einem Phase-0-Befund, bei dem `aioamazondevices` gelingt und der Eigenbau nicht. | entschieden [D] |
| OP-9 | Mehrere Konten, Rate-Limits | Ein Versuch in Phase 0, keine automatische Wiederholung, höchstens ein Tausch je Shop und Zyklus. | offen [U] |
| OP-10 | Form der Zurückweisung eines ungültigen Tokens und Rotation des Refresh-Tokens | Phase 0, Schritt 97 und Schritt 80. Danach `PERMANENT_CODES` füllen. | **Teilweise beantwortet (Live):** Ungültiger Token beim Austausch: HTTP 400 Bad_Request, `error_codes` = `InvalidToken`. `PERMANENT_CODES` enthält `InvalidToken` (Task 15.2, nur Refresh/Austausch mit 400/401/403). Rotation des Refresh-Tokens ist offen. |
| OP-11 | Anforderungskonflikt 17.3 und 17.9 (Status, Dauer, Länge sind Ziffernfolgen) | **Entschieden.** Status als Reason-Phrase, Dauer als `0.4s`, Länge als `4.8e4B`; 17.3 in den Anforderungen angepasst, 17.9 unverändert (Abschnitt „Zahlen und Maskierung“). | entschieden [D] |
| OP-12 | Freigabehinweis (`resend-approval-alert`) ist in AUD belegt, in den Anforderungen aber kein eigener Ursachenschlüssel | **Entschieden.** Eigener Schlüssel `amazon_approval_required` mit Text in `strings.json` und `translations/de.json`, Ereignisse 45 und 46, Schritt `amazon_approval`, Anforderungen 7.8 bis 7.10 (Abschnitt „Freigabehinweis“). Wiederholung ohne Passwort: Fortsetzung der laufenden Anmeldung ist **[U]**, siehe OP-15. | entschieden [D] |
| OP-13 | Abbruch des Flows im Schritt `amazon_registered` lässt eine Registrierung zurück | Prüfung beim Umsetzen, ob Home Assistant einen Entfernen-Hook am Flow bietet; sonst README-Hinweis | offen [U] |
| OP-14 | App-Version, OS-Version und User-Agent der nachgeahmten App | Beim Umsetzen aus der aktuellen AAD-Version ableiten und als benannte Konstanten pflegen | offen |
| OP-15 | Setzt Amazon die laufende Anmeldung nach der Freigabe fort (Schritt 46) oder ist eine neue Anmeldung nötig? Welche Merkmale hat die Freigabeseite außer R10? | Phase 0, Schritte 45 und 46 (Feld `outcome`). Bis dahin gilt der Rückfall auf eine neue Anmeldung mit den Zugangsdaten aus dem Flow-Objekt. | offen [U] |
