"""Opt-in text entry point and isolated composition; no legacy startup changes."""

import argparse
from contextlib import contextmanager
import json
from pathlib import Path
import re
import sys

from pydantic import ValidationError
from beavers_choice.config import Settings
from beavers_choice.domain.models.fulfillment import FulfillmentError, WorkflowCommand
from beavers_choice.domain.models.settlement import SettlementActor
from beavers_choice.persistence.initialization import DEFAULT_DATABASE, initialize_store
from beavers_choice.persistence.repositories.helper_operations import SqlAlchemyHelperRepository
from beavers_choice.persistence.repositories.quotations import SqlAlchemyQuotationRepository
from beavers_choice.persistence.repositories.settlement import SqlAlchemySettlementRepository
from beavers_choice.persistence.repositories.fulfillment import SqlAlchemyFulfillmentRepository
from beavers_choice.workflow.fulfillment import FulfillmentWorkflow


@contextmanager
def open_workflow(database=DEFAULT_DATABASE, *, settings=None, model_factory=None):
    # Caller explicitly initializes a new store; opening never seeds or replaces it.
    helpers=SqlAlchemyHelperRepository(Path(database))
    workflow=None
    try:
        repository=SqlAlchemyFulfillmentRepository(SqlAlchemySettlementRepository(SqlAlchemyQuotationRepository(helpers)))
        workflow=FulfillmentWorkflow(repository,settings=settings,model_factory=model_factory)
        yield workflow
    finally:
        if workflow:workflow.close()
        helpers.close()


def main(argv=None):
    parser=argparse.ArgumentParser(description='Five-agent simulated fulfillment. One JSON command per input line; offline by default.')
    parser.add_argument('--database',type=Path,default=DEFAULT_DATABASE)
    parser.add_argument('--initialize',action='store_true',help='Explicitly initialize a new isolated database, or verify an existing one; never reseed.')
    parser.add_argument('--mode',choices=('offline','live'),default='offline')
    parser.add_argument('--input',type=Path,help='UTF-8 JSON-lines commands; defaults to stdin. Does not read the official dataset.')
    parser.add_argument('--operator',action='store_true',help='Include private workflow/financial evidence instead of just the customer response.')
    parser.add_argument('--actor',help='Explicit local simulation operator identity, not production authentication.')
    parser.add_argument('--roles',nargs='*',default=[],choices=('manager','sales_operator','warehouse_operator'))
    args=parser.parse_args(argv)
    status=0
    try:
        settings=Settings(llm_enabled=False) if args.mode=='offline' else Settings()
        if args.mode=='live' and not settings.llm_enabled:
            raise FulfillmentError('LIVE_MODE_DISABLED')
        if bool(args.actor)!=bool(args.roles):raise FulfillmentError('OPERATOR_CONTEXT_REQUIRED')
        actor=SettlementActor(args.actor,tuple(args.roles)) if args.actor else None
        if args.initialize:initialize_store(args.database)
        with open_workflow(args.database,settings=settings) as workflow:
            source=args.input.open(encoding='utf-8-sig') if args.input else sys.stdin
            try:
                for line in source:
                    if not line.strip():continue
                    try:
                        command=WorkflowCommand.model_validate_json(line)
                        result=workflow.execute(command,actor=actor)
                        if not result.success:status=1
                        payload=result.model_dump(mode='json') if args.operator else dict(
                            action_id=result.action_id,success=result.success,request_replayed=result.request_replayed,
                            response=result.response.model_dump(mode='json'),
                            recovery_required=result.business_actions_may_have_committed)
                    except Exception as error:
                        code='INVALID_WORKFLOW_COMMAND' if isinstance(error,ValidationError) else getattr(error,'code','WORKFLOW_COMMAND_FAILED')
                        if not re.fullmatch('[A-Z][A-Z0-9_]{0,79}',code):code='WORKFLOW_COMMAND_FAILED'
                        payload=dict(success=False,error_code=code);status=1
                    print(json.dumps(payload))
            finally:
                if args.input:source.close()
    except Exception as error:
        code=getattr(error,'code','FULFILLMENT_STARTUP_FAILED')
        if not isinstance(code,str) or not re.fullmatch('[A-Z][A-Z0-9_]{0,79}',code):code='FULFILLMENT_STARTUP_FAILED'
        print(json.dumps(dict(success=False,error_code=code)))
        return 1
    return status
