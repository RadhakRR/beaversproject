"""Typed fulfillment-only HTTP client; no legacy session, database or model access."""

from urllib.parse import quote
from beavers_choice.domain.models.fulfillment import WorkflowResult
from beavers_choice.domain.models.fulfillment_workspace import (
    FulfillmentRunView, OperatorRequestView, PublicRequestView, PublicWorkflowResponse, WorkspaceInitialized,
)
from beavers_choice.domain.models.settlement import FinancialSnapshot
from beavers_choice.ui.client import ApiClient


class FulfillmentClient(ApiClient):
    def __init__(self, base_url, run_id, *, actor='', roles=(), transport=None, timeout=300):
        super().__init__(base_url,transport=transport,timeout=timeout)
        self.run_id,self.actor,self.roles=run_id,actor,tuple(roles)

    def _headers(self, operator=False):
        result={'X-Fulfillment-Run':self.run_id}
        if operator:result.update({'X-Fulfillment-Actor':self.actor,'X-Fulfillment-Roles':','.join(self.roles)})
        return result

    def _path(self, operator=False):
        return '/api/fulfillment/'+('operator/' if operator else '')+'runs/'+quote(self.run_id,safe='')

    def run(self):
        return self._request('GET',self._path(),FulfillmentRunView,extra_headers=self._headers())

    def request_view(self, request_id, *, operator=False,line_ids=None,business_date=None):
        return self._request('GET',self._path(operator)+'/requests/'+quote(request_id,safe=''),
            OperatorRequestView if operator else PublicRequestView,extra_headers=self._headers(operator),
            params={'line_ids':list(line_ids),'business_date':business_date.isoformat()} if operator and line_ids else None)

    def execute(self, command, *, operator=False):
        return self._request('POST',self._path(operator)+'/commands',WorkflowResult if operator else PublicWorkflowResponse,
            payload=command.model_dump(mode='json'),extra_headers=self._headers(operator))

    def financial(self):
        return self._request('GET','/api/fulfillment/operator/financial',FinancialSnapshot,extra_headers=self._headers(True))

    def initialize(self):
        return self._request('POST','/api/fulfillment/initialize',WorkspaceInitialized,
            payload={'confirmation':True},extra_headers=self._headers(True))
