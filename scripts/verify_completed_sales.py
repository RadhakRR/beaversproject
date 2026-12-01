"""Repeatable offline Step 6 proof in disposable storage, never official evaluation."""

import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from beavers_choice.domain.models.quotations import SalesRequest
from beavers_choice.domain.models.settlement import (
    Acceptance, AdvanceCommand, CancelPendingCommand, PlanApprovalCommand,
    SettlementActor, StageSettlementCommand,
)
from beavers_choice.domain.services.quotations import QuotationService
from beavers_choice.domain.services.settlement import SettlementService
from beavers_choice.persistence.initialization import initialize_store
from beavers_choice.persistence.repositories.helper_operations import SqlAlchemyHelperRepository
from beavers_choice.persistence.repositories.quotations import SqlAlchemyQuotationRepository
from beavers_choice.persistence.repositories.settlement import SqlAlchemySettlementRepository


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--report', type=Path, default=Path('docs/settlement-validation.json'))
    args = parser.parse_args()
    evidence = dict(step=6, status='FAILED', mode='offline_no_model', paid_calls=False,
        scope='Synthetic disposable completed-sales proof; not official sequential evaluation',
        completed_sales=[], approvals=[], cancelled_orders=[], checks=[])
    actor = SettlementActor('synthetic-supervisor', ('manager','sales_operator','warehouse_operator'))
    try:
        with TemporaryDirectory(prefix='beavers-completed-sales-') as directory:
            path = Path(directory) / 'operations.db'
            initialize_store(path)
            helpers = SqlAlchemyHelperRepository(path)
            try:
                quotations = SqlAlchemyQuotationRepository(helpers)
                repository = SqlAlchemySettlementRepository(quotations)
                quoting, sales = QuotationService(quotations), SettlementService(repository)
                evidence['initial_financial'] = sales.financial().model_dump(mode='json')

                def prepare(index, quantity):
                    request = SalesRequest(run_id='SYNTHETIC-STEP6', request_id=f'FIXTURE-{index}',
                        source_row=index, source_sha256='6'*64, request_date='2025-04-01',
                        text=f'Please quote {quantity} sheets of A4 paper by April 15, 2025.')
                    result = quoting.calculate(request)
                    command = StageSettlementCommand(run_id=request.run_id, request_id=request.request_id,
                        quote_id=result.quote.quote_id, quote_revision=result.quote.revision,
                        quote_hash=result.quote.quote_hash, business_date='2025-04-01')
                    plan = sales.stage(command)
                    for scope in plan.required_approvals:
                        approval_command = PlanApprovalCommand(**command.model_dump(), action_id=f'APP-{index}-{scope}',
                            plan_hash=plan.plan_hash, confirmation=True, scope=scope, approved=True)
                        decision = sales.approve(approval_command, actor)
                        evidence['approvals'].append(decision.model_dump(mode='json'))
                        evidence['example_approval_command'] = approval_command.model_dump(mode='json')
                    accepted = Acceptance(**command.model_dump(), action_id=f'ACCEPT-{index}',
                        plan_hash=plan.plan_hash, confirmation=True)
                    return accepted, sales.accept(accepted, actor)

                first_command = None
                for index in range(1,4):
                    command, result = prepare(index, 10)
                    first_command = first_command or command
                    assert result.status == 'COMPLETED_SIMULATED'
                    assert str(result.attributable_cash_delta) == '0.63'
                    evidence['completed_sales'].append(result.model_dump(mode='json'))
                assert str(sales.financial().cash_balance) == '45061.59'
                pending_command, pending = prepare(4, 400)
                assert pending.status == 'AWAITING_SUPPLY' and pending.transaction_ids == ()
                assert str(pending.plan.purchase_cost) == '7.90'
                evidence['pending_order'] = pending.model_dump(mode='json')
                evidence['pending_financial'] = sales.financial().model_dump(mode='json')
                _, cancelled = prepare(5, 100)
                cancel_command = CancelPendingCommand(action_id='CANCEL-5', order_id=cancelled.order_id,
                    expected_version=cancelled.version, business_date='2025-04-01', confirmation=True)
                cancelled = sales.cancel(cancel_command, actor, run_id=cancelled.run_id, request_id=cancelled.request_id)
                assert cancelled.status == 'CANCELLED' and cancelled.transaction_ids == ()
                evidence['cancelled_orders'].append(cancelled.model_dump(mode='json'))
                advance_command = AdvanceCommand(action_id='ADVANCE-APR5', business_date='2025-04-05', confirmation=True)
                matured = sales.advance(advance_command, actor)
                assert len(matured.settled_orders) == 1
                assert matured.settled_orders[0].status == 'COMPLETED_SIMULATED'
                assert str(matured.financial.cash_balance) == '45078.69'
                assert matured.financial.completed_orders == 4
                assert str(matured.financial.encumbered_cash) == '0.00'
                evidence['advance'] = matured.model_dump(mode='json')
                assert sales.advance(advance_command, actor).request_replayed
                assert sales.accept(first_command, actor).request_replayed
                with repository.unit_of_work() as session:
                    evidence['final_counts'] = session.counts()
                assert evidence['final_counts']['transactions'] == 24
                evidence['helper_call_names'] = sorted(set(call.helper for call in helpers.calls))
                evidence['example_acceptance'] = pending_command.model_dump(mode='json')
                evidence['example_advance_command'] = advance_command.model_dump(mode='json')
                evidence['example_cancel_command'] = cancel_command.model_dump(mode='json')
                evidence['checks'] = ['three_distinct_completed_sales_change_cash',
                    'pending_supply_has_no_sales_or_cash_posting', 'cash_and_stock_owned_until_receipt',
                    'cancellation_releases_only_owned_commitments_without_ledger_reversal',
                    'consolidated_receipt_and_sale_post_atomically', 'exact_acceptance_and_advance_replay_do_not_post_twice']
                evidence['status'] = 'PASSED'
            finally:
                helpers.close()
    except Exception:
        evidence['error_code'] = 'COMPLETED_SALES_VERIFICATION_FAILED'
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(evidence, indent=2)+'\n', encoding='utf-8')
    print(json.dumps(dict(status=evidence['status'], report=str(args.report), paid_calls=False)))
    return 0 if evidence['status'] == 'PASSED' else 1


if __name__ == '__main__':
    raise SystemExit(main())
