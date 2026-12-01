"""Atomic isolated orders, approvals, ownership, scheduler receipts and actual helpers."""

from contextlib import contextmanager
from datetime import datetime, timezone
from decimal import Decimal
import json

from beavers_choice.domain.models.helper_operations import HelperError
from beavers_choice.domain.models.quotations import QuotationAssessment
from beavers_choice.domain.models.settlement import ActionReceipt, Approval, FinancialSnapshot, FulfillmentResult, SettlementError
from beavers_choice.persistence.repositories.quotations import SqlAlchemyQuotationRepository, _QuotationSession
from beavers_choice.persistence.repositories.helper_operations import money

ACTIVE = ('AWAITING_SUPPLY', 'READY_TO_SETTLE')


class SqlAlchemySettlementRepository:
    def __init__(self, quotations: SqlAlchemyQuotationRepository):
        self.quotations, self.helpers = quotations, quotations.helpers
        with self.unit_of_work() as session:
            c = session.connection
            columns = {r[1] for r in c.exec_driver_sql('PRAGMA table_info(source_manifest)')}
            for name, declaration in {
                'settlement_schema_version': 'INTEGER NOT NULL DEFAULT 1',
                'settlement_version': 'INTEGER NOT NULL DEFAULT 0',
                'settlement_date': "TEXT NOT NULL DEFAULT '2025-01-01'",
            }.items():
                if name not in columns:
                    c.exec_driver_sql(f'ALTER TABLE source_manifest ADD COLUMN {name} {declaration}')
            if c.exec_driver_sql('SELECT settlement_schema_version FROM source_manifest').scalar_one() != 1:
                raise SettlementError('SETTLEMENT_SCHEMA_CONFLICT')
            c.exec_driver_sql('''CREATE TABLE IF NOT EXISTS orders (
                order_id TEXT PRIMARY KEY, run_id TEXT NOT NULL, request_id TEXT NOT NULL,
                quote_id TEXT NOT NULL, quote_revision INTEGER NOT NULL, sequence INTEGER NOT NULL UNIQUE,
                version INTEGER NOT NULL, status TEXT NOT NULL, due_date TEXT NOT NULL, result_json TEXT NOT NULL,
                UNIQUE(run_id,request_id), UNIQUE(quote_id,quote_revision),
                FOREIGN KEY(run_id,request_id) REFERENCES requests(run_id,request_id),
                FOREIGN KEY(quote_id,quote_revision) REFERENCES quotations(quote_id,revision))''')
            c.exec_driver_sql('''CREATE TABLE IF NOT EXISTS order_lines (
                order_id TEXT NOT NULL REFERENCES orders(order_id), line_id TEXT NOT NULL,
                item_name TEXT NOT NULL, quantity INTEGER NOT NULL CHECK(quantity>0),
                held_units INTEGER NOT NULL CHECK(held_units>=0), purchase_quantity INTEGER NOT NULL CHECK(purchase_quantity>=0),
                purchase_cost TEXT NOT NULL, available_date TEXT NOT NULL, status TEXT NOT NULL,
                PRIMARY KEY(order_id,line_id))''')
            c.exec_driver_sql('''CREATE TABLE IF NOT EXISTS approvals (
                approval_id TEXT PRIMARY KEY, run_id TEXT NOT NULL, request_id TEXT NOT NULL,
                plan_hash TEXT NOT NULL, scope TEXT NOT NULL, result_json TEXT NOT NULL,
                FOREIGN KEY(run_id,request_id) REFERENCES requests(run_id,request_id))''')
            c.exec_driver_sql('''CREATE TABLE IF NOT EXISTS fulfillment_events (
                event_id INTEGER PRIMARY KEY, action_id TEXT NOT NULL, event_type TEXT NOT NULL,
                business_date TEXT NOT NULL, audit_utc TEXT NOT NULL, detail_json TEXT NOT NULL)''')
            for name, expected in {
                'orders': {'order_id','run_id','request_id','quote_id','quote_revision','sequence','version','status','due_date','result_json'},
                'order_lines': {'order_id','line_id','item_name','quantity','held_units','purchase_quantity','purchase_cost','available_date','status'},
                'approvals': {'approval_id','run_id','request_id','plan_hash','scope','result_json'},
                'fulfillment_events': {'event_id','action_id','event_type','business_date','audit_utc','detail_json'},
            }.items():
                if {r[1] for r in c.exec_driver_sql(f'PRAGMA table_info({name})')} != expected:
                    raise SettlementError('SETTLEMENT_SCHEMA_CONFLICT')
            for table, keys in {'orders':('order_id',),'order_lines':('order_id','line_id'),
                                'approvals':('approval_id',),'fulfillment_events':('event_id',)}.items():
                info=list(c.exec_driver_sql(f'PRAGMA table_info({table})'))
                if tuple(r[1] for r in sorted(info,key=lambda r:r[5]) if r[5])!=keys:
                    raise SettlementError('SETTLEMENT_SCHEMA_CONFLICT')
            unique=set()
            for index in c.exec_driver_sql('PRAGMA index_list(orders)').fetchall():
                if index[2]:
                    name=index[1].replace('"','""')
                    unique.add(tuple(r[2] for r in c.exec_driver_sql(f'PRAGMA index_info("{name}")')))
            if not {('sequence',),('run_id','request_id'),('quote_id','quote_revision')}.issubset(unique):
                raise SettlementError('SETTLEMENT_SCHEMA_CONFLICT')
            for table in ('orders','order_lines','approvals'):
                if not list(c.exec_driver_sql(f'PRAGMA foreign_key_list({table})')):
                    raise SettlementError('SETTLEMENT_SCHEMA_CONFLICT')

    @property
    def catalog(self):
        return self.quotations.catalog

    @contextmanager
    def unit_of_work(self):
        try:
            with self.helpers._session() as connection:
                yield _SettlementSession(connection, self.helpers)
        except SettlementError:
            raise
        except HelperError as error:
            raise SettlementError(error.code) from None


class _SettlementSession:
    def __init__(self, connection, helpers):
        self.connection, self.helpers = connection, helpers

    def quote(self, command):
        row = self.connection.exec_driver_sql('''SELECT assessment_json FROM quotations
            WHERE run_id=? AND request_id=? ORDER BY revision DESC LIMIT 1''',
            (command.run_id,command.request_id)).fetchone()
        if not row:
            raise SettlementError('QUOTE_NOT_FOUND')
        value = QuotationAssessment.model_validate_json(row[0])
        q = value.quote
        if (q.quote_id,q.revision,q.quote_hash) != (command.quote_id,command.quote_revision,command.quote_hash):
            raise SettlementError('QUOTE_NOT_CURRENT')
        return value

    def snapshot(self, cutoff, quantities):
        return _QuotationSession(self.connection,self.helpers).snapshot(cutoff,quantities)

    def clock(self):
        stored = self.connection.exec_driver_sql('SELECT settlement_date FROM source_manifest').scalar_one()
        ledger = self.connection.exec_driver_sql('SELECT max(transaction_date) FROM transactions').scalar_one()
        return max(stored,ledger[:10] if ledger else stored)

    def ensure_date(self, value, *, allow_due=False):
        if value.isoformat() < self.clock():
            raise SettlementError('BUSINESS_CLOCK_BACKWARDS')
        if not allow_due and self.due_orders(value):
            raise SettlementError('DUE_SETTLEMENTS_REQUIRED')

    def receipt(self, action_id, fingerprint, kind):
        row = self.connection.exec_driver_sql('SELECT fingerprint,kind,result_json FROM action_receipts WHERE action_id=?',
                                               (action_id,)).fetchone()
        if row and (row[0] != fingerprint or row[1] != kind):
            raise SettlementError('ACTION_ID_CONFLICT')
        if not row:return None
        return ActionReceipt(action_id=action_id,fingerprint=row[0],kind=row[1],result=json.loads(row[2])).result

    def save_receipt(self, action_id, fingerprint, kind, value):
        self.connection.exec_driver_sql('INSERT INTO action_receipts VALUES (?,?,?,?)',
                                       (action_id,fingerprint,kind,value.model_dump_json()))

    def financial(self, cutoff):
        actual = self.helpers._financial_report_bound(self.connection,cutoff)
        controls = self.helpers._controls(self.connection)
        cash = Decimal(actual['cash_balance'])
        if cash < controls['encumbered']:
            raise SettlementError('CASH_ENCUMBRANCE_INVALID')
        completed = self.connection.exec_driver_sql("SELECT count(*) FROM orders WHERE status='COMPLETED_SIMULATED'").scalar_one()
        partial = self.connection.exec_driver_sql("SELECT count(*) FROM orders WHERE status='PARTIAL_SIMULATED'").scalar_one()
        version = self.connection.exec_driver_sql('SELECT max(rowid) FROM transactions').scalar_one() or 0
        return FinancialSnapshot(as_of=cutoff,cash_balance=cash,encumbered_cash=Decimal(money(controls['encumbered'])),
            spendable_cash=Decimal(money(cash-controls['encumbered'])),inventory_value=Decimal(actual['inventory_value']),
            total_assets=Decimal(actual['total_assets']),ledger_version=version,
            completed_orders=completed,partial_orders=partial)

    def existing(self, run_id, request_id):
        row = self.connection.exec_driver_sql('SELECT order_id FROM orders WHERE run_id=? AND request_id=?',
                                               (run_id,request_id)).fetchone()
        return self.order(row[0]) if row else None

    def order(self, order_id, *, run_id=None, request_id=None):
        row = self.connection.exec_driver_sql('SELECT run_id,request_id,version,status,result_json FROM orders WHERE order_id=?',
                                               (order_id,)).fetchone()
        if not row or (run_id is not None and (row[0],row[1]) != (run_id,request_id)):
            raise SettlementError('ORDER_NOT_FOUND')
        result = FulfillmentResult.model_validate_json(row[4])
        if (result.run_id,result.request_id,result.version,result.status) != tuple(row[:4]):
            raise SettlementError('ORDER_EVIDENCE_INVALID')
        return result

    def create_order(self, value):
        sequence = self.connection.exec_driver_sql('SELECT coalesce(max(sequence),0)+1 FROM orders').scalar_one()
        self.connection.exec_driver_sql('INSERT INTO orders VALUES (?,?,?,?,?,?,?,?,?,?)',
            (value.order_id,value.run_id,value.request_id,value.plan.quote_id,value.plan.quote_revision,
             sequence,value.version,value.status,value.plan.due_date.isoformat(),value.model_dump_json()))
        for line in value.plan.lines:
            self.connection.exec_driver_sql('INSERT INTO order_lines VALUES (?,?,?,?,?,?,?,?,?)',
                (value.order_id,line.line_id,line.item_name,line.quantity,line.held_units,line.purchase_quantity,
                 str(line.purchase_cost),line.available_date.isoformat(),'PENDING'))
        self.bump()

    def update_order(self, value, expected_version):
        changed = self.connection.exec_driver_sql('''UPDATE orders SET version=?,status=?,result_json=?
            WHERE order_id=? AND version=?''',(value.version,value.status,value.model_dump_json(),value.order_id,expected_version))
        if changed.rowcount != 1:
            raise SettlementError('ORDER_VERSION_CONFLICT')
        if value.status not in ACTIVE:
            self.connection.exec_driver_sql('UPDATE order_lines SET status=? WHERE order_id=?',
                ('CANCELLED' if value.status=='CANCELLED' else 'SETTLED',value.order_id))
        self.bump()

    def validate_ownership(self, value):
        rows = self.connection.exec_driver_sql('''SELECT line_id,item_name,quantity,held_units,purchase_quantity,
            purchase_cost,available_date,status FROM order_lines WHERE order_id=? ORDER BY line_id''',(value.order_id,)).fetchall()
        expected = sorted((l.line_id,l.item_name,l.quantity,l.held_units,l.purchase_quantity,str(l.purchase_cost),
                           l.available_date.isoformat(),'PENDING') for l in value.plan.lines)
        if [tuple(r) for r in rows] != expected:
            raise SettlementError('ORDER_OWNERSHIP_INVALID')

    def due_orders(self, value):
        rows = self.connection.exec_driver_sql('''SELECT order_id FROM orders
            WHERE status IN ('AWAITING_SUPPLY','READY_TO_SETTLE') AND due_date<=?
            ORDER BY due_date,sequence''',(value.isoformat(),)).fetchall()
        return [self.order(row[0]) for row in rows]

    def latest_approval(self, plan, scope):
        row = self.connection.exec_driver_sql('''SELECT result_json FROM approvals
            WHERE run_id=? AND request_id=? AND plan_hash=? AND scope=? ORDER BY rowid DESC LIMIT 1''',
            (plan.run_id,plan.request_id,plan.plan_hash,scope)).fetchone()
        return Approval.model_validate_json(row[0]) if row else None

    def save_approval(self, value):
        self.connection.exec_driver_sql('INSERT INTO approvals VALUES (?,?,?,?,?,?)',
            (value.approval_id,value.run_id,value.request_id,value.plan_hash,value.scope,value.model_dump_json()))

    def post(self, batch, effective_at, order_id):
        return self.helpers._commit_bound(self.connection,batch,effective_at,owned_order_id=order_id)

    def bump(self):
        self.connection.exec_driver_sql('UPDATE source_manifest SET settlement_version=settlement_version+1')

    def advance_clock(self, value):
        self.connection.exec_driver_sql('UPDATE source_manifest SET settlement_date=?',(value.isoformat(),))

    def event(self, action_id, kind, business_date, detail):
        self.connection.exec_driver_sql('''INSERT INTO fulfillment_events
            (action_id,event_type,business_date,audit_utc,detail_json) VALUES (?,?,?,?,?)''',
            (action_id,kind,business_date.isoformat(),datetime.now(timezone.utc).isoformat(),json.dumps(detail)))

    def counts(self):
        return {name:self.connection.exec_driver_sql(f'SELECT count(*) FROM {name}').scalar_one()
                for name in ('orders','order_lines','approvals','fulfillment_events','transactions','action_receipts')}
