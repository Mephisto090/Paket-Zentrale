"""Defensive normalization for DHL parcel and letter responses."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from ...const import (
    STATUS_DELIVERED,
    STATUS_IN_TRANSIT,
    STATUS_ORDERED,
    STATUS_OUT_FOR_DELIVERY,
    STATUS_PREPARING,
    STATUS_PROBLEM,
    STATUS_RETURNING,
    STATUS_UNKNOWN,
)
from ...models import Parcel, ParcelEvent


def _value(data: dict[str, Any], *paths: tuple[str, ...]) -> Any:
    for path in paths:
        current: Any = data
        for key in path:
            if not isinstance(current, dict) or key not in current:
                current = None
                break
            current = current[key]
        if current not in (None, ""):
            return current
    return None

def _find_status_text(*containers: Any) -> str | None:
    """Find a human-readable DHL status in nested shipment data."""
    direct_keys = (
        "status", "statusText", "statusbeschreibung", "statusDescription",
        "kurzStatus", "langStatus", "sendungsstatus", "shipmentStatus",
    )
    event_keys = ("description", "text", "ereignis", "eventText", "statusText")
    seen: set[int] = set()

    def walk(node: Any, depth: int = 0) -> str | None:
        if depth > 8:
            return None
        if isinstance(node, dict):
            marker = id(node)
            if marker in seen:
                return None
            seen.add(marker)
            for key in direct_keys:
                value = node.get(key)
                if isinstance(value, str) and value.strip():
                    return value.strip()
            for key in event_keys:
                value = node.get(key)
                if isinstance(value, str) and value.strip():
                    return value.strip()
            for value in node.values():
                found = walk(value, depth + 1)
                if found:
                    return found
        elif isinstance(node, list):
            for value in node:
                found = walk(value, depth + 1)
                if found:
                    return found
        return None

    for container in containers:
        found = walk(container)
        if found:
            return found
    return None


def _shipment_entries(payload: Any) -> list[dict[str, Any]]:
    """Find DHL shipment objects in all known response wrappers."""
    if not isinstance(payload, (dict, list)):
        return []
    found: list[dict[str, Any]] = []
    seen: set[int] = set()

    def walk(node: Any, depth: int = 0) -> None:
        if depth > 6:
            return
        if isinstance(node, dict):
            marker = id(node)
            if marker in seen:
                return
            seen.add(marker)
            nested_info = node.get("sendungsinfo")
            nested_details = node.get("sendungsdetails")
            nested_info = nested_info if isinstance(nested_info, dict) else {}
            nested_details = nested_details if isinstance(nested_details, dict) else {}
            has_tracking = any(
                container.get(key) not in (None, "")
                for container in (node, nested_info, nested_details)
                for key in (
                    "id",
                    "shipmentId",
                    "trackingNumber",
                    "sendungsnummer",
                    "piececode",
                )
            )
            if (nested_info or nested_details) and has_tracking:
                found.append(node)
                return
            for key, value in node.items():
                if str(key).casefold() in {"sendungen", "shipments", "parcels"}:
                    if isinstance(value, list):
                        for item in value:
                            walk(item, depth + 1)
                        continue
                    if isinstance(value, dict):
                        walk(value, depth + 1)
                        continue
                if isinstance(value, (dict, list)):
                    walk(value, depth + 1)
        elif isinstance(node, list):
            for value in node:
                walk(value, depth + 1)

    walk(payload)
    if found:
        return found
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)]
    return []
def _date(value: Any) -> datetime | None:
    if not value:
        return None
    if isinstance(value, datetime):
        return value
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    return None


def normalize_status(text: str | None) -> tuple[str, str]:
    normalized = (text or "").casefold()
    if any(
        word in normalized
        for word in (
            "zugestellt",
            "zustellung erfolgreich",
            "delivery successful",
            "delivered",
            "abholung in der filiale ist erfolgt",
            "sendung abgeholt",
            "empfänger hat die sendung",
        )
    ):
        return STATUS_DELIVERED, "Delivered"
    if any(
        word in normalized
        for word in ("zustellung", "out for delivery", "wird heute zugestellt")
    ):
        return STATUS_OUT_FOR_DELIVERY, "Out for delivery"
    if any(word in normalized for word in ("retoure", "rücksend", "return")):
        return STATUS_RETURNING, "Returning"
    if any(word in normalized for word in ("problem", "fehlgeleitet", "nicht zugestellt", "verzögert")):
        return STATUS_PROBLEM, "Problem"
    if any(
        word in normalized
        for word in (
            "unterwegs",
            "transport",
            "transit",
            "bearbeitung",
            "sortierung",
            "briefzentrum",
            "verteilzentrum",
            "ankunft",
            "abgang",
        )
    ):
        return STATUS_IN_TRANSIT, "In transit"
    if any(word in normalized for word in ("angekündigt", "vorbereitet", "elektronisch", "auftragsdaten")):
        return STATUS_PREPARING, "Preparing"
    # DHL frequently introduces new localized status texts. Treat a
    # non-empty shipment status as in transit until a more specific mapping
    # is known, instead of exposing an unusable "unknown" state.
    fallback_text = (text or "").strip()
    if fallback_text.casefold() in {"", "unknown", "unbekannt"}:
        fallback_text = "In transit"
    return STATUS_IN_TRANSIT, fallback_text


def _is_archived(data: dict[str, Any]) -> bool:
    """Return whether DHL places an entry in its archived shipment list."""
    info = data.get("sendungsinfo") if isinstance(data.get("sendungsinfo"), dict) else {}
    for container in (data, info):
        value = _value(
            container,
            ("sendungsliste",),
            ("shipmentList",),
            ("list",),
        )
        if isinstance(value, str) and value.casefold() in {"archiviert", "archived"}:
            return True
    return False


def _events(data: dict[str, Any]) -> list[ParcelEvent]:
    """Read DHL events from nested sendungsverlauf structures."""
    candidates: list[dict[str, Any]] = []
    seen_nodes: set[int] = set()
    seen_events: set[int] = set()
    event_keys = {"events", "sendungsverlauf", "statushistory", "trackingevents", "history"}

    def collect(node: Any, depth: int = 0) -> None:
        if depth > 8 or not isinstance(node, (dict, list)):
            return
        marker = id(node)
        if marker in seen_nodes:
            return
        seen_nodes.add(marker)
        if isinstance(node, dict):
            for key, value in node.items():
                key_name = str(key).casefold()
                if key_name in event_keys:
                    values = value if isinstance(value, list) else [value]
                    for item in values:
                        if isinstance(item, dict) and id(item) not in seen_events:
                            seen_events.add(id(item))
                            candidates.append(item)
                collect(value, depth + 1)
        else:
            for value in node:
                collect(value, depth + 1)

    collect(data)
    result: list[ParcelEvent] = []
    for event in candidates:
        text = str(
            _value(
                event,
                ("status",),
                ("statusText",),
                ("kurzStatus",),
                ("description",),
                ("text",),
                ("ereignis",),
                ("eventText",),
            )
            or _find_status_text(event)
            or "Unknown"
        )
        status, _ = normalize_status(text)
        result.append(
            ParcelEvent(
                timestamp=_date(
                    _value(
                        event,
                        ("timestamp",),
                        ("date",),
                        ("zeitpunkt",),
                        ("datum",),
                    )
                ),
                status=status,
                text=text,
                location=_value(
                    event,
                    ("location",),
                    ("ort",),
                    ("locationName",),
                    ("standort",),
                ),
            )
        )
    return result


def parse_shipments(payload: Any, account: str | None = None) -> list[Parcel]:
    entries = _shipment_entries(payload)
    result: list[Parcel] = []
    for item in entries:
        if not isinstance(item, dict):
            continue
        info = (
            item.get("sendungsinfo")
            if isinstance(item.get("sendungsinfo"), dict)
            else item
        )
        tracking = _value(
            item,
            ("trackingNumber",),
            ("sendungsnummer",),
            ("piececode",),
            ("id",),
        ) or _value(
            info,
            ("trackingNumber",),
            ("sendungsnummer",),
            ("piececode",),
            ("id",),
        ) or _value(
            item.get("sendungsdetails", {}),
            ("trackingNumber",),
            ("sendungsnummer",),
            ("piececode",),
            ("id",),
        )
        if not tracking:
            continue
        details = (
            item.get("sendungsdetails")
            if isinstance(item.get("sendungsdetails"), dict)
            else {}
        )
        text = _find_status_text(item, info, details) or "Unknown"
        status, status_text = normalize_status(text)
        history = _events(item)
        if history:
            # DHL sometimes exposes a stale top-level status while the final
            # event already says delivered, picked up, or returned.
            last = history[-1]
            status, status_text = normalize_status(last.text)
        else:
            if _is_archived(item):
                # DHL can retain a shipment in the archive after removing
                # its detailed tracking events. An archived entry without an
                # explicit return status is a completed delivery, not transit.
                if status in {
                    STATUS_ORDERED,
                    STATUS_PREPARING,
                    STATUS_IN_TRANSIT,
                    STATUS_UNKNOWN,
                }:
                    status = STATUS_DELIVERED
                    status_text = "Delivered"
            history = [
                ParcelEvent(
                    timestamp=None,
                    status=status,
                    text=status_text,
                    location=None,
                )
            ]
            last = history[-1]
        result.append(
            Parcel(
                provider="dhl",
                provider_id=str(
                    _value(item, ("id",), ("shipmentId",))
                    or _value(info, ("id",), ("shipmentId",))
                    or tracking
                ),
                tracking_number=str(tracking),
                order_number=_value(
                    item, ("orderNumber",), ("bestellnummer",)
                ),
                description=_value(
                    item, ("description",), ("name",), ("bezeichnung",)
                ) or _value(
                    info,
                    ("description",),
                    ("name",),
                    ("bezeichnung",),
                    ("sendungsname",),
                ) or _value(
                    details, ("description",), ("name",), ("bezeichnung",), ("sendungsname",)
                ) or str(tracking),
                status=status,
                status_text=status_text,
                location=last.location
                if last
                else _value(
                    details,
                    ("location",),
                    ("ort",),
                    ("standort",),
                )
                or _value(info, ("location",), ("ort",)),
                status_time=last.timestamp
                if last
                else _date(
                    _value(
                        details,
                        ("statusTime",),
                        ("zeitpunkt",),
                        ("datum",),
                    )
                    or _value(info, ("statusTime",), ("zeitpunkt",))
                ),
                estimated_delivery=_date(
                    _value(info, ("estimatedDelivery",), ("zustelltag",))
                ),
                delivery_window=_value(
                    info, ("deliveryWindow",), ("zustellzeitfenster",)
                ),
                pickup_location=_value(
                    info, ("pickupLocation",), ("abholort",), ("packstation",)
                ),
                pickup_code=_value(
                    info, ("pickupCode",), ("abholcode",)
                ),
                return_status=_value(
                    info, ("returnStatus",), ("retourenstatus",)
                ),
                history=history,
                account=account,
            )
        )
    return result


def parse_letters(payload: Any, account: str | None = None) -> list[Parcel]:
    entries = (
        payload.get("advices", payload.get("briefe", []))
        if isinstance(payload, dict)
        else []
    )
    if not isinstance(entries, list):
        return []
    result: list[Parcel] = []
    for item in entries:
        if not isinstance(item, dict):
            continue
        tracking = _value(
            item,
            ("trackingNumber",),
            ("sendungsnummer",),
            ("matrixCode",),
            ("id",),
        )
        if not tracking:
            continue
        text = str(
            _value(item, ("status",), ("statusText",), ("description",))
            or "Letter announced"
        )
        status, status_text = normalize_status(text)
        result.append(
            Parcel(
                provider="dhl",
                provider_id=f"letter:{tracking}",
                tracking_number=str(tracking),
                description=_value(
                    item, ("type",), ("briefart",), ("description",)
                )
                or "Brief",
                status=status,
                status_text=status_text,
                status_time=_date(
                    _value(item, ("statusTime",), ("zeitpunkt",))
                ),
                estimated_delivery=_date(
                    _value(item, ("estimatedDelivery",), ("zustelldatum",))
                ),
                history=_events(item),
                account=account,
            )
        )
    return result
