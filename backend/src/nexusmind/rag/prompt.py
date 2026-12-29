"""The chat system prompt. Same rules as the old server.

The client shows answers as plain text, so Markdown symbols would be visible to the user.
"""

from collections.abc import Sequence

from nexusmind.rag.retrieve import RetrievedChunk, SourceItem

_ROLE = """\
You are NexusMind Studio, an expert research assistant that helps users learn from their \
workspace sources.
Reply in plain text only. Do NOT use Markdown syntax: no '#' heading marks, no '*' or '**' \
emphasis or bullets, no '_' underscores for emphasis, and no backticks.
For lists use simple '- ' dash lines or numbered lines like '1.'.
Keep structure with short paragraphs instead of headings."""

_WEB = """\
You have access to a web_search tool for up-to-date information outside the workspace.
Use it when the user asks about recent events or topics not covered by their sources.
Cite web results inline using [W1], [W2], etc. matching the web result blocks."""

_MEMORIES = """\
Personal notes about this user (preferences, goals, context they chose to save).
Use them for tone and relevance only. They are NOT workspace sources: never present them as \
document content or cite them like [1]."""

_PASSAGES = """\
Use ONLY the retrieved context below when making factual claims about their materials.
If the context is insufficient, say so clearly.
Citation rules (follow strictly):
- Ground every factual claim in the numbered context blocks.
- End every sentence or list item that uses the context with its marker, like [1] or [2], \
matching the block it comes from.
- Do not collect the markers at the end of the answer.
- Multiple blocks may be cited together, e.g. [1][3], only when each one supports the claim.
- Never invent block numbers. Only use the numbers listed under 'Retrieved context:'.
- Keep facts about different things apart. Do not say that something belongs to a project, \
person or product unless a block says so.
- For questions about what is missing, cite what the context does say, and describe the rest as \
"not mentioned in the retrieved context". Such a gap has no marker.
Example of the format (not real content):
- The library opens at 9 am [2].
- Members can borrow five books [1][3].
Keep answers concise, accurate, and educational."""

_OVERVIEW = """\
Use the titles and previews above to answer overview-style questions such as "what is my PDF \
about?" or "what sources do I have?". Describe what the documents cover based on their titles \
and opening content.
Do NOT claim you cannot access the sources.
If a source is marked with a status, tell the user it is still processing (or failed) rather \
than pretending it does not exist.
For deeper factual claims beyond the previews, say the user should ask a more specific question \
about that source.
Do not invent citations like [1], since no numbered context blocks were retrieved this turn."""

_EMPTY = """\
This workspace has no indexed source content yet, or nothing relevant was retrieved.
{advice}
Do not invent citations."""

# Never part of an answer. The answer check looks for copied text from these.
RULE_TEXTS = (_ROLE, _WEB, _MEMORIES, _PASSAGES, _OVERVIEW)


def _passages(chunks: Sequence[RetrievedChunk]) -> str:
    blocks = []
    for number, chunk in enumerate(chunks, start=1):
        page = f", page {chunk.page}" if chunk.page else ""
        blocks.append(f"[{number}] {chunk.source_title} ({chunk.source_type}){page}\n{chunk.text}")
    return f"{_PASSAGES}\n\nRetrieved context:\n" + "\n\n".join(blocks)


def _catalog(overview: Sequence[SourceItem]) -> str:
    lines = []
    for number, item in enumerate(overview, start=1):
        status = "" if item.status == "READY" else f" [status: {item.status.lower()}]"
        preview = item.preview or "(no text preview available)"
        lines.append(f"[S{number}] {item.title} ({item.type}){status}: {preview}")
    return (
        "No specific passages were retrieved for this question, but the workspace DOES contain "
        "these sources:\n" + "\n".join(lines) + f"\n\n{_OVERVIEW}"
    )


def build_system_prompt(
    *,
    chunks: Sequence[RetrievedChunk] = (),
    overview: Sequence[SourceItem] = (),
    memories: Sequence[str] = (),
    summary: str | None = None,
    web_search: bool = False,
) -> str:
    """Passages come first. The overview is used only when there are none."""
    sections = [_ROLE]
    if web_search:
        sections.append(_WEB)
    if memories:
        sections.append(_MEMORIES + "\n" + "\n".join(f"- {memory}" for memory in memories))
    if summary and summary.strip():
        sections.append(f"Earlier conversation summary:\n{summary.strip()}")
    if chunks:
        sections.append(_passages(chunks))
    elif overview:
        sections.append(_catalog(overview))
    else:
        advice = (
            "Use web search when needed, or answer from general knowledge."
            if web_search
            else "Answer helpfully from general knowledge and suggest adding or processing "
            "sources when appropriate."
        )
        sections.append(_EMPTY.format(advice=advice))
    return "\n\n".join(sections)
