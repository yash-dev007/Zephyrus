from src.action_intents import classify_tool_intent, lookup_worthy, message_needs_tools


def test_calendar_entry_request_promotes_to_agent():
    assert message_needs_tools("Can you add an entry to my calendar?")
    intent = classify_tool_intent("Can you add an entry to my calendar?")
    assert intent.needs_tools
    assert intent.category == "calendar"


def test_calendar_imperative_variants_promote_to_agent():
    assert message_needs_tools("add lunch with Sam to my calendar tomorrow at noon")
    assert message_needs_tools("schedule a call with Mina next Friday")
    assert message_needs_tools("put dentist appointment on my calendar")
    assert message_needs_tools("Alright. Recreate that same appointment")
    assert message_needs_tools("Okay delete that doctor appointment from the calendar")
    assert message_needs_tools("have another go at adding a test entry to the calendar")
    assert message_needs_tools(
        "Okay so you should be able to create that calendar event for tomorrow at 1:30 p.m. right for me to go to the hardware store"
    )
    assert message_needs_tools(
        "make it an appointment at 12pm for me to visit the doctor it's tomorrow the 2nd of June 2026"
    )


def test_calendar_read_requests_promote_to_agent():
    assert message_needs_tools("What upcoming events do I have?")
    assert message_needs_tools("Can you show my next appointments?")
    assert message_needs_tools("Do I have upcoming Taekwondo classes this week?")
    assert message_needs_tools("What's on my calendar tomorrow?")
    assert message_needs_tools("When is my next meeting?")


def test_note_todo_and_reminder_actions_promote_to_agent():
    assert message_needs_tools("add milk to my todo list")
    assert message_needs_tools("take a note that the server needs checking")
    assert message_needs_tools("set a reminder to call Pat at 4pm")


def test_ui_actions_promote_to_agent():
    assert message_needs_tools("open my calendar")
    assert message_needs_tools("turn off web search")


def test_research_action_promotes_to_agent():
    assert message_needs_tools("research cost effective local models")
    assert message_needs_tools("can you look into GPU hosting options")


def test_explicit_web_search_promotes_to_agent():
    assert message_needs_tools("use web search and find a recipe for chocolate chip cookies")
    assert message_needs_tools("do a web search for the best chocolate chip cookies")
    assert message_needs_tools("search the web for current RTX 3090 prices")
    assert classify_tool_intent("use web search and find a recipe").category == "web"


def test_explanatory_calendar_questions_stay_plain_chat():
    assert not message_needs_tools("How do I add an entry to my calendar?")
    assert not message_needs_tools("What about the built-in Zephyrus calendar, is that linked to email?")
    assert not message_needs_tools("Can you explain how calendar reminders work?")
    intent = classify_tool_intent("How do I add an entry to my calendar?")
    assert not intent.needs_tools
    assert intent.reason == "explanatory feature question"


def test_router_reports_non_calendar_categories():
    assert classify_tool_intent("open my calendar").category == "ui"
    assert classify_tool_intent("research cost effective local models").category == "research"


def test_lookup_worthy_recognizes_factual_questions_but_not_ordinary_chat():
    assert lookup_worthy("tell me about open ai skydive")
    assert lookup_worthy("Find me about open ai sky dive")
    assert lookup_worthy("Find out about open ai skydive")
    assert lookup_worthy("tell be about sky dive seach one web")
    assert lookup_worthy("Can you tell me about open ai skydive?")
    assert lookup_worthy("Could you tell me about OpenAI Skydive?")
    assert lookup_worthy("What do you know about OpenAI Skydive?")
    assert lookup_worthy("Who is Alan Turing?")
    assert lookup_worthy("What is the capital of France?")
    assert lookup_worthy("What is the latest Python version?")
    assert lookup_worthy("Weather in Mumbai")


def test_coding_lookups_still_route_to_web():
    assert lookup_worthy("Look up Python API docs online")
    assert lookup_worthy("Find React component docs online")
    assert lookup_worthy("Search for Python list methods online")
    assert classify_tool_intent("Look up Python API docs online").category == "web"
    assert classify_tool_intent("Find React component docs online").category == "web"
    assert classify_tool_intent("Search for Python list methods online").category == "web"


def test_lookup_worthy_excludes_math_explanations_code_and_private_content():
    for message in (
        "hello", "thanks", "What is 2 + 2?", "Explain binary search",
        "Write a Python function to reverse a list", "How do I search the web?",
        "Search my notes for receipts", "Search Wikipedia for cats",
        "Don't browse. What is the latest release?", "Can you look it up?",
        "Search for my email alice@example.com", "who are you",
    ):
        assert not lookup_worthy(message), message
