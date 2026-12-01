"""Evaluation correctness: real official failures, synthetic positive controls, isolation and evidence."""

import csv
from datetime import date
from decimal import Decimal
import hashlib
import io
import json
from pathlib import Path

import pytest

from beavers_choice.domain.models.fulfillment_evaluation import EvaluationError, EvaluationResult
from beavers_choice.evaluation.fulfillment import (
    OFFICIAL_SOURCE, OFFICIAL_SHA256, csv_cell, load_rows, run_evaluation,
)


def read(path):return json.loads(path.read_text(encoding='utf-8'))


@pytest.fixture(scope='module')
def offline_guard():
    with pytest.MonkeyPatch.context() as patch:
        def forbidden(*a,**kw):raise AssertionError('PAID_PROVIDER_CONSTRUCTED')
        patch.setattr('beavers_choice.workflow.fulfillment.create_model',forbidden)
        yield


@pytest.fixture(scope='module')
def official_run(tmp_path_factory,offline_guard):
    destination=tmp_path_factory.mktemp('official-parent')/'official-run'
    report=run_evaluation(destination)
    return destination,report


def synthetic_source(path,*,invalid=False,unsorted=False):
    values=[]
    for i in range(1,21):
        text=f'Please quote 10 balloons by May 15, 2025.'
        if i in (1,2,3,6):text='Please quote 10 sheets of A4 paper by April 15, 2025.'
        if i==4:text='Please quote 400 sheets of A4 paper by April 15, 2025.'
        values.append(dict(job='synthetic operator',need_size='small',event='fixture',request=text,
            request_date=f'04/{i:02d}/25'))
    if invalid:values[6]['request_date']='not-a-date'
    if unsorted:values[0],values[2]=values[2],values[0]
    with path.open('w',encoding='utf-8',newline='') as f:
        writer=csv.DictWriter(f,fieldnames=list(values[0]));writer.writeheader();writer.writerows(values)
    return path


@pytest.fixture(scope='module')
def positive_run(tmp_path_factory,offline_guard):
    parent=tmp_path_factory.mktemp('synthetic-parent')
    source=synthetic_source(parent/'test-input.csv')
    destination=parent/'positive-control'
    return destination,run_evaluation(destination,source=source,official=False)


def test_official_source_is_exact_and_not_replaced_with_generated_samples():
    raw=OFFICIAL_SOURCE.read_bytes();rows,digest=load_rows(raw)
    assert digest==OFFICIAL_SHA256 and len(rows)==20
    assert rows[2].raw_fields['job']=='school board resouorce manager'
    assert '\n\n' in rows[0].raw_fields['request']
    with pytest.raises(EvaluationError,match='OFFICIAL_SOURCE_HASH_MISMATCH'):load_rows(raw+b'\n')


def test_all_twenty_official_results_and_unmet_thresholds_are_honest(official_run):
    folder,report=official_run
    assert report.execution_status=='COMPLETED' and report.evidence_integrity=='PASSED'
    assert report.assessment_status=='NOT_MET' and report.completed_requests==0 and report.cash_changing_requests==0
    assert report.outcome_counts=={'NEEDS_CLARIFICATION':17,'DECLINED':3}
    results=read(folder/'results.json')
    assert [r['source_row'] for r in results]==list(range(1,21))
    assert sum(r['requested_line_count'] for r in results)==60
    assert all(not r['fully_fulfilled'] and not r['transaction_ids'] for r in results)
    assert all(r['sale_amount'] is None and r['settlement_cash_before'] is None for r in results)
    assert all(r['handling_cash_before']=='45059.70' and r['handling_cash_after']=='45059.70' for r in results)


def test_original_text_dates_and_metadata_survive_json_and_csv(official_run):
    folder,_=official_run
    source=list(csv.DictReader(io.StringIO(OFFICIAL_SOURCE.read_bytes().decode(),newline='')))
    assert (folder/'source_snapshot.csv').read_bytes()==OFFICIAL_SOURCE.read_bytes()
    results=read(folder/'results.json')
    with (folder/'test_results.csv').open(encoding='utf-8',newline='') as f:exported=list(csv.DictReader(f))
    assert len(exported)==20
    for original,result,row in zip(source,results,exported):
        assert result['request_text']==row['request_text']==original['request']
        assert result['raw_request_date']==original['request_date']
        assert result['source_metadata']=={k:original[k] for k in ('job','need_size','event')}
        EvaluationResult.model_validate(result)


def test_preflight_does_not_write_orders_quotes_or_transactions(official_run):
    folder,_=official_run;preflight=read(folder/'feasibility.json')
    assert preflight['business_rows_unchanged'] and preflight['rows_without_unresolved_lines']==1
    assert preflight['initially_executable_requests']==0
    row13=preflight['results'][12]
    assert row13['all_lines_resolved'] and row13['lines'][0]['decision']['outcome']=='DECLINED'
    assert row13['lines'][0]['decision']['supplier_eta']=='2025-04-12' and row13['need_by']=='2025-04-10'


def test_official_evidence_reconciles_and_never_counts_initial_funding_as_revenue(official_run):
    folder,report=official_run
    assert report.initial_cash==report.final_cash==Decimal('45059.70')
    assert report.new_sales_revenue==report.new_purchase_cost==Decimal('0.00')
    ledger=read(folder/'ledger-evidence.json')
    assert len(ledger['initial']['transactions'])==len(ledger['final']['transactions'])==19
    assert not ledger['final']['orders']
    assert all(read(folder/'financial_report.json')['reconciliation']['checks'].values())
    assert len(report.observed_agent_ids)==5 and 'create_transaction' not in report.observed_helper_names
    assert len(report.observed_helper_names)==6


def test_policy_is_disclosed_without_fabricating_human_approvals(official_run):
    folder,report=official_run
    decisions=read(folder/'decisions.json')
    assert decisions['policy']['version']=='EVALUATION-DECISIONS-V1'
    assert decisions['policy']['partial_scope']=='Never consent to partial fulfillment'
    assert not any(d['kind']=='SCRIPTED_APPROVAL' for d in decisions['decisions'])
    assert all(d['actor'].startswith('evaluation-scripted-') for d in decisions['decisions'])
    assert report.final_settlement_date==date(2025,4,17)


def test_manifest_hashes_all_exported_evidence(official_run):
    folder,_=official_run;manifest=read(folder/'run_manifest.json')
    assert manifest['dataset_kind']=='OFFICIAL_20' and not manifest['paid_calls']
    assert manifest['source_sha256']==OFFICIAL_SHA256
    for name,digest in manifest['artifact_sha256'].items():assert hashlib.sha256((folder/name).read_bytes()).hexdigest()==digest


def test_synthetic_control_measures_real_sales_and_is_not_official(positive_run):
    folder,report=positive_run
    assert report.dataset_kind=='SYNTHETIC_TEST_20' and report.assessment_status=='MET'
    assert report.completed_requests==report.cash_changing_requests==5
    assert report.final_cash==Decimal('45078.82')
    assert report.new_sales_revenue==Decimal('27.52') and report.new_purchase_cost==Decimal('8.40')
    assert len(report.observed_helper_names)==7
    data=read(folder/'results.json')
    assert data[3]['handling_cash_before']==data[3]['handling_cash_after']=='45061.59'
    assert data[3]['settlement_at'].startswith('2025-04-08')
    assert data[3]['settlement_cash_before']=='45061.72' and data[3]['settlement_cash_after']=='45078.82'
    assert data[5]['attributable_cash_delta']=='0.13'
    assert all(read(folder/'financial_report.json')['reconciliation']['checks'].values())


def test_deadlines_ownership_approvals_and_transactions_are_linked(positive_run):
    folder,_=positive_run
    ledger=read(folder/'ledger-evidence.json')['final']
    assert len(ledger['transactions'])==26 and len(ledger['orders'])==5
    assert all(o['plan']['due_date']<=o['plan']['need_by'] and o['status']=='COMPLETED_SIMULATED' for o in ledger['orders'])
    decisions=read(folder/'decisions.json')['decisions']
    assert sum(d['kind']=='SCRIPTED_APPROVAL' for d in decisions)==2
    assert sum(d['kind']=='SCRIPTED_FULL_ACCEPTANCE' for d in decisions)==5
    assert not any(o['supply_commitments'] and any(c['status']!='RECEIVED_SIMULATED' for c in o['supply_commitments']) for o in ledger['orders'])


def test_refuses_existing_output_and_invalid_run_ids_without_overwrite(official_run,tmp_path):
    folder,_=official_run
    before=hashlib.sha256((folder/'test_results.csv').read_bytes()).hexdigest()
    with pytest.raises(EvaluationError,match='EVALUATION_RUN_EXISTS'):run_evaluation(folder)
    assert hashlib.sha256((folder/'test_results.csv').read_bytes()).hexdigest()==before
    with pytest.raises(EvaluationError,match='EVALUATION_RUN_ID_INVALID'):run_evaluation(tmp_path/'bad',run_id='../escape')
    assert not (tmp_path/'bad').exists()


@pytest.mark.parametrize('cell',["=1+1",'+SUM(A1:A2)','-cmd','@SUM(A1:A2)','\t=1',' \n=1'])
def test_csv_formula_escaping_preserves_numeric_negative_deltas(cell):
    assert csv_cell(cell)=="'"+cell
    assert csv_cell(Decimal('-1.25'))=='-1.25' and csv_cell(None)==''


def test_invalid_row_is_retained_and_execution_order_is_stable(tmp_path,offline_guard):
    source=synthetic_source(tmp_path/'source.csv',invalid=True,unsorted=True)
    folder=tmp_path/'ordered'
    report=run_evaluation(folder,source=source,official=False)
    results=read(folder/'results.json')
    assert report.execution_status=='COMPLETED_WITH_ERRORS' and report.assessment_status=='NOT_MET'
    assert len(results)==20 and results[6]['final_status']=='ERROR' and results[6]['safe_error_code']=='SOURCE_ROW_INVALID'
    assert results[2]['execution_index']==1 and results[0]['execution_index']==3
    assert results[6]['execution_index']==20


def test_request_failure_remains_row_and_raw_exception_is_not_exported(tmp_path,monkeypatch,offline_guard):
    source=synthetic_source(tmp_path/'source.csv');folder=tmp_path/'failed-case'
    from beavers_choice.workflow.fulfillment import FulfillmentWorkflow
    original=FulfillmentWorkflow.execute_text
    def injected(self,text,**kwargs):
        command=json.loads(text)
        if command['operation']=='QUOTE' and command['request']['source_row']==7:raise RuntimeError('PRIVATE_KEY_SQL_EXCEPTION')
        return original(self,text,**kwargs)
    monkeypatch.setattr(FulfillmentWorkflow,'execute_text',injected)
    report=run_evaluation(folder,source=source,official=False)
    assert report.result_rows==20 and report.error_requests==1 and report.assessment_status=='NOT_MET'
    result=read(folder/'results.json')[6]
    assert result['final_status']=='ERROR' and result['safe_error_code']=='EVALUATION_REQUEST_FAILED'
    assert 'PRIVATE_KEY_SQL_EXCEPTION' not in (folder/'workflow_results.jsonl').read_text()


def test_offline_evaluation_executes_bounded_agents_without_provider(official_run,positive_run):
    for folder,report in (official_run,positive_run):
        records=[json.loads(line) for line in (folder/'workflow_results.jsonl').read_text().splitlines()]
        assert report.paid_calls is False and report.live_provider=='UNVERIFIED'
        assert all(r['result']['mode']=='offline' and r['result']['model_id']=='offline-fulfillment-v1' for r in records)
        assert all(t['model_calls']<=len(t['tool_names'])+1 for r in records for t in r['result']['agent_trace'])


@pytest.mark.parametrize('kind',['wrong_count','wrong_header','invalid_encoding'])
def test_malformed_dataset_is_rejected_before_execution(tmp_path,kind):
    raw=synthetic_source(tmp_path/'source.csv').read_bytes()
    if kind=='wrong_count':raw=b'\n'.join(raw.splitlines()[:-1])+b'\n'
    elif kind=='wrong_header':raw=raw.replace(b'need_size',b'unexpected',1)
    else:raw=b'\xff'+raw
    with pytest.raises(EvaluationError,match='EVALUATION_SOURCE_INVALID'):load_rows(raw,official=False)


@pytest.mark.parametrize('tamper',['missing_transaction','false_cash_delta'])
def test_audit_does_not_credit_unverified_sales_or_cash(positive_run,tamper):
    from beavers_choice.domain.models.settlement import FulfillmentResult
    from beavers_choice.persistence.repositories.fulfillment_evaluation import FulfillmentEvaluationRepository
    folder,_=positive_run
    ledger=read(folder/'ledger-evidence.json');initial,final=ledger['initial'],ledger['final']
    final['orders']=[FulfillmentResult.model_validate(o) for o in final['orders']]
    results=[EvaluationResult.model_validate(r) for r in read(folder/'results.json')]
    if tamper=='missing_transaction':final['transactions']=[r for r in final['transactions'] if r['transaction_id']!=20]
    else:results[0]=results[0].model_copy(update={'attributable_cash_delta':Decimal('99.99')})
    audit=FulfillmentEvaluationRepository.reconcile(initial,final,results)
    assert not all(audit['checks'].values())
    assert results[0].request_id not in audit['verified_cash_changing_request_ids']


def test_cli_exit_code_and_summary_do_not_misrepresent_unmet_criteria(tmp_path,capsys,offline_guard):
    import importlib.util
    spec=importlib.util.spec_from_file_location('evaluation_cli',Path('scripts/evaluate_fulfillment.py'))
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    code=module.main(['--run-id','cli-official'],output_root=tmp_path)
    assert code==2
    output=json.loads(capsys.readouterr().out)
    assert output['execution_status']=='COMPLETED' and output['assessment_status']=='NOT_MET'
    assert output['rows']==20 and not output['paid_calls']
