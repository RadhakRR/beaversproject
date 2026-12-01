"""Workflow claims, bounded checkpoints and outcomes in existing control tables."""

from contextlib import contextmanager
import hashlib
import json

from beavers_choice.domain.models.fulfillment import FulfillmentError, WorkflowResult
from beavers_choice.domain.models.quotations import QuotationAssessment
from beavers_choice.domain.models.quotations import SalesRequest
from beavers_choice.domain.models.fulfillment_workspace import FulfillmentRunView, RequestSummary
from beavers_choice.persistence.repositories.quotations import SqlAlchemyQuotationRepository
from beavers_choice.persistence.repositories.settlement import SqlAlchemySettlementRepository


class SqlAlchemyFulfillmentRepository:
    def __init__(self, settlement: SqlAlchemySettlementRepository):
        self.settlement=settlement
        self.helpers=settlement.helpers
        self.path=self.helpers.path

    @staticmethod
    def key(action_id, step):
        return 'W7-'+hashlib.sha256((action_id+'\0'+step).encode()).hexdigest()

    def _get(self, connection, key, fingerprint):
        row=connection.exec_driver_sql('SELECT fingerprint,kind,result_json FROM action_receipts WHERE action_id=?',(key,)).fetchone()
        if row and (row[0]!=fingerprint or row[1]!='FULFILLMENT_WORKFLOW'):
            raise FulfillmentError('WORKFLOW_ACTION_CONFLICT')
        return json.loads(row[2]) if row else None

    def _put(self, connection, key, fingerprint, payload):
        prior=self._get(connection,key,fingerprint)
        if prior is not None:
            if prior!=payload:raise FulfillmentError('WORKFLOW_CHECKPOINT_CONFLICT')
            return
        connection.exec_driver_sql("INSERT INTO action_receipts VALUES (?,?,'FULFILLMENT_WORKFLOW',?)",
            (key,fingerprint,json.dumps(payload,sort_keys=True)))

    def claim(self, action_id, fingerprint):
        with self.settlement.unit_of_work() as session:
            key=self.key(action_id,'claim')
            if self._get(session.connection,key,fingerprint) is None:
                self._put(session.connection,key,fingerprint,{'claimed':True})
                session.event(action_id,'WORKFLOW_STARTED',session_date(session),{'fingerprint':fingerprint})
            saved=self._get(session.connection,self.key(action_id,'result'),fingerprint)
            return WorkflowResult.model_validate(saved) if saved else None

    def checkpoint(self, action_id, fingerprint, step):
        with self.helpers._session() as connection:
            return self._get(connection,self.key(action_id,step),fingerprint)

    def save_checkpoint(self, action_id, fingerprint, step, payload):
        with self.helpers._session() as connection:
            self._put(connection,self.key(action_id,step),fingerprint,payload)

    def finish(self, result, fingerprint):
        with self.settlement.unit_of_work() as session:
            self._put(session.connection,self.key(result.action_id,'result'),fingerprint,result.model_dump(mode='json'))
            session.event(result.action_id,'WORKFLOW_COMPLETED',session_date(session),{'operation':result.operation})

    def failure(self, action_id, code, tool_trace):
        with self.settlement.unit_of_work() as session:
            session.event(action_id,'WORKFLOW_FAILED',session_date(session),{'error_code':code,'tool_trace':tool_trace})

    def assessment(self, command):
        with self.settlement.unit_of_work() as session:
            return session.quote(command)

    def business_date(self):
        with self.settlement.unit_of_work() as session:
            return session.clock()

    def counts(self):
        with self.helpers._session() as connection:
            return {name:connection.exec_driver_sql(f'SELECT count(*) FROM {name}').scalar_one()
                for name in ('inventory','transactions','quotes','quote_requests','runs','requests',
                    'quotations','orders','order_lines','approvals','fulfillment_events','action_receipts')}

    def quotation_repository(self, action_id, fingerprint):
        return _CheckpointQuotationRepository(self,action_id,fingerprint)

    def workspace_run(self, run_id):
        with self.settlement.unit_of_work() as session:
            rows=session.connection.exec_driver_sql('''SELECT r.request_id,r.source_row,r.request_json,
                q.assessment_json,o.status FROM requests r
                LEFT JOIN quotations q ON q.run_id=r.run_id AND q.request_id=r.request_id
                  AND q.revision=(SELECT max(q2.revision) FROM quotations q2 WHERE q2.run_id=r.run_id AND q2.request_id=r.request_id)
                LEFT JOIN orders o ON o.run_id=r.run_id AND o.request_id=r.request_id
                WHERE r.run_id=? ORDER BY r.source_row''',(run_id,)).fetchall()
            return FulfillmentRunView(run_id=run_id,business_date=session.clock(),requests=tuple(
                RequestSummary(request_id=r[0],source_row=r[1],request_date=SalesRequest.model_validate_json(r[2]).request_date,
                    outcome=r[4] or (QuotationAssessment.model_validate_json(r[3]).quote.status if r[3] else 'RECEIVED')) for r in rows))

    def workspace_request(self, run_id, request_id):
        with self.settlement.unit_of_work() as session:
            row=session.connection.exec_driver_sql('SELECT request_json FROM requests WHERE run_id=? AND request_id=?',(run_id,request_id)).fetchone()
            if not row:raise FulfillmentError('FULFILLMENT_REQUEST_NOT_FOUND')
            latest=session.connection.exec_driver_sql('''SELECT assessment_json FROM quotations
                WHERE run_id=? AND request_id=? ORDER BY revision DESC LIMIT 1''',(run_id,request_id)).fetchone()
            result=session.connection.exec_driver_sql('''SELECT result_json FROM action_receipts
                WHERE kind='FULFILLMENT_WORKFLOW' AND json_extract(result_json,'$.action_id') IS NOT NULL
                  AND json_extract(result_json,'$.assessment.request.run_id')=?
                  AND json_extract(result_json,'$.assessment.request.request_id')=? ORDER BY rowid DESC LIMIT 1''',(run_id,request_id)).fetchone()
            return (SalesRequest.model_validate_json(row[0]),QuotationAssessment.model_validate_json(latest[0]) if latest else None,
                session.existing(run_id,request_id),WorkflowResult.model_validate_json(result[0]) if result else None)

    def workspace_approvals(self, plan):
        with self.settlement.unit_of_work() as session:
            return tuple(value for scope in plan.required_approvals if (value:=session.latest_approval(plan,scope)) is not None)


def session_date(session):
    from datetime import date
    return date.fromisoformat(session.clock())


class _CheckpointQuotationRepository:
    """A refreshed quote and its workflow checkpoint share the quotation transaction."""
    def __init__(self, owner, action_id, fingerprint):
        self.owner,self.action_id,self.fingerprint=owner,action_id,fingerprint
        self.base=owner.settlement.quotations

    @property
    def catalog(self):return self.base.catalog

    @contextmanager
    def unit_of_work(self):
        with self.base.unit_of_work() as session:
            yield _CheckpointQuotationSession(session,self)


class _CheckpointQuotationSession:
    def __init__(self, session, owner):self.session,self.owner=session,owner
    def __getattr__(self, name):return getattr(self.session,name)
    def save(self, assessment: QuotationAssessment):
        self.session.save(assessment)
        o=self.owner
        o.owner._put(self.session.connection,o.owner.key(o.action_id,'quote_effect'),o.fingerprint,
            assessment.model_dump(mode='json'))
