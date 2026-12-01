"""Keep tests independent of developer .env files and service credentials."""

import pytest
import httpx
import requests


TEST_ENVIRONMENT_KEYS = (
        "OPENAI_API_KEY", "OPENAI_MODEL", "LLM_ENABLED", "DATABASE_URL",
        "WORKFLOW_DB_URL", "LOG_LEVEL", "CORS_ORIGINS",
        "LLM_MAX_STEPS", "LLM_MAX_TOOL_CALLS", "LLM_TIMEOUT_SECONDS", "LLM_MAX_OUTPUT_TOKENS",
        "INQUIRY_MAX_STEPS", "INQUIRY_MAX_TOOL_CALLS",
        "INQUIRY_MAX_OUTPUT_TOKENS",
        "INVENTORY_MAX_STEPS", "INVENTORY_MAX_TOOL_CALLS", "INVENTORY_MAX_OUTPUT_TOKENS",
        "PROCUREMENT_MAX_STEPS", "PROCUREMENT_MAX_TOOL_CALLS", "PROCUREMENT_MAX_OUTPUT_TOKENS",
        "LOGISTICS_MAX_STEPS", "LOGISTICS_MAX_TOOL_CALLS", "LOGISTICS_MAX_OUTPUT_TOKENS",
        "PRICING_MAX_STEPS", "PRICING_MAX_TOOL_CALLS", "PRICING_MAX_OUTPUT_TOKENS",
        "SALES_MAX_STEPS", "SALES_MAX_TOOL_CALLS", "SALES_MAX_OUTPUT_TOKENS",
        "COMMUNICATION_MAX_STEPS","COMMUNICATION_MAX_TOOL_CALLS","COMMUNICATION_MAX_OUTPUT_TOKENS","COMMUNICATION_SEND_MODE",
        "BEAVERS_API_URL",
        "APPLICATION_PROFILE", "FULFILLMENT_DATABASE_URL", "FULFILLMENT_LLM_ENABLED",
    )


def _deny_network(*args, **kwargs):
    raise AssertionError("Network access is disabled in automated tests")


def _isolate_environment(monkeypatch):
    for name in TEST_ENVIRONMENT_KEYS:
        monkeypatch.delenv(name, raising=False)


def _block_network(monkeypatch):
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", _deny_network)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", _deny_network)
    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", _deny_network)


@pytest.fixture(scope='session',autouse=True)
def isolate_module_setup():
    """Protect module-scoped seed/evaluation fixtures before function fixtures run."""
    with pytest.MonkeyPatch.context() as patch:
        _isolate_environment(patch)
        _block_network(patch)
        yield


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch):
    _isolate_environment(monkeypatch)


@pytest.fixture(autouse=True)
def prevent_external_network(monkeypatch):
    """Forbid real HTTP while preserving Windows asyncio's internal loopback sockets."""
    _block_network(monkeypatch)
