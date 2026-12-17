import re
import unicodedata
from typing import Literal

from pydantic import Field, model_validator
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from app.database.study import Word
from app.services.ai import OFF, Article, Output, Unavailable

TONES = "āáǎàēéěèīíǐìōóǒòūúǔùǖǘǚǜ"
TRANSCRIPTION = re.compile(r"\s*\(([a-zü" + TONES + r" ']+)\)", re.I)


HAN = re.compile(r"[\u3400-\u9fff\U00020000-\U0002fa1f]+")
PINYIN = TRANSCRIPTION
TONE = re.compile("[āáǎàēéěèīíǐìōóǒòūúǔùǖǘǚǜ]", re.I)


def validate_chinese(part):
    if not HAN.search(part):
        raise Unavailable(OFF)
    for span in HAN.finditer(part):
        match = PINYIN.match(part, span.end())
        if not match or not TONE.search(match[1]):
            raise Unavailable(OFF)


def clean(text):
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


def split_term(text):
    if not re.search("[一-鿿]", text):
        return text, ""
    return TRANSCRIPTION.sub("", text), " ".join(TRANSCRIPTION.findall(text))


class Meaning(Output):
    translation: str = Field(min_length=1, max_length=160)
    example: str = Field(min_length=1, max_length=450)


class Definition(Meaning):
    language: Literal["EN", "DE", "ES", "FR", "ZH", "OTHER"]
    pinyin: str = Field(max_length=400)


class Lesson(Article):
    glossary: list[Meaning] = Field(min_length=5, max_length=8)

    @model_validator(mode="after")
    def aligned(self):
        if len(self.words) != len(self.glossary):
            raise ValueError("glossary")
        return self


class Listening(Lesson):
    grammar: str = Field(min_length=1, max_length=600)

    @model_validator(mode="after")
    def bounded(self):
        if len(self.text) > 2000 or len("\n".join(self.questions)) > 800:
            raise ValueError("long script")
        return self


async def save_word(s, uid, lang, term, source, meaning=None, pinyin=""):
    term, inline = split_term(term)
    translation = meaning.translation if meaning else ""
    normalized = clean(term)
    if not normalized or not any(c.isalpha() for c in normalized):
        raise Unavailable(OFF)
    lookup = select(Word).filter_by(user_id=uid, language=lang, normalized=normalized)
    if not meaning:
        existing = await s.scalar(lookup.limit(1))
        if existing:
            return existing
    else:
        old = await s.scalar(lookup.filter_by(sense="").with_for_update())
        if old:
            old.sense, old.translation, old.example = (
                clean(translation),
                translation,
                meaning.example,
            )
            old.pinyin = pinyin or inline or old.pinyin
            await s.flush()
            return old
    stmt = insert(Word).values(
        user_id=uid,
        language=lang,
        expression=term,
        normalized=normalized,
        sense=clean(translation),
        translation=translation,
        example=meaning.example if meaning else "",
        pinyin=pinyin or inline,
        source=source,
    )
    return await s.scalar(
        stmt.on_conflict_do_update(
            constraint="uq_word_sense", set_={"example": stmt.excluded.example}
        ).returning(Word)
    )


async def save_lesson(s, task, article):
    for i, term in enumerate(article.words):
        meaning = article.glossary[i] if isinstance(article, Lesson) else None
        await save_word(s, task.user_id, task.language, term, task.kind, meaning)


async def personal_words(s, uid, lang):
    base = select(Word).filter_by(user_id=uid, language=lang)
    hard = await s.scalars(base.order_by(Word.known_count, Word.next_review_at, Word.id).limit(2))
    recent = await s.scalars(base.order_by(Word.id.desc()).limit(8))
    terms = {w.normalized: w.expression for w in [*hard, *recent]}
    return list(terms.values())[:5] if len(terms) >= 3 else []


async def add_manual(s, user, text, ai):
    term = " ".join(text.split())
    if not 1 <= len(term) <= 120 or not any(c.isalpha() for c in term):
        raise ValueError("пришли слово или фразу до 120 символов")
    item = await ai.call(
        user.telegram_id,
        Definition,
        "Detect expression language (OTHER if unsupported), translate its meaning into Russian "
        "and give a natural example in the source language. For Chinese include tone-marked "
        "pinyin after each Han span in the example, and pinyin alone in pinyin. Else leave empty.",
        {"term": term},
    )
    if item.language == "OTHER":
        raise ValueError("пришли выражение на одном из пяти языков тренажёра")
    if item.language == "ZH" and (
        not re.search("[一-鿿]", term) or not re.search("[" + TONES + "]", item.pinyin, re.I)
    ):
        raise Unavailable(OFF)
    if item.language == "ZH":
        validate_chinese(item.example)
    async with s.begin():
        return await save_word(s, user.id, item.language, term, "manual", item, item.pinyin)


async def get_word(s, user, wid):
    word = await s.get(Word, wid)
    if not word or word.user_id != user.id:
        raise ValueError("слово недоступно")
    return word


async def word_page(s, user, page):
    return (
        await s.scalars(
            select(Word)
            .filter_by(user_id=user.id)
            .order_by(Word.id.desc())
            .offset(page * 8)
            .limit(9)
        )
    ).all()
