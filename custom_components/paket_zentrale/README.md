# Paket-Zentrale

Native Home-Assistant-Custom-Integration for account-based parcel discovery.

## Current status

Version `0.1.0` contains the secure Home Assistant foundation:

- Config Flow and Options Flow
- one config entry per provider account
- persistent, provider-independent package registry
- conservative deduplication identity
- German status/entity attributes
- archive support
- diagnostics without secrets
- provider isolation for DHL, Amazon, DPD, GLS, Hermes, and UPS

The provider account protocols are intentionally not enabled until their
current endpoints and usage permissions have been verified. The integration
does not include 17TRACK or Mail and Packages, does not accept manual tracking
numbers as a discovery source, and does not bypass Captchas or TLS validation.

## Security

Never commit Home Assistant config entries, passwords, OTPs, cookies, tokens,
or provider API keys. Provider modules must use certificate verification,
timeouts, bounded retries, redacted diagnostics, and explicit reauthentication.

The integration is not affiliated with DHL, Amazon, DPD, GLS, Hermes, or UPS.
## DHL-Provider

Die DHL-Schicht unterstützt die getrennte Normalisierung von Paket- und Briefsendungen, den zweistufigen Kontenabruf, Token-Erneuerung und Home-Assistant-Reauthentifizierung. Aus Sicherheitsgründen werden keine DHL-App-Schlüssel oder TLS-Ausnahmen mitgeliefert. Für den Browsercode-Login müssen die vom Benutzer bereitgestellten OAuth-Parameter im Config Flow hinterlegt werden. Eine klassische Benutzername-/Passwort-Anmeldung bleibt deaktiviert, solange kein stabiler und rechtlich vertretbarer DHL-Loginablauf verifiziert ist.

