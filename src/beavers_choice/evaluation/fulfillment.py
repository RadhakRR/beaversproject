"""Twenty-request evaluation over the real five-agent text workflow, in a fresh store."""

from collections import Counter
import csv
from datetime import date, datetime, timezone
from decimal import Decimal
import hashlib
import io
import json
from pathlib import Path
import re
from importlib.metadata import version

from pydantic import BaseModel
from beavers_choice.config import Settings
from beavers_choice.domain.models.fulfillment import AGENT_IDS, WorkflowCommand, WorkflowResult
from beavers_choice.domain.models.fulfillment_evaluation import (
    EvaluationCriterion, EvaluationError, EvaluationInputRow, EvaluationResult,
    LineEvaluationEvidence, OfficialEvaluationReport,
)
from beavers_choice.domain.models.quotations import SalesRequest
from beavers_choice.domain.models.settlement import Acceptance, AdvanceCommand, PlanApprovalCommand, SettlementActor
from beavers_choice.domain.services.fulfillment_workspace import operator_workflow_result
from beavers_choice.domain.services.public_response import PublicResponseService
from beavers_choice.domain.services.quotations import POLICY, QuotationService
from beavers_choice.persistence.initialization import DEFAULT_SOURCE, ROOT, initialize_store
from beavers_choice.persistence.repositories.fulfillment_evaluation import FulfillmentEvaluationRepository
from beavers_choice.workflow.fulfillment_entry import open_workflow

OFFICIAL_SOURCE=DEFAULT_SOURCE/'quote_requests_sample.csv'
OFFICIAL_SHA256='a26c58045e1fa947e582bb850359f80a7baa5eeb4f6ecb092b7e413ad33a193d'
OUTPUT_ROOT=ROOT/'data/evaluation/fulfillment'
DECISION_POLICY={
    'version':'EVALUATION-DECISIONS-V1',
    'authority':'Scripted simulation authorized by the evaluation invocation; not a real human or assessor approval',
    'acceptance':'Accept complete, executable, all-or-nothing quoted requests only',
    'approvals':'Approve each required scope only for the exact executable full plan after service validation',
    'supply':'Explicitly advance due events before every valid request; finally advance all remaining accepted commitments',
    'partial_scope':'Never consent to partial fulfillment',
    'clarification':'Record unresolved products, attributes, units or quantities; never invent customer replies',
    'retries':'One exact retry after a typed workflow failure that may follow a committed business action',
    'pricing':'Existing PRICING-V1-PROPOSED, unchanged',
}
MANAGER=SettlementActor('evaluation-scripted-manager',('manager',))
SALES=SettlementActor('evaluation-scripted-sales-and-receipt',('sales_operator','warehouse_operator'))


def _json(value):
    if isinstance(value,BaseModel):return value.model_dump(mode='json')
    if isinstance(value,Decimal):return str(value)
    if isinstance(value,(date,datetime)):return value.isoformat()
    raise TypeError('Unsupported evidence value')


def write_json(path,value):
    path.write_text(json.dumps(value,default=_json,indent=2)+'\n',encoding='utf-8')


def safe_code(error):
    code=getattr(error,'code','EVALUATION_REQUEST_FAILED')
    return code if isinstance(code,str) and re.fullmatch('[A-Z][A-Z0-9_]{0,79}',code) else 'EVALUATION_REQUEST_FAILED'


def load_rows(raw:bytes, *, official=True):
    digest=hashlib.sha256(raw).hexdigest()
    if official and digest!=OFFICIAL_SHA256:raise EvaluationError('OFFICIAL_SOURCE_HASH_MISMATCH')
    try:
        reader=csv.DictReader(io.StringIO(raw.decode('utf-8-sig'),newline=''))
        expected={'job','need_size','event','request','request_date'}
        if set(reader.fieldnames or ())!=expected or len(reader.fieldnames or ())!=5:raise ValueError()
        values=list(reader)
        if len(values)!=20:raise ValueError()
        result=[]
        for index,row in enumerate(values,1):
            parsed=None;error=None
            try:
                if set(row)!=expected or any(v is None or not v.strip() for v in row.values()):raise ValueError()
                parsed=datetime.strptime(row['request_date'],'%m/%d/%y').date()
                if parsed<date(2025,1,1) or len(row['request'])>16000:raise ValueError()
            except (ValueError,TypeError):error='SOURCE_ROW_INVALID'
            preserved={k:row.get(k) for k in expected}
            result.append(EvaluationInputRow(source_row=index,raw_fields=preserved,request_date=parsed,error_code=error))
        return tuple(result),digest
    except (UnicodeError,ValueError,csv.Error,TypeError):
        raise EvaluationError('EVALUATION_SOURCE_INVALID') from None


def csv_cell(value):
    if value is None:return ''
    if isinstance(value,bool):return 'true' if value else 'false'
    if isinstance(value,Decimal):return str(value)  # Numeric signed deltas are not formulas.
    if isinstance(value,(date,datetime)):return value.isoformat()
    if isinstance(value,(tuple,list,dict)):value=json.dumps(value,default=_json,separators=(',',':'))
    text=str(value)
    if text.startswith(('\t','\r','\n')) or text.lstrip().startswith(('=','+','-','@')):return "'"+text
    return text


def write_results_csv(path,rows):
    with path.open('w',encoding='utf-8',newline='') as stream:
        writer=csv.DictWriter(stream,fieldnames=list(EvaluationResult.model_fields),lineterminator='\r\n')
        writer.writeheader()
        for row in rows:writer.writerow({k:csv_cell(v) for k,v in row.model_dump(mode='python').items()})


def feasibility(workflow,rows,run_id,source_hash):
    before=workflow.repository.counts()
    inventory=QuotationService(workflow.repository.settlement.quotations).inventory
    results=[]
    for row in rows:
        if row.error_code:
            results.append(dict(source_row=row.source_row,error_code=row.error_code));continue
        request=SalesRequest(run_id=run_id,request_id=f'REQ-{row.source_row:02d}',source_row=row.source_row,
            source_sha256=source_hash,text=row.raw_fields['request'],request_date=row.request_date)
        plan=inventory.assess(request)
        results.append(dict(source_row=row.source_row,request_date=row.request_date,need_by=plan.need_by,
            all_lines_resolved=all(l.resolution=='RESOLVED' for l in plan.lines),
            initially_executable=not plan.reasons and all(d.outcome in ('AVAILABLE','REPLENISHMENT_REQUIRED') for d in plan.decisions),
            lines=[dict(request_line=l,decision=d) for l,d in zip(plan.lines,plan.decisions)]))
    if workflow.repository.counts()!=before:raise EvaluationError('FEASIBILITY_MUTATED_STORE')
    return dict(method='Independent read-only assessments from the same fresh seed; not sequential fulfillment predictions',
        business_rows_unchanged=True,results=results,
        rows_without_unresolved_lines=sum(r.get('all_lines_resolved',False) for r in results),
        initially_executable_requests=sum(r.get('initially_executable',False) for r in results),
        policies_unchanged=True)


def _build_result(run_id,row,index,source_hash,state,order):
    assessment=state.get('assessment');response=state.get('response')
    if response is None:response=PublicResponseService().render(request_id=f'REQ-{row.source_row:02d}',error_code='EVALUATION_REQUEST_FAILED')
    quote=assessment.quote if assessment else None
    line_evidence=tuple(LineEvaluationEvidence(request_line=l,inventory_decision=d,quotation_line=q)
        for l,d,q in zip(assessment.inventory.lines,assessment.inventory.decisions,quote.lines)) if assessment else ()
    known_lines=len(assessment.inventory.lines) if assessment else None
    full=bool(order and order.status=='COMPLETED_SIMULATED' and order.plan.fully_fulfilled_scope
        and len(order.lines)==known_lines and response.outcome=='COMPLETED_SIMULATED')
    before=state.get('before');after=state.get('after')
    return EvaluationResult(run_id=run_id,request_id=f'REQ-{row.source_row:02d}',source_row=row.source_row,
        execution_index=index,source_sha256=source_hash,source_metadata={k:v for k,v in row.raw_fields.items() if k not in ('request','request_date')},
        request_text=row.raw_fields.get('request') or '',raw_request_date=row.raw_fields.get('request_date'),request_date=row.request_date,
        need_by=assessment.inventory.need_by if assessment else None,decision_policy_version=DECISION_POLICY['version'],
        final_status=response.outcome,fully_fulfilled=full,requested_line_count=known_lines,
        resolved_line_count=sum(l.resolution=='RESOLVED' for l in assessment.inventory.lines) if assessment else None,
        fulfilled_line_count=len(order.lines) if order else 0,customer_response=response,response_as_of=state.get('response_as_of'),
        quote_id=quote.quote_id if quote else None,quote_revision=quote.revision if quote else None,
        quote_complete=quote.complete_order_quote if quote else False,quote_amount=quote.total if quote and quote.complete_order_quote else None,
        priced_subtotal=quote.total if quote and any(l.status=='QUOTABLE' for l in quote.lines) else None,
        sale_amount=order.sale_amount if order else None,purchase_amount=order.purchase_amount if order else None,
        handling_cash_before=before.cash_balance if before else None,handling_cash_after=after.cash_balance if after else None,
        handling_cash_delta=after.cash_balance-before.cash_balance if before and after else None,handling_as_of=after.as_of if after else None,
        settlement_at=order.lines[0].settled_at if order and order.lines else None,
        settlement_cash_before=order.settlement_cash_before if order else None,
        settlement_cash_after=order.settlement_cash_after if order else None,attributable_cash_delta=order.attributable_cash_delta if order else None,
        transaction_ids=order.transaction_ids if order else (),reasons=response.reasons,safe_error_code=state.get('error'),line_evidence=line_evidence)


def run_evaluation(destination:Path, *, source:Path=OFFICIAL_SOURCE,official=True,run_id:str|None=None):
    """Fresh-only, offline, twenty rows. Synthetic test inputs are explicitly labeled."""
    raw=Path(source).read_bytes();rows,source_hash=load_rows(raw,official=official)
    destination=Path(destination).resolve();run_id=run_id or destination.name
    if not re.fullmatch('[A-Za-z0-9][A-Za-z0-9_-]{0,63}',run_id):raise EvaluationError('EVALUATION_RUN_ID_INVALID')
    try:destination.mkdir(parents=True,exist_ok=False)
    except FileExistsError:raise EvaluationError('EVALUATION_RUN_EXISTS') from None
    (destination/'source_snapshot.csv').write_bytes(raw)
    dataset_kind='OFFICIAL_20' if official else 'SYNTHETIC_TEST_20'
    manifest=dict(run_id=run_id,dataset_kind=dataset_kind,execution_status='STARTED',source_sha256=source_hash,
        source_rows=20,source_filename=Path(source).name,decision_policy=DECISION_POLICY,pricing_policy=POLICY,
        execution_mode='OFFLINE_DETERMINISTIC',model_identifier='offline-fulfillment-v1',paid_calls=False,
        started_at_utc=datetime.now(timezone.utc).isoformat())
    code_paths=['src/beavers_choice/evaluation/fulfillment.py','src/beavers_choice/domain/models/fulfillment_evaluation.py',
        'src/beavers_choice/persistence/repositories/fulfillment_evaluation.py','src/beavers_choice/domain/services/request_lines.py',
        'src/beavers_choice/domain/services/quotations.py','src/beavers_choice/domain/services/settlement.py',
        'src/beavers_choice/workflow/fulfillment.py','src/beavers_choice/agents/fulfillment/runtime.py',
        'src/beavers_choice/persistence/repositories/helper_operations.py','src/beavers_choice/persistence/repositories/settlement.py',
        'src/beavers_choice/persistence/repositories/quotations.py','src/beavers_choice/llm/offline_fulfillment.py',
        'src/beavers_choice/workflow/fulfillment_entry.py','src/beavers_choice/domain/models/quotations.py',
        'src/beavers_choice/domain/models/settlement.py','scripts/evaluate_fulfillment.py']
    manifest['implementation_sha256']={p:hashlib.sha256((ROOT/p).read_bytes()).hexdigest() for p in code_paths}
    manifest['installed_versions']={name:version(name) for name in ('smolagents','pydantic','pandas','numpy','SQLAlchemy')}
    write_json(destination/'run_manifest.json',manifest)
    database=destination/'operations.db';seed=initialize_store(database)
    manifest['initialization']=seed.model_dump(mode='json')
    states={r.source_row:{} for r in rows};processing=sorted(rows,key=lambda r:(r.request_date or date.max,r.source_row))
    journal=[];decisions=[];findings=[]
    with open_workflow(database,settings=Settings(llm_enabled=False,_env_file=None)) as workflow:
        evidence_repo=FulfillmentEvaluationRepository(workflow.repository)
        initial_financial=workflow.sales.financial()
        initial=evidence_repo.snapshot(initial_financial.as_of,run_id)
        write_json(destination/'feasibility.json',feasibility(workflow,rows,run_id,source_hash))

        def invoke(command,source_row=None,actor=None):
            result=None
            for attempt in range(1,3):
                try:
                    result=WorkflowResult.model_validate_json(workflow.execute_text(command.model_dump_json(),actor=actor))
                    sanitized=operator_workflow_result(result)
                    journal.append(dict(sequence=len(journal)+1,source_row=source_row,attempt=attempt,
                        actor=actor.actor if actor else None,roles=actor.roles if actor else (),
                        command=command.model_dump(mode='json'),result=sanitized.model_dump(mode='json')))
                except Exception as error:
                    journal.append(dict(sequence=len(journal)+1,source_row=source_row,attempt=attempt,
                        command=command.model_dump(mode='json'),error_code=safe_code(error)))
                    raise EvaluationError(safe_code(error)) from None
                if result.success:return result
                if not result.business_actions_may_have_committed or attempt==2:
                    raise EvaluationError(result.error_code or 'EVALUATION_WORKFLOW_FAILED')
            raise EvaluationError('EVALUATION_WORKFLOW_FAILED')

        def advance(action,when,source_row=None):
            command=WorkflowCommand(action_id=action,operation='ADVANCE',advance=AdvanceCommand(action_id=action,
                business_date=when,confirmation=True))
            result=invoke(command,source_row,SALES)
            decisions.append(dict(source_row=source_row,kind='SCRIPTED_ADVANCE',actor=SALES.actor,
                business_date=when,action_id=action,settled_order_ids=[o.order_id for o in result.advance.settled_orders]))
            return result

        for index,row in enumerate(processing,1):
            state=states[row.source_row];state['index']=index
            try:
                if row.error_code:raise EvaluationError(row.error_code)
                advance(f'BEFORE-{row.source_row:02d}',row.request_date,row.source_row)
                state['before']=workflow.sales.financial()
                request=SalesRequest(run_id=run_id,request_id=f'REQ-{row.source_row:02d}',source_row=row.source_row,
                    source_sha256=source_hash,text=row.raw_fields['request'],request_date=row.request_date)
                result=invoke(WorkflowCommand(action_id=f'QUOTE-{row.source_row:02d}',operation='QUOTE',request=request),row.source_row)
                state.update(assessment=result.assessment,response=result.response,response_as_of=row.request_date.isoformat())
                plan=result.plan
                if plan is not None and plan.fully_fulfilled_scope:
                    base=dict(run_id=run_id,request_id=request.request_id,quote_id=plan.quote_id,
                        quote_revision=plan.quote_revision,quote_hash=plan.quote_hash,plan_hash=plan.plan_hash,
                        business_date=row.request_date,confirmation=True)
                    for scope in plan.required_approvals:
                        action=f'APP-{row.source_row:02d}-{scope}'
                        approved=invoke(WorkflowCommand(action_id=action,operation='APPROVE',
                            approval=PlanApprovalCommand(**base,action_id=action,scope=scope,approved=True)),row.source_row,MANAGER)
                        decisions.append(dict(source_row=row.source_row,kind='SCRIPTED_APPROVAL',actor=MANAGER.actor,
                            action_id=action,scope=scope,plan_hash=plan.plan_hash,approval_id=approved.approval.approval_id))
                    action=f'ACCEPT-{row.source_row:02d}'
                    accepted=invoke(WorkflowCommand(action_id=action,operation='ACCEPT',
                        acceptance=Acceptance(**base,action_id=action)),row.source_row,SALES)
                    state.update(response=accepted.response,order_id=accepted.fulfillment.order_id)
                    decisions.append(dict(source_row=row.source_row,kind='SCRIPTED_FULL_ACCEPTANCE',actor=SALES.actor,
                        action_id=action,quote_id=plan.quote_id,quote_revision=plan.quote_revision,quote_hash=plan.quote_hash,plan_hash=plan.plan_hash))
            except Exception as error:
                state['error']=safe_code(error)
                state['response']=PublicResponseService().render(request_id=f'REQ-{row.source_row:02d}',error_code=state['error'])
            finally:
                try:state['after']=workflow.sales.financial()
                except Exception:state['error']=state.get('error') or 'FINANCIAL_EVIDENCE_UNAVAILABLE'

        final_date=date.fromisoformat(workflow.repository.business_date())
        pending=evidence_repo.snapshot(workflow.sales.financial().as_of,run_id)['orders']
        final_date=max([final_date]+[o.plan.due_date for o in pending if o.status in ('AWAITING_SUPPLY','READY_TO_SETTLE')])
        try:advance('FINAL-ADVANCE',final_date)
        except Exception as error:findings.append(safe_code(error))
        for row in rows:
            state=states[row.source_row]
            try:
                _,assessment,order,_=workflow.repository.workspace_request(run_id,f'REQ-{row.source_row:02d}')
                if assessment is not None:state['assessment']=assessment
                if order is not None:
                    action=f'FINAL-STATUS-{row.source_row:02d}'
                    result=invoke(WorkflowCommand(action_id=action,operation='STATUS',run_id=run_id,
                        request_id=order.request_id,order_id=order.order_id),row.source_row)
                    state['response']=result.response;state['response_as_of']=final_date.isoformat()
            except Exception as error:
                if state.get('order_id'):state['error']=safe_code(error)
        final_financial=workflow.sales.financial()
        final=evidence_repo.snapshot(final_financial.as_of,run_id)
        results=[_build_result(run_id,r,states[r.source_row]['index'],source_hash,states[r.source_row],
            next((o for o in final['orders'] if o.request_id==f'REQ-{r.source_row:02d}'),None)) for r in rows]
        reconciliation=evidence_repo.reconcile(initial,final,results)
        reconciliation['checks']['source_unchanged']=hashlib.sha256(Path(source).read_bytes()).hexdigest()==source_hash
        manifest['starter_source_hashes_after']={s.filename:hashlib.sha256((DEFAULT_SOURCE/s.filename).read_bytes()).hexdigest() for s in seed.sources}
        reconciliation['checks']['starter_sources_unchanged']=manifest['starter_source_hashes_after']=={s.filename:s.sha256 for s in seed.sources}
        reconciliation['checks']['twenty_unique_results']=len(results)==20 and len({r.source_row for r in results})==20
        reconciliation['checks']['no_unsettled_accepted_orders']=not any(o.status in ('AWAITING_SUPPLY','READY_TO_SETTLE') for o in final['orders'])
        integrity=all(reconciliation['checks'].values())
        complete=sum(r.fully_fulfilled and r.request_id in reconciliation['verified_completed_request_ids'] for r in results)
        cash_count=len(reconciliation['verified_cash_changing_request_ids'])
        unfulfilled=sum(r.final_status in ('DECLINED','NEEDS_CLARIFICATION') for r in results)
        criteria=tuple(EvaluationCriterion(criterion=name,required=required,actual=actual,met=actual>=required) for name,required,actual in (
            ('official_result_rows' if official else 'synthetic_result_rows',20,len(results)),('completed_full_requests',3,complete),
            ('transaction_supported_cash_changing_requests',3,cash_count),('legitimate_unfulfilled_requests',1,unfulfilled)))
        if complete<3:findings.append('Fewer than three fully settled requests; catalog/attribute/unit evidence and delivery feasibility require review.')
        if cash_count<3:findings.append('Fewer than three distinct transaction-supported nonzero cash effects; no transactions were fabricated to satisfy the threshold.')
        if not integrity:findings.append('Evidence reconciliation failed; do not claim assessment compliance.')
        agents=sorted({t['agent_id'] for record in journal if 'result' in record for t in record['result']['agent_trace']})
        helpers=sorted({name for record in journal if 'result' in record for name in record['result']['helper_call_names']})
        errors=sum(r.final_status=='ERROR' or r.safe_error_code is not None for r in results)
        report=OfficialEvaluationReport(run_id=run_id,dataset_kind=dataset_kind,
            execution_status='COMPLETED_WITH_ERRORS' if errors or not integrity or any('error_code' in j for j in journal) else 'COMPLETED',
            assessment_status='MET' if integrity and not errors and all(c.met for c in criteria) else 'NOT_MET',
            evidence_integrity='PASSED' if integrity else 'FAILED',source_sha256=source_hash,source_rows=20,result_rows=len(results),
            completed_requests=complete,partial_requests=sum(r.final_status=='PARTIAL_SIMULATED' for r in results),
            cash_changing_requests=cash_count,legitimately_unfulfilled_requests=unfulfilled,error_requests=errors,
            outcome_counts=dict(Counter(r.final_status for r in results)),criteria=criteria,initial_cash=initial_financial.cash_balance,
            final_cash=final_financial.cash_balance,new_sales_revenue=reconciliation['new_sales_revenue'],new_purchase_cost=reconciliation['new_purchase_cost'],
            final_settlement_date=final_date,observed_agent_ids=tuple(agents),observed_helper_names=tuple(helpers),
            decision_policy_version=DECISION_POLICY['version'],findings=tuple(findings))
        write_json(destination/'results.json',results)
        write_results_csv(destination/'test_results.csv',results)
        write_json(destination/'decisions.json',dict(policy=DECISION_POLICY,decisions=decisions))
        write_json(destination/'financial_report.json',dict(initial=initial_financial,final=final_financial,reconciliation=reconciliation))
        write_json(destination/'ledger-evidence.json',dict(initial=initial,final=final))
        with (destination/'workflow_results.jsonl').open('w',encoding='utf-8') as stream:
            for record in journal:stream.write(json.dumps(record,default=_json)+'\n')
        write_json(destination/'summary.json',report)
    manifest.update(execution_status=report.execution_status,assessment_status=report.assessment_status,
        completed_at_utc=datetime.now(timezone.utc).isoformat(),final_settlement_date=report.final_settlement_date,
        artifact_sha256={p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in destination.iterdir()
            if p.is_file() and p.suffix in ('.json','.jsonl','.csv') and p.name!='run_manifest.json'})
    write_json(destination/'run_manifest.json',manifest)
    return report
