"""Exercise a versioned course on isolated synthetic data."""
import pytest

from app.core import catalog
from app.core.database import DatabaseManager
from app.core.session import SessionManager


def packet(version):
    meta = dict(lang='en', title='A1', book_uid='lr:en:a1', version=version, course_schema='four-plus-one-v1')
    word = dict(lang='en', sense_uid='fixture:play', headword='play', pos='v.', gloss_zh='玩',
                contexts=[dict(sentence='We ___ games.', target_form='play', blank_answers=['play'])])
    return meta, [word]


def test_official_update_matches_original_without_changing_progress(tmp_path):
    db = DatabaseManager(tmp_path/'seed.db', tmp_path/'user.db', tmp_path/'empty')
    db.init_all()
    book = db.save_book('en', '改过名字的原册')
    other = db.save_book('en', '另一册')
    eid, = catalog.commit(db, '', 'en', book, decoded=packet('2.6.9'))['created_ids']
    opts = dict(decoded=packet('2.6.10'), prefer_package_target=True, revise_fields=True)
    plan = catalog.preview(db, '', 'en', other, **opts)
    assert plan['target_book']['id'] == book and plan['installed_version'] == '2.6.9'
    sm = SessionManager(db)
    card = db.get_card_by_entry('custom', eid, 'concept_recall')
    sm.complete_stage0(card.card_id)
    cue = sm.next_item(lang='en', force_cooldown_bypass=True)['cue']
    with pytest.raises(ValueError, match='未交卷'):
        catalog.commit(db, '', 'en', other, fingerprint=plan['fingerprint'], **opts)
    assert sm.next_item(lang='en')['cue']['question_id'] == cue['question_id']
    sm.submit_answer(card.card_id, cue['context_id'], cue['mode'], ['play'])
    before = db.get_card(card.card_id)
    db.save_book('en', '改过名字的原册', book, False)
    plan = catalog.preview(db, '', 'en', other, **opts)
    out = catalog.commit(db, '', 'en', other, fingerprint=plan['fingerprint'], **opts)
    assert out['book_id'] == book and not out['imported_count']
    assert db.get_card(card.card_id) == before
    with db._connect_user() as c:
        assert not c.execute('SELECT enabled FROM books WHERE id=?', (book,)).fetchone()[0]
        assert not c.execute('SELECT 1 FROM book_entries WHERE book_id=?', (other,)).fetchone()
    with pytest.raises(ValueError, match='高于导入版本'):
        catalog.preview(db, '', 'en', book, decoded=packet('2.6.9'))
