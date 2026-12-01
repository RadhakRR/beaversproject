"""Fulfillment-only HTTP client; customer/operator projections stay on the backend."""
import os
from urllib.parse import urlsplit
import httpx
from pydantic import BaseModel

class ApiClientError(RuntimeError):
    """Safe UI message; never includes response bodies, URLs or exception details."""
    def __init__(self, message: str, *, retryable: bool = True):
        self.retryable = retryable
        super().__init__(message)

def backend_url() -> str:
    value = os.environ.get("BEAVERS_API_URL", "http://127.0.0.1:8000").rstrip("/")
    try:
        parsed = urlsplit(value)
    except ValueError:
        raise ApiClientError("Check the local backend origin.") from None
    if parsed.scheme != "http" or parsed.hostname not in {"localhost", "127.0.0.1", "::1"} or (
        parsed.username or parsed.password or parsed.path or parsed.query or parsed.fragment
    ):
        raise ApiClientError("BEAVERS_API_URL must be a local HTTP origin, for example http://127.0.0.1:8000.")
    try:
        parsed.port
    except ValueError:
        raise ApiClientError("Check the local backend port.") from None
    return value

class ApiClient:
    def __init__(self, base_url: str, session=None,
                 *, transport: httpx.BaseTransport | None = None, timeout: float = 300):
        self.base_url, self.session, self.transport, self.timeout = base_url, session, transport, timeout

    def _request(self, method: str, path: str, contract: type[BaseModel], *, payload=None, params=None, extra_headers=None):
        headers = {}
        headers.update(extra_headers or {})
        try:
            with httpx.Client(base_url=self.base_url, transport=self.transport, timeout=self.timeout,
                              trust_env=False, follow_redirects=False) as client:
                response = client.request(method, path, headers=headers, json=payload, params=params)
            if response.status_code >= 400:
                messages = {403: "Select an active demo customer and the correct session.",
                            404: "The saved inquiry was not found in this customer session.",
                            409: "The action conflicts with the saved request, order state, stock or source versions. Refresh; reject and re-propose stale orders if necessary.",
                            422: "Check the message fields and selected session."}
                if path.startswith('/api/fulfillment/'):
                    messages={403:'Select the matching fulfillment run and the required explicit operator role.',
                        404:'This request is not available in the selected fulfillment run.',
                        409:'The fulfillment command conflicts with current evidence or execution configuration. Refresh and review it.',
                        422:'Check the fulfillment fields and explicit confirmations.',
                        503:'Fulfillment storage or execution is unavailable. Review initialization and retry the same pending action.'}
                raise ApiClientError(messages.get(response.status_code, "The backend is unavailable. Check that it is running and the databases are seeded."),
                                     retryable=response.status_code >= 500)
            return contract.model_validate(response.json())
        except httpx.TimeoutException:
            raise ApiClientError("The request timed out. Retry the same pending message to avoid duplicate processing.") from None
        except httpx.HTTPError:
            raise ApiClientError("Could not reach the backend. Start the API and retry the same pending message.") from None
        except (ValueError, TypeError):
            raise ApiClientError("The backend returned an invalid response. Retry the same pending message.") from None

    def fulfillment_info(self):
        from beavers_choice.domain.models.fulfillment_workspace import FulfillmentInfo
        return self._request('GET','/api/fulfillment/info',FulfillmentInfo)
