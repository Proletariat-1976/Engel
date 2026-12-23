"""Regression checks for scheduling, validation and import."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from fastapi.testclient import TestClient

from app.api.server import create_app
from app.core.database import DatabaseManager
from app.core.importer import parse_batch_text
from app.core.scheduler import FSRSEngine
from app.core.session import SessionManager


def _make_db(tmp_path: Path) -> DatabaseManager:
    db = DatabaseManager(
        seed_db_path=tmp_path / "seed.db",
        user_db_path=tmp_path / "user.db",
    )
    db.init_all()
    return db


def test_l2_retest_queue_isolation_peek_and_context_rotation(tmp_path: Path, tiny_seeds) -> None:
    db = _make_db(tmp_path)
    sm = SessionManager(db)

    # Activate 2 German cards: de_fixture_a and de_fixture_b
    cards_de = db.list_cards(langs=["de"])
    tisch = next(c for c in cards_de if c.entry_id == "de_fixture_a")
    strasse = next(c for c in cards_de if c.entry_id == "de_fixture_b")
    now_iso = datetime.now(timezone.utc).isoformat()
    for c in (tisch, strasse):
        c.lifecycle_state = "active"
        c.due_at = now_iso
        db.update_card(c)

    # Pass de_fixture_a with L2 skeleton hint -> enters delayed retest queue
    entry_tisch = db.get_entry("seed", "de_fixture_a")
    assert entry_tisch is not None
    c1_id = entry_tisch.contexts[0].id
    res = sm.submit_answer(
        card_id=tisch.card_id,
        context_id=c1_id,
        mode="cloze",
        user_answers=["der Tisch"],
        hint_level=2,
    )
    assert res["queued_retest"] is True
    assert res["committed"] is False

    # Queue summary must NOT double-count tisch in both due_reviews and in_session_retests
    summary = sm.get_queue_summary(lang="de")
    assert summary["due_reviews"] == 1  # only strasse
    assert summary["in_session_retests"] == 1  # tisch

    # Immediately fetching next DE item must NOT re-serve tisch! It must serve strasse
    nxt = sm.next_item(lang="de")
    assert nxt["status"] == "item"
    assert nxt["cue"]["entry_id"] == "de_fixture_b"

    # Answering an EN card must NOT decrement DE retest gap or DE encoded counter
    en_cards = db.list_cards(langs=["en"])
    opt = next(c for c in en_cards if c.entry_id == "en_fixture_b")
    opt.lifecycle_state = "active"
    opt.due_at = now_iso
    db.update_card(opt)
    gap_before = sm._retest_queue[0].remaining_gap
    sm.submit_answer(
        card_id=opt.card_id,
        context_id="en_fixture_b_c1",
        mode="cloze",
        user_answers=["optimistic"],
        hint_level=0,
    )
    assert sm._retest_queue[0].remaining_gap == gap_before

    # When gap reaches 0, next_item PEEKS (double-fetch doesn't drop it) and rotates away from c1_id
    sm._retest_queue[0].remaining_gap = 0
    rt1 = sm.next_item(lang="de")
    rt2 = sm.next_item(lang="de")
    assert rt1["cue"]["card_id"] == tisch.card_id
    assert rt1["cue"]["is_retest"] is True
    assert rt1["cue"]["context_id"] != c1_id
    assert rt2["cue"]["card_id"] == tisch.card_id  # not dropped by double-fetch!

    # Committing retest consumes it once and for all
    commit_res = sm.submit_answer(
        card_id=tisch.card_id,
        context_id=rt1["cue"]["context_id"],
        mode="cloze",
        user_answers=["der Tisch"],
        hint_level=0,
        is_retest=True,
        retest_reason="l2_hint",
    )
    assert commit_res["committed"] is True
    assert len(sm._retest_queue) == 0


def test_api_validation_auth_non_ascii(tmp_path: Path, tiny_seeds) -> None:
    db = _make_db(tmp_path)
    app = create_app(db=db, session_token="secret-ascii-token")
    client = TestClient(app)
    headers = {"X-Engel-Token": "secret-ascii-token"}

    # Non-ASCII token returns 403, NEVER 500
    r_bad_tok = client.get("/api/audio/stream/en/a.wav?t=中文令牌")
    assert r_bad_tok.status_code == 403

    # Invalid entry_type rejected with 422 without poisoning DB
    r_bad_entry = client.post(
        "/api/entries",
        headers=headers,
        json={"lang": "en", "entry_type": "idiom", "headword": "break a leg", "gloss_zh": "祝好运"},
    )
    assert r_bad_entry.status_code == 422
    assert client.get("/api/cover?lang=en", headers=headers).status_code == 200
    assert client.get("/api/entries?lang=en", headers=headers).status_code == 200

    # Hint endpoint blocks stage0_encode spoiler
    en_card = db.list_cards(langs=["en"])[0]
    r_hint_bad = client.post(
        "/api/session/hint",
        headers=headers,
        json={"card_id": en_card.card_id, "mode": "stage0_encode", "next_hint_level": 1},
    )
    assert r_hint_bad.status_code == 400

    # Synonym endpoint validates non-empty & existing context
    assert client.post("/api/synonyms", headers=headers, json={"context_id": "nope", "synonym": "foo"}).status_code == 404
    assert client.post("/api/synonyms", headers=headers, json={"context_id": "en_fixture_b_c1", "synonym": "  "}).status_code == 400


def test_suspend_restart_override_familiarity_and_null_context_safety(tmp_path: Path, tiny_seeds) -> None:
    db = _make_db(tmp_path)
    sm = SessionManager(db)

    # Null fields in add_extra_context must NEVER poison DB
    db.add_extra_context(
        "seed",
        "en_fixture_a",
        {
            "sentence": "They could not ___ the cold wind.",
            "target_form": "bear",
            "blank_answers": ["bear"],
            "valid_synonyms": None,
            "synonym_notes": None,
            "translation_zh": None,
            "collocation_hint": None,
        },
    )
    ent = db.get_entry("seed", "en_fixture_a")
    assert ent is not None
    assert len(ent.contexts) == 2

    # Noun article slips stay on concept card and do not create form_drill.
    tisch = next(c for c in db.list_cards(langs=["de"]) if c.entry_id == "de_fixture_a")
    tisch.lifecycle_state = "active"
    db.update_card(tisch)
    sm.submit_answer(tisch.card_id, "de_fixture_a_c1", "cloze", ["die Tisch"])
    assert db.get_card_by_entry("seed", "de_fixture_a", "form_drill") is None

    # Suspend + unsuspend keeps unreviewed strong-verb form_drill as 'active' (not 'new')
    nehmen = next(c for c in db.list_cards(langs=["de"]) if c.entry_id == "de_fixture_c")
    nehmen.lifecycle_state = "active"
    db.update_card(nehmen)
    sm.submit_answer(nehmen.card_id, "de_fixture_c_c1", "cloze", ["nehmt"])
    drill = db.get_card_by_entry("seed", "de_fixture_c", "form_drill")
    assert drill is not None and drill.lifecycle_state == "active" and drill.reps == 0
    sm.set_card_suspended(nehmen.card_id, True)
    sm.set_card_suspended(nehmen.card_id, False)
    drill_after = db.get_card(drill.card_id)
    assert drill_after is not None and drill_after.lifecycle_state == "active"

    # Restarting SessionManager recovers daily new introduced count from DB
    new_en = next(c for c in db.list_cards(langs=["en"]) if c.lifecycle_state == "new")
    sm.complete_stage0(new_en.card_id)
    sm2 = SessionManager(db)
    summary2 = sm2.get_queue_summary(lang="en")
    assert sm2._new_introduced_today_counts["en"] == 1
    assert summary2["new_available"] == 1

    # High desired_retention manual familiarity calibration & downward tier reset
    settings = db.get_settings()
    settings.desired_retention = 0.97
    db.save_settings(settings)
    engine = FSRSEngine(desired_retention=0.97)
    opt = next(c for c in db.list_cards(langs=["en"]) if c.entry_id == "en_fixture_b")
    opt = engine.apply_manual_familiarity(opt, settings, preset="mastered_90d")
    assert opt.unlocked_tier == 2
    assert opt.fsrs_state["stability"] > 200  # must scale above 90 for R=0.97
    opt = engine.apply_manual_familiarity(opt, settings, preset="fresh_1d")
    assert opt.unlocked_tier == 0 and opt.stage == 1

    # Override review rating checks latest log & blocks suspended card
    opt.lifecycle_state = "active"
    db.update_card(opt)
    r1 = sm.submit_answer(opt.card_id, "en_fixture_b_c1", "cloze", ["optimistic"])
    r2 = sm.submit_answer(opt.card_id, "en_fixture_b_c2", "cloze", ["optimistic"])
    try:
        sm.override_review_rating(r1["log_id"], 1)
        assert False, "Should reject overriding non-latest review log"
    except ValueError:
        pass
    # Idempotent override with same rating does not mutate due_at
    due_before = db.get_card(opt.card_id).due_at
    sm.override_review_rating(r2["log_id"], r2["rating"])
    assert db.get_card(opt.card_id).due_at == due_before


def test_importer_and_retired_settings(tmp_path: Path, tiny_seeds) -> None:
    db = _make_db(tmp_path)

    # 1. German valency infinitive, 4-stem verb, Chinese verb_class, bold keys, 6 underscores, 4-col tier, stray ---
    raw_de = """
好的，以下是词条：
---
**语种**: de
**词目**: abhängen von + Dat
词性: Valenz
释义: 依赖于某条件
动词类型: 强变化
动词变化: strong | abhängen | hängt ab | hing ab | hat abgehangen
例句: Alles kann ______ der Lage ______. | von ... abhängen | 一切可能取决于局势。 | 0

语种: de
词目: der Apfel
词性: Nomen
释义: 苹果
名词复数: Äpfel
例句: Auf dem Tisch liegt ______. | der Apfel | 桌子上放着一个苹果。 | 0
"""
    parsed = parse_batch_text(raw_de, default_lang="de", db=db)
    assert len(parsed["errors"]) == 0
    assert len(parsed["entries"]) == 2
    e_abh, e_apf = parsed["entries"]
    assert e_abh["morphology"]["infinitive"] == "abhängen"
    assert e_abh["morphology"]["verb_class"] == "strong"
    assert e_abh["morphology"]["partizip_ii"] == "abgehangen"
    assert e_abh["contexts"][0]["sentence"].count("___") == 2
    assert e_abh["contexts"][0]["blank_answers"] == ["von", "abhängen"]
    assert e_abh["contexts"][0]["tense_hint"] is None and e_abh["contexts"][0]["inflection_tier"] == 0
    assert e_apf["morphology"]["plural"] == "die Äpfel"

    # 2. JSON string valid_synonyms must NOT iterate chars; broken JSONL line reported in errors
    raw_jsonl = (
        '{"lang":"en","headword":"candor","gloss_zh":"坦率","contexts":[{"sentence":"She spoke with ___.","blank_answers":["candor"],"valid_synonyms":"honesty"}]}\n'
        '{"lang":"en","headword":"broken"\n'
    )
    pj = parse_batch_text(raw_jsonl, default_lang="en", db=db)
    assert len(pj["entries"]) == 1
    assert pj["entries"][0]["contexts"][0]["valid_synonyms"] == ["honesty"]
    assert len(pj["errors"]) == 1

    # 3. Polysemous new sense of existing headword ("bear" = 熊) is NOT flagged as duplicate of "bear" (承受)
    raw_poly = "语种: en\n词目: bear\n词性: n.\n释义: 熊（大型哺乳动物）\n例句: A brown ___ crossed the river. | bear | 一头棕熊渡过了河。 | | 0"
    pp = parse_batch_text(raw_poly, default_lang="en", db=db)
    assert len(pp["entries"]) == 1 and pp["entries"][0]["_is_duplicate"] is False

    # Legacy settings must never be sent back to the UI or reactivate a model.
    with db._connect_user(write=True) as con:
        con.execute("INSERT OR REPLACE INTO settings VALUES('ai_enabled','true')")
    with TestClient(create_app(db, 'offline'), headers={'X-Engel-Token':'offline'}) as client:
        assert not any(k.startswith('ai_') for k in client.get('/api/settings').json())
        for path in ('draft', 'extra-context'):
            assert client.post('/api/ai/'+path, json={}).status_code == 404
