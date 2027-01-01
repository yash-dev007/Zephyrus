"""
skill_extractor.py

Background auto-extraction of skills from complex agent runs.
When the agent takes >= 2 rounds or >= 2 tool calls to complete a task,
we ask the LLM to distill the approach into a reusable skill.

The public entry point is :func:`maybe_extract_skill`. It is intentionally a
thin orchestrator: threshold check → context building → LLM call → parsing →
gating → persistence. Each stage lives in its own small helper so it can be
tested and changed independently.
"""

import json
import logging
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

SKILL_EXTRACT_PROMPT = (
    "You are analyzing an AI agent's work session. The agent took {rounds} rounds "
    "and {tool_count} tool calls to complete the task.\n\n"
    "Extract a reusable 'skill' ONLY IF the session contains a concrete, "
    "repeatable procedure the agent could follow to solve a similar problem "
    "ON THE COMPUTER next time (e.g. a sequence of shell commands, code, file "
    "edits, API calls, or tool usage).\n\n"
    "Return null (the bare word, no JSON) when the session is NOT a reusable "
    "computer procedure, including:\n"
    "- The real work happened OUTSIDE the computer (the user did something "
    "physically, in person, on another device, or by hand) and the agent only "
    "discussed or advised it.\n"
    "- A one-off, personal, or context-specific task that won't recur "
    "(personal errands, a specific person/place/date, casual conversation).\n"
    "- A pure question/answer or explanation with no transferable method.\n"
    "- The agent failed, gave up, or the approach is not worth repeating.\n\n"
    "When (and only when) a genuine reusable procedure exists, return a JSON "
    "object with:\n"
    '- "title": short name (under 10 words)\n'
    '- "problem": what was the challenge (1-2 sentences)\n'
    '- "solution": what worked (1-2 sentences)\n'
    '- "steps": array of step-by-step instructions (3-7 short steps)\n'
    '- "tags": array of relevant keywords (3-5 tags)\n'
    '- "confidence": 0.0-1.0 how reliable AND reusable this procedure is\n\n'
    "Be conservative: if in doubt, return null.\n"
    "Return ONLY valid JSON (or the bare word null), no markdown fences."
)

# Skills the model is unsure about (or that read as one-offs) add clutter —
# drop anything below this confidence.
MIN_CONFIDENCE = 0.6
DEFAULT_CONFIDENCE = 0.7

# How many recent messages to include, and how much of each message.
CONTEXT_WINDOW = 12
MAX_MESSAGE_CHARS = 500

# Extraction is a background nicety; keep the LLM call short.
EXTRACT_TIMEOUT_SECONDS = 30


@dataclass
class ExtractedSkill:
    """A validated skill payload returned by the extraction LLM."""

    title: str
    problem: str
    solution: str
    steps: List[str]
    tags: List[str]
    confidence: float

    @classmethod
    def from_payload(cls, data: Dict[str, Any]) -> Optional["ExtractedSkill"]:
        title = str(data.get("title") or "").strip()
        if not title:
            return None
        try:
            confidence = float(data.get("confidence", DEFAULT_CONFIDENCE))
        except (TypeError, ValueError):
            confidence = DEFAULT_CONFIDENCE
        confidence = max(0.0, min(confidence, 1.0))
        return cls(
            title=title,
            problem=str(data.get("problem") or "").strip(),
            solution=str(data.get("solution") or "").strip(),
            steps=_coerce_string_list(data.get("steps")),
            tags=_coerce_string_list(data.get("tags")),
            confidence=confidence,
        )


def _coerce_string_list(value: Any, *, limit: int = 20) -> List[str]:
    """Normalize an LLM-provided list to a bounded list of non-empty strings."""
    if not isinstance(value, list):
        return []
    out: List[str] = []
    for item in value:
        text = str(item).strip()
        if text:
            out.append(text)
        if len(out) >= limit:
            break
    return out


# ── Context preparation ───────────────────────────────────────────────────
def _should_attempt(round_count: int, tool_count: int) -> bool:
    """Only complex runs are worth distilling into a skill."""
    return round_count >= 2 or tool_count >= 2


def _text_only_messages(session, limit: int = CONTEXT_WINDOW) -> List[Dict[str, Any]]:
    """Return recent messages with media blocks stripped out."""
    history = session.get_context_messages()
    recent = history[-limit:] if len(history) > limit else history

    stripped: List[Dict[str, Any]] = []
    for msg in recent:
        content = msg.get("content", "")
        if isinstance(content, list):
            text_blocks = [
                block
                for block in content
                if isinstance(block, dict) and block.get("type") == "text"
            ]
            if not text_blocks and content:
                continue
            content = text_blocks
        stripped.append({"role": msg.get("role"), "content": content})
    return stripped


def _format_conversation(messages: List[Dict[str, Any]]) -> str:
    """Render messages as a compact, truncated transcript for the LLM."""
    lines: List[str] = []
    for msg in messages:
        role = msg.get("role", "?")
        content = msg.get("content", "")
        if isinstance(content, list):
            content = " ".join(
                block.get("text", "")
                for block in content
                if isinstance(block, dict) and block.get("type") == "text"
            )
        if len(content) > MAX_MESSAGE_CHARS:
            content = content[:MAX_MESSAGE_CHARS] + "..."
        lines.append(f"[{role}] {content}")
    return "\n".join(lines)


# ── Response parsing ──────────────────────────────────────────────────────
def _skill_dicts(skills):
    for skill in skills or []:
        if isinstance(skill, dict):
            yield skill


def _has_duplicate_title(skills, title: str) -> bool:
    wanted = title.lower()
    for skill in _skill_dicts(skills):
        existing = skill.get("title", "")
        if isinstance(existing, str) and existing.lower() == wanted:
            return True
    return False


def _extract_json_object(text: str) -> Optional[dict]:
    """Best-effort extraction of a JSON object from an LLM response.

    The response may be wrapped in code fences or surrounded by prose. Uses
    json.JSONDecoder().raw_decode() to locate the boundaries of complete JSON
    objects starting at each '{' position. Nested objects are filtered out to
    keep only top-level candidates. If multiple non-overlapping valid JSON
    objects are found, it is treated as ambiguous and returns None. Otherwise,
    returns the single valid candidate dictionary.
    """
    if not text:
        return None
    s = text.strip()
    if s.startswith("```"):
        s = s.split("\n", 1)[-1].rsplit("```", 1)[0].strip()

    decoder = json.JSONDecoder()
    candidates = []

    start = s.find("{")
    while start != -1:
        try:
            obj, idx = decoder.raw_decode(s[start:])
            end_pos = start + idx
            if isinstance(obj, dict):
                candidates.append((start, end_pos, obj))
        except (json.JSONDecodeError, ValueError):
            pass
        start = s.find("{", start + 1)

    # Filter out nested candidates to identify top-level dictionaries
    top_level = []
    for c in candidates:
        is_nested = False
        for other in candidates:
            if other == c:
                continue
            if other[0] <= c[0] and c[1] <= other[1]:
                is_nested = True
                break
        if not is_nested:
            top_level.append(c)

    if not top_level:
        return None

    if len(top_level) > 1:
        logger.debug(
            "[skill-extract] Found multiple non-overlapping JSON objects: %s",
            [item[2].get("title") for item in top_level]
        )
        return None

    return top_level[0][2]


def _strip_reasoning(response: str) -> str:
    """Remove <think> tags and prose preambles emitted before the JSON."""
    try:
        from src.text_helpers import strip_think
        return strip_think(response, prose=True, prompt_echo=True)
    except Exception:
        return response


def _parse_extraction(response: str) -> Optional[ExtractedSkill]:
    """Turn a raw LLM response into a validated skill, or None."""
    if not response or response.strip().lower() == "null":
        logger.debug("[skill-extract] LLM declined (returned null/empty)")
        return None

    data = _extract_json_object(_strip_reasoning(response))
    if not data:
        logger.debug("[skill-extract] no JSON object found in response, dropping")
        return None

    skill = ExtractedSkill.from_payload(data)
    if skill is None:
        logger.debug("[skill-extract] LLM returned object with no title, dropping")
        return None
    return skill


# ── Persistence ───────────────────────────────────────────────────────────
def _resolve_initial_status(owner: Optional[str]) -> str:
    """Respect the user's "auto-approve skills" preference."""
    try:
        from routes.prefs_routes import _load_for_user
        prefs = _load_for_user(owner) or {}
        if prefs.get("auto_approve_skills", True):
            return "published"
    except Exception:
        pass
    return "draft"


def _persist_skill(
    skills_manager,
    skill: ExtractedSkill,
    session,
    owner: Optional[str],
    status: str,
) -> dict:
    entry = skills_manager.add_skill(
        title=skill.title,
        problem=skill.problem,
        solution=skill.solution,
        steps=skill.steps,
        tags=skill.tags,
        source="learned",
        confidence=skill.confidence,
        session_id=getattr(session, "session_id", None),
        owner=owner,
        status=status,
    )
    try:
        from src.event_bus import fire_event
        fire_event("skill_added", owner)
    except Exception:
        logger.debug("skill_added event dispatch failed", exc_info=True)
    return entry


# ── Public entry point ────────────────────────────────────────────────────
async def maybe_extract_skill(
    session,
    skills_manager,
    endpoint_url: str,
    model: str,
    headers: dict,
    round_count: int,
    tool_count: int,
    owner: Optional[str] = None,
):
    """Extract a skill if the agent run was complex enough."""
    if not model:
        logger.debug("[skill-extract] No model provided, skipping")
        return None

    logger.debug(
        "[skill-extract] start: rounds=%d tools=%d model=%s owner=%s",
        round_count, tool_count, model, owner,
    )
    if not _should_attempt(round_count, tool_count):
        logger.debug("[skill-extract] BELOW threshold (need rounds>=2 or tools>=2)")
        return None

    try:
        from src.llm_core import llm_call_async

        recent = _text_only_messages(session)
        if not recent:
            logger.debug("[skill-extract] no recent messages, skipping")
            return None

        conversation = _format_conversation(recent)
        prompt = SKILL_EXTRACT_PROMPT.format(
            rounds=round_count, tool_count=tool_count
        )

        response = await llm_call_async(
            endpoint_url,
            model,
            [
                {"role": "system", "content": prompt},
                {"role": "user", "content": f"Conversation:\n{conversation}"},
            ],
            headers=headers,
            timeout=EXTRACT_TIMEOUT_SECONDS,
        )

        skill = _parse_extraction(response)
        if skill is None:
            return None

        if skill.confidence < MIN_CONFIDENCE:
            logger.debug(
                "[skill-extract] '%s' below confidence floor (%.2f < %.2f) — dropped",
                skill.title, skill.confidence, MIN_CONFIDENCE,
            )
            return None

        if _has_duplicate_title(skills_manager.load(owner=owner), skill.title):
            logger.debug(
                "[skill-extract] '%s' already exists — dropped as duplicate",
                skill.title,
            )
            return None

        from services.memory.skill_discovery import ExternalSkillCollisionError
        try:
            entry = _persist_skill(
                skills_manager,
                skill,
                session,
                owner,
                _resolve_initial_status(owner),
            )
        except ExternalSkillCollisionError as exc:
            logger.info("[skill-extract] skipped collision: %s", exc)
            return None
        logger.info("Auto-extracted skill: %s (id=%s)", skill.title, entry["id"])
        return entry

    except json.JSONDecodeError as e:
        logger.debug("[skill-extract] non-JSON LLM response, dropping: %s", e)
        return None
    except Exception as e:
        # Real exceptions stay INFO+warning so they don't get lost when
        # users only have default log level. `exc_info=True` ships the
        # full traceback so timeouts vs auth vs import errors are
        # distinguishable from outside.
        logger.warning("[skill-extract] FAILED: %s", e, exc_info=True)
        return None
