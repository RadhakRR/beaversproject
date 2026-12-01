"""Safe application errors: provider exception text must not reach users or logs."""


class LLMConfigurationError(ValueError):
    def __init__(self, message: str, code: str = "LLM_CONFIGURATION_ERROR"):
        self.code = code
        super().__init__(message)


class LLMExecutionError(RuntimeError):
    def __init__(self, code: str, message: str):
        self.code = code
        super().__init__(message)


# Public text is selected by an allowlisted code, never copied from an exception.
PUBLIC_LLM_ERRORS = {
    "COMMUNICATION_ACTION_BLOCKED": "Approval and simulated sending require separate confirmed human actions. No communication action was committed.",
    "COMMUNICATION_SERVICE_ERROR": "The communication tools could not complete. Review the source records and outbox setup.",
    "SALES_ACTION_BLOCKED": "Cancellation requires a separate confirmed human action. No sales or reservation change was committed.",
    "SALES_SERVICE_ERROR": "The sales tools could not complete. Check sales sources, quote validity and stock evidence.",
    "PRICING_SERVICE_ERROR": "The pricing tools could not complete. Check pricing rules, delivery evidence and scripts/seed_pricing.py.",
    "LOGISTICS_SERVICE_ERROR": "The delivery tools could not complete. Check delivery lanes and scripts/seed_logistics.py.",
    "PROCUREMENT_ACTION_BLOCKED": "Approval and receipt require separate explicit human actions. No procurement or stock change was committed.",
    "PROCUREMENT_SERVICE_ERROR": "The procurement tools could not complete. Check procurement source data and scripts/seed_procurement.py.",
    "INVENTORY_SERVICE_ERROR": "The inventory tools could not complete their local read. Check scripts/seed_inventory.py and the stock snapshot.",
    "MISSING_API_KEY": "Live mode requires OPENAI_API_KEY in the API process. Configure it or restart the API with LLM_ENABLED=false.",
    "MISSING_MODEL": "Configure OPENAI_MODEL in the API process or restart the API with LLM_ENABLED=false.",
    "LLM_CONFIGURATION_ERROR": "Check the API process model configuration or use LLM_ENABLED=false for local execution.",
    "AUTHENTICATION_ERROR": "OpenAI authentication failed. Check the API process OPENAI_API_KEY.",
    "RATE_LIMIT": "OpenAI quota or rate limit was reached. Check the API account quota and billing.",
    "TIMEOUT": "The model request timed out. No inquiry turn was saved.",
    "CONNECTION_ERROR": "The API could not connect to OpenAI. Check network access.",
    "MODEL_REQUEST_ERROR": "OpenAI rejected the model request. Check OPENAI_MODEL, model access, and compatible API parameters.",
    "PROVIDER_ERROR": "The model provider could not complete the request. No inquiry turn was saved.",
    "INVALID_MODEL_RESPONSE": "The model returned an unusable tool response. No inquiry turn was saved.",
    "INVALID_TOOL_CALL": "The model did not select exactly one permitted tool. No inquiry turn was saved.",
    "INVALID_TOOL_INPUT": "The model supplied tool inputs that could not be validated against this inquiry. No inquiry turn was saved.",
    "STEP_LIMIT": "The inquiry reached its model-step limit before completion. No inquiry turn was saved.",
    "TOOL_LIMIT": "The inquiry reached its tool-call limit before completion. No inquiry turn was saved.",
    "INVALID_OUTPUT": "The model final answer did not match the required inquiry format. No inquiry turn was saved.",
    "UNGROUNDED_OUTPUT": "The model changed the validated tool result in its final answer. No inquiry turn was saved.",
    "AGENT_ERROR": "The model could not complete a valid agent tool step. No inquiry turn was saved.",
    "INQUIRY_SERVICE_ERROR": "An inquiry tool could not complete its local operation. Check the seeded database and knowledge index.",
}


def public_llm_error(error: LLMConfigurationError | LLMExecutionError) -> tuple[str, str]:
    code = error.code
    if code in PUBLIC_LLM_ERRORS:
        return code, PUBLIC_LLM_ERRORS[code]
    return "AGENT_EXECUTION_FAILED", "The selected agent could not complete the request. Please retry later."
