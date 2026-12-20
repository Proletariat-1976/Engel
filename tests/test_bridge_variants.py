"""Bridge languages, mixed exemptions and scoped spelling aliases, offline."""
from datetime import datetime, timedelta, timezone

import pytest

from app.core import catalog, exchange, holdouts, session, usages
from app.core.database import DatabaseManager
from app.core.models import AppSettings, ContextItem
from app.core.practice import Practice, PracticeAction, PracticeRequest
from app.core.session import SessionManager
from app.plugins.registry import registry


@pytest.fixture
def db(tmp_path):
    db = DatabaseManager(seeds_dir=tmp_path / 'empty')
    db.init_all()
    db.save_settings(AppSettings(bare_cue_probability=1))
    return db


def mixed():
    def ctx(text, answer, usage):
        return dict(sentence=text, target_form=answer, blank_answers=[answer], usage_id=usage,
                    translation_zh='测试译文')

    return dict(lang='en', cefr_level='A2', sense_uid='test:color', headword='color', pos='n./v.',
                gloss_zh='颜色；给……上色', gloss_l2='red, blue or green',
                extra_fields=dict(bridge_lang='zh', spelling_variants={'color': ['colour'], 'colors': ['colours']},
                                  usages=[dict(id='noun', pos='n.', gloss_zh='颜色', gloss_l2='red, blue or green'),
                                          dict(id='verb', pos='v.', gloss_zh='给……上色', gloss_exempt_reason='避免循环解释')]),
                contexts=[ctx('Pick one ___.', 'color', 'noun'), ctx('I ___ the map.', 'colour', 'verb'),
                          ctx('She ___ a picture.', 'colors', 'verb'), ctx('Try two ___.', 'colours', 'noun')],
                holdout=ctx('He ___ the stars.', 'colours', 'verb'))


def install(db, row):
    lang = row['lang']
    meta = dict(title='Test', lang=lang, book_uid='bridge', course_schema=holdouts.COURSE_SCHEMA)
    decoded = exchange.decode_book(exchange.encode_book(meta, [row]))
    book = db.save_book(lang, 'Test')
    result = catalog.commit(db, '', lang, book, decoded=decoded)
    assert result['pending_count'] == 0
    eid, = result['created_ids']
    assert not catalog.commit(db, '', lang, book, decoded=decoded)['updated_count']
    return book, db.get_card_by_entry('custom', eid, 'concept_recall'), db.study_entry('custom', eid)


def test_mixed_progression_and_bare_grading(db, monkeypatch):
    class Clock(datetime):
        day = 0

        @classmethod
        def now(cls, tz=None):
            return (datetime(2026, 1, 1, 6, tzinfo=timezone.utc) + timedelta(days=cls.day)).astimezone(tz)

    monkeypatch.setattr(session, 'datetime', Clock)
    book, card, entry = install(db, mixed())
    sm = SessionManager(db)
    cid = card.card_id
    preview = sm.get_stage0_card_preview(cid)['cue']['encode_preview']
    assert preview['spelling_variants'] == ['colour'] and len(preview['usages']) == 2
    assert 'stars' not in str(preview) and 'colours' not in str(preview)
    noun = next(c for c in entry.contexts if c.target_form == 'color')
    verb = next(c for c in entry.contexts if c.target_form == 'colors')
    assert not usages.zh_only(entry) and usages.zh_only(usages.for_context(entry, verb))
    for day, ctx, expected in [(0, noun, 1), (1, verb, 2), (2, noun, 2), (3, verb, 3)]:
        Clock.day = day
        result = sm.submit_answer(cid, ctx.id, 'cloze', ['colour' if ctx == noun else 'colours'])
        assert result['grade']['verdict'] == 'exact' and result['recall']['independent']
        assert result['recall']['bridge_only'] == (ctx == verb)
        assert result['card_snapshot']['stage'] == expected
    assert sm.override_review_rating(result['log_id'], 2)['card_snapshot']['stage'] == 2
    assert sm.override_review_rating(result['log_id'], 3)['card_snapshot']['stage'] == 3
    for ctx in (noun, verb):
        cue = sm._build_cue_for_card(db.get_card(cid), db.get_settings(), forced_context_id=ctx.id)
        assert cue.mode == 'bare_cue' and not cue.sentence_parts and 'colour' not in str(cue)
        assert cue.gloss_zh == ('给……上色' if ctx == verb else None)
        assert cue.gloss_l2 == (None if ctx == verb else entry.gloss_l2)
    answer = sm.submit_answer(cid, verb.id, 'bare_cue', ['colour'])
    assert answer['grade']['verdict'] == 'exact' and answer['reveal_info']['spelling_variants'] == ['colour']
    assert answer['reveal_info']['gloss_zh'] == '给……上色' and not answer['reveal_info']['gloss_l2']
    practice = Practice(db)
    monkeypatch.setattr(practice._random, 'choice', lambda rows: next(c for c in rows if c['id'] == verb.id))
    batch = practice.start(PracticeRequest(lang='en', book_id=book, scope='all', mode='bare'))
    assert batch['questions'][0]['gloss'] == '给……上色'
    result = practice.action(PracticeAction(round_id=batch['round_id'], index=0, action='answer', answers=['colour']))
    assert result['verdict'] == 'exact'


def test_holdout_reverse_spelling_and_inflection_boundaries(db):
    _, card, entry = install(db, mixed())
    plugin = registry.get('en')
    for ctx in [None, *entry.contexts]:
        target = ctx.target_form if ctx else entry.headword
        for form in ('color', 'colour', 'colors', 'colours'):
            grade = plugin.grade([form], entry, ctx, 'concept_recall', db.get_settings())
            assert (grade.verdict == 'exact') == (target.endswith('s') == form.endswith('s'))
    sm = SessionManager(db)
    sm.set_card_familiarity(card.card_id, custom_days=90)
    card = db.get_card(card.card_id)
    when = datetime.now(timezone.utc) - timedelta(seconds=1)
    card.due_at = card.fsrs_state['due'] = when.isoformat()
    card.fsrs_state['last_review'] = (when - timedelta(days=90)).isoformat()
    db.update_card(card)
    cue = sm.next_item(lang='en')['cue']
    assert cue['is_holdout'] and cue['bridge_only'] and cue['gloss_zh'] == '给……上色'
    result = sm.submit_answer(user_answers=['colors'], **{k: cue[k] for k in
                              ('card_id', 'context_id', 'mode', 'question_id', 'submission_id')})
    assert result['recall']['holdout'] and result['grade']['verdict'] == 'exact'


def test_explicit_exemptions_and_ambiguous_variants():
    row = mixed()
    extra = row['extra_fields']
    verb = extra['usages'][1]
    del verb['gloss_exempt_reason']
    with pytest.raises(ValueError):
        usages.validate(row)
    row['gloss_l2'] = ''
    extra.update(gloss_policy='bridge_only')
    del extra['usages'][0]['gloss_l2']
    for usage in extra['usages']:
        usage['gloss_exempt_reason'] = '避免循环解释'
    usages.validate(row)
    del extra['usages']
    for ctx in [*row['contexts'], row['holdout']]:
        del ctx['usage_id']
    with pytest.raises(ValueError, match='gloss_exempt_reason'):
        usages.validate(row)
    extra['gloss_exempt_reason'] = '避免循环解释'
    usages.validate(row)
    assert usages.zh_only(row)
    extra['spelling_variants'] = {'center': ['centre'], 'okay': ['OK', 'O.K.']}
    assert usages.spelling_variants(row, 'centre') == ()
    assert usages.equivalent_spelling(row, 'centre', 'center')
    assert usages.equivalent_spelling(row, 'OK', 'O.K.')
    assert not usages.equivalent_spelling(row, 'centres', 'center')
    for mapping in ({'color': ['colour'], 'colors': ['COLOUR']}, {'IT': ['it']}, {'color': 'colour'}):
        extra['spelling_variants'] = mapping
        with pytest.raises(ValueError):
            usages.validate(row)


def test_german_english_bridge_roundtrip_and_legacy_hash(db):
    def ctx(sentence, translation):
        return dict(sentence=sentence, translation_en=translation, usage_id='receive',
                    blank_answers=['bekommen'], target_form='bekommen')

    extra = dict(bridge_lang='en', gloss_en='get', gloss_policy='bridge_only', root_sense_uid='de:kommen',
                 root_headword='kommen', false_friends={'become': 'not become'},
                 usages=[dict(id='receive', pos='v.', gloss_en='receive')])
    row = dict(lang='de', headword='bekommen', sense_uid='de:bekommen', cefr_level='A2', extra_fields=extra,
               contexts=[ctx('Wir ___ Post.', 'We get mail.')], holdout=ctx('Sie ___ Tee.', 'They get tea.'))
    book, card, entry = install(db, row)
    ctx, = entry.contexts
    assert ctx.translation_en == 'We get mail.' and not ctx.translation_zh
    saved, = exchange.decode_book(exchange.encode_book(*catalog.export_data(db, book)))[1]
    assert saved['extra_fields'] == extra and saved['holdout'] == row['holdout']
    assert saved['contexts'][0]['translation_en'] == ctx.translation_en
    sm = SessionManager(db)
    card.stage = 3
    card.lifecycle_state = 'active'
    cue = sm._build_cue_for_card(card, db.get_settings(), forced_context_id=ctx.id)
    assert cue.mode == 'bare_cue' and cue.bridge_only and not cue.zh_only
    assert cue.gloss_bridge == 'receive' and not cue.gloss_zh and not cue.gloss_l2
    assert 'become' not in str(cue) and 'tea' not in str(cue)
    legacy = ContextItem(id='old', entry_id='', sentence='I ___ a dog.', target_form='see')
    # Freeze the original ten-field digest, independent of later model additions.
    assert catalog._context_hash(legacy) == 'a7b88e441fe77fef8d9483395849483c98e9641264b078004efa3359aac6a3b4'
    assert catalog._context_hash(legacy.model_copy(update={'subgroup_id':'g'})) != catalog._context_hash(legacy)
    assert 'subgroup_id' not in exchange._example(legacy.model_dump())
    assert 'translation_en' not in exchange._example(legacy.model_dump())
