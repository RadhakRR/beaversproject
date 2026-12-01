"""Deterministic tool selection for real five-agent execution; no network client."""

import json
from smolagents import Model
from smolagents.models import MessageRole
from beavers_choice.llm.models import _text, _tool_call


class OfflineFulfillmentModel(Model):
    def __init__(self, tool_names):
        super().__init__(model_id='offline-fulfillment-v1')
        self.tool_names=tuple(tool_names)

    def generate(self, messages, **kwargs):
        observations=[json.loads(_text(m).removeprefix('Observation:\n').strip())
            for m in messages if m.role==MessageRole.TOOL_RESPONSE]
        index=len(observations)
        if index<len(self.tool_names):
            return _tool_call(self.tool_names[index],{},f'fulfillment-{index}')
        return _tool_call('final_answer',{'answer':observations[-1]},'fulfillment-final')
