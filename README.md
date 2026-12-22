# Paket-Zentrale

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

#### Diagnostic pre-release (0.2.0-alpha.1)

This is a Phase 0 diagnostic pre-release of the experimental Amazon app login, not a standard release. To take part in the live test, enable debug logging in `configuration.yaml`:

```yaml
logger:
  logs:
    custom_components.paket_zentrale.providers.amazon: debug
```

The log lines are masked (no passwords, tokens, cookies, OTPs). Please share the lines with the correlation ID and `trail=` after the attempt.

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

#### Diagnose-Vorabversion (0.2.0-alpha.1)

Dies ist ein Phase-0-Diagnose-Release des experimentellen Amazon-App-Logins und kein Standard-Release. Für den Live-Versuch das Debug-Logging in der `configuration.yaml` aktivieren:

```yaml
logger:
  logs:
    custom_components.paket_zentrale.providers.amazon: debug
```

Die Logzeilen sind maskiert (keine Passwörter, Tokens, Cookies oder OTPs). Nach dem Versuch bitte die Zeilen mit der Korrelations-ID und `trail=` bereitstellen.