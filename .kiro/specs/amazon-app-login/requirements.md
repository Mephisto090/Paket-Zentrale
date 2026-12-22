# Requirements Document

## Introduction

Die Home-Assistant-Integration „Paket-Zentrale“ (`custom_components/paket_zentrale`) ruft Amazon-Bestellungen über den Provider `providers/amazon` (`auth.py`, `client.py`, `parser.py`, `provider.py`) ab. Der heutige Web-Login ist ein Nachbau von `amazon.de/ap/signin` (iPhone-User-Agent, Formular-POSTs, automatisches TOTP aus dem hinterlegten Authenticator-Secret, Geräteauswahl `/ap/mfa/new-otp`).

**Problem (live belegt, Versionen 0.1.48 bis 0.1.53):** Der Login scheitert nach dem OTP-POST. Amazon liefert danach `/ap/signin` mit dem Hinweis „Diese Website benötigt JavaScript“ (`auth-js-alert-box`, kein Formular). Als Ursache wird eine Bot-Erkennung wegen fehlendem JavaScript-Geräte-Fingerabdruck **vermutet**. Das ist nicht bewiesen. Die Anfrage entspricht bereits der Referenz ioBroker.parcel. Die vorherige Spec `amazon-connect-dhl-session-persistence-fix` hat die Formular-, Marker- und Fehlerbehandlung des Web-Logins bereits korrigiert und die Ursache damit nicht beseitigt.

**Ziel:** Der Login erfolgt zusätzlich über den Weg der Amazon-Apps (Geräte-Registrierung), wie ihn `aioamazondevices` (Alexa Devices in Home Assistant Core), `alexapy` und `audible` verwenden. Der Nutzer meldet sich einmalig mit E-Mail, Passwort und TOTP (aus dem Secret) oder manuellem OTP an. Die Integration registriert sich als Gerät, erhält ein langlebiges Refresh-Token und erzeugt daraus bei Bedarf Website-Cookies für die konfigurierten Amazon-Shops. Mit diesen Cookies wird die Bestellübersicht abgerufen. Der Nutzer muss nichts aus dem Browser kopieren.

**Abgrenzung:**
- Das bestehende Parsing der Bestellseiten (`parse_orders`) bleibt unverändert.
- Der Browser-Cookie-Import bleibt als Fallback erhalten.
- Diese Spec enthält keine Code-Änderungen. Technische Details (Endpunkte, Parameter, Modulaufteilung) gehören in die Design-Phase.
- Annahmen sind im Abschnitt „Offene Punkte“ als solche gekennzeichnet und werden nicht als Fakten behandelt.

## Glossary

- **Paket_Zentrale**: Die Home-Assistant-Custom-Integration `paket_zentrale`.
- **Amazon_Provider**: Der Provider unter `providers/amazon`, der Amazon-Bestellungen abruft und in die Parcel-Registry überführt.
- **Config_Flow**: Der Home-Assistant-Konfigurationsdialog der Integration inklusive Reauth-Schritten.
- **App_Login**: Der Anmeldeweg über die Geräte-Registrierung nach dem Vorbild der Amazon-Apps (`aioamazondevices`, `alexapy`, `audible`).
- **Web_Login**: Der bisherige Anmeldeweg über den Nachbau von `/ap/signin` mit Formular-POSTs.
- **Geräteregistrierung**: Der einmalige Vorgang, bei dem Paket_Zentrale sich im Amazon-Konto als Gerät registriert.
- **Refresh_Token**: Das von Amazon bei der Geräteregistrierung ausgegebene langlebige Token, aus dem Zugriffstoken und Website-Cookies erzeugt werden.
- **Website_Cookies**: Die Amazon-Sitzungscookies, mit denen die Bestellübersicht eines Shops abgerufen wird.
- **Cookie_Austausch**: Der Vorgang, bei dem aus dem Refresh_Token Website_Cookies für einen Amazon-Shop erzeugt werden.
- **Shop**: Eine Amazon-Domain aus `amazon_stores` (`amazon.de`, `.at`, `.fr`, `.it`, `.es`, `.nl`, `.pl`, `.se`, `.com.be`).
- **TOTP_Secret**: Das im Config-Entry hinterlegte Authenticator-Secret (`amazon_totp_secret`), aus dem RFC-6238-Codes erzeugt werden.
- **Manueller_OTP**: Ein vom Nutzer eingegebener Einmalcode (SMS, E-Mail oder Authenticator).
- **Config_Entry**: Der Home-Assistant-Konfigurationseintrag mit `entry.data`.
- **Browser_Cookie_Import**: Der bestehende Fallback, bei dem der Nutzer Cookies aus dem Browser in das Feld `token` einträgt.
- **Legacy_Eintrag**: Ein bestehender Amazon-Config-Entry, der Web-Cookies in `entry.data[token]` speichert und keine Geräteregistrierung besitzt.
- **Sensible_Daten**: Passwort, TOTP_Secret, OTP-Codes, Refresh_Token, Zugriffstoken, Website_Cookies, Geräte-Seriennummer und rohes HTML.
- **Diagnostics_Modul**: Das Modul `diagnostics.py` der Integration, das Diagnosedaten für Home Assistant bereitstellt.
- **Ursachenschlüssel**: Ein Fehlerschlüssel im Config_Flow, der die Fehlerursache für den Nutzer benennt.
- **Gerätename**: Der im Amazon-Konto sichtbare Name der registrierten Geräteinstanz.
- **Korrelations-ID**: Zufällige Kennung eines Login-Versuchs, die alle zugehörigen Logzeilen verbindet und keine Kontoangaben enthält.
- **Ereignisname**: Fester, maschinenlesbarer Name einer Logzeile (z. B. `amazon_login_otp_submit`).
- **Login-Verlauf**: Zeitlich geordnete Liste der Ereignisse (Ereignisname, Schritt-Nummer, Status, Zeitpunkt) des letzten Login-Versuchs, ohne Werte.
- **Freigabehinweis**: Seite von Amazon während der Anmeldung, die eine Bestätigung in der Amazon-App oder über einen Link in einer E-Mail verlangt (Merkmale `resend-approval-alert` bzw. `resend-approval-form`).
- **Ziffernarmes_Format**: Darstellung von HTTP-Status (Textphrase, z. B. `Forbidden`), Dauer (Sekunden mit einer Nachkommastelle und Suffix `s`, z. B. `1.2s`) und Antwortlänge (Mantisse mit einer Nachkommastelle, Exponent und `B`, z. B. `4.8e4B`) in Logzeilen. Die Darstellung enthält nie eine Ziffernfolge ab drei Ziffern. Die genaue Form ist im Design festgelegt.
- **Geräte-Hinweis_README**: Der Abschnitt „Inoffizielle Amazon-Schnittstelle und Geräteregistrierung“ in der README der Integration.

## Requirements

### Requirement 1: Einrichtung per App_Login

**User Story:** As a Nutzer, I want mich einmalig mit E-Mail, Passwort und Authenticator-Daten bei Amazon anmelden, so that die Integration dauerhaft Bestellungen abrufen kann, ohne dass ich Cookies kopieren muss.

#### Acceptance Criteria

1. WHEN ein Nutzer im Config_Flow Amazon als Provider mit E-Mail und Passwort einrichtet, THE Amazon_Provider SHALL den App_Login als Standard-Anmeldeweg ausführen.
2. WHEN der App_Login erfolgreich abgeschlossen wird, THE Config_Flow SHALL einen Config_Entry mit den Daten der Geräteregistrierung anlegen.
3. THE Config_Flow SHALL für die Einrichtung dieselben Eingabefelder wie bisher anbieten (E-Mail, Passwort, optionales TOTP_Secret, Shop-Auswahl) und kein zusätzliches Pflichtfeld einführen.
4. THE Config_Flow SHALL in der Einrichtung keine Eingabe von Cookies oder Tokens verlangen.
5. WHEN der App_Login abgeschlossen ist, THE Amazon_Provider SHALL die Bestellübersicht aller konfigurierten Shops mit Website_Cookies abrufen, die aus dem Refresh_Token erzeugt wurden.

### Requirement 2: Zweiter Faktor (TOTP automatisch, manueller OTP als Fallback)

**User Story:** As a Nutzer, I want, dass der zweite Faktor automatisch beantwortet wird und ich sonst einen Code eingeben kann, so that die Anmeldung auch ohne hinterlegtes Secret möglich ist.

#### Acceptance Criteria

1. WHERE ein TOTP_Secret konfiguriert ist, WHEN Amazon während des App_Logins einen Authenticator-Code verlangt, THE Amazon_Provider SHALL den Code nach RFC 6238 erzeugen und ohne Nutzeraktion senden.
2. WHEN Amazon einen Code verlangt und kein TOTP_Secret konfiguriert ist, THE Config_Flow SHALL ein Formular zur Eingabe eines Manuellen_OTP anzeigen.
3. IF ein automatisch erzeugter TOTP-Code von Amazon abgelehnt wird, THEN THE Amazon_Provider SHALL den Code einmal mit dem direkt benachbarten 30-Sekunden-Zeitfenster erneut senden und danach den Ursachenschlüssel `amazon_otp_rejected` melden.
4. WHEN ein Nutzer einen Manuellen_OTP absendet, THE Amazon_Provider SHALL die laufende Anmeldung mit diesem Code fortsetzen, ohne die Anmeldung von vorn zu beginnen.
5. IF Amazon die Zustellung eines Codes per SMS oder E-Mail verlangt, THEN THE Config_Flow SHALL den Nutzer über den Zustellweg informieren und die Eingabe des Manuellen_OTP ermöglichen.
6. WHERE das TOTP_Secret ungültig formatiert ist, THE Config_Flow SHALL den Ursachenschlüssel `amazon_totp_secret_invalid` anzeigen, bevor eine Anfrage an Amazon gesendet wird.

### Requirement 3: Geräteregistrierung und Refresh_Token

**User Story:** As a Nutzer, I want, dass die Integration als eigenes Gerät in meinem Amazon-Konto auftaucht, so that ich sie dort erkenne und bei Bedarf widerrufen kann.

#### Acceptance Criteria

1. WHEN der App_Login erfolgreich ist, THE Amazon_Provider SHALL eine Geräteregistrierung durchführen und ein Refresh_Token speichern.
2. THE Amazon_Provider SHALL die Geräteregistrierung unter dem Gerätenamen „Paket-Zentrale“ ausführen, sofern Amazon einen frei wählbaren Gerätenamen zulässt (siehe Offener Punkt OP-6).
3. THE Amazon_Provider SHALL pro Config_Entry genau eine Geräteregistrierung erzeugen und bei Wiederholung der Anmeldung für denselben Entry die vorhandene Registrierung ersetzen, ohne weitere Registrierungen im Konto zu hinterlassen.
4. WHEN die Geräteregistrierung scheitert, THE Config_Flow SHALL keinen Config_Entry anlegen und den Ursachenschlüssel `amazon_registration_failed` anzeigen.

### Requirement 4: Website_Cookies aus dem Refresh_Token

**User Story:** As a Nutzer, I want, dass die Integration die nötigen Website-Cookies selbst erzeugt, so that die Bestellübersicht ohne manuelle Schritte abrufbar ist.

#### Acceptance Criteria

1. WHEN der Amazon_Provider die Bestellübersicht eines Shops abruft und keine gültigen Website_Cookies für diesen Shop vorliegen, THE Amazon_Provider SHALL per Cookie_Austausch Website_Cookies aus dem Refresh_Token für diesen Shop erzeugen.
2. THE Amazon_Provider SHALL Website_Cookies je Shop getrennt verwalten.
3. WHEN ein Abruf einen Shop erreicht und Amazon die Website_Cookies ablehnt (Login-Seite statt Bestellübersicht), THE Amazon_Provider SHALL genau einmal per Cookie_Austausch neue Website_Cookies erzeugen und den Abruf wiederholen.
4. WHEN neue oder von Amazon rotierte Website_Cookies vorliegen, THE Amazon_Provider SHALL diese im Config_Entry persistieren.
5. THE Amazon_Provider SHALL für den Abruf der Bestellübersicht denselben Seitentyp und dieselben Parser verwenden wie bisher, sodass `parse_orders` unverändert bleibt.
6. IF die per Cookie_Austausch erzeugten Website_Cookies die Bestellübersicht nicht freischalten, THEN THE Amazon_Provider SHALL den Ursachenschlüssel `amazon_cookie_exchange_insufficient` melden und den Browser_Cookie_Import als Alternative im Config_Flow anbieten (siehe Offener Punkt OP-1).

### Requirement 5: Automatische Erneuerung ohne Nutzeraktion

**User Story:** As a Nutzer, I want, dass abgelaufene Sitzungen unbemerkt erneuert werden, so that ich mich nach der Einrichtung nicht mehr um Amazon kümmern muss.

#### Acceptance Criteria

1. WHEN ein Zugriffstoken abgelaufen ist, THE Amazon_Provider SHALL mit dem Refresh_Token ein neues Zugriffstoken erzeugen, ohne dass eine Nutzeraktion nötig ist.
2. WHEN Website_Cookies abgelaufen sind, THE Amazon_Provider SHALL sie gemäß Requirement 4 erneuern, ohne dass eine Nutzeraktion nötig ist.
3. WHEN Home Assistant neu startet, THE Amazon_Provider SHALL die gespeicherte Geräteregistrierung wiederverwenden und keine neue Anmeldung mit Passwort verlangen.
4. IF bei der Erneuerung ein Netzwerkfehler, ein Timeout oder ein HTTP-5xx-Status auftritt, THEN THE Amazon_Provider SHALL die gespeicherten Daten unverändert lassen, den Fehler als vorübergehend melden und den Abruf beim nächsten Intervall wiederholen.
5. IF Amazon das Refresh_Token als widerrufen oder ungültig zurückweist, THEN THE Amazon_Provider SHALL Reauth über Home Assistant auslösen.
6. WHEN die Erneuerung erfolgreich ist, THE Amazon_Provider SHALL ein von Amazon rotiertes Refresh_Token im Config_Entry persistieren.

### Requirement 6: Reauth nur bei widerrufenem Gerät oder ungültigem Token

**User Story:** As a Nutzer, I want nur dann zur erneuten Anmeldung aufgefordert werden, wenn es wirklich nötig ist, so that die Integration nicht grundlos Benachrichtigungen erzeugt.

#### Acceptance Criteria

1. THE Amazon_Provider SHALL Reauth ausschließlich auslösen, wenn Amazon das Refresh_Token oder die Geräteregistrierung eindeutig zurückweist (Gerät im Konto entfernt, Token widerrufen, Passwort geändert mit Token-Invalidierung).
2. IF eine Anfrage an Amazon wegen CAPTCHA, Netzwerkfehler, Timeout, HTTP-5xx oder unbekannter Antwortseite scheitert, THEN THE Amazon_Provider SHALL keinen Reauth auslösen und den Fehler als vorübergehend melden.
3. WHEN Reauth ausgelöst wird, THE Config_Flow SHALL gespeicherte E-Mail, Passwort, Shop-Auswahl und TOTP_Secret als Vorgabe verwenden, sodass der Nutzer nur fehlende Angaben ergänzen muss.
4. WHEN der Reauth erfolgreich abgeschlossen wird, THE Config_Flow SHALL die bestehende Geräteregistrierung im Config_Entry durch die neue ersetzen und die zugehörigen Entitäten und die Parcel-Registry unverändert lassen.

### Requirement 7: Klare Fehlerursachen

**User Story:** As a Nutzer, I want die konkrete Fehlerursache sehen, so that ich weiß, was ich korrigieren muss.

#### Acceptance Criteria

1. IF Amazon E-Mail oder Passwort ablehnt, THEN THE Config_Flow SHALL den Ursachenschlüssel `amazon_credentials_rejected` anzeigen und die erneute Eingabe ermöglichen.
2. IF Amazon einen Einmalcode ablehnt, THEN THE Config_Flow SHALL den Ursachenschlüssel `amazon_otp_rejected` anzeigen und die erneute Eingabe ermöglichen.
3. IF Amazon ein CAPTCHA verlangt, THEN THE Config_Flow SHALL den Ursachenschlüssel `amazon_captcha_required` anzeigen, das CAPTCHA nicht automatisch lösen und auf den Browser_Cookie_Import als Alternative hinweisen.
4. IF Amazon nicht erreichbar ist (Verbindungsfehler, Timeout, HTTP-5xx), THEN THE Config_Flow SHALL den Ursachenschlüssel `amazon_unavailable` anzeigen und die Wiederholung ermöglichen.
5. IF Amazon eine unbekannte Antwortseite liefert, THEN THE Config_Flow SHALL den Ursachenschlüssel `amazon_unknown_page` anzeigen, keinen Config_Entry anlegen und eine unterscheidbare, strukturelle und maskierte Zusammenfassung der Seite für das Debug-Log gemäß Requirement 17 bereitstellen.
6. THE Config_Flow SHALL alle Ursachenschlüssel in `strings.json` und in den Übersetzungen unter `translations` mit deutschem und englischem Text hinterlegen.
7. IF beim App_Login eine unbehandelte Ausnahme auftritt, THEN THE Config_Flow SHALL den Ursachenschlüssel `amazon_unknown_error` anzeigen und nur den Ausnahmetyp ohne Sensible_Daten protokollieren.
8. IF Amazon während des App_Logins einen Freigabehinweis liefert, THEN THE Config_Flow SHALL den Ursachenschlüssel `amazon_approval_required` anzeigen, dessen Text in `strings.json` und `translations/de.json` den Nutzer bittet, die Anmeldung in der Amazon-App oder über den Link in der E-Mail von Amazon zu bestätigen und danach erneut auf OK zu klicken, und keinen Config_Entry anlegen.
9. WHEN der Nutzer nach `amazon_approval_required` auf OK klickt, THE Amazon_Provider SHALL die laufende Anmeldung im selben Flow fortsetzen, ohne dass der Nutzer das Passwort erneut eingibt (Einschränkung: ob Amazon die laufende Sitzung fortsetzt, ist offen, siehe OP-15).
10. WHEN der Amazon_Provider einen Freigabehinweis erkennt, THE Amazon_Provider SHALL das Ereignis `amazon_login_approval_required` und bei jeder Wiederholung das Ereignis `amazon_login_approval_retry` gemäß Requirement 17 protokollieren.

### Requirement 8: Sichere Speicherung

**User Story:** As a Nutzer, I want, dass meine Amazon-Zugangsdaten sicher abgelegt werden, so that sie nicht versehentlich offengelegt werden.

#### Acceptance Criteria

1. THE Amazon_Provider SHALL das Refresh_Token, die Gerätedaten der Geräteregistrierung und die Website_Cookies ausschließlich in `entry.data` des Config_Entry speichern.
2. THE Amazon_Provider SHALL keine Sensiblen_Daten in `entry.options`, in Entitätsattributen, in Zustandswerten oder in Home-Assistant-Dateien außerhalb des Config_Entry-Speichers ablegen.
3. THE Diagnostics_Modul SHALL Sensible_Daten in den Diagnosedaten durch einen Platzhalter ersetzen (Inhalt des Diagnose-Downloads: siehe Requirement 17.11 und 17.12).
4. WHEN der Nutzer die Option „Debug-Protokollierung“ aktiviert, THE Amazon_Provider SHALL weiterhin keine Sensiblen_Daten protokollieren.
5. THE Amazon_Provider SHALL Anfragen an Amazon ausschließlich über HTTPS senden und die Zertifikatsprüfung nicht deaktivieren.

### Requirement 9: Keine Sensiblen_Daten in Logs

**User Story:** As a Nutzer, I want, dass in Logs keine Geheimnisse stehen, so that ich Logs bedenkenlos für Fehlermeldungen teilen kann.

#### Acceptance Criteria

1. THE Amazon_Provider SHALL Sensible_Daten in keiner Log-Ausgabe, Ausnahme-Nachricht oder Diagnoseausgabe im Klartext ausgeben.
2. THE Amazon_Provider SHALL URLs in Log-Ausgaben ohne Query-Werte protokollieren.
3. THE Amazon_Provider SHALL Seiteninhalte nur als strukturelle, maskierte Zusammenfassung protokollieren und niemals als vollständiges HTML.
4. FOR ALL Log-Ausgaben, die während eines App_Logins, einer Erneuerung oder eines Cookie_Austauschs entstehen, SHALL kein Ausgabetext einen Wert aus der Menge der Sensiblen_Daten enthalten (Property: Log-Maskierung; ergänzt durch Requirement 17.8 bis 17.10).

### Requirement 10: Sichtbarer Gerätename

**User Story:** As a Nutzer, I want die Integration im Amazon-Konto unter einem erkennbaren Namen sehen, so that ich sie dort verwalten oder entfernen kann.

#### Acceptance Criteria

1. WHEN die Geräteregistrierung erfolgt, THE Amazon_Provider SHALL den Gerätenamen „Paket-Zentrale“ verwenden.
2. WHERE mehrere Amazon-Config_Entries existieren, THE Amazon_Provider SHALL den Gerätenamen für jeden Entry eindeutig machen, indem er den Kontonamen des Entry anhängt.
3. THE Config_Flow SHALL im Abschlussschritt der Einrichtung den verwendeten Gerätenamen und den Hinweis anzeigen, dass die Registrierung im Amazon-Konto widerrufen werden kann.

### Requirement 11: Deregistrierung beim Entfernen (optional)

**User Story:** As a Nutzer, I want, dass beim Entfernen der Integration die Geräteregistrierung bei Amazon aufgehoben wird, so that im Konto keine toten Geräte zurückbleiben.

#### Acceptance Criteria

1. WHERE die Deregistrierung unterstützt wird (siehe Offener Punkt OP-5), WHEN der Nutzer einen Amazon-Config_Entry entfernt, THE Amazon_Provider SHALL die Geräteregistrierung bei Amazon aufheben.
2. IF die Deregistrierung scheitert (Netzwerkfehler, Token bereits ungültig), THEN THE Amazon_Provider SHALL das Entfernen des Config_Entry nicht blockieren und einen Hinweis protokollieren, der keine Sensiblen_Daten enthält.
3. WHEN ein Entry entfernt wird, THE Amazon_Provider SHALL alle lokal gespeicherten Sensiblen_Daten dieses Entry löschen.

### Requirement 12: Migration bestehender Amazon-Einträge

**User Story:** As a Nutzer mit bestehendem Amazon-Eintrag, I want, dass mein Eintrag nach dem Update weiter funktioniert, so that ich nichts neu einrichten muss und keine Daten verliere.

#### Acceptance Criteria

1. WHEN Home Assistant einen Legacy_Eintrag lädt, THE Amazon_Provider SHALL den Eintrag unverändert weiterbetreiben und seine gespeicherten Web-Cookies für den Abruf nutzen.
2. THE Amazon_Provider SHALL Legacy_Einträge nicht automatisch auf den App_Login umstellen, solange die gespeicherten Web-Cookies gültig sind.
3. WHEN die Web-Cookies eines Legacy_Eintrags ungültig werden, THE Config_Flow SHALL einen Reauth auslösen, der den App_Login anbietet und gespeicherte E-Mail, Passwort, Shop-Auswahl und TOTP_Secret vorbelegt.
4. WHEN die Migration eines Legacy_Eintrags auf den App_Login erfolgreich ist, THE Amazon_Provider SHALL Konto-Name, Shop-Auswahl, Poll-Intervall, Archiv-Einstellungen, Entitäten und die Parcel-Registry unverändert erhalten.
5. IF die Migration eines Legacy_Eintrags scheitert, THEN THE Amazon_Provider SHALL die bisherigen Web-Cookies im Config_Entry unverändert lassen.
6. THE Config_Entry SHALL ein Feld enthalten, das den Anmeldeweg des Eintrags unterscheidbar kennzeichnet (App_Login, Web_Login-Legacy, Browser_Cookie_Import).

### Requirement 13: Mehrere Amazon-Shops

**User Story:** As a Nutzer mit Bestellungen in mehreren Ländern, I want mehrere Shops mit einer Anmeldung abrufen, so that ich nicht pro Land einen Eintrag brauche.

#### Acceptance Criteria

1. THE Amazon_Provider SHALL die Shops `amazon.de`, `.at`, `.fr`, `.it`, `.es`, `.nl`, `.pl`, `.se` und `.com.be` wie bisher über `amazon_stores` unterstützen.
2. WHEN mehrere Shops konfiguriert sind, THE Amazon_Provider SHALL für jeden Shop Website_Cookies per Cookie_Austausch aus demselben Refresh_Token erzeugen.
3. IF der Cookie_Austausch für einen einzelnen Shop scheitert, THEN THE Amazon_Provider SHALL die übrigen Shops weiter abrufen und den Fehler dem betroffenen Shop zuordnen.
4. WHERE Amazon für einen Shop eine eigene Geräteregistrierung benötigt (siehe Offener Punkt OP-2), THE Amazon_Provider SHALL die zusätzlichen Registrierungen in demselben Config_Entry verwalten.
5. THE Amazon_Provider SHALL Bestellungen mehrerer Shops wie bisher in der Parcel-Registry zusammenführen.

### Requirement 14: Bestehendes Parsing bleibt erhalten

**User Story:** As a Nutzer, I want, dass erkannte Sendungen nach der Umstellung gleich aussehen, so that Automationen und Dashboards weiter funktionieren.

#### Acceptance Criteria

1. THE Amazon_Provider SHALL Bestellseiten weiterhin mit `parse_orders` auswerten und dabei dieselben Parcel-Felder liefern wie vor der Umstellung.
2. FOR ALL gespeicherten Beispiel-Bestellseiten aus der bestehenden Testbasis, SHALL `parse_orders` nach der Umstellung dasselbe Ergebnis liefern wie vor der Umstellung (Regressionsschutz).
3. THE Amazon_Provider SHALL Parcel-IDs so bilden, dass Sendungen eines Entry nach der Migration (Requirement 12) in der Registry nicht doppelt erscheinen.

### Requirement 15: Fallback Browser_Cookie_Import

**User Story:** As a Nutzer, bei dem der App_Login scheitert, I want weiterhin Browser-Cookies eintragen können, so that ich Amazon trotzdem nutzen kann.

#### Acceptance Criteria

1. THE Config_Flow SHALL den Browser_Cookie_Import weiterhin als Einrichtungs- und Reauth-Option anbieten.
2. WHEN ein Nutzer Browser-Cookies einträgt, THE Amazon_Provider SHALL diese wie bisher für den Abruf nutzen, ohne App_Login oder Geräteregistrierung auszuführen.
3. IF der App_Login mit `amazon_captcha_required`, `amazon_unknown_page` oder `amazon_registration_failed` scheitert, THEN THE Config_Flow SHALL den Wechsel zum Browser_Cookie_Import anbieten, ohne dass der Nutzer die Einrichtung abbrechen muss.
4. WHERE ein Eintrag den Browser_Cookie_Import nutzt, THE Amazon_Provider SHALL keine automatische Cookie-Erneuerung versprechen und bei Ablauf der Cookies Reauth auslösen.

### Requirement 16: Robustheit und Netzwerkverhalten

**User Story:** As a Nutzer, I want, dass Netzwerkprobleme die Integration nicht dauerhaft beschädigen, so that sie sich nach Störungen selbst erholt.

#### Acceptance Criteria

1. WHEN eine Anfrage an Amazon länger als 30 Sekunden dauert, THE Amazon_Provider SHALL die Anfrage abbrechen und als vorübergehenden Fehler melden.
2. THE Amazon_Provider SHALL keinen blockierenden Netzwerkzugriff im Home-Assistant-Event-Loop ausführen.
3. IF Amazon mit HTTP 429 oder einem Wiederholungshinweis antwortet, THEN THE Amazon_Provider SHALL den Abruf bis zum nächsten Poll-Intervall aussetzen.
4. THE Amazon_Provider SHALL pro Poll-Intervall höchstens einen Cookie_Austausch je Shop ausführen.

### Requirement 17: Diagnose und Debug-Logging

**User Story:** As a Nutzer und Entwickler, I want ein vollständiges, maskiertes Debug-Log des App_Logins, so that ein einziger Live-Versuch genügt, um die Ursache eines Fehlers zu bestimmen, und keine zusätzlichen Releases nur für neue Logzeilen nötig sind.

#### Acceptance Criteria

1. WHEN ein Schritt des App_Logins ausgeführt wird (Start, Anmeldeseite, Credentials, OTP-Erkennung, OTP-Absendung, Geräteregistrierung, Token-Erhalt, Token-Refresh, Cookie_Austausch je Shop, Bestellabruf je Shop), THE Amazon_Provider SHALL genau eine Debug-Zeile mit festem Ereignisnamen, fester Schritt-Nummer und der Korrelations-ID des Login-Versuchs ausgeben.
2. WHEN ein neuer Login-Versuch beginnt, THE Amazon_Provider SHALL eine neue Korrelations-ID erzeugen, die keine Sensiblen_Daten und keine Kontoangaben enthält, und diese in allen Debug-Zeilen dieses Versuchs verwenden.
3. WHEN der Amazon_Provider eine HTTP-Anfrage an Amazon sendet und die Antwort erhält, THE Amazon_Provider SHALL Methode, Host, Pfad, Query-Schlüssel ohne Query-Werte, HTTP-Status als Textphrase, Dauer in Sekunden und Antwortlänge, jeweils im Ziffernarmen_Format, Content-Type, Redirect-Ziele als Pfad, Namen gesetzter Cookies ohne Werte und die Namen der Antwort-JSON-Schlüssel ohne Werte protokollieren.
4. IF eine Antwort von Amazon nicht dem erwarteten Ergebnis des aktuellen Schritts entspricht, THEN THE Amazon_Provider SHALL eine strukturelle Zusammenfassung protokollieren.
5. WHEN die Antwort HTML ist, THE Amazon_Provider SHALL in der Zusammenfassung Seitentitel, Formular-IDs, Formularfeld-Namen ohne Werte, maskierte Amazon-Meldungstexte, auth-IDs, noscript-Hinweise und die Anzahl der Skripte angeben.
6. WHEN die Antwort JSON ist, THE Amazon_Provider SHALL in der Zusammenfassung die Schlüsselstruktur ohne Werte und die maskierten Codes aus `error` und `error_description` angeben.
7. WHEN der Config_Flow einen Ursachenschlüssel anzeigt, THE Amazon_Provider SHALL für diesen Ursachenschlüssel eine Zeile mit Ereignisname, Schritt-Nummer, HTTP-Status und Klassifikationsgrund protokollieren.
8. THE Amazon_Provider SHALL Passwort, Manuellen_OTP, TOTP_Secret, Refresh_Token, Zugriffstoken, Website_Cookies, E-Mail-Adresse, Geräte-Seriennummer, Kundennummer sowie Bestell- und Sendungsnummern in keiner Logzeile im Klartext ausgeben.
9. THE Amazon_Provider SHALL in jeder Logzeile jede Ziffernfolge ab drei Ziffern maskieren (Status, Dauer und Länge nach 17.3 erzeugen keine solche Ziffernfolge und sind daher von der Maskierung nicht betroffen).
10. FOR ALL Logzeilen, die der Amazon_Provider und der Config_Flow bei einem App_Login, einer Erneuerung oder einem Cookie_Austausch erzeugen, SHALL ein automatisierter Test prüfen, dass keine Logzeile Sensible_Daten, E-Mail-Adresse, Kundennummer, Bestellnummer, Sendungsnummer oder Ziffernfolge ab drei Ziffern im Klartext enthält (Property: Log-Maskierung).
11. WHEN der Nutzer den Diagnose-Download des Diagnostics_Moduls abruft, THE Diagnostics_Modul SHALL die Ereignisliste des letzten Login-Verlaufs mit höchstens 50 Einträgen ohne Werte ausgeben.
12. WHEN der Nutzer den Diagnose-Download abruft, THE Diagnostics_Modul SHALL den Token-Status ohne Werte ausgeben: Vorhandensein von Refresh_Token und Zugriffstoken, Ablaufzeit des Zugriffstokens sowie Zeitpunkt des letzten erfolgreichen Token-Refresh und des letzten erfolgreichen Cookie_Austauschs je Shop.
13. WHEN die Ereignisliste 50 Einträge erreicht hat und ein weiteres Ereignis anfällt, THE Diagnostics_Modul SHALL den ältesten Eintrag verwerfen.
14. THE Amazon_Provider SHALL das Debug-Logging über den Standard-Logger `custom_components.paket_zentrale.providers.amazon` steuerbar machen.
15. IF ein Schritt des App_Logins, eine Erneuerung oder ein Cookie_Austausch fehlschlägt, THEN THE Amazon_Provider SHALL genau eine Zeile auf WARNING-Level mit Ereignisname, Schritt-Nummer, Korrelations-ID und Klassifikationsgrund protokollieren.
16. WHILE ein App_Login, eine Erneuerung oder ein Cookie_Austausch ohne Fehler verläuft, THE Amazon_Provider SHALL keine Zeile auf WARNING-Level oder höher ausgeben.
17. THE Paket_Zentrale SHALL in der Dokumentation (README oder Spec) alle Ereignisnamen mit Schritt-Nummer, Bedeutung und je einem maskierten Beispiel für eine Debug-Zeile und eine WARNING-Zeile beschreiben.

### Requirement 18: Offenlegung der inoffiziellen Schnittstelle

**User Story:** As a Nutzer, I want in der README nachlesen, was der App_Login im Amazon-Konto bewirkt und welches Risiko er birgt, so that ich bewusst entscheide, ob ich ihn nutze, und das Gerät wieder entfernen kann.

#### Acceptance Criteria

1. THE Paket_Zentrale SHALL in der README einen Abschnitt „Inoffizielle Amazon-Schnittstelle und Geräteregistrierung“ enthalten.
2. THE Geräte-Hinweis_README SHALL offenlegen, dass der App_Login eine inoffizielle, von Amazon nicht dokumentierte Schnittstelle verwendet und sich dabei als Gerät der Alexa-App ausgibt.
3. THE Geräte-Hinweis_README SHALL offenlegen, dass sich Paket_Zentrale im Amazon-Konto als App-Gerät mit dem Namen „Paket-Zentrale“ registriert.
4. THE Geräte-Hinweis_README SHALL darauf hinweisen, dass die Nutzung gegen die Nutzungsbedingungen von Amazon verstoßen kann und zu Kontoeinschränkungen führen kann.
5. THE Geräte-Hinweis_README SHALL beschreiben, wie der Nutzer das Gerät „Paket-Zentrale“ im Amazon-Konto entfernt.
6. THE Geräte-Hinweis_README SHALL den Browser_Cookie_Import als Alternative ohne Geräteregistrierung nennen.

## Offene Punkte

Die folgenden Punkte sind nicht belegt. Sie sind keine Fakten und müssen in der Design-Phase (z. B. per Live-Test oder Quellcode-Analyse der Referenzbibliotheken) geklärt werden. Die Anforderungen oben sind so formuliert, dass sie unabhängig vom Ergebnis gelten, soweit nicht anders vermerkt.

- **OP-1: Genügen die getauschten Cookies für die Bestellübersicht?** Unbekannt ist, ob die per Cookie_Austausch erzeugten Cookies die Seite „Meine Bestellungen“ (`/gp/css/order-history` bzw. die aktuell abgerufene URL) freischalten oder ob Amazon dort eine erneute Anmeldung (Step-up) verlangt. Die Referenzbibliotheken nutzen die Cookies für andere Dienste (Alexa, Audible). Betrifft Requirement 4, 5 und 15.
- **OP-2: Marketplace- und Domain-Parameter für amazon.de.** Unbekannt ist, welche Parameter (Marketplace-ID, Domain, Sprache, Geräte-Typ, App-Name) für amazon.de und die übrigen Shops nötig sind und ob ein Refresh_Token shopübergreifend gilt oder je Shop eine eigene Registrierung nötig ist. Betrifft Requirement 3 und 13.
- **OP-3: Bot-Erkennung beim App_Login.** Es ist nicht belegt, dass der Login-Schritt des App_Logins nicht ebenfalls auf die „JavaScript benötigt“-Seite läuft, die den Web_Login blockiert. Die Ursache des Web_Login-Fehlers ist selbst nur vermutet. Wenn der App_Login dieselbe Sperre trifft, greifen Requirement 7.3 und 15.3 (Fallback). Dieser Punkt hat das höchste Risiko für den Nutzen der gesamten Spec und sollte zuerst per Prototyp geprüft werden.
- **OP-4: Rechts- und ToS-Risiko. Entschieden.** Die Nutzung einer inoffiziellen Amazon-Schnittstelle und das Nachahmen einer Amazon-App können gegen die Nutzungsbedingungen von Amazon verstoßen und zu Kontoeinschränkungen führen. Eine rechtliche Bewertung liegt nicht vor. Der Nutzer akzeptiert den Geräte-Typ der Alexa-App. Die Offenlegung erfolgt im README-Abschnitt nach Requirement 18 und im Abschlussschritt nach Requirement 10.3.
- **OP-5: Deregistrierung.** Unbekannt ist, ob und wie Amazon eine Deregistrierung per API zulässt und ob sie zuverlässig funktioniert. Requirement 11 ist deshalb optional (`WHERE`) formuliert.
- **OP-6: Frei wählbarer Gerätename.** Unbekannt ist, ob Amazon den bei der Registrierung übergebenen Gerätenamen im Konto unverändert anzeigt. Requirement 3.2 und 10 gelten nur, soweit Amazon dies zulässt.
- **OP-7: Lebensdauer des Refresh_Tokens.** Die Gültigkeitsdauer ist nicht belegt. Requirement 5 setzt nur voraus, dass sie deutlich länger als die der Website_Cookies ist.
- **OP-8: Abhängigkeit zu Fremdbibliotheken.** Offen ist, ob `aioamazondevices` oder `audible` als Abhängigkeit genutzt werden können (Lizenz, Wartung, Home-Assistant-Versionsvorgaben, Umfang des Funktionsumfangs) oder ob die benötigten Teile selbst implementiert werden. Die Entscheidung fällt im Design.
- **OP-9: Mehrere Konten und Rate-Limits.** Unbekannt ist, wie viele Geräteregistrierungen Amazon je Konto zulässt und ob häufige Cookie_Austausche zu Sperren führen. Betrifft Requirement 3.3, 13 und 16.
- **OP-11: Konflikt Requirement 17.3 und 17.9. Entschieden.** Status, Dauer und Länge werden im Ziffernarmen_Format protokolliert (Textphrase, `1.2s`, `4.8e4B`). Requirement 17.3 ist entsprechend angepasst, 17.9 bleibt unverändert.
- **OP-12: Freigabehinweis. Entschieden.** Eigener Ursachenschlüssel `amazon_approval_required` (Requirement 7.8 bis 7.10).
- **OP-15: Fortsetzung nach Freigabe.** Unbekannt ist, ob Amazon die laufende Anmeldung nach der Freigabe in der Amazon-App oder per E-Mail-Link fortsetzt, sodass das Passwort nicht erneut gesendet werden muss. Betrifft Requirement 7.9. Das Design sieht als Rückfall eine neue Anmeldung mit den im Flow gehaltenen Zugangsdaten vor.
