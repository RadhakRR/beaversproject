"""Application-managed workflow transition policy."""

from beavers_choice.domain.models.records import InquiryState

TRANSITIONS: dict[str, frozenset[str]] = {
    "NEW": frozenset({"IDENTIFIED", "CANCELLED", "ERROR"}),
    "IDENTIFIED": frozenset({"IDENTIFIED", "CLARIFICATION_REQUIRED", "READY_FOR_INVENTORY", "CANCELLED", "ERROR"}),
    "CLARIFICATION_REQUIRED": frozenset({"CLARIFICATION_REQUIRED", "IDENTIFIED", "READY_FOR_INVENTORY", "CANCELLED", "ERROR"}),
    "READY_FOR_INVENTORY": frozenset({"READY_FOR_INVENTORY", "IDENTIFIED", "CLARIFICATION_REQUIRED", "CANCELLED", "ERROR"}),
    "CANCELLED": frozenset(),
    "ERROR": frozenset({"IDENTIFIED", "ERROR", "CANCELLED"}),
}


class WorkflowError(RuntimeError):
    def __init__(self, code: str, message: str):
        self.code = code
        super().__init__(message)


def validate_transition(previous: str, new: str) -> None:
    if previous not in TRANSITIONS or new not in TRANSITIONS[previous]:
        raise WorkflowError("INVALID_TRANSITION", "The requested workflow state transition is not allowed.")
