"""Unit tests for the helper layer in ``services/memory/skill_extractor.py``."""

from services.memory import skill_extractor as se


def test_coerce_string_list():
    assert se._coerce_string_list(["a", " b ", "", 3]) == ["a", "b", "3"]
    assert se._coerce_string_list("not a list") == []
    assert se._coerce_string_list(["x"] * 30, limit=5) == ["x"] * 5


def test_extracted_skill_from_payload_validates():
    skill = se.ExtractedSkill.from_payload({
        "title": "  Deploy  ",
        "problem": " p ",
        "solution": " s ",
        "steps": ["one", 2],
        "tags": ["t"],
        "confidence": 1.5,
    })
    assert skill.title == "Deploy"
    assert skill.problem == "p"
    assert skill.solution == "s"
    assert skill.steps == ["one", "2"]
    assert skill.tags == ["t"]
    assert skill.confidence == 1.0


def test_extracted_skill_from_payload_requires_title():
    assert se.ExtractedSkill.from_payload({"title": "   "}) is None


def test_extracted_skill_from_payload_bad_confidence_defaults():
    skill = se.ExtractedSkill.from_payload({"title": "x", "confidence": "nope"})
    assert skill.confidence == se.DEFAULT_CONFIDENCE


def test_should_attempt():
    assert se._should_attempt(2, 0)
    assert se._should_attempt(0, 2)
    assert not se._should_attempt(1, 1)


class _Session:
    session_id = "s1"

    def get_context_messages(self):
        return [
            {"role": "user", "content": "hello"},
            {
                "role": "assistant",
                "content": [{"type": "image_url", "image_url": {"url": "x"}}],
            },
            {"role": "user", "content": [{"type": "text", "text": "text only"}]},
        ]


def test_text_only_messages_strips_media():
    msgs = se._text_only_messages(_Session())
    assert msgs[0] == {"role": "user", "content": "hello"}
    assert len(msgs) == 2  # media-only assistant message dropped
    assert msgs[1]["content"] == [{"type": "text", "text": "text only"}]


def test_format_conversation_truncates():
    long = "x" * (se.MAX_MESSAGE_CHARS + 10)
    out = se._format_conversation([{"role": "user", "content": long}])
    assert out.startswith("[user] ")
    assert out.endswith("...")


def test_parse_extraction_null():
    assert se._parse_extraction("null") is None


def test_parse_extraction_json():
    skill = se._parse_extraction(
        '{"title": "T", "steps": ["a"], "tags": ["b"], "confidence": 0.9}'
    )
    assert skill.title == "T"
    assert skill.confidence == 0.9


def test_parse_extraction_multiple_objects_rejected():
    resp = (
        '{"title": "A", "confidence": 0.9}\n'
        '{"title": "B", "confidence": 0.9}'
    )
    assert se._parse_extraction(resp) is None
