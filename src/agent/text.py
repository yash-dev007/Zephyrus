"""Text, message, and document-fence helpers for the agent loop."""
from __future__ import annotations

import json
import re
from typing import Dict, List
def _note_list_summary_from_tool_output(raw: str, max_items: int = 20) -> str:
    """Format manage_notes list/search output for chat without an LLM pass."""
    if not isinstance(raw, str) or not raw.strip():
        return ""
    titles: list[str] = []
    for line in raw.splitlines():
        m = re.match(r"^\s*-\s+\[[^\]]+\]\s+\*\*(.*?)\*\*(.*)$", line)
        if not m:
            continue
        title = re.sub(r"\s+", " ", m.group(1)).strip()
        suffix = re.sub(r"\s+", " ", m.group(2) or "").strip()
        label = f"{title} {suffix}".strip()
        if label:
            titles.append(label)
        if len(titles) >= max_items:
            break
    if not titles:
        if re.search(r"\b(no notes|0 notes|found 0)\b", raw, re.IGNORECASE):
            return "No notes found."
        return ""
    total = len(re.findall(r"^\s*-\s+\[[^\]]+\]\s+\*\*", raw, re.MULTILINE))
    heading_count = total or len(titles)
    lines = [f"Here are your notes ({heading_count}):"]
    lines.extend(f"- {title}" for title in titles)
    if total and total > len(titles):
        lines.append(f"- ...and {total - len(titles)} more")
    return "\n".join(lines)


def _message_text(msg: Dict) -> str:
    """Flatten a message's content (string or multimodal list) to text."""
    content = msg.get("content", "")
    if content is None:
        return ""
    if isinstance(content, list):
        content = " ".join(
            b.get("text", "") for b in content if isinstance(b, dict)
        )
    return content if isinstance(content, str) else str(content)


def _extract_last_user_message(messages: List[Dict]) -> str:
    """Return the most recent user message as plain text."""
    for msg in reversed(messages):
        if msg.get("role") == "user":
            return _message_text(msg)
    return ""


def _parse_json_args(raw) -> dict:
    """Parse a JSON object from a tool block/command, returning {} on failure."""
    text = str(raw or "").strip()
    if not text.startswith("{"):
        return {}
    try:
        args = json.loads(text)
    except (json.JSONDecodeError, TypeError):
        return {}
    return args if isinstance(args, dict) else {}


def _block_args(block) -> dict:
    """Structured arguments for a ToolBlock, or {} when it is not JSON."""
    return _parse_json_args(getattr(block, "content", ""))

def _strip_think_blocks(text: str) -> str:
    """Linear-time equivalent of
    ``re.sub(r'<think>.*?</think>', '', text, flags=DOTALL|IGNORECASE)``.

    The lazy regex rescans to end-of-string from every ``<think>`` opener when
    a closer is missing -> O(n^2) on untrusted model output (prompt injection
    can echo thousands of openers). This forward-only scan pairs each opener
    with the next closer in a single pass. Output is byte-for-byte identical to
    the original narrow regex: only literal ``<think>``/``</think>`` (any case)
    are matched, a dangling opener with no closer is left intact, and an orphan
    ``</think>`` is never stripped.
    """
    if not text:
        return text
    lowered = text.lower()
    parts = []
    pos = 0
    while True:
        start = lowered.find("<think>", pos)
        if start == -1:
            parts.append(text[pos:])
            break
        end = lowered.find("</think>", start + 7)
        if end == -1:
            # No closer for this opener: lazy regex matches nothing here.
            parts.append(text[pos:])
            break
        parts.append(text[pos:start])
        pos = end + 8  # len("</think>")
    return "".join(parts)


_DOC_MODEL_ARTIFACT_RE = re.compile(
    r"(?:\|end\|)+\|?assistan(?:t)?\|?"
    r"|\|assistan(?:t)?\|"
    r"|<\|im_start\|>\s*assistant"
    r"|<\|im_end\|>",
    re.IGNORECASE,
)


def _strip_doc_model_artifacts(text: str) -> str:
    return _DOC_MODEL_ARTIFACT_RE.sub("", text or "")


_DOC_TOOL_TRUNCATED_FENCE_RE = re.compile(
    r"```(create|update|edit|edi|suggest)_documen(?!t)(?=\s|\n|```)",
    re.IGNORECASE,
)


_DOC_TOOL_COMPACT_MARKERS = {
    "<<FIND>": "<<<FIND>>>",
    "<<REPLACE>": "<<<REPLACE>>>",
    "<<SUGGEST>": "<<<SUGGEST>>>",
    "<<REASON>": "<<<REASON>>>",
    "<<END>": "<<<END>>>",
}


def _normalize_truncated_document_tool_fences(text: str) -> str:
    """Repair Qwen/SFT fence tags that drop the final 't' in *_document.

    The document LoRA is run in a suppressed-text mode: fenced tool blocks are
    hidden from chat and parsed after the stream finishes. If the model emits
    ```update_documen instead of ```update_document, the parser sees no tool and
    the turn looks like it silently died. Keep this repair scoped to document
    tool fence tags only.
    """
    normalized = _DOC_TOOL_TRUNCATED_FENCE_RE.sub(
        lambda m: f"```{'edit' if m.group(1).lower() == 'edi' else m.group(1).lower()}_document",
        text or "",
    )
    for compact, full in _DOC_TOOL_COMPACT_MARKERS.items():
        # Only repair the compact form. A plain str.replace() also matches the
        # already-correct "<<<END>>>" (the compact "<<END>" is a substring of
        # it), turning it into "<<<<END>>>>>" and corrupting the block.
        normalized = re.sub(
            rf"(?<!<){re.escape(compact)}(?!>)",
            full,
            normalized,
        )
    marker = r"<<<(?:FIND|REPLACE|SUGGEST|REASON|END)>>>"
    normalized = re.sub(rf"(?<!\n)({marker})", r"\n\1", normalized)
    normalized = re.sub(rf"({marker})(?=\S)", r"\1\n", normalized)
    normalized = re.sub(
        r"(<<<(?:REPLACE|SUGGEST|REASON)>>>)\n(<<<END>>>)",
        r"\1\n\n\2",
        normalized,
    )
    normalized = re.sub(r"\n(```)", r"\1", normalized)
    return normalized


def _normalize_stream_document_fences(text: str, target_tool: str = "create_document") -> str:
    """Treat visible ```document/documen blocks as document tool blocks.

    The document LoRA occasionally emits a neutral/truncated `documen` fence.
    For new documents that maps to create_document. For active-document turns,
    the same shape is a full replacement of the open document, so map it to
    update_document and drop the title/language header lines.
    """
    text = _normalize_truncated_document_tool_fences(
        _strip_doc_model_artifacts(text or "")
    )

    def repl(match: re.Match) -> str:
        body = match.group(1) or ""
        if target_tool == "update_document":
            lines = body.splitlines()
            if lines and not lines[0].lstrip().startswith("#"):
                lines = lines[1:]
            if lines and lines[0].strip().lower() in {
                "markdown", "md", "text", "txt", "html", "email",
                "python", "javascript", "typescript", "json", "yaml",
            }:
                lines = lines[1:]
            while lines and not lines[0].strip():
                lines = lines[1:]
            body = "\n".join(lines)
        return f"```{target_tool}\n{body}"

    return re.sub(
        r"```documen(?:t)?\s*\n([\s\S]*?)(?=\n```|$)",
        repl,
        text,
        flags=re.IGNORECASE,
    )

