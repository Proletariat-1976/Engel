"""End-to-end HTTP, scheduling, grading and migration tests."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.api.server import create_app
from app.core.database import DatabaseManager
from app.core.models import AppSettings
from app.core.quotes import load_quotes, pick_random_quote
from app.core.session import SessionManager
from app.plugins.registry import registry


@pytest.fixture()
def temp_env(tmp_path: Path, tiny_seeds):
    db = DatabaseManager(
        seed_db_path=tmp_path / "lexicon_seed.db",
        user_db_path=tmp_path / "user_data.db",
    )
    db.init_all()
    sessions = SessionManager(db)
    return db, sessions


def test_optional_quotes_and_category_filter(tmp_path):
    path = tmp_path / 'test-quotes.json'
    assert [q.id for q in load_quotes(path)] == ['q_fallback']
    assert pick_random_quote(path=path).id == 'q_fallback'
    path.write_text('invalid', encoding='utf-8')
    assert [q.id for q in load_quotes(path)] == ['q_fallback']
    rows = [dict(id='a', text='One', category='sla'), dict(id='b', text='Two', category='revolutionary')]
    path.write_text(json.dumps(rows), encoding='utf-8')
    assert pick_random_quote('sla', path=path).id == 'a'
    assert pick_random_quote(exclude_id='a', path=path).id == 'b'


def test_dual_sqlite_seed_compilation(temp_env):
    db, _ = temp_env
    entries = db.list_entries_with_cards()
    assert len(entries) == 6
    en_count = sum(1 for r in entries if r["entry"]["lang"] == "en")
    de_count = sum(1 for r in entries if r["entry"]["lang"] == "de")
    assert en_count == 2
    assert de_count == 4
    # Each seed entry starts with 1 concept_recall card
    for row in entries:
        assert len(row["cards"]) == 1
        assert row["cards"][0]["card_type"] == "concept_recall"


def test_german_noun_strict_article_segmentation(temp_env):
    db, _ = temp_env
    de = registry.get("de")
    settings = AppSettings(german_ascii_grading=False)
    tisch = db.get_entry("seed", "de_fixture_a")
    assert tisch is not None
    ctx = tisch.contexts[0]

    # Exact match
    r_ok = de.grade(["der Tisch"], tisch, ctx, "concept_recall", settings)
    assert r_ok.verdict == "exact"

    # Case error (den Tisch vs der Tisch): edit distance is 1, MUST NOT be typo!
    r_case = de.grade(["den Tisch"], tisch, ctx, "concept_recall", settings)
    assert r_case.verdict == "form_slip"
    assert "case_error" in r_case.diagnostics
    assert r_case.suggested_rating == 2
    assert r_case.require_retype is True
    assert r_case.trigger_form_drill is False

    # Gender error (die Tisch): MUST NOT wipe concept card or spawn noun form_drill
    r_gen = de.grade(["die Tisch"], tisch, ctx, "concept_recall", settings)
    assert r_gen.verdict == "form_slip"
    assert "gender_error" in r_gen.diagnostics
    assert r_gen.suggested_rating == 2
    assert r_gen.trigger_form_drill is False

    # Missing article
    r_miss_art = de.grade(["Tisch"], tisch, ctx, "concept_recall", settings)
    assert r_miss_art.verdict == "form_slip"
    assert "missing_article" in r_miss_art.diagnostics

    # Capitalization error on German noun
    r_cap = de.grade(["der tisch"], tisch, ctx, "concept_recall", settings)
    assert r_cap.verdict == "form_slip"
    assert "capitalization_error" in r_cap.diagnostics


def test_german_submission_time_ascii_tolerance(temp_env):
    db, _ = temp_env
    de = registry.get("de")
    strasse = db.get_entry("seed", "de_fixture_b")
    assert strasse is not None
    ctx = strasse.contexts[0]

    # Disabled by default: Strasse != Straße
    strict = AppSettings(german_ascii_grading=False)
    r_strict = de.grade(["die Strasse"], strasse, ctx, "concept_recall", strict)
    assert r_strict.verdict != "exact"

    # Enabled: target-aware submission-time ASCII match succeeds with gentle ß notice
    relaxed = AppSettings(german_ascii_grading=True)
    r_ok = de.grade(["die Strasse"], strasse, ctx, "concept_recall", relaxed)
    assert r_ok.verdict == "exact"
    assert r_ok.ascii_notice is not None
    assert "ß" in r_ok.ascii_notice


def test_session_flow_sovereignty_and_anti_idle(temp_env):
    db, sessions = temp_env

    # Suspend all except 1 German noun so we can test Stage 0 cooldown & bypass deterministically
    tisch_card = db.get_card_by_entry("seed", "de_fixture_a", "concept_recall")
    assert tisch_card is not None
    for c in db.list_cards():
        if c.card_id != tisch_card.card_id:
            c.lifecycle_state = "suspended"
            db.update_card(c)

    # 1. Stage 0 encode
    first = sessions.next_item(langs=["de"])
    assert first["status"] == "item"
    assert first["cue"]["mode"] == "stage0_encode"
    assert first["stage0_batch"]["is_last_in_batch"] is True

    # 2. Complete Stage 0 -> persists across new SessionManager and goes straight to blind test (zero cooldown deadlock!)
    sessions.complete_stage0(tisch_card.card_id)
    restarted_sessions = SessionManager(db)
    quiz_res = restarted_sessions.next_item(langs=["de"], force_cooldown_bypass=False)
    assert quiz_res["status"] == "item"
    assert quiz_res["cue"]["mode"] == "cloze"
    assert quiz_res["stage0_quiz_remaining"] == 1

    # 3. Anti-idle check: even if was_idle=True & 180s elapsed, exact answer is NEVER downgraded!
    ctx_id = quiz_res["cue"]["context_id"]
    sub_idle = restarted_sessions.submit_answer(
        card_id=tisch_card.card_id,
        context_id=ctx_id,
        mode="cloze",
        user_answers=["der Tisch"],
        hint_level=0,
        ttfk_ms=180000,
        active_duration_ms=180000,
        was_idle=True,
    )
    assert sub_idle["committed"] is True
    assert sub_idle["rating"] == 3  # Good, NOT Hard/Again!

    # 5. Exact post-submission rating override (3 -> 4)
    ov = restarted_sessions.override_review_rating(sub_idle["log_id"], 4)
    assert ov["rating"] == 4
    assert ov["card_snapshot"]["reps"] == 1  # Not double-counted!

    # 6. Noun article slip stays on concept card (no noun form_drill)
    sub_slip = restarted_sessions.submit_answer(
        card_id=tisch_card.card_id,
        context_id=ctx_id,
        mode="cloze",
        user_answers=["die Tisch"],
        hint_level=0,
        ttfk_ms=2000,
        active_duration_ms=2500,
        was_idle=False,
    )
    assert sub_slip["grade"]["verdict"] == "form_slip"
    assert sub_slip["rating"] == 2
    assert sub_slip["woke_form_drill"] is False
    assert db.get_card_by_entry("seed", "de_fixture_a", "form_drill") is None

    # 7. Manual familiarity 30 days automatically unlocks tier 2 & stage 2
    nehmen_card = db.get_card_by_entry("seed", "de_fixture_c", "concept_recall")
    assert nehmen_card is not None
    fam = restarted_sessions.set_card_familiarity(nehmen_card.card_id, preset="known_30d")
    assert fam["unlocked_tier"] == 2
    assert fam["stage"] == 2

    # 8. L2 hint triggers in-session delayed retest (not immediately committed)
    restarted_sessions.set_card_suspended(tisch_card.card_id, False)
    l2_res = restarted_sessions.submit_answer(
        card_id=tisch_card.card_id,
        context_id=ctx_id,
        mode="cloze",
        user_answers=["der Tisch"],
        hint_level=2,
        ttfk_ms=4000,
        active_duration_ms=5000,
        was_idle=False,
    )
    assert l2_res["committed"] is False
    assert l2_res["queued_retest"] is True


def test_http_api_token_auth_and_quick_capture(tmp_path: Path, tiny_seeds):
    db = DatabaseManager(
        seed_db_path=tmp_path / "lexicon_seed.db",
        user_db_path=tmp_path / "user_data.db",
    )
    app = create_app(db=db, session_token="test-secret-token")
    client = TestClient(app)

    # Health is public; /api/cover requires X-Engel-Token
    assert client.get("/api/health").status_code == 200
    assert client.get("/api/cover").status_code == 403

    headers = {"X-Engel-Token": "test-secret-token"}
    cover = client.get("/api/cover", headers=headers)
    assert cover.status_code == 200
    assert cover.json()["app_name"] == "Engel"
    assert cover.json()["current_lang"] == "en"
    assert cover.json()["total_entries"] == 2
    assert cover.json()["all_total_entries"] == 6
    cover_de = client.get("/api/cover?lang=de", headers=headers)
    assert cover_de.status_code == 200
    assert cover_de.json()["current_lang"] == "de"
    assert cover_de.json()["total_entries"] == 4

    # Index HTML injects startup token & static assets load
    idx = client.get("/")
    assert idx.status_code == 200
    assert 'content="test-secret-token"' in idx.text
    assert client.get("/css/style.css").status_code == 200
    assert client.get("/js/app.js").status_code == 200

    # Quick Capture custom entry + backup strips API key + delete custom entry
    s = client.get("/api/settings", headers=headers).json()
    s["ai_api_key"] = "test-placeholder"
    assert client.put("/api/settings", headers=headers, json=s).status_code == 200

    backup = client.get("/api/backup/export", headers=headers).json()
    assert backup["settings"]["ai_api_key"] == ""

    created = client.post(
        "/api/entries",
        headers=headers,
        json={
            "lang": "de",
            "entry_type": "word_sense",
            "headword": "der Überblick",
            "pos": "Nomen",
            "gloss_zh": "概览；全局把握",
            "morphology": {"gender": "der", "lemma": "Überblick", "plural": "die Überblicke"},
            "contexts": [
                {
                    "sentence": "Nach der Zusammenfassung ist ___ endlich klar.",
                    "target_form": "der Überblick",
                    "blank_answers": ["der Überblick"],
                    "inflection_tier": 0,
                }
            ],
            "skip_stage0": True,
        },
    )
    assert created.status_code == 200
    eid = created.json()["entry"]["id"]
    assert created.json()["card"]["lifecycle_state"] == "active"

    # Extra context can be appended to a seed entry without mutating seed DB
    extra = client.post(
        "/api/entries/seed/de_fixture_c/contexts",
        headers=headers,
        json={
            "sentence": "Im Winter möchte ich immer einen Schal ___.",
            "target_form": "nehmen",
            "blank_answers": ["nehmen"],
            "inflection_tier": 0,
        },
    )
    assert extra.status_code == 200

    # Delete custom entry cleanly
    deleted = client.delete(f"/api/entries/{eid}", headers=headers)
    assert deleted.status_code == 200


def test_existing_user_db_schema_migration(tmp_path: Path, tiny_seeds):
    import sqlite3

    user_db = tmp_path / "legacy_user.db"
    conn = sqlite3.connect(str(user_db))
    conn.executescript(
        """
        CREATE TABLE custom_contexts (
            id TEXT PRIMARY KEY,
            entry_source TEXT NOT NULL DEFAULT 'custom',
            entry_id TEXT NOT NULL,
            sentence TEXT NOT NULL,
            target_form TEXT NOT NULL,
            blank_answers_json TEXT NOT NULL DEFAULT '[]',
            inflection_tier INTEGER NOT NULL DEFAULT 0,
            tense_hint TEXT,
            translation_zh TEXT NOT NULL DEFAULT '',
            collocation_hint TEXT NOT NULL DEFAULT '',
            valid_synonyms_json TEXT NOT NULL DEFAULT '[]',
            difficulty INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL
        );
        INSERT INTO custom_contexts (
            id, entry_source, entry_id, sentence, target_form, blank_answers_json, created_at
        ) VALUES ('legacy_c1', 'seed', 'en_fixture_a', 'Legacy ___ sentence.', 'bear', '["bear"]', '2026-01-01T00:00:00Z');
        """
    )
    conn.commit()
    conn.close()

    db = DatabaseManager(
        seed_db_path=tmp_path / "lexicon_seed.db",
        user_db_path=user_db,
    )
    db.init_all()
    bear = db.get_entry("seed", "en_fixture_a")
    assert bear is not None
    assert any(c.id == "legacy_c1" for c in bear.contexts)


def test_stage0_micro_batch_draining_and_back_navigation(temp_env):
    db, sessions = temp_env
    s = db.get_settings()
    s.stage0_batch_size = 3
    db.save_settings(s)

    seen_ids: list[str] = []
    # View 3 new DE words in a micro-batch
    for expected_idx in (1, 2, 3):
        item = sessions.next_item(langs=["de"])
        assert item["status"] == "item"
        assert item["cue"]["mode"] == "stage0_encode"
        batch = item["stage0_batch"]
        assert batch["index"] == expected_idx
        assert batch["target_size"] == 3
        assert batch["viewed_ids"] == seen_ids
        assert batch["is_last_in_batch"] is (expected_idx == 3)
        cid = item["cue"]["card_id"]
        seen_ids.append(cid)
        sessions.complete_stage0(cid)

    # Stepping back to card 1 works and re-completing it is idempotent (no quota double-count)
    prev_preview = sessions.get_stage0_card_preview(seen_ids[0])
    assert prev_preview["cue"]["mode"] == "stage0_encode"
    assert prev_preview["cue"]["card_id"] == seen_ids[0]
    before_count = sessions._new_introduced_today_counts.get("de", 0)
    sessions.complete_stage0(seen_ids[0])
    assert sessions._new_introduced_today_counts.get("de", 0) == before_count
    assert sessions._new_introduced_today_counts.get("en", 0) == 0

    # Batch full -> immediately drains all 3 cards in blind recall before introducing card 4!
    drained = []
    for rem in (3, 2, 1):
        quiz = sessions.next_item(langs=["de"])
        assert quiz["status"] == "item"
        assert quiz["cue"]["mode"] == "cloze"
        assert quiz["stage0_quiz_remaining"] == rem
        drained.append(quiz["cue"]["card_id"])
        sessions.submit_answer(
            card_id=quiz["cue"]["card_id"],
            context_id=quiz["cue"]["context_id"],
            mode="cloze",
            user_answers=[""],
            reveal=True,
        )
    assert set(drained) == set(seen_ids)

    # After draining all 3, next item starts a fresh micro-batch (card 4, index 1)
    nxt = sessions.next_item(langs=["de"])
    assert nxt["status"] == "item"
    assert nxt["cue"]["mode"] == "stage0_encode"
    assert nxt["stage0_batch"]["index"] == 1
    assert nxt["cue"]["card_id"] not in seen_ids

    # Strict per-language isolation: German activity never touches English quota or queue!
    en_summary = sessions.get_queue_summary(lang="en")
    de_summary = sessions.get_queue_summary(lang="de")
    assert de_summary["reviews_today"] == 3
    assert en_summary["reviews_today"] == 0
    en_next = sessions.next_item(lang="en")
    assert en_next["cue"]["lang"] == "en"
    assert en_next["cue"]["mode"] == "stage0_encode"
    assert en_next["stage0_batch"]["index"] == 1


def test_zero_apikey_batch_prompt_and_txt_importer(tmp_path: Path, tiny_seeds):
    db = DatabaseManager(
        seed_db_path=tmp_path / "lexicon_seed.db",
        user_db_path=tmp_path / "user_data.db",
    )
    app = create_app(db=db, session_token="imp-tok")
    client = TestClient(app)
    headers = {"X-Engel-Token": "imp-tok"}

    # 1. Mixed mode is rejected; single-language plugin prompts work dynamically
    bad_mixed = client.post(
        "/api/import/prompt",
        headers=headers,
        json={"lang": "mixed", "words_text": "der Mann"},
    )
    assert bad_mixed.status_code == 400

    p_de = client.post(
        "/api/import/prompt",
        headers=headers,
        json={"lang": "de", "words_text": "der Mann\nabfahren"},
    )
    assert p_de.status_code == 200
    assert "der Mann" in p_de.json()["prompt"] and "严禁混入其他语种" in p_de.json()["prompt"]

    p_en = client.post(
        "/api/import/prompt",
        headers=headers,
        json={"lang": "en", "words_text": "evidently"},
    )
    assert p_en.status_code == 200
    assert "evidently" in p_en.json()["prompt"]

    # 2. Structured DE .txt blocks + 1 duplicate + 1 broken block + 1 cross-language intrusion (en)
    sample_de_reply = """
    好的，这是为你生成的德语词卡文本，直接导入即可：
    ```txt
    ===
    语种: de
    词目: der Mann
    词性: Nomen
    级别: A1
    音标: /deːɐ̯ man/
    释义: 男人；成年男性
    外文释义: eine erwachsene männliche Person
    词源: 古日耳曼词根，与英语 man 同源
    名词复数: die Männer
    例句: An der Ecke wartet ___ auf den Bus. | der Mann | 街角那位男士正在等公交车。 | 第一格 | 0
    近义词: der Herr => der Herr 偏礼貌尊称「先生」；目标词是中性泛指「男人」。
    ===
    语种: de
    词目: abfahren
    词性: Verb
    级别: A1
    释义: （车船）出发；启程
    动词变化: strong | fährt ab | fuhr ab | ist abgefahren
    可分前缀: ab
    例句: Wann will der Zug ___? | abfahren | 火车何时发车？ | 不定式 | 0
    例句: Der Zug ___ pünktlich um acht ___. | fährt ;; ab | 火车八点整准时发车。 | 现在时三单双空 | 1
    ===
    语种: en
    词目: evidently
    释义: 明显地（混入德语包时应被拦截）
    ===
    语种: de
    词目: der Tisch
    释义: 桌子（重复测试）
    ===
    语种: de
    词目: broken_only_headword
    ===
    ```
    """

    prev = client.post(
        "/api/import/preview",
        headers=headers,
        json={"raw_text": sample_de_reply, "default_lang": "de"},
    )
    assert prev.status_code == 200
    pdata = prev.json()
    assert pdata["format_detected"] == "txt_blocks"
    assert len(pdata["entries"]) == 3  # der Mann + abfahren + duplicate der Tisch
    assert len(pdata["duplicates"]) == 1
    assert pdata["duplicates"][0]["headword"] == "der Tisch"
    assert len(pdata["errors"]) == 2  # cross-language evidently + broken_only_headword
    assert any("不符" in e["reason"] for e in pdata["errors"])

    # 3. Commit German batch import (skipping duplicate)
    com_de = client.post(
        "/api/import/commit",
        headers=headers,
        json={"raw_text": sample_de_reply, "default_lang": "de", "skip_duplicates": True},
    )
    assert com_de.status_code == 200
    assert com_de.json()["imported_count"] == 2
    assert com_de.json()["skipped_duplicates"] == 1

    # 4. Import English batch separately into EN space
    sample_en_reply = """
    ===
    语种: en
    词目: evidently
    词性: adv.
    级别: B2
    释义: 明显地；显然（据迹象推断）
    例句: She was ___ exhausted after the overnight shift. | evidently | 经过通宵值班后，她显然精疲力竭。 | | 0
    近义词: obviously => obviously 偏重一眼就能看出；目标词偏向通过迹象或证据推断。
    ===
    """
    com_en = client.post(
        "/api/import/commit",
        headers=headers,
        json={"raw_text": sample_en_reply, "default_lang": "en", "skip_duplicates": True},
    )
    assert com_en.status_code == 200
    assert com_en.json()["imported_count"] == 1

    en_plugin = registry.get("en")
    de_plugin = registry.get("de")
    settings = AppSettings()

    ev_id = com_en.json()["created_ids"][0]
    ev_entry = db.get_entry("custom", ev_id)
    assert ev_entry is not None and ev_entry.headword == "evidently"
    r_syn = en_plugin.grade(["obviously"], ev_entry, ev_entry.contexts[0], "concept_recall", settings)
    assert r_syn.verdict == "valid_synonym"
    assert "证据推断" in r_syn.feedback_detail

    ab_id = com_de.json()["created_ids"][1]
    ab_entry = db.get_entry("custom", ab_id)
    assert ab_entry is not None and de_plugin.supports_form_drill(ab_entry) is True
    assert ab_entry.contexts[1].blank_answers == ["fährt", "ab"]

    # 5. Also verify JSON & minimalist quick-line auto-detection
    ql_prev = client.post(
        "/api/import/preview",
        headers=headers,
        json={"raw_text": "der Apfel | 苹果\ndas Buch | 书", "default_lang": "de"},
    )
    assert ql_prev.status_code == 200
    assert ql_prev.json()["format_detected"] == "quick_lines"
    assert len(ql_prev.json()["entries"]) == 2

    json_prev = client.post(
        "/api/import/preview",
        headers=headers,
        json={
            "raw_text": '[{"lang":"en","headword":"candid","gloss_zh":"坦率的"}]',
            "default_lang": "en",
        },
    )
    assert json_prev.status_code == 200
    assert json_prev.json()["format_detected"] == "json"
    assert json_prev.json()["entries"][0]["headword"] == "candid"
