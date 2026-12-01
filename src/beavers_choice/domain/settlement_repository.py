"""Settlement transaction boundary; business services do not own SQL connections."""

from contextlib import AbstractContextManager
from typing import Protocol


class SettlementRepository(Protocol):
    @property
    def catalog(self) -> tuple[dict, ...]: ...
    def unit_of_work(self) -> AbstractContextManager: ...
