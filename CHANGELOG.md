# Changelog

All notable changes to Paket-Zentrale are documented here.

## [0.1.15] - 2026-12-21

### Fixed
- Fixed the DHL reauthentication flow.
- Removed stale DHL access tokens and one-time browser codes before reauthentication.
- Accepted the current Home Assistant reauthentication context.
- Reworked the DHL browser-code handoff so a fresh `dhllogin://` URL can be submitted directly.

### Changed
- English is now the primary language for source text, entity names, status text, diagnostics, and entity attributes.
- Added German Home Assistant translations for the configuration flow and the active shipments entity.
- Renamed diagnostic attributes to `status_counts`, `provider_error`, and `last_successful_sync`.

## [0.1.14] - 2026-12-21

- Standardized entity attribute names in English.

## [0.1.13] - 2026-12-21

- Added English-first entity translation support.

## [0.1.11] - 2026-12-20

- Matched DHL package requests to the mobile-app browser headers.
- Added the DHL mobile User-Agent and JSON content type.

## [0.1.10] - 2026-12-20

- Fixed the coordinator timestamp used by the summary sensor.

## [0.1.9] - 2026-12-20

- Matched the DHL authorization-code token exchange to the ioBroker flow.
- Kept TLS certificate verification enabled.

> The integration is experimental and not suitable for production use. DHL and Amazon use private or undocumented provider interfaces that may change without notice.

---

## Deutsch

### 0.1.15

- DHL-Wiederanmeldung repariert.
- Alte DHL-Tokens und einmalige Browsercodes werden vor einer neuen Anmeldung entfernt.
- Englisch ist jetzt die Standardsprache für Quelltext, Entitätsnamen, Statuswerte und Attribute.
- Deutsche Home-Assistant-Übersetzungen bleiben verfügbar.
