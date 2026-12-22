# Task 3.7: DHL-Hypothesen (Stand: ohne Live-Zugriff)

Grundlage: `pytest tests/test_dhl_auth.py` (5 bestanden, 1 fehlgeschlagen) und Codeauswertung von `providers/dhl/auth.py`, `providers/dhl/provider.py`, `coordinator.py` (`_persist_provider_session`), `config_flow.py`.
Es wurde kein Produktivcode geändert.

| Hypothese | Bewertung | Freischaltung |
|-----------|-----------|---------------|
| H1 Basic-Header/Refresh-Request weicht von Referenz ab und wird abgelehnt | **bestätigt** (Live-Log 0.1.49, siehe unten) | 3.8 freigeschaltet und umgesetzt |
| H2 Rotiertes Refresh-Token geht bei Folgefehler verloren | **widerlegt** (nur für den getesteten Pfad) | 3.9 bleibt gesperrt |
| H5 Persistierung überschreibt gespeicherte Sitzung mit leeren/veralteten Werten | **widerlegt** (nur Coordinator-Pfad) | 3.10 bleibt gesperrt |

Nur H1 ist bestätigt (Live-Log). Damit ist 3.8 freigeschaltet; 3.9 und 3.10 bleiben gesperrt.

## H1: ursprüngliche Bewertung (überholt)
- Test `test_h1_refresh_request_matches_reference_without_client_secret` **scheitert**. Beleg: Der Refresh sendet `Authorization: Basic Y2xpZW50LXRlc3Q6` (`client-test:` mit leerem Secret). Body (`client_id`, `grant_type`, `refresh_token`) entspricht der Referenz.
- Bestätigt ist damit nur die **Abweichung** von der Referenz (`auth.py`, `async_refresh`: Header wird immer gesetzt). Der Test sagt selbst, dass er keine Ursache beweist.
- Für den privaten Zugang ist das Secret leer (`config_flow.py` Default `""`), der Header wird also tatsächlich so gesendet.
- Es fehlt Evidenz, dass DHL diesen Request ablehnt. Der Code behandelt 400/401/403 ohne `invalid_grant` inzwischen als `ProviderUnavailable` (kein Reauth). Ein Ablehnungsstatus im Log wäre der Beleg.
- Bestätigt wird H1 erst, wenn live `refresh_status` in 400/401/403 liegt und die Gegenprobe ohne Header erfolgreich ist.

## H1: bestätigt (Live-Evidenz, Version 0.1.49, Debug-Logs)
Bei jedem Refresh-Versuch im Home-Assistant-Log:
- `DHL refresh start: token_present=True refresh_token_present=True expires_at_in_past=True`
- `DHL refresh rejected: refresh_status=400 oauth_error=invalid_request`

Der Initial-Login per `authorization_code` funktionierte. Der Refresh sendete `Authorization: Basic base64(client_id:)` mit leerem Secret und zusätzlich `client_id` im Body. Die Referenz sendet keinen `Authorization`-Header. DHL lehnt den Request mit `invalid_request` ab.

Folge in 0.1.49: `ProviderUnavailable` -> `UpdateFailed` -> `ConfigEntryNotReady`, Endlosschleife "Retrying in N seconds", keine Neukonfiguration für den Nutzer.

Umgesetzt (Task 3.8):
- `async_refresh` sendet den `Authorization`-Header nur noch, wenn `dhl_client_secret` gesetzt ist (Geschäftskunden-Pfad unverändert, 3.11).
- Fehlerklassifikation: HTTP 400/401/403 mit `oauth_error` in {`invalid_grant`, `invalid_request`, `invalid_client`, `unauthorized_client`} ist dauerhaft -> `ProviderAuthError` (Reauth). Ohne auswertbaren OAuth-Fehler, andere OAuth-Fehler, 5xx, `ClientError`, `TimeoutError` bleiben `ProviderUnavailable`.
- Die Sitzung wird dabei nicht überschrieben (D6).
- Die frühere Bewertung "offen" im Abschnitt oben ist damit überholt.

## H2: widerlegt (für getesteten Pfad)
- Test `test_h2_h5_rotated_refresh_token_survives_client_failure_and_restart` besteht: Refresh liefert neues Token, danach scheitert der Client, `_persist_provider_session` schreibt das rotierte Token in `entry.data[CONF_TOKEN]`, ein neuer Provider liest es.
- Code: `coordinator.py` ruft `_persist_provider_session` in jedem Zweig auf (Zeilen 107, 116, 129, 138, 147).
- Nicht abgedeckt: Abbruch/Beenden von Home Assistant mitten im Abruf (Task-Cancel) und Zeitpunkt des Speicherns auf Platte. Das lässt sich ohne Live-Test nicht ausschließen.

## H5: widerlegt (nur Coordinator-Pfad)
- Test `test_h5_persist_does_not_overwrite_stored_session_with_empty_values` besteht: Eine leere Provider-Sitzung überschreibt das gespeicherte Token nicht (Guard in `_persist_provider_session`, Task 3.6).
- Nicht abgedeckt: Schreibpfade im Config-Flow (`config_flow.py` ca. Zeilen 463 bis 469 und 528: Reauth entfernt `CONF_TOKEN` bewusst und schreibt `_dhl_data`) sowie parallele Updates mit veralteter `entry.data`-Kopie. Dafür gibt es keinen Test.
- Hinweis: Bei H3/H4 sind die Tests ebenfalls grün (Fix aus 3.5 greift). Das gehört nicht zu 3.7.

## H6: bestätigt (Code- und Logevidenz, Test rot auf altem Code)
Behauptung: Der Provider liest das Token bei jedem Abruf aus dem Startwert der Konfiguration und verwirft die im Lauf rotierte Sitzung. Zusätzlich wird ein nicht parsbarer Token-String still zu einer leeren Sitzung.

Codepfad (Stand vor dem Fix):
- `coordinator.py` `__init__`: `provider_config = dict(entry.data)` wird einmalig erzeugt und dem `DHLProvider` übergeben.
- `providers/dhl/provider.py` `async_fetch`: baut bei jedem Abruf `DHLAuth(self._session(), self.config)` neu auf. `_session()` liest `CONF_TOKEN` aus `self.config` (Startwert).
- `coordinator.py` `_persist_provider_session`: schreibt das rotierte Token nur in `entry.data`, nicht in `provider.config`.
- Folge: Nach einem Refresh im laufenden Betrieb sendet der nächste Abruf wieder das alte Refresh-Token. Bei Rotation ist es ungültig (`invalid_grant`), daraus folgt Reauth.
- `_session()` fängt `json.JSONDecodeError` und gibt `DHLSession()` zurück. `async_get_session` hat dann weder Access- noch Refresh-Token und wirft direkt `DHL authentication required. Provide a dhllogin:// ...`, ohne Refresh-Versuch.

Logbeobachtung: Im Nutzerlog beim Start um 22:28:53 erscheint genau diese Fehlermeldung, aber keine `DHL refresh ...`-Zeilen. Das passt zum Pfad "leere Sitzung ohne Refresh". (Das Log selbst liegt nicht im Repo; die Angabe stammt aus der Nutzerauswertung.)

Tests (`tests/test_dhl_auth.py`):
- `test_h6_second_fetch_sends_rotated_refresh_token`: zwei `async_fetch`-Aufrufe, rotierendes Refresh-Token. Vor dem Fix gesendet: `refresh-0`, `refresh-0`; erwartet `refresh-0`, `refresh-1`.
- `test_h6_invalid_stored_token_is_diagnosable_without_leaking_value`: ungültiger Token-String erzeugt einen Debug-Log (`not valid JSON`, nur Länge und Position), der Tokenwert kommt nicht vor.

Minimaler Fix: `DHLProvider` behält die aktuelle `DHLAuth`-Sitzung über Abrufe (`_current_session`) und fällt nur ohne Live-Sitzung auf die Konfiguration zurück. `_session()` loggt Ungültigkeit maskiert. Der `Authorization`-Header (3.8) bleibt unverändert.

Grenzen: Ob H6 allein den Nutzerfehler nach einem Neustart erklärt, ist offen. Der Neustart-Fall durch ungültiges JSON im gespeicherten Token ist nur durch den Log-Zeitpunkt plausibel, nicht bewiesen. Der Debug-Log macht es beim nächsten Lauf prüfbar.

## Offene Frage
Wenn die Sitzung nach Neustart weiter verloren geht, ist die Ursache noch nicht erklärt. Mögliche neue Hypothesen: DHL lehnt den Refresh mit Basic-Header ab (H1), das Refresh-Token ist serverseitig abgelaufen oder wurde nach Rotation ungültig, oder das Token wird beim Beenden nicht geschrieben.

## Was der Nutzer live liefern muss
Voraussetzung: Fix aus 3.5 installiert (Debug-Logs sind maskiert, enthalten nur Flags und Statuscodes).

1. Debug-Logging aktivieren, z. B. in `configuration.yaml`:
   ```yaml
   logger:
     default: warning
     logs:
       custom_components.paket_zentrale: debug
       custom_components.paket_zentrale.providers.dhl.auth: debug
   ```
   Alternativ: Einstellungen > System > Protokolle > Debug-Protokollierung für die Integration aktivieren.
2. DHL einmal erfolgreich einrichten/aktualisieren lassen (Sitzung gespeichert).
3. Access-Token ablaufen lassen (Standard: warten, bis `expires_at` überschritten ist), dann **Home Assistant komplett neu starten** (nicht nur die Integration neu laden).
4. Nach dem Start Aktualisierung abwarten oder auslösen und die Zeilen mit `DHL refresh` aus dem Log kopieren (Einstellungen > System > Protokolle > Rohprotokoll, oder `home-assistant.log`). Tokens, Cookies oder Codes **nicht** mitschicken. Sie werden nicht geloggt; vor dem Teilen trotzdem prüfen.
5. Zusätzlich mitteilen: Kam Reauth (ja/nein)? Wie lange war die Sitzung zuvor aktiv? Privater Zugang oder Geschäftskunde?

Erwartete Logzeilen und Auswertung:

| Logzeile | Felder | Bedeutung |
|----------|--------|-----------|
| `DHL refresh start` | `token_present`, `refresh_token_present`, `expires_at_in_past` | `refresh_token_present=False` nach Neustart: Sitzung wurde nicht gespeichert/gelesen (H2/H5). `True`: Weiter mit Refresh-Ergebnis |
| `DHL refresh rejected` | `refresh_status`, `oauth_error` | Status 400/401/403 mit `oauth_error=invalid_grant`: Token serverseitig ungültig (kein H1). Anderer Fehler oder keiner: H1 wahrscheinlich, Gegenprobe nötig |
| `DHL refresh failed` | `error_class`, `refresh_status` | Netzwerk/Timeout/5xx: transient, kein Reauth zu erwarten |
| `DHL refresh ok` | `refresh_status`, `id_token_in_response`, `refresh_token_rotated` | `refresh_token_rotated=True` plus später fehlendes Token nach Neustart: H2/H5 prüfen |

Entscheidungsregeln:
- H1 bestätigt: `refresh_status` 400/401/403 ohne `invalid_grant` **und** Gegenprobe ohne `Authorization`-Header liefert Erfolg.
- H2 bestätigt: `refresh_token_rotated=True` im Lauf vor dem Neustart, beim nächsten Start aber `refresh_token_present=False` oder altes Token (`invalid_grant`).
- H5 bestätigt: Nach Neustart `token_present=False` und `refresh_token_present=False`, obwohl vorher eine Sitzung bestand.

Optionale H1-Gegenprobe (nur durch den Nutzer, eigene Zugangsdaten, nur Statuscode melden):
```bash
# A: mit Basic-Header (aktuelles Verhalten, leeres Secret)
curl -s -o /dev/null -w "%{http_code}\n" -X POST \
  "https://login.dhl.de/af5f9bb6-27ad-4af4-9445-008e7a5cddb8/login/token" \
  -u "<client_id>:" -d "grant_type=refresh_token" -d "client_id=<client_id>" -d "refresh_token=<token>"
# B: ohne Authorization-Header (Referenz)
curl -s -o /dev/null -w "%{http_code}\n" -X POST \
  "https://login.dhl.de/af5f9bb6-27ad-4af4-9445-008e7a5cddb8/login/token" \
  -d "grant_type=refresh_token" -d "client_id=<client_id>" -d "refresh_token=<token>"
```
Achtung: Ein erfolgreicher Refresh kann das Refresh-Token rotieren und das gespeicherte entwerten. Probe daher nur mit einem frischen, eigens dafür erzeugten Login durchführen, nicht mit der produktiven Sitzung.
