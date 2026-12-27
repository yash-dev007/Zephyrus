"""Offline regression cases for the research report recorded in QA issue R1."""

import pytest

from src.research_utils import validate_report, verify_citations


QUESTION = (
    "Keep the entire report under 500 words. "
    "Give clickable inline Markdown links to your sources."
)
SOURCES = [
    {"source_id": 1, "title": "Python", "url": "https://example.org/python"},
    {"source_id": 3, "title": "SQLite", "url": "https://example.org/sqlite"},
]


@pytest.mark.parametrize("words", [499, 500, 1143])
def test_under_500_words_is_strict(words):
    report = "word " * (words - 1) + "[1](https://example.org/python)"
    markdown, errors = validate_report(QUESTION, report, SOURCES)
    assert bool(errors) == (words >= 500)
    if not errors:
        assert markdown == report


def test_filtered_sources_keep_original_numbers_and_existing_links():
    report = "Commit [3]. See [Python](https://example.org/python#commit)."
    markdown, errors = validate_report(QUESTION, report, SOURCES)
    assert not errors
    assert markdown == report.replace("[3]", "[3](https://example.org/sqlite)")
    checked, stats = verify_citations(markdown, [s["url"] for s in SOURCES])
    assert checked == markdown
    assert stats["citations_verified"] == 2


def test_filtered_and_unknown_references_are_flagged_without_guessing():
    markdown, errors = validate_report(QUESTION, "Commit [2]. Close [8].", SOURCES)
    assert errors
    assert "https://" not in markdown
    assert "unresolved" in markdown.lower() or "unverified" in markdown.lower()


def test_requested_inline_links_are_required():
    _, errors = validate_report(QUESTION, "Commit before closing.", SOURCES)
    assert errors


@pytest.mark.parametrize("reply, status", [
    ("Commit [1].", "done"),
    ("word " * 1142 + "[1]", "incomplete"),
    ("Commit [1]. Close [8].", "incomplete"),
])
async def test_report_saved_with_verified_links_and_status(tmp_path, monkeypatch, reply, status):
    import json
    from src import research_handler
    from src.deep_research import DeepResearcher

    monkeypatch.setattr(research_handler, "RESEARCH_DATA_DIR", tmp_path)
    handler = research_handler.ResearchHandler()
    researcher = DeepResearcher.__new__(DeepResearcher)
    researcher.findings = [dict(SOURCES[0], summary="Python transaction documentation")]
    researcher.max_report_tokens = 3000
    researcher.category = ""
    prompts = []

    async def answer(messages, **kwargs):
        prompts.append(messages[0]["content"])
        return reply

    async def run(query, *args, _task_entry, **kwargs):
        report = await researcher._final_report(query, "Evidence")
        stats = {"citations": researcher._final_citation_stats, "validation_errors": researcher.validation_errors}
        _task_entry.update(raw_report=report, researcher=researcher, stats=stats)
        return handler._format_research_report(query, report, stats, 1, researcher.findings)

    researcher._llm = answer
    monkeypatch.setattr(handler, "call_research_service", run)
    try:
        task = handler.start_research("qa-report", QUESTION, "http://localhost", "test", hard_timeout=60)
        await task["task"]
        saved = json.loads((tmp_path / "qa-report.json").read_text(encoding="utf8"))
        assert saved["status"] == status
        assert saved["result"] == saved["raw_report"] == handler.get_result("qa-report")
        assert saved["sources"] == SOURCES[:1]
        from bs4 import BeautifulSoup
        page = BeautifulSoup(handler.get_report_html("qa-report"), "html.parser")
        links = [a["href"] for a in page.find_all("a", href=True) if a.get_text(strip=True) == "1"]
        assert links == [SOURCES[0]["url"]]
        assert ("Incomplete report" in page.get_text()) == (status == "incomplete")
        assert saved["stats"]["citations"]["citations_verified"] == 1
        assert ("Incomplete report" in saved["result"]) == (status == "incomplete")
        assert len(prompts) == 1 and "499 words" in prompts[0] and "1500" not in prompts[0]
    finally:
        handler.shutdown()


def test_numbered_citations_leave_code_and_array_indices_alone():
    sample = "\x60rows[1]\x60 and rows[3] "
    report, errors = validate_report(QUESTION, sample + "[1][3]", SOURCES)
    assert not errors
    assert report == sample + "[1](https://example.org/python)[3](https://example.org/sqlite)"


@pytest.mark.parametrize("request_text", ["<500 words", "at most 499 words", "499-word limit"])
def test_explicit_cap_is_checked_after_linking(request_text):
    _, errors = validate_report(request_text, "word " * 499 + "[1]", SOURCES)
    assert any("499 word" in error for error in errors)


def test_grouped_citations_and_examples():
    code = "\x60[example](https://example.org/python)\x60"
    counts = {}
    markdown, errors = validate_report(QUESTION, code + " [1, 3]", SOURCES, stats=counts)
    assert not errors
    assert markdown == code + " [1](https://example.org/python), [3](https://example.org/sqlite)"
    assert counts["citations_verified"] == 2


def test_inline_code_in_link_labels_does_not_hide_urls():
    good = "[`commit()`](https://example.org/python)"
    bad = "[`close()`](https://unverified.example)"
    example = "```md\n[example](https://example.org/python) [3]\n```"
    stats = {}
    report, errors = validate_report(QUESTION, f"{good} {bad}\n{example}", SOURCES, stats=stats)
    assert "unverified.example" not in report
    assert good in report and example in report
    assert errors
    assert stats == {"citations_verified": 1, "citations_stripped": 1, "citations_total": 2}


@pytest.mark.parametrize("question", [
    "Summarize without citations.",
    "No citations please.",
    "No citations required.",
    "Explain how to use citations.",
    "Do not cite sources.",
    "Don't include inline citations.",
    "Explain how citations work.",
    "Why is this button clickable?",
    "How do I cite a book?",
    "You do not need to provide citations.",
])
def test_citation_mentions_do_not_impose_a_requirement(question):
    assert validate_report(question, "Summary.", SOURCES)[1] == []


@pytest.mark.parametrize("question", [
    "Cite your sources.", "Include inline citations.", "Summary with citations.",
    "Please provide clickable links.", "Citations are required.",
])
def test_explicit_citation_request(question):
    assert validate_report(question, "Summary.", SOURCES)[1] == ["No verified inline citations."]


async def test_only_numbers_from_prompt_ledger_resolve():
    from src.deep_research import DeepResearcher

    researcher = DeepResearcher.__new__(DeepResearcher)
    researcher.findings = [
        {"source_id": i, "url": f"https://example.org/{i}", "summary": "Research evidence"}
        for i in range(1, 62)
    ]
    researcher.max_report_tokens = 3000
    researcher.category = ""
    prompts = []

    async def answer(messages, **kwargs):
        prompts.append(messages[0]["content"])
        return "Commit [60]. Close [61]. See [direct](https://example.org/61)."

    researcher._llm = answer
    report = await researcher._final_report(QUESTION, "Evidence")
    assert "[60]" in prompts[0] and "[61]" not in prompts[0]
    assert "[60](https://example.org/60)" in report
    assert "[61] (unresolved source)" in report
    assert researcher.validation_errors
    assert "[direct](https://example.org/61)" in report
    assert researcher._final_citation_stats["citations_verified"] == 2
