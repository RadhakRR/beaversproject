"""Isolated HTTP/Streamlit integration with real offline five-agent workflows."""
from datetime import date
import hashlib
import json
from pathlib import Path
import shutil
import contextlib
import sqlite3
import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from streamlit.testing.v1 import AppTest
from beavers_choice.api.app import create_app
from beavers_choice.config import Settings
from beavers_choice.domain.models.fulfillment import WorkflowCommand
from beavers_choice.domain.models.quotations import SalesRequest
from beavers_choice.persistence.initialization import initialize_store
from beavers_choice.ui.client import ApiClient
from beavers_choice.ui.fulfillment_client import FulfillmentClient
ROOT = Path(__file__).resolve().parents[2]
SCRIPT = str(ROOT / 'scripts/streamlit_app.py')
RUN = 'UI-RUN'
HEADERS = {'X-Fulfillment-Run': RUN}
OP = {**HEADERS, 'X-Fulfillment-Actor': 'local-operator', 'X-Fulfillment-Roles': 'sales_operator,warehouse_operator'}

@pytest.fixture(scope='module')
def template(tmp_path_factory):
    p = tmp_path_factory.mktemp('workspace-source') / 'operations.db'
    initialize_store(p)
    return p

@pytest.fixture
def backend(template, tmp_path, monkeypatch):
    path = tmp_path / 'fulfillment.db'
    shutil.copy2(template, path)
    settings = Settings(_env_file=None, llm_enabled=False, fulfillment_database_url='sqlite:///' + path.as_posix(), database_url='sqlite:///' + (tmp_path / 'unseeded-legacy.db').as_posix(), workflow_db_url='sqlite:///' + (tmp_path / 'unseeded-journal.db').as_posix())

    def no_model(*a, **kw):
        raise AssertionError('Offline workspace constructed a provider')
    monkeypatch.setattr('beavers_choice.workflow.fulfillment.create_model', no_model)
    with TestClient(create_app(settings)) as client:
        yield (client, path, settings)

def quote_command(index=1, quantity=100, text=None, **extra):
    return WorkflowCommand(action_id=f'QUOTE-{index}', operation='QUOTE', request=SalesRequest(run_id=RUN, request_id=f'REQ-{index}', source_row=index, source_sha256='8' * 64, request_date='2025-04-01', text=text or f'Please quote {quantity} sheets of A4 paper by April 15, 2025.', **extra)).model_dump(mode='json')

def post(client, body, *, operator=False, roles=None):
    headers = OP if operator else HEADERS
    if roles:
        headers = {**OP, 'X-Fulfillment-Roles': roles}
    return client.post('/api/fulfillment/' + ('operator/' if operator else '') + f'runs/{RUN}/commands', headers=headers, json=body)

def accept_body(offer, action='ACCEPT-1'):
    return dict(action_id=action, operation='ACCEPT', acceptance={**offer['stage'], 'action_id': action, 'plan_hash': offer['plan_hash'], 'confirmation': True})

def test_public_quote_projection_and_operator_view_are_separate(backend):
    client, path, settings = backend
    response = post(client, quote_command(text='Please quote 100 sheets of A4 paper and 200 sheets of Cardstock by April 15, 2025.'))
    assert response.status_code == 200, response.text
    body = response.json()
    assert body['success'] and body['response']['total'] == '43.75'
    assert len(body['response']['public_lines']) == 2 and body['offer']
    for forbidden in ('cash_balance', 'purchase_cost', 'historical_context', '45059.70', 'quote_explanation'):
        assert forbidden not in response.text
    public = client.get(f'/api/fulfillment/runs/{RUN}/requests/REQ-1', headers=HEADERS)
    assert public.status_code == 200 and 'financial' not in public.json()
    operator = client.get(f'/api/fulfillment/operator/runs/{RUN}/requests/REQ-1', headers=OP)
    assert operator.status_code == 200, operator.text
    assert operator.json()['financial']['cash_balance'] == '45059.70'
    assert {t['agent_id'] for t in operator.json()['agent_trace']} == {'orchestrator', 'inventory_supply', 'quotation', 'sales_finance', 'communication'}
    assert not Path(settings.database_url.removeprefix('sqlite:///')).exists()

def test_acceptance_actual_effects_and_exact_http_replay(backend):
    client, path, _ = backend
    offer = post(client, quote_command()).json()['offer']
    body = accept_body(offer)
    blocked = post(client, body)
    assert blocked.status_code == 403
    accepted = post(client, body, operator=True)
    assert accepted.status_code == 200, accepted.text
    data = accepted.json()
    assert data['success'] and data['fulfillment']['transaction_ids'] == [20]
    assert data['financial']['cash_balance'] == '45065.95'
    assert data['assessment']['quote']['historical_context'] == []
    assert post(client, body, operator=True).json()['request_replayed']
    with contextlib.closing(sqlite3.connect(path)) as c, c:
        assert c.execute('SELECT count(*) FROM transactions').fetchone()[0] == 20

@pytest.mark.parametrize('case', ['missing_role', 'wrong_run_header', 'wrong_body_run', 'legacy_headers', 'cross_run_view'])
def test_scope_and_operator_failures_do_not_expose_data(backend, case):
    client, path, _ = backend
    assert post(client, quote_command()).json()['success']
    if case == 'missing_role':
        r = client.get('/api/fulfillment/operator/financial', headers=HEADERS)
    elif case == 'wrong_run_header':
        r = client.get(f'/api/fulfillment/runs/{RUN}', headers={'X-Fulfillment-Run': 'OTHER'})
    elif case == 'wrong_body_run':
        body = quote_command(2)
        body['request']['run_id'] = 'OTHER'
        r = post(client, body)
    elif case == 'legacy_headers':
        r = client.get(f'/api/fulfillment/runs/{RUN}', headers={**HEADERS, 'X-Customer-ID': 'CA-C001', 'X-Session-ID': 'OLD'})
    else:
        r = client.get('/api/fulfillment/runs/OTHER/requests/REQ-1', headers={'X-Fulfillment-Run': 'OTHER'})
    assert r.status_code in (403, 404, 422)
    assert '45059.70' not in r.text and 'historical_context' not in r.text
    with contextlib.closing(sqlite3.connect(path)) as c, c:
        assert c.execute('SELECT count(*) FROM transactions').fetchone()[0] == 19

def test_pending_supply_approval_and_global_advance(backend):
    client, _, _ = backend
    offer = post(client, quote_command(quantity=400)).json()['offer']
    assert offer['required_approvals'] == ['PURCHASE']
    approval = {**accept_body(offer, 'APP-1')['acceptance'], 'scope': 'PURCHASE', 'approved': True}
    result = post(client, dict(action_id='APP-1', operation='APPROVE', approval=approval), operator=True, roles='manager')
    assert result.json()['success'], result.text
    assert post(client, accept_body(offer), operator=True).json()['fulfillment']['status'] == 'AWAITING_SUPPLY'
    body = dict(action_id='ADV-1', operation='ADVANCE', advance=dict(action_id='ADV-1', business_date='2025-04-05', confirmation=True))
    assert post(client, body, operator=True).json()['advance']['settled_orders'][0]['status'] == 'COMPLETED_SIMULATED'
    current = client.get(f'/api/fulfillment/runs/{RUN}/requests/REQ-1', headers=HEADERS).json()
    assert current['response']['outcome'] == 'COMPLETED_SIMULATED' and current['offer'] is None

def test_explicit_partial_scope_is_revalidated_and_not_counted_full(backend):
    client, _, _ = backend
    assert post(client, quote_command(text='Please quote 400 sheets of A4 paper and 100 balloons by April 15, 2025.', fulfillment_policy='EXPLICIT_PARTIAL')).json()['success']
    path = f'/api/fulfillment/operator/runs/{RUN}/requests/REQ-1'
    params = {'line_ids': 'LINE-1', 'business_date': '2025-04-01'}
    view = client.get(path, headers=OP, params=params).json()
    offer = view['public']['offer']
    assert offer['stage']['partial_consent']
    assert view['public']['response']['public_lines'][1]['outcome'] == 'EXCLUDED'
    approval = {**accept_body(offer, 'PART-APP')['acceptance'], 'scope': 'PURCHASE', 'approved': True}
    assert post(client, dict(action_id='PART-APP', operation='APPROVE', approval=approval), operator=True, roles='manager').json()['success']
    assert client.get(path, headers=OP, params=params).json()['approvals'][0]['approved']
    assert post(client, accept_body(offer), operator=True).json()['success']

def test_health_info_and_docs_never_initialize_or_invoke_models(tmp_path):
    path = tmp_path / 'missing.db'
    settings = Settings(_env_file=None, llm_enabled=True, fulfillment_database_url='sqlite:///' + path.as_posix())
    with TestClient(create_app(settings)) as client:
        assert client.get('/api/health').status_code == 200
        assert client.get('/docs').status_code == 200
        data = client.get('/api/fulfillment/info').json()
        assert data['default_workspace'] == 'fulfillment' and data['execution_mode'] == 'offline' and (not data['store_exists'])
        assert not path.exists()

def test_explicit_setup_requires_confirmation_and_never_reseeds(tmp_path):
    path = tmp_path / 'new.db'
    settings = Settings(_env_file=None, llm_enabled=False, fulfillment_database_url='sqlite:///' + path.as_posix())
    with TestClient(create_app(settings)) as client:
        assert client.post('/api/fulfillment/initialize', json={'confirmation': True}).status_code == 422
        assert client.post('/api/fulfillment/initialize', headers=OP, json={'confirmation': 1}).status_code == 422
        assert not path.exists()
        assert client.post('/api/fulfillment/initialize', headers=OP, json={'confirmation': True}).json()['status'] == 'CREATED'
        before = hashlib.sha256(path.read_bytes()).hexdigest()
        assert client.post('/api/fulfillment/initialize', headers=OP, json={'confirmation': True}).json()['status'] == 'REOPENED'
        assert hashlib.sha256(path.read_bytes()).hexdigest() == before

def test_legacy_and_fulfillment_storage_cannot_alias(tmp_path):
    same = 'sqlite:///' + (tmp_path / 'same.db').as_posix()
    with pytest.raises(ValidationError):
        Settings(_env_file=None, database_url=same, fulfillment_database_url=same)

@pytest.fixture
def connected_ui(backend, monkeypatch):
    backend_client, path, settings = backend
    calls = []
    control = {'timeout_after_post': False}

    def forward(request):
        calls.append(request)
        response = backend_client.request(request.method, str(request.url).removeprefix('http://127.0.0.1:8000'), headers=dict(request.headers), content=request.content)
        if control['timeout_after_post'] and request.method == 'POST':
            control['timeout_after_post'] = False
            raise httpx.ReadTimeout('private response lost', request=request)
        return httpx.Response(response.status_code, json=response.json())
    transport = httpx.MockTransport(forward)
    monkeypatch.setattr('beavers_choice.ui.app.ApiClient', lambda origin, session=None: ApiClient(origin, session, transport=transport))
    monkeypatch.setattr('beavers_choice.ui.fulfillment.FulfillmentClient', lambda origin, run_id, **kwargs: FulfillmentClient(origin, run_id, transport=transport, **kwargs))
    return (calls, control, path)

def ui():
    app = AppTest.from_file(SCRIPT, default_timeout=60)
    app.query_params.update(workspace='fulfillment', fulfillment_run=RUN)
    return app.run()

def test_ui_quote_customer_projection_operator_accept_and_restore(connected_ui):
    calls, _, path = connected_ui
    app = ui()
    assert not app.exception
    assert not any(('/api/customers' in str(r.url) for r in calls))
    app.button(key='FormSubmitter:fulfillment_quote_form-Prepare fulfillment quote').click().run()
    assert not app.exception
    assert any(('43.75' in text.value for text in app.text))
    assert not any(('45059.70' in text.value for text in app.text))
    assert not any(('historical_context' in x.value for x in app.json))
    app.radio(key='fulfillment_view').set_value('Operator view').run()
    app.selectbox(key='fulfillment_role').select('Sales operator').run()
    assert app.button(key='fulfillment_accept').disabled
    ack = next((c for c in app.checkbox if c.label == 'The customer accepts these exact quote terms and selected lines'))
    ack.check().run()
    app.button(key='fulfillment_accept').click().run()
    assert not app.exception
    assert any((m.value == 'COMPLETED_SIMULATED' for m in app.metric))
    restored = ui()
    assert not restored.exception
    assert any((m.value == 'COMPLETED_SIMULATED' for m in restored.metric))
    assert all(('X-Customer-ID' not in r.headers and 'X-Session-ID' not in r.headers for r in calls))

def test_ui_timeout_retries_exact_original_command_context(connected_ui):
    calls, control, path = connected_ui
    app = ui()
    app.button(key='FormSubmitter:fulfillment_quote_form-Prepare fulfillment quote').click().run()
    app.radio(key='fulfillment_view').set_value('Operator view').run()
    app.selectbox(key='fulfillment_role').select('Sales operator').run()
    next((c for c in app.checkbox if c.label == 'The customer accepts these exact quote terms and selected lines')).check().run()
    control['timeout_after_post'] = True
    app.button(key='fulfillment_accept').click().run()
    assert not app.exception
    app.selectbox(key='fulfillment_role').select('Manager').run()
    app.button(key='fulfillment_retry').click().run()
    assert not app.exception
    posts = [r for r in calls if r.method == 'POST' and '/operator/' in r.url.path]
    assert posts[-1].content == posts[-2].content
    assert posts[-1].headers['X-Fulfillment-Roles'] == posts[-2].headers['X-Fulfillment-Roles'] == 'sales_operator'
    with contextlib.closing(sqlite3.connect(path)) as c, c:
        assert c.execute('SELECT count(*) FROM transactions').fetchone()[0] == 21

def test_switching_run_clears_private_view_and_never_calls_legacy(connected_ui):
    calls, _, _ = connected_ui
    app = ui()
    app.button(key='FormSubmitter:fulfillment_quote_form-Prepare fulfillment quote').click().run()
    app.text_input(key='fulfillment_run').set_value('OTHER-RUN').run()
    assert not app.exception and (not app.dataframe)
    assert not any(('/api/customers' in str(r.url) for r in calls))

def test_ui_manager_sales_and_warehouse_are_separate_confirmed_actions(connected_ui):
    _, _, path = connected_ui
    app = ui()
    app.text_area(key='fulfillment_text').set_value('Please quote 400 sheets of A4 paper by April 15, 2025.')
    app.button(key='FormSubmitter:fulfillment_quote_form-Prepare fulfillment quote').click().run()
    app.radio(key='fulfillment_view').set_value('Operator view').run()
    assert app.button(key='fulfillment_approve').disabled
    app.selectbox(key='fulfillment_role').select('Manager').run()
    next((c for c in app.checkbox if c.label == 'I reviewed this exact plan and confirm the manager decision')).check().run()
    app.button(key='fulfillment_approve').click().run()
    assert not app.exception
    app.selectbox(key='fulfillment_role').select('Sales operator').run()
    next((c for c in app.checkbox if c.label == 'The customer accepts these exact quote terms and selected lines')).check().run()
    app.button(key='fulfillment_accept').click().run()
    assert not app.exception
    assert any((m.value == 'AWAITING_SUPPLY' for m in app.metric))
    assert app.button(key='fulfillment_advance').disabled
    app.selectbox(key='fulfillment_role').select('Sales and warehouse operator').run()
    app.date_input(key='fulfillment_advance_date').set_value(date(2025, 4, 5)).run()
    next((c for c in app.checkbox if c.label.startswith('I confirm receipt and settlement'))).check().run()
    app.button(key='fulfillment_advance').click().run()
    assert not app.exception
    assert any((m.value == 'COMPLETED_SIMULATED' for m in app.metric))
    with contextlib.closing(sqlite3.connect(path)) as c, c:
        assert c.execute('SELECT count(*) FROM transactions').fetchone()[0] == 21

def test_ui_partial_consent_preserves_excluded_lines(connected_ui):
    _, _, _ = connected_ui
    app = ui()
    app.text_area(key='fulfillment_text').set_value('Please quote 100 sheets of A4 paper and 100 balloons by April 15, 2025.')
    app.checkbox(key='fulfillment_partial_policy').check()
    app.button(key='FormSubmitter:fulfillment_quote_form-Prepare fulfillment quote').click().run()
    app.radio(key='fulfillment_view').set_value('Operator view').run()
    app.selectbox(key='fulfillment_role').select('Sales operator').run()
    app.multiselect[0].select('LINE-1').run()
    next((c for c in app.checkbox if c.label == 'I explicitly consent to the selected partial scope')).check().run()
    next((b for b in app.button if b.label == 'Stage selected lines')).click().run()
    assert not app.exception
    next((c for c in app.checkbox if c.label == 'The customer accepts these exact quote terms and selected lines')).check().run()
    app.button(key='fulfillment_accept').click().run()
    assert not app.exception
    assert any((m.value == 'PARTIAL_SIMULATED' for m in app.metric))

def test_switching_to_customer_view_hides_operator_figures_and_traces(connected_ui):
    _, _, _ = connected_ui
    app = ui()
    app.button(key='FormSubmitter:fulfillment_quote_form-Prepare fulfillment quote').click().run()
    app.radio(key='fulfillment_view').set_value('Operator view').run()
    assert any((m.label == 'Simulated cash' for m in app.metric)) and app.json
    app.radio(key='fulfillment_view').set_value('Customer view').run()
    assert not app.exception
    assert not any((m.label == 'Simulated cash' for m in app.metric)) and (not app.json)

def test_live_kill_switch_blocks_execution_but_not_saved_reads(backend):
    client, _, _ = backend
    assert post(client, quote_command()).json()['success']
    client.app.state.settings = client.app.state.settings.model_copy(update={'fulfillment_llm_enabled': True, 'llm_enabled': False})
    assert client.get(f'/api/fulfillment/runs/{RUN}', headers=HEADERS).status_code == 200
    assert post(client, quote_command(2)).status_code == 409

def test_stale_offer_disappears_until_explicit_quote_refresh(backend):
    client, _, _ = backend
    assert post(client, quote_command()).json()['success']
    second = post(client, quote_command(2, quantity=10)).json()['offer']
    assert post(client, accept_body(second, 'OTHER-SALE'), operator=True).json()['success']
    current = client.get(f'/api/fulfillment/runs/{RUN}/requests/REQ-1', headers=HEADERS).json()
    assert current['offer'] is None and current['response']['outcome'] == 'NEEDS_CLARIFICATION'
    command = quote_command()
    command.update(action_id='REFRESH-1', refresh=True, expected_revision=1)
    assert post(client, command).json()['success']

def test_operator_query_flag_cannot_expand_public_response(backend):
    client, _, _ = backend
    assert post(client, quote_command()).json()['success']
    response = client.get(f'/api/fulfillment/runs/{RUN}/requests/REQ-1?operator=true', headers=HEADERS)
    assert 'financial' not in response.json() and 'purchase_cost' not in response.text

def test_ui_cancel_pending_releases_commitments_without_refund(connected_ui):
    _, _, path = connected_ui
    app = ui()
    app.text_area(key='fulfillment_text').set_value('Please quote 400 sheets of A4 paper by April 15, 2025.')
    app.button(key='FormSubmitter:fulfillment_quote_form-Prepare fulfillment quote').click().run()
    app.radio(key='fulfillment_view').set_value('Operator view').run()
    app.selectbox(key='fulfillment_role').select('Manager').run()
    next((c for c in app.checkbox if c.label == 'I reviewed this exact plan and confirm the manager decision')).check().run()
    app.button(key='fulfillment_approve').click().run()
    app.selectbox(key='fulfillment_role').select('Sales operator').run()
    next((c for c in app.checkbox if c.label == 'The customer accepts these exact quote terms and selected lines')).check().run()
    app.button(key='fulfillment_accept').click().run()
    next((c for c in app.checkbox if c.label == 'Cancel this pending order before its scheduled receipt')).check().run()
    app.button(key='fulfillment_cancel').click().run()
    assert not app.exception
    assert any((m.value == 'CANCELLED' for m in app.metric))
    with contextlib.closing(sqlite3.connect(path)) as c, c:
        assert c.execute('SELECT count(*) FROM transactions').fetchone()[0] == 19

def test_fulfillment_cors_headers_are_explicitly_allowed(backend):
    client, _, _ = backend
    response = client.options(f'/api/fulfillment/operator/runs/{RUN}/commands', headers={'Origin': 'http://127.0.0.1:8501', 'Access-Control-Request-Method': 'POST', 'Access-Control-Request-Headers': 'X-Fulfillment-Run,X-Fulfillment-Actor,X-Fulfillment-Roles'})
    assert response.status_code == 200

def test_ui_can_select_earlier_request_in_same_run(connected_ui):
    app = ui()
    app.button(key='FormSubmitter:fulfillment_quote_form-Prepare fulfillment quote').click().run()
    first = app.selectbox(key='fulfillment_select').value
    app.text_area(key='fulfillment_text').set_value('Please quote 10 sheets of A4 paper by April 15, 2025.')
    app.button(key='FormSubmitter:fulfillment_quote_form-Prepare fulfillment quote').click().run()
    assert app.selectbox(key='fulfillment_select').value != first
    app.selectbox(key='fulfillment_select').select(first).run()
    assert not app.exception and any(('43.75' in t.value for t in app.text))
