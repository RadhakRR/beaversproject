"""Finance tools with bound quotes and separate operator capabilities; no new agents."""

from dataclasses import dataclass, field
from time import perf_counter

from smolagents import Tool

from beavers_choice.domain.models.settlement import Acceptance, SettlementActor, SettlementError, StageSettlementCommand
from beavers_choice.domain.services.settlement import SettlementService
from beavers_choice.schemas.tool_demo import ToolExecutionRecord


@dataclass
class SettlementToolContext:
    service: SettlementService
    command: StageSettlementCommand
    owner: str = 'sales_finance'
    confirmed_actor: SettlementActor | None = None
    max_calls: int = 3
    records: list[ToolExecutionRecord] = field(default_factory=list)

    def call(self, name):
        started=perf_counter()
        try:
            if self.owner!='sales_finance':raise SettlementError('SETTLEMENT_OWNER_MISMATCH')
            if len(self.records)>=self.max_calls:raise SettlementError('TOOL_LIMIT')
            if name=='stage_settlement':
                result=self.service.stage(self.command)
            elif name=='commit_authorized_settlement':
                if self.confirmed_actor is None or not isinstance(self.command,Acceptance):
                    raise SettlementError('SETTLEMENT_ACTION_BLOCKED')
                result=self.service.accept(self.command,self.confirmed_actor)
            else:raise SettlementError('UNKNOWN_SETTLEMENT_TOOL')
            output=result.model_dump_json();record=dict(success=True)
        except SettlementError as error:
            output='{"error_code":"'+error.code+'"}';record=dict(success=False,error_code=error.code)
        except Exception:
            output='{"error_code":"SETTLEMENT_SERVICE_ERROR"}';record=dict(success=False,error_code='SETTLEMENT_SERVICE_ERROR')
        self.records.append(ToolExecutionRecord(sequence=len(self.records)+1,tool_name=name,
            duration_ms=(perf_counter()-started)*1000,**record))
        return output


class StageSettlementTool(Tool):
    name='stage_settlement'
    description='Revalidate the bound quotation and explicit line scope; return a hashed plan. No stock/cash mutation or approval.'
    inputs={}
    output_type='string'

    def __init__(self,context: SettlementToolContext):
        self.context=context
        super().__init__()

    def forward(self) -> str:
        return self.context.call(self.name)


class CommitAcceptedQuoteTool(Tool):
    name='commit_authorized_settlement'
    description='Apply an application-bound, separately confirmed customer acceptance. Blocked in ordinary model contexts; no prices, roles or approvals accepted as tool arguments.'
    inputs={}
    output_type='string'

    def __init__(self,context: SettlementToolContext):
        self.context=context
        super().__init__()

    def forward(self) -> str:
        return self.context.call(self.name)
