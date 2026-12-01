"""Five-agent framework utilities and live adapter; offline models are workflow-bound."""
import json
from typing import Any
import openai
from smolagents import Model, OpenAIServerModel
from smolagents.models import ChatMessage, ChatMessageToolCall, ChatMessageToolCallFunction, MessageRole
from beavers_choice.config import Settings
from beavers_choice.llm.errors import LLMConfigurationError, LLMExecutionError

def _tool_call(name: str, arguments: dict[str, Any], identifier: str) -> ChatMessage:
    return ChatMessage(role=MessageRole.ASSISTANT, tool_calls=[ChatMessageToolCall(
        id=identifier, type="function",
        function=ChatMessageToolCallFunction(name=name, arguments=arguments),
    )])


def _text(message: ChatMessage) -> str:
    if isinstance(message.content, str):
        return message.content
    return "\n".join(block.get("text", "") for block in message.content or [])


class OpenAIModel(OpenAIServerModel):
    """Official OpenAI Chat Completions adapter with safe application errors."""

    def generate(self, messages: list[ChatMessage], **kwargs: Any) -> ChatMessage:
        try:
            # Native function calls do not need textual stop sequences. Omit this
            # framework default for compatibility with current OpenAI models.
            kwargs.pop("stop_sequences", None)
            return super().generate(messages, **kwargs)
        except openai.AuthenticationError:
            raise LLMExecutionError("AUTHENTICATION_ERROR", "OpenAI authentication failed. Check OPENAI_API_KEY.") from None
        except openai.RateLimitError:
            raise LLMExecutionError("RATE_LIMIT", "OpenAI quota or rate limit reached. Check your account and retry later.") from None
        except openai.APITimeoutError:
            raise LLMExecutionError("TIMEOUT", "The OpenAI request timed out. Please retry later.") from None
        except openai.APIConnectionError:
            raise LLMExecutionError("CONNECTION_ERROR", "Could not connect to OpenAI. Check network access.") from None
        except (openai.BadRequestError, openai.NotFoundError):
            raise LLMExecutionError("MODEL_REQUEST_ERROR", "OpenAI rejected the model request. Check model access and configuration.") from None
        except openai.APIStatusError:
            raise LLMExecutionError("PROVIDER_ERROR", "OpenAI could not complete the request. Please retry later.") from None
        except Exception:
            raise LLMExecutionError("INVALID_MODEL_RESPONSE", "OpenAI returned an unusable response.") from None


def create_model(settings: Settings, *, purpose: str = "fulfillment") -> Model:
    """Validate live configuration at execution time, preserving keyless API startup."""
    if purpose != "fulfillment":
        raise LLMConfigurationError("This distribution supports fulfillment only.", code="UNSUPPORTED_PURPOSE")
    if not settings.llm_enabled:
        raise LLMConfigurationError("The workflow binds its own offline model.", code="LIVE_MODE_DISABLED")
    key = settings.openai_api_key.get_secret_value().strip()
    if not key:
        raise LLMConfigurationError("Set OPENAI_API_KEY in .env or use LLM_ENABLED=false.", code="MISSING_API_KEY")
    model = settings.openai_model.strip()
    if not model:
        raise LLMConfigurationError("Set OPENAI_MODEL to a compatible tool-calling model such as gpt-6-luna.", code="MISSING_MODEL")
    return OpenAIModel(
        model_id=model, api_key=key, api_base="https://api.openai.com/v1",
        client_kwargs={"timeout": settings.llm_timeout_seconds, "max_retries": 0},
        temperature=0, max_completion_tokens=settings.llm_max_output_tokens,
        reasoning_effort="none", parallel_tool_calls=False,
    )


class BoundedModel(Model):
    """Per-run generation budget and a single declared tool call per model response."""

    def __init__(self, delegate: Model, max_calls: int):
        super().__init__(model_id=delegate.model_id)
        self.delegate = delegate
        self.max_calls = max_calls
        self.calls = 0
        self.failure: LLMExecutionError | None = None

    def generate(self, messages: list[ChatMessage], **kwargs: Any) -> ChatMessage:
        try:
            if self.calls >= self.max_calls:
                raise LLMExecutionError("STEP_LIMIT", "The tool-calling step limit was reached.")
            self.calls += 1
            response = self.delegate.generate(messages, **kwargs)
            calls = response.tool_calls or []
            allowed = {tool.name for tool in kwargs.get("tools_to_call_from", [])}
            if len(calls) != 1 or calls[0].function.name not in allowed:
                raise LLMExecutionError("INVALID_TOOL_CALL", "The model must call one declared tool per step.")
            return response
        except LLMExecutionError as error:
            self.failure = error
            raise
        except Exception:
            self.failure = LLMExecutionError("INVALID_MODEL_RESPONSE", "The model returned an unusable response.")
            raise self.failure from None
