# Bugfix-Anforderungsdokument

## Introduction

Die Home-Assistant-Integration „Paket-Zentrale“ setzt den ioBroker-Adapter [TA2k/ioBroker.parcel](https://github.com/TA2k/ioBroker.parcel) für Home Assistant um. Zwei Fehler sind bekannt:

1. **Amazon (hohe Priorität):** Der Amazon-Provider kann keine Verbindung herstellen. Der Login im Config-Flow schlägt fehl oder liefert nur die generische Meldung `amazon_login_failed`. Auch eine bereits gespeicherte Sitzung führt beim Abruf der Bestellübersicht zu erneuter Anmeldung oder zu einer Fehlklassifizierung als CAPTCHA/OTP.
2. **DHL (niedrigere Priorität):** DHL funktioniert im Betrieb, aber nach einem Neustart von Home Assistant ist die Anmeldung verloren und der Nutzer muss einen neuen `dhllogin://`-Code eingeben (Reauth).

Der Vergleich mit der Referenz-Implementierung (`main.js` und `lib/dhlLogin.js` im ioBroker.parcel-Repo) zeigt bei Amazon mehrere Abweichungen. Für den DHL-Neustartfehler ist die Ursache ohne Live-Test nicht eindeutig. Die Anforderungen beschreiben deshalb das erwartete Verhalten. Die genaue Ursache wird in der Design-Phase per Test und Logs bestätigt.

Wichtige Befunde aus der Analyse (zur Einordnung, Details gehören ins Design):

- **Amazon, Formularauswertung:** Die Referenz ermittelt die Ziel-URL aus dem Formular `name="signIn"` und sammelt alle `<input>`-Felder mit `value`. Der Code nimmt das erste `<form>` mit `action` und sammelt nur `type="hidden"`-Felder. Auf Amazons Login-Seite mit mehreren Formularen kann so eine falsche Ziel-URL gewählt werden.
- **Amazon, Erfolgserkennung:** Die Referenz wertet nur den Marker `js-yo-main-content` als Erfolg und `auth-workflow` als „Login nötig“. Der Code erklärt jede Seite ohne negative Marker für erfolgreich. `detect_auth_state` meldet dagegen schon bei den Teilstrings `captcha`, `ap/signin` oder `otpcode` irgendwo im HTML einen Fehlerzustand. Das kann normale Seiten fälschlich als CAPTCHA oder Login-Seite einstufen.
- **Amazon, Abruf der Bestellungen:** Der Abruf sendet keinen Browser-User-Agent, die Referenz sendet einen. Alle Antworten laufen durch `raise_for_status()`, und nur `ClientResponseError` wird abgefangen. Verbindungs- und Timeout-Fehler im Config-Flow bleiben unbehandelt.
- **Amazon, Cookies:** Cookies werden als flaches Name-Wert-Dict gespeichert (ohne Domain, Pfad, Secure). Bei jedem Abruf wird eine neue `ClientSession` erzeugt. Von Amazon rotierte Cookies werden nach einem erfolgreichen Abruf nicht zurückgeschrieben. Die Referenz persistiert den vollständigen Cookie-Jar.
- **Amazon, Config-Flow:** Bei `ProviderUnavailable` (CAPTCHA, HTTP-Fehler) zeigt der Flow ein leeres Formular mit der generischen Meldung `amazon_login_failed`. Der Nutzer erfährt weder die Ursache noch kann er erneut versuchen.
- **DHL, Token-Refresh:** Die Referenz sendet beim Refresh nur `client_id`, `grant_type` und `refresh_token` ohne `Authorization`-Header und ersetzt die Sitzung vollständig (inklusive `id_token` für das Cookie `dhli`). Der Code sendet zusätzlich einen `Basic`-Header (mit leerem Secret) und behält ein fehlendes `id_token` nicht aus der alten Sitzung. Jede Abweichung kann zu 400/401 und damit zu Reauth führen.

## Bug Analysis

### Current Behavior (Defect)

1.1 WHEN ein Nutzer im Config-Flow Amazon-Zugangsdaten eingibt und die Amazon-Login-Seite mehrere Formulare enthält THEN the system wählt das erste Formular mit `action` statt des Anmeldeformulars (`signIn`) und sendet Zugangsdaten an eine falsche Ziel-URL oder mit unvollständigen Feldern, sodass der Login fehlschlägt.

1.2 WHEN Amazon nach dem Absenden der Zugangsdaten eine reguläre Seite liefert, die zufällig Begriffe wie `captcha`, `ap/signin`, `otpcode` oder `email` enthält THEN the system klassifiziert die Seite fälschlich als CAPTCHA, OTP- oder Login-Seite und bricht den Login mit einem Fehler ab.

1.3 WHEN Amazon nach dem Absenden der Zugangsdaten eine unbekannte Zwischenseite liefert (weder Bestellübersicht noch bekannter Fehlerzustand) und Cookies vorhanden sind THEN the system wertet den Login als erfolgreich und speichert eine nicht authentifizierte Sitzung.

1.4 WHEN der Login oder die Bestellübersicht eine HTTP-Antwort mit Fehlerstatus liefert oder ein Verbindungs- bzw. Timeout-Fehler auftritt (nicht `ClientResponseError`) THEN the system behandelt den Fehler uneinheitlich, im Config-Flow teils als unbehandelte Ausnahme, und liefert keine verwertbare Ursache.

1.5 WHEN der Login im Config-Flow mit `ProviderUnavailable` (z. B. CAPTCHA oder HTTP-Fehler) endet THEN the system zeigt ein leeres Formular mit der generischen Meldung `amazon_login_failed`, ohne Ursache und ohne Möglichkeit zur Wiederholung oder Korrektur.

1.6 WHEN die Bestellübersicht mit einer gespeicherten Amazon-Sitzung abgerufen wird THEN the system sendet keinen Browser-User-Agent und verwendet nur ein flaches Cookie-Dict aus einer neuen `ClientSession`, sodass Amazon die Sitzung ablehnen oder eine Login-/Bot-Prüfung ausliefern kann.

1.7 WHEN ein Abruf mit gespeicherter Amazon-Sitzung erfolgreich war und Amazon dabei Cookies rotiert THEN the system verwirft die rotierten Cookies und behält die ursprünglichen, sodass die Sitzung früher abläuft als nötig.

1.8 WHEN Amazon eine MFA- oder SMS/CVF-Verifizierung verlangt THEN the system sendet ein Formular, das aus Feldern mehrerer Varianten zusammengesetzt ist (`code`, `otpCode`, `auth-mfa-otpcode`, `action=code`) und die Ziel-URL aus dem ersten Formular der Seite ableitet, sodass die Bestätigung abgelehnt werden kann.

1.9 WHEN Home Assistant neu gestartet wird und das gespeicherte DHL-Access-Token abgelaufen ist THEN the system versucht einen Token-Refresh mit zusätzlichem `Basic`-Authorization-Header und verliert bei Ablehnung (HTTP 400/401/403) oder fehlendem `id_token` in der Antwort die Sitzung, löst Reauth aus und verlangt einen neuen `dhllogin://`-Code.

1.10 WHEN ein DHL-Token-Refresh erfolgreich ist, die Antwort aber kein `id_token` enthält THEN the system setzt `id_token` auf `None` und sendet kein `dhli`-Cookie mehr, sodass die DHL-Abfrage mit 401/403 scheitert und Reauth ausgelöst wird.

1.11 WHEN die DHL-Sitzung im Config-Entry gespeichert wurde und danach ein Refresh-Fehler oder Netzwerkfehler auftritt THEN the system überschreibt gespeicherte Sitzungsdaten ohne Prüfung (auch mit leeren Werten) und entfernt den Login-Code und den Code-Verifier, sodass keine Wiederherstellung ohne neuen Login möglich ist.

### Expected Behavior (Correct)

2.1 WHEN ein Nutzer im Config-Flow Amazon-Zugangsdaten eingibt und die Login-Seite mehrere Formulare enthält THEN the system SHALL das Anmeldeformular (`signIn`) bzw. das passende Formular des jeweiligen Schritts auswählen und Zugangsdaten mit allen zugehörigen Formularfeldern an dessen Ziel-URL senden, wie in der Referenz-Implementierung.

2.2 WHEN Amazon nach dem Absenden der Zugangsdaten eine Seite liefert THEN the system SHALL den Zustand anhand eindeutiger Marker bestimmen (Erfolg: `js-yo-main-content`; Login nötig: `auth-workflow`/Anmeldeseite; CAPTCHA: `captcha-placeholder`/`validateCaptcha`; Verifizierung: bekannte OTP/CVF-Marker) und SHALL reguläre Seiten nicht allein wegen verstreuter Teilstrings als Fehlerzustand einstufen.

2.3 WHEN Amazon eine unbekannte Zwischenseite liefert THEN the system SHALL den Login nicht als erfolgreich werten, keine Sitzung speichern und einen unterscheidbaren Fehlerzustand mit sicherer Ursachenangabe melden.

2.4 WHEN beim Login oder Abruf ein HTTP-Fehlerstatus, ein Verbindungsfehler oder ein Timeout auftritt THEN the system SHALL den Fehler einheitlich als „Provider nicht erreichbar“ bzw. „Authentifizierung nötig“ klassifizieren, keine unbehandelte Ausnahme auslösen und Zugangsdaten, Cookies und HTML nicht protokollieren.

2.5 WHEN der Login im Config-Flow mit CAPTCHA, HTTP-Fehler oder Nichtakzeptanz der Zugangsdaten endet THEN the system SHALL im Config-Flow ein bedienbares Formular mit der konkreten Ursache (z. B. CAPTCHA manuell lösen, Zugangsdaten falsch, Amazon nicht erreichbar) anzeigen und eine erneute Eingabe ermöglichen.

2.6 WHEN die Bestellübersicht abgerufen wird THEN the system SHALL einen Browser-User-Agent und passende Header wie in der Referenz senden, und SHALL die gespeicherte Sitzung mit vollständigen Cookie-Informationen (Name, Wert, Domain, Pfad) verwenden.

2.7 WHEN ein Abruf mit gespeicherter Amazon-Sitzung erfolgreich war THEN the system SHALL von Amazon rotierte Cookies übernehmen und im Config-Entry persistieren.

2.8 WHEN Amazon eine MFA- oder SMS/CVF-Verifizierung verlangt THEN the system SHALL das Bestätigungsformular passend zur erkannten Variante aufbauen (MFA: `otpCode`, `rememberDevice`, `deviceId`; CVF: `code`, `action=code` an `/ap/cvf/verify` bzw. die Formular-Action), den Code senden und bei Erfolg die Sitzung speichern.

2.9 WHEN Home Assistant neu gestartet wird und eine gespeicherte DHL-Sitzung mit Refresh-Token existiert THEN the system SHALL die Sitzung ohne neue Anmeldung wiederherstellen, indem der Refresh gemäß Referenz-Implementierung (`client_id`, `grant_type`, `refresh_token`) ausgeführt und die neue Sitzung samt rotiertem Refresh-Token persistiert wird.

2.10 WHEN ein DHL-Token-Refresh erfolgreich ist, die Antwort aber kein `id_token` enthält THEN the system SHALL das bisherige `id_token` beibehalten und das `dhli`-Cookie weiterhin senden.

2.11 WHEN beim DHL-Refresh ein vorübergehender Fehler (Netzwerk, Timeout, HTTP 5xx) auftritt THEN the system SHALL die gespeicherte Sitzung unverändert behalten, den Fehler als vorübergehend melden und erneut versuchen, ohne Reauth auszulösen. Nur bei eindeutiger Ablehnung des Refresh-Tokens (z. B. `invalid_grant`) SHALL Reauth ausgelöst werden.

### Unchanged Behavior (Regression Prevention)

3.1 WHEN Amazon-Zugangsdaten gültig sind und der Login ohne Zwischenschritte gelingt THEN the system SHALL CONTINUE TO eine Sitzung erzeugen, speichern und die Bestellübersicht abrufen.

3.2 WHEN Amazon einen TOTP-Code verlangt und ein gültiges Authenticator-Secret konfiguriert ist THEN the system SHALL CONTINUE TO den Code per RFC 6238 erzeugen und automatisch senden.

3.3 WHEN Amazon ein CAPTCHA verlangt THEN the system SHALL CONTINUE TO den Login nicht automatisch lösen und den Nutzer zur manuellen Aktion auffordern.

3.4 WHEN die Bestellübersicht normale Bestellungen enthält THEN the system SHALL CONTINUE TO Sendungen parsen (`parse_orders`) und in der Registry zusammenführen.

3.5 WHEN Zugangsdaten, OTP-Codes, Cookies, Tokens oder HTML verarbeitet oder protokolliert werden THEN the system SHALL CONTINUE TO diese Werte maskieren bzw. nicht in Logs und Diagnosedaten ausgeben.

3.6 WHEN der Amazon-Marktplatz (`amazon_stores`) konfiguriert ist THEN the system SHALL CONTINUE TO die Stores `amazon.de`, `.at`, `.fr`, `.it`, `.es`, `.nl`, `.pl`, `.se`, `.com.be` unterstützen.

3.7 WHEN ein DHL-Login per `dhllogin://`-Code im Config-Flow durchgeführt wird THEN the system SHALL CONTINUE TO den Code genau einmal einlösen, die Sitzung speichern und den Code sowie den Verifier danach entfernen.

3.8 WHEN das DHL-Access-Token noch gültig ist THEN the system SHALL CONTINUE TO die gespeicherte Sitzung ohne Refresh verwenden.

3.9 WHEN DHL Sendungen und Briefavisen abgerufen werden THEN the system SHALL CONTINUE TO die Sendungen parsen und die bestehende Parcel-Registry unverändert fortführen.

3.10 WHEN die DHL-Sitzung tatsächlich ungültig ist (Refresh-Token abgelaufen oder widerrufen) THEN the system SHALL CONTINUE TO Reauth über Home Assistant auslösen.

3.11 WHEN DHL mit Geschäftskunden-Zugang (`client_id` und `client_secret`) eingerichtet ist THEN the system SHALL CONTINUE TO diese Zugangsart unterstützen.
