"""Exercise grouped English cards through the real SQLite study and practice paths."""
from datetime import datetime, timedelta, timezone

import pytest

from app.core import catalog, exchange, holdouts, progression, session
from app.core.database import DatabaseManager
from app.core.models import AppSettings
from app.core.practice import Practice, PracticeAction, PracticeRequest
from app.core.session import SessionManager
from app.plugins.registry import registry


def install(tmp_path, *, chinese=True, scoped=False):
    def example(sentence, usage, answer='play', **kw):
        return dict(sentence=sentence, usage_id=usage, target_form=answer,
                    blank_answers=[answer], translation_zh='测试译文', **kw)

    db = DatabaseManager(seeds_dir=tmp_path/'empty')
    db.init_all()
    db.save_settings(AppSettings(bare_cue_probability=1))
    book = db.save_book('en', 'Usage')
    extra = dict(usages=[dict(id='sport', pos='v.', gloss_zh='打球'),
                         dict(id='theatre', pos='n.', gloss_zh='戏剧')])
    if chinese:
        extra['gloss_policy'] = 'a1_zh'
    else:
        extra['usages'][0]['gloss_l2'] = 'to take part in a sport'
        extra['usages'][1]['gloss_l2'] = 'a story acted on stage'
    meta = dict(title='Usage', lang='en', book_uid='test:usage', course_schema=holdouts.COURSE_SCHEMA)
    item = dict(lang='en', headword='play', sense_uid='test:play', sense_key='group', pos='v./n.',
                cefr_level='A1', gloss_zh='打球或戏剧', gloss_l2='' if chinese else 'sport or theatre',
                extra_fields=extra, sense_synonyms={'drama': '组级近义词'},
                contexts=[example('She ___ tennis.', 'sport', 'plays'), example('I like the ___.', 'theatre'),
                          example('We ___ football.', 'sport'), example('A short ___ ends.', 'theatre')],
                holdout=example('The new ___ opens tomorrow.', 'theatre', valid_synonyms=['show']))
    if scoped:
        extra['usages'][1].update(cue_tag='舞台', sense_synonyms={'drama': '侧重戏剧体裁；这里指一部舞台作品。'},
                                  confusables={'show': '演出未必有剧本。'})
        item['contexts'][1]['valid_synonyms'] = ['show']
    decoded = exchange.decode_book(exchange.encode_book(meta, [item]))
    eid, = catalog.commit(db, '', 'en', book, decoded=decoded)['created_ids']
    return db, book, db.get_card_by_entry('custom', eid, 'concept_recall')


def due(db, card, days):
    sm = SessionManager(db)
    sm.set_card_familiarity(card.card_id, custom_days=days)
    card = db.get_card(card.card_id)
    when = datetime.now(timezone.utc) - timedelta(seconds=1)
    card.due_at = card.fsrs_state['due'] = when.isoformat()
    card.fsrs_state['last_review'] = (when - timedelta(days=days)).isoformat()
    db.update_card(card)
    return sm


def submit(sm, cue, answer):
    return sm.submit_answer(user_answers=[answer], **{k: cue[k] for k in
                            ('card_id', 'context_id', 'mode', 'question_id', 'submission_id')})


def test_a1_progression_uses_distinct_days_and_contexts_without_chinese_aid(tmp_path, monkeypatch):
    class Clock(datetime):
        day = 0

        @classmethod
        def now(cls, tz=None):
            return (datetime(2026, 1, 1, 6, tzinfo=timezone.utc) + timedelta(days=cls.day)).astimezone(tz)

    monkeypatch.setattr(session, 'datetime', Clock)
    db, _, card = install(tmp_path)
    sm = SessionManager(db)
    cid = card.card_id
    preview = sm.get_stage0_card_preview(cid)['cue']['encode_preview']
    assert preview['gloss_zh'] == '打球或戏剧' and len(preview['usages']) == 2
    assert 'opens tomorrow' not in str(preview)
    entry = db.study_entry('custom', card.entry_id)
    verb = next(c for c in entry.contexts if c.target_form == 'plays')
    noun = next(c for c in entry.contexts if c.usage_id == 'theatre')
    for day, ctx, expected in [(0, verb, 1), (1, noun, 2), (2, verb, 2), (3, verb, 2), (4, noun, 3)]:
        Clock.day = day
        result = sm.submit_answer(cid, ctx.id, 'cloze', [ctx.target_form])
        event = result['recall']
        assert event['independent'] and event['zh_only'] and not event['has_l2'] and not event['aids']
        assert result['card_snapshot']['stage'] == expected
    assert sm.override_review_rating(result['log_id'], 2)['card_snapshot']['stage'] == 2
    assert sm.override_review_rating(result['log_id'], 3)['card_snapshot']['stage'] == 3
    bare = sm._build_cue_for_card(db.get_card(cid), db.get_settings(), forced_context_id=verb.id)
    assert bare.mode == 'bare_cue' and bare.zh_only and not bare.sentence_parts
    assert (bare.pos, bare.gloss_zh, bare.gloss_l2) == ('v.', '打球', None)
    assert '戏剧' not in str(bare) and 'opens tomorrow' not in str(bare)
    with pytest.raises(ValueError, match='没有可切换'):
        sm.request_hint(cid, verb.id, 'bare_cue', 0, chinese=True)
    Clock.day += 1
    answer = sm.submit_answer(cid, verb.id, 'bare_cue', ['play'])
    assert answer['grade']['verdict'] == 'exact' and answer['reveal_info']['gloss_zh'] == '打球'
    assert answer['reveal_info']['usages'] == preview['usages']
    assert 'opens tomorrow' not in str(answer['reveal_info'])
    assert not answer['reveal_info']['sense_synonyms']
    assert not sm.submit_answer(cid, verb.id, 'bare_cue', ['drama'])['grade']['free_retry']


@pytest.mark.parametrize('chinese', [True, False])
def test_mastered_usage_survives_hint_retry_and_resume(tmp_path, chinese):
    db, _, card = install(tmp_path, chinese=chinese)
    sm = due(db, card, 90)
    cue = sm.next_item(lang='en')['cue']
    assert cue['is_holdout'] and cue['pos'] == 'n.' and '打球' not in str(cue)
    assert cue['zh_only'] == chinese
    assert cue['gloss_zh'] == ('戏剧' if chinese else None)
    assert cue['gloss_l2'] == (None if chinese else 'a story acted on stage')
    if not chinese:
        assert sm.request_hint(card.card_id, None, 'cloze', 0, chinese=True,
                               question_id=cue['question_id']) == {'gloss_zh': '戏剧'}
    retry = submit(sm, cue, 'show')
    assert retry['grade']['free_retry'] and retry['reveal_info'] is None
    assert 'n.' in retry['grade']['feedback_detail'] and 'v.' not in retry['grade']['feedback_detail']
    resumed = SessionManager(db).next_item(lang='en')['cue']
    assert resumed['question_id'] == cue['question_id'] and resumed['is_holdout']
    assert resumed.get('assisted_zh') == (None if chinese else '戏剧')
    hint = sm.request_hint(card.card_id, None, 'cloze', 1, question_id=cue['question_id'])['cue']
    assert hint['pos'] == 'n.' and hint['gloss_zh'] == cue['gloss_zh'] and '打球' not in str(hint)
    result = submit(sm, hint, 'play')
    assert result['committed'] and result['recall']['holdout']
    assert result['reveal_info']['gloss_zh'] == '戏剧'
    assert {u['gloss_zh'] for u in result['reveal_info']['usages']} == {'打球', '戏剧'}
    assert not due(db, card, 90).next_item(lang='en')['cue']['is_holdout']


@pytest.mark.parametrize('mode', ['zh', 'l2', 'bare'])
@pytest.mark.parametrize('chinese', [True, False])
def test_practice_prompts_and_grades_the_selected_reading(tmp_path, mode, chinese, monkeypatch):
    db, book, card = install(tmp_path, chinese=chinese)
    practice = Practice(db)
    monkeypatch.setattr(practice._random, 'choice', lambda options: next(
        c for c in options if c['target_form'] == 'plays'))
    batch = practice.start(PracticeRequest(lang='en', book_id=book, scope='all', mode=mode))
    q, = batch['questions']
    assert q['gloss'] == ('打球' if chinese or mode == 'zh' else 'to take part in a sport')
    assert q['pos'] == 'v.' and bool(q['parts']) == (mode != 'bare')
    assert 'opens tomorrow' not in str(batch) and '戏剧' not in str(batch)
    response = practice.action(PracticeAction(round_id=batch['round_id'], index=0, action='answer',
                                              answers=['play' if mode == 'bare' else 'plays']))
    assert response['verdict'] == 'exact' and response['gloss_zh'] == '打球'
    assert not response['sense_synonyms'] and '戏剧' not in str(response)
    assert db.get_card(card.card_id) == card


def test_unmarked_missing_l2_still_blocks_progression(tmp_path):
    db, _, card = install(tmp_path)
    entry = db.study_entry('custom', card.entry_id)
    entry.extra_fields.pop('gloss_policy')
    ctx = entry.contexts[0]
    event = progression.observation(card, entry, ctx, db.get_settings(), mode='cloze', day='2026-01-02',
                                    aids=[], exact=True, retry=False, retest=False)
    assert not event['zh_only'] and not event['has_l2']
    assert progression.advance({'day': '2026-01-01'}, event, 3)['stage'] == 1
    cue = registry.get('en').build_cue(card, entry, ctx, 'cloze', 0)
    assert cue.gloss_zh in ('打球', '戏剧') and not cue.zh_only


@pytest.mark.parametrize('mode', ['bare', 'zh', 'l2'])
def test_usage_specific_relations_and_streak_in_practice(tmp_path, mode, monkeypatch):
    db, book, card = install(tmp_path, chinese=False, scoped=True)
    practice = Practice(db)
    monkeypatch.setattr(practice._random, 'choice', lambda xs: next(c for c in xs if c['usage_id'] == 'theatre'))
    batch = practice.start(PracticeRequest(lang='en', book_id=book, scope='all', mode=mode))
    prompt, = batch['questions']
    assert prompt['gloss'] == ('戏剧' if mode == 'zh' else 'a story acted on stage') + '（舞台）'
    other = 'drama' if mode == 'bare' else 'show'
    action = PracticeAction(round_id=batch['round_id'], index=0, action='answer', answers=[other])
    for n in range(3):
        response = practice.action(action)
        assert response['retry'] and ('4 个字母' in response['detail']) == (n >= 1)
    result = practice.action(action.model_copy(update={'answers': ['play']}))
    assert result['sense_synonyms'] == {'drama': '侧重戏剧体裁；这里指一部舞台作品。'}
    assert result['verdict'] == 'exact' and db.get_card(card.card_id) == card


def test_formal_streak_survives_receipt_and_restart_without_aid(tmp_path):
    db, _, card = install(tmp_path, chinese=False, scoped=True)
    sm = due(db, card, 90)
    cue = sm.next_item(lang='en')['cue']
    assert cue['is_holdout'] and cue['gloss_l2'].endswith('（舞台）')
    first = submit(sm, cue, 'show')
    assert submit(sm, cue, 'show') == first
    assert '词长' not in first['grade']['feedback_detail']
    restored = SessionManager(db)
    same = restored.next_item(lang='en')['cue']
    second = submit(restored, same, 'show')
    assert second['grade']['free_retry'] and '4 个字母' in second['grade']['feedback_detail']
    assert second['grade']['expected_answers'] == [] and not second['queued_retest']
    same['submission_id'] = second['next_submission_id']
    done = submit(restored, same, 'play')
    assert done['committed'] and not done['queued_retest'] and not done['recall']['aids']
    assert 'drama' in done['reveal_info']['sense_synonyms']
    assert 'show' in done['reveal_info']['confusables']
