"""SKILL.md parser & writer.

Reads/writes a single skill from a `SKILL.md` file with YAML frontmatter
and a structured markdown body. Inspired by Hermes' skills format
(https://hermes-agent.nousresearch.com/docs/user-guide/features/skills).

Frontmatter shape (YAML):

    ---
    name: open-pr-from-branch
    description: One-line summary surfaced in the skills index.
    version: 1.0.0
    category: dev
    tags: [git, github]
    platforms: [linux, macos]            # optional
    requires_toolsets: []                # optional
    fallback_for_toolsets: []            # optional
    status: published                    # draft | published
    confidence: 0.8                      # 0..1
    source: learned                      # learned | taught | imported
    teacher_model: claude-opus-4-7       # optional
    created: 2026-05-09T21:43:00Z
    ---

Body sections (any subset; rendered as headings):

    ## When to Use
    Trigger conditions in plain English.

    ## Procedure
    1. First step
    2. Second step

    ## Pitfalls
    - Common failure mode + how to recover

    ## Verification
    - How to confirm success

    Anything else (raw paragraphs after the last known section) is preserved
    in `body_extra` and round-trips on save.

Usage counters (`uses`, `last_used`) live in a sidecar `_usage.json` keyed
by skill name, so the SKILL.md file doesn't churn on every retrieval.
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

# ---------------------------------------------------------------------------
# Slugify
# ---------------------------------------------------------------------------

_SLUG_RE = re.compile(r"[^a-z0-9]+")


def slugify(text: str, fallback: str = "skill") -> str:
    """Convert a free-form title to a kebab-case slug suitable for a directory
    name. Strips non-alphanumerics, collapses runs, trims leading/trailing
    dashes. Caps at 60 chars."""
    s = str(text or "").strip().lower()
    s = _SLUG_RE.sub("-", s)
    s = s.strip("-")
    return (s or fallback)[:60]


# ---------------------------------------------------------------------------
# Frontmatter (minimal YAML — we don't pull in PyYAML for one feature)
# ---------------------------------------------------------------------------

# We accept a tiny subset of YAML: scalar `key: value`, inline lists `[a, b]`,
# and block lists with `-`. That covers everything in our schema and avoids
# a new dependency.

_FM_KEY_RE = re.compile(r"^([a-z_][a-z0-9_-]*):\s*(.*)$", re.IGNORECASE)
_FM_BLOCK_LIST_RE = re.compile(r"^\s*-\s*(.*)$")


def _parse_scalar(raw: str) -> Any:
    raw = raw.strip()
    if "#" in raw:
        raw = _split_top_level(raw, "#")[0].rstrip()
    if not raw:
        return ""
    if len(raw) >= 2 and raw[0] == raw[-1] == '"':
        try:
            return json.loads(raw)
        except ValueError:
            # Older, hand-written files can contain unescaped backslashes.
            return raw[1:-1]
    if len(raw) >= 2 and raw[0] == raw[-1] == "'":
        return raw[1:-1].replace("''", "'")
    if raw.startswith("[") and raw.endswith("]"):
        inner = raw[1:-1].strip()
        return [_parse_scalar(part) for part in _split_top_level(inner, ",")] if inner else []
    value = raw.lower()
    if value in ("true", "yes"):
        return True
    if value in ("false", "no"):
        return False
    if value in ("null", "none", "~"):
        return None
    try:
        return float(raw) if "." in raw else int(raw)
    except ValueError:
        return raw


def _split_top_level(s: str, sep: str) -> List[str]:
    """Find list separators or a trailing YAML comment outside quoted values."""
    parts = []
    start = depth = 0
    quote = None
    escaped = False
    token_start = True
    for i, ch in enumerate(s):
        if quote:
            if escaped:
                escaped = False
            elif ch == "\\" and quote == '"':
                escaped = True
            elif ch == quote:
                quote = None
                # A doubled apostrophe starts the rest of a single-quoted scalar.
                token_start = ch == "'" and s[i + 1:i + 2] == "'"
            continue
        if token_start and ch in ("'", '"'):
            quote = ch
        elif ch == "[":
            depth += 1
        elif ch == "]":
            depth = max(0, depth - 1)
        elif depth == 0 and ch == sep:
            if sep == "#":
                if i == 0 or s[i - 1].isspace():
                    return [s[:i]]
            else:
                parts.append(s[start:i].strip())
                start = i + 1
        if not ch.isspace():
            token_start = ch in "[,"
    parts.append(s[start:].strip())
    return parts


_FM_OPEN = re.compile(r"\A\ufeff?---[ \t]*\r?\n")
_FM_CLOSE = re.compile(r"^---[ \t]*(?:\r?\n|\Z)", re.MULTILINE)


def parse_frontmatter(text: str) -> tuple[Dict[str, Any], str]:
    """Pull the YAML frontmatter out of a SKILL.md and return (fm, body)."""
    opening = _FM_OPEN.match(text)
    if opening is None:
        return {}, text
    closing = _FM_CLOSE.search(text, opening.end())
    if closing is None:
        return {}, text
    fm_text = text[opening.end():closing.start()]
    body = text[closing.end():].lstrip("\r\n")
    fm: Dict[str, Any] = {}
    pending_key: Optional[str] = None
    block_key: Optional[str] = None
    block_folded = False
    block_lines: List[str] = []

    def flush_block() -> None:
        nonlocal block_key, block_lines
        if block_key is None:
            return
        while block_lines and not block_lines[-1].strip():
            block_lines.pop()
        non_empty = [line for line in block_lines if line.strip()]
        indent = min(
            (len(line) - len(line.lstrip(" \t")) for line in non_empty),
            default=0,
        )
        dedented = [
            line[indent:] if line.strip() else "" for line in block_lines
        ]
        if block_folded:
            folded: List[str] = []
            for line in dedented:
                if not line:
                    folded.append("\n")
                else:
                    if folded and not folded[-1].endswith("\n"):
                        folded.append(" ")
                    folded.append(line)
            fm[block_key] = "".join(folded)
        else:
            fm[block_key] = "\n".join(dedented)
        block_key = None
        block_lines = []

    for line in fm_text.splitlines():
        if block_key is not None:
            if not line.strip():
                block_lines.append("")
                continue
            if line[:1] in (" ", "\t"):
                block_lines.append(line)
                continue
            flush_block()
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        m = _FM_KEY_RE.match(line)
        if m:
            key, val = m.group(1), m.group(2)
            marker = val.strip()
            if marker in ("|", ">", "|-", ">-", "|+", ">+"):
                block_key = key
                block_folded = marker.startswith(">")
                block_lines = []
                pending_key = None
                continue
            if marker == "":
                pending_key = key
                fm[key] = []
            else:
                fm[key] = _parse_scalar(val)
                pending_key = None
            continue
        m2 = _FM_BLOCK_LIST_RE.match(line)
        if m2 and pending_key:
            fm[pending_key].append(_parse_scalar(m2.group(1)))
    flush_block()
    return fm, body


def _emit_scalar(v: Any) -> str:
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return str(v)
    if isinstance(v, list):
        return "[" + ", ".join(_emit_scalar(x) for x in v) + "]"
    s = str(v)
    special = any(c in ":#[]{},&*!|>'\"%@" for c in s)
    if not s or s != s.strip() or not s.isprintable() or special:
        return json.dumps(s)
    # Preserve strings like "001" and "false" when the scalar parser reads them.
    return s if isinstance(_parse_scalar(s), str) else json.dumps(s)


def _as_list(v: Any) -> List[str]:
    if v is None:
        return []
    if isinstance(v, list):
        return [str(x) for x in v if x not in (None, "")]
    return [str(v)]


def _as_float(v: Any, default: float = 0.8) -> float:
    try:
        number = float(v)
        # Non-finite values must not raise a skill above a confidence gate.
        return number if math.isfinite(number) else 0.0
    except (TypeError, ValueError, OverflowError):
        return default


def emit_frontmatter(fm: Dict[str, Any]) -> str:
    lines = []
    for k, v in fm.items():
        if v is None or v == [] or v == "":
            continue
        lines.append(f"{k}: {_emit_scalar(v)}")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Skill body sections
# ---------------------------------------------------------------------------

_KNOWN_SECTIONS = ("when_to_use", "procedure", "pitfalls", "verification")
_HEADING_TO_KEY = {
    "when to use": "when_to_use",
    "procedure": "procedure",
    "steps": "procedure",
    "pitfalls": "pitfalls",
    "verification": "verification",
}
_KEY_TO_HEADING = {
    "when_to_use": "When to Use",
    "procedure": "Procedure",
    "pitfalls": "Pitfalls",
    "verification": "Verification",
}


_HEADING_RE = re.compile(r"^##\s+(.+?)\s*$")
_LIST_ITEM_RE = re.compile(r"^(?:[-*]|\d+[.)])\s+(.*)$")
_FENCE_RE = re.compile(r"^[ \t]*(?:`{3,}|~{3,})")


def _fence_after(line: str, active: str) -> str:
    """Track Markdown fences, including ones opened by a numbered step."""
    if active:
        stripped = line.strip()
        if stripped.startswith(active) and not stripped.strip(active[0]):
            return ""
        return active
    stripped = line.lstrip()
    item = _LIST_ITEM_RE.match(stripped)
    candidate = item.group(1) if item else stripped
    fence = _FENCE_RE.match(candidate)
    return fence.group().strip() if fence else ""


def parse_body(body: str) -> Dict[str, Any]:
    """Read known H2 sections, keeping unrecognized headings and prose as extras."""
    sections = {key: [] for key in (*_KNOWN_SECTIONS, "body_extra")}
    key = "body_extra"
    lines = []
    fence = ""

    def finish_section():
        text = "\n".join(lines).strip("\n")
        if key in ("procedure", "pitfalls", "verification"):
            sections[key].extend(_parse_list_lines(text))
        elif text.strip():
            sections[key].append(text.strip())
        lines.clear()

    for line in (body or "").splitlines():
        heading = None if fence else _HEADING_RE.match(line)
        if heading:
            finish_section()
            key = _HEADING_TO_KEY.get(heading.group(1).strip().lower(), "body_extra")
            if key != "body_extra":
                continue
        lines.append(line)
        fence = _fence_after(line, fence)
    finish_section()
    return {
        **sections,
        "when_to_use": "\n\n".join(sections["when_to_use"]),
        "body_extra": "\n\n".join(sections["body_extra"]),
    }


def _parse_list_lines(text: str) -> List[str]:
    """Join wrapped prose while preserving fenced examples inside a list item."""
    items = []
    parts = []
    fence = ""
    after_code = False
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped and not fence:
            continue
        item = None if fence else _LIST_ITEM_RE.match(stripped)
        if item and parts:
            items.append("".join(parts))
            parts = []
        value = item.group(1).strip() if item else stripped
        next_fence = _fence_after(line, fence)
        literal = bool(fence or next_fence)
        if parts:
            parts.append("\n" if literal or after_code else " ")
        parts.append(line if literal and not item else value)
        after_code = literal
        fence = next_fence
    if parts:
        items.append("".join(parts))
    return items


def emit_body(sections: Dict[str, Any]) -> str:
    # Unheaded extras must precede structured sections, or the next read
    # would interpret them as a continuation of the final section.
    extra = (sections.get("body_extra") or "").strip()
    parts = [extra] if extra else []
    when = (sections.get("when_to_use") or "").strip()
    if when:
        parts.append(f"## {_KEY_TO_HEADING['when_to_use']}\n\n{when}")
    for key in ("procedure", "pitfalls", "verification"):
        items = sections.get(key) or []
        if not items:
            continue
        heading = _KEY_TO_HEADING[key]
        if key == "procedure":
            body = "\n".join(f"{i + 1}. {x}" for i, x in enumerate(items))
        else:
            body = "\n".join(f"- {x}" for x in items)
        parts.append(f"## {heading}\n\n{body}")
    return "\n\n".join(parts) + ("\n" if parts else "")


# ---------------------------------------------------------------------------
# Skill record
# ---------------------------------------------------------------------------


@dataclass
class Skill:
    name: str                                          # slug, dir name
    description: str = ""
    version: str = "1.0.0"
    category: str = "general"
    tags: List[str] = field(default_factory=list)
    platforms: List[str] = field(default_factory=list)
    requires_toolsets: List[str] = field(default_factory=list)
    fallback_for_toolsets: List[str] = field(default_factory=list)
    status: str = "draft"                              # draft | published
    confidence: float = 0.8
    source: str = "learned"
    teacher_model: Optional[str] = None
    owner: Optional[str] = None
    created: str = ""                                  # ISO8601
    when_to_use: str = ""
    procedure: List[str] = field(default_factory=list)
    pitfalls: List[str] = field(default_factory=list)
    verification: List[str] = field(default_factory=list)
    body_extra: str = ""
    # Sidecar (not persisted in SKILL.md)
    uses: int = 0
    last_used: Optional[int] = None
    # File path on disk (set when read)
    path: Optional[str] = None

    # ----------------------------------------------------------------------
    # Serialization
    # ----------------------------------------------------------------------

    def __post_init__(self) -> None:
        if not self.created:
            self.created = _now_iso()

    def to_frontmatter(self) -> Dict[str, Any]:
        fm: Dict[str, Any] = {
            "name": self.name,
            "description": self.description,
            "version": self.version,
            "category": self.category,
        }
        if self.tags:                  fm["tags"] = list(self.tags)
        if self.platforms:             fm["platforms"] = list(self.platforms)
        if self.requires_toolsets:     fm["requires_toolsets"] = list(self.requires_toolsets)
        if self.fallback_for_toolsets: fm["fallback_for_toolsets"] = list(self.fallback_for_toolsets)
        fm["status"] = self.status
        fm["confidence"] = round(_as_float(self.confidence), 3)
        fm["source"] = self.source
        if self.teacher_model: fm["teacher_model"] = self.teacher_model
        if self.owner:         fm["owner"] = self.owner
        fm["created"] = self.created
        return fm

    def to_dict(self) -> Dict[str, Any]:
        d = {
            "id": self.name,        # slug doubles as id
            "name": self.name,
            "description": self.description,
            "version": self.version,
            "category": self.category,
            "tags": list(self.tags),
            "platforms": list(self.platforms),
            "requires_toolsets": list(self.requires_toolsets),
            "fallback_for_toolsets": list(self.fallback_for_toolsets),
            "status": self.status,
            "confidence": round(_as_float(self.confidence), 3),
            "source": self.source,
            "teacher_model": self.teacher_model,
            "owner": self.owner,
            "created": self.created,
            "when_to_use": self.when_to_use,
            "procedure": list(self.procedure),
            "pitfalls": list(self.pitfalls),
            "verification": list(self.verification),
            "body_extra": self.body_extra,
            "uses": int(self.uses or 0),
            "last_used": self.last_used,
            "path": self.path,
        }
        # Back-compat aliases for the old API/UI
        d["title"] = self.description or self.name.replace("-", " ").title()
        d["problem"] = self.when_to_use
        d["solution"] = self.body_extra or (self.procedure[0] if self.procedure else "")
        d["steps"] = list(self.procedure)
        return d

    @classmethod
    def from_markdown(cls, text: str, *, path: Optional[str] = None) -> "Skill":
        fm, body = parse_frontmatter(text)
        sections = parse_body(body)
        raw_name = fm.get("name")
        name = slugify(raw_name if raw_name not in (None, "") else fm.get("description", ""), fallback="skill")
        return cls(
            name=name,
            description=str(fm.get("description", "") or ""),
            version=str(fm.get("version", "1.0.0") or "1.0.0"),
            category=str(fm.get("category", "general") or "general"),
            tags=_as_list(fm.get("tags")),
            platforms=_as_list(fm.get("platforms")),
            requires_toolsets=_as_list(fm.get("requires_toolsets")),
            fallback_for_toolsets=_as_list(fm.get("fallback_for_toolsets")),
            status=str(fm.get("status", "draft") or "draft"),
            confidence=_as_float(fm.get("confidence", 0.8), 0.8),
            source=str(fm.get("source", "learned") or "learned"),
            teacher_model=str(fm.get("teacher_model")) if fm.get("teacher_model") else None,
            owner=str(fm.get("owner")) if fm.get("owner") else None,
            created=str(fm.get("created") or ""),
            when_to_use=sections["when_to_use"],
            procedure=list(sections["procedure"]),
            pitfalls=list(sections["pitfalls"]),
            verification=list(sections["verification"]),
            body_extra=sections["body_extra"],
            path=path,
        )

    def to_markdown(self) -> str:
        fm = emit_frontmatter(self.to_frontmatter())
        body = emit_body({
            "when_to_use": self.when_to_use,
            "procedure": self.procedure,
            "pitfalls": self.pitfalls,
            "verification": self.verification,
            "body_extra": self.body_extra,
        })
        return f"---\n{fm}\n---\n\n{body}"


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
