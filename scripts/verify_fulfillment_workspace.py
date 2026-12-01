"""Offline real-server HTTP/restart proof for the isolated UI backend; no official evaluation."""

import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
import time

import httpx
from beavers_choice.domain.models.fulfillment import WorkflowCommand
from beavers_choice.domain.models.quotations import SalesRequest
from beavers_choice.domain.models.settlement import Acceptance
from beavers_choice.persistence.initialization import initialize_store
from beavers_choice.ui.fulfillment_client import FulfillmentClient


@contextmanager
def server(database,legacy,journal,port):
    env=os.environ.copy()
    env.update(LLM_ENABLED='false',FULFILLMENT_LLM_ENABLED='false',APPLICATION_PROFILE='legacy',
        FULFILLMENT_DATABASE_URL='sqlite:///'+database.as_posix(),DATABASE_URL='sqlite:///'+legacy.as_posix(),
        WORKFLOW_DB_URL='sqlite:///'+journal.as_posix(),PYTHONDONTWRITEBYTECODE='1')
    process=subprocess.Popen([sys.executable,'-B','-m','uvicorn','beavers_choice.api.app:create_app','--factory',
        '--host','127.0.0.1','--port',str(port),'--log-level','critical','--no-access-log'],env=env,
        stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name=='nt' else 0)
    origin=f'http://127.0.0.1:{port}'
    try:
        deadline=time.monotonic()+25
        with httpx.Client(trust_env=False,timeout=.5) as client:
            while time.monotonic()<deadline:
                if process.poll() is not None:raise RuntimeError('SERVER_START_FAILED')
                try:
                    if client.get(origin+'/api/health').status_code==200:break
                except httpx.HTTPError:pass
                time.sleep(.1)
            else:raise RuntimeError('SERVER_START_TIMEOUT')
        yield origin
    finally:
        process.terminate()
        try:process.wait(timeout=10)
        except subprocess.TimeoutExpired:process.kill();process.wait(timeout=5)
        deadline=time.monotonic()+3
        while time.monotonic()<deadline:
            try:
                with socket.create_connection(('127.0.0.1',port),timeout=.2):pass
            except OSError:break
            time.sleep(.1)
        else:raise RuntimeError('SERVER_LISTENER_DID_NOT_CLOSE')


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--report',type=Path,default=Path('docs/fulfillment-ui-validation.json'))
    args=parser.parse_args()
    evidence=dict(step=8,status='FAILED',mode='offline',paid_calls=False,
        scope='Synthetic disposable HTTP server/restart proof; no official evaluation',examples={})
    try:
        with TemporaryDirectory(prefix='beavers-workspace-http-') as directory:
            root=Path(directory);database=root/'fulfillment.db';legacy=root/'legacy.db';journal=root/'journal.db'
            initialize_store(database)
            with socket.socket() as reserved:
                reserved.bind(('127.0.0.1',0));port=reserved.getsockname()[1]
            run='SYNTHETIC-STEP8'
            with server(database,legacy,journal,port) as origin:
                public=FulfillmentClient(origin,run)
                operator=FulfillmentClient(origin,run,actor='synthetic-operator',roles=('sales_operator',))
                request=SalesRequest(run_id=run,request_id='REQ-1',source_row=1,source_sha256='8'*64,
                    request_date='2025-04-01',text='Please quote 100 sheets of A4 paper and 200 sheets of Cardstock by April 15, 2025.')
                prepared=public.execute(WorkflowCommand(action_id='HTTP-QUOTE',operation='QUOTE',request=request))
                assert prepared.success and str(prepared.response.total)=='43.75'
                before=operator.request_view(request.request_id,operator=True)
                assert len({t.agent_id for t in before.agent_trace})==5
                acceptance=Acceptance(**prepared.offer.stage.model_dump(),action_id='HTTP-ACCEPT',
                    plan_hash=prepared.offer.plan_hash,confirmation=True)
                command=WorkflowCommand(action_id='HTTP-ACCEPT',operation='ACCEPT',acceptance=acceptance)
                sale=operator.execute(command,operator=True)
                assert sale.success and sale.fulfillment.status=='COMPLETED_SIMULATED'
                assert sale.fulfillment.transaction_ids==(20,21) and str(sale.financial.cash_balance)=='45103.45'
                assert sale.assessment.quote.historical_context==()
                view=public.request_view(request.request_id)
                assert 'cash_balance' not in view.model_dump_json() and 'purchase_cost' not in view.model_dump_json()
                with httpx.Client(base_url=origin,trust_env=False) as client:
                    info=client.get('/api/fulfillment/info').json()
                    assert info['execution_mode']=='offline'
                    assert client.get('/api/fulfillment/operator/financial').status_code==422
                    assert client.get('/api/fulfillment/runs/'+run,headers={'X-Fulfillment-Run':'OTHER'}).status_code==403
                evidence['examples']={
                    'FulfillmentInfo':info,'InitializeWorkspace':{'confirmation':True},'WorkspaceInitialized':{'status':'REOPENED'},
                    'PublicOffer':prepared.offer.model_dump(mode='json'),'PublicWorkflowResponse':prepared.model_dump(mode='json'),
                    'RequestSummary':public.run().requests[0].model_dump(mode='json'),
                    'FulfillmentRunView':public.run().model_dump(mode='json'),'PublicRequestView':view.model_dump(mode='json'),
                    'OperatorRequestView':before.model_dump(mode='json')}
                evidence['actual_agent_trace']=[t.model_dump(mode='json') for t in before.agent_trace]
                evidence['public_customer_response']=view.response.model_dump(mode='json')
                evidence['settled_transaction_ids']=list(sale.fulfillment.transaction_ids)
                evidence['cash_after']=str(sale.financial.cash_balance)
            with server(database,legacy,journal,port) as origin:
                operator=FulfillmentClient(origin,run,actor='synthetic-operator',roles=('sales_operator',))
                replay=operator.execute(command,operator=True)
                assert replay.request_replayed and replay.fulfillment.transaction_ids==sale.fulfillment.transaction_ids
                assert replay.financial.cash_balance==sale.financial.cash_balance
                evidence['api_restart_exact_replay']=True
            assert not legacy.exists() and not journal.exists()
            evidence['legacy_databases_never_opened']=True
            evidence['listener_closed_between_processes_and_after_stop']=True
            evidence['checks']=['real_uvicorn_HTTP_process','five_actual_agents_in_quote_trace',
                'public_projection_excludes_finance_and_history','operator_role_and_run_scope_required',
                'explicit_acceptance_posts_two_verified_sales','API_restart_exact_replay_without_duplicate_sale',
                'separate_unseeded_legacy_stores_never_opened']
            evidence['status']='PASSED'
    except Exception:
        evidence['error_code']='FULFILLMENT_UI_VERIFICATION_FAILED'
    args.report.parent.mkdir(parents=True,exist_ok=True)
    args.report.write_text(json.dumps(evidence,indent=2)+'\n',encoding='utf-8')
    print(json.dumps(dict(status=evidence['status'],report=str(args.report),paid_calls=False)))
    return 0 if evidence['status']=='PASSED' else 1


if __name__=='__main__':raise SystemExit(main())
