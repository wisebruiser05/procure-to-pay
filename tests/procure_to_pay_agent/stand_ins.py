"""Stand-ins for the agent tests: a scripted model (no AI, no network, no cost)."""

from langchain_core.messages import AIMessage


class FakeRateLimit(Exception):
    """What Groq's client raises on 'too many requests': status 429, and how long to wait."""

    status_code = 429

    def __init__(self, retry_after: str | None = "1", message: str = "Error code: 429 - rate limit reached"):
        super().__init__(message)
        self.response = type("Response", (), {"headers": {"retry-after": retry_after} if retry_after else {}})()


class FakeTimeout(Exception):
    """Named like the clients' own timeout errors (APITimeoutError)."""


FakeTimeout.__name__ = "APITimeoutError"


class ScriptedChatModel:
    """Answers each call with the next scripted item: a text, or an error to raise. Keeps what it was sent."""

    def __init__(self, *script):
        self.script, self.received, self.tools_offered = list(script), [], None

    def bind_tools(self, tools, **_):
        self.tools_offered = tools
        return self

    async def ainvoke(self, messages, **_):
        self.received.append(list(messages))
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        if isinstance(item, AIMessage):
            return item
        return AIMessage(content=item, usage_metadata={"input_tokens": 100, "output_tokens": 20, "total_tokens": 120})


def look_up(tool: str, **arguments) -> AIMessage:
    """A scripted model turn that asks for one look-up."""
    return AIMessage(content="", tool_calls=[{"name": tool, "args": arguments, "id": f"call-{tool}-{len(arguments)}",
                                              "type": "tool_call"}])


class ThoughtfulStandIn(ScriptedChatModel):
    """Answers the way a good model would, by looking at what it is asked: Intake gets the invoice it is
    shown, Exceptions a plain explanation, the scope check a fair verdict, the question agent one look-up
    and then an answer. Pictures (the vision model) still follow the script, in order."""

    def __init__(self, invoices: dict[str, str], *picture_script):
        super().__init__(*picture_script)
        self.invoices = invoices  # invoice number -> what a good model reads (JSON)

    async def ainvoke(self, messages, **_):
        from langchain_core.messages import ToolMessage

        instructions = messages[0].content
        data = messages[1].content if isinstance(messages[1].content, str) else ""
        if not isinstance(messages[1].content, str) or "You are Intake" not in instructions and self.script:
            return await super().ainvoke(messages)
        self.received.append(list(messages))
        if "You are Intake" in instructions:
            return AIMessage(content=next(reading for number, reading in self.invoices.items() if number in data))
        if "You are Exceptions" in instructions:
            return AIMessage(content='{"summary": "Explained from the failed checks.", "next_steps": [], "citations": []}')
        if "in scope" in instructions:
            return AIMessage(content='{"in_scope": %s}' % ("false" if "poem" in data else "true"))
        results = " ".join(message.content for message in messages if isinstance(message, ToolMessage))
        if not results:
            if "GFP-INV-3301" in data:
                return look_up("search_invoices", text="GFP-INV-3301")
            return look_up("search_documents", question="unit price difference allowed against the PO")
        if "GFP-INV-3301" in data:
            return AIMessage(content="It is on hold because no goods receipt exists yet for PO-1010.")
        return AIMessage(content="The unit price may differ from the PO by at most ±2% (ap-policy.pdf §AP-4.1).")
