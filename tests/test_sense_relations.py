"""Regression tests for concept-recall relation scope in both language plugins."""

import pytest

from app.core.models import AppSettings, ContextItem, EntryItem
from app.plugins.registry import registry


@pytest.mark.parametrize(
    "lang, headword, sense, target, inflected",
    [
        ("en", "begin", "start", "began", "started"),
        ("de", "beginnen", "anfangen", "begann", "startete"),
    ],
)
def test_synonym_and_note_scope(lang, headword, sense, target, inflected):
    plugin = registry.get(lang)
    past = ContextItem(
        id="past", entry_id="begin", sentence="___", target_form=target,
        valid_synonyms=[inflected], synonym_notes={inflected: "过去时辨析"},
    )
    base = ContextItem(
        id="base", entry_id="begin", sentence="___", target_form=headword,
        valid_synonyms=[sense], synonym_notes={sense: "只用于这一句"},
    )
    entry = EntryItem(
        id="begin", lang=lang, headword=headword, gloss_zh="开始", contexts=[past, base],
    )

    def grade(answer, context=None):
        return plugin.grade([answer], entry, context, "concept_recall", AppSettings())

    # Even a base-form sentence alternative does not opt a legacy entry into bare retries.
    assert grade(sense).verdict == "miss"
    entry.sense_synonyms = {sense: "义项辨析"}
    result = grade(f" {sense.upper()}!")
    assert result.verdict == "valid_synonym" and result.free_retry
    assert result.matched_synonym == sense
    assert "义项辨析" in result.feedback_detail and "在此句成立" not in result.feedback_detail
    assert grade(inflected).verdict == "miss"
    assert grade(sense, past).verdict == "miss"
    assert grade(inflected, base).verdict == "miss"
    assert "过去时辨析" in grade(inflected, past).feedback_detail
    assert "只用于这一句" in grade(sense, base).feedback_detail
    base.synonym_notes.clear()
    fallback = grade(sense, base)
    assert fallback.verdict == "valid_synonym" and "义项辨析" not in fallback.feedback_detail


@pytest.mark.parametrize(
    "lang, headword, other, note",
    [
        ("en", "affect", "effect", "后者作动词指促成。"),
        ("de", "lehren", "leeren", "后者表示清空。"),
    ],
)
def test_explicit_confusable_is_not_a_free_typo(lang, headword, other, note):
    plugin = registry.get(lang)
    entry = EntryItem(id="item", lang=lang, headword=headword, gloss_zh="释义", confusables={other: note})
    cloze = ContextItem(id="ctx", entry_id="item", sentence="___", target_form=headword)
    for context in (None, cloze):
        result = plugin.grade([other], entry, context, "concept_recall", AppSettings())
        assert result.verdict == "miss" and result.suggested_rating == 1
        assert not result.free_retry and result.matched_synonym is None
        assert "confusable" in result.diagnostics and note in result.feedback_detail
        assert plugin.grade([headword], entry, context, "concept_recall", AppSettings()).verdict == "exact"


def test_german_sense_synonym_respects_ascii_setting():
    plugin = registry.get("de")
    entry = EntryItem(
        id="open", lang="de", headword="aufmachen", gloss_zh="打开",
        sense_synonyms={"öffnen": "语体更正式。"},
    )
    strict = plugin.grade(["oeffnen"], entry, None, "concept_recall", AppSettings())
    assert strict.verdict == "miss"
    relaxed = plugin.grade(["oeffnen"], entry, None, "concept_recall", AppSettings(german_ascii_grading=True))
    assert relaxed.verdict == "valid_synonym" and relaxed.matched_synonym == "öffnen"
    assert "语体更正式" in relaxed.feedback_detail


def test_split_sentence_synonym_does_not_leak_into_bare_recall():
    plugin = registry.get("de")
    ctx = ContextItem(
        id="train", entry_id="leave", sentence="Der Zug ___ jetzt ___.", target_form="fährt ab",
        blank_answers=["fährt", "ab"], valid_synonyms=["fährt ... los"],
        synonym_notes={"fährt ... los": "更口语化。"},
    )
    entry = EntryItem(id="leave", lang="de", headword="abfahren", gloss_zh="发车", contexts=[ctx])
    result = plugin.grade(["fährt", "los"], entry, ctx, "concept_recall", AppSettings())
    assert result.verdict == "valid_synonym" and "更口语化" in result.feedback_detail
    bare = plugin.grade(["fährt los"], entry, None, "concept_recall", AppSettings())
    assert bare.verdict == "miss"


@pytest.mark.parametrize('lemma,form', [('donate', 'donates'), ('donate', 'donating'), ('donate', 'donated'),
                                       ('go', 'went'), ('take', 'taken'), ('study', 'studies'), ('stop', 'stopped'),
                                       ('box', 'boxes'), ('run', 'running'), ('child', 'children')])
def test_confusable_forms_are_never_generated_synonyms(lemma, form):
    plugin = registry.get('en')
    entry = EntryItem(id='x', lang='en', headword='dedicate', gloss_zh='题献', confusables={lemma: '易混说明'})
    ctx = ContextItem(id='a', entry_id='x', sentence='___', target_form='dedicated')
    for c in [ctx, None]:
        result = plugin.grade([form], entry, c, 'concept_recall', AppSettings())
        assert result.verdict == 'miss' and not result.free_retry and 'confusable' in result.diagnostics
    ctx.valid_synonyms = [form]
    assert plugin.grade([form], entry, ctx, 'concept_recall', AppSettings()).free_retry
    ctx.valid_synonyms = [lemma]
    assert not plugin.grade([form], entry, ctx, 'concept_recall', AppSettings()).free_retry


def test_single_usage_replaces_legacy_per_field_and_rejects_other_forms():
    entry = EntryItem(id='book', lang='en', headword='booking', gloss_zh='预订',
                      sense_synonyms={'order': '原先的整卡说明'}, confusables={'ticket': '票不是预订。'},
                      extra_fields={'usages': [dict(id='only', pos='n.', gloss_zh='预订',
                                                     sense_synonyms={'reservation': '侧重保留座位。'})]})
    def grade(answer):
        return registry.get('en').grade([answer], entry, None, 'concept_recall', AppSettings())
    assert grade('reservation').free_retry and not grade('reservations').free_retry
    assert not grade('order').free_retry and 'confusable' in grade('tickets').diagnostics
    assert 'order' in entry.sense_synonyms


def test_third_person_is_not_a_typo_for_past_or_an_unrelated_verb():
    entry = EntryItem(id='x', lang='en', headword='dedicate', pos='v.', gloss_zh='题献',
                      confusables={'donate': '捐出实物并非题献。'})
    ctx = ContextItem(id='a', entry_id='x', sentence='Last year she ___ a book to him.', target_form='dedicated')
    def grade(word):
        return registry.get('en').grade([word], entry, ctx, 'concept_recall', AppSettings())
    assert grade('dedicates').verdict == 'form_slip' and not grade('dedicates').free_retry
    assert 'confusable' in grade('donates').diagnostics
    assert grade('dedictaed').verdict == 'typo'
