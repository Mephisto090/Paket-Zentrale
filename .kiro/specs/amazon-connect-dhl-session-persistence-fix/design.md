# Amazon-Verbindung und DHL-Sitzungspersistenz Bugfix Design

## Overview

Die Integration „Paket-Zentrale“ hat zwei getrennte Fehler:

1. **Amazon (hohe Priorität):** Login im Config-Flow und Abruf der Bestellübersicht scheitern oder werden falsch klassifiziert. Die Ursachen sind im Code nachweisbar: Formularauswahl (`_FormParser` nimmt das erste `<form>` mit `action`), zu breite Zustandserkennung (`detect_auth_state` prüft Teilstrings im gesamten HTML), „Erfolg“ durch bloße Anwesenheit von Cookies, nicht behandelte Verbindungs- und Timeout-Fehler, flache Cookies ohne Rotation und ein Config-Flow, der bei `ProviderUnavailable` nur ein leeres Formular mit `amazon_login_failed` zeigt.
2. **DHL (niedrigere Priorität):** Nach einem Neustart von Home Assistant verlangt die Integration einen neuen `dhllogin://`-Code. Die Ursache ist **nicht bestätigt**. Das Design behandelt sie als Hypothesenmenge (H1 bis H5) mit je einem Verifikationsschritt. Erst nach der Bestätigung durch Test oder Log wird der zugehörige Fix umgesetzt. Maßnahmen, die unabhängig von der Ursache risikofrei sind (Sitzung bei vorübergehenden Fehlern nicht verlieren, `id_token` beibehalten), werden in jedem Fall umgesetzt.

Strategie: kleine, gezielte Änderungen an `providers/amazon/auth.py`, `providers/amazon/client.py`, `providers/amazon/parser.py`, `config_flow.py`, `providers/dhl/auth.py` und `coordinator.py`. Verhalten außerhalb der Bug-Bedingung bleibt unverändert. Referenz ist der ioBroker-Adapter TA2k/ioBroker.parcel (`main.js`, `lib/dhlLogin.js`).

## Glossary

- **Bug_Condition (C)**: Eingaben bzw. Zustände, bei denen der Fehler auftritt (siehe `isBugCondition_Amazon` und `isBugCondition_DHL`).
- **Property (P)**: Gewünschtes Verhalten für Eingaben mit C(X).
- **Preservation**: Verhalten für Eingaben mit ¬C(X), das unverändert bleiben muss.
- **F / F'**: Code vor bzw. nach dem Fix.
- **`AmazonAuth.async_ensure_session`**: Login-Ablauf in `providers/amazon/auth.py` (GET Login-Seite, Formular-POSTs, OTP/TOTP).
- **`_FormParser` / `AmazonAuth._form`**: Formular-Parser in `providers/amazon/auth.py`. Liefert aktuell die Action des ersten Formulars mit `action` und nur `type="hidden"`-Felder.
- **`detect_auth_state` / `detect_auth_challenge`**: Klassifikation von Amazon-Seiten in `providers/amazon/parser.py` (`captcha`, `otp_required`, `login_required`, sonst `None`).
- **`AmazonClient.async_fetch`**: Abruf der Bestellübersicht in `providers/amazon/client.py`.
- **`AmazonSession`**: Sitzungsobjekt mit flachem `cookies: dict[str, str]`.
- **`DHLAuth.async_refresh` / `async_get_session`**: Token-Refresh bzw. Sitzungsauswahl in `providers/dhl/auth.py`.
- **`DHLSession`**: `access_token`, `refresh_token`, `id_token`, `expires_at`. `valid()` ist falsch, sobald weniger als 60 s Restlaufzeit bleiben.
- **`Coordinator._persist_provider_session`**: Schreibt `provider.session_data` in `entry.data[CONF_TOKEN]` (`coordinator.py`).
- **Transienter Fehler**: Netzwerkfehler, Timeout oder HTTP 5xx. Gegenteil: eindeutige Ablehnung des Refresh-Tokens (`invalid_grant`).
- **Hypothese (H)**: Unbestätigte Ursachenannahme. Jede Hypothese hat einen Verifikationsschritt (Test oder Log).

## Bug Details

### Bug Condition

**Amazon:** Der Fehler tritt auf, wenn der Login oder der Abruf eine der folgenden Situationen berührt: Seite mit mehreren Formularen, reguläre Seite mit verstreuten Teilstrings, unbekannte Zwischenseite, Verbindungs- bzw. Timeout-Fehler, gespeicherte Sitzung mit rotierten Cookies oder MFA/CVF-Verifizierung. In diesen Fällen wählt der Code die falsche Formular-Action, klassifiziert falsch, wertet unbekannte Seiten als Erfolg oder lässt Ausnahmen unbehandelt.

**Formal Specification (Amazon):**
```
FUNCTION isBugCondition_Amazon(input)
  INPUT: input of type AmazonInteraction
         (page: HTML, responseStatus, networkError, storedSession, flowStep)
  OUTPUT: boolean

  RETURN (input.page.formCount > 1
            AND selectedFormAction(input.page) != signInFormAction(input.page))
      OR (input.page.hasMarker("js-yo-main-content")
            AND detect_auth_state(input.page) != None)
      OR (input.page.isUnknownIntermediate
            AND input.cookies.nonEmpty
            AND loginTreatedAsSuccess(input))
      OR (input.networkError IN {ClientConnectionError, TimeoutError}
            AND NOT classifiedAsProviderUnavailable(input))
      OR (input.flowStep == "config_flow"
            AND input.result IN {CAPTCHA, HTTPError, CredentialsRejected}
            AND NOT showsConcreteCauseAndRetryForm(input))
      OR (input.storedSession.exists
            AND input.fetchSucceeded
            AND input.responseSetCookies.nonEmpty
            AND NOT cookiesPersisted(input))
      OR (input.flowStep == "verification"
            AND NOT verificationFormMatchesVariant(input))
END FUNCTION
```

**DHL:** Die Ursache ist eine Hypothese. Die Bug-Bedingung wird deshalb über das beobachtbare Symptom definiert, nicht über eine bestimmte Ursache.

**Formal Specification (DHL):**
```
FUNCTION isBugCondition_DHL(input)
  INPUT: input of type DHLStartup
         (storedSession, accessTokenExpired, refreshOutcome)
  OUTPUT: boolean

  RETURN input.storedSession.refresh_token != None
         AND input.accessTokenExpired
         AND input.refreshOutcome IN {
               Rejected_400_401_403_WithoutInvalidGrant,   -- H1, H2
               SuccessWithoutIdToken,                      -- H3
               TransientError (Netzwerk, Timeout, 5xx)     -- H4
             }
         AND reauthTriggered(input)
END FUNCTION
```

### Examples

**Amazon**
- Die Login-Seite enthält ein Sprach-/Suchformular vor `name="signIn"`. Erwartet: POST an die Action von `signIn` mit allen `<input>`-Feldern. Tatsächlich: POST an die Action des ersten Formulars, Login schlägt fehl.
- Eine reguläre Seite enthält `captcha` in einem Skript-Kommentar oder `ap/signin` in einem Link. Erwartet: Erfolg, wenn `js-yo-main-content` vorhanden ist. Tatsächlich: `captcha` bzw. `login_required`.
- Eine unbekannte Zwischenseite (z. B. Werbe- oder Hinweisseite) liefert Cookies. Erwartet: Fehlerzustand `unknown_page`, keine Speicherung. Tatsächlich: Sitzung gespeichert, später Fehler.
- `ClientConnectionError` oder `TimeoutError` im Config-Flow. Erwartet: „Amazon nicht erreichbar“ mit Wiederholungsmöglichkeit. Tatsächlich: unbehandelte Ausnahme.
- CAPTCHA im Config-Flow. Erwartet: Formular mit Hinweis „CAPTCHA manuell lösen“ und erneuter Eingabe. Tatsächlich: leeres Formular mit `amazon_login_failed`.
- Abruf mit gespeicherter Sitzung, Amazon setzt `session-token` neu. Erwartet: neuer Wert wird in `entry.data` gespeichert. Tatsächlich: alter Wert bleibt.
- MFA-Seite (`auth-mfa-otpcode`). Erwartet: Formular `otpCode`, `rememberDevice`, `deviceId`. Tatsächlich: Mischformular mit `code`, `otpCode`, `auth-mfa-otpcode`, `action=code`.
- Randfall: TOTP-Secret konfiguriert, Amazon verlangt Code. Erwartet: automatische Eingabe wie bisher (Preservation).

**DHL**
- Neustart, Access-Token abgelaufen, Refresh-Token gültig. Erwartet: stiller Refresh, Sitzung persistiert. Tatsächlich (berichtet): Reauth mit neuem `dhllogin://`-Code.
- Refresh liefert 200 ohne `id_token`. Erwartet: altes `id_token` bleibt, Cookie `dhli` wird weiter gesendet. Tatsächlich: `id_token=None`, Folgeanfrage 401/403.
- Refresh scheitert mit Timeout oder HTTP 503. Erwartet: Sitzung unverändert, `UpdateFailed`, kein Reauth. Tatsächlich: abhängig vom Pfad (siehe H4).
- Randfall: Refresh-Token wirklich widerrufen (`invalid_grant`). Erwartet: Reauth (Preservation).

## Expected Behavior

### Preservation Requirements

**Unchanged Behaviors:**
- Gültige Amazon-Zugangsdaten ohne Zwischenschritt erzeugen weiterhin eine Sitzung, speichern sie und rufen die Bestellübersicht ab (3.1).
- TOTP-Codes nach RFC 6238 werden weiterhin automatisch erzeugt und gesendet (3.2).
- CAPTCHA wird weiterhin nicht automatisch gelöst, der Nutzer wird zur manuellen Aktion aufgefordert (3.3).
- `parse_orders` und die Registry-Zusammenführung bleiben unverändert (3.4, 3.9).
- Zugangsdaten, OTP, Cookies, Tokens und HTML werden weiterhin nicht oder nur maskiert protokolliert (3.5).
- Alle Stores aus `amazon_stores` bleiben unterstützt (3.6).
- Der `dhllogin://`-Code wird genau einmal eingelöst, danach werden Code und Verifier entfernt (3.7).
- Ein noch gültiges DHL-Access-Token wird ohne Refresh verwendet (3.8).
- Bei tatsächlich ungültiger DHL-Sitzung wird weiterhin Reauth ausgelöst (3.10).
- DHL-Geschäftskunden-Zugang mit `client_id` und `client_secret` bleibt unterstützt (3.11).

**Scope:**
Nicht betroffen sind alle Eingaben, die weder eine der oben genannten Amazon-Situationen noch einen DHL-Refresh nach Neustart berühren. Dazu gehören:
- Amazon-Seiten mit eindeutigem Erfolgsmarker und ohne Verifizierung
- Parsing von Bestellungen und Sendungen (Amazon und DHL)
- Entitäten, Registry, Poll-Intervall, Diagnostics

## Hypothesized Root Cause

### Amazon (aus Codeanalyse, hohe Sicherheit)

1. **Falsche Formularauswahl** (`_FormParser.handle_starttag`): `self.action` wird beim ersten `<form>` mit `action` gesetzt, `hidden` sammelt nur `type="hidden"`. Es gibt keine Zuordnung zu `name="signIn"`, und sichtbare Felder mit Vorbelegung (`value`) fehlen.
2. **Zu breite Zustandserkennung** (`detect_auth_state`): Prüft `captcha`, `otpcode`, `ap/signin`, `verification code` usw. als Teilstring im gesamten HTML. `detect_auth_challenge` nutzt zusätzlich allgemeine Wörter wie `email`, `sms`, `telefon`. Der Erfolgsmarker `js-yo-main-content` hat keinen Vorrang.
3. **Erfolg per Cookie-Anwesenheit:** Nach den POSTs gilt `state is None and cookies` als Erfolg. Eine unbekannte Seite wird nicht abgelehnt.
4. **Unvollständige Fehlerbehandlung:** `async_ensure_session` und `AmazonClient.async_fetch` fangen nur `ClientResponseError`. `ClientConnectionError` und `TimeoutError` laufen durch. Der Coordinator fängt sie später als `UpdateFailed`, der Config-Flow aber nicht.
5. **Cookies:** `AmazonSession.cookies` ist ein flaches Dict. Der Abruf setzt `Cookie` von Hand und verwirft `Set-Cookie`-Antworten. Es gibt keine Domain-/Pfadinformation und keine Persistierung rotierter Cookies. Der Abruf sendet nur `Accept` und `Accept-Language`, nicht den User-Agent aus `_AMAZON_UA`.
6. **Config-Flow:** Im Zweig `except ProviderUnavailable` wird `vol.Schema({})` mit festem Fehler `amazon_login_failed` angezeigt, ohne Ursache (`auth_challenge`/`auth_stage`) und ohne Eingabefelder.
7. **MFA/CVF-Formular:** `_prepare_otp_form` mischt Felder mehrerer Varianten (`code`, `otpCode`, `auth-mfa-otpcode`, `action=code`) und leitet die Action vom ersten Formular ab.

### DHL (unbestätigte Hypothesen)

Jede Hypothese wird vor dem Fix per Test oder Log geprüft. Bis dahin gilt keine als Ursache.

| ID | Hypothese | Begründung im Code | Verifikationsschritt (Test/Log) | Bei Bestätigung |
|----|-----------|--------------------|----------------------------------|-----------------|
| H1 | DHL lehnt den Refresh wegen des zusätzlichen `Authorization: Basic base64(client_id:)`-Headers ab (HTTP 400/401). Die Referenz sendet diesen Header nicht. | `async_refresh` setzt den Header immer, auch bei leerem Secret. | **Log:** Bei Debug-Logging Status und OAuth-Fehlercode (`error`, ohne Token) des Refresh protokollieren. **Test:** Unit-Test mit gemocktem `http.post`, der Header und Body des Refresh-Requests prüft (Header darf bei fehlendem Secret nicht gesetzt sein). **Live-Gegenprobe:** Refresh einmal mit und einmal ohne Header gegen das Token-Endpoint des Nutzers. | Header nur senden, wenn `client_secret` gesetzt ist (Geschäftskunden, 3.11). |
| H2 | Das Refresh-Token ist nach Rotation serverseitig ungültig, weil das rotierte Token nicht rechtzeitig oder gar nicht persistiert wurde (z. B. Fehler nach erfolgreichem Refresh, Neustart vor dem Schreiben). | `session_data` wird erst nach dem Abruf persistiert. `async_get_session` weist `self.session` zu, aber ein späterer Fehler im Client könnte vor `_persist_provider_session` liegen. Außerdem erzeugt `DHLProvider.async_fetch` pro Abruf neue `DHLAuth`-Objekte. | **Test:** Integrationstest, der nach erfolgreichem Refresh einen Fehler im Client simuliert und prüft, dass `entry.data[CONF_TOKEN]` das neue Refresh-Token enthält. **Log:** Zeitpunkt „refresh_ok“ und „session_persisted“ mit Maskierung (nur Längen/Flags). | Persistierung unmittelbar nach erfolgreichem Refresh (Callback), nicht erst am Ende des Abrufs. |
| H3 | Die Refresh-Antwort enthält kein `id_token`. Der Code setzt es auf `None`, das Cookie `dhli` fehlt, DHL antwortet 401/403 und der Coordinator löst Reauth aus. | `async_refresh` übernimmt `refresh_token` aus der alten Sitzung, `id_token` aber nicht. | **Test:** Unit-Test mit Antwort ohne `id_token`. Erwartung nach Fix: altes `id_token` bleibt. Auf unfixed Code schlägt der Test fehl. **Log:** Flag `id_token_in_refresh_response=true/false`. | `renewed.id_token = renewed.id_token or self.session.id_token`. |
| H4 | Beim Neustart ist das Netzwerk noch nicht bereit. Ein transienter Fehler oder eine 4xx-Antwort wird als „Sitzung abgelaufen“ gewertet und löst Reauth aus. | `async_refresh` wandelt jede 400/401/403 in `ProviderAuthError`. Verbindungs- und Timeout-Fehler sind nicht von echter Ablehnung getrennt. | **Test:** Refresh mit `ClientConnectionError`, `TimeoutError` und HTTP 503. Erwartung: kein `ConfigEntryAuthFailed`, Sitzung unverändert. **Log:** Fehlerklasse und Status beim Refresh (ohne Body). | Fehlerklassifikation: nur `invalid_grant` (bzw. eindeutige OAuth-Ablehnung) führt zu Reauth. |
| H5 | `entry.data` enthält beim Start keinen oder einen veralteten `token` (z. B. weil Reauth-/Setup-Pfad den Wert überschreibt oder `dhl_code_verifier`/Code-Entfernung andere Felder mitschreibt). | `_persist_provider_session` schreibt `entry.data` komplett neu. Config-Flow-Reauth schreibt `data` ebenfalls. | **Test:** Round-Trip-Test: Sitzung speichern, Coordinator neu erzeugen, `DHLProvider._session()` prüfen. **Log:** Beim Start Flags `token_present`, `refresh_token_present`, `expires_at_in_past` (keine Werte). | Persistierungspfad korrigieren, Schreibzugriffe nur für geänderte Schlüssel. |

**Vorgehen:** Zuerst Diagnoselogging (H1 bis H5, maskiert) und die Tests ergänzen. Mit den Logs aus einem echten Neustart oder mit den Testergebnissen wird bestimmt, welche Hypothesen zutreffen. Nur bestätigte Hypothesen führen zu einem Fix (siehe Abschnitt Fix Implementation). Ist keine bestätigt, wird neu hypothetisiert und der Nutzer informiert.

## Correctness Properties

Property 1: Bug Condition - Amazon-Login und -Abruf sind korrekt und eindeutig klassifiziert

_For any_ Amazon-Interaktion, bei der die Bug-Bedingung gilt (`isBugCondition_Amazon` liefert true), SHALL die korrigierte Implementierung das Anmeldeformular `signIn` bzw. das zum Schritt passende Formular samt allen `<input>`-Feldern verwenden, den Seitenzustand anhand eindeutiger Marker bestimmen (Erfolg: `js-yo-main-content` hat Vorrang), unbekannte Seiten nicht als Erfolg werten und keine Sitzung speichern, HTTP-, Verbindungs- und Timeout-Fehler einheitlich als `ProviderUnavailable` bzw. `ProviderAuthError` melden, im Config-Flow eine konkrete Ursache mit Wiederholungsformular anzeigen, beim Abruf den Browser-User-Agent senden, vollständige Cookies verwenden, rotierte Cookies persistieren und das Verifizierungsformular passend zur erkannten MFA- oder CVF-Variante aufbauen.

**Validates: Requirements 2.1, 2.2, 2.3, 2.4, 2.5, 2.6, 2.7, 2.8**

Property 2: Bug Condition - DHL-Sitzung überlebt den Neustart

_For any_ DHL-Start, bei dem ein Refresh-Token vorliegt und das Access-Token abgelaufen ist (`isBugCondition_DHL` liefert true), SHALL die korrigierte Implementierung die Sitzung ohne neuen `dhllogin://`-Code wiederherstellen, den Refresh gemäß Referenz ausführen (soweit durch die Verifikation bestätigt), ein fehlendes `id_token` aus der bisherigen Sitzung beibehalten, das rotierte Refresh-Token persistieren und bei transienten Fehlern (Netzwerk, Timeout, HTTP 5xx) die gespeicherte Sitzung unverändert lassen, den Fehler als vorübergehend melden und kein Reauth auslösen. Reauth wird nur bei eindeutiger Ablehnung des Refresh-Tokens (z. B. `invalid_grant`) ausgelöst.

**Validates: Requirements 2.9, 2.10, 2.11**

Property 3: Preservation - Amazon-Verhalten außerhalb der Bug-Bedingung

_For any_ Amazon-Interaktion, bei der die Bug-Bedingung NICHT gilt (`isBugCondition_Amazon` liefert false), SHALL die korrigierte Implementierung dasselbe Ergebnis liefern wie die ursprüngliche: Login ohne Zwischenschritte, automatischer TOTP, manuelles CAPTCHA, `parse_orders`, Registry-Merge, Maskierung in Logs und Diagnostics sowie alle unterstützten Stores.

**Validates: Requirements 3.1, 3.2, 3.3, 3.4, 3.5, 3.6**

Property 4: Preservation - DHL-Verhalten außerhalb der Bug-Bedingung

_For any_ DHL-Interaktion, bei der die Bug-Bedingung NICHT gilt (`isBugCondition_DHL` liefert false), SHALL die korrigierte Implementierung dasselbe Ergebnis liefern wie die ursprüngliche: Einmal-Einlösung des `dhllogin://`-Codes mit anschließender Entfernung von Code und Verifier, Nutzung eines noch gültigen Access-Tokens ohne Refresh, unveränderte Sendungsabfrage und Registry, Reauth bei tatsächlich ungültiger Sitzung sowie Geschäftskunden-Zugang mit `client_id` und `client_secret`.

**Validates: Requirements 3.7, 3.8, 3.9, 3.10, 3.11, 3.5**

## Fix Implementation

### Changes Required

Annahme: Die Amazon-Ursachenanalyse trifft zu. Die DHL-Änderungen D1 bis D3 sind ursachenunabhängig und risikoarm. D4 bis D6 werden erst nach bestätigter Hypothese umgesetzt.

#### Amazon

**File**: `custom_components/paket_zentrale/providers/amazon/auth.py`

**Funktionen**: `_FormParser`, `AmazonAuth._form`, `_prepare_otp_form`, `async_submit_pending_otp`, `async_ensure_session`, `_post_form`

**Specific Changes**:
1. **Formularparser (A1):** `_FormParser` sammelt alle Formulare (`name`, `id`, `action`, Felder mit `value`). Neue Auswahl: bevorzugt `name="signIn"`, sonst das Formular mit Passwort-/E-Mail-Feld, sonst das erste Formular mit `action`. Alle `<input>`-Felder mit `value` werden übernommen (wie Referenz), `submit`, `button` und `image` bleiben ausgenommen.
2. **Erfolgserkennung (A3):** Erfolg nur bei Marker `js-yo-main-content` (oder gleichwertigem eindeutigem Marker der Bestellseite). Andernfalls neuer Zustand `unknown_page`: `ProviderAuthError` mit sicherer Ursache (`auth_stage="unknown_page"`), keine Speicherung.
3. **Fehlerbehandlung (A4):** `async_ensure_session` und `_post_form` fangen zusätzlich `ClientConnectionError`/`ClientError` und `TimeoutError` und mappen sie auf `ProviderUnavailable`. Keine Protokollierung von Zugangsdaten, Cookies oder HTML.
4. **MFA/CVF (A5):** `_prepare_otp_form` erkennt die Variante (MFA: `auth-mfa-form`/`auth-mfa-otpcode`, CVF: `/ap/cvf/`) und baut das Formular getrennt: MFA mit `otpCode`, `rememberDevice`, `deviceId`; CVF mit `code`, `action=code` an `/ap/cvf/verify` bzw. die Formular-Action. Action wird aus dem erkannten Formular abgeleitet.
5. **Cookies (A6):** `AmazonSession` speichert Cookies als Liste von Objekten (`name`, `value`, `domain`, `path`, `secure`) und liest weiterhin das alte flache Format (Rückwärtskompatibilität). Eine Hilfsfunktion überträgt sie in den Cookie-Jar der `ClientSession` (statt manuellem `Cookie`-Header).

**File**: `custom_components/paket_zentrale/providers/amazon/parser.py`

**Funktionen**: `detect_auth_state`, `detect_auth_challenge`

**Specific Changes**:
1. **Marker-Priorität (A2):** Reihenfolge: (1) `js-yo-main-content` → authentifiziert (`None`). (2) CAPTCHA nur bei `captcha-placeholder`, `validateCaptcha`, `cvf_captcha` oder `/errors/validateCaptcha`. (3) Verifizierung nur bei strukturellen Markern (Formular/Input mit `auth-mfa`, `cvf`, `otpCode`), nicht bei Fließtext. (4) `login_required` bei `auth-workflow` oder Formular `signIn`. Allgemeine Wörter (`email`, `sms`, `telefon`, `captcha` als freier Teilstring) entfallen aus der Zustandsbestimmung.
2. `detect_auth_challenge` bleibt rein beschreibend und richtet sich nach dem Zustand aus `detect_auth_state`.

**File**: `custom_components/paket_zentrale/providers/amazon/client.py`

**Funktion**: `AmazonClient.async_fetch`

**Specific Changes**:
1. **Header (A7):** Nutzt `AmazonAuth._headers(base)` (inkl. `User-Agent`) statt der eigenen zwei Header.
2. **Cookie-Rotation (A8):** Nach erfolgreichem Abruf werden Cookies aus dem Jar gelesen und in `auth.session` übernommen. Der Coordinator persistiert sie über `_persist_provider_session`.
3. **Fehler (A4):** `except (ClientResponseError, ClientError, TimeoutError)` → `ProviderUnavailable`. Statuscodes 401/403 bleiben `ProviderAuthError`.
4. Die gemeinsame Auswertung (Erst- und Wiederholungsabruf) wird in eine Hilfsmethode ausgelagert, damit beide Pfade dieselbe Klassifikation nutzen. Das Verhalten bleibt, nur die Duplizierung entfällt.

**File**: `custom_components/paket_zentrale/config_flow.py`

**Funktion**: `_async_amazon_login` (Zweige `ProviderAuthError`, `ProviderUnavailable`)

**Specific Changes**:
1. **Ursache anzeigen (A9):** Neue Fehlerschlüssel in `strings.json` und `translations/de.json`: `amazon_captcha_required`, `amazon_credentials_rejected`, `amazon_unavailable`, `amazon_unknown_page`. Mapping über `auth.auth_stage` und `auth.auth_challenge`.
2. **Wiederholung (A10):** Statt `vol.Schema({})` wird das Formular mit den Eingabefeldern erneut angezeigt (Benutzername, Passwort, Store, optional TOTP-Secret), auch im Reauth-Pfad (`_show_amazon_reauth_form`).
3. Unbehandelte `ClientError`/`TimeoutError` im Flow werden abgefangen und auf `amazon_unavailable` abgebildet.

#### DHL

**File**: `custom_components/paket_zentrale/providers/dhl/auth.py`

**Funktionen**: `DHLAuth.async_refresh`, `DHLAuth.async_get_session`

**Specific Changes**:
1. **D1 (ursachenunabhängig) - `id_token` beibehalten (H3):** `renewed.id_token = renewed.id_token or self.session.id_token`. Entspricht 2.10.
2. **D2 (ursachenunabhängig) - Fehlerklassifikation (H4):** Refresh-Antwort wird ausgewertet: `invalid_grant` (OAuth-Fehlerfeld im JSON) → `ProviderAuthError`. HTTP 5xx, `ClientError`, `TimeoutError` → `ProviderUnavailable` mit unveränderter Sitzung. Andere 400/401/403 ohne `invalid_grant` werden als `ProviderUnavailable` mit Log (maskiert) behandelt, solange H1 nicht ausgeschlossen ist. Danach entscheidet das Ergebnis der Verifikation (siehe D4).
3. **D3 (ursachenunabhängig) - Diagnose-Logging (H1 bis H5):** Bei `debug` werden nur Flags und Statuscodes protokolliert (`refresh_status`, `oauth_error`, `id_token_in_response`, `refresh_token_rotated`, `token_present`, `expires_at_in_past`). Keine Tokenwerte.
4. **D4 (nur bei bestätigtem H1) - Header an Referenz angleichen:** `Authorization: Basic ...` nur senden, wenn `dhl_client_secret` nicht leer ist. Body bleibt `client_id`, `grant_type`, `refresh_token`. Geschäftskunden bleiben unverändert (3.11).

**File**: `custom_components/paket_zentrale/coordinator.py`

**Funktionen**: `_persist_provider_session`, `_async_update_data`

**Specific Changes**:
1. **D5 (nur bei bestätigtem H2) - Sofortige Persistierung:** Nach erfolgreichem Refresh sofort in `entry.data[CONF_TOKEN]` schreiben (Callback oder Aufruf direkt nach `async_get_session`), nicht erst am Ende des Abrufs.
2. **D6 (ursachenunabhängig) - Schutz vor Überschreiben (2.11):** `_persist_provider_session` überschreibt gespeicherte Sitzungsdaten nicht mit leeren Werten (`access_token` und `refresh_token` fehlen). Der Login-Code und der Verifier werden erst entfernt, wenn eine Sitzung mit `access_token` erfolgreich gespeichert wurde.
3. **D7 (nur bei bestätigtem H5):** Schreibzugriffe auf `entry.data` auf geänderte Schlüssel beschränken, damit Token nicht durch veraltete Kopien überschrieben wird.

**Reihenfolge:** A1 bis A10 und D1, D2, D3, D6 zuerst. D4, D5, D7 nur nach Verifikation der jeweiligen Hypothese.

## Testing Strategy

### Validation Approach

Zweistufig: Zuerst Gegenbeispiele auf dem **unfixed** Code erzeugen und die Ursachenhypothesen bestätigen oder widerlegen. Danach Fix-Prüfung (Bug-Bedingung) und Preservation-Prüfung (¬Bug-Bedingung). Tests liegen in `tests/` (vorhanden: `test_amazon_parser.py`, `test_dhl_parser.py`), HTTP wird mit gemockten `aiohttp`-Antworten simuliert. Es werden keine echten Zugangsdaten verwendet, Fixtures enthalten nur anonymisiertes HTML.

### Exploratory Bug Condition Checking

**Goal**: Gegenbeispiele vor dem Fix sichtbar machen und die Hypothesen bestätigen oder widerlegen. Bei Widerlegung wird neu hypothetisiert.

**Test Plan**: HTML-Fixtures und gemockte Token-Endpunkte erzeugen, die die Bug-Bedingung auslösen. Auf unfixed Code ausführen und Fehlverhalten beobachten.

**Test Cases**:
1. **Mehrere Formulare:** Login-Seite mit vorgeschaltetem Sprachformular und `signIn`. Prüft die gewählte Action (schlägt auf unfixed Code fehl).
2. **Teilstring-Falsch-Positiv:** Bestellseite mit `js-yo-main-content` und dem Text `captcha` in einem Skript. Prüft `detect_auth_state` (schlägt auf unfixed Code fehl).
3. **Unbekannte Zwischenseite mit Cookies:** Erwartet Fehler statt Sitzung (schlägt auf unfixed Code fehl).
4. **Verbindungs-/Timeout-Fehler im Login:** Mock wirft `ClientConnectionError` und `TimeoutError`. Erwartet `ProviderUnavailable` (schlägt auf unfixed Code fehl).
5. **Cookie-Rotation:** Abruf mit `Set-Cookie`. Erwartet aktualisierte Cookies in `session_data` (schlägt auf unfixed Code fehl).
6. **MFA/CVF-Formular:** Fixtures beider Varianten. Prüft Feldmenge und Action (schlägt auf unfixed Code fehl).
7. **Config-Flow bei CAPTCHA:** Prüft Fehlerschlüssel und Eingabefelder des Formulars (schlägt auf unfixed Code fehl).
8. **DHL H3:** Refresh-Antwort ohne `id_token` (schlägt auf unfixed Code fehl).
9. **DHL H1:** Prüft Header und Body des Refresh-Requests. Dieser Test dokumentiert den Ist-Zustand und beweist allein nicht, dass der Header die Ursache ist. Das entscheidet die Live-Gegenprobe oder das Log.
10. **DHL H4:** Refresh mit `ClientConnectionError`, `TimeoutError`, HTTP 503. Erwartet kein Reauth (kann auf unfixed Code fehlschlagen).
11. **DHL H2/H5:** Round-Trip der Persistierung nach Refresh und simuliertem Folgefehler (kann auf unfixed Code fehlschlagen).

**Expected Counterexamples**:
- Falsche Action oder Mischformular bei mehreren Formularen.
- `captcha`/`login_required` bei regulären Seiten.
- Sitzung gespeichert bei `unknown_page`.
- Unbehandelte Ausnahme im Config-Flow bei Verbindungsfehlern.
- `id_token=None` nach Refresh ohne `id_token`.
- Mögliche Ursachen: siehe Hypothesized Root Cause (Amazon 1 bis 7, DHL H1 bis H5).

### Fix Checking

**Goal**: Für alle Eingaben mit Bug-Bedingung liefert der korrigierte Code das erwartete Verhalten.

**Pseudocode:**
```
FOR ALL input WHERE isBugCondition_Amazon(input) DO
  result := amazonFlow_fixed(input)
  ASSERT expectedBehaviorAmazon(result)
         -- richtige Formular-Action, eindeutige Klassifikation,
         -- keine Sitzung bei unknown_page, ProviderUnavailable bei Netzfehlern,
         -- konkrete Ursache im Flow, rotierte Cookies persistiert
END FOR

FOR ALL input WHERE isBugCondition_DHL(input) DO
  result := dhlRefresh_fixed(input)
  ASSERT expectedBehaviorDHL(result)
         -- Sitzung wiederhergestellt ODER (transienter Fehler
         -- AND Sitzung unverändert AND kein Reauth),
         -- id_token erhalten, Reauth nur bei invalid_grant
END FOR
```

### Preservation Checking

**Goal**: Für alle Eingaben ohne Bug-Bedingung liefert der korrigierte Code dasselbe Ergebnis wie der ursprüngliche.

**Pseudocode:**
```
FOR ALL input WHERE NOT isBugCondition_Amazon(input) DO
  ASSERT amazonFlow_original(input) = amazonFlow_fixed(input)
END FOR

FOR ALL input WHERE NOT isBugCondition_DHL(input) DO
  ASSERT dhlFlow_original(input) = dhlFlow_fixed(input)
END FOR
```

**Testing Approach**: Property-Based Testing (z. B. `hypothesis`) für Preservation, weil viele HTML- und Token-Varianten automatisch erzeugt werden und Randfälle auffallen, die Einzeltests übersehen.

**Test Plan**: Zuerst Verhalten auf unfixed Code für Nicht-Bug-Eingaben beobachten und festhalten, danach die Tests auf fixed Code ausführen.

**Test Cases**:
1. **Erfolgreicher Login ohne Zwischenschritt:** Einfaches Login-Formular führt weiterhin zu Sitzung und Abruf (3.1).
2. **TOTP automatisch:** Secret konfiguriert, Code wird erzeugt und gesendet (3.2).
3. **CAPTCHA manuell:** Echte CAPTCHA-Seite führt weiterhin zu `ProviderUnavailable` ohne Auto-Lösung (3.3).
4. **`parse_orders`-Ergebnisse:** Bestehende Fixtures liefern identische Parcels (3.4, 3.9).
5. **Log-Maskierung:** Weder Passwort, OTP, Cookies, Tokens noch HTML erscheinen in Logs (3.5).
6. **Stores:** Alle Stores aus 3.6 bilden gültige Basis-URLs.
7. **DHL Einmal-Einlösung:** Code wird einmal eingelöst, danach sind Code und Verifier entfernt (3.7).
8. **DHL gültiges Token:** Kein Refresh-Request (3.8).
9. **DHL widerrufenes Refresh-Token (`invalid_grant`):** Reauth wird ausgelöst (3.10).
10. **DHL Geschäftskunde:** Refresh mit `client_id` und `client_secret` funktioniert weiterhin (3.11).
11. **Altes Cookie-Format:** Gespeichertes flaches Cookie-Dict wird weiterhin gelesen (Migration).

### Unit Tests

- `_FormParser`/`_form`: Auswahl von `signIn`, Fallbacks, Feldübernahme.
- `detect_auth_state`: Marker-Priorität (Erfolg vor CAPTCHA/Login), reale Fixtures je Zustand, Falsch-Positiv-Fixtures.
- `_prepare_otp_form`: MFA- und CVF-Variante getrennt.
- `AmazonSession.from_value`/`as_dict`: neues und altes Format, Rotation.
- Fehlerabbildung: `ClientConnectionError`, `TimeoutError`, HTTP 4xx/5xx → `ProviderUnavailable`/`ProviderAuthError`.
- `DHLAuth.async_refresh`: Header/Body, `id_token`-Erhalt, `invalid_grant` vs. 5xx vs. Netzwerkfehler.
- `_persist_provider_session`: kein Überschreiben mit leeren Werten, Entfernung von Code und Verifier nur nach erfolgreicher Speicherung.

### Property-Based Tests

- Zufällig erzeugte Seiten mit `js-yo-main-content` und beliebig eingestreuten Teilstrings werden immer als authentifiziert klassifiziert.
- Zufällige Formularmengen mit genau einem `signIn`: Die gewählte Action ist immer die von `signIn`.
- Zufällige Cookie-Mengen: Serialisieren und Deserialisieren (neues Format) ist verlustfrei, das alte Format wird äquivalent gelesen.
- Zufällige DHL-Refresh-Antworten (mit/ohne `id_token`, mit/ohne rotiertes Refresh-Token): `id_token` und `refresh_token` sind nie leer, wenn die alte Sitzung Werte hatte.
- Zufällige Fehlerfolgen beim DHL-Refresh: Bei transienten Fehlern bleibt die gespeicherte Sitzung unverändert und es gibt kein Reauth.

### Integration Tests

- Config-Flow Amazon: Login mit mehreren Formularen, CAPTCHA, Verbindungsfehler, MFA/CVF, TOTP. Prüft angezeigte Fehlerschlüssel und erneute Eingabe.
- Coordinator Amazon: Abruf mit gespeicherter Sitzung, Cookie-Rotation wird in `entry.data` persistiert, abgelaufene Sitzung führt zu genau einem Wiederholungslogin.
- Coordinator DHL: Neustart-Simulation (neuer Coordinator mit gespeichertem `token`, abgelaufenes Access-Token) ohne Reauth. Transienter Refresh-Fehler führt zu `UpdateFailed`, die Sitzung bleibt erhalten. Nach Wiederherstellung des Netzwerks gelingt der nächste Refresh.
- **Verifikation der DHL-Hypothesen:** Ein dokumentierter manueller Test mit aktiviertem Debug-Logging: Neustart von Home Assistant bei abgelaufenem Access-Token, danach Auswertung der maskierten Log-Flags (D3). Das Ergebnis bestimmt, ob D4, D5 und D7 umgesetzt werden.
