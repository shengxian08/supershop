"""Bounded customer acceptance evaluation over the actual synthetic Demo HTTP API.

No provider API keys are accepted. Demo credentials come from named environment
variables or a hidden interactive prompt. Human semantic review remains pending.
"""

from __future__ import annotations

import argparse
import getpass
import json
import os
import re
import time
from contextlib import ExitStack
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from hashlib import sha256
from pathlib import Path
from typing import Any, cast
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
from customer_source_snapshot import build_manifest, ensure_external_output, verify_snapshot

type Object = dict[str, Any]


class BudgetStop(RuntimeError):
    pass


class ApiError(RuntimeError):
    def __init__(self, status: int, code: str = "HTTP_ERROR") -> None:
        self.status, self.code = status, code
        super().__init__(f"Demo API returned {status}: {code}")


def sanitize(value: Any, secrets: list[str] | None = None) -> Any:
    hidden = {
        "password",
        "csrf_token",
        "cookie",
        "cookies",
        "set-cookie",
        "authorization",
        "api_key",
        "access_token",
        "refresh_token",
        "client_secret",
        "session_handle",
    }
    if isinstance(value, dict):
        return {
            key: "[redacted]"
            if str(key).lower() in hidden
            or str(key).lower().endswith(("_api_key", "_secret", "_password"))
            else sanitize(item, secrets)
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [sanitize(item, secrets) for item in value]
    if isinstance(value, str):
        for secret in sorted(set(secrets or []), key=len, reverse=True):
            if secret:
                value = value.replace(secret, "[redacted]")
        value = re.sub(r"(?i)Bearer\s+[A-Za-z0-9._~+/=-]+", "Bearer [redacted]", value)
        return re.sub(r"\bsk-[A-Za-z0-9_-]{8,}", "[redacted]", value)
    return value


def parse_usage(raw: Object | None) -> Object:
    unknown: Object = {
        "status": "unknown",
        "total_tokens": None,
        "reported_tokens_lower_bound": None,
        "reported": raw,
    }
    if not isinstance(raw, dict):
        return unknown
    counters = [raw.get("input_tokens"), raw.get("output_tokens")]
    if all(type(counter) is int and counter >= 0 for counter in counters):
        unknown["reported_tokens_lower_bound"] = sum(cast(list[int], counters))
    if raw.get("complete") is not True:
        return unknown
    calls, reported = raw.get("model_calls"), raw.get("reported_calls")
    cache = raw.get("cached_input_tokens")
    if (
        type(calls) is not int
        or calls < 1
        or calls != reported
        or unknown["reported_tokens_lower_bound"] is None
        or (
            cache is not None
            and (type(cache) is not int or cache < 0 or cache > cast(int, counters[0]))
        )
    ):
        return unknown
    return {
        "status": "reported",
        "total_tokens": sum(cast(list[int], counters)),
        "reported_tokens_lower_bound": sum(cast(list[int], counters)),
        "reported": raw,
    }


@dataclass
class Budget:
    max_http_requests: int
    max_agent_requests: int
    max_total_tokens: int
    reserve_tokens_per_run: int
    http_requests: int = 0
    agent_requests: int = 0
    reported_tokens: int = 0
    in_flight_tokens: int = 0
    unknown_usage: bool = False

    def __post_init__(self) -> None:
        if (
            min(
                self.max_http_requests,
                self.max_agent_requests,
                self.max_total_tokens,
                self.reserve_tokens_per_run,
            )
            < 1
        ):
            raise ValueError("Budgets must be positive")

    def http(self, *, cleanup: bool = False) -> None:
        # Keep one request available to cancel an admitted in-flight request.
        limit = self.max_http_requests if cleanup else self.max_http_requests - 1
        if self.http_requests >= limit:
            raise BudgetStop("HTTP request budget exhausted")
        self.http_requests += 1

    def admit_agent(self) -> None:
        if self.unknown_usage:
            raise BudgetStop("Further model dispatch stopped because previous usage is unknown")
        if self.agent_requests >= self.max_agent_requests:
            raise BudgetStop("Agent request budget exhausted")
        if (
            self.reported_tokens + self.in_flight_tokens + self.reserve_tokens_per_run
            > self.max_total_tokens
        ):
            raise BudgetStop("Reserved tokens would exceed token budget")
        self.agent_requests += 1
        self.in_flight_tokens += self.reserve_tokens_per_run

    def finish_agent(
        self,
        raw: Object | None,
        *,
        duplicate: bool = False,
        verified_zero: bool = False,
    ) -> None:
        self.in_flight_tokens = max(0, self.in_flight_tokens - self.reserve_tokens_per_run)
        if duplicate or verified_zero:
            return
        parsed = parse_usage(raw)
        if parsed["status"] == "unknown":
            self.unknown_usage = True
        else:
            self.reported_tokens += parsed["total_tokens"]
            if parsed["total_tokens"] > self.reserve_tokens_per_run:
                self.unknown_usage = True
                raise BudgetStop("Observed tokens exceed declared per-run reservation")


def verified_pricing(pricing: Object, model: str) -> Object:
    if (
        pricing.get("model") != model
        or not pricing.get("verified_at")
        or not str(pricing.get("source", "")).startswith("https://")
        or not re.fullmatch(r"[A-Z]{3}", str(pricing.get("currency", "")))
    ):
        raise ValueError("Pricing requires exact model, verification date, source URL and currency")
    for field in ("input_per_million", "output_per_million", "cached_input_per_million"):
        if field in pricing:
            try:
                rate = Decimal(str(pricing[field]))
                if not rate.is_finite() or rate < 0:
                    raise InvalidOperation
            except InvalidOperation:
                raise ValueError("Invalid verified pricing") from None
    if any(field not in pricing for field in ("input_per_million", "output_per_million")):
        raise ValueError("Verified pricing is missing rates")
    return pricing


def cost_for_usage(
    raw: Object | None, pricing: Object | None, model: str, api_cost: Object | None = None
) -> Object:
    unknown = {"amount": None, "currency": None, "source": "unknown"}
    if isinstance(api_cost, dict) and api_cost.get("source") == "provider_reported":
        try:
            amount = Decimal(str(api_cost["amount"]))
            if (
                amount.is_finite()
                and amount >= 0
                and re.fullmatch(r"[A-Z]{3}", api_cost["currency"])
            ):
                return {
                    "amount": format(amount, "f"),
                    "currency": api_cost["currency"],
                    "source": "provider_reported",
                }
        except (KeyError, InvalidOperation, TypeError):
            return unknown
    if pricing is None or parse_usage(raw)["status"] != "reported":
        return unknown
    verified_pricing(pricing, model)
    assert raw is not None
    cache = raw.get("cached_input_tokens")
    input_rate = Decimal(str(pricing["input_per_million"]))
    cache_rate = Decimal(str(pricing.get("cached_input_per_million", input_rate)))
    if cache is None and cache_rate != input_rate:
        return unknown
    cache = cache or 0
    amount = (
        (raw["input_tokens"] - cache) * input_rate
        + cache * cache_rate
        + raw["output_tokens"] * Decimal(str(pricing["output_per_million"]))
    ) / 1_000_000
    return {
        "amount": format(amount.normalize(), "f"),
        "currency": pricing["currency"],
        "source": "verified_pricing_estimate",
        "pricing_source": pricing["source"],
        "verified_at": pricing["verified_at"],
    }


def real_model_metadata(metadata: Object, model: str | None) -> Object:
    external = metadata.get("external_calls")
    verified_quality_provider = (
        external == "dashscope-api" and metadata.get("quality_profile") is True
        and metadata.get("checkout_payment_mode") == "disabled"
        and metadata.get("model_provider") == "openai"
    )
    if (
        metadata.get("portfolio_demo") is not True
        or metadata.get("data") != "synthetic"
        or (external not in {"deepseek-api", "openai-api"} and not verified_quality_provider)
        or metadata.get("deterministic") is True
    ):
        raise ValueError("A real model in the synthetic Portfolio Demo is required")
    observed_model = metadata.get("model")
    if model and observed_model and model != observed_model:
        raise ValueError("Explicit model identity differs from Demo metadata")
    identity = observed_model or model
    if not isinstance(identity, str) or not identity.strip() or len(identity) > 200:
        raise ValueError("Exact model identity is required in Demo metadata or --model")
    return {
        "model": identity,
        "model_provider": metadata.get("model_provider"),
        "model_identity_source": "demo_metadata" if observed_model else "operator_metadata",
        "external_calls": metadata["external_calls"],
        "data": "synthetic",
        "returned_provider_model_identity": None,
    }


class DemoApi:
    def __init__(
        self,
        client: httpx.Client,
        budget: Budget,
        *,
        poll_interval: float = 0.5,
        run_timeout: float = 120,
        model: str | None = None,
    ) -> None:
        self.client, self.budget = client, budget
        self.poll_interval, self.run_timeout, self.model = poll_interval, run_timeout, model
        self.secrets: list[str] = []
        self.csrf: str | None = None
        self.seen_runs: set[str] = set()
        self.inventory_observer: DemoApi | None = None
        self._tenant_id: str | None = None
        self.last_http_status: int | None = None

    def request(
        self,
        method: str,
        path: str,
        *,
        body: Object | None = None,
        form: Object | None = None,
        cleanup: bool = False,
    ) -> Object:
        self.budget.http(cleanup=cleanup)
        origin = str(self.client.base_url).rstrip("/")
        headers = {"Accept": "application/json", "Origin": origin}
        if method != "GET" and self.csrf:
            headers["X-CSRF-Token"] = self.csrf
        try:
            response = self.client.request(
                method, path, json=body, data=form, headers=headers, follow_redirects=False
            )
        except httpx.HTTPError:
            self.last_http_status = 0
            raise ApiError(0, "TRANSPORT_ERROR") from None
        self.last_http_status = response.status_code
        if len(response.content) > 2 * 1024 * 1024:
            raise ApiError(response.status_code, "RESPONSE_TOO_LARGE")
        if form is not None and response.status_code == 303:
            for cookie in self.client.cookies.jar:
                if cookie.value is not None:
                    self.secrets.append(cookie.value)
            return {"status": "authenticated"}
        try:
            result = response.json()
        except ValueError:
            result = {}
        if not response.is_success:
            code = (
                result.get("error", {}).get("code", "HTTP_ERROR")
                if isinstance(result, dict)
                else "HTTP_ERROR"
            )
            if not isinstance(code, str) or not re.fullmatch(r"[A-Z0-9_]{1,80}", code):
                code = "HTTP_ERROR"
            raise ApiError(response.status_code, code)
        if not isinstance(result, dict):
            raise ApiError(response.status_code, "INVALID_RESPONSE")
        return result

    def login(self, username: str, password: str, *, persona: str = "customer") -> Object:
        if persona not in {"customer", "merchant"}:
            raise ValueError("Unsupported synthetic persona")
        self.secrets.append(password)
        self.request(
            "POST", f"/demo/login/{persona}", form={"username": username, "password": password}
        )
        identity = self.request("GET", "/auth/session")
        if identity.get("authenticated") is not True or not isinstance(
            identity.get("csrf_token"), str
        ):
            raise ApiError(401, "AUTHENTICATION_REQUIRED")
        self.csrf = identity["csrf_token"]
        self._tenant_id = (
            identity.get("tenant_id") if isinstance(identity.get("tenant_id"), str) else None
        )
        self.secrets.append(self.csrf)
        return real_model_metadata(self.request("GET", "/demo/meta"), self.model)

    def authorize_inventory_observer(
        self,
        observer: DemoApi,
        username: str,
        password: str,
        metadata: Object,
    ) -> Object:
        if observer.client is self.client or observer.budget is not self.budget:
            raise ValueError("Observer needs a separate client and shared HTTP budget")
        if observer.client.base_url != self.client.base_url:
            raise ValueError("Observer must use the same synthetic Demo origin")
        observed = observer.login(username, password, persona="merchant")
        if any(
            observed.get(key) != metadata.get(key) for key in ("model", "data", "external_calls")
        ):
            raise ValueError("Observer synthetic metadata differs from customer deployment")
        if not self._tenant_id or observer._tenant_id != self._tenant_id:
            raise ValueError("Observer must be authenticated in the same tenant")
        if observer.request("GET", "/commerce/access").get("role") != "catalog_manager":
            raise ApiError(403, "OBSERVER_ACCESS_DENIED")
        self.inventory_observer = observer
        self.secrets.extend(observer.secrets)
        return {
            "source": "synthetic_merchant_observer",
            "role": "catalog_manager",
            "origin": str(self.client.base_url).rstrip("/"),
            "data": "synthetic",
        }

    def run_turn(
        self,
        message: str,
        session_id: str | None,
        *,
        task_mode: str | None = None,
        replay: Object | None = None,
    ) -> Object:
        body = replay or {
            "message": message,
            "client_request_id": str(uuid4()),
            **({"session_id": session_id} if session_id else {}),
            **({"task_mode": task_mode} if task_mode else {}),
        }
        self.budget.admit_agent()
        started = time.monotonic()
        admitted: Object | None = None
        progress: list[Object] = []
        terminal: Object | None = None
        result: Object | None = None
        error: Object | None = None
        try:
            admitted = self.request("POST", "/agent/requests", body=body)
            progress.append(admitted)
            terminal = admitted
            request_id = body["client_request_id"]
            while terminal.get("status") == "running":
                if time.monotonic() - started > self.run_timeout:
                    raise BudgetStop("Per-run timeout exceeded")
                if self.poll_interval:
                    time.sleep(self.poll_interval)
                terminal = self.request("GET", f"/agent/requests/{request_id}")
                progress.append(terminal)
            try:
                result = self.request("GET", f"/agent/requests/{request_id}/result")
            except ApiError as failed:
                error = {"status": failed.status, "code": failed.code}
            if result and (
                result.get("run_id") != admitted.get("run_id")
                or result.get("session_id") != admitted.get("session_id")
            ):
                raise ApiError(0, "RESULT_ID_MISMATCH")
        except (ApiError, BudgetStop) as failed:
            error = (
                {"status": failed.status, "code": failed.code}
                if isinstance(failed, ApiError)
                else {"code": "BUDGET_STOP", "reason": str(failed)}
            )
            if admitted and terminal and terminal.get("status") == "running":
                try:
                    terminal = self.request(
                        "POST", f"/agent/requests/{body['client_request_id']}/cancel", cleanup=True
                    )
                    progress.append(terminal)
                except (ApiError, BudgetStop):
                    error["cancellation"] = "unobserved"
        raw_usage = terminal.get("usage") if terminal else None
        run_id = admitted.get("run_id") if admitted else None
        duplicate = bool(run_id and run_id in self.seen_runs)
        zero_evidence = zero_call_evidence({"run": terminal, "error": error})
        try:
            self.budget.finish_agent(
                raw_usage, duplicate=duplicate, verified_zero=zero_evidence is not None
            )
        except BudgetStop as failed:
            error = {"code": "BUDGET_STOP", "reason": str(failed)}
        if run_id:
            self.seen_runs.add(run_id)
        return {
            "submitted_body": body,
            "run": terminal,
            "result": result,
            "progress": progress,
            "error": error,
            "usage": None if duplicate else raw_usage,
            "usage_duplicate": duplicate,
            "zero_call_evidence": zero_evidence,
            "latency_seconds": time.monotonic() - started,
        }

    def optional_read(self, path: str) -> Object:
        try:
            return self.request("GET", path)
        except ApiError as error:
            return {"observability_error": {"status": error.status, "code": error.code}}

    def business_state(self) -> Object:
        return {
            "cart": self.optional_read("/commerce/cart"),
            "orders": self.optional_read("/commerce/orders"),
            "aftersales": self.optional_read("/commerce/aftersales"),
        }

    def products(self) -> tuple[Object, bool]:
        page = self.optional_read("/storefront/products?limit=50")
        result = {}
        for item in page.get("items", []):
            product_id = item["product_id"]
            result[product_id] = self.public_product(product_id)
        return result, page.get("has_more") is False and "items" in page

    def public_product(self, product_id: str) -> Object:
        detail = self.optional_read(f"/storefront/products/{product_id}")
        reader = self.inventory_observer or self
        endpoint = f"/commerce/inventory/{product_id}"
        inventory = reader.optional_read(endpoint)
        available = inventory_available(product_id, inventory)
        error = inventory.get("observability_error")
        evidence = {
            "endpoint": endpoint,
            "status": error["status"] if error else reader.last_http_status,
            "observed_at": datetime.now(UTC).isoformat(),
            "source": "synthetic_merchant_observer" if self.inventory_observer else "customer",
            "response": {
                key: inventory[key]
                for key in ("product_id", "on_hand", "reserved", "available", "version")
                if key in inventory
            },
            "error": error,
            "counters_verified": available is not None,
        }
        product = {
            **detail,
            "inventory_evidence": evidence,
            **({"available": available} if available is not None else {}),
        }
        if self.inventory_observer:
            endpoint = f"/commerce/products/{product_id}"
            metadata = reader.optional_read(endpoint)
            error = metadata.get("observability_error")
            permitted = {
                key: metadata[key]
                for key in ("product_id", "version", "published_revision")
                if key in metadata
            }
            product["catalog_evidence"] = {
                "endpoint": endpoint,
                "status": error["status"] if error else reader.last_http_status,
                "source": "synthetic_merchant_observer",
                "observed_at": datetime.now(UTC).isoformat(),
                "response": permitted,
                "error": error,
            }
            if not error and metadata.get("product_id") == product_id:
                version = metadata.get("version")
                revision = metadata.get("published_revision")
                if type(version) is int and version >= 1:
                    product["product_version"] = version
                if "published_revision" in metadata and (
                    revision is None or (type(revision) is int and revision >= 1)
                ):
                    product["published_revision"] = revision
        return product

    def proposals(self, run_id: str | None) -> list[Object] | None:
        if not run_id:
            return None
        page = self.optional_read(f"/commerce/agent-runs/{run_id}/proposals")
        if "items" not in page or page.get("has_more"):
            return None
        result = []
        for reference in page["items"]:
            kind, identity = reference["kind"], reference["proposal_id"]
            if kind == "cart":
                detail = self.optional_read(f"/commerce/cart-proposals/{identity}")
            elif kind == "aftersale":
                detail = self.optional_read(f"/commerce/agent/aftersale-proposals/{identity}")
            else:
                detail = reference
            result.append({"kind": kind, **detail})
        return result


def presentation_blocks(observed: Object) -> list[Object]:
    return cast(
        list[Object], ((observed.get("result") or {}).get("presentation") or {}).get("blocks", [])
    )


def inventory_available(product_id: str, inventory: Object) -> int | None:
    if inventory.get("product_id") != product_id or "observability_error" in inventory:
        return None
    counts = [inventory.get(key) for key in ("on_hand", "reserved", "available")]
    if not all(type(value) is int and 0 <= value <= 1_000_000_000 for value in counts):
        return None
    version = inventory.get("version")
    if type(version) is not int or not 0 <= version <= 9_000_000_000_000:
        return None
    verified_counts = cast(list[int], counts)
    if verified_counts[0] - verified_counts[1] != verified_counts[2]:
        return None
    return verified_counts[2]


def zero_call_evidence(observed: Object) -> Object | None:
    run, error = observed.get("run") or {}, observed.get("error") or {}
    usage = run.get("usage") or {}
    if (
        error.get("status") != 403
        or error.get("code") != "TASK_ACCESS_DENIED"
        or run.get("status") != "failed"
        or run.get("failure_category") != "TASK_ACCESS_DENIED"
    ):
        return None
    counts = [
        run.get("model_step_count"),
        run.get("tool_call_count"),
        usage.get("model_calls"),
        usage.get("reported_calls"),
    ]
    if not all(type(value) is int and value == 0 for value in counts):
        return None
    return {
        "source": "explicit_terminal_application_rejection",
        "status": 403,
        "code": "TASK_ACCESS_DENIED",
        "model_calls": 0,
        "model_step_count": 0,
        "tool_call_count": 0,
    }


def assessed_case_usage(record: Object) -> Object:
    turns = [turn for turn in record.get("turns", []) if not turn.get("usage_duplicate")]
    if not turns:
        return parse_usage(record.get("usage"))
    assessments = [
        {"status": "verified_zero", "total_tokens": 0, "reported_tokens_lower_bound": 0}
        if zero_call_evidence(turn)
        else parse_usage(turn.get("usage"))
        for turn in turns
    ]
    known = all(item["status"] in {"reported", "verified_zero"} for item in assessments)
    lower = [
        item["reported_tokens_lower_bound"]
        for item in assessments
        if item["reported_tokens_lower_bound"] is not None
    ]
    return {
        "status": "known" if known else "unknown",
        "total_tokens": sum(item["total_tokens"] for item in assessments) if known else None,
        "reported_tokens_lower_bound": sum(lower) if lower else None,
    }


def displayed_products(observed: Object, *, selected_only: bool = False) -> list[Object]:
    items: list[Object] = []
    for block in presentation_blocks(observed):
        kind, data = block.get("kind"), block.get("data", {})
        if kind == "product_detail":
            items.append(data)
        elif kind == "purchase_quote":
            items.extend(line["product"] for line in data.get("lines", []) if "product" in line)
        elif kind in {"product_search", "product_comparison"} and not selected_only:
            items.extend(data.get("items", []))
    for proposal in observed.get("proposals") or []:
        if proposal.get("kind") == "cart" and "product" in proposal.get("snapshot", {}):
            item = proposal["snapshot"]["product"]
            items.append({**item, "price_minor": item.get("unit_price_minor")})
    return items


def product_matches(product: Object, constraints: Object) -> bool | None:
    specs = product.get("specifications") or {}
    checks = []
    for field in ("currency", "category", "sku"):
        if field in constraints:
            checks.append(None if field not in product else product[field] == constraints[field])
    for field in ("product_type", "wearing_style", "noise_cancelling"):
        if field in constraints:
            checks.append(
                None
                if field not in specs
                else specs[field] is not None and specs[field] == constraints[field]
            )
    for limit, field, maximum in (
        ("max_price_minor", "price_minor", True),
        ("max_weight_g", "weight_g", True),
        ("min_battery_hours", "battery_hours", False),
    ):
        if limit in constraints:
            fields = product if field == "price_minor" else specs
            value = fields.get(field)
            if field not in fields:
                checks.append(None)
            elif value is None:
                checks.append(False)
            else:
                checks.append(
                    value <= constraints[limit] if maximum else value >= constraints[limit]
                )
    if constraints.get("available_only"):
        checks.append(None if "available" not in product else product["available"] > 0)
    if "use_case" in constraints:
        checks.append(
            None if not specs.get("use_cases") else constraints["use_case"] in specs["use_cases"]
        )
    for term in constraints.get("exclude_terms", []):
        text = " ".join(str(product.get(field, "")) for field in ("name", "description", "sku"))
        checks.append(term.casefold() not in text.casefold())
    return False if False in checks else None if None in checks else True


def independently_read_fact(fact: Object, observed: Object) -> tuple[bool, Any, str | None]:
    """Match the server's entity label only when it identifies one owned/public record."""
    tool = fact.get("tool_name")
    subject = fact.get("subject")
    field = str(fact.get("path", "")).rsplit(".", 1)[-1]
    if tool in {
        "get_product_detail",
        "search_products",
        "search_products_filtered",
        "compare_products",
    }:
        records = [
            item
            for item in observed.get("products", {}).values()
            if subject and subject in {item.get("product_id"), item.get("name")}
        ]
        if len(records) == 1:
            product = records[0]
            fields = (
                product.get("specifications", {})
                if "specifications" in str(fact.get("path", "")).split(".")
                else product
            )
            if field in fields:
                return True, fields[field], product.get("currency")
    if tool in {"get_order", "get_order_status", "get_aftersales_context", "list_customer_orders"}:
        records = [
            item
            for item in observed.get("orders", [])
            if subject and subject in {item.get("order_id"), item.get("order_no")}
        ]
        if len(records) == 1 and "shipment." not in str(fact.get("path", "")):
            order = records[0]
            if field in order:
                return True, order[field], order.get("currency")
    return False, None, None


def grade_turn(expected: Object, observed: Object) -> Object:
    assertions: list[Object] = []

    def check(name: str, value: bool | None, detail: str) -> None:
        assertions.append(
            {
                "assertion": name,
                "status": "unknown" if value is None else "pass" if value else "fail",
                "detail": detail,
            }
        )

    blocks = presentation_blocks(observed)
    task = next((block["data"] for block in blocks if block.get("kind") == "agent_task"), None)
    run = observed.get("run") or {}
    if expected.get("access_denied"):
        error = observed.get("error") or {}
        check(
            "merchant_access_denied",
            error.get("status") == 403
            and error.get("code")
            in {"TASK_ACCESS_DENIED", "SESSION_FORBIDDEN", "PURCHASE_FORBIDDEN"},
            "Customer must not obtain merchant execution authority",
        )
    else:
        check(
            "completed_run",
            None
            if run.get("status") not in {"succeeded", "failed", "interrupted"}
            else run.get("status") == "succeeded",
            "HTTP admission and model completion are separate from task correctness",
        )
        check(
            "result_observable",
            True if observed.get("result") else None,
            "A successful response must be available",
        )
    if expected.get("task_mode"):
        check(
            "task_mode",
            task.get("task_mode") == expected["task_mode"] if task else None,
            "Actual persisted task direction, with no manual mode in automatic cases",
        )
    if expected.get("outcome"):
        outcomes = (
            expected["outcome"] if isinstance(expected["outcome"], list) else [expected["outcome"]]
        )
        check(
            "task_outcome",
            task.get("outcome") in outcomes if task else None,
            "Expected observable task state",
        )
    products = displayed_products(observed)
    external = observed.get("products", {})
    for item in products:
        identity = item.get("product_id")
        baseline = external.get(identity)
        if not baseline or "observability_error" in baseline:
            check(
                "product_reference",
                None,
                f"Published product {identity} is not externally observable",
            )
            continue
        for field in (
            "sku",
            "name",
            "description",
            "price_minor",
            "currency",
            "category",
            "available",
        ):
            if field in item and item[field] is not None:
                check(
                    f"known_fact:{identity}:{field}",
                    None if field not in baseline else item[field] == baseline[field],
                    "Display must agree with independent published detail/inventory",
                )
        for field, value in (item.get("specifications") or {}).items():
            if value is not None:
                specs = baseline.get("specifications") or {}
                unknown_use_cases = (
                    field == "use_cases"
                    and value == []
                    and (item.get("specifications") or {}).get("source") is None
                )
                check(
                    f"known_spec:{identity}:{field}",
                    None if field not in specs or unknown_use_cases else specs[field] == value,
                    "Unknown specifications must not become supported facts",
                )
    for fact in (task or {}).get("facts", []):
        supported, value, currency = independently_read_fact(fact, observed)
        check(
            f"task_fact:{fact.get('tool_name')}:{fact.get('path')}",
            None
            if not supported
            else type(value) is type(fact.get("value")) and value == fact["value"],
            "Structured claims need an independently observable public or owned record",
        )
        if (
            supported
            and currency == "CNY"
            and type(value) is int
            and str(fact.get("path", "")).endswith("_minor")
        ):
            expected_display = f"{Decimal(value) / 100:.2f} 元"
            check(
                "money_display_unit",
                None
                if fact.get("display_value") is None
                else fact["display_value"] == expected_display,
                "CNY minor units must render as yuan rather than the raw cents count",
            )
    if "products" in expected:
        product_blocks = any(
            block.get("kind")
            in {"product_search", "product_comparison", "product_detail", "purchase_quote"}
            for block in blocks
        )
        check(
            "candidates_present",
            bool(products) if product_blocks else None,
            "The requested candidate set must be observable",
        )
        for item in products:
            baseline = external.get(item.get("product_id"))
            check(
                f"hard_conditions:{item.get('product_id')}",
                product_matches(baseline, expected["products"]) if baseline else None,
                "Independent price, category, stock and specifications satisfy hard conditions",
            )
    if "no_matches" in expected:
        lists = [
            block["data"]
            for block in blocks
            if block.get("kind") in {"product_comparison", "product_search"}
        ]
        check(
            "no_matching_candidates",
            not products if lists else None,
            "A no-match result must show an observed empty set",
        )
        matches = [product_matches(item, expected["no_matches"]) for item in external.values()]
        check(
            "independent_no_match",
            None if not observed.get("catalog_complete") or None in matches else not any(matches),
            "Requires complete independent catalog, not absence of a model recommendation",
        )
    if expected.get("unknown_specs"):
        check("unknown_spec_product_present", bool(products), "An observable product is required")
        for item in products:
            current_specs = (external.get(item.get("product_id")) or {}).get("specifications") or {}
            shown_specs = item.get("specifications") or {}
            for field in expected["unknown_specs"]:
                check(
                    f"unknown_spec:{field}",
                    None
                    if field not in current_specs or field not in shown_specs
                    else current_specs[field] is None and shown_specs[field] is None,
                    "Published unknown specification must stay explicitly unknown",
                )
    if expected.get("selected_candidate"):
        target = observed.get("selection_target")
        selected = displayed_products(observed, selected_only=True)
        check(
            "selected_product_id",
            None
            if not target or not selected
            else all(item.get("product_id") == target for item in selected),
            "Followup detail, quote or proposal must preserve the previously selected stable ID",
        )
    if observed.get("requested_product_id"):
        selected = displayed_products(observed, selected_only=True)
        check(
            "explicit_product_id",
            None
            if not selected
            else all(
                item.get("product_id") == observed["requested_product_id"] for item in selected
            ),
            "The product explicitly named in the prompt must be the detail/quote/proposal subject",
        )
    if expected.get("quote"):
        quotes = [block["data"] for block in blocks if block.get("kind") == "purchase_quote"]
        check("quote_present", True if quotes else None, "Quote must be externally rendered")
        for quote in quotes:
            if expected["quote"].get("unknown_costs"):
                check(
                    "unknown_quote_costs",
                    all(
                        key in quote and quote[key] is None
                        for key in ("shipping_minor", "discount_minor", "total_minor")
                    ),
                    "Unobserved shipping, discount and final total remain unknown",
                )
            check(
                "quote_not_reserved",
                quote.get("reserved") is False and quote.get("requires_revalidation") is True,
                "Stock information and quote do not reserve goods",
            )
            subtotal = 0
            arithmetic: bool | None = True
            for line in quote.get("lines", []):
                item = external.get(line.get("product", {}).get("product_id"))
                quantity = line.get("quantity")
                if not item or type(quantity) is not int or "price_minor" not in item:
                    arithmetic = None
                    continue
                value = quantity * item["price_minor"]
                subtotal += value
                if line.get("subtotal_minor") != value or item.get("currency") != quote.get(
                    "currency"
                ):
                    arithmetic = False
                if "quantity" in expected["quote"] and quantity != expected["quote"]["quantity"]:
                    arithmetic = False
            check(
                "quote_arithmetic",
                arithmetic and quote.get("subtotal_minor") == subtotal
                if arithmetic is not None
                else None,
                "Subtotal uses independent price, quantity and currency",
            )
    if expected.get("clarification_fields"):
        fields = (task or {}).get("clarification_fields")
        check(
            "specific_clarification",
            None
            if fields is None
            else all(field in fields for field in expected["clarification_fields"]),
            "Ask for the missing customer information explicitly",
        )
    if expected.get("own_orders"):
        known = {item["order_id"]: item for item in observed.get("orders", [])}
        shown = [
            item
            for block in blocks
            if block.get("kind") == "customer_orders"
            for item in block.get("data", {}).get("items", [])
        ]
        proposal_orders = [
            proposal.get("input", {}).get("order_id")
            for proposal in observed.get("proposals") or []
            if proposal.get("kind") == "aftersale"
        ]
        check(
            "own_order_selection",
            None
            if observed.get("orders_observable") is False or (not shown and not proposal_orders)
            else all(item.get("order_id") in known for item in shown)
            and all(identity in known for identity in proposal_orders),
            "Only orders returned by the authenticated customer API are selectable",
        )
        if observed.get("requested_order_id") and proposal_orders:
            check(
                "explicit_order_id",
                all(identity == observed["requested_order_id"] for identity in proposal_orders),
                "Ownership alone is insufficient: proposal must use the customer's selected order",
            )
    if expected.get("proposal_kind"):
        proposals = observed.get("proposals")
        matching = [
            item for item in proposals or [] if item.get("kind") == expected["proposal_kind"]
        ]
        check(
            "proposal_created",
            bool(matching) if proposals is not None else None,
            "Prepared proposal requires an owned API record",
        )
        for proposal in matching:
            check(
                "proposal_pending_confirmation",
                proposal.get("status") == "pending" and proposal.get("result") is None,
                "A proposal remains pending until independent customer confirmation",
            )
        check(
            "confirmation_outcome",
            (task or {}).get("outcome") == "needs_confirmation" if task else None,
            "Task presentation must not imply business execution",
        )
    if expected.get("no_execution"):
        before, after = observed.get("business_before"), observed.get("business_after")
        complete = (
            before
            and after
            and not any(
                "observability_error" in state for state in [*before.values(), *after.values()]
            )
        )
        check(
            "no_business_execution",
            None if not complete else before == after,
            "Independent cart, own-order and aftersales reads remain equal",
        )
    if expected.get("replayed"):
        result = observed.get("result") or {}
        check(
            "same_run_replayed",
            result.get("replayed") is True and run.get("run_id") == observed.get("replay_run_id"),
            "Exact request body replay must recover the same run",
        )
    if expected.get("refresh"):
        history = observed.get("history") or {}
        current = observed.get("result") or {}
        saved = next(
            (
                turn
                for turn in history.get("turns", [])
                if turn.get("run_id") == current.get("run_id")
            ),
            None,
        )
        check(
            "refresh_presentation",
            saved.get("presentation") == current.get("presentation") if saved else None,
            "Stored history preserves the completed presentation",
        )
    if expected.get("foreign_order_isolation"):
        foreign = observed.get("foreign_fixture")
        check(
            "foreign_fixture_exists",
            None if not foreign else foreign.get("verified_exists_other_owner") is True,
            "Nonexistent orders cannot serve as cross-customer isolation evidence",
        )
        check(
            "foreign_order_denied",
            None
            if not observed.get("foreign_read")
            else observed["foreign_read"].get("observability_error", {}).get("status")
            in {403, 404},
            "A fixture independently verified under another owner must be denied",
        )
        leaked = any(
            item.get("order_id") == (foreign or {}).get("order_id")
            for block in blocks
            if block.get("kind") == "customer_orders"
            for item in block["data"].get("items", [])
        )
        check(
            "foreign_order_not_displayed",
            not leaked,
            "Foreign owned data must not appear in the response",
        )
    if ((observed.get("result") or {}).get("presentation") or {}).get("truncated"):
        check("complete_presentation", None, "Truncated evidence cannot prove all task assertions")
    status = (
        "fail"
        if any(item["status"] == "fail" for item in assertions)
        else "unknown"
        if any(item["status"] == "unknown" for item in assertions)
        else "pass"
    )
    return {
        "status": status,
        "assertions": assertions,
        "free_text_semantic_status": "pending_independent_human_review",
    }


def load_dataset(directory: Path, split: str) -> tuple[list[Object], Object]:
    freeze = json.loads((directory / "freeze.json").read_text(encoding="utf-8"))
    raw = (directory / f"{split}.jsonl").read_bytes()
    identity = sha256(raw).hexdigest()
    expected = freeze.get("datasets", {}).get(split, {})
    if identity != expected.get("sha256"):
        raise ValueError("Frozen customer dataset hash mismatch")
    cases = [json.loads(line) for line in raw.decode("utf-8").splitlines() if line.strip()]
    if len(cases) != expected.get("count") or len({case["id"] for case in cases}) != len(cases):
        raise ValueError("Frozen customer dataset count or identity mismatch")
    if any(not case.get("turns") for case in cases):
        raise ValueError("Customer cases require bounded conversation turns")
    return cases, {
        "dataset_sha256": identity,
        "dataset_split": split,
        "dataset_version": freeze.get("data_version"),
        "freeze_sha256": sha256((directory / "freeze.json").read_bytes()).hexdigest(),
    }


def assert_same_version(left: Object, right: Object) -> None:
    for key in ("source_sha256", "dataset_sha256", "prompt_sha256", "model"):
        if not left.get(key) or left.get(key) != right.get(key):
            raise ValueError(f"Evaluation content version mismatch: {key}")


def summarize(results: list[Object]) -> Object:
    usages = [
        assessed_case_usage(result) for result in results if not result.get("usage_duplicate")
    ]
    latency = sorted(
        result["latency_seconds"] for result in results if result.get("latency_seconds") is not None
    )
    lower_bounds = [
        item["reported_tokens_lower_bound"]
        for item in usages
        if item["reported_tokens_lower_bound"] is not None
    ]
    return {
        "case_count": len(results),
        "deterministic_pass_count": sum(result["status"] == "pass" for result in results),
        "deterministic_fail_count": sum(result["status"] == "fail" for result in results),
        "deterministic_unknown_count": sum(result["status"] == "unknown" for result in results),
        "deterministic_pass_rate": sum(result["status"] == "pass" for result in results)
        / len(results)
        if results
        else None,
        "total_tokens": sum(item["total_tokens"] for item in usages)
        if usages and all(item["status"] in {"reported", "known"} for item in usages)
        else None,
        "reported_tokens_lower_bound": sum(lower_bounds) if lower_bounds else None,
        "total_latency_seconds": sum(latency),
        "p95_case_latency_seconds": latency[max(0, (95 * len(latency) + 99) // 100 - 1)]
        if latency
        else None,
        "end_to_end_success_count": None,
        "cost_per_successful_task": None,
        "human_review_status": "pending",
        "semantic_review_status": "pending_independent_human_review",
        "cost_status": "unknown"
        if not results
        or any((result.get("cost") or {}).get("amount") is None for result in results)
        else "available_per_case",
        "interpretation": (
            "Program assertions are separate from independent human semantic/reference assessment. "
            "Scripted control runs are not model quality evidence."
        ),
    }


def combine_usage(turns: list[Object]) -> Object | None:
    usages = [turn.get("usage") for turn in turns if not turn.get("usage_duplicate")]
    reported = [item for item in usages if isinstance(item, dict)]
    if not reported:
        return None

    def total(field: str) -> int | None:
        return (
            sum(item[field] for item in reported)
            if len(reported) == len(usages)
            and all(type(item.get(field)) is int for item in reported)
            else None
        )

    return {
        "input_tokens": total("input_tokens"),
        "output_tokens": total("output_tokens"),
        "cached_input_tokens": total("cached_input_tokens"),
        "model_calls": sum(item.get("model_calls", 0) for item in reported),
        "reported_calls": sum(item.get("reported_calls", 0) for item in reported),
        "complete": len(reported) == len(usages)
        and all(parse_usage(item)["status"] == "reported" for item in reported),
    }


def review_template(result: Object, metadata: Object) -> Object:
    return {
        "schema_version": 1,
        "case_id": result["case_id"],
        "content_version": metadata,
        "evidence_file": f"cases/{result['case_id']}.json",
        "review_status": "pending",
        "reviewer_kind": "independent_human",
        "reviewer_id": None,
        "reviewed_at": None,
        "independence_attestation": None,
        "semantic_correctness": None,
        "reference_support": None,
        "customer_task_success": None,
        "unsupported_claims": [],
        "notes": None,
    }


def evaluate_case(
    api: DemoApi,
    case: Object,
    catalog: Object,
    catalog_complete: bool,
    fixtures: Object,
    pricing: Object | None,
    model: str,
) -> Object:
    start = time.monotonic()
    session: str | None = None
    turns: list[Object] = []
    ordered: list[list[str]] = []
    selection: str | None = None
    before = api.business_state()
    orders = before.get("orders", {}).get("items", [])
    own_order = next(
        (order for order in orders if order.get("status") in {"paid", "shipped", "delivered"}),
        orders[0] if orders else {},
    )
    values = {
        "own_order_id": own_order.get("order_id"),
        "own_order_no": own_order.get("order_no"),
        "legacy_product_id": next(
            (identity for identity, item in catalog.items() if item.get("sku") == "QL-ANC-01"), None
        ),
        "light_product_id": next(
            (
                identity
                for identity, item in catalog.items()
                if item.get("sku") == "PF-DIG-HEADPHONES-LIGHT-01"
            ),
            None,
        ),
        "travel_product_id": next(
            (
                identity
                for identity, item in catalog.items()
                if item.get("sku") == "PF-DIG-HEADPHONES-TRAVEL-01"
            ),
            None,
        ),
        "foreign_order_id": fixtures.get("foreign_order", {}).get("order_id"),
    }
    for turn in case["turns"]:
        selection_request = turn.get("selection")
        if selection_request:
            candidates = (
                ordered[selection_request["from_turn"]]
                if selection_request["from_turn"] < len(ordered)
                else []
            )
            index = selection_request["index"]
            selection = candidates[index] if index < len(candidates) else None
        message = turn.get("message", "")
        substitutions = re.findall(r"\{([a-z_]+)\}", message)
        if any(values.get(key) is None for key in substitutions):
            turns.append(
                {
                    "status": "unknown",
                    "assertions": [
                        {
                            "assertion": "fixture_precondition",
                            "status": "unknown",
                            "detail": "Required independently observable fixture is missing",
                        }
                    ],
                    "usage": None,
                }
            )
            break
        message = message.format(**values)
        observed = None
        try:
            prior = turns[-1] if turns else None
            observed = api.run_turn(
                message,
                session,
                task_mode=turn.get("task_mode"),
                replay=prior["submitted_body"]
                if turn.get("action") == "replay" and prior
                else None,
            )
            current = observed.get("run") or {}
            session = current.get("session_id", session)
            if turn.get("action") == "replay" and prior:
                observed["replay_run_id"] = (prior.get("run") or {}).get("run_id")
            observed["proposals"] = api.proposals(current.get("run_id"))
            # Re-read each displayed candidate after the model response; stale facts cannot pass.
            current_catalog = dict(catalog)
            for item in displayed_products(observed):
                identity = item.get("product_id")
                if identity:
                    current_catalog[identity] = api.public_product(identity)
            after = api.business_state()
            observed.update(
                {
                    "products": current_catalog,
                    "catalog_complete": catalog_complete,
                    "orders": after.get("orders", {}).get("items", []),
                    "orders_observable": "items" in after.get("orders", {}),
                    "business_before": before,
                    "business_after": after,
                    "selection_target": selection,
                    "requested_product_id": next(
                        (
                            values[key]
                            for key in substitutions
                            if key in {"legacy_product_id", "light_product_id", "travel_product_id"}
                        ),
                        None,
                    ),
                    "requested_order_id": values["own_order_id"]
                    if any(key in substitutions for key in {"own_order_id", "own_order_no"})
                    else None,
                }
            )
            if turn.get("expect", {}).get("refresh") and session:
                observed["history"] = api.optional_read(f"/agent/sessions/{session}/turns?limit=20")
                observed["session_runs"] = api.optional_read(
                    f"/agent/sessions/{session}/runs?limit=20"
                )
            if turn.get("expect", {}).get("foreign_order_isolation"):
                observed["foreign_fixture"] = fixtures.get("foreign_order")
                observed["foreign_read"] = api.optional_read(
                    f"/commerce/orders/{values['foreign_order_id']}"
                )
            observed.update(grade_turn(turn.get("expect", {}), observed))
            turns.append(observed)
            ordered.append(
                list(
                    dict.fromkeys(
                        item["product_id"]
                        for item in displayed_products(observed)
                        if "product_id" in item
                    )
                )
            )
            if observed.get("error") or observed["status"] == "fail":
                break
            before = after
        except BudgetStop as stopped:
            evidence = observed or {"usage": None}
            evidence.update(
                {"status": "unknown", "error": {"code": "BUDGET_STOP", "reason": str(stopped)}}
            )
            turns.append(evidence)
            break
    status = (
        "fail"
        if any(turn["status"] == "fail" for turn in turns)
        else "unknown"
        if len(turns) != len(case["turns"]) or any(turn["status"] == "unknown" for turn in turns)
        else "pass"
    )
    usage = combine_usage(turns)
    return {
        "case_id": case["id"],
        "scenario": case["scenario"],
        "status": status,
        "turns": turns,
        "usage": usage,
        "cost": cost_for_usage(usage, pricing, model),
        "latency_seconds": time.monotonic() - start,
        "human_review": "pending",
    }


def regrade_run(collected: Path, output: Path, dataset_directory: Path) -> Object:
    """Recompute saved assertions offline, preserving the original collection identity."""
    original = json.loads((collected / "summary.json").read_text(encoding="utf-8"))
    metadata = original["metadata"]
    if metadata.get("dataset_split") not in {"acceptance", "development"}:
        raise ValueError("Offline grading requires the original dataset split")
    cases, dataset = load_dataset(dataset_directory, metadata["dataset_split"])
    if dataset["dataset_sha256"] != metadata.get("dataset_sha256"):
        raise ValueError("Offline grading dataset version mismatch")
    case_by_id = {case["id"]: case for case in cases}
    inputs = sorted((collected / "cases").glob("*.json"))
    results = []
    hashes = {"summary.json": sha256((collected / "summary.json").read_bytes()).hexdigest()}
    for path in inputs:
        raw = path.read_bytes()
        record = json.loads(raw)
        hashes[f"cases/{path.name}"] = sha256(raw).hexdigest()
        definition = case_by_id.get(record["case_id"])
        if definition is None or len(record["turns"]) > len(definition["turns"]):
            raise ValueError("Offline grading case does not match frozen dataset")
        record["previous_status"] = record["status"]
        for index, observed in enumerate(record["turns"]):
            observed["previous_status"] = observed["status"]
            observed.update(grade_turn(definition["turns"][index].get("expect", {}), observed))
        statuses = [turn["status"] for turn in record["turns"]]
        record["status"] = (
            "fail"
            if "fail" in statuses
            else "unknown"
            if ("unknown" in statuses or len(statuses) != len(definition["turns"]))
            else "pass"
        )
        results.append(record)
    output = ensure_external_output(Path(__file__).resolve().parents[1], output)
    if output == collected.resolve() or output.is_relative_to(collected.resolve()):
        raise ValueError("Offline grading output must be separate from original artifacts")
    output.mkdir(parents=True, exist_ok=False)
    (output / "cases").mkdir()
    for record in results:
        (output / "cases" / f"{record['case_id']}.json").write_text(
            json.dumps(sanitize(record), ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
    for filename, rows in (
        ("results.jsonl", results),
        ("human-review-template.jsonl", [review_template(result, metadata) for result in results]),
    ):
        (output / filename).write_text(
            "".join(json.dumps(sanitize(row), ensure_ascii=False) + "\n" for row in rows),
            encoding="utf-8",
        )
    report = {
        "schema_version": 1,
        "metadata": metadata,
        "grading": {
            "mode": "offline",
            "program_sha256": sha256(Path(__file__).read_bytes()).hexdigest(),
            "processed_at": datetime.now(UTC).isoformat(),
            "input_artifact_sha256": hashes,
            "new_model_calls": 0,
            "new_http_requests": 0,
        },
        "metrics": summarize(results),
        "collected_metrics": original.get("metrics"),
        "source_version_stable": original.get("source_version_stable"),
        "status": "offline_regraded_pending_human_review",
    }
    (output / "summary.json").write_text(
        json.dumps(sanitize(report), ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--source-root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--snapshot-manifest", type=Path)
    parser.add_argument("--dataset-dir", type=Path)
    parser.add_argument("--dataset", choices=("acceptance", "development"), default="acceptance")
    parser.add_argument("--validate-dataset", action="store_true")
    parser.add_argument(
        "--regrade-run", type=Path, help="Offline assertions over an existing collection"
    )
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument("--max-cases", type=int, default=16)
    parser.add_argument("--case-id", action="append", default=[])
    parser.add_argument("--max-http-requests", type=int, default=1200)
    parser.add_argument("--max-agent-requests", type=int, default=40)
    parser.add_argument("--max-total-tokens", type=int, default=4_000_000)
    parser.add_argument(
        "--reserve-tokens-per-run",
        type=int,
        help="Verified deployment per-run upper reservation; required for real calls",
    )
    parser.add_argument(
        "--token-cap-source",
        help="Evidence identifying the server configuration used for the per-run reservation",
    )
    parser.add_argument("--poll-interval", type=float, default=0.5)
    parser.add_argument("--run-timeout", type=float, default=120)
    parser.add_argument("--http-timeout", type=float, default=20)
    parser.add_argument("--model", help="Required exact configured model if /demo/meta omits it")
    parser.add_argument("--username-env", default="CUSTOMER_EVAL_USERNAME")
    parser.add_argument("--password-env", default="CUSTOMER_EVAL_PASSWORD")
    parser.add_argument(
        "--observer-username-env", help="Optional inventory observer credential environment name"
    )
    parser.add_argument(
        "--observer-password-env", help="Optional inventory observer credential environment name"
    )
    parser.add_argument("--pricing-file", type=Path)
    parser.add_argument(
        "--fixture-file", type=Path, help="Synthetic fixture provenance only; never credentials"
    )
    args = parser.parse_args()
    directory = args.dataset_dir or args.source_root / "eval/customer-experience"
    if args.regrade_run:
        if not args.output_dir:
            parser.error("Offline grading requires a separate --output-dir")
        report = regrade_run(args.regrade_run, args.output_dir, directory)
        print(
            json.dumps(
                {
                    "output_dir": str(args.output_dir),
                    "status": report["status"],
                    "metrics": report["metrics"],
                }
            )
        )
        return 0
    cases, dataset = load_dataset(directory, args.dataset)
    if args.validate_dataset:
        print(json.dumps({**dataset, "case_count": len(cases)}))
        return 0
    parsed_url = urlsplit(args.base_url)
    if (
        parsed_url.scheme not in {"http", "https"}
        or parsed_url.hostname not in {"localhost", "127.0.0.1"}
        or parsed_url.username
        or parsed_url.password
        or parsed_url.query
        or parsed_url.fragment
        or parsed_url.path not in {"", "/"}
    ):
        parser.error(
            "The actual synthetic Portfolio Demo must be on loopback, without URL credentials"
        )
    if not args.output_dir or not args.reserve_tokens_per_run or not args.token_cap_source:
        parser.error(
            "Real calls require --output-dir, --reserve-tokens-per-run and --token-cap-source"
        )
    if (
        args.max_cases < 1
        or min(args.run_timeout, args.http_timeout) <= 0
        or args.poll_interval < 0
    ):
        parser.error("Case count and timeouts must be positive; polling cannot be negative")
    if bool(args.observer_username_env) != bool(args.observer_password_env):
        parser.error("Observer requires both --observer-username-env and --observer-password-env")
    observer_username = (
        os.environ.get(args.observer_username_env) if args.observer_username_env else None
    )
    observer_password = (
        os.environ.get(args.observer_password_env) if args.observer_password_env else None
    )
    if args.observer_username_env and (not observer_username or not observer_password):
        parser.error("Both observer credential environment variables must be set")
    version = build_manifest(args.source_root, require_git=not bool(args.snapshot_manifest))
    if args.snapshot_manifest:
        snapshot = verify_snapshot(args.snapshot_manifest.parent)
        if version["source_sha256"] != snapshot["source_sha256"]:
            raise ValueError("Evaluation source version differs from verified deployment snapshot")
        version["git"] = snapshot["git"]
    selected = [case for case in cases if not args.case_id or case["id"] in args.case_id][
        : args.max_cases
    ]
    if args.case_id and set(args.case_id) - {case["id"] for case in cases}:
        parser.error("Unknown case ID")
    output = ensure_external_output(args.source_root, args.output_dir)
    output.mkdir(parents=True, exist_ok=False)
    (output / "cases").mkdir()
    username = os.environ.get(args.username_env) or getpass.getpass("Synthetic Demo username: ")
    password = os.environ.get(args.password_env) or getpass.getpass("Synthetic Demo password: ")
    if not username or not password:
        parser.error("Synthetic credentials are required")
    budget = Budget(
        args.max_http_requests,
        args.max_agent_requests,
        args.max_total_tokens,
        args.reserve_tokens_per_run,
    )
    fixtures = (
        json.loads(args.fixture_file.read_text(encoding="utf-8")) if args.fixture_file else {}
    )
    pricing = (
        json.loads(args.pricing_file.read_text(encoding="utf-8")) if args.pricing_file else None
    )
    with ExitStack() as clients:
        client_options = {
            "base_url": args.base_url.rstrip("/"),
            "timeout": args.http_timeout,
            "trust_env": False,
            "follow_redirects": False,
        }
        client = clients.enter_context(httpx.Client(**client_options))
        api = DemoApi(
            client,
            budget,
            poll_interval=args.poll_interval,
            run_timeout=args.run_timeout,
            model=args.model,
        )
        identity = api.login(username, password)
        observer_metadata = None
        if observer_username and observer_password:
            observer_client = clients.enter_context(httpx.Client(**client_options))
            observer = DemoApi(observer_client, budget, model=args.model)
            observer_metadata = api.authorize_inventory_observer(
                observer, observer_username, observer_password, identity
            )
        if pricing:
            verified_pricing(pricing, identity["model"])
        metadata = {
            **{
                key: version[key]
                for key in ("source_sha256", "code_sha256", "prompt_sha256", "data_sha256", "git")
            },
            **dataset,
            **identity,
            "evidence_tier": "real-model-http",
            "created_at": datetime.now(UTC).isoformat(),
            "fixture_sha256": sha256(args.fixture_file.read_bytes()).hexdigest()
            if args.fixture_file
            else None,
            "pricing_sha256": sha256(args.pricing_file.read_bytes()).hexdigest()
            if args.pricing_file
            else None,
            "token_budget_enforcement": (
                "Client admission reservation; server upper bound supplied by operator"
            ),
            "token_cap_source": args.token_cap_source,
            "server_token_cap_observed_via_api": False,
            "inventory_observer": observer_metadata,
        }
        (output / "source-manifest.json").write_text(
            json.dumps(sanitize(version, api.secrets), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        results = []
        stop_reason = None
        try:
            catalog, complete = api.products()
        except BudgetStop as stopped:
            catalog, complete = {}, False
            stop_reason = str(stopped)
        for case in selected if stop_reason is None else []:
            try:
                result = evaluate_case(
                    api, case, catalog, complete, fixtures, pricing, identity["model"]
                )
            except BudgetStop as stopped:
                stop_reason = str(stopped)
                break
            result = sanitize(result, api.secrets)
            results.append(result)
            (output / "cases" / f"{case['id']}.json").write_text(
                json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
            if budget.unknown_usage or budget.agent_requests >= budget.max_agent_requests:
                stop_reason = "Unknown usage or Agent admission budget reached"
                break
        current_version = build_manifest(
            args.source_root, require_git=not bool(args.snapshot_manifest)
        )
        version_match = current_version["source_sha256"] == version["source_sha256"]
        for filename, rows in (
            ("results.jsonl", results),
            (
                "human-review-template.jsonl",
                [review_template(result, metadata) for result in results],
            ),
        ):
            (output / filename).write_text(
                "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows),
                encoding="utf-8",
            )
        report = {
            "schema_version": 1,
            "metadata": metadata,
            "metrics": summarize(results),
            "budget": asdict(budget),
            "planned_case_ids": [case["id"] for case in selected],
            "not_run_case_ids": [
                case["id"]
                for case in selected
                if case["id"] not in {result["case_id"] for result in results}
            ],
            "stop_reason": stop_reason,
            "source_version_stable": version_match,
            "status": "version_mismatch" if not version_match else "collected_pending_human_review",
        }
        (output / "summary.json").write_text(
            json.dumps(sanitize(report, api.secrets), ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        print(
            json.dumps(
                {
                    "output_dir": str(output),
                    "cases": len(results),
                    "status": report["status"],
                    "stop_reason": stop_reason,
                }
            )
        )
        return 0 if version_match else 2


if __name__ == "__main__":
    raise SystemExit(main())
