"""Amazon web-session authentication with bounded form handling.

The flow intentionally mirrors the multi-step browser flow used by the
ioBroker parcel adapter, but keeps credentials, OTPs, cookies and HTML out of
logs. CAPTCHA remains a manual user action.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from html.parser import HTMLParser
from http.cookies import CookieError, SimpleCookie
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit

from aiohttp import ClientError, ClientResponseError, ClientSession
from yarl import URL

from ..base import ProviderAuthError, ProviderUnavailable
from .parser import detect_auth_challenge, detect_auth_state
from ...amazon_flow import generate_totp

LOGGER = logging.getLogger(__name__)

_SENSITIVE_FIELD_MARKERS = (
    "password",
    "passwd",
    "pass",
    "otp",
    "code",
    "token",
    "cookie",
    "secret",
    "session",
    "challenge",
    "csrf",
    "assertion",
    "email",
    "username",
    "login",
)

def _masked_value(name: str, value: object) -> str:
    """Mask sensitive form values while keeping safe values useful for debugging."""
    if value is None:
        return "<none>"
    text = str(value).replace("\n", "\\n").replace("\r", "\\r")
    if any(marker in name.casefold() for marker in _SENSITIVE_FIELD_MARKERS):
        return "********"
    if len(text) > 160:
        return f"{text[:157]}..."
    return text

def _safe_query_keys(url: str) -> list[str]:
    """Return only query parameter names, never query values."""
    return sorted({key for key, _value in parse_qsl(urlsplit(url).query, keep_blank_values=True)})

def _redact_html(html: str, limit: int = 30000) -> str:
    """Redact secrets and personal identifiers from an HTML trace snapshot."""
    value = re.sub(r"<(script|style)\b[^>]*>.*?</\1>", "<\1>[redacted]</\1>", html, flags=re.I | re.S)
    # Mask values in form controls whose names identify credentials or tokens.
    sensitive_input = re.compile(
        r"(<input\b[^>]*(?:name|id)=([\"'])(?:[^\"']*"
        r"(?:password|passwd|otp|token|secret|csrf|session|code|email|username)"
        r"[^\"']*)\2[^>]*\bvalue=)([\"'])[^>]*?\3",
        re.I,
    )
    value = sensitive_input.sub(r"\1\3********\3", value)
    value = re.sub(
        r"([?&](?:token|code|otp|session|csrf|password|email|username)=)[^&\"'<> ]+",
        r"\1********",
        value,
        flags=re.I,
    )
    value = re.sub(
        r"\b[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}\b",
        "[redacted-email]",
        value,
    )
    # Tracking/order numbers are not authentication secrets, but are personal
    # shipment data and are not needed to identify the login branch.
    value = re.sub(
        r"\b(?:TBA[0-9A-Z]{8,}|[0-9]{10,30})\b",
        "[redacted-number]",
        value,
        flags=re.I,
    )
    if len(value) > limit:
        return value[:limit] + "\n[HTML trace truncated]"
    return value


def _amazon_base_url(store: str) -> str:
    """Return Amazon's canonical web host for the configured marketplace."""
    host = store.strip().lower()
    if not host.startswith("www."):
        host = f"www.{host}"
    return f"https://{host}"


_AMAZON_UA = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 16_7_7 like Mac OS X) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148"
)



_NON_FIELD_TYPES = {"submit", "button", "image", "reset", "file"}
_SUCCESS_MARKER = "js-yo-main-content"
_DEVICE_FIELD = "otpDeviceContext"
_OTP_KEYS = {"otp", "otpcode", "code", "verificationcode", "auth-mfa-otpcode"}


@dataclass(slots=True)
class _Form:
    name: str
    id: str
    action: str | None
    # field name -> (input type, value); only inputs carrying a value attribute
    # or being text-like are kept in `fields`/`inputs`.
    inputs: dict[str, tuple[str, str]]
    fields: dict[str, str]
    # radio group name -> all option values (in document order)
    options: dict[str, list[str]] = field(default_factory=dict)

    def has_input_type(self, *types: str) -> bool:
        return any(kind in types for kind, _value in self.inputs.values())


class _FormParser(HTMLParser):
    """Collect every form with its inputs (like the ioBroker reference)."""

    def __init__(self) -> None:
        super().__init__()
        self.forms: list[_Form] = []
        self._current: _Form | None = None

    def handle_starttag(self, tag: str, attrs) -> None:
        values = {key: (val if val is not None else "") for key, val in attrs}
        if tag == "form":
            self._current = _Form(
                name=values.get("name", ""),
                id=values.get("id", ""),
                action=values.get("action") or None,
                inputs={},
                fields={},
            )
            self.forms.append(self._current)
        elif tag == "input" and self._current is not None and values.get("name"):
            name = values["name"]
            input_type = values.get("type", "text").casefold()
            if input_type in _NON_FIELD_TYPES:
                return
            value = values.get("value", "")
            if input_type == "radio":
                self._current.options.setdefault(name, []).append(value)
            self._current.inputs[name] = (input_type, value)
            if "value" in values:
                self._current.fields[name] = value

    def handle_endtag(self, tag: str) -> None:
        if tag == "form":
            self._current = None

    @staticmethod
    def parse(html: str) -> list[_Form]:
        parser = _FormParser()
        parser.feed(html)
        parser.close()
        return parser.forms


class _HiddenParser(HTMLParser):
    """Collect every hidden input of the whole page, regardless of form."""

    def __init__(self) -> None:
        super().__init__()
        self.hidden: dict[str, str] = {}

    def handle_starttag(self, tag: str, attrs) -> None:
        if tag != "input":
            return
        values = {key: (val if val is not None else "") for key, val in attrs}
        if values.get("type", "").casefold() == "hidden" and values.get("name"):
            self.hidden[values["name"]] = values.get("value", "")

    @staticmethod
    def parse(html: str) -> dict[str, str]:
        parser = _HiddenParser()
        parser.feed(html)
        parser.close()
        return parser.hidden


def _select_form(forms: list[_Form]) -> _Form | None:
    """Prefer `signIn`, then a form with email/password input, then first with action."""
    for form in forms:
        if form.name == "signIn" or form.id == "signIn":
            return form
    for form in forms:
        if form.has_input_type("password", "email") or any(
            key.casefold() in {"email", "password"} for key in form.inputs
        ):
            return form
    for form in forms:
        if form.action:
            return form
    return forms[0] if forms else None


def _is_success_page(html: str) -> bool:
    return _SUCCESS_MARKER in html.casefold()


_SUMMARY_MARKERS = ("js-yo-main-content", "captcha", "otp", "login")


def _summary_token(value: str, limit: int = 40) -> str:
    """Shorten a structural name and drop anything that looks like an e-mail."""
    value = re.sub(r"\S+@\S+", "[redacted-email]", value.strip())
    return value[:limit]


_MESSAGE_MARKERS = (
    "auth-error-message-box",
    "auth-warning-message-box",
    "auth-info-message-box",
    "ap_error_page_message",
    "a-alert-heading",
    "a-alert-content",
)
_VOID_TAGS = {
    "area", "base", "br", "col", "embed", "hr", "img", "input", "link",
    "meta", "param", "source", "track", "wbr",
}
_MAX_MESSAGES = 6
_MAX_MESSAGE_LEN = 120
_MAX_AUTH_IDS = 20
_MAX_REDIRECTS = 3


def _mask_message(text: str) -> str:
    """Normalize whitespace, mask e-mails and 3+ digit runs, shorten."""
    text = re.sub(r"\s+", " ", text).strip()
    text = re.sub(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", "[redacted-email]", text)
    text = re.sub(r"\S+@\S+", "[redacted-email]", text)
    text = re.sub(r"\d{3,}", "#", text)
    return text[:_MAX_MESSAGE_LEN]


def _mask_path(value: str) -> str:
    """Return only the path of a URL, with long digit runs masked."""
    path = urlsplit(value.strip()).path
    return re.sub(r"\d{3,}", "#", path)[:80]


class _PageInfoParser(HTMLParser):
    """Collect message texts, auth-* ids, script counts and redirect paths."""

    def __init__(self) -> None:
        super().__init__()
        self.messages: list[str] = []
        self.heading: str | None = None
        self.auth_ids: list[str] = []
        self.noscript = False
        self.script_count = 0
        self.redirects: list[str] = []
        self._stack: list[tuple[str, dict | None, bool]] = []
        self._in_script = False
        self._script_parts: list[str] = []
        self._in_title = False

    def _capturing(self) -> list[dict]:
        return [cap for _tag, cap, _alert in self._stack if cap is not None]

    def handle_starttag(self, tag: str, attrs) -> None:
        values = {key: (val or "") for key, val in attrs}
        elem_id = values.get("id", "")
        if elem_id.startswith("auth-") and elem_id not in self.auth_ids:
            if len(self.auth_ids) < _MAX_AUTH_IDS:
                self.auth_ids.append(_summary_token(elem_id))
        if tag == "noscript":
            self.noscript = True
        if tag == "meta" and values.get("http-equiv", "").casefold() == "refresh":
            match = re.search(r"url\s*=\s*['\"]?([^'\";]+)", values.get("content", ""), re.I)
            if match:
                self._add_redirect(match.group(1))
        if tag == "script":
            self.script_count += 1
            self._in_script = True
            self._script_parts = []
        if tag == "style":
            self._in_script = True
            self._script_parts = []
        if tag == "title":
            self._in_title = True
        if tag in _VOID_TAGS:
            return
        label = f"{elem_id} {values.get('class', '')}".casefold()
        capture = None
        in_alert = any(is_alert for _t, _c, is_alert in self._stack)
        if (
            any(marker in label for marker in _MESSAGE_MARKERS)
            or (in_alert and "a-list-item" in label)
            or (tag in {"h1", "h2"} and self.heading is None)
        ):
            capture = {"parts": [], "heading": tag in {"h1", "h2"} and not any(
                marker in label for marker in _MESSAGE_MARKERS
            )}
        self._stack.append((tag, capture, "a-alert" in label))

    def _add_redirect(self, target: str) -> None:
        path = _mask_path(target)
        if path and path not in self.redirects and len(self.redirects) < _MAX_REDIRECTS:
            self.redirects.append(path)

    def handle_startendtag(self, tag: str, attrs) -> None:
        self.handle_starttag(tag, attrs)

    def handle_data(self, data: str) -> None:
        if self._in_script:
            self._script_parts.append(data)
            return
        if self._in_title:
            return
        for cap in self._capturing():
            cap["parts"].append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag in {"script", "style"} and self._in_script:
            self._in_script = False
            if tag == "script":
                script = "".join(self._script_parts)
                for match in re.finditer(
                    r"window\.location(?:\.href)?\s*=\s*['\"]([^'\"]+)['\"]", script
                ):
                    self._add_redirect(match.group(1))
            self._script_parts = []
            return
        if tag == "title":
            self._in_title = False
        if tag in _VOID_TAGS:
            return
        for index in range(len(self._stack) - 1, -1, -1):
            if self._stack[index][0] == tag:
                popped = self._stack[index:]
                del self._stack[index:]
                for _tag, cap, _alert in popped:
                    if cap is not None:
                        self._finish(cap)
                break

    def _finish(self, cap: dict) -> None:
        text = _mask_message("".join(cap["parts"]))
        if not text:
            return
        if cap["heading"]:
            if self.heading is None:
                self.heading = text
            return
        if text not in self.messages:
            self.messages.append(text)

    def close(self) -> None:
        super().close()
        for _tag, cap, _alert in reversed(self._stack):
            if cap is not None:
                self._finish(cap)
        self._stack.clear()


def _page_info(html: str) -> dict[str, object]:
    parser = _PageInfoParser()
    try:
        parser.feed(html)
        parser.close()
    except Exception:  # noqa: BLE001 - diagnostics must never break the login flow
        pass
    messages = list(parser.messages)
    if parser.heading and parser.heading not in messages:
        messages.append(parser.heading)
    return {
        "messages": messages[:_MAX_MESSAGES],
        "auth_ids": parser.auth_ids[:_MAX_AUTH_IDS],
        "noscript": parser.noscript,
        "scripts": parser.script_count,
        "redirects": parser.redirects[:_MAX_REDIRECTS],
    }


def _summarize_unknown_page(html: str, url: str, status: int | None) -> str:
    """Return a structural, masked description of an unrecognized page.

    Contains only: host + path of the URL, HTTP status, shortened <title>,
    form ids/names with action paths, input names and types (no values),
    known marker hits, the HTML length, masked Amazon message-box texts
    (digits >= 3 and e-mails masked, no script/style content), auth-* ids,
    noscript/script counts and redirect target paths. Never query, fragment,
    cookies, input values or HTML excerpts.
    """
    parts = urlsplit(url)
    location = f"{parts.hostname or ''}{parts.path}"
    title_match = re.search(r"<title[^>]*>(.*?)</title>", html, re.I | re.S)
    title = ""
    if title_match:
        title = re.sub(r"\s+", " ", title_match.group(1)).strip()
        title = _summary_token(title, 80)
    forms = []
    for form in _FormParser.parse(html)[:10]:
        forms.append(
            {
                "id": _summary_token(form.id),
                "name": _summary_token(form.name),
                "action_path": urlsplit(form.action or "").path[:80],
                "inputs": [
                    f"{_summary_token(name)}:{_summary_token(kind, 20)}"
                    for name, (kind, _value) in list(form.inputs.items())[:30]
                ],
            }
        )
    lowered = html.casefold()
    markers = [marker for marker in _SUMMARY_MARKERS if marker in lowered]
    info = _page_info(html)
    return (
        f"url={location} status={status} title={title!r} "
        f"forms={forms} markers={markers} html_length={len(html)} "
        f"messages={info['messages']} auth_ids={info['auth_ids']} "
        f"noscript={info['noscript']} scripts={info['scripts']} "
        f"redirects={info['redirects']}"
    )


@dataclass(slots=True)
class AmazonSession:
    """Amazon cookies by name, with optional domain/path/secure metadata.

    The legacy format is a flat ``{name: value}`` mapping. It is still read
    and, as long as no metadata is known, also written unchanged.
    """

    cookies: dict[str, str]
    meta: dict[str, dict[str, object]] = field(default_factory=dict)

    @classmethod
    def from_value(cls, value: str | dict | None) -> "AmazonSession":
        if not value:
            return cls({})
        if isinstance(value, str):
            try:
                value = json.loads(value)
            except json.JSONDecodeError as err:
                raise ProviderAuthError("Amazon session is not valid JSON") from err
        if not isinstance(value, dict):
            raise ProviderAuthError("Amazon session has an invalid format")
        cookies = value.get("cookies", value)
        meta: dict[str, dict[str, object]] = {}
        if isinstance(cookies, list):
            flat: dict[str, object] = {}
            for item in cookies:
                if not isinstance(item, dict) or not item.get("name"):
                    continue
                name = str(item["name"])
                flat[name] = item.get("value")
                if item.get("domain") or item.get("path") or item.get("secure"):
                    meta[name] = {
                        "domain": str(item.get("domain") or ""),
                        "path": str(item.get("path") or "/"),
                        "secure": bool(item.get("secure", False)),
                    }
            cookies = flat
        if not isinstance(cookies, dict):
            raise ProviderAuthError("Amazon cookies have an invalid format")
        clean = {
            str(key): str(item)
            for key, item in cookies.items()
            if key and item is not None
        }
        return cls(clean, {name: m for name, m in meta.items() if name in clean})

    @classmethod
    def from_jar(cls, jar, base: str) -> "AmazonSession":
        """Build a session with full cookie attributes from a cookie jar."""
        host = urlsplit(base).hostname or ""
        cookies: dict[str, str] = {}
        meta: dict[str, dict[str, object]] = {}
        for name, morsel in jar.filter_cookies(URL(base)).items():
            cookies[name] = morsel.value
            meta[name] = {
                "domain": morsel["domain"] or host,
                "path": morsel["path"] or "/",
                "secure": bool(morsel["secure"]),
            }
        return cls(cookies, meta)

    def apply_to_jar(self, jar, base: str) -> None:
        """Load the stored cookies into a ClientSession cookie jar."""
        url = URL(base)
        for name, value in self.cookies.items():
            info = self.meta.get(name, {})
            cookie: SimpleCookie = SimpleCookie()
            try:
                cookie[name] = value
                cookie[name]["path"] = str(info.get("path") or "/")
                if info.get("domain"):
                    cookie[name]["domain"] = str(info["domain"])
                if info.get("secure"):
                    cookie[name]["secure"] = True
            except CookieError:
                continue
            jar.update_cookies(cookie, url)

    def merge(self, other: "AmazonSession") -> None:
        """Take over new or rotated cookies from another session."""
        self.cookies.update(other.cookies)
        self.meta.update(other.meta)

    def header(self) -> str:
        return "; ".join(f"{key}={value}" for key, value in self.cookies.items())

    def as_dict(self) -> dict[str, object]:
        if not self.meta:
            return {"cookies": dict(self.cookies)}
        return {
            "cookies": [
                {
                    "name": name,
                    "value": value,
                    "domain": str(self.meta.get(name, {}).get("domain", "")),
                    "path": str(self.meta.get(name, {}).get("path", "/")),
                    "secure": bool(self.meta.get(name, {}).get("secure", False)),
                }
                for name, value in self.cookies.items()
            ]
        }


class AmazonAuth:
    def __init__(
        self,
        session: AmazonSession,
        username: str | None,
        password: str | None,
        totp_secret: str | None = None,
        debug: bool = False,
    ) -> None:
        self.session = session
        self.username = username
        self.password = password
        self.totp_secret = totp_secret
        self.debug = debug
        # Secret-free diagnostic stage for Home Assistant entities/logs.
        self.auth_stage = "idle"
        self.auth_challenge = "unknown"
        # Kept only in memory between the credential and OTP form steps.
        self._pending_otp: dict | None = None
        # Secret-free structural summary of the last unrecognized page.
        self.last_page_summary: str | None = None
        self._last_status: int | None = None

    def _record_unknown_page(self, html: str, url: str, where: str) -> None:
        """Log and store a masked summary of an unrecognized page."""
        self.last_page_summary = _summarize_unknown_page(
            html, url, self._last_status
        )
        LOGGER.warning(
            "Amazon unknown page after %s: %s", where, self.last_page_summary
        )

    def _trace(self, event: str, **details: object) -> None:
        """Write only safe Amazon authentication progress details."""
        if self.debug:
            LOGGER.warning("Amazon debug: %s %s", event, details)

    def _trace_http(self, event: str, response, html: str) -> None:
        """Log HTTP metadata and a redacted HTML snapshot."""
        response_url = str(response.url)
        self._trace(
            event,
            status=response.status,
            path=urlsplit(response_url).path,
            query_keys=_safe_query_keys(response_url),
            body_chars=len(html),
        )
        if self.debug:
            LOGGER.warning(
                "Amazon debug HTML snapshot (%s, redacted):\\n%s",
                event,
                _redact_html(html),
            )

    def _trace_form(
        self,
        event: str,
        action: str,
        form: dict[str, str],
        *,
        include_values: bool = True,
    ) -> None:
        """Log form keys and masked values, never secrets in clear text."""
        fields = {
            name: _masked_value(name, value)
            for name, value in sorted(form.items())[:60]
        }
        self._trace(
            event,
            action_path=urlsplit(action).path,
            action_query_keys=_safe_query_keys(action),
            field_count=len(form),
            fields=fields if include_values else sorted(form)[:60],
        )

    @staticmethod
    def _headers(
        base: str,
        referer: str | None = None,
        *,
        form: bool = False,
    ) -> dict[str, str]:
        headers = {
            "Accept": (
                "text/html,application/xhtml+xml,application/xml;q=0.9,"
                "image/avif,image/webp,image/apng,*/*;q=0.8"
            ),
            "Accept-Language": "de-DE,de;q=0.9",
            "Accept-Charset": "utf-8",
            "Cache-Control": "no-store",
            "Pragma": "no-cache",
            "Sec-Fetch-Mode": "navigate",
            "Sec-Fetch-Site": "same-origin" if referer else "none",
            "Sec-Fetch-Dest": "document",
            "User-Agent": _AMAZON_UA,
        }
        if referer:
            headers["Referer"] = referer
            headers["Origin"] = base
        if form:
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        return headers

    @staticmethod
    def _form(html: str, fallback: str) -> tuple[str, dict[str, str]]:
        form = _select_form(_FormParser.parse(html))
        if form is None:
            return urljoin(fallback, ""), {}
        # Empty/missing action: browsers post to the current page URL.
        return urljoin(fallback, form.action or ""), dict(form.fields)

    @staticmethod
    def _is_two_step(html: str) -> bool:
        return not re.search(r"<input[^>]+type=[\"\']password[\"\']", html, re.I)

    async def _post_form(
        self,
        http: ClientSession,
        url: str,
        form: dict[str, str],
        base: str,
        cookies: dict[str, str] | None = None,
        referer: str | None = None,
    ) -> tuple[str, str]:
        # Referer is the page that contained the form; target URL only as fallback.
        headers = self._headers(base, referer or url, form=True)
        if cookies:
            headers["Cookie"] = "; ".join(
                f"{key}={value}" for key, value in cookies.items()
            )
        self._trace_form("form_request", url, form)
        try:
            async with http.post(
                url,
                data=form,
                headers=headers,
            ) as response:
                response.raise_for_status()
                html = await response.text()
                self._last_status = response.status
                self._trace_http("form_response", response, html)
                return html, str(response.url)
        except ClientResponseError as err:
            self.auth_stage = "provider_unavailable"
            status = f" HTTP {err.status}" if err.status else ""
            raise ProviderUnavailable(
                f"Amazon sign-in is currently unavailable{status}"
            ) from err
        except (ClientError, TimeoutError) as err:
            self.auth_stage = "provider_unavailable"
            self._trace("network_error", exception=type(err).__name__)
            raise ProviderUnavailable(
                "Amazon sign-in is currently unavailable"
            ) from err

    def _prepare_device_select(
        self, html: str, response_url: str
    ) -> tuple[dict[str, str], str, str] | None:
        """Build the device-selection POST (TOTP preferred if a secret exists).

        Returns ``(form, url, kind)`` where kind is TOTP, SMS or unknown, or
        None when no selectable option can be found.
        """
        forms = _FormParser.parse(html)
        form = next((f for f in forms if f.id == "auth-select-device-form"), None)
        if form is None:
            form = next(
                (f for f in forms if _DEVICE_FIELD in f.options), None
            )
        if form is None:
            return None
        options = [o for o in form.options.get(_DEVICE_FIELD, []) if o]
        if not options:
            return None
        chosen = options[0]
        if self.totp_secret:
            chosen = next((o for o in options if "totp" in o.casefold()), chosen)
        lowered = chosen.casefold()
        kind = "TOTP" if "totp" in lowered else "SMS" if "sms" in lowered else "unknown"
        payload = dict(form.fields)
        payload.pop("undefined", None)
        payload[_DEVICE_FIELD] = chosen
        return payload, urljoin(response_url, form.action or ""), kind

    @staticmethod
    def _cookies(http: ClientSession, base: str) -> dict[str, str]:
        """Return cookies without exposing them to logs or diagnostics."""
        jar = http.cookie_jar.filter_cookies(base)
        return {name: cookie.value for name, cookie in jar.items()}

    @staticmethod
    def _prepare_otp_form(html: str, response_url: str) -> tuple[dict[str, str], str]:
        """Build the verification form for the detected variant (MFA or CVF)."""
        form, url, _meta = AmazonAuth._prepare_otp_form_ex(html, response_url)
        return form, url

    @staticmethod
    def _prepare_otp_form_ex(
        html: str, response_url: str
    ) -> tuple[dict[str, str], str, dict[str, str]]:
        """Like ``_prepare_otp_form`` plus masked form metadata for logging."""
        forms = _FormParser.parse(html)
        used: list[_Form | None] = [None]

        def finish(
            verify_form: dict[str, str], url: str
        ) -> tuple[dict[str, str], str, dict[str, str]]:
            src = used[0]
            meta = {
                "id": _summary_token(src.id) if src else "",
                "name": _summary_token(src.name) if src else "",
                "action_path": urlsplit(urljoin(response_url, src.action or "")).path
                if src
                else "",
            }
            return verify_form, url, meta

        def is_mfa(form: _Form) -> bool:
            return (
                "auth-mfa" in form.id.casefold()
                or "auth-mfa" in form.name.casefold()
                or any(key.casefold() in {"otpcode", "auth-mfa-otpcode"} for key in form.inputs)
            )

        def is_cvf(form: _Form) -> bool:
            return "/ap/cvf" in (form.action or "").casefold() or any(
                key.casefold() == "code" for key in form.inputs
            )

        mfa = next((f for f in forms if is_mfa(f)), None)
        cvf = None if mfa else next((f for f in forms if is_cvf(f)), None)
        if mfa is not None:
            # Like the ioBroker reference: all hidden inputs of the whole
            # page, overridden by the MFA form's own fields.
            verify_form = _HiddenParser.parse(html)
            verify_form.update(mfa.fields)
            verify_form.pop("undefined", None)
            verify_form["deviceId"] = verify_form.get("deviceId") or ""
            verify_form["otpCode"] = ""
            verify_form["rememberDevice"] = "true"
            # Empty/missing action: browsers post to the current page URL.
            used[0] = mfa
            return finish(verify_form, urljoin(response_url, mfa.action or ""))
        if cvf is not None:
            verify_form = dict(cvf.fields)
            verify_form.pop("undefined", None)
            verify_form["code"] = ""
            verify_form["action"] = "code"
            used[0] = cvf
            return finish(verify_form, urljoin(response_url, cvf.action or ""))
        # Unknown variant: use the selected form and its own OTP-like fields.
        form = _select_form(forms)
        verify_form = dict(form.fields) if form else {}
        verify_form.pop("undefined", None)
        otp_fields = [
            name
            for name, (input_type, _value) in (form.inputs.items() if form else [])
            if input_type in {"text", "tel", "number"}
            and any(m in name.casefold() for m in ("otp", "code", "verification"))
        ]
        for field in otp_fields or ["code"]:
            verify_form[field] = ""
        if not otp_fields:
            verify_form["action"] = "code"
        used[0] = form
        return finish(
            verify_form, urljoin(response_url, (form.action if form else None) or "")
        )

    async def async_submit_pending_otp(self, http: ClientSession, otp: str) -> AmazonSession:
        if not self._pending_otp:
            raise ProviderAuthError("Amazon OTP session is no longer available")
        pending = self._pending_otp
        form = dict(pending["form"])
        # Fill only the code fields of the detected variant.
        for key in list(form):
            if key.casefold() in _OTP_KEYS:
                form[key] = otp
        self.auth_stage = "otp_submitted"
        self._trace("otp_submitted")
        html, otp_response_url = await self._post_form(
            http,
            pending["url"],
            form,
            pending["base"],
            pending["cookies"],
            referer=pending.get("referer"),
        )
        self.auth_challenge = detect_auth_challenge(html)
        state = detect_auth_state(html)
        self._trace(
            "post_otp_state",
            state=state or "authenticated",
            challenge=self.auth_challenge,
        )
        if state == "captcha":
            self.auth_stage = "captcha_required"
            raise ProviderUnavailable("Amazon CAPTCHA detected; manual sign-in required")
        if state in {"otp_required", "login_required"}:
            self.auth_stage = "otp_rejected"
            raise ProviderAuthError("Amazon OTP was not accepted")
        if not _is_success_page(html):
            self.auth_stage = "unknown_page"
            self._record_unknown_page(html, otp_response_url, "OTP")
            raise ProviderAuthError("Amazon returned an unrecognized page after OTP")
        cookies = self._cookies(http, pending["base"])
        if not cookies:
            raise ProviderAuthError("Amazon sign-in returned no session")
        self._pending_otp = None
        self._trace("session_cookie_received", cookie_count=len(cookies))
        self.session = AmazonSession.from_jar(http.cookie_jar, pending["base"])
        self.auth_stage = "session_created"
        self._trace("session_created")
        return self.session

    def pending_otp_data(self) -> dict | None:
        """Return the pending challenge state for the next config-flow step."""
        if not self._pending_otp:
            return None
        return {
            "base": self._pending_otp["base"],
            "url": self._pending_otp["url"],
            "form": dict(self._pending_otp["form"]),
            "cookies": dict(self._pending_otp["cookies"]),
            "referer": self._pending_otp.get("referer"),
        }

    def restore_pending_otp(self, pending: dict | None) -> None:
        """Restore an in-memory challenge after the config-flow form returns."""
        self._pending_otp = pending

    async def async_ensure_session(
        self,
        http: ClientSession,
        store: str,
        otp: str | None = None,
    ) -> AmazonSession:
        if self.session.cookies:
            self.auth_stage = "session_reused"
            self._trace("session_reused")
            return self.session
        if not self.username or not self.password:
            self.auth_stage = "credentials_missing"
            self._trace("credentials_missing")
            raise ProviderAuthError("Amazon authentication required")

        self.auth_stage = "login_started"
        self._trace("login_started", store=store)

        base = _amazon_base_url(store)
        return_to = f"{base}/gp/css/order-history?ie=UTF8&ref_=nav_orders_first"
        sign_in = (
            f"{base}/ap/signin?"
            + urlencode(
                {
                    "_encoding": "UTF8",
                    "accountStatusPolicy": "P1",
                    "openid.assoc_handle": "deflex",
                    "openid.claimed_id": (
                        "http://specs.openid.net/auth/2.0/"
                        "identifier_select"
                    ),
                    "openid.identity": (
                        "http://specs.openid.net/auth/2.0/"
                        "identifier_select"
                    ),
                    "openid.mode": "checkid_setup",
                    "openid.ns": "http://specs.openid.net/auth/2.0",
                    "openid.ns.pape": (
                        "http://specs.openid.net/extensions/pape/1.0"
                    ),
                    "openid.pape.max_auth_age": "0",
                    "openid.return_to": return_to,
                    "pageId": "webcs-yourorder",
                    "showRmrMe": "1",
                }
            )
        )

        try:
            self._trace(
                "sign_in_request",
                method="GET",
                path=urlsplit(sign_in).path,
                query_keys=_safe_query_keys(sign_in),
            )
            async with http.get(
                sign_in,
                headers=self._headers(base),
            ) as response:
                response.raise_for_status()
                html = await response.text()
                self._trace_http("sign_in_response", response, html)
                self.auth_stage = "sign_in_page_received"
                self._trace("sign_in_page_received")
                page_url = str(response.url) or sign_in
                action, form = self._form(html, sign_in)
                self._trace_form("sign_in_form_parsed", action, form)

            # Amazon sometimes asks the mobile app/browser to acknowledge an
            # untrusted-app warning before showing the actual sign-in form.
            if "untrusted-app-sign-in-continue-button-announce" in html:
                self.auth_stage = "security_checkpoint"
                self._trace("security_checkpoint")
                form.pop("sessionChallengeAck", None)
                form.pop("ue_back", None)
                form.pop("undefined", None)
                html, response_url = await self._post_form(
                    http, action, form, base, referer=page_url
                )
                page_url = response_url
                action, form = self._form(html, response_url)
                self._trace_form("checkpoint_form_parsed", action, form)

            # New Amazon accounts may use a separate unified email claim page.
            if (
                form.get("appAction") == "SIGNIN_CLAIM_COLLECT"
                or "FullPageUnifiedClaimCollect" in html
            ):
                for key in (
                    "webAuthnGetArbForAutofill",
                    "webAuthnGetParametersForAutofill",
                    "webAuthnChallengeIdForAutofill",
                    "ue_back",
                    "undefined",
                ):
                    form.pop(key, None)
                form["email"] = self.username
                self.auth_stage = "email_submitted"
                self._trace("email_submitted")
                html, response_url = await self._post_form(
                    http, action, form, base, referer=page_url
                )
                page_url = response_url
                action, form = self._form(html, response_url)
                self._trace_form("email_form_parsed", action, form)

            # Support both Amazon's email-only two-step page and the older
            # email/password page. Preserve every hidden field in either case.
            if self._is_two_step(html):
                form["email"] = self.username
                html, response_url = await self._post_form(
                    http, action, form, base, referer=page_url
                )
                page_url = response_url
                action, form = self._form(html, response_url)
                self._trace_form("password_form_parsed", action, form)

            form.pop("=", None)
            form.pop("undefined", None)
            # Some current Amazon regional forms require the email again on
            # the password POST, even when it was submitted on a prior step.
            form["email"] = self.username
            form["rememberMe"] = "true"
            form["password"] = self.password
            self.auth_stage = "credentials_submitted"
            self._trace("credentials_submitted")
            html, response_url = await self._post_form(
                http, action, form, base, referer=page_url
            )

            self.auth_challenge = detect_auth_challenge(html)
            state = detect_auth_state(html, response_url)

            # Device selection before the OTP (authenticator vs. SMS). Handled
            # at most once; afterwards the normal OTP path continues.
            if state == "otp_device_select":
                self.auth_stage = "otp_device_select"
                prepared = self._prepare_device_select(html, response_url)
                if prepared is None:
                    self._record_unknown_page(html, response_url, "device selection")
                    raise ProviderAuthError(
                        "Amazon device selection page has no selectable option"
                    )
                device_form, device_url, kind = prepared
                self._trace("otp_device_selected", kind=kind)
                LOGGER.debug("Amazon OTP device selected: %s", kind)
                html, response_url = await self._post_form(
                    http, device_url, device_form, base, referer=response_url
                )
                self.auth_challenge = detect_auth_challenge(html)
                state = detect_auth_state(html, response_url)
                if state == "otp_device_select":
                    self._record_unknown_page(html, response_url, "device selection")
                    raise ProviderAuthError(
                        "Amazon device selection was not accepted"
                    )

            self._trace(
                "post_credentials_state",
                state=state or "authenticated",
                challenge=self.auth_challenge,
            )
            if state == "captcha":
                self.auth_stage = "captcha_required"
                raise ProviderUnavailable(
                    "Amazon CAPTCHA detected; manual sign-in required"
                )

            if state == "otp_required":
                self.auth_stage = "otp_requested"
                self._trace("otp_requested", challenge=self.auth_challenge, has_totp=bool(self.totp_secret))
                verify_form, verify_url, form_meta = self._prepare_otp_form_ex(
                    html, response_url
                )
                # Masked diagnostics: structure only, no values, no OTP.
                LOGGER.debug(
                    "Amazon OTP form: id=%r name=%r action_path=%s "
                    "post_path=%s referer_path=%s fields=%s",
                    form_meta["id"],
                    form_meta["name"],
                    form_meta["action_path"],
                    urlsplit(verify_url).path,
                    urlsplit(response_url).path,
                    sorted(verify_form)[:60],
                )
                self._pending_otp = {
                    "base": base,
                    "url": verify_url,
                    "referer": response_url,
                    "form": dict(verify_form),
                    "cookies": self._cookies(http, base),
                }
                self._trace_form("otp_form_saved", verify_url, verify_form)
                self._trace(
                    "otp_context_saved",
                    cookie_count=len(self._pending_otp["cookies"]),
                )
                if not otp and self.totp_secret:
                    try:
                        otp = generate_totp(self.totp_secret)
                    except ValueError as err:
                        raise ProviderAuthError(
                            "Amazon authenticator secret is invalid"
                        ) from err
                if not otp:
                    raise ProviderAuthError(
                        "Amazon OTP or 2SV code required; re-authentication needed"
                    )
                return await self.async_submit_pending_otp(http, otp)

            if state == "login_required":
                self.auth_stage = "login_rejected"
                raise ProviderAuthError("Amazon sign-in was not accepted")

            if not _is_success_page(html):
                self.auth_stage = "unknown_page"
                self._record_unknown_page(html, response_url, "login")
                raise ProviderAuthError(
                    "Amazon returned an unrecognized page after sign-in"
                )
            cookies = self._cookies(http, base)
            if not cookies:
                raise ProviderAuthError("Amazon sign-in returned no session")

            self._trace("session_cookie_received", cookie_count=len(cookies))
            self.session = AmazonSession.from_jar(http.cookie_jar, base)
            self.auth_stage = "session_created"
            self._trace("session_created")
            return self.session
        except (ProviderAuthError, ProviderUnavailable):
            raise
        except ClientResponseError as err:
            self._trace("http_error", exception=type(err).__name__, status=err.status)
            self.auth_stage = "provider_unavailable"
            status = f" HTTP {err.status}" if err.status else ""
            raise ProviderUnavailable(
                f"Amazon sign-in is currently unavailable{status}"
            ) from err
        except (ClientError, TimeoutError) as err:
            self._trace("network_error", exception=type(err).__name__)
            self.auth_stage = "provider_unavailable"
            raise ProviderUnavailable("Amazon sign-in is currently unavailable") from err
