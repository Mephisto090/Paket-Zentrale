"""Defensive normalization for DHL parcel and letter responses."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from ...const import (
    STATUS_DELIVERED,
    STATUS_IN_TRANSIT,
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
    if any(word in normalized for word in ("zugestellt", "delivered")):
        return STATUS_DELIVERED, "Delivered"
    if any(word in normalized for word in ("zustellung", "out for delivery", "wird heute zugestellt")):
        return STATUS_OUT_FOR_DELIVERY, "Out for delivery"
    if any(word in normalized for word in ("retoure", "rücksend", "return")):
        return STATUS_RETURNING, "Returning"
    if any(word in normalized for word in ("problem", "fehlgeleitet", "nicht zugestellt", "verzögert")):
        return STATUS_PROBLEM, "Problem"
    if any(word in normalized for word in ("unterwegs", "transport", "transit", "bearbeitung")):
        return STATUS_IN_TRANSIT, "In transit"
    if any(word in normalized for word in ("angekündigt", "vorbereitet", "elektronisch")):
        return STATUS_PREPARING, "Preparing"
    return STATUS_UNKNOWN, text or "Unknown"


def _events(data: dict[str, Any]) -> list[ParcelEvent]:
    nested = data.get("sendungsinfo")
    nested = nested if isinstance(nested, dict) else {}
    raw_events = (
        data.get("events")
        or data.get("sendungsverlauf")
        or data.get("statusHistory")
        or nested.get("events")
        or nested.get("sendungsverlauf")
        or nested.get("statusHistory")
        or []
    )
    if not isinstance(raw_events, list):
        return []
    result: list[ParcelEvent] = []
    for event in raw_events:
        if not isinstance(event, dict):
            continue
        text = str(
            _value(
                event,
                ("status",),
                ("description",),
                ("text",),
                ("statusText",),
            )
            or "Unknown"
        )
        status, _ = normalize_status(text)
        result.append(
            ParcelEvent(
                timestamp=_date(
                    _value(event, ("timestamp",), ("date",), ("zeitpunkt",))
                ),
                status=status,
                text=text,
                location=_value(
                    event, ("location",), ("ort",), ("locationName",)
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
        text = str(
            _value(
                info,
                ("status",),
                ("statusText",),
                ("statusbeschreibung",),
                ("sendungsdetails", "sendungsverlauf", "kurzStatus"),
                ("sendungsdetails", "sendungsverlauf", "status"),
                ("sendungsdetails", "status"),
            )
            or "Unknown"
        )
        status, status_text = normalize_status(text)
        history = _events(item)
        last = history[-1] if history else None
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
                    item, ("sendungsdetails", "sendungsname"),
                ),
                status=status,
                status_text=status_text,
                location=last.location
                if last
                else _value(
                    info,
                    ("location",),
                    ("ort",),
                    ("sendungsdetails", "sendungsverlauf", "ort"),
                    ("sendungsdetails", "sendungsverlauf", "location"),
                ),
                status_time=last.timestamp
                if last
                else _date(_value(info, ("statusTime",), ("zeitpunkt",))),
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
