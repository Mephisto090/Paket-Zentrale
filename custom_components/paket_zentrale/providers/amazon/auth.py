"""Amazon web-session authentication with bounded form handling."""

from __future__ import annotations

import json
from dataclasses import dataclass
from html.parser import HTMLParser
from urllib.parse import urljoin

from aiohttp import ClientResponseError, ClientSession

from ..base import ProviderAuthError, ProviderUnavailable
from .parser import detect_auth_state


class _FormParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.action: str | None = None
        self.hidden: dict[str, str] = {}

    def handle_starttag(self, tag: str, attrs) -> None:
        values = dict(attrs)
        if tag == "form" and values.get("action"):
            self.action = values["action"]
        if tag == "input" and values.get("name") and values.get("type", "text") == "hidden":
            self.hidden[values["name"]] = values.get("value", "")


@dataclass(slots=True)
class AmazonSession:
    cookies: dict[str, str]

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
        if isinstance(cookies, list):
            cookies = {item.get("name"): item.get("value") for item in cookies if isinstance(item, dict)}
        if not isinstance(cookies, dict):
            raise ProviderAuthError("Amazon cookies have an invalid format")
        return cls({str(k): str(v) for k, v in cookies.items() if k and v is not None})

    def header(self) -> str:
        return "; ".join(f"{key}={value}" for key, value in self.cookies.items())

    def as_dict(self) -> dict[str, dict[str, str]]:
        return {"cookies": dict(self.cookies)}


class AmazonAuth:
    def __init__(self, session: AmazonSession, username: str | None, password: str | None) -> None:
        self.session = session
        self.username = username
        self.password = password

    async def async_ensure_session(self, http: ClientSession, store: str, otp: str | None = None) -> AmazonSession:
        if self.session.cookies:
            return self.session
        if not self.username or not self.password:
            raise ProviderAuthError("Amazon authentication required")
        base = f"https://{store}"
        sign_in = f"{base}/ap/signin"
        headers = {
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "de-DE,de;q=0.9",
            "Cache-Control": "no-cache",
            "Pragma": "no-cache",
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/131.0.0.0 Safari/537.36"
            ),
        }
        try:
            async with http.get(sign_in, headers=headers) as response:
                response.raise_for_status()
                html = await response.text()
                parser = _FormParser()
                parser.feed(html)
                action = urljoin(sign_in, parser.action or "/ap/signin")
                form = dict(parser.hidden)
            form.update({"email": self.username})
            post_headers = {**headers, "Referer": sign_in, "Origin": base}
            async with http.post(action, data=form, headers=post_headers) as response:
                response.raise_for_status()
                html = await response.text()
                parser = _FormParser()
                parser.feed(html)
                action = urljoin(sign_in, parser.action or "/ap/signin")
                form = dict(parser.hidden)
            form.update({"password": self.password, "rememberMe": "true"})
            async with http.post(action, data=form, headers=post_headers) as response:
                response.raise_for_status()
                html = await response.text()
                state = detect_auth_state(html)
                if state == "captcha":
                    raise ProviderUnavailable("Amazon CAPTCHA detected; manual sign-in required")
                if state == "otp_required":
                    if not otp:
                        raise ProviderAuthError("Amazon OTP or 2SV code required")
                    parser = _FormParser()
                    parser.feed(html)
                    verify_url = urljoin(sign_in, parser.action or "/ap/cvf/verify")
                    verify_form = dict(parser.hidden)
                    verify_form.update({"code": otp, "otpCode": otp})
                    async with http.post(
                        verify_url,
                        data=verify_form,
                        headers={**post_headers, "Referer": action},
                    ) as verification:
                        verification.raise_for_status()
                        html = await verification.text()
                        if detect_auth_state(html) in {"captcha", "otp_required", "login_required"}:
                            raise ProviderAuthError("Amazon OTP was not accepted")
                if detect_auth_state(html) == "login_required":
                    raise ProviderAuthError("Amazon sign-in was not accepted")
            cookies = {}
            for cookie in http.cookie_jar.filter_cookies(base):
                cookies[cookie] = http.cookie_jar.filter_cookies(base)[cookie].value
            if not cookies:
                raise ProviderAuthError("Amazon sign-in returned no session")
            self.session = AmazonSession(cookies)
            return self.session
        except (ProviderAuthError, ProviderUnavailable):
            raise
        except ClientResponseError as err:
            status = f" HTTP {err.status}" if err.status else ""
            raise ProviderUnavailable(
                f"Amazon sign-in is currently unavailable{status}"
            ) from err
