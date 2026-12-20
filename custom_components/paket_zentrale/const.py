"""Constants for Paket-Zentrale."""

from typing import Final

DOMAIN: Final = "paket_zentrale"
NAME: Final = "Paket-Zentrale"
PLATFORMS: Final = ["sensor"]

CONF_PROVIDER: Final = "provider"
CONF_USERNAME: Final = "username"
CONF_PASSWORD: Final = "password"
CONF_TOKEN: Final = "token"
CONF_DHL_LOGIN_CODE: Final = "dhl_login_code"
CONF_DHL_CLIENT_ID: Final = "dhl_client_id"
CONF_DHL_CLIENT_SECRET: Final = "dhl_client_secret"
CONF_DHL_CODE_VERIFIER: Final = "dhl_code_verifier"
CONF_DHL_LETTERS: Final = "dhl_letters"
CONF_DHL_ACCOUNT_TYPE: Final = "dhl_account_type"
CONF_AMAZON_STORES: Final = "amazon_stores"
CONF_ACCOUNT_NAME: Final = "account_name"
CONF_POLL_INTERVAL: Final = "poll_interval"
CONF_ARCHIVE_DAYS: Final = "archive_days"
CONF_EXPERIMENTAL: Final = "experimental"

DHL_ACCOUNT_PRIVATE: Final = "private"
DHL_ACCOUNT_BUSINESS: Final = "business"
DHL_PRIVATE_CLIENT_ID: Final = "83471082-5c13-4fce-8dcb-19d2a3fca413"
DHL_PRIVATE_CODE_VERIFIER: Final = "zmVs5AKfGvv45a9aUvuOid9a_erOirp7XL1sn9kWT_o"

DEFAULT_POLL_INTERVAL: Final = 60
DEFAULT_ARCHIVE_DAYS: Final = 30

PROVIDERS: Final = ("dhl", "amazon", "dpd", "gls", "hermes", "ups")
PROVIDER_LABELS: Final = {
    "dhl": "DHL",
    "amazon": "Amazon",
    "dpd": "DPD",
    "gls": "GLS",
    "hermes": "Hermes",
    "ups": "UPS",
}

STATUS_ORDERED: Final = "ordered"
STATUS_PREPARING: Final = "preparing"
STATUS_IN_TRANSIT: Final = "in_transit"
STATUS_OUT_FOR_DELIVERY: Final = "out_for_delivery"
STATUS_DELIVERED: Final = "delivered"
STATUS_PROBLEM: Final = "problem"
STATUS_RETURNING: Final = "returning"
STATUS_RETURNED: Final = "returned"
STATUS_UNKNOWN: Final = "unknown"
ACTIVE_STATUSES: Final = frozenset(
    {
        STATUS_ORDERED,
        STATUS_PREPARING,
        STATUS_IN_TRANSIT,
        STATUS_OUT_FOR_DELIVERY,
        STATUS_PROBLEM,
        STATUS_RETURNING,
    }
)

ATTR_PROVIDER: Final = "anbieter"
ATTR_TRACKING_NUMBER: Final = "sendungsnummer"
ATTR_ORDER_NUMBER: Final = "bestellnummer"
ATTR_DESCRIPTION: Final = "beschreibung"
ATTR_LOCATION: Final = "letzter_standort"
ATTR_STATUS_TEXT: Final = "status_text"
ATTR_STATUS_TIME: Final = "statuszeitpunkt"
ATTR_ESTIMATED_DELIVERY: Final = "voraussichtliche_lieferung"
ATTR_DELIVERY_WINDOW: Final = "lieferfenster"
ATTR_PICKUP_LOCATION: Final = "abholstation"
ATTR_RETURN_STATUS: Final = "retourenstatus"
ATTR_HISTORY: Final = "verlauf"
ATTR_ACCOUNT: Final = "konto"
ATTR_SOURCE_ID: Final = "anbieter_id"
ATTR_LAST_SUCCESS: Final = "letzte_erfolgreiche_synchronisierung"
