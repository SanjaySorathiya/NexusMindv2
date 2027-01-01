"""The chat system prompt. Rules come from the old server (OLD_VERSION_NOTES.md, section 10)."""

from nexusmind.rag.prompt import WEB_FAILED, WEB_UNAVAILABLE, build_system_prompt
from nexusmind.rag.retrieve import RetrievedChunk, SourceItem
from nexusmind.rag.web_search import WebResult

CITE_RULE = "Never invent block numbers"


def _chunk(text: str, page: int | None = None) -> RetrievedChunk:
    return RetrievedChunk(
        source_id="s",
        source_title="Book",
        source_type="PDF",
        chunk_id="c",
        chunk_index=0,
        page=page,
        text=text,
        score=1.0,
    )


OVERVIEW = [
    SourceItem(title="Ready doc", type="PDF", status="READY", preview="starts here"),
    SourceItem(title="Late doc", type="TEXT", status="PROCESSING", preview=""),
]


def test_every_prompt_asks_for_plain_text() -> None:
    for prompt in (
        build_system_prompt(),
        build_system_prompt(chunks=[_chunk("a")]),
        build_system_prompt(overview=OVERVIEW),
    ):
        assert "plain text only" in prompt
        assert "Markdown" in prompt


def test_passages_are_numbered_in_order_with_their_page() -> None:
    prompt = build_system_prompt(chunks=[_chunk("first", page=3), _chunk("second")])
    assert "[1] Book (PDF), page 3\nfirst" in prompt
    assert "[2] Book (PDF)\nsecond" in prompt
    assert CITE_RULE in prompt


def test_passages_ask_for_a_marker_on_every_claim() -> None:
    prompt = build_system_prompt(chunks=[_chunk("a")])
    assert "every sentence or list item" in prompt
    assert "Do not collect the markers at the end" in prompt
    assert "Example of the format" in prompt


def test_passages_have_a_rule_for_missing_information() -> None:
    prompt = build_system_prompt(chunks=[_chunk("a")])
    assert "what is missing" in prompt
    assert "not mentioned in the retrieved context" in prompt
    assert "what is missing" not in build_system_prompt(overview=OVERVIEW)


def test_the_overview_is_used_only_without_passages() -> None:
    assert "[S1]" not in build_system_prompt(chunks=[_chunk("a")], overview=OVERVIEW)
    prompt = build_system_prompt(overview=OVERVIEW)
    assert "[S1] Ready doc (PDF): starts here" in prompt
    assert "[S2] Late doc (TEXT) [status: processing]: (no text preview available)" in prompt
    assert CITE_RULE not in prompt


def test_without_sources_it_answers_from_general_knowledge() -> None:
    prompt = build_system_prompt()
    assert "general knowledge" in prompt
    assert "Do not invent citations" in prompt


def test_memories_are_never_cited() -> None:
    prompt = build_system_prompt(chunks=[_chunk("a")], memories=["likes short answers"])
    assert "- likes short answers" in prompt
    assert "NOT workspace sources" in prompt
    assert "NOT workspace sources" not in build_system_prompt(chunks=[_chunk("a")])


def test_the_summary_is_added_when_there_is_one() -> None:
    assert "Earlier conversation summary:\nWe spoke of DNS." in build_system_prompt(
        summary=" We spoke of DNS. "
    )
    assert "Earlier conversation summary" not in build_system_prompt(summary="  ")


def test_web_results_are_numbered_and_come_with_their_rules() -> None:
    results = [WebResult("One", "https://a.example", "first"), WebResult("Two", "https://b", "2nd")]
    for prompt in (
        build_system_prompt(web_results=results),
        build_system_prompt(chunks=[_chunk("a")], web_results=results),
        build_system_prompt(overview=OVERVIEW, web_results=results),
    ):
        assert "[W1] One (https://a.example)\nfirst" in prompt
        assert "[W2] Two (https://b)\n2nd" in prompt
        assert "also covers these web results" in prompt
    assert "[W1]" not in build_system_prompt(chunks=[_chunk("a")])


def test_a_missing_web_search_is_explained() -> None:
    assert build_system_prompt(web_note=WEB_FAILED).endswith(WEB_FAILED)
    assert WEB_UNAVAILABLE in build_system_prompt(chunks=[_chunk("a")], web_note=WEB_UNAVAILABLE)
    assert "web search" not in build_system_prompt(chunks=[_chunk("a")])


def test_it_never_denies_that_it_learns_facts() -> None:
    prompt = build_system_prompt(chunks=[_chunk("a")], can_remember=True)
    assert "Never say that you cannot save" in prompt
    assert "cannot save" not in build_system_prompt()  # without Mem0 it really cannot
