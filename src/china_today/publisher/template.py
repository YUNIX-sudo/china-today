"""HTML message template for the editor Telegram channel.

Keeps formatting in one place so the bot module stays a thin loop. All
user-supplied text (summary, reasoning, source_ref) is HTML-escaped —
posts come from Telegram/Twitter/RSS and may contain `<`, `&`, etc. that
would otherwise break Telegram's HTML parse mode.
"""

from __future__ import annotations

import html

from ..models import Post

# importance_score 1-5 -> emoji indicator, low to high.
_IMPORTANCE_EMOJI = {1: "⚪", 2: "🟢", 3: "🟡", 4: "🟠", 5: "🔴"}


def render(post: Post) -> str:
    """Render a Post as an HTML (parse_mode="HTML") Telegram message.

    Layout: emoji + bold summary, an importance line, reasoning as an
    italic blockquote, then a link to the original (or source/source_ref
    if no url was collected).
    """
    score = post.importance_score
    emoji = _IMPORTANCE_EMOJI.get(score, "⚪") if score is not None else "⚪"

    summary = html.escape(post.summary or post.text[:280])
    reasoning = html.escape(post.reasoning or "")
    score_text = str(score) if score is not None else "?"

    lines = [
        f"{emoji} <b>{summary}</b>",
        f"Важность: {score_text}/5",
    ]
    if reasoning:
        lines.append(f"<i><blockquote>{reasoning}</blockquote></i>")

    if post.url:
        lines.append(f'<a href="{html.escape(post.url)}">Источник</a>')
    else:
        source = html.escape(post.source.value)
        source_ref = html.escape(post.source_ref)
        lines.append(f"Источник: {source} / {source_ref}")

    return "\n".join(lines)
