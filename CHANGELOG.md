# Changelog
## [0.3.3] - 2026-12-23

### Fixed

- DHL: Token rotation no longer reloads the config entry, so a refresh no longer triggers a second fetch.
- DHL: On short transient provider errors (e.g. DNS timeout) the last known shipments stay available for up to 3 consecutive fetches; the error remains visible as provider error.

### Added

- Diagnostics (only with `debug_logging` and app login): For up to 2 active Amazon shipments per fetch the tracking page is probed and the new event `amazon_tracking_structure` (step 97) reports masked flags whether "stops away" information is present (`has_stops_text`, `stops_number_present`, `has_map_marker`, `script_json_keys`, `xhr_hints`). Only the own store host is requested over HTTPS; shipments, status and registry are unchanged. This prepares a later "stops remaining" value.
## [0.3.2] - 2026-12-23

### Fixed

- Amazon: Active orders without a product link (card layout of the app session) now get a description from the product image `alt` text or from a title element.
- Amazon: UI texts such as "Nochmals kaufen", "Lieferung verfolgen", "Produktsupport erhalten" or status lines are never used as description, and UI links no longer count as "more items".
- Amazon: Stored delivered entries whose description is a UI text get the correct title on the next fetch.

### Added

- Diagnostics (only with `debug_logging`): `amazon_order_structure` additionally reports `class_counts`, `img_alt_count` and `link_patterns` with known Amazon path words.

## [0.3.1] - 2026-12-22

### Changed

- **Breaking:** The sensor "Next delivery" is now a date sensor (`device_class: date`) and shows the delivery day instead of a relative time such as "in 7 hours". The timestamp is available as attribute `estimated_delivery`. Automations that used the state as a timestamp must be adjusted.

### Fixed

- Amazon: Digital orders (`D01-…`) delimit the previous order card, so their text no longer changes the status of a physical order. Digital orders are still not tracked.
- Amazon: "Ankunft morgen", "Versandt", "Unterwegs" map to `in_transit`; "Ankunft heute", "Wird heute zugestellt" map to `out_for_delivery`; "Nicht zugestellt" maps to `problem`. With several shipments per order the most active one determines the status.
- Amazon: `status_time` is read from lines such as "Zugestellt: 21. Dezember"; delivered Amazon shipments are archived after `archive_days`.
- Amazon: Existing delivered entries get empty fields filled on the next fetch; title detection covers more product link forms.

### Added

- Diagnostics (only with `debug_logging`): `amazon_order_structure` reports product link counts, path patterns, status blocks and skipped digital cards.
## [0.3.0] - 2026-12-22
### Changed
- **Breaking:** The project was renamed from "Paket-Zentrale" to "Parcel Hub" (German: "Paketzentrale"). The integration domain changed from `paket_zentrale` to `parcel_hub`. Existing config entries, entity IDs, and the stored parcel registry of the old domain are not migrated; remove the old integration and set up Parcel Hub again.

### Fixed

- Amazon: The "Shipments" entity was permanently unavailable because `auth_stage` was passed to Home Assistant as a method instead of a string. `auth_stage` is now always a string, and attributes that are not JSON serializable are converted and logged instead of making the entity unavailable.
- Amazon: Phantom shipments from 0.2.1 are cleaned up. Amazon shipments are now identified by order number and store only; on load, duplicate entries of the same order are merged and implausible tracking numbers are dropped. DHL entries are not touched.

### Added

- Amazon: `delivery_window` for time windows (e.g. `10:00-14:00`) and date ranges. `estimated_delivery` stays empty for ranges.
- Diagnostics (only with `debug_logging`): `amazon_order_structure` now reports per card which source was used for title, tracking number, delivery date, window and status (no values). New coordinator debug line `registry_merge` with counts of new, updated, unchanged, cleaned and duplicate entries (no IDs).

## [0.2.2] - 2026-12-22

### Fixed

- Amazon: Order pages are evaluated card by card. Status, description and tracking number come from the respective order, not from the whole page.
- Amazon: Order numbers in scripts, navigation and footer no longer create extra shipments; order numbers in plain text are detected.

### Added

- Amazon: `estimated_delivery` per order for unambiguous days.
- Diagnostics: event `amazon_order_structure` (only with `debug_logging`) with the masked card structure.

## [0.2.1] - 2026-12-22

### Changed

- 0.2.1 is identical in content to 0.2.0 and was only re-released, because the GitHub release for 0.2.0 was missing and HACS therefore did not detect that version.

## [0.2.0] - 2026-12-22

### Added

- Sensor "Next delivery" (timestamp): earliest expected delivery of all active shipments.
- Event entity "Shipment event": fires on every shipment status change.
- Binary sensor "Ready for pickup": on while an active shipment has a pickup location.
- Amazon: App login by device registration. Paket-Zentrale registers as an Alexa app device named "Paket-Zentrale" and signs in without a browser session. This uses an unofficial, undocumented Amazon interface and may violate Amazon's terms of use; see the README section on the unofficial interface and device registration.
- Amazon: Cookie renewal with the refresh token. Web cookies are exchanged and renewed automatically, so no password login is needed for routine updates.
- Amazon: Browser cookie import as an alternative that does not register a device.
- Amazon: Existing entries are migrated (config entry minor version 2) without changing their stored data or parcel IDs. Entries are not switched to the app login automatically.
- Amazon: The device registration is removed from the Amazon account when the entry is removed from Home Assistant.
- Amazon: Diagnostics with `login_history` (steps and results, no secrets).
- Amazon: Structured, masked logging with a correlation ID and a fixed event catalog (logger `custom_components.paket_zentrale.providers.amazon`, see README).

### Changed

- "Active shipments" is no longer a diagnostic entity.
- Amazon: No silent web login anymore. When the app session is rejected permanently, Home Assistant requests re-authentication instead of signing in with the web form in the background.

> Pre-releases 0.2.0-alpha.1 to 0.2.0-alpha.5 were diagnostic builds for the Amazon login. Their changes are part of this release.

## [0.1.53] - 2026-12-22

### Fixed

- Amazon: Send the URL of the page that contained the form as `Referer` on every form POST, as a browser does. Previously the target URL was sent.
- Amazon: Build the MFA OTP request like the ioBroker parcel adapter: all hidden fields of the page, `deviceId` (empty if missing), `otpCode` and `rememberDevice=true`.

### Added

- Amazon: The OTP form debug line includes the referer path.

## [0.1.52] - 2026-12-22

### Added

- Amazon: The unknown-page log summary now includes the texts of Amazon message boxes and the first heading (digit sequences of 3 or more and e-mail addresses masked), IDs of `auth-` elements, `noscript` presence, script count, and redirect target paths without query.

## [0.1.51] - 2026-12-22

### Fixed

- Amazon: Submit forms without an `action` to the current page URL, as a browser does. The OTP form on `/ap/mfa/new-otp` was posted to `/ap/signin` before, so Amazon lost the sign-in context.
- Amazon: Send `rememberDevice` and `deviceId` only when the OTP form contains them.
- Amazon: With a TOTP secret configured, a failed automatic OTP submission shows the concrete cause instead of the manual one-time password dialog. New error text for a rejected OTP.

### Added

- Amazon: Redacted debug log of the OTP form before submission (form ID, action path, target path, field names; no values, no OTP).

## [0.1.50] - 2026-12-22

### Fixed

- DHL: Send the `Authorization` header on token refresh only when a client secret is configured. The empty-secret Basic header caused DHL to reject every refresh with `invalid_request`.
- DHL: Treat `invalid_grant`, `invalid_request`, `invalid_client` and `unauthorized_client` as permanent, so Home Assistant offers re-authentication instead of retrying setup forever.
- Amazon: Handle the two-step verification device selection page (`/ap/mfa/new-otp`). The authenticator option is chosen when a TOTP secret is configured, then the code is submitted automatically.

## [0.1.49] - 2026-12-22

### Added

- Log a redacted structural summary when Amazon returns an unrecognized page after sign-in or OTP: host and path, HTTP status, page title, form IDs and action paths, input names and types, detected markers, and HTML length.

### Security

- The summary never contains query parameters, input values, e-mail addresses, cookies, tokens, passwords, or HTML excerpts.


## [0.1.48] - 2026-12-22

### Fixed

- Amazon: Detect authentication states unambiguously; a regular order page is no longer classified as CAPTCHA or login challenge.
- Amazon: Submit the actual `signIn` form instead of the first form on the page.
- Amazon: Treat an unrecognized page after sign-in as an error instead of storing an invalid session.
- Amazon: Report network errors and timeouts as temporarily unavailable.
- Amazon: Send only the fields of the detected MFA or CVF variant.
- Amazon: Send a browser User-Agent when fetching orders, keep cookie domain, path and secure attributes, and persist rotated cookies. The previous flat cookie format remains readable.
- Amazon: The config flow shows the concrete cause (CAPTCHA, rejected credentials, unavailable, unexpected page) and offers a retry form.
- DHL: Keep the current session across fetches so a rotated refresh token is used on the next update.
- DHL: Keep the existing `id_token` when the refresh response omits it.
- DHL: Transient errors (network, timeout, HTTP 5xx, rejection without `invalid_grant`) no longer trigger re-authentication.
- DHL: An empty provider session never overwrites the stored session.

### Added

- DHL: Redacted debug logging for token refresh (flags and status codes only).
- Tests for Amazon authentication, order fetching, DHL refresh and preserved behavior.

## [0.1.47] - 2026-12-21

### Added

- Add detailed Amazon authentication and order-fetch debug tracing.
- Add redacted HTML snapshots for Amazon responses when safe debug logging is enabled.
- Log request paths, query parameter names, HTTP statuses, response sizes, form structure, authentication stages, OTP transitions, session creation, parser counts, and failure phases.

### Security

- Mask passwords, e-mail addresses, OTPs, tokens, cookies, session values, CSRF values, and other sensitive form fields with `********`.
- Redact order and tracking numbers from HTML traces.
- Remove JavaScript and CSS from HTML snapshots.
- Truncate redacted HTML snapshots at 30,000 characters.
- Never log unredacted HTML, raw credentials, cookies, tokens, OTPs, or response query values.


## [0.1.46] - 2026-12-21

### Added

- Detect the current Amazon authentication challenge from the returned login page.
- Show whether Amazon is requesting a CAPTCHA, authenticator/TOTP code, SMS/e-mail verification code, or another verification step.

### Fixed

- Make the Amazon OTP dialog explain what Amazon currently requests instead of showing only a generic message.
- Keep the no-code/restart-login path available when Amazon does not deliver a code.
- Keep challenge diagnostics safe by never logging passwords, OTPs, cookies, tokens, or raw provider HTML.


## [0.1.45] - 2026-12-21

### Fixed

- Wire Amazon authenticator setup into the login flow.
- Show the current TOTP code after an authenticator secret is entered.
- Keep the 2FA confirmation step before starting the Amazon login.
- Continue to the optional SMS or e-mail OTP step only when Amazon requests it.
- Keep the Amazon OTP input visible and prevent empty OTP submissions.

## [0.1.44] - 2026-12-21

### Fixed

- Improve Amazon OTP and verification-page detection for regional login variants.
- Show the Amazon OTP input as an optional field during re-authentication.
- Keep the Amazon 2FA confirmation step before submitting credentials or OTP.
- Include a safe authentication stage in Amazon re-authentication errors for troubleshooting.
- Keep credentials, OTPs, cookies, tokens, and raw provider HTML out of logs.

## [0.1.43] - 2026-12-21

### Fixed

- Fix the Home Assistant options flow crash caused by assigning to the read-only `config_entry` property.
- Restore working integration settings and reauthentication dialogs after opening the configuration controls.


## [0.1.42] - 2026-12-21

### Added

- Add secret-free Amazon authentication-stage diagnostics.
- Expose the current Amazon login stage on the central shipment overview entity.

### Fixed

- Make it visible whether Amazon reached the login page, submitted credentials, requested OTP, detected CAPTCHA, rejected the login, or created a session.
- Keep passwords, OTPs, cookies, tokens, and raw Amazon HTML out of diagnostics and logs.
- Fix the Home Assistant options flow crash caused by assigning to the read-only `config_entry` property.

## [0.1.41] - 2026-12-21

### Added

- Add a dedicated active shipments count for each provider account.
- Add return shipments and archived shipments counters.
- Add a shipment status summary sensor with status counts and totals.
- Add a separate connection status sensor with connected, error, reauth_required, and unknown states.

### Changed

- Keep the central shipment list as the detailed overview entity.
- Track authentication failures explicitly for connection status and diagnostics.
- Provide English entity names with German translations.
- Allow the first Amazon login attempt without an OTP value; request the code only after Amazon sends it.
- Add an explicit Amazon 2FA confirmation step before starting the login.
- Use the same OTP form for initial setup and reauthentication after Amazon requests a one-time password.
- Treat the Amazon one-time password as optional unless Amazon explicitly requests it.
- Keep saved Amazon credentials and authenticator settings unless the user enters replacement values.

## [0.1.40] - 2026-12-21

### Added

- Add a dedicated Amazon one-time password step for SMS or other verification codes.
- Pass the entered Amazon OTP into the authentication request.

### Security

- Use the Amazon OTP only for the current login attempt.
- Remove the OTP from the saved Home Assistant config entry after startup.
- Do not expose the OTP in logs or diagnostics.

## [0.1.39] - 2026-12-21

### Fixed

- Keep all non-archived DHL shipments visible in the unified shipment overview.
- Prevent a successful DHL response from producing an empty overview when the active-status filter contains no entries.
- Keep provider-specific status counters available for active, delivered, out-for-delivery, and problem shipments.
- Add safe provider and registry status counts to diagnostics to make future DHL parsing/filter issues traceable.
- Rename the unified overview from “Active shipments” to “Shipments”; German translation is “Sendungen”.

## [0.1.38] - 2026-12-21

### Fixed
- Clear the one-time DHL `dhllogin://` browser code immediately after a successful token exchange.
- Prevent later manual or scheduled updates from reusing an expired DHL browser code.
- Persist and use the exchanged DHL session for subsequent refreshes.

## [0.1.37] - 2026-12-21

### Fixed
- Prefer the DHL refresh token over a stale one-time `dhllogin://` browser code during updates.
- Keep DHL shipments active when an archive entry has no real delivery history.
- Repair DHL records that were previously marked delivered by the old archive heuristic when DHL reports them active again.
- Include the Amazon e-mail address in the password submission for current regional login forms.
- Retry Amazon authentication after an expired persisted session and preserve saved credentials and TOTP settings.

## [0.1.36] - 2026-12-21

### Fixed
- Automatically retry Amazon authentication once when the persisted session cookie has expired.
- Reuse the saved Amazon credentials and authenticator secret for the automatic reconnect.
- Keep CAPTCHA and manual OTP requirements as explicit reauthentication states.

## [0.1.35] - 2026-12-21

### Fixed
- Detect Amazon `auth-workflow` redirects as expired authentication instead of treating the order page as an empty successful result.
- Make Home Assistant request Amazon re-authentication when the saved session is no longer accepted.

## [0.1.34] - 2026-12-21

### Fixed
- Improved Amazon login-page detection to avoid false authentication failures on normal order pages.
- Added recognition for current English and German Amazon OTP/2FA pages.
- Submit Amazon OTP values using the detected MFA field as well as compatible regional field names.
- Preserve Amazon hidden form fields during the MFA submission.

## [0.1.33] - 2026-12-21

### Added
- Added an explicit minutes unit and clearer labels for the polling interval control.
- Added DHL archive reconciliation for shipments whose live tracking details are no longer available.

### Changed
- Archived DHL shipments are now included in the detail request instead of being discarded before parsing.
- Archived DHL entries without a newer return status are treated as delivered and removed from active shipments.

### Fixed
- Fixed Amazon re-authentication so an expired session token is removed before signing in again.
- Preserved saved Amazon username, password, marketplace, and authenticator secret when re-authentication fields are left empty.
- A saved Amazon 2FA secret is replaced only when a new secret is explicitly entered.

## [0.1.32] - 2026-12-21

### Added
- Added a Home Assistant number entity to control the polling interval from 5 to 1440 minutes.
- Added an Update now button entity for immediate synchronization of each provider account.

### Changed
- Limited the setup provider selection to the currently implemented providers: DHL and Amazon.
- Normalized Amazon marketplace access to the canonical www.amazon.* web host for login and order retrieval.

### Fixed
- Prevented archived, delivered, and returned shipments from being resurrected by later provider responses without shipment history.
- Used the latest DHL history event as the authoritative status, including pickup completion and delivery.
- Kept the integration's version metadata synchronized at v0.1.32.

## [0.1.31] - 2026-12-21

### Added
- Added a single shipment overview attribute containing the complete active shipment list.
- Removed the need for one Home Assistant entity per shipment.
- Added automatic cleanup of legacy per-shipment entities during integration setup.

### Fixed
- Improved DHL status extraction from nested shipment details and status history.
- Mapped unknown DHL statuses to `in_transit` instead of exposing `unknown`.
- Replaced visible `Unknown` and `Unbekannt` fallback text with `In transit`.
- Changed the last successful synchronization icon to `mdi:clock-check-outline`.
- Synchronized the integration manifest version with v0.1.31.

## [0.1.30] - 2026-12-21

### Fixed
- Keep DHL shipments visible when the provider status is not yet normalized.
- Parse DHL status text from nested shipment details and status history.
- Normalize DHL transit, sorting-center, delivery, return, and problem statuses.
- Preserve DHL event timestamps, locations, and status history from nested responses.
- Fixed the DHL reauthentication dialog so the generated login URL is inserted directly.
- Fixed literal `\\n` text appearing in the DHL login instructions.
- Synchronized the integration manifest version with v0.1.30.

## [0.1.27] - 2026-12-21

### Added
- Added Amazon OTP confirmation during authenticator setup.
- Added optional local Amazon TOTP generation from a user-provided Base32 authenticator secret.
- Added optional safe DHL debug logging with response-shape and count-only diagnostics.

### Fixed
- Fixed the Amazon authentication regex syntax error that prevented all providers from loading.
- Fixed DHL shipment parsing when `sendungsinfo` is missing.
- Kept the Amazon TOTP secret out of logs and diagnostics.

## [0.1.26] - 2026-12-21

### Fixed
- Show provider-specific authentication instructions.
- Remove Amazon instructions from the DHL credentials dialog.
- Use provider-specific reauthentication text for DHL and Amazon.

## [0.1.25] - 2026-12-21

### Fixed
- Isolated DHL Config Flow helpers from the provider package.
- Prevented unrelated provider imports from breaking DHL account setup.
- Fixed the DHL credentials dialog returning “Unknown error occurred”.


## [0.1.24] - 2026-12-21

### Fixed
- Decoupled Config Flow registration from provider imports.
- Prevented provider import failures from making “Add entry” unavailable.
- Loaded the coordinator lazily during entry setup.


## [0.1.23] - 2026-12-21

### Added
- Added provider summary sensors for active, delivered, out-for-delivery, and problem shipments.
- Added last successful sync, provider error, and authentication connectivity entities.
- Added dynamic entities for active shipments with shipment details and history.

### Fixed
- Preserved the existing summary sensor identity to avoid duplicate entities.
- Kept English as the default entity and internal naming language.


## [0.1.22] - 2026-12-21

### Fixed
- Parse German Amazon order numbers such as `304-1234567-1234567`.
- Detect modern Amazon order-card markup when explicit order IDs are not present.


## [0.1.21] - 2026-12-21

### Added
- Added redacted DHL response-shape diagnostics containing only JSON keys, list lengths, and parsed counts.
- No tokens, cookies, tracking numbers, or shipment contents are exposed.


## [0.1.20] - 2026-12-21

### Fixed
- Fall back to the DHL discovery response when the detail request is empty or reduced.


## [0.1.19] - 2026-12-21

### Fixed
- Detect DHL shipment objects even when the response is wrapped in `data`, `results`, or another nested container.
- Avoid requiring a specific top-level list name when DHL returns shipment objects with `sendungsinfo` or `sendungsdetails`.


## [0.1.18] - 2026-12-21

### Fixed
- Parse the DHL response schema used by the private account view, including `sendungsdetails.sendungsverlauf`.
- Detect shipments in wrapped response containers instead of requiring a top-level `sendungen` list.
- Read DHL shipment names and locations from the nested shipment details.


All notable changes to Paket-Zentrale are documented here.

## [0.1.17] - 2026-12-21

### Fixed
- Fixed DHL shipment discovery for responses that store tracking data inside nested `sendungsinfo` objects.
- Added nested DHL status history, provider ID, description, and tracking-number parsing.
- Prevented valid DHL shipments from being discarded when the discovery response uses nested shipment identifiers.

## [0.1.16] - 2026-12-21

### Fixed
- Added the DHL browser-login URL to the reauthentication dialog.
- Reauthentication now clearly explains how to open the URL and paste the returned `dhllogin://` URL.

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

### 0.1.17

- DHL-Sendungen werden jetzt auch erkannt, wenn DHL die Trackingdaten in `sendungsinfo` verschachtelt liefert.
- Statusverlauf, Anbieter-ID, Beschreibung und Sendungsnummer werden aus diesen verschachtelten Daten gelesen.

### 0.1.16

- Die DHL-Anmelde-URL wird jetzt im Dialog zur erneuten Anmeldung angezeigt.
- Der Dialog erklärt das Öffnen der URL und das Einfügen der zurückgegebenen `dhllogin://`-URL.

### 0.1.15

- DHL-Wiederanmeldung repariert.
- Alte DHL-Tokens und einmalige Browsercodes werden vor einer neuen Anmeldung entfernt.
- Englisch ist jetzt die Standardsprache für Quelltext, Entitätsnamen, Statuswerte und Attribute.
- Deutsche Home-Assistant-Übersetzungen bleiben verfügbar.

