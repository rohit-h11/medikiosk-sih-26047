#!/usr/bin/env python3
"""Check MediKiosk local and external dependencies with retries and timings.

The checker intentionally uses lightweight requests where possible. It never
prints API keys or response bodies, and exits non-zero when a configured check
fails. Providers without credentials are reported as ``SKIPPED``.
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


ROOT = Path(__file__).resolve().parents[1]
ENV_FILE = ROOT / "backend" / ".env"
DEFAULT_TIMEOUT = 15.0
DEFAULT_RETRIES = 4


@dataclass
class CheckResult:
    name: str
    category: str
    status: str
    attempts: int = 0
    retries: int = 0
    response_time_ms: float | None = None
    status_code: int | None = None
    endpoint: str | None = None
    responded: bool = False
    error: str | None = None
    details: dict[str, Any] = field(default_factory=dict)


def load_dotenv(path: Path) -> None:
    """Load simple KEY=VALUE entries without adding a dependency."""
    if not path.exists():
        return
    for raw_line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key, value = key.strip(), value.strip()
        if value and value[0:1] in {"'", '"'} and value[-1:] == value[0]:
            value = value[1:-1]
        os.environ.setdefault(key, value)


def safe_error(exc: BaseException) -> str:
    if isinstance(exc, HTTPError):
        return f"HTTP {exc.code}"
    if isinstance(exc, (URLError, TimeoutError, TimeoutError)):
        return str(getattr(exc, "reason", exc))[:160]
    return str(exc)[:160] or exc.__class__.__name__


def display_endpoint(url: str) -> str:
    """Hide query strings because providers commonly put credentials in them."""
    return url.split("?", 1)[0]


def http_request(
    *,
    name: str,
    category: str,
    url: str,
    timeout: float,
    retries: int,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    body: bytes | None = None,
    expected_status: set[int] | None = None,
) -> CheckResult:
    expected_status = expected_status or set(range(200, 300))
    result = CheckResult(name=name, category=category, status="failed", endpoint=display_endpoint(url))
    last_error: str | None = None

    for attempt in range(1, retries + 1):
        started = time.perf_counter()
        result.attempts = attempt
        try:
            request = Request(url, data=body, headers=headers or {}, method=method)
            with urlopen(request, timeout=timeout) as response:  # nosec B310 - configured URLs
                result.status_code = response.status
                result.responded = True
                response.read(64)
            result.response_time_ms = round((time.perf_counter() - started) * 1000, 2)
            if result.status_code in expected_status:
                result.status = "ok"
                return result
            last_error = f"HTTP {result.status_code}"
        except HTTPError as exc:
            result.status_code = exc.code
            result.responded = True
            last_error = f"HTTP {exc.code}"
        except Exception as exc:  # network, DNS, TLS, timeout, etc.
            last_error = safe_error(exc)
        result.response_time_ms = round((time.perf_counter() - started) * 1000, 2)
        if result.status_code == 402 and name == "Sarvam AI":
            last_error = "HTTP 402: Sarvam credits exhausted. Add credits in Settings > Billing."
        if result.status_code is not None and 400 <= result.status_code < 500 and result.status_code not in {408, 429}:
            break
        if attempt < retries:
            time.sleep(min(0.25 * attempt, 1.0))

    result.retries = max(0, result.attempts - 1)
    result.error = last_error
    return result


def skipped(name: str, category: str, reason: str) -> CheckResult:
    return CheckResult(name=name, category=category, status="skipped", error=reason)


def check_sqlite(path: Path, retries: int) -> CheckResult:
    result = CheckResult(name="SQLite kiosk database", category="database", status="failed", endpoint=str(path))
    for attempt in range(1, retries + 1):
        started = time.perf_counter()
        result.attempts = attempt
        try:
            with sqlite3.connect(path, timeout=10) as connection:
                connection.execute("SELECT 1").fetchone()
            result.status = "ok"
            result.response_time_ms = round((time.perf_counter() - started) * 1000, 2)
            result.retries = attempt - 1
            return result
        except Exception as exc:
            result.error = safe_error(exc)
            result.response_time_ms = round((time.perf_counter() - started) * 1000, 2)
            if attempt < retries:
                time.sleep(min(0.25 * attempt, 1.0))
    result.retries = max(0, result.attempts - 1)
    return result


def configured(*keys: str) -> bool:
    return all(os.getenv(key, "").strip() and not os.getenv(key, "").lower().startswith("your-") for key in keys)


def build_checks(args: argparse.Namespace) -> list[Callable[[], CheckResult]]:
    checks: list[Callable[[], CheckResult]] = []
    timeout, retries = args.timeout, args.retries

    if not args.no_local:
        db_path = Path(os.getenv("KIOSK_DB_PATH", str(ROOT / "backend" / "data" / "medikiosk.db")))
        checks.append(lambda p=db_path: check_sqlite(p, retries))

    if not args.no_local and not args.no_app:
        checks.append(lambda: http_request(name="Backend health", category="local", url=os.getenv("BACKEND_HEALTH_URL", "http://127.0.0.1:8000/health"), timeout=timeout, retries=retries))
        checks.append(lambda: http_request(name="Frontend", category="local", url=os.getenv("FRONTEND_URL", "http://127.0.0.1:3000"), timeout=timeout, retries=retries))

    supabase_url = os.getenv("SUPABASE_URL", "").rstrip("/")
    supabase_key = os.getenv("SUPABASE_SERVICE_ROLE_KEY") or os.getenv("SUPABASE_ANON_KEY")
    if supabase_url and configured("SUPABASE_URL") and supabase_key and not supabase_key.lower().startswith("your-"):
        checks.append(lambda: http_request(name="Supabase REST API", category="database", url=f"{supabase_url}/rest/v1/", timeout=timeout, retries=retries, headers={"apikey": supabase_key, "Authorization": f"Bearer {supabase_key}", "Accept": "application/openapi+json"}))
    else:
        checks.append(lambda: skipped("Supabase REST API", "database", "SUPABASE_URL and a Supabase key are not configured"))

    router_url = os.getenv("FREELLMAPI_BASE_URL", "http://127.0.0.1:31415").rstrip("/")
    if configured("FREELLMAPI_API_KEY"):
        for name, route in (
            ("FreeLLMAPI Interview", os.getenv("FREELLMAPI_INTERVIEW_MODEL", "auto:interview-json")),
            ("FreeLLMAPI OCR", os.getenv("FREELLMAPI_OCR_MODEL", "auto:vision")),
        ):
            checks.append(lambda name=name, route=route: http_request(
                name=name, category="ai", url=f"{router_url}/v1/models?available=true",
                timeout=timeout, retries=retries,
                headers={"Authorization": f"Bearer {os.getenv('FREELLMAPI_API_KEY', '')}"},
            ))
    else:
        checks.append(lambda: skipped(
            "FreeLLMAPI", "ai", "FREELLMAPI_API_KEY is not configured"
        ))

    sarvam_key = os.getenv("SARVAM_API_KEY")
    if sarvam_key and not sarvam_key.lower().startswith("your-"):
        payload = json.dumps({"input": "नमस्ते", "source_language_code": "hi-IN", "target_language_code": "en-IN", "speaker_gender": "Male", "mode": "formal", "model": "mayura:v1"}).encode()
        checks.append(lambda: http_request(name="Sarvam AI", category="ai", url="https://api.sarvam.ai/translate", timeout=timeout, retries=retries, method="POST", headers={"api-subscription-key": sarvam_key, "Content-Type": "application/json", "Accept": "application/json"}, body=payload))
    else:
        checks.append(lambda: skipped("Sarvam AI", "ai", "SARVAM_API_KEY is not configured"))

    return checks


def print_results(results: list[CheckResult]) -> None:
    print(f"{'SERVICE':<24} {'STATUS':<10} {'ATTEMPTS':>8} {'RETRIES':>8} {'TIME (ms)':>10} DETAILS")
    print("-" * 100)
    for item in results:
        timing = "-" if item.response_time_ms is None else f"{item.response_time_ms:.2f}"
        details = item.error or (f"HTTP {item.status_code}" if item.status_code else "responded")
        print(f"{item.name:<24} {item.status.upper():<10} {item.attempts:>8} {item.retries:>8} {timing:>10} {details}")
    ok = sum(item.status == "ok" for item in results)
    failed = sum(item.status == "failed" for item in results)
    skipped_count = sum(item.status == "skipped" for item in results)
    print(f"\nSummary: {ok} OK, {failed} FAILED, {skipped_count} SKIPPED")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--retries", type=int, default=DEFAULT_RETRIES, help="Total attempts per check (1-4, default: 4)")
    parser.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT, help="Seconds per request attempt (default: 15)")
    parser.add_argument("--json", action="store_true", help="Print machine-readable JSON instead of a table")
    parser.add_argument("--no-local", action="store_true", help="Skip SQLite and local app checks")
    parser.add_argument("--no-app", action="store_true", help="Skip local backend/frontend HTTP checks")
    args = parser.parse_args()
    if not 1 <= args.retries <= 4:
        parser.error("--retries must be between 1 and 4")
    if args.timeout <= 0:
        parser.error("--timeout must be greater than zero")

    load_dotenv(ENV_FILE)
    results = [check() for check in build_checks(args)]
    if args.json:
        print(json.dumps([asdict(item) for item in results], indent=2))
    else:
        print_results(results)
    return 1 if any(item.status == "failed" for item in results) else 0


if __name__ == "__main__":
    sys.exit(main())
