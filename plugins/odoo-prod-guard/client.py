"""Odoo JSON-2 client. Mock mode returns fixture payloads and does not open a socket."""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.parse
import urllib.request
from typing import Callable

_MODEL_RE = re.compile(r"^[a-z][a-z0-9_]*(?:\.[a-z0-9_]+)*$")
_METHOD_RE = re.compile(r"^[a-z_][a-z0-9_]*$")


def validate_model(model: str) -> str:
    text = (model or "").strip()
    if not _MODEL_RE.fullmatch(text):
        raise ValueError(f"invalid odoo model: {model!r}")
    return text


def validate_method(method: str) -> str:
    text = (method or "").strip()
    if not _METHOD_RE.fullmatch(text):
        raise ValueError(f"invalid odoo method: {method!r}")
    return text


def quote_segment(value: str) -> str:
    return urllib.parse.quote(value, safe="")

MOCK = "mock"
Transport = Callable[[str, str, dict, dict | None], dict]


def read_secret(name: str) -> str:
    try:
        from agent.secret_scope import get_secret
    except Exception:
        return ""
    return (get_secret(name) or "").strip()


def use_mock(url: str, db: str, user: str, api_key: str) -> bool:
    values = [url, db, user, api_key]
    if any(not value or value == MOCK for value in values):
        return True
    return False


class OdooClient:
    def __init__(
        self,
        url: str,
        db: str,
        user: str,
        api_key: str,
        transport: Transport | None = None,
    ) -> None:
        self.url = url.rstrip("/")
        self.db = db
        self.user = user
        self.api_key = api_key
        self.mock = use_mock(url, db, user, api_key)
        self._transport = transport or _urllib_transport

    def version(self) -> dict:
        if self.mock:
            return {"server_version": "19.0-mock", "mock": True}
        return self._request("GET", "/web/version", None)

    def search_read(self, model: str, domain: list, fields: list[str], limit: int) -> dict:
        if self.mock:
            return {
                "mock": True,
                "records": [
                    {"id": 1, "model": model, "name": "GL-14 fixture", "domain": domain, "fields": fields}
                ][:limit or 1],
            }
        model = validate_model(model)
        body = {"domain": domain, "fields": fields, "limit": limit}
        path = f"/json/2/{quote_segment(model)}/{quote_segment('search_read')}"
        return self._request("POST", path, body)

    def call(self, model: str, method: str, args: list, kwargs: dict) -> dict:
        if self.mock:
            return {"mock": True, "model": model, "method": method, "ok": True}
        model = validate_model(model)
        method = validate_method(method)
        body = dict(kwargs)
        if args:
            body["args"] = args
        path = f"/json/2/{quote_segment(model)}/{quote_segment(method)}"
        return self._request("POST", path, body)

    def _request(self, method: str, path: str, body: dict | None) -> dict:
        if not self.url.startswith("https://"):
            raise RuntimeError("ODOO_URL must be https")
        headers = {
            "Authorization": f"bearer {self.api_key}",
            "X-Odoo-Database": self.db,
            "Accept": "application/json",
            "Content-Type": "application/json",
        }
        return self._transport(method, self.url + path, headers, body)



class _HostPinnedRedirect(urllib.request.HTTPRedirectHandler):
    """Refuse a redirect whose host is not the one we sent the credential to."""

    def __init__(self, host: str):
        super().__init__()
        self._host = host.lower()

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        target = (urllib.parse.urlparse(newurl).hostname or "").lower()
        if target != self._host:
            raise RuntimeError(f"refusing redirect from {self._host} to {target or 'unknown host'}")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _open_pinned(req: urllib.request.Request, timeout: int):
    host = urllib.parse.urlparse(req.full_url).hostname or ""
    opener = urllib.request.build_opener(_HostPinnedRedirect(host))
    return opener.open(req, timeout=timeout)

def _urllib_transport(method: str, url: str, headers: dict, body: dict | None) -> dict:
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with _open_pinned(req, timeout=20) as resp:
            raw = resp.read().decode()
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode(errors="replace")[:300]
        raise RuntimeError(f"odoo_http_{exc.code}: {detail}") from exc
    if not raw:
        return {}
    parsed = json.loads(raw)
    if isinstance(parsed, list):
        return {"records": parsed}
    if not isinstance(parsed, dict):
        raise RuntimeError("odoo_response_not_object")
    return parsed
