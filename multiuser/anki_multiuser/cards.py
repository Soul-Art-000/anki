# Copyright: Anki Software, LLC and contributors
# License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

"""Turns cards into HTML for the web reviewer.

The type-in-the-answer handling mirrors qt/aqt/reviewer.py.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass
from typing import Any

from anki.cards import Card
from anki.collection import Collection
from anki.sound import AVTag, SoundOrVideoTag, TTSTag

TYPE_ANSWER_RE = re.compile(r"\[\[type:(.+?)\]\]")
PLAY_RE = re.compile(r"\[anki:play:([qa]):(\d+)\]")
ANSWER_RULE = "<hr id=answer>"


@dataclass
class TypeAnswer:
    # None if the field is unknown, empty if the field is blank
    expected: str | None
    font: str = "Arial"
    size: int = 20
    combining: bool = True
    ignore_case: bool = False


def _type_answer(card: Card, text: str) -> TypeAnswer | None:
    match = TYPE_ANSWER_RE.search(text)
    if not match:
        return None
    modifiers, _, name = match.group(1).rpartition(":")
    parts = modifiers.split(":")
    answer = TypeAnswer(
        expected=None, combining="nc" not in parts, ignore_case="ci" in parts
    )
    for fld in card.note_type()["flds"]:
        if fld["name"] == name:
            expected = card.note()[name]
            if "cloze" in parts:
                expected = card.col.extract_cloze_for_typing(expected, card.ord + 1)
            answer.expected = expected
            answer.font = str(fld["font"])
            answer.size = int(fld["size"])
            break
    return answer


def _style(answer: TypeAnswer) -> str:
    font = re.sub(r"[^\w \-]", "", answer.font)
    return html.escape(f"font-family: '{font}'; font-size: {answer.size}px")


def _question_filter(card: Card, text: str) -> str:
    answer = _type_answer(card, text)
    if answer is None:
        return text
    if answer.expected is None:
        replacement = "Yazılacak alan bulunamadı."
    elif not answer.expected:
        replacement = ""
    else:
        replacement = (
            "<center><input type=text id=typeans autocomplete=off autocapitalize=off"
            f' spellcheck=false style="{_style(answer)}"></center>'
        )
    return TYPE_ANSWER_RE.sub(lambda _m: replacement, text)


def _answer_filter(card: Card, question: str, text: str, typed: str) -> str:
    answer = _type_answer(card, question)
    if answer is None or not answer.expected:
        return TYPE_ANSWER_RE.sub("", text)
    if not TYPE_ANSWER_RE.search(text):
        return text
    compared = card.col.compare_answer(
        answer.expected, typed, answer.combining, answer.ignore_case
    )
    result = f'<div style="{_style(answer)}">{compared}</div>'
    if ANSWER_RULE in text:
        # keep the separator above the comparison when {{FrontSide}} is used
        text = text.replace(ANSWER_RULE, "")
        result = ANSWER_RULE + result
    return TYPE_ANSWER_RE.sub(lambda _m: result, text)


def _av_tag(tag: AVTag) -> dict[str, Any]:
    if isinstance(tag, SoundOrVideoTag):
        return {"type": "file", "name": tag.filename}
    assert isinstance(tag, TTSTag)
    return {
        "type": "tts",
        "text": tag.field_text,
        "lang": tag.lang.replace("_", "-"),
        "speed": tag.speed,
    }


def _finish(col: Collection, text: str) -> str:
    text = col.media.escape_media_filenames(text)
    return PLAY_RE.sub(
        lambda m: (
            f'<button type=button class="replay" data-side="{m[1]}"'
            f' data-index="{m[2]}" aria-label="Sesi çal">'
            '<svg viewBox="0 0 24 24" width="24" height="24" aria-hidden="true">'
            '<path d="M8 5v14l11-7z" fill="currentColor"/></svg></button>'
        ),
        text,
    )


def _body_class(card: Card) -> str:
    return f"card card{card.ord + 1}"


def render_question(card: Card) -> dict[str, Any]:
    output = card.render_output()
    return {
        "html": _finish(
            card.col,
            f"<style>{output.css}</style>"
            + _question_filter(card, output.question_text),
        ),
        "body_class": _body_class(card),
        "audio": [_av_tag(tag) for tag in output.question_av_tags],
        "autoplay": card.autoplay(),
    }


def render_answer(card: Card, typed: str = "") -> dict[str, Any]:
    output = card.render_output()
    return {
        "html": _finish(
            card.col,
            f"<style>{output.css}</style>"
            + _answer_filter(card, output.question_text, output.answer_text, typed),
        ),
        "body_class": _body_class(card),
        "audio": [_av_tag(tag) for tag in output.answer_av_tags],
        # {{FrontSide}} may contain the question's play buttons
        "question_audio": [_av_tag(tag) for tag in output.question_av_tags],
        "autoplay": card.autoplay(),
    }
