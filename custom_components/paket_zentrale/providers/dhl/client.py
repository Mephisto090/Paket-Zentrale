"""HTTP client for the private Post & DHL account views."""

from __future__ import annotations

from typing import Any
import logging

from aiohttp import ClientResponseError, ClientSession

from .auth import DHLAuth
from .parser import _shipment_entries, parse_letters, parse_shipments
from ...models import Parcel
from ..base import ProviderAuthError, ProviderUnavailable

SHIPMENTS_URL = "https://www.dhl.de/int-verfolgen/data/search"
LETTERS_URL = "https://www.dhl.de/int-aviseanzeigen/advices"
LOGGER = logging.getLogger(__name__)


def _payload_shape(payload: Any) -> dict[str, Any]:
    """Return only safe structural information for diagnostics."""
    if isinstance(payload, dict):
        return {
            "type": "object",
            "keys": sorted(str(key) for key in payload)[:40],
            "list_lengths": {
                str(key): len(value)
                for key, value in payload.items()
                if isinstance(value, list)
            },
        }
    if isinstance(payload, list):
        return {"type": "array", "length": len(payload)}
    return {"type": type(payload).__name__}


class DHLClient:
    def __init__(
        self, auth: DHLAuth, account: str | None, include_letters: bool = True, debug: bool = False
    ) -> None:
        self.auth = auth
        self.account = account
        self.include_letters = include_letters
        self.debug = debug
        self.last_response_shape: dict[str, Any] = {}
        self.debug_info: dict[str, Any] = {}

    async def async_fetch(self, http: ClientSession) -> list[Parcel]:
        session = await self.auth.async_get_session(http)
        headers = {
            "Accept": "application/json",
            "Content-Type": "application/json",
            "Accept-Language": "de-DE,de;q=0.9",
            "User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 14_8 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148",
        }
        if session.access_token:
            headers["Authorization"] = f"Bearer {session.access_token}"
        if session.id_token:
            headers["Cookie"] = f"dhli={session.id_token}"
        try:
            async with http.get(
                SHIPMENTS_URL,
                params={"noRedirect": "true", "language": "de", "cid": "app"},
                headers=headers,
            ) as response:
                if response.status in (401, 403):
                    raise ProviderAuthError(
                        "DHL session is no longer accepted"
                    )
                response.raise_for_status()
                discovery = await response.json(content_type=None)
                self.last_response_shape = {"discovery": _payload_shape(discovery)}
                self.debug_info = {"discovery_http_status": response.status}
                shipment_ids = []
                for shipment in _shipment_entries(discovery):
                        if not isinstance(shipment, dict):
                            continue
                        info = shipment.get("sendungsinfo")
                        # Keep archived entries in the detail request. DHL's
                        # archive is the authoritative source for shipments
                        # whose live tracking details have disappeared.
                        info = info if isinstance(info, dict) else {}
                        shipment_id = (
                            shipment.get("id")
                            or shipment.get("shipmentId")
                            or info.get("id")
                            or info.get("shipmentId")
                            or info.get("piececode")
                            or info.get("sendungsnummer")
                        )
                        if shipment_id:
                            shipment_ids.append(str(shipment_id))
                self.debug_info["discovery_candidate_count"] = len(shipment_ids)
                details = discovery
                if shipment_ids:
                    async with http.get(
                        SHIPMENTS_URL,
                        params={
                            "piececode": ",".join(shipment_ids),
                            "noRedirect": "true",
                            "language": "de",
                            "cid": "app",
                        },
                        headers=headers,
                    ) as detail_response:
                        if detail_response.status in (401, 403):
                            raise ProviderAuthError("DHL session is no longer accepted")
                        detail_response.raise_for_status()
                        details = await detail_response.json(content_type=None)
                        self.last_response_shape["details"] = _payload_shape(details)
                        self.debug_info["details_http_status"] = detail_response.status
                result = parse_shipments(details, self.account)
                self.last_response_shape["parsed_shipments"] = len(result)
                self.debug_info["parsed_detail_count"] = len(result)
                self.debug_info["used_discovery_fallback"] = False
                if not result and details is not discovery:
                    # DHL can return an empty or reduced detail response even though
                    # the discovery response already contains valid shipment objects.
                    result = parse_shipments(discovery, self.account)
                    self.debug_info["used_discovery_fallback"] = True
            if self.include_letters:
                async with http.get(
                    LETTERS_URL, params={"width": "414"}, headers=headers
                ) as response:
                    if response.status in (401, 403):
                        raise ProviderAuthError(
                            "DHL session for letter notifications is no longer accepted"
                        )
                    response.raise_for_status()
                    letters_payload = await response.json(content_type=None)
                    self.debug_info["letters_http_status"] = response.status
                    self.last_response_shape["letters"] = _payload_shape(letters_payload)
                    result.extend(parse_letters(letters_payload, self.account))
                if self.debug:
                    LOGGER.warning(
                        "DHL debug: discovery=%s candidates=%s parsed=%s fallback=%s",
                        self.last_response_shape.get("discovery", {}),
                        self.debug_info.get("discovery_candidate_count", 0),
                        self.debug_info.get("parsed_detail_count", 0),
                        self.debug_info.get("used_discovery_fallback", False),
                    )
            return result
        except (ProviderAuthError, ClientResponseError):
            raise
        except Exception as err:
            raise ProviderUnavailable(
                "DHL response could not be processed"
            ) from err
