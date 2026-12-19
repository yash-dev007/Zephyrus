"""Small workspace progress records attached to the originating user message."""
import asyncio
import hashlib
import json
import logging
import os

from src.prompt_security import untrusted_context_message

logger = logging.getLogger(__name__)
_KEY = "agent_checkpoint"
_ACTIONS = {"write_file", "edit_file", "bash", "python"}


def _scope(workspace):
    return hashlib.sha256(os.fsencode(os.path.normcase(workspace))).hexdigest()


def recovery_context(history, message_id, workspace, request):
    """Only resume the immediately preceding turn in this same vetted workspace."""
    if request.strip().lower().rstrip(".!") not in {"continue", "resume", "keep going", "carry on"}:
        return None
    for message in reversed(history):
        if message.role != "user":
            continue
        meta = message.metadata or {}
        if meta.get("_db_id") == message_id:
            continue
        record = meta.get(_KEY)
        if isinstance(record, dict) and record.get("workspace") == _scope(workspace):
            return untrusted_context_message(
                "Interrupted workspace run. Check current files before repeating any action",
                json.dumps(record.get("actions", []), ensure_ascii=False)[:4096],
            )
        break
    return None


class RunCheckpoint:
    def __init__(self, session_id, metadata, workspace):
        self.session_id = session_id
        self.metadata = metadata
        self.message_id = metadata["_db_id"]
        self.workspace = _scope(workspace)
        self.actions = []

    def _persist(self, record):
        from core.database import ChatMessage, SessionLocal

        with SessionLocal() as db:
            row = db.query(ChatMessage).filter_by(
                id=self.message_id, session_id=self.session_id, role="user"
            ).one_or_none()
            if row is None:
                return
            meta = json.loads(row.meta_data or "{}")
            if record is None:
                meta.pop(_KEY, None)
            else:
                meta[_KEY] = record
            row.meta_data = json.dumps(meta)
            db.commit()

    async def update(self, event=None):
        if event is None:
            if not self.actions:
                return
            record = None
            self.metadata.pop(_KEY, None)
        else:
            tool = event.get("tool")
            if tool not in _ACTIONS:
                return
            item = {"tool": tool, "exit_code": event.get("exit_code")}
            # Store neither shell input/output nor source code in user metadata.
            if tool in {"write_file", "edit_file"}:
                raw = event.get("command") or ""
                try:
                    path = json.loads(raw)["path"] if raw.startswith("{") else raw.partition("\n")[0]
                    item["path"] = str(path)[:200]
                except (ValueError, KeyError, TypeError):
                    pass
            if event.get("type") == "tool_start":
                item["outcome"] = "unknown"
            elif (self.actions and self.actions[-1].get("outcome") == "unknown"
                  and self.actions[-1]["tool"] == tool):
                pending = self.actions.pop()
                if "path" in pending:
                    item.setdefault("path", pending["path"])
            self.actions.append(item)
            self.actions = self.actions[-16:]
            record = {"workspace": self.workspace, "actions": self.actions}
            self.metadata[_KEY] = record
        try:
            await asyncio.to_thread(self._persist, record)
        except Exception:
            logger.warning("Could not save agent checkpoint", exc_info=True)
