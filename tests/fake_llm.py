"""A scripted stand-in for the LLM, so the end-to-end test needs no API key."""

import re
import uuid

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult


class ScriptedModel(BaseChatModel):
    @property
    def _llm_type(self) -> str:
        return "scripted"

    def bind_tools(self, tools, **kwargs):
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        last = messages[-1]
        if isinstance(last, ToolMessage):
            msg = AIMessage(content=f"Tool said: {last.content[:400]}")
        else:
            text = last.content if isinstance(last, HumanMessage) else ""
            call = None
            if m := re.search(r"buy\s+(P\d)", text, re.I):
                call = ("buy_product", {"product_id": m.group(1), "gift_message": "Happy holidays!"})
            elif re.search(r"\b(find|search)\b", text, re.I):
                call = ("search_products", {"query": "jersey", "max_price_lkr": 15000})
            elif "my orders" in text.lower():
                call = ("my_orders", {})
            if call:
                msg = AIMessage(content="", tool_calls=[{"name": call[0], "args": call[1], "id": uuid.uuid4().hex}])
            else:
                msg = AIMessage(content="I can search the store and buy gifts for you.")
        return ChatResult(generations=[ChatGeneration(message=msg)])


def fake_model():
    return ScriptedModel()
