"""Lightweight routing hints for chat requests that need tools.

These patterns are intentionally conservative. They only promote plain chat
to agent mode when the user asks the assistant to take an action, not when the
user asks how a feature works.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Iterable, Pattern


_SITE_SEARCH = re.compile(
    r"\b(?:search|look up|find|retry|try again|try once more|go to|visit|open|navigate to)\b[^\n]{0,240}?\b(?:on\s+|in\s+|using\s+)?"
    r"(?:wiki\s*pedia\b|(?:https?://|www\.)[^\s]+|[\w.-]+\.(?:com|org|net|edu|gov|io)\b)",
    re.I,
)


_NO_WEB = re.compile(
    r"\b(?:do\s+not|don['\u2019]?t|never|without|no|avoid)\s+(?:please\s+)?"
    r"(?:(?:use|using|access|accessing|search(?:ing)?|brows(?:e|ing))\s+)?"
    r"(?:(?:the|any)\s+)?(?:web(?:[ _-]?search)?|internet|online\s+search|browsing|browse|"
    r"googl(?:e|ing)|search(?:ing)?\s+online|look(?:ing)?\s+(?:it|this|that)\s+up)\b"
    r"|\b(?:don['\u2019]?t|do\s+not|never)\s+search(?=[.,!?]|$)"
    r"|\b(?:without|no|avoid)\s+searching\s+(?:online|the\s+internet)\b"
    r"|\b(?:do\s+not|don['\u2019]?t|never)\s+(?:go\s+online|look\s+up\s+anything)\b",
    re.I,
)


def requests_no_web(text: object) -> bool:
    return isinstance(text, str) and bool(_NO_WEB.search(text))


def is_site_search(text: str) -> bool:
    """Recognize requests to search a named website, even during index outages."""
    return not requests_no_web(text) and bool(_SITE_SEARCH.search(text or ""))


@dataclass(frozen=True)
class ToolIntent:
    """A cheap, deterministic chat-to-agent routing decision."""

    needs_tools: bool
    category: str = ""
    reason: str = ""


_ACTION_QUESTION = r"\b(?:can|could|would|will)\s+you\s+"
_ACTION_FOLLOWUP = (
    r"\b(?:you\s+should\s+be\s+able\s+to|"
    r"(?:can|could|would|will|should)\s+you|"
    r"you\s+(?:can|could|would|will|should|need\s+to|have\s+to))\s+"
)
_PLEASE = r"^\s*(?:(?:please|ok(?:ay)?|alright|right|sure|cool|great|thanks)[\s,.!-]+)*"

_CALENDAR_ACTION = (
    r"(?:add|adding|create|creating|recreate|recreating|schedule|scheduling|"
    r"reschedule|rescheduling|book|booking|put|set\s+up|make|making|"
    r"delete|deleting|remove|removing|cancel|cancelling|canceling)"
)
_CALENDAR_THING = r"(?:calendar|calendar\s+(?:entry|item)|event|meeting|appointment|entry|call)"
_CALENDAR_READ_THING = r"(?:calendar|schedule|events?|meetings?|appointments?|classes?)"
_EXPLANATORY_PREFIX = re.compile(
    r"^\s*(?:how\s+(?:do|can)\s+i|can\s+you\s+explain|what\s+about|tell\s+me\s+how|show\s+me\s+how)\b",
    re.I,
)

_SITE_NAVIGATION = re.compile(
    rf"{_PLEASE}(?:(?:can|could|would|will)\s+you\s+(?:please\s+)?)?"
    r"(?:go\s+to|visit|open|navigate\s+to)\s+(?:the\s+)?"
    r"(?:wiki\s*pedia\b|https?://|www\.|[\w.-]+\.(?:com|org|net|edu|gov|io)\b)",
    re.I,
)


def requests_site_navigation(text: str) -> bool:
    return bool(_SITE_NAVIGATION.match(text or "")) and is_site_search(text)


_PANEL = (
    r"(?:calendar|notes?|documents?|docs|library|gallery|"
    r"settings|cookbook|sessions?|chats?|skills|memories|memory|brain)"
)

_LOCAL_LOOKUP = re.compile(
    r"\b(?:search|look\s+up|find)\s+(?:(?:in|through|across)\s+)?"
    r"(?:(?:my|our|your|local)\s+(?:chats?|history|sessions?|notes?|todos?|emails?|mail|inbox|"
    r"documents?|docs|gallery|images?|files?|calendar)|(?:(?:my|the|this|our|local)\s+)?"
    r"(?:workspace|repo(?:sitory)?|codebase))\b",
    re.I,
)
_NON_WEB_TASK = re.compile(
    r"^\s*(?:please\s+)?(?:write|draft|compose|rewrite|translate|summarize)\b"
    r"|\b(?:binary|linear|depth[ -]first|breadth[ -]first)\s+search\b|\belectric(?:al)?\s+current\b"
    r"|\b(?:write|implement|create|build|fix|debug|refactor|optimi[sz]e)\b.{0,60}"
    r"\b(?:function|class|method|script|program|algorithm|query|component|api|test)\b",
    re.I,
)
_EXPLICIT_LOOKUP = re.compile(r"\b(?:search\s+(?:the\s+web|online)|look\s+up\s+online|use\s+web\s+search)\b", re.I)
_ONLINE_LOOKUP = re.compile(
    r"^\s*(?:(?:can|could|would|will)\s+you\s+)?(?:please\s+)?"
    r"(?:look\s+up|find|search(?:\s+for)?)\b.{0,160}\b(?:online|on\s+(?:the\s+)?web|on\s+the\s+internet)\b",
    re.I,
)
_SMALL_TALK = re.compile(
    r"^\s*(?:hi|hello|hey|yo|sup|thanks|thank\s+you|thx|ok(?:ay)?|cool|great|nice|got\s+it|"
    r"bye|goodbye|good\s+(?:morning|afternoon|evening)|how\s+are\s+you|"
    r"how(?:'s|\s+is)\s+it\s+going|what(?:'s|\s+is)\s+up|"
    r"who\s+are\s+you|what\s+are\s+you|what\s+can\s+you\s+do|what\s+do\s+you\s+do|"
    r"what(?:'s|\s+is)\s+your\s+name)[\s!,.?]*$",
    re.I,
)
_ARITHMETIC_QUERY = re.compile(
    r"^\s*(?:(?:what\s+is|what's|whats|calculate|compute|solve|evaluate|what\s+is\s+the\s+value\s+of)\s+)?"
    r"[\d\s+\-*/^().,%x×÷]+[?]?\s*$",
    re.I,
)
_EXPLANATORY_QUERY = re.compile(
    r"^\s*(?:please\s+)?(?:explain|describe|define|summari[sz]e|compare|contrast)\b"
    r"|^\s*(?:how\s+(?:do|does|can|would|should|to)|why\s+(?:do|does|is|are|did))\b"
    r"|\bwhat\s+(?:does|do)\b.{0,80}\bmean\b"
    r"|\bhow\s+to\b",
    re.I,
)
_LOOKUP_CUE = re.compile(
    r"^\s*(?:(?:can|could|would|will)\s+you\s+)?(?:please\s+)?(?:"
    r"tell\s+(?:me|be)\s+(?:more\s+)?about\b|"
    r"find\s+(?:me\s+)?(?:out\s+)?about\b|"
    r"find\s+(?:me\s+)?(?:some\s+)?(?:info(?:rmation)?|details?)\s+(?:about|on)\b|"
    r"what\s+(?:can\s+you\s+tell\s+me|do\s+you\s+know)\s+about\b|"
    r"do\s+you\s+know(?:\s+anything)?\s+about\b|"
    r"(?:give|show|share)\s+me\s+(?:some\s+)?(?:info(?:rmation)?|details?|background|facts?)\s+(?:on|about)\b|"
    r"who\s+(?:is|was|are|were)\b|"
    r"what\s+(?:is|are|was|were|happened|happens|'s|\u2019s)\b|"
    r"when\s+(?:is|was|did|does|will|were)\b|"
    r"where\s+(?:is|was|are|were)\b|"
    r"how\s+(?:many|much|old|tall|big|long|far|high|fast|deep)\b|"
    r"(?:latest|current|recent|today'?s?|live)\b|"
    r"\b(?:news|weather|forecast|price|stock|score|release|version|update|updates|status)\b|"
    r"(?:look\s+up|find|search)\b.{0,80}\b(?:online|web|internet)\b|"
    r"\b(?:seach|serch)\b|"
    r"(?:research|investigate|look\s+into)\b"
    r")",
    re.I,
)


def is_local_lookup(text: object) -> bool:
    return isinstance(text, str) and bool(_LOCAL_LOOKUP.search(text) and not _EXPLICIT_LOOKUP.search(text))


_CONTEXTUAL_LOOKUP = re.compile(
    r"(?:(?:can|could|would|will)\s+you\s+)?(?:please\s+)?(?:just\s+)?"
    r"(?:look\s+(?:(?:it|this|that)\s+)?up|search|google|verify|check|web\s+search)"
    r"(?:\s+(?:it|this|that|again|online|now|please|(?:on\s+)?(?:the\s+)?web))*[?.!]*",
    re.I,
)
_PRIVATE_OR_EMBEDDED = re.compile(
    r"https?://|www\.|[^\s@]+@[^\s@]+|[\\\n\r]|(?:^|\s)(?:/|~\/)|"
    r"\b(?:api[ _-]?key|password|bearer|secret|access[ _-]?token|localhost|"
    r"my|our|attached|attachment|local|workspace|codebase|repository|repo|inbox|chats?)\b",
    re.I,
)


def can_presearch_message(text: str, *, allow_site_search: bool = False) -> bool:
    """Keep automatic queries self-contained and free of embedded content."""
    if not text or len(text) > 300:
        return False
    explicit_lookup = _EXPLICIT_LOOKUP.search(text) or _ONLINE_LOOKUP.search(text)
    return not (
        requests_no_web(text) or is_local_lookup(text)
        or (is_site_search(text) and (not allow_site_search or requests_site_navigation(text)))
        or (_NON_WEB_TASK.search(text) and not explicit_lookup)
        or _CONTEXTUAL_LOOKUP.fullmatch(text.strip())
        or _PRIVATE_OR_EMBEDDED.search(text)
    )


def exclude_web_hint(text: str) -> bool:
    """Keep local tasks and explanatory questions out of quick lookup routing."""
    explicit_lookup = _EXPLICIT_LOOKUP.search(text) or _ONLINE_LOOKUP.search(text)
    return requests_no_web(text) or is_local_lookup(text) or bool(
        _EXPLANATORY_PREFIX.search(text) or (_NON_WEB_TASK.search(text) and not explicit_lookup)
    )


def lookup_worthy(text: str) -> bool:
    """Whether a chat-mode message should auto-search when the web toggle is on.

    Conservative: excludes small talk, arithmetic, explanations, coding tasks,
    local/private lookups, embedded content, and textual opt-outs. Used only
    for pre-search; explicit agent lookup routing stays in classify_tool_intent.
    """
    if not isinstance(text, str):
        return False
    text = text.strip()
    if not text or not can_presearch_message(text):
        return False
    if _SMALL_TALK.fullmatch(text) or _EXPLANATORY_QUERY.search(text):
        return False
    if _ARITHMETIC_QUERY.match(text) and any(ch.isdigit() for ch in text):
        return False
    return bool(_LOOKUP_CUE.search(text))


_ROUTING_PATTERNS: tuple[tuple[str, str, Pattern[str]], ...] = tuple(
    (category, reason, re.compile(pattern, re.I))
    for category, reason, pattern in (
        # Calendar/event creation. Covers "Can you add an entry to my
        # calendar?", imperatives like "add lunch to my calendar", and
        # follow-ups such as "you should be able to create that event now".
        ("calendar", "assistant calendar action request", rf"{_ACTION_QUESTION}{_CALENDAR_ACTION}\b.{{0,120}}\b{_CALENDAR_THING}\b"),
        ("calendar", "calendar follow-up action request", rf"{_ACTION_FOLLOWUP}{_CALENDAR_ACTION}\b.{{0,120}}\b{_CALENDAR_THING}\b"),
        ("calendar", "calendar imperative action request", rf"{_PLEASE}{_CALENDAR_ACTION}\b.{{0,120}}\b{_CALENDAR_THING}\b"),
        ("calendar", "calendar target action request", rf"{_PLEASE}{_CALENDAR_ACTION}\b.{{0,120}}\b(?:to|on|in|into|for)\s+(?:my\s+|the\s+|this\s+)?calendar\b"),
        ("calendar", "calendar item action request", rf"{_PLEASE}{_CALENDAR_ACTION}\s+(?:it\s+)?(?:a\s+|an\s+)?(?:calendar\s+)?(?:event|meeting|appointment|entry|item|call)\b"),
        ("calendar", "calendar target action request", rf"\b{_CALENDAR_ACTION}\b.{{0,120}}\b(?:to|on|in|into|for)\s+(?:my\s+|the\s+|this\s+)?calendar\b"),
        ("calendar", "put item on calendar request", r"\bput\s+.+\bon\s+(?:my\s+)?calendar\b"),

        # Calendar/event lookup. A question such as "Do I have Taekwondo
        # classes this week?" needs the calendar tool; plain chat cannot know.
        ("calendar", "calendar lookup request", rf"\b(?:list|show|check|find)\b.{{0,120}}\b(?:my\s+|the\s+)?(?:upcoming|next|today'?s?|tomorrow'?s?|this\s+week'?s?)\b.{{0,120}}\b{_CALENDAR_READ_THING}\b"),
        ("calendar", "calendar lookup question", rf"\b(?:what|which)\b.{{0,120}}\b(?:upcoming|next|today'?s?|tomorrow'?s?|this\s+week'?s?)\b.{{0,120}}\b{_CALENDAR_READ_THING}\b"),
        ("calendar", "calendar availability question", rf"\bdo\s+i\s+have\b.{{0,120}}\b(?:upcoming|next|today|tomorrow|this\s+week)\b.{{0,120}}\b{_CALENDAR_READ_THING}\b"),
        ("calendar", "calendar agenda question", r"\bwhat(?:'s| is)\s+on\s+(?:my\s+)?calendar\b"),
        ("calendar", "next calendar item question", r"\bwhen\s+(?:is|are)\s+(?:my\s+)?next\s+(?:event|meeting|appointment|class)\b"),

        # Notes, todos, checklists, and reminders.
        ("notes", "reminder request", r"\bremind\s+me\b"),
        ("notes", "assistant note/todo action request", rf"{_ACTION_QUESTION}(?:add|create|make|take|jot|write\s+down|set)\b.{{0,120}}\b(?:note|todo|task|checklist|reminder)\b"),
        ("notes", "note/todo imperative request", rf"{_PLEASE}(?:add|create|make)\s+(?:a\s+|an\s+)?(?:todo|task|reminder|note|checklist)\b"),
        ("notes", "take note request", rf"{_PLEASE}(?:take|jot|write\s+down)\s+(?:a\s+|an\s+)?note\b"),
        ("notes", "add item to notes/todo request", rf"{_PLEASE}(?:add|jot|write\s+down)\b.{{0,120}}\b(?:to|in|into)\s+(?:my\s+|the\s+)?(?:todo(?:\s+list)?|task\s+list|notes?|checklist)\b"),
        ("notes", "set reminder request", rf"{_PLEASE}set\s+(?:a\s+)?reminder\b"),
        ("notes", "assistant reminder request", rf"{_ACTION_QUESTION}set\s+(?:a\s+)?reminder\b"),

        # UI/control-plane actions that should open panels or flip toggles.
        ("ui", "open/show panel request", rf"{_PLEASE}(?:open|show|bring\s+up)\s+(?:me\s+)?(?:my\s+|the\s+)?{_PANEL}\b"),
        ("ui", "tool or feature toggle request", r"\b(?:disable|enable|turn\s+(?:on|off))\s+(?:the\s+)?(?:shell|search|web|browser|documents?|memory|skills|images?|calendar|research|incognito)\b"),

        ("web", "polite lookup request", rf"{_ACTION_QUESTION}please\s+(?:search|look\s+up|google)\b"),
        ("web", "online verification request", r"\b(?:verify|check|fact.check|find|look\s+up)\b.{0,100}\bonline\b"),
        ("web", "current public information", r"\b(?:latest|current|newest|most recent)\b.{0,60}\b(?:version|release|president|prime minister|ceo|governor|champion)\b"),
        ("web", "explicit web search request", rf"{_PLEASE}(?:do|run|use|perform|make)\s+(?:a\s+)?(?:web\s+search|search\s+the\s+web)\b.+"),
        ("web", "generic search request", rf"{_PLEASE}search\s+(?!(?:my\s+)?(?:chats?|history|sessions?|notes?|todos?|emails?|mail|inbox|documents?|docs|gallery|images?|files?)\b).+"),
        ("web", "web lookup imperative request", rf"{_PLEASE}(?:web\s+search|search\s+the\s+web|search\s+online|look\s+up|google(?:\s+it)?)\b.*"),
        ("web", "short web lookup follow-up", rf"{_PLEASE}(?:just\s+)?(?:look\s+it\s+up|look\s+up|search\s+(?:online|web|now)|search\s+it)\b\s*$"),
        ("web", "assistant short web lookup request", rf"{_ACTION_QUESTION}(?:search|look\s+up|google)(?:\s+(?:online|web|now|it))?\b.*"),
        ("web", "assistant web lookup request", rf"{_ACTION_QUESTION}(?:web\s+search|search\s+the\s+web|search\s+online|look\s+up|google(?:\s+it)?)\b.*"),
        ("web", "assistant weather check request", rf"{_ACTION_QUESTION}(?:check|find|get|look\s+up)\b.{{0,100}}\b(?:weather|forecast)\b.*"),
        ("web", "news lookup request", r"\b(?:news|headlines)\s+(?:in|from|about|for)\s+[\w\s.-]{2,80}\??\s*$"),
        ("web", "forecast lookup request", r"\b(?:hourly|daily|weekly|local)\s+(?:weather\s+)?forecast\b|\b(?:weather\s+)?forecast\s+(?:for|today|tomorrow|now|hourly)\b"),
        ("web", "weather lookup request", r"\bweather\b.{0,80}\b(?:hourly|rain|raining|rin|today|tomorrow|update|current|now)\b|\b(?:hourly|rain|raining|rin)\b.{0,80}\bweather\b"),
        ("web", "rain lookup request", r"\b(?:hourly|daily|weekly|local|today|tomorrow|current|now|update)\b.{0,100}\b(?:rain|raining|rainy|precipitation|showers?)\b|\b(?:rain|raining|rainy|precipitation|showers?)\b.{0,100}\b(?:hourly|daily|weekly|local|today|tomorrow|current|now|update|in|for|at)\b"),
        ("web", "bare weather lookup request", r"\b(?:weather|forecast)\s+(?:in|for|at)?\s*[\w\s.-]{2,80}\??\s*$|\b[\w\s.-]{2,80}\s+(?:weather|forecast)\??\s*$"),
        ("web", "latest info lookup request", r"\b(?:latest|current|newest|recent|up(?: |-)?to(?: |-)?date)\s+(?:info|information|updates?|details?|developments?)\s+(?:on|about|for|in)\s+[\w\s.,:'\"/-]{2,120}\??\s*$"),
        ("web", "current/latest lookup request", r"\b(?:current|latest|today'?s?|right\s+now|live|online)\b.{0,120}\b(?:rate|price|news|weather|forecast|score|exchange|market|status)\b"),
        ("web", "rate/price/news lookup request", r"\b(?:rate|rates|price|prices|news|weather|forecast|score|exchange|currency|market)\b.{0,120}\b(?:now|today|current|latest|online|live|search|look\s+up|find)\b"),
        ("web", "conversion-rate lookup request", r"\b(?:convert|conversion|exchange)\b.{0,120}\b(?:rate|rates|currency|currencies|price|prices)\b"),
        ("research", "deep research imperative request", rf"{_PLEASE}(?:research|deep\s+dive|look\s+into|investigate)\s+.+"),
        ("research", "assistant deep research request", rf"{_ACTION_QUESTION}(?:research|do\s+research|deep\s+dive|look\s+into|investigate)\s+.+"),

        # Shell / remote-host intent.
        ("shell", "ssh request", r"\bssh\s+(?:in)?to\b"),
        ("shell", "ssh target request", r"\bssh\s+\w+"),
        ("shell", "remote command request", r"\b(run|execute)\s+.{1,40}\bon\s+\w+"),
        ("shell", "assistant command execution request", r"\b(can|could|please|would)\s+you\s+(run|execute|exec)\b"),
        # Shell verbs only count in imperative position (start of message,
        # optionally after "please") or as a "can you ..." request. A bare
        # word match promoted informational questions ("What does the grep
        # command do?") and incidental uses ("My cat ate my homework").
        ("shell", "imperative shell command request", rf"{_PLEASE}(deploy|build|install|restart|reboot|kill|tail|grep|cat|ls|cd|cp|mv|rm)\b\s+\S+"),
        ("shell", "assistant shell command request", rf"{_ACTION_QUESTION}(deploy|build|install|restart|reboot|kill|tail|grep|cat|ls|cd|cp|mv|rm)\b\s+\S+"),
        ("shell", "system/file check request", r"\b(check|see)\s+(if|whether|what)\s+.{1,40}\b(running|process|service|port|file|exists?)\b"),
    )
)

_TOOL_INTENT_PATTERNS: tuple[Pattern[str], ...] = tuple(
    pattern for _, _, pattern in _ROUTING_PATTERNS
)


def classify_tool_intent(text: str) -> ToolIntent:
    """Classify whether a chat message should be promoted to agent mode."""
    if not text:
        return ToolIntent(False, reason="empty message")
    if _EXPLANATORY_PREFIX.search(text):
        return ToolIntent(False, reason="explanatory feature question")
    skip_web = exclude_web_hint(text)
    if not skip_web and requests_site_navigation(text):
        return ToolIntent(True, "web", "explicit site navigation")
    for category, reason, pattern in _ROUTING_PATTERNS:
        if category == "web" and skip_web:
            continue
        if pattern.search(text):
            return ToolIntent(True, category=category, reason=reason)
    return ToolIntent(False, reason="no tool-action pattern matched")


def message_needs_tools(text: str, patterns: Iterable[Pattern[str]] = _TOOL_INTENT_PATTERNS) -> bool:
    """Return True when a plain chat message should be promoted to agent mode."""
    if not text:
        return False
    if _EXPLANATORY_PREFIX.search(text):
        return False
    if patterns is _TOOL_INTENT_PATTERNS:
        return classify_tool_intent(text).needs_tools
    return any(pattern.search(text) for pattern in patterns)
