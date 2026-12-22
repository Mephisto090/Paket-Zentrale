"""Deterministische HTTP-Attrappe für Explorationstests (keine echten Netzwerkzugriffe)."""

from __future__ import annotations

from dataclasses import dataclass, field
from http.cookies import SimpleCookie
from typing import Any, Callable

from aiohttp import ClientResponseError, CookieJar, RequestInfo
from yarl import URL


@dataclass
class FakeResponse:
    status: int = 200
    body: str = ""
    json_data: Any = None
    set_cookies: dict[str, str] = field(default_factory=dict)
    url: str = ""
    #: Weiterleitungskette wie ``aiohttp.ClientResponse.history`` (Objekte mit ``.url``).
    history: list = field(default_factory=list)

    async def text(self) -> str:
        return self.body

    async def json(self, content_type: Any = None) -> Any:
        return self.json_data

    def raise_for_status(self) -> None:
        if self.status >= 400:
            info = RequestInfo(URL(self.url or "https://example.invalid"), "GET", {}, URL(self.url or "https://example.invalid"))
            raise ClientResponseError(info, (), status=self.status, message="error")


class _Ctx:
    def __init__(self, http: "FakeHttp", method: str, url: str, kwargs: dict) -> None:
        self.http, self.method, self.url, self.kwargs = http, method, url, kwargs

    async def __aenter__(self) -> FakeResponse:
        self.http.requests.append((self.method, self.url, self.kwargs))
        result = self.http.handler(self.method, self.url, self.kwargs)
        if isinstance(result, BaseException):
            raise result
        result.url = result.url or self.url
        if result.set_cookies:
            jar = SimpleCookie()
            for name, value in result.set_cookies.items():
                jar[name] = value
                jar[name]["path"] = "/"
            self.http.cookie_jar.update_cookies(jar, URL(self.url))
        return result

    async def __aexit__(self, *exc: object) -> None:
        return None


class FakeHttp:
    """Minimale ClientSession-Attrappe mit echtem CookieJar und Request-Protokoll."""

    def __init__(self, handler: Callable[[str, str, dict], FakeResponse | BaseException]) -> None:
        self.handler = handler
        self.cookie_jar = CookieJar()
        self.requests: list[tuple[str, str, dict]] = []

    def get(self, url: str, **kwargs: Any) -> _Ctx:
        return _Ctx(self, "GET", url, kwargs)

    def post(self, url: str, **kwargs: Any) -> _Ctx:
        return _Ctx(self, "POST", url, kwargs)

    def posts(self) -> list[tuple[str, dict]]:
        return [(url, kw.get("data") or {}) for method, url, kw in self.requests if method == "POST"]


ORDER_PAGE = (
    '<html><body><div id="js-yo-main-content">'
    '<div data-order-id="302-1234567-1234567" orderID="302-1234567-1234567"></div>'
    "</div></body></html>"
)
