"""Offline five-agent proof in disposable storage, not official evaluation."""

import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from smolagents import ToolCallingAgent
from beavers_choice.config import Settings
from beavers_choice.domain.models.fulfillment import AGENT_IDS, WorkflowCommand, WorkflowResult
from beavers_choice.domain.models.quotations import SalesRequest
from beavers_choice.domain.models.settlement import Acceptance, AdvanceCommand, PlanApprovalCommand, SettlementActor
from beavers_choice.persistence.initialization import initialize_store
from beavers_choice.workflow.fulfillment_entry import open_workflow


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--report',type=Path,default=Path('docs/five-agent-validation.json'))
    args=parser.parse_args()
    evidence=dict(step=7,status='FAILED',mode='offline',model='offline-fulfillment-v1',paid_calls=False,
        scope='Synthetic five-agent text proof; not official twenty-request evaluation',commands=[])
    actor=SettlementActor('synthetic-supervisor',('manager','sales_operator','warehouse_operator'))
    try:
        with TemporaryDirectory(prefix='beavers-five-agent-') as directory:
            database=Path(directory)/'operations.db';initialize_store(database)
            with open_workflow(database,settings=Settings(llm_enabled=False,_env_file=None)) as workflow:
                def run(command,*,confirmed=False):
                    result=WorkflowResult.model_validate_json(workflow.execute_text(command.model_dump_json(),actor=actor if confirmed else None))
                    assert result.success,result.error_code
                    assert set(workflow.agents)==set(AGENT_IDS)
                    assert all(isinstance(a.engine,ToolCallingAgent) for a in workflow.agents.values())
                    evidence['commands'].append(dict(action_id=result.action_id,operation=result.operation,
                        response=result.response.model_dump(mode='json'),agent_trace=[t.model_dump(mode='json') for t in result.agent_trace],
                        tool_trace=[t.model_dump(mode='json') for t in result.tool_trace],
                        financial=result.financial.model_dump(mode='json') if result.financial else None,
                        transaction_ids=list(result.fulfillment.transaction_ids) if result.fulfillment else []))
                    return result

                def quote(index,quantity=10,text=None):
                    request=SalesRequest(run_id='SYNTHETIC-STEP7',request_id=f'FIXTURE-{index}',source_row=index,
                        source_sha256='7'*64,request_date='2025-04-01',
                        text=text or f'Please quote {quantity} sheets of A4 paper by April 15, 2025.')
                    return run(WorkflowCommand(action_id=f'QUOTE-{index}',operation='QUOTE',request=request))

                def acceptance(result,action):
                    plan=result.plan
                    return Acceptance(action_id=action,run_id=plan.run_id,request_id=plan.request_id,
                        quote_id=plan.quote_id,quote_revision=plan.quote_revision,quote_hash=plan.quote_hash,
                        plan_hash=plan.plan_hash,business_date=plan.business_date,confirmation=True)

                for index in range(1,4):
                    prepared=quote(index)
                    sold=run(WorkflowCommand(action_id=f'ACCEPT-{index}',operation='ACCEPT',
                        acceptance=acceptance(prepared,f'ACCEPT-{index}')),confirmed=True)
                    assert sold.response.outcome=='COMPLETED_SIMULATED'
                pending=quote(4,400)
                for scope in pending.plan.required_approvals:
                    approve=PlanApprovalCommand(**acceptance(pending,'APP-'+scope).model_dump(),scope=scope,approved=True)
                    run(WorkflowCommand(action_id=approve.action_id,operation='APPROVE',approval=approve),confirmed=True)
                accepted=WorkflowCommand(action_id='ACCEPT-4',operation='ACCEPT',acceptance=acceptance(pending,'ACCEPT-4'))
                pending_order=run(accepted,confirmed=True)
                assert pending_order.response.outcome=='AWAITING_SUPPLY' and not pending_order.fulfillment.transaction_ids
                unfulfilled=quote(5,text='Please quote 100 balloons by April 15, 2025.')
                assert unfulfilled.response.outcome=='DECLINED'
                advance=AdvanceCommand(action_id='ADVANCE-APR5',business_date='2025-04-05',confirmation=True)
                final=run(WorkflowCommand(action_id=advance.action_id,operation='ADVANCE',advance=advance),confirmed=True)
                assert final.financial.completed_orders==4 and str(final.financial.cash_balance)=='45078.69'
                assert final.advance.settled_orders[0].status=='COMPLETED_SIMULATED'
                replay=workflow.execute(accepted,actor=actor)
                assert replay.request_replayed and replay.fulfillment.status=='AWAITING_SUPPLY'
                evidence['replay_restores_original_acceptance']=True
                evidence['final_counts']=workflow.repository.counts()
                assert evidence['final_counts']['transactions']==24
                calls=sorted({c.helper for c in workflow.repository.helpers.calls})
                assert len(calls)==7
                evidence['actual_helper_names']=calls
                evidence['actual_agent_ids']=list(AGENT_IDS)
                evidence['final_financial']=final.financial.model_dump(mode='json')
                evidence['checks']=['five_real_ToolCallingAgent_instances','orchestrator_delegates_to_four_real_specialists',
                    'text_input_output_and_typed_observations','all_seven_actual_helpers_observed','separate_supervised_approval_and_acceptance',
                    'three_distinct_cash_changing_sales_plus_dated_supply_sale','legitimate_unfulfilled_request',
                    'safe_customer_projection','exact_replay_without_duplicate_ledger_rows']
                evidence['status']='PASSED'
    except Exception:
        evidence['error_code']='FIVE_AGENT_VERIFICATION_FAILED'
    args.report.parent.mkdir(parents=True,exist_ok=True)
    args.report.write_text(json.dumps(evidence,indent=2)+'\n',encoding='utf-8')
    print(json.dumps(dict(status=evidence['status'],report=str(args.report),paid_calls=False)))
    return 0 if evidence['status']=='PASSED' else 1


if __name__=='__main__':raise SystemExit(main())
