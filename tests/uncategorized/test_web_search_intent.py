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
