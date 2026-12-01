"""Read-only ledger/order evidence for the separate evaluation store. Fixed SQL only."""

from decimal import Decimal
import json

from beavers_choice.domain.models.settlement import FulfillmentResult
from beavers_choice.persistence.repositories.helper_operations import money


class FulfillmentEvaluationRepository:
    def __init__(self, repository):
        self.repository=repository
        self.helpers=repository.helpers

    def snapshot(self, cutoff, run_id):
        with self.helpers._session() as connection:
            cash,stocks=self.helpers._ledger(connection,cutoff)
            transactions=[dict(transaction_id=r[0],item_name=r[1],transaction_type=r[2],quantity=r[3],
                amount=money(r[4]),effective_at=r[5]) for r in connection.exec_driver_sql('''SELECT rowid,item_name,
                transaction_type,units,price,transaction_date FROM transactions WHERE transaction_date<=? ORDER BY rowid''',(cutoff,))]
            orders=[FulfillmentResult.model_validate_json(r[0]) for r in connection.exec_driver_sql(
                'SELECT result_json FROM orders WHERE run_id=? ORDER BY sequence',(run_id,))]
            events=[dict(event_id=r[0],action_id=r[1],event_type=r[2],business_date=r[3],audit_utc=r[4],
                detail=json.loads(r[5])) for r in connection.exec_driver_sql('''SELECT event_id,action_id,event_type,
                business_date,audit_utc,detail_json FROM fulfillment_events ORDER BY event_id''')]
            receipts={r[0]:r[1] for r in connection.exec_driver_sql('SELECT kind,count(*) FROM action_receipts GROUP BY kind')}
            checks=dict(integrity=connection.exec_driver_sql('PRAGMA integrity_check').scalar_one(),
                foreign_key_violations=len(connection.exec_driver_sql('PRAGMA foreign_key_check').fetchall()))
            return dict(as_of=cutoff,cash_balance=money(cash),stock=stocks,transactions=transactions,
                orders=orders,events=events,receipt_counts=receipts,checks=checks)

    @staticmethod
    def reconcile(initial, final, results):
        first_ids={r['transaction_id'] for r in initial['transactions']}
        new=[r for r in final['transactions'] if r['transaction_id'] not in first_ids]
        sales=sum((Decimal(r['amount']) for r in new if r['transaction_type']=='sales' and r['item_name'] is not None),Decimal(0))
        purchases=sum((Decimal(r['amount']) for r in new if r['transaction_type']=='stock_orders'),Decimal(0))
        checks={'cash_reconciles':Decimal(initial['cash_balance'])+sales-purchases==Decimal(final['cash_balance']),
            'integrity_ok':final['checks']==dict(integrity='ok',foreign_key_violations=0),
            'nonnegative_cash':Decimal(final['cash_balance'])>=0,
            'nonnegative_stock':all(q>=0 for q in final['stock'].values())}
        stock_changes=[]
        for item in sorted(set(initial['stock'])|set(final['stock'])):
            received=sum(r['quantity'] for r in new if r['item_name']==item and r['transaction_type']=='stock_orders')
            sold=sum(r['quantity'] for r in new if r['item_name']==item and r['transaction_type']=='sales')
            start=initial['stock'].get(item,0);end=final['stock'].get(item,0)
            stock_changes.append(dict(item_name=item,before=start,received=received,sold=sold,after=end,reconciles=start+received-sold==end))
        checks['stock_reconciles']=all(x['reconciles'] for x in stock_changes)
        checks['new_transactions_attributed_once']=sorted(i for r in results for i in r.transaction_ids)==sorted(r['transaction_id'] for r in new)
        by_id={r['transaction_id']:r for r in new}
        verified=[];cash_verified=[];cash_rows_ok=[]
        for result in results:
            order=next((o for o in final['orders'] if o.request_id==result.request_id),None)
            if result.transaction_ids:
                observed=[by_id[i] for i in result.transaction_ids if i in by_id]
                revenue=sum((Decimal(t['amount']) for t in observed if t['transaction_type']=='sales'),Decimal(0))
                cost=sum((Decimal(t['amount']) for t in observed if t['transaction_type']=='stock_orders'),Decimal(0))
                cash_ok=(len(observed)==len(result.transaction_ids) and result.sale_amount==revenue and result.purchase_amount==cost
                    and result.attributable_cash_delta==revenue-cost and result.settlement_cash_before is not None
                    and result.settlement_cash_after==result.settlement_cash_before+revenue-cost)
                cash_rows_ok.append(cash_ok)
                if cash_ok and revenue-cost!=0:cash_verified.append(result.request_id)
            valid=False
            if result.fully_fulfilled and order:
                scoped_ids=set(order.transaction_ids)
                valid=(order.status=='COMPLETED_SIMULATED' and order.plan.fully_fulfilled_scope
                    and order.plan.due_date<=order.plan.need_by and len(order.lines)==result.requested_line_count
                    and scoped_ids==set(result.transaction_ids) and all(i in by_id for i in scoped_ids))
                for line in order.lines:
                    sold=[by_id[i] for i in line.transaction_ids if i in by_id and by_id[i]['transaction_type']=='sales']
                    valid=valid and len(sold)==1 and sold[0]['item_name']==line.catalog_item and sold[0]['quantity']==line.quantity
                    valid=valid and Decimal(sold[0]['amount'])==line.sale_amount and line.settled_at[:10]<=order.plan.need_by.isoformat()
                    valid=valid and sold[0]['effective_at'][:10]==line.settled_at[:10]
                    source_line=next((e.request_line for e in result.line_evidence if e.request_line.line_id==line.line_id),None)
                    valid=valid and source_line is not None and source_line.quantity_in_units==line.quantity
            if valid:verified.append(result.request_id)
        checks['completed_orders_verified']=len(verified)==sum(r.fully_fulfilled for r in results)
        checks['order_cash_evidence_verified']=all(cash_rows_ok)
        checks['transaction_dates_monotonic']=[r['effective_at'] for r in new]==sorted(r['effective_at'] for r in new)
        return dict(checks=checks,new_transactions=new,new_sales_revenue=money(sales),new_purchase_cost=money(purchases),
            initial_cash=initial['cash_balance'],final_cash=final['cash_balance'],stock_reconciliation=stock_changes,
            verified_completed_request_ids=verified,verified_cash_changing_request_ids=cash_verified)
