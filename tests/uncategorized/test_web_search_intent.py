import pytest

from src.action_intents import classify_tool_intent
from src.agent.intent import _classify_agent_request


@pytest.mark.parametrize("message, expected", [
    ("Search the web for pandas docs", True),
    ("Can you please look up the Mars landing date?", True),
    ("BTC price today?", True),
    ("Live score for India vs Australia", True),
    ("What is the latest Python version?", True),
    ("Who is the current president of France?", True),
    ("Verify this online please", True),
    ("Weather in Mumbai", True),
    ("Can you search my notes for receipts?", False),
    ("Look up my calendar for Friday", False),
    ("Search the repo for requests.get", False),
    ("Explain binary search", False),
    ("What is electric current?", False),
    ("How do I search the web?", False),
    ("Don't browse. What is the latest Python version?", False),
    ("Write a poem about the weather", False),
])
def test_web_intent_agrees_across_route_and_agent(message, expected):
    route = classify_tool_intent(message).category == "web"
    agent = "web" in _classify_agent_request([], message)["domains"]
    assert (route, agent) == (expected, expected)


def test_contextual_web_followup_uses_saved_web_evidence():
    from core.models import ChatMessage, Session
    from routes import chat_routes

    sess = Session(
        id="web-followup",
        name="Web follow-up",
        endpoint_url="https://llm.example/v1",
        model="m",
        history=[
            ChatMessage("user", "tell me about open ai skydive"),
            ChatMessage(
                "assistant",
                "Found it — let me get the details.",
                metadata={"web_sources": [{"url": "https://openai.com/index/meet-skydive/"}]},
            ),
        ],
    )
    for message in ("what", "so tell me", "re search on web", "it available", "retry websearch"):
        assert chat_routes._is_contextual_web_followup(message, sess), message

    plain = Session(id="plain", name="Plain", endpoint_url="", model="m")
    assert not chat_routes._is_contextual_web_followup("what", plain)
