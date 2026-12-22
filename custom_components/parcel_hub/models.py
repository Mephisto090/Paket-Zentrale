"""Provider-independent parcel models."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any


_PLAUSIBLE_TRACKING = re.compile(r"TBA[0-9A-Z]{8,}", re.IGNORECASE)


def is_plausible_tracking(value: str | None) -> bool:
    """Return True for an Amazon tracking number (``TBA`` + 8 or more chars)."""
    return bool(value) and _PLAUSIBLE_TRACKING.fullmatch(str(value).strip()) is not None


def amazon_identity(snapshot: dict[str, Any]) -> str:
    """Return the tracking-independent Amazon identity for a snapshot dict."""
    order = str(snapshot.get("order_number") or "").strip().upper()
    provider_id = snapshot.get("provider_id")
    if order:
        return f"amazon:order:{order}:{provider_id}"
    return f"amazon:id:{provider_id}"


@dataclass(slots=True)
class ParcelEvent:
    timestamp: datetime | None
    status: str
    text: str
    location: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "timestamp": self.timestamp.isoformat() if self.timestamp else None,
            "status": self.status,
            "text": self.text,
            "location": self.location,
        }


@dataclass(slots=True)
class Parcel:
    provider: str
    provider_id: str
    tracking_number: str | None = None
    order_number: str | None = None
    description: str | None = None
    status: str = "unknown"
    status_text: str = "Unknown"
    location: str | None = None
    status_time: datetime | None = None
    estimated_delivery: datetime | None = None
    delivery_window: str | None = None
    pickup_location: str | None = None
    pickup_code: str | None = None
    return_status: str | None = None
    history: list[ParcelEvent] = field(default_factory=list)
    account: str | None = None
    raw: dict[str, Any] = field(default_factory=dict, repr=False)

    @property
    def identity(self) -> str:
        """Return a stable identity for registry deduplication."""
        tracking = (self.tracking_number or "").strip().upper()
        order = (self.order_number or "").strip().upper()
        if self.provider == "amazon":
            # Amazon: the tracking number is neither stable nor unique, the
            # order card is. Keep identity independent of it.
            return amazon_identity(
                {"provider_id": self.provider_id, "order_number": order}
            )
        if tracking:
            return f"{self.provider}:tracking:{tracking}"
        if order:
            return f"{self.provider}:order:{order}:{self.provider_id}"
        return f"{self.provider}:id:{self.provider_id}"

    def as_dict(self, *, include_secret: bool = False) -> dict[str, Any]:
        data: dict[str, Any] = {
            "identity": self.identity,
            "provider": self.provider,
            "provider_id": self.provider_id,
            "tracking_number": self.tracking_number,
            "order_number": self.order_number,
            "description": self.description,
            "status": self.status,
            "status_text": self.status_text,
            "location": self.location,
            "status_time": self.status_time.isoformat() if self.status_time else None,
            "estimated_delivery": self.estimated_delivery.isoformat()
            if self.estimated_delivery
            else None,
            "delivery_window": self.delivery_window,
            "pickup_location": self.pickup_location,
            "return_status": self.return_status,
            "history": [event.as_dict() for event in self.history],
            "account": self.account,
        }
        if include_secret and self.pickup_code:
            data["pickup_code"] = self.pickup_code
        return data
