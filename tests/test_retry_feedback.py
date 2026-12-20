"""Retry clues are not the full reading notes shown at reveal."""

import pytest

from app.core.database import DatabaseManager
from app.core.models import AppSettings, ContextItem, EntryItem
from app.core.practice import PracticeAction, Question
from app.core.session import SessionManager
from app.plugins.registry import registry


def test_formal_sentence_retry_keeps_safe_contrast_until_reveal(tmp_path):
    db = DatabaseManager(seeds_dir=tmp_path / "empty")
    db.init_all()
    _, card = db.create_custom_entry(dict(
        lang="en", headword="bank", gloss_zh="河岸", gloss_l2="the side of a river",
        sense_synonyms={"riverbank": "同义复合词，本题考 bank。"},
        contexts=[dict(sentence="We sat on the ___ of a river.", target_form="bank",
                       blank_answers=["bank"], valid_synonyms=["edge"],
                       synonym_notes={"edge": "泛指物体的边缘；专指河岸用 BANK。"})],
    ))
    sm = SessionManager(db)
    sm.complete_stage0(card.card_id)
    cue = sm.next_item(lang="en")["cue"]
    turn = {k: cue[k] for k in ("card_id", "context_id", "mode", "question_id", "submission_id")}
    retry = sm.submit_answer(**turn, user_answers=["edge"])
    grade = retry["grade"]
    assert not retry["committed"] and retry["reveal_info"] is None
    assert grade["free_retry"] and grade["verdict"] == "valid_synonym"
    assert "泛指物体的边缘" in grade["feedback_detail"]
    assert "bank" not in str(grade).lower()

    turn["submission_id"] = retry["next_submission_id"]
    revealed = sm.submit_answer(**turn, user_answers=[""], reveal=True)
    assert revealed["grade"]["expected_answers"] == ["bank"]
    assert revealed["reveal_info"]["sentence_filled"] == "We sat on the bank of a river."
    assert "bank" in revealed["reveal_info"]["sense_synonyms"]["riverbank"]


def test_formal_typo_retry_locates_the_blank_without_sending_the_correction(tmp_path):
    db = DatabaseManager(seeds_dir=tmp_path / "empty")
    db.init_all()
    _, card = db.create_custom_entry(dict(
        lang="en", headword="take ... for granted", gloss_zh="认为理所当然",
        contexts=[dict(sentence="Don't ___ it ___.", target_form="take ... for granted",
                       blank_answers=["take", "for granted"])],
    ))
    sm = SessionManager(db)
    sm.complete_stage0(card.card_id)
    cue = sm.next_item(lang="en")["cue"]
    turn = {k: cue[k] for k in ("card_id", "context_id", "mode", "question_id", "submission_id")}
    retry = sm.submit_answer(**turn, user_answers=["take", "for grnated"])
    grade = retry["grade"]
    assert grade["free_retry"] and grade["verdict"] == "typo" and grade["retry_blank"] == 1
    assert "granted" not in str(grade) and retry["reveal_info"] is None
    turn["submission_id"] = retry["next_submission_id"]
    done = sm.submit_answer(**turn, user_answers=["take", "for granted"])
    assert done["grade"]["expected_answers"] == ["take", "for granted"]
    assert not done["recall"]["independent"]


@pytest.mark.parametrize("lang, headword, synonym, note, gloss, hidden", [
    ("en", "bank", "riverbank", "近义表达，词义相近；本题目标词为 bank。", "河岸", ["bank"]),
    ("de", "die Straße", "die Gasse", "Near-synonym of die Straße; target answer here is die Strasse.",
     "street", ["Straße", "Strasse"]),
])
def test_practice_bare_retry_never_echoes_answer_or_alters_notes(lang, headword, synonym, note, gloss, hidden):
    entry = EntryItem(id="bare", lang=lang, headword=headword, gloss_zh=gloss, sense_synonyms={synonym: note})
    question = Question(entry, None, "zh")
    assert question.prompt()["gloss"] == gloss
    action = PracticeAction(round_id="r", index=0, action="answer", answers=[synonym])
    retry = question.evaluate(action, AppSettings())
    assert retry["retry"] and retry["detail"]
    assert all(word.casefold() not in str(retry).casefold() for word in hidden)
    reveal = question.evaluate(action.model_copy(update={"action": "reveal"}), AppSettings())
    assert reveal["expected"] == [headword] and reveal["sense_synonyms"][synonym] == note


@pytest.mark.parametrize("lang, headword, answers, synonym, hidden", [
    ("en", "run", ["ran"], "jogged", ["RUN", "ran"]),
    ("en", "to", ["to"], "toward", ["to"]),
    ("de", "abfahren", ["fährt", "ab"], "fährt ... los", ["abfahren", "fährt", "faehrt", "ab"]),
])
@pytest.mark.parametrize("custom_note", [False, True])
def test_note_and_fallback_cover_every_blank(lang, headword, answers, synonym, hidden, custom_note):
    spoilers = " / ".join(hidden)
    ctx = ContextItem(
        id="ctx", entry_id="v", sentence=" ... ".join(["___"] * len(answers)),
        target_form=" ... ".join(answers), blank_answers=answers, valid_synonyms=[synonym],
        synonym_notes={synonym: f"更口语化；本题目标词为 {spoilers}。"} if custom_note else {},
        collocation_hint=f"搭配 {spoilers}",
    )
    entry = EntryItem(id="v", lang=lang, headword=headword, gloss_zh="释义", gloss_l2=f"义项 {spoilers}")
    result = registry.get(lang).grade(synonym.split(" ... "), entry, ctx, "concept_recall", AppSettings())
    assert result.free_retry and result.matched_synonym == synonym
    assert result.expected_answers == answers  # Internal plugin contract, not the retry response.
    assert all(word.casefold() not in result.feedback_detail.casefold() for word in hidden)
    assert ("更口语化" if custom_note else "搭配线索") in result.feedback_detail


def test_automatic_length_counts_only_consecutive_synonyms_and_splits_words():
    entry = EntryItem(id='v', lang='en', headword='video clip', gloss_zh='视频片段',
                      sense_synonyms={'clip': '短说法；本题用完整说法。'})
    q = Question(entry, None, 'bare')
    def answer(word):
        return q.evaluate(PracticeAction(round_id='r', index=0, action='answer', answers=[word]), AppSettings())
    assert '词长' not in answer('vidoe clip')['detail']
    assert '词长' not in answer('clip')['detail']
    retry = answer('clip')
    assert '5 + 4 个字母' in retry['detail'] and 'video' not in str(retry)
