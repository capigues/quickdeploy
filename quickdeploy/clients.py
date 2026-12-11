"""Low-level HTTP JSON client and Railway GraphQL v2 / Cloudflare DNS v4 wrappers (stdlib only)."""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Optional

from . import __version__

DEFAULT_USER_AGENT = f"quickdeploy/{__version__}"


class APIError(RuntimeError):
    """Raised when a remote API returns an error or network failure."""

    def __init__(self, message: str, status_code: Optional[int] = None, body: str = ""):
        super().__init__(message)
        self.status_code = status_code
        self.body = body


def redact_payload(payload: Any) -> Any:
    """Recursively redact secret-bearing keys when printing dry-run output."""
    secret_keys = {"variables", "env", "password", "token", "secret", "api_key"}
    if isinstance(payload, dict):
        return {
            k: ("<redacted>" if k.lower() in secret_keys else redact_payload(v))
            for k, v in payload.items()
        }
    if isinstance(payload, list):
        return [redact_payload(v) for v in payload]
    return payload


def http_json(
    method: str,
    url: str,
    headers: dict[str, str],
    payload: Optional[dict[str, Any]] = None,
    dry_run: bool = False,
    timeout: int = 30,
) -> Any:
    """Perform an HTTP request and parse JSON response. Skips mutating calls on dry_run."""
    if dry_run and method.upper() != "GET":
        print(f"[DRY-RUN] {method.upper()} {url}")
        if payload is not None:
            print(f"          body: {json.dumps(redact_payload(payload), indent=2)}")
        return {}

    req_headers = {"User-Agent": DEFAULT_USER_AGENT, **headers}
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(url, data=data, headers=req_headers, method=method.upper())
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8").strip()
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise APIError(
            f"HTTP {exc.code} on {method.upper()} {url}: {body}",
            status_code=exc.code,
            body=body,
        ) from exc
    except urllib.error.URLError as exc:
        raise APIError(f"Network error on {method.upper()} {url}: {exc.reason}") from exc


class RailwayClient:
    """Client for Railway GraphQL v2 API (https://backboard.railway.com/graphql/v2)."""

    def __init__(
        self,
        api_token: str,
        endpoint: str = "https://backboard.railway.com/graphql/v2",
        dry_run: bool = False,
    ):
        self.endpoint = endpoint
        self.dry_run = dry_run
        self.headers = {
            "Authorization": f"Bearer {api_token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": DEFAULT_USER_AGENT,
        }

    def gql(
        self,
        query: str,
        variables: Optional[dict[str, Any]] = None,
        mutating: bool = False,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {"query": " ".join(query.split())}
        if variables:
            payload["variables"] = variables

        if self.dry_run and mutating:
            op_name = query.strip().split("{", 1)[0].strip()
            print(f"[DRY-RUN] Railway GraphQL {op_name}")
            if variables:
                print(f"          variables: {json.dumps(redact_payload(variables), indent=2)}")
            return {}

        resp = http_json("POST", self.endpoint, self.headers, payload=payload, dry_run=False)
        if resp.get("errors"):
            msgs = "; ".join(e.get("message", str(e)) for e in resp["errors"])
            raise APIError(f"Railway GraphQL error: {msgs}", body=json.dumps(resp["errors"]))
        return resp.get("data", {})


class CloudflareClient:
    """Client for Cloudflare v4 DNS API (CNAME records pointing to Railway custom domains)."""

    def __init__(
        self,
        api_token: str,
        zone_id: str,
        base_url: str = "https://api.cloudflare.com/client/v4",
        dry_run: bool = False,
    ):
        self.zone_id = zone_id
        self.base_url = base_url.rstrip("/")
        self.dry_run = dry_run
        self.headers = {
            "Authorization": f"Bearer {api_token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": DEFAULT_USER_AGENT,
        }

    def _records_url(self, record_id: Optional[str] = None) -> str:
        base = f"{self.base_url}/zones/{self.zone_id}/dns_records"
        return f"{base}/{record_id}" if record_id else base

    def get_zone(self) -> dict[str, Any]:
        url = f"{self.base_url}/zones/{self.zone_id}"
        resp = http_json("GET", url, self.headers, dry_run=False)
        return dict(resp.get("result") or {})

    def find_records(self, record_type: str, host: str) -> list[dict[str, Any]]:
        if self.dry_run:
            return []
        query = (
            f"{self._records_url()}?type={urllib.parse.quote(record_type)}"
            f"&name={urllib.parse.quote(host)}"
        )
        resp = http_json("GET", query, self.headers, dry_run=False)
        return list(resp.get("result", []))

    def find_cname_records(self, host: str) -> list[dict[str, Any]]:
        return self.find_records("CNAME", host)

    def upsert_cname_record(self, host: str, target: str, proxied: bool = False) -> str:
        records = self.find_records("CNAME", host)
        body = {
            "type": "CNAME",
            "name": host,
            "content": target,
            "ttl": 1,  # Auto
            "proxied": proxied,
        }
        if records:
            rec = records[0]
            if rec.get("content") == target and bool(rec.get("proxied")) == bool(proxied):
                return "unchanged"
            http_json("PUT", self._records_url(rec["id"]), self.headers, payload=body, dry_run=self.dry_run)
            return "updated"
        http_json("POST", self._records_url(), self.headers, payload=body, dry_run=self.dry_run)
        return "created"

    def upsert_txt_record(self, host: str, value: str) -> str:
        records = self.find_records("TXT", host)
        body = {
            "type": "TXT",
            "name": host,
            "content": value,
            "ttl": 1,  # Auto
        }
        if records:
            rec = records[0]
            if (rec.get("content") or "").strip('"') == value.strip('"'):
                return "unchanged"
            http_json("PUT", self._records_url(rec["id"]), self.headers, payload=body, dry_run=self.dry_run)
            return "updated"
        http_json("POST", self._records_url(), self.headers, payload=body, dry_run=self.dry_run)
        return "created"

    def delete_records(self, record_type: str, host: str) -> str:
        records = self.find_records(record_type, host)
        if not records:
            if self.dry_run:
                http_json("DELETE", self._records_url(f"<lookup:{record_type}:{host}>"), self.headers, dry_run=True)
                return "dry-run"
            return "not-found"
        for rec in records:
            http_json("DELETE", self._records_url(rec["id"]), self.headers, dry_run=self.dry_run)
        return "deleted"

    def delete_cname_record(self, host: str) -> str:
        return self.delete_records("CNAME", host)

    def delete_txt_record(self, host: str) -> str:
        return self.delete_records("TXT", host)
