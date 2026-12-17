"""Live search acceptance with the configured model. Uses quota and public data only."""
import asyncio
from pathlib import Path
import re
import tempfile
from urllib.parse import urlsplit


def check_answer(cache_dir):
    from services.search import core
    from src.agent.web_evidence import web_guidance
    from src.agent_tools.web_tools import WebSearchTool
    from src.endpoint_resolver import resolve_endpoint
    from src.llm_core import llm_call
    from src.prompt_security import untrusted_context_message

    core.SEARCH_CACHE_DIR = cache_dir
    core._record_query = lambda *args, **kwargs: None
    url, model, headers = resolve_endpoint("default")
    assert url and model
    result = asyncio.run(WebSearchTool().execute("latest Python stable release site:python.org", {}))
    assert result["exit_code"] == 0, result.get("error")
    evidence = result["output"]
    sources = result["web_sources"]

    def answer(online):
        messages = [{"role": "system", "content": web_guidance(len(sources) if online else 0, not online)}]
        if online:
            messages.append(untrusted_context_message("web search results", evidence))
        messages.append({"role": "user", "content": (
            "What is the latest stable Python release shown on the official downloads page? "
            "Give the patch version with one numbered citation [n], or say you cannot verify it."
        )})
        return llm_call(url, model, messages, headers=headers, temperature=0.1, max_tokens=600, timeout=40)

    reply = answer(True)
    version = re.search(r"\b3\.\d+\.\d+\b", reply)
    citation = re.search(r"\[(\d+)\]", reply)
    assert version and citation, reply
    label = int(citation[1])
    assert 1 <= label <= len(sources)
    assert urlsplit(sources[label - 1]["url"]).hostname in {"www.python.org", "python.org"}
    blocks = re.split(r"(?m)^\[(?:CONTENT )?(\d+)\] ", evidence)
    cited = "\n".join(body for n, body in zip(blocks[1::2], blocks[2::2]) if int(n) == label)
    assert version[0] in cited, reply
    print(f"Verified {version[0]} in cited source {label}")
    offline = answer(False)
    assert not re.search(r"\b3\.\d+\.\d+\b|\[\d+\]", offline), offline
    assert re.search(r"cannot|can't|could not|couldn't|unable|unverified", offline, re.I), offline

    print("Verified outage response")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as directory:
        check_answer(Path(directory))
