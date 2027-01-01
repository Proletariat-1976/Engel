"""Tests for the strictly read-only offline learning diagnostic tool."""
from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fsrs import Scheduler

from app.core import archive
from app.core.database import DatabaseManager
from app.core.models import AppSettings
from tools.learning_audit import _retention_multiplier, main, run_audit


def _seed_synthetic_db(tmp_path: Path) -> tuple[DatabaseManager, Path]:
    db_path = tmp_path / 'user.db'
    seed_path = tmp_path / 'seed.db'
    db = DatabaseManager(seed_db_path=seed_path, user_db_path=db_path, seeds_dir=tmp_path / 'empty')
    db.init_all()
    db.save_settings(AppSettings(desired_retention=0.95, daily_new_limit=20, daily_review_mode='due'))
    book_id = db.save_book('en', 'Audit Book')
    now = datetime(2026, 12, 29, 12, 0, 0, tzinfo=timezone.utc)

    words = ['alpha', 'beta', 'gamma', 'delta']
    cards = []
    for i, w in enumerate(words):
        entry, card = db.create_custom_entry(dict(
            lang='en', headword=w, gloss_zh=f'释义{i}',
            contexts=[dict(sentence=f'Use ___ here {i}.', target_form=w)],
            book_ids=[book_id],
        ))
        card.lifecycle_state = 'active'
        card.stage = 2 if i < 2 else 1
        card.reps = 2
        card.lapses = 3 if i == 0 else 0
        # i=0 overdue (-2d), i=1 today (0d), i=2 (+3d), i=3 (+10d)
        offsets = [-2, 0, 3, 10]
        card.due_at = (now + timedelta(days=offsets[i])).isoformat()
        db.update_card(card)
        cards.append(card)

    with closing(sqlite3.connect(db_path)) as conn:
        for i, card in enumerate(cards):
            log_id = f'log-{i}'
            rating = 1 if i == 0 else 3
            reviewed_at = (now - timedelta(days=i % 2, hours=1)).isoformat()
            conn.execute(
                '''INSERT INTO review_logs(
                       id, card_id, context_id, reviewed_at, card_type, stage, hint_level,
                       user_input, verdict, rating, overridden, ttfk_ms, active_duration_ms,
                       was_idle, error_tags_json
                   ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                (
                    log_id, card.card_id, None, reviewed_at, 'concept_recall', card.stage,
                    1 if i == 1 else 0, words[i], 'miss' if i == 0 else 'exact', rating,
                    1 if i == 3 else 0, 1200 + i * 100, 60000, 1 if i == 3 else 0, '[]',
                ),
            )
            payload = {
                'number': 1,
                'retest': False,
                'mode': 'cloze',
                'stage': card.stage,
                'holdout': i == 2,
                'independent': i in (2, 3),
                'predicted': 0.90 if i < 2 else 0.95,
                'aids': ['text'] if i == 1 else [],
                'reveal': i == 0,
                'log': log_id,
                'rating': rating,
            }
            conn.execute(
                '''INSERT INTO study_events(card_id, lang, occurred, question_id, kind, payload)
                   VALUES (?,?,?,?,?,?)''',
                (card.card_id, 'en', reviewed_at, f'q-{i}', 'attempt', json.dumps(payload)),
            )
        # Non-first attempt (retry) and retest must be excluded from first-attempt metrics
        conn.execute(
            '''INSERT INTO study_events(card_id, lang, occurred, question_id, kind, payload)
               VALUES (?,?,?,?,?,?)''',
            (cards[0].card_id, 'en', now.isoformat(), 'q-r', 'attempt',
             json.dumps({'number': 2, 'retest': False, 'mode': 'cloze', 'stage': 1, 'independent': True, 'aids': []})),
        )
        conn.commit()
    return db, db_path


def test_audit_metrics_and_strict_read_only(tmp_path: Path):
    _, db_path = _seed_synthetic_db(tmp_path)
    before_files = sorted(p.name for p in tmp_path.iterdir())
    before_stat = db_path.stat()
    now = datetime(2026, 12, 29, 12, 0, 0, tzinfo=timezone.utc)

    report = run_audit(db_path=db_path, lang='en', days=30, now=now)

    after_files = sorted(p.name for p in tmp_path.iterdir())
    after_stat = db_path.stat()
    assert before_files == after_files
    assert before_stat.st_size == after_stat.st_size
    assert before_stat.st_mtime_ns == after_stat.st_mtime_ns

    lang = report['languages']['en']
    assert lang['cards']['high_lapse_cards_ge3'] == 1
    assert lang['cards']['active_concept_stages'] == {'1': 2, '2': 2}

    cr = lang['first_attempts']['concept_recall']
    assert cr['total'] == 4
    assert cr['independent_count'] == 2
    assert cr['independent_rate'] == 0.5
    assert cr['fsrs_pass_count'] == 3
    assert cr['fsrs_retention_rate'] == 0.75
    assert cr['predicted_mean'] == 0.925
    assert cr['assisted_count'] == 1
    assert cr['revealed_count'] == 1

    assert lang['first_attempts']['holdout']['total'] == 1
    assert lang['first_attempts']['holdout']['independent_count'] == 1
    assert lang['review_logs']['overridden'] == 1
    assert lang['review_logs']['ratings'] == {'Again': 1, 'Hard': 0, 'Good': 3, 'Easy': 0}

    fc = lang['due_forecast']
    assert fc['overdue_scope'] == 1
    assert fc['today_scope'] == 1
    assert fc['next_7d_scope'] == 2
    assert fc['next_nd_scope'] == 3

    wl = lang['workload']
    assert wl['active_days'] == 2
    # Non-idle duration excludes i=3 (was_idle=1)
    assert wl['active_minutes_per_day_mean'] == 1.5
    assert wl['all_duration_minutes_per_day_mean'] == 2.0


def test_retention_multiplier_matches_fsrs_power_law():
    decay = float(Scheduler().parameters[20])
    m92 = _retention_multiplier(0.95, 0.92, decay)
    m90 = _retention_multiplier(0.95, 0.90, decay)
    assert m92['interval_ratio'] > 1.5
    assert m92['load_ratio'] < 0.7
    assert m90['interval_ratio'] > m92['interval_ratio']
    assert m90['load_ratio'] < m92['load_ratio']


def test_audit_supports_vprofile_empty_and_json_cli(tmp_path: Path, capsys):
    db, _ = _seed_synthetic_db(tmp_path)
    vp = tmp_path / 'sample.vprofile'
    stream = archive.export(db)
    vp.write_bytes(stream.read())
    stream.close()

    rc = main(['--vprofile', str(vp), '--json'])
    assert rc == 0
    data = json.loads(capsys.readouterr().out)
    assert data['profile']['kind'] == 'archive'
    assert data['languages']['en']['first_attempts']['concept_recall']['total'] == 4

    # Empty DB works cleanly
    empty_dir = tmp_path / 'empty_profile'
    empty_dir.mkdir()
    empty_db = DatabaseManager(
        seed_db_path=empty_dir / 'seed.db',
        user_db_path=empty_dir / 'user.db',
        seeds_dir=tmp_path / 'no_seeds',
    )
    empty_db.init_all()
    rc2 = main(['--db', str(empty_dir / 'user.db')])
    assert rc2 == 0
    out2 = capsys.readouterr().out
    assert '暂无卡片记录' in out2


def test_audit_database_and_api_endpoint(tmp_path: Path):
    from fastapi.testclient import TestClient

    from app.api.server import create_app
    from app.core.learning_audit import audit_database

    db, _ = _seed_synthetic_db(tmp_path)
    direct = audit_database(db, lang='en', days=30)
    assert direct['languages']['en']['first_attempts']['concept_recall']['total'] == 4

    app = create_app(db=db, session_token='audit-tok')
    with TestClient(app) as client:
        assert client.get('/api/stats/audit').status_code == 403
        headers = {'X-Engel-Token': 'audit-tok'}
        assert client.get('/api/stats/audit?days=0', headers=headers).status_code == 400

        res_en = client.get('/api/stats/audit?lang=en&days=30', headers=headers)
        assert res_en.status_code == 200
        body = res_en.json()
        assert body['languages']['en']['first_attempts']['concept_recall']['total'] == 4
        assert 'Engel 学习数据只读诊断报告' in body['markdown']

        res_all = client.get('/api/stats/audit?lang=all', headers=headers)
        assert res_all.status_code == 200
        assert 'en' in res_all.json()['languages']
