# Paket-Zentrale

Native Home-Assistant-Custom-Integration for account-based parcel discovery.

## Entwicklungsstand

**Dieses Projekt ist aktuell unfertig und nicht zur produktiven Nutzung geeignet.** Es befindet sich in aktiver Entwicklung. DHL und Amazon sind derzeit nur experimentell implementiert; ein vollständiger Live-Test mit echten Konten, eine stabile Anbieterabdeckung und eine belastbare Update-/Migrationsstrategie stehen noch aus. Bitte nicht in einer produktiven Home-Assistant-Umgebung einsetzen.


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

## Amazon connector

Amazon is implemented as a guarded private-web connector for configured EU shops (default: amazon.de). It can use a Home Assistant-managed username and password, or an imported session JSON containing cookies. The connector parses order history pages and normalizes order, item, tracking and status data into the common register.

Amazon OTP/2SV and Captcha pages are detected. Captchas are never bypassed; an expired or challenged session requires reauthentication or a fresh session import. OTPs, passwords and cookies must not be committed or logged. Amazon private HTML endpoints are not a stable public API and may change or restrict automated access; use is subject to Amazon terms and account security checks. No Amazon app keys or undocumented API credentials are included.
