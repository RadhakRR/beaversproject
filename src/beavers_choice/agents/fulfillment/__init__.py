"""Exactly five fulfillment agents; the legacy registry is never composed here."""

from beavers_choice.agents.fulfillment.runtime import (
    OrchestratorAgent, InventorySupplyAgent, QuotationAgent,
    SalesFinanceAgent, CustomerCommunicationAgent,
)

__all__=['OrchestratorAgent','InventorySupplyAgent','QuotationAgent','SalesFinanceAgent','CustomerCommunicationAgent']
