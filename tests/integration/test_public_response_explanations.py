"""Customer-observable F5/F6 behavior through the real offline public API."""
import json
from pathlib import Path
import shutil

from fastapi.testclient import TestClient
import pytest

from beavers_choice.api.app import create_app
from beavers_choice.config import Settings
from beavers_choice.domain.models.fulfillment import PublicLine
from beavers_choice.domain.models.quotations import QuotationAssessment
from beavers_choice.domain.services.public_response import PublicResponseService
from beavers_choice.persistence.initialization import initialize_store

RUN = 'PUBLIC-EXPLANATION-TEST'
HEADERS = {'X-Fulfillment-Run': RUN}
OPERATOR = {**HEADERS, 'X-Fulfillment-Actor': 'test-operator',
            'X-Fulfillment-Roles': 'manager,sales_operator,warehouse_operator'}


@pytest.fixture(scope='module')
def template(tmp_path_factory):
    path = tmp_path_factory.mktemp('public-explanations-seed') / 'operations.db'
    initialize_store(path)
    return path


@pytest.fixture
def client(template, tmp_path, monkeypatch):
    path = tmp_path / 'operations.db'
    shutil.copy2(template, path)
    settings = Settings(_env_file=None, llm_enabled=False, fulfillment_llm_enabled=False,
        fulfillment_database_url='sqlite:///' + path.as_posix(),
        database_url='sqlite:///' + (tmp_path / 'legacy.db').as_posix(),
        workflow_db_url='sqlite:///' + (tmp_path / 'journal.db').as_posix())
    def no_provider(*args, **kwargs):
        raise AssertionError('Customer explanation test constructed a live provider')
    monkeypatch.setattr('beavers_choice.workflow.fulfillment.create_model', no_provider)
    with TestClient(create_app(settings)) as instance:
        yield instance


def post(client, body, *, operator=False):
    prefix = 'operator/' if operator else ''
    response = client.post(f'/api/fulfillment/{prefix}runs/{RUN}/commands',
                           headers=OPERATOR if operator else HEADERS, json=body)
    assert response.status_code == 200, response.text
    assert response.json()['success'], response.text
    return response.json()


def quote(client, text, *, day='2025-04-01', operator=False, **changes):
    return post(client, dict(action_id='QUOTE', operation='QUOTE', request=dict(
        run_id=RUN, request_id='REQ', source_row=1, source_sha256='5' * 64,
        request_date=day, text=text, **changes)), operator=operator)


@pytest.mark.parametrize('description,expected_outcome', [
    ('balloons', 'DECLINED'),
    ('A4 glossy paper', 'NEEDS_CLARIFICATION'),
    ('white cardstock', 'NEEDS_CLARIFICATION'),
])
def test_customer_can_identify_each_unresolved_requested_item(client, description, expected_outcome):
    body = quote(client, f'Please quote 100 sheets of {description} by April 15, 2025.')
    response = body['response']
    line = response['public_lines'][0]
    assert response['outcome'] == expected_outcome
    assert line['description'] == description
    assert description in response['message']
    assert line['quantity'] == 100 and line['unit'] == 'sheets'
    assert line['catalog_item'] is None  # A candidate is not a verified equivalent.
    assert line['unit_price'] is None and line['line_total'] is None
    assert 'Unresolved requested item' not in response['message']
    saved = client.get(f'/api/fulfillment/runs/{RUN}/requests/REQ', headers=HEADERS)
    assert saved.json()['response'] == response


def test_customer_gets_exact_late_arrival_and_requested_deadline(client):
    response = quote(client, 'Please quote 500 sheets of A4 printing paper and 200 sheets of Cardstock by April 10, 2025.',
                     day='2025-04-08')['response']
    assert response['outcome'] == 'DECLINED'
    late, available = response['public_lines']
    assert late['description'] == 'A4 printing paper' and late['catalog_item'] == 'A4 paper'
    assert late['availability'] == '2025-04-12'
    assert '2025-04-12' in late['explanation'] and '2025-04-10' in late['explanation']
    assert 'cannot meet' in late['explanation'] and 'later date' in late['explanation']
    assert available['line_total'] == '37.50'
    assert 'Priced subtotal; incomplete request: 37.50' in response['message']
    assert 'no partial order is accepted automatically' in response['message']
    assert 'REQUEST_CANNOT_BE_MET_UNDER_CURRENT_CONSTRAINTS' not in response['message']


def test_pack_request_explains_missing_conversion_without_guessing_quantity(client):
    response = quote(client, 'Please quote 10 reams of A4 paper by April 15, 2025.')['response']
    line = response['public_lines'][0]
    assert response['outcome'] == 'NEEDS_CLARIFICATION'
    assert line['quantity'] == 10 and line['unit'] == 'reams'
    assert 'reams' in line['explanation'] and 'sheets' in line['explanation']
    assert 'Confirm the number' in line['explanation'] and 'no conversion is assumed' in line['explanation']
    assert line['line_total'] is None and response['total'] == '0.00'
    assert 'PRODUCT_OR_UNIT_CLARIFICATION_REQUIRED' not in response['message']


def test_product_qualifier_requires_confirmation_and_no_catalog_substitution(client):
    response = quote(client, 'Please quote 100 sheets of white cardstock by April 15, 2025.')['response']
    line = response['public_lines'][0]
    assert line['description'] == 'white cardstock'
    assert 'not verified' in line['explanation'] and 'color' in line['explanation']
    assert line['catalog_item'] is None
    assert line['availability'] is None


@pytest.mark.parametrize('text,extra,words', [
    ('Please quote 100 sheets of A4 paper.', {}, ('Provide a required delivery date',)),
    ('Please quote 100 sheets of A4 paper by April 15, 2025.', {'need_by':'2025-04-14'}, ('Conflicting delivery dates', 'Confirm one')),
    ('Please quote 100 sheets of A4 paper with a discount by April 15, 2025.', {}, ('without a rate', 'percentage')),
    ('Please quote 100 sheets of A4 paper with a 100 percent discount by April 15, 2025.', {}, ('invalid', 'valid discount percentage')),
    ('A4 paper by April 15, 2025.', {}, ('positive whole-number quantity',)),
])
def test_customer_is_told_what_missing_or_conflicting_information_to_supply(client, text, extra, words):
    response = quote(client, text, **extra)['response']
    assert response['outcome'] == 'NEEDS_CLARIFICATION'
    assert all(word in response['message'] for word in words)


@pytest.mark.parametrize('quantity,discount,total', [(100, '0.00%', '6.25'), (500, '5.00%', '29.69'), (1000, '10.0%', '56.25')])
def test_supported_quote_keeps_prices_and_explains_quantity_discount(client, quantity, discount, total):
    response = quote(client, f'Please quote {quantity} sheets of A4 paper by April 20, 2025.')['response']
    line = response['public_lines'][0]
    assert response['total'] == total
    assert line['unit_price'] == '0.0625'
    # Decimal formatting is not a pricing rule; compare the displayed rate numerically.
    assert float(line['discount_reason'].split('%')[0]) == float(discount.rstrip('%'))
    assert 'published quantity tier' in line['discount_reason']
    assert 'Freight, taxes, duties and FX are excluded' in response['message']


def test_discount_exception_is_still_separately_approved(client):
    response = quote(client, 'Please quote 100 sheets of A4 paper with a 40 percent discount by April 15, 2025.')['response']
    assert response['outcome'] == 'AWAITING_APPROVAL' and response['total'] == '3.75'
    assert 'discount exception; separate approval' in response['public_lines'][0]['discount_reason']


def test_partial_scope_keeps_excluded_product_and_its_outcome(client):
    quote(client, 'Please quote 100 sheets of A4 paper and 100 balloons by April 15, 2025.',
          fulfillment_policy='EXPLICIT_PARTIAL')
    saved = client.get(f'/api/fulfillment/runs/{RUN}/requests/REQ', headers=HEADERS).json()
    stage = {**saved['quote_reference'], 'line_ids':['LINE-1'], 'partial_consent':True}
    staged = post(client, dict(action_id='STAGE', operation='STAGE', stage=stage))
    excluded = staged['response']['public_lines'][1]
    assert excluded['description'] == 'balloons' and excluded['outcome'] == 'EXCLUDED'
    assert 'remains unfulfilled' in excluded['explanation']
    offer = staged['offer']
    post(client, dict(action_id='ACCEPT', operation='ACCEPT', acceptance={**offer['stage'],
        'action_id':'ACCEPT', 'plan_hash':offer['plan_hash'], 'confirmation':True}), operator=True)
    public = client.get(f'/api/fulfillment/runs/{RUN}/requests/REQ', headers=HEADERS).json()['response']
    assert public['outcome'] == 'PARTIAL_SIMULATED' and public['total'] == '6.25'
    assert 'settled in the simulation' in public['public_lines'][0]['explanation']
    assert public['public_lines'][1]['description'] == 'balloons'


def test_pending_and_cancelled_explanations_do_not_promise_a_completed_sale(client):
    body = quote(client, 'Please quote 400 sheets of A4 paper by April 15, 2025.')
    offer = body['offer']
    base = {**offer['stage'], 'plan_hash':offer['plan_hash'], 'confirmation':True}
    post(client, dict(action_id='APPROVE', operation='APPROVE', approval={**base,
        'action_id':'APPROVE', 'scope':'PURCHASE', 'approved':True}), operator=True)
    accepted = post(client, dict(action_id='ACCEPT', operation='ACCEPT', acceptance={**base,'action_id':'ACCEPT'}), operator=True)
    assert accepted['response']['outcome'] == 'AWAITING_SUPPLY'
    assert 'no sale has settled' in accepted['response']['public_lines'][0]['explanation']
    order = accepted['fulfillment']
    cancelled = post(client, dict(action_id='CANCEL', operation='CANCEL', run_id=RUN, request_id='REQ',
        cancel=dict(action_id='CANCEL', order_id=order['order_id'], expected_version=order['version'],
                    business_date='2025-04-01', confirmation=True)), operator=True)
    line = cancelled['response']['public_lines'][0]
    assert line['availability'] is None
    assert 'no sale or refund was posted' in line['explanation']


def test_private_evidence_and_history_cannot_be_copied_into_public_explanations(client):
    body = quote(client, 'Please quote 100 sheets of white cardstock by April 15, 2025.', operator=True)
    assessment = QuotationAssessment.model_validate(body['assessment'])
    marker = 'PRIVATE_HISTORY_SQL_CANARY other-customer@example.invalid margin=41.7%'
    line = assessment.inventory.lines[0].model_copy(update={'evidence':marker})
    decision = assessment.inventory.decisions[0].model_copy(update={'reason':marker})
    inventory = assessment.inventory.model_copy(update={'lines':(line,), 'decisions':(decision,),
        'reasons':('DISCOUNT_CONFLICT: '+marker,)})
    assessment = assessment.model_copy(update={'inventory':inventory,
        'quote':assessment.quote.model_copy(update={'historical_context':({'private':marker},)})})
    public = PublicResponseService().render(assessment=assessment).model_dump_json()
    assert 'PRIVATE_HISTORY_SQL_CANARY' not in public and 'other-customer@example.invalid' not in public
    assert '41.7%' not in public and '45059.70' not in public
    assert 'white cardstock' in public and 'not verified' in public


def test_requested_label_is_bounded_and_control_characters_are_neutralized(client):
    body = quote(client, 'Please quote 100 sheets of white cardstock by April 15, 2025.', operator=True)
    assessment = QuotationAssessment.model_validate(body['assessment'])
    source = assessment.inventory.lines[0].model_copy(update={'raw_description':'white\x00\ncardstock\u202e ' + 'x'*600})
    inventory = assessment.inventory.model_copy(update={'lines':(source,)})
    response = PublicResponseService().render(assessment=assessment.model_copy(update={'inventory':inventory}))
    label = response.public_lines[0].description
    assert label.startswith('white cardstock') and len(label) == 500 and label.endswith('\u2026')
    assert '\x00' not in label and '\n' not in label and '\u202e' not in label


def test_old_public_line_payloads_remain_readable():
    previous = dict(line_id='LINE-1', description='A4 paper', quantity=10, unit='sheets', unit_price='0.0625',
                    discount_reason='0% discount; published quantity tier', line_total='0.63', outcome='QUOTABLE', availability='2025-04-01')
    line = PublicLine.model_validate(previous)
    assert line.explanation == '' and line.reason_codes == () and line.catalog_item is None
