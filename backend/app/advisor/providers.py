"""The model behind the advisor, behind one small interface so the loop doesn't care
which it is. ADVISOR_PROVIDER picks one:

  openai     OpenAI's Responses API (ADVISOR_MODEL, default gpt-6.1-terra)
  anthropic  Claude's Messages API (default claude-opus-5-5)
  scripted   a stand-in that follows a script instead of calling a model, for tests,
             offline eval runs and the end-to-end browser test

Conversation history is stored as each provider's own items. A user message is the
same for all of them; assistant output and tool results are tagged with the provider
that wrote them, so a conversation carried over from another provider keeps the
student's words and drops the other model's turns.
"""

import json
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field

from app.config import Settings

# Claude models that take the server-side fallback on a refusal
FALLBACK_MODELS = (
    "claude-opus-5-5",
    "claude-opus-5",
    "claude-sonnet-5-5",
    "claude-fable-5-2",
    "claude-fable-5-1",
)


@dataclass
class Call:
    id: str
    name: str
    args: dict


@dataclass
class Step:
    """What one model call produced."""

    calls: list[Call] = field(default_factory=list)
    model: str = ""
    input_tokens: int = 0  # all of it, cached or not
    output_tokens: int = 0
    cached_tokens: int = 0
    refused: bool = False
    error: str | None = None  # the call finished but its output can't be used
    stored: list[dict] = field(default_factory=list)  # history items for this output


class Chat:
    """One advisor turn's conversation with the model."""

    def __init__(self, settings: Settings, system: str, context: str, tools: list[dict]):
        self.settings = settings
        self.system = system
        self.context = context
        self.tools = tools
        self.last = Step()

    def start(self, history: list[dict], user_text: str) -> None:
        raise NotImplementedError

    def stream(self) -> AsyncIterator[str]:
        """Text as it arrives; afterwards `last` holds the rest of the step."""
        raise NotImplementedError

    def add_results(self, results: list[tuple[Call, str, bool]]) -> list[dict]:
        """Send tool results (call, output, is_error) back; returns the history items."""
        raise NotImplementedError


def configured(settings: Settings) -> str | None:
    """Why the advisor can't run, or None when it can."""
    if settings.advisor_provider == "openai" and not settings.openai_api_key:
        return "The advisor isn't configured (OPENAI_API_KEY is not set)."
    return None


def chat(settings: Settings, system: str, context: str, tools: list[dict]) -> Chat:
    kind = {"openai": OpenAIChat, "anthropic": ClaudeChat, "scripted": ScriptedChat}
    return kind[settings.advisor_provider](settings, system, context, tools)


async def complete(settings: Settings, instructions: str, prompt: str, schema=None) -> str:
    """One plain request, no tools: the eval's judge and simulated student, and reading
    pasted history. With `schema`, the reply is JSON matching it."""
    if settings.advisor_provider == "anthropic":
        import anthropic

        kwargs = {}
        if schema is not None:
            kwargs["output_config"] = {
                "effort": "low",
                "format": {"type": "json_schema", "schema": schema},
            }
        else:
            kwargs["output_config"] = {"effort": "low"}
        client = anthropic.AsyncAnthropic(api_key=settings.anthropic_api_key or None)
        r = await client.messages.create(
            model=settings.model,
            max_tokens=16000,
            system=instructions,
            messages=[{"role": "user", "content": prompt}],
            **kwargs,
        )
        if r.stop_reason == "refusal":
            return ""
        return "".join(b.text for b in r.content if b.type == "text")
    if settings.advisor_provider == "scripted":
        return SCRIPTED_COMPLETE(instructions, prompt)
    import openai

    client = openai.AsyncOpenAI(api_key=settings.openai_api_key)
    kwargs = {}
    if schema is not None:
        fmt = {"type": "json_schema", "name": "reply", "schema": schema, "strict": True}
        kwargs["text"] = {"format": fmt}
    r = await client.responses.create(
        model=settings.model,
        instructions=instructions,
        input=prompt,
        reasoning={"effort": "low"},
        store=False,
        **kwargs,
    )
    return r.output_text


def _mine(item: dict, provider: str) -> bool:
    """A student's message belongs to every provider; anything else to the one that wrote
    it. Untagged items are OpenAI's (the only provider before others were added)."""
    said = item.get("role") == "user" and isinstance(item.get("content"), str)
    return said or item.get("provider", "openai") == provider


# OpenAI -----------------------------------------------------------------------------


class OpenAIChat(Chat):
    def start(self, history, user_text):
        self.items = [i for i in history if _mine(i, "openai")]
        self.items = [{k: v for k, v in i.items() if k != "provider"} for i in self.items]
        self.items.append({"role": "user", "content": user_text})

    async def stream(self):
        import openai

        client = openai.AsyncOpenAI(api_key=self.settings.openai_api_key)
        async with client.responses.stream(
            model=self.settings.model,
            instructions=self.system + "\n\n" + self.context,
            input=self.items,
            tools=self.tools,
            reasoning={"effort": self.settings.advisor_effort},
            store=False,
            include=["reasoning.encrypted_content"],
        ) as stream:
            async for event in stream:
                if event.type == "response.output_text.delta":
                    yield event.delta
            final = await stream.get_final_response()

        output = [o.model_dump(mode="json", exclude_none=True) for o in final.output]
        self.items += output
        usage = final.usage
        calls = []
        for o in final.output:
            if o.type == "function_call":
                try:
                    args = json.loads(o.arguments or "{}")
                except ValueError:
                    args = {}
                calls.append(Call(o.call_id, o.name, args))
        self.last = Step(
            calls=calls,
            model=final.model,
            input_tokens=usage.input_tokens if usage else 0,
            output_tokens=usage.output_tokens if usage else 0,
            cached_tokens=usage.input_tokens_details.cached_tokens if usage else 0,
            refused=any(
                c.type == "refusal" for o in final.output if o.type == "message" for c in o.content
            ),
            stored=output,
        )

    def add_results(self, results):
        items = [
            {
                "type": "function_call_output",
                "call_id": call.id,
                "output": f"Error: {text}" if error else text,
            }
            for call, text, error in results
        ]
        self.items += items
        return items


# Claude -----------------------------------------------------------------------------


class ClaudeChat(Chat):
    """Claude with adaptive thinking at the configured effort. The fixed instructions are
    cached; the plan and profile context, which changes every turn, comes after them.
    Claude's output goes back into the conversation exactly as it came (thinking blocks
    included), which the API requires within a turn."""

    def start(self, history, user_text):
        self.messages = [
            {k: v for k, v in i.items() if k != "provider"}
            for i in history
            if _mine(i, "anthropic")
        ]
        self.messages.append({"role": "user", "content": user_text})

    def _tools(self) -> list[dict]:
        return [
            {
                "name": t["name"],
                "description": t["description"],
                "input_schema": t["parameters"],
                # inputs stream as they're written; the MCP layer validates each one
                "eager_input_streaming": True,
            }
            for t in self.tools
        ]

    async def stream(self):
        import anthropic

        client = anthropic.AsyncAnthropic(api_key=self.settings.anthropic_api_key or None)
        model = self.settings.model
        kwargs = dict(
            model=model,
            max_tokens=64000,
            system=[
                {"type": "text", "text": self.system, "cache_control": {"type": "ephemeral"}},
                {"type": "text", "text": self.context},
            ],
            tools=self._tools(),
            messages=self.messages,
            thinking={"type": "adaptive"},
            output_config={"effort": self.settings.advisor_effort},
            cache_control={"type": "ephemeral"},
        )
        if model in FALLBACK_MODELS:
            # on a refusal, the API reruns the request on a fallback model
            kwargs.update(betas=["server-side-fallback-2026-07-01"], fallbacks="default")
        try:
            async with client.beta.messages.stream(**kwargs) as stream:
                async for event in stream:
                    if event.type == "content_block_delta" and event.delta.type == "text_delta":
                        yield event.delta.text
                final = await stream.get_final_message()
        except ValueError:
            # a tool input that isn't JSON at all; nothing usable came back
            self.last = Step(model=model, error="The advisor's reply came back garbled.")
            return

        content = [b.model_dump(mode="json", exclude_none=True) for b in final.content]
        stored = [{"provider": "anthropic", "role": "assistant", "content": content}]
        self.messages.append({"role": "assistant", "content": content})
        usage = final.usage
        cached = (usage.cache_read_input_tokens or 0) if usage else 0
        written = (usage.cache_creation_input_tokens or 0) if usage else 0
        step = Step(
            model=final.model,
            input_tokens=(usage.input_tokens + cached + written) if usage else 0,
            output_tokens=usage.output_tokens if usage else 0,
            cached_tokens=cached,
            stored=stored,
        )
        if final.stop_reason == "refusal":
            step.refused = True
        elif final.stop_reason == "max_tokens" and any(b.type == "tool_use" for b in final.content):
            step.error = "The advisor ran out of room mid-reply."  # a tool input cut short
        else:
            step.calls = [
                Call(b.id, b.name, b.input if isinstance(b.input, dict) else {})
                for b in final.content
                if b.type == "tool_use"
            ]
        self.last = step

    def add_results(self, results):
        blocks = [
            {"type": "tool_result", "tool_use_id": call.id, "content": text, "is_error": error}
            for call, text, error in results
        ]
        self.messages.append({"role": "user", "content": blocks})
        return [{"provider": "anthropic", "role": "user", "content": blocks}]


# scripted ---------------------------------------------------------------------------

# A script is called once per model call with the student's message and the tool
# results so far this turn ([(tool name, result data)]); it returns the reply text and
# the tool calls to make ([(name, args)]). Tests swap SCRIPT for their own.
Script = Callable[[str, list[tuple[str, object]]], tuple[str, list[tuple[str, dict]]]]


def default_script(user_text: str, results: list[tuple[str, object]]):
    """Look at the plan and ask the solver to make a term lighter, heaviest first, until
    one works; then say what happened. Enough for the browser test to get a real
    proposal to apply and undo."""
    if not results:
        return "", [("get_plan_state", {})]
    loads: dict[str, int] = {}
    for p in results[0][1]["plan"]["placements"]:
        if p.get("status") == "planned":
            loads[p["term"]] = loads.get(p["term"], 0) + p["credits"]
    terms = sorted(loads, key=lambda t: -loads[t])
    tried = [data for name, data in results if name == "repair_plan"]
    if tried and tried[-1].get("status") == "solved":
        return "Here's a lighter version of that semester. Apply it if it looks right.", []
    if len(tried) < len(terms):
        term = terms[len(tried)]
        request = {"lighter_terms": [term]}
        return "", [("repair_plan", {"summary": f"Make {term} lighter", "request": request})]
    return "I couldn't find a semester that can get lighter without breaking something.", []


def default_complete(instructions: str, prompt: str) -> str:
    return ""


SCRIPT: Script = default_script
SCRIPTED_COMPLETE: Callable[[str, str], str] = default_complete


class ScriptedChat(Chat):
    def start(self, history, user_text):
        self.user_text = user_text
        self.results: list[tuple[str, object]] = []
        self.n = 0

    async def stream(self):
        text, calls = SCRIPT(self.user_text, self.results)
        if text:
            yield text
        self.n += 1
        self.calls = [
            Call(f"call-{self.n}-{i}", name, args) for i, (name, args) in enumerate(calls)
        ]
        self.last = Step(
            calls=self.calls,
            model="scripted",
            stored=[{"provider": "scripted", "role": "assistant", "content": text}],
        )

    def add_results(self, results):
        for call, text, error in results:
            try:
                data = json.loads(text)
            except ValueError:
                data = text
            self.results.append((call.name, {"error": text} if error else data))
        return [{"provider": "scripted", "role": "tool", "content": len(results)}]
