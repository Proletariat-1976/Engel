"""Placement evidence: no FSRS, formal events or storage writes."""
from __future__ import annotations

from app.core.relation_grading import apply_relations, equivalent_tag
from app.core.usages import bridge_gloss, cue_gloss
from app.plugins.base import compute_blank_word_counts, synonym_retry
from app.plugins.german import noun_prompt
from app.plugins.registry import registry

GROUP = 6
CONFIRM = 18
HIGH = .85
FORM_LIMIT = .15


def prompt(db, entry, ctx, requested):
    actual, lang, gloss = 'bridge', entry.extra_fields.get('bridge_lang', 'zh'), bridge_gloss(entry)
    if requested == 'zh' and entry.gloss_zh.strip():
        actual, lang, gloss = 'zh', 'zh', entry.gloss_zh
    elif (requested == 'target' or not gloss) and entry.gloss_l2.strip():
        actual, lang, gloss = 'target', entry.lang, entry.gloss_l2
    if not gloss:
        return None
    tag = equivalent_tag(db, entry, ctx, bare=False)
    return dict(sentence=ctx.sentence, pos=entry.pos, lang=entry.lang, cue=actual, cue_lang=lang,
                gloss=cue_gloss(entry, gloss) + (f'（{tag}）' if tag else ''),
                blanks=ctx.sentence.count('___'), counts=compute_blank_word_counts(ctx.blank_answers or [ctx.target_form]),
                tense_hint=noun_prompt(entry.lang, ctx.tense_hint), feedback=None, message='')


def evaluate(db, q, entry, ctx, answers, give_up):
    expected = ctx.blank_answers or [ctx.target_form]
    if give_up:
        verdict, diagnostics = 'give_up', ['revealed']
    else:
        if len(answers) != len(expected) or not all(a.strip() for a in answers):
            raise ValueError('请填完所有空，或选择放弃本题')
        settings = db.get_settings()
        grade = registry.get(entry.lang).grade(answers, entry, ctx, 'concept_recall', settings, q['attempt'] + 1)
        grade = apply_relations(db, grade, entry, ctx, answers, settings, bare=False)
        verdict, diagnostics = grade.verdict, grade.diagnostics
        if verdict == 'valid_synonym':
            key = ' '.join((grade.matched_synonym or ' '.join(answers)).casefold().split())
            if key in q['tried']:
                q['message'] = '已试过该表达，请换词。'
                return
            synonym_retry(grade, len(q['tried']))
            q['tried'].append(key)
            q['attempt'] += 1
            q['assisted'] = q['assisted'] or len(q['tried']) >= 2
            q['message'] = grade.feedback_detail
            return
        if verdict == 'typo':
            q['attempt'] += 1
            q['typo'] = True
            q['message'] = '可能是手误，请重新输入。'
            return
        if verdict == 'exact':
            if q['assisted']:
                verdict = 'assisted'
            elif q['tried']:
                verdict = 'synonym'
            elif q['typo']:
                verdict = 'typo'
    score = {'exact': 1, 'synonym': 1, 'typo': 1, 'assisted': .5, 'form_slip': .5,
             'miss': 0, 'give_up': 0}[verdict]
    filled = ctx.sentence
    for part in expected:
        filled = filled.replace('___', part, 1)
    q.update(message='', diagnostics=diagnostics, independent=verdict == 'exact',
             feedback=dict(verdict=verdict, expected=' … '.join(expected), answers=answers, score=score,
                           headword=entry.headword, sentence=filled))


def report(run):
    rows = []
    for level in run['levels']:
        s = run['stats'][level]
        n = s['n']
        score, rate = s['points'] / max(1, n), s['forms'] / max(1, n)
        if not n:
            evidence = '未测试'
        elif n < GROUP:
            evidence = '样本不足'
        elif n < 12:
            evidence = '初步判断'
        elif n < CONFIRM:
            evidence = '可建议学习范围'
        else:
            evidence = '可建议过筛'
        if n < GROUP:
            band = evidence
        elif score >= HIGH and rate <= FORM_LIMIT:
            band = '高熟练级' if n >= CONFIRM else '表现较高，待加测确认'
        else:
            band = '过渡主力级' if score >= .4 else '陌生攻坚级'
        rows.append(dict(level=level, score=score, form_rate=rate, band=band, evidence=evidence, **s))
    return rows


def update(run, q):
    result = q['feedback']
    level = q['level']
    s = run['stats'][level]
    s['n'] += 1
    s['points'] += result['score']
    s['forms'] += int(result['verdict'] == 'form_slip')
    s['independent'] += int(q['independent'])
    s[result['verdict']] += 1
    run['count'] += 1
    if run['mode'] != 'placement':
        return
    group = run['group']
    group.append(result['score'])
    if len(group) < GROUP:
        return
    score = sum(group) / GROUP
    group.clear()
    direction = 1 if score >= .8 else -1 if score <= .35 else 0
    levels = run['levels']
    target = levels.index(level) + direction
    if (not run['confirming'] and direction and direction != -run['direction']
            and 0 <= target < len(levels) and run['queue'][levels[target]]):
        run.update(direction=direction, current=levels[target])
    else:
        run['confirming'] = True
        # Spend the first confirmation block on likely skips, then the boundary.
        candidates = [v for v in levels if run['queue'][v]]
        if candidates:
            def priority(v):
                item = run['stats'][v]
                strong = (item['n'] > 0 and item['points'] >= HIGH * item['n']
                          and item['forms'] <= FORM_LIMIT * item['n'])
                return (item['n'] >= CONFIRM, not strong, v != run['current'],
                        abs(levels.index(v) - levels.index(level)), item['n'])
            run['current'] = min(candidates, key=priority)
