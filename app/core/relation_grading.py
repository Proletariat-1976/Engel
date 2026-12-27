"""One post-exact lexical decision for scheduled study and local practice."""
from __future__ import annotations

from app.core.models import GradeResult
from app.core.relations import _matches, answer_key, context_fingerprint, derive
from app.plugins.base import build_synonym_feedback, strip_edge_punct


def equivalent_tag(db, entry, context, *, bare):
    """Only a short, unambiguous cue may cross the blind-recall boundary."""
    from app.core.relation_store import comparison_text
    from app.plugins.base import scrub_spoiler_text
    if entry.cue_tag or not entry.sense_uid or not getattr(db,'relations',None):
        return ''
    ref = dict(sense_uid=entry.sense_uid,usage_id=(context.usage_id if context else '') or 'default')
    tags = set()
    for group in db.relations.groups_for(ref,entry.lang):
        if group['kind']!='Subgroup' or not any(edge['type']=='equiv' for edge in group['relations']):
            continue
        if not bare and context and context.subgroup_id and group['cluster_id']!=context.subgroup_id:
            continue
        names = {m.get('headword') or m['member_ref'].get('headword','') for m in group['members']}
        targets = {entry.headword,*names}
        if context:
            targets.update([context.target_form,*context.blank_answers])
        for standard,aliases in entry.extra_fields.get('spelling_variants',{}).items():
            targets.update([standard,*aliases])
        targets.discard('')
        for m in group['members']:
            anchor = m['member_ref']
            if any(anchor.get(k)!=v for k,v in ref.items()):
                continue
            tag = m.get('cue_tag','')
            if (tag and len(tag)<=8 and tag.isprintable() and comparison_text(tag,targets)
                    and scrub_spoiler_text(tag,targets)==tag):
                tags.add(tag)
    return tags.pop() if len(tags)==1 else ''


def _personal_allow(db, ctx, candidate, lang, ascii_ok):
    # The plugin sees a merged list. A learner's own slot whitelist is an
    # explicit exception, not another historical book registration.
    with db._connect_user() as conn:
        terms = db._get_whitelist_map(conn,[ctx.id]).get(ctx.id,[])
    return any(_matches(answer_key(candidate),term,lang,ascii_ok) for term in terms)


def _contrast(result):
    return '；'.join(item for item in (
        f'你写的词：{result.candidate_profile}' if result.candidate_profile else '',
        f'目标词：{result.target_profile}' if result.target_profile else '',
    ) if item)


def apply_relations(db, grade, entry, context, answers, settings, *, bare):
    """Keep the selected usage for bare recall, never the hidden sentence or its approvals."""
    store = getattr(db, 'relations', None)
    if not store or not entry.sense_uid or grade.verdict=='exact':
        return grade
    if len(answers)!=len(grade.expected_answers) or not all(a.strip() for a in answers):
        return grade
    candidate = strip_edge_punct(' '.join(answers))
    usage = context.usage_id if context else ''
    if not usage and (readings := entry.extra_fields.get('usages')):
        if len(readings)!=1:
            return grade
        usage = readings[0]['id']
    ctx = None if bare else context
    target = ctx.target_form if ctx else entry.headword
    subgroup = ctx.subgroup_id if ctx else ''
    fp = context_fingerprint(ctx.sentence if ctx else '', target, usage, sense_uid=entry.sense_uid,
                             blank_answers=ctx.blank_answers if ctx else (), subgroup_id=subgroup)
    registered = grade.verdict=='valid_synonym'
    ascii_ok = settings.german_ascii_grading
    personal = bool(ctx and registered and _personal_allow(db,ctx,candidate,entry.lang,ascii_ok))
    result = derive(store,member_ref=dict(sense_uid=entry.sense_uid,usage_id=usage or 'default'),
                    sentence=ctx.sentence if ctx else None, candidate=candidate,target=target,lang=entry.lang,
                    fingerprint=fp,subgroup_id=subgroup,legacy_allowed=registered,personal_allow=personal,
                    legacy_confusable='confusable' in grade.diagnostics,ascii_ok=ascii_ok,
                    target_morph=entry.morphology,pos=entry.pos,answer_slots=answers)
    if result.verdict=='unknown':
        return grade
    # Construct a fresh result: a corrected typo or morphology guess must not
    # leave behind a free retry, a diff or a request to schedule a form drill.
    common = dict(expected_answers=grade.expected_answers,user_answers=grade.user_answers)
    if result.verdict=='miss':
        if result.relation=='confusable' and 'confusable' in grade.diagnostics and not result.cluster_id and not result.note:
            return grade
        detail = ' '.join(filter(None,(result.reason,result.note or _contrast(result))))
        return GradeResult(**common,verdict='miss',suggested_rating=1,
                           diagnostics=['recall_miss',result.relation],feedback_detail=detail,
                           feedback_title='易混词辨析' if result.relation=='confusable' else '关系辨析')
    matched = grade.matched_synonym or candidate
    detail = build_synonym_feedback(candidate,matched,entry,ctx,grade.expected_answers,
                                    override_note=result.note or _contrast(result))
    return GradeResult(**common,verdict='valid_synonym',suggested_rating=3,free_retry=True,
                       diagnostics=['valid_synonym',result.relation],matched_synonym=matched,
                       feedback_title='近义词成立',feedback_detail=detail)
