"""The advisor's model providers: the scripted stand-in through a real turn, and the
shape of what goes to Claude, against a fake client."""

import json
from types import SimpleNamespace

import pytest
from tests.test_api import onboard

from app.advisor import providers
from app.config import get_settings


def events(client, auth, message, conversation_id=None):
    body = {"message": message}
    if conversation_id:
        body["conversation_id"] = conversation_id
    with client.stream("POST", "/api/chat", json=body, headers=auth) as res:
        lines = [line for line in res.iter_lines() if line.startswith("data:")]
    return [json.loads(line[5:]) for line in lines]


@pytest.fixture
def provider(monkeypatch):
    def use(name, model=""):
        monkeypatch.setattr(get_settings(), "advisor_provider", name)
        monkeypatch.setattr(get_settings(), "advisor_model", model)

    return use


def test_the_scripted_advisor_makes_a_real_proposal(client, auth, provider):
    onboard(client, auth)
    provider("scripted")
    out = events(client, auth, "Can you make my heaviest semester lighter?")
    kinds = [e["type"] for e in out]
    tools = [e["name"] for e in out if e["type"] == "tool_start"]
    assert tools == ["get_plan_state", "repair_plan"]
    assert "proposal" in kinds and kinds[-1] == "done" and "error" not in kinds
    proposal = next(e["proposal"] for e in out if e["type"] == "proposal")
    assert proposal["ops"] and not [v for v in proposal["violations"] if v["blocking"]]


def test_a_script_can_be_swapped_in(client, auth, provider, monkeypatch):
    onboard(client, auth)
    provider("scripted")
    monkeypatch.setattr(providers, "SCRIPT", lambda text, results: (f"echo: {text}", []))
    out = events(client, auth, "hello")
    assert "".join(e["delta"] for e in out if e["type"] == "text") == "echo: hello"


# Claude, against a fake client --------------------------------------------------------


class Block(SimpleNamespace):
    def model_dump(self, mode=None, exclude_none=False):
        return {k: v for k, v in vars(self).items() if not (exclude_none and v is None)}


def message(blocks, stop="end_turn"):
    usage = SimpleNamespace(
        input_tokens=100,
        cache_read_input_tokens=900,
        cache_creation_input_tokens=0,
        output_tokens=50,
    )
    return SimpleNamespace(content=blocks, usage=usage, stop_reason=stop, model="claude-opus-5-5")


class FakeClaude:
    """Replays the given messages in order and keeps every request it was sent."""

    def __init__(self, replies):
        self.replies = list(replies)
        self.requests = []
        self.beta = SimpleNamespace(messages=SimpleNamespace(stream=self.stream))

    def __call__(self, **kwargs):
        return self

    def stream(self, **kwargs):
        self.requests.append(json.loads(json.dumps(kwargs, default=str)))
        reply = self.replies.pop(0)
        fake = self

        class Stream:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                return False

            def __aiter__(self):
                async def gen():
                    for b in reply.content:
                        if b.type == "text":
                            delta = SimpleNamespace(type="text_delta", text=b.text)
                            yield SimpleNamespace(type="content_block_delta", delta=delta)

                return gen()

            async def get_final_message(self):
                return reply

        fake.last = Stream()
        return fake.last


@pytest.fixture
def claude(monkeypatch, provider):
    import anthropic

    def install(*replies):
        fake = FakeClaude(replies)
        monkeypatch.setattr(anthropic, "AsyncAnthropic", fake)
        provider("anthropic")
        return fake

    return install


def test_claude_gets_cached_instructions_tools_and_its_own_output_back(client, auth, claude):
    onboard(client, auth)
    thinking = Block(type="thinking", thinking="", signature="sig")
    call = Block(type="tool_use", id="toolu_1", name="get_plan_state", input={})
    fake = claude(
        message([thinking, call], stop="tool_use"),
        message([Block(type="text", text="Your plan looks fine.")]),
    )
    out = events(client, auth, "How's my plan?")
    assert "".join(e["delta"] for e in out if e["type"] == "text") == "Your plan looks fine."

    first, second = fake.requests
    assert first["model"] == "claude-opus-5-5"
    assert first["thinking"] == {"type": "adaptive"}
    assert first["output_config"] == {"effort": "medium"}
    assert first["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert "cache_control" not in first["system"][1]  # the per-turn context
    assert first["fallbacks"] == "default"
    assert all(t["eager_input_streaming"] and "input_schema" in t for t in first["tools"])
    # the second call carries Claude's first reply unchanged, then the tool result
    assert second["messages"][-2] == {
        "role": "assistant",
        "content": [vars(thinking), vars(call)],
    }
    result = second["messages"][-1]["content"][0]
    assert result["type"] == "tool_result" and result["tool_use_id"] == "toolu_1"
    assert not result["is_error"]


def test_a_refusal_or_a_cut_off_tool_call_runs_no_tools(client, auth, claude):
    onboard(client, auth)
    claude(message([Block(type="text", text="")], stop="refusal"))
    out = events(client, auth, "hi")
    assert [e["type"] for e in out if e["type"] in ("error", "tool_start")] == ["error"]

    call = Block(type="tool_use", id="toolu_2", name="get_plan_state", input={})
    claude(message([call], stop="max_tokens"))
    out = events(client, auth, "hi again")
    assert [e["type"] for e in out if e["type"] in ("error", "tool_start")] == ["error"]


def test_history_from_another_provider_is_left_out():
    settings = get_settings()
    history = [
        {"role": "user", "content": "first"},
        {"type": "function_call", "call_id": "c", "name": "x", "arguments": "{}"},
        {"provider": "anthropic", "role": "assistant", "content": [{"type": "text", "text": "a"}]},
    ]
    c = providers.ClaudeChat(settings, "s", "c", [])
    c.start(history, "next")
    assert [m["role"] for m in c.messages] == ["user", "assistant", "user"]
    assert "provider" not in c.messages[1]
    o = providers.OpenAIChat(settings, "s", "c", [])
    o.start(history, "next")
    assert len(o.items) == 3 and all("provider" not in i for i in o.items)


# replacing a changed preference ---------------------------------------------------------


def test_the_advisor_can_replace_a_preference_that_changed(client, auth, provider, monkeypatch):
    onboard(client, auth)
    provider("scripted")

    def script(text, results):
        saved = [data for name, data in results if name == "update_profile"]
        if not saved:
            args = {"dimension": "interest", "value": "security", "text": "Into security"}
            return "", [("update_profile", args)]
        if len(saved) == 1:
            args = {
                "dimension": "interest",
                "value": "ml",
                "text": "Into machine learning now",
                "replaces": [saved[0]["id"]],
            }
            return "", [("update_profile", args)]
        return "Noted.", []

    monkeypatch.setattr(providers, "SCRIPT", script)
    events(client, auth, "I've switched from security to machine learning.")
    facts = client.get("/api/profile", headers=auth).json()["facts"]
    assert [(f["value"], f["status"]) for f in facts] == [("ml", "stated")]


def test_replacing_a_fact_that_isnt_on_file_saves_nothing(client, auth, provider, monkeypatch):
    onboard(client, auth)
    provider("scripted")

    def script(text, results):
        if results:
            return results[-1][1].get("error", ""), []
        args = {"dimension": "interest", "value": "ml", "text": "ML", "replaces": [999_999]}
        return "", [("update_profile", args)]

    monkeypatch.setattr(providers, "SCRIPT", script)
    out = events(client, auth, "hi")
    assert "no fact 999999 on file" in "".join(e["delta"] for e in out if e["type"] == "text")
    assert client.get("/api/profile", headers=auth).json()["facts"] == []
