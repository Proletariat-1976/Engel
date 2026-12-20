"""Local replacement checks and relationship decisions."""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from app.core.relation_store import (
    RelationStore, RelationType, answer_key, comparison_text, context_fingerprint, member_key, validate_network,
)
from app.core.replacement import Derivation
from app.core import replacement_en as en, replacement_de as de
from app.core.replacement_en import check_english_replacement
from app.core.replacement_de import check_german_replacement


def _word(member):
    return member.get('headword') or member['member_ref'].get('headword','')


def _matches(answer, term, lang, ascii_ok):
    if lang == 'de':
        from app.plugins.german import match_german_token
        return match_german_token(answer, answer_key(term), ascii_ok, case_sensitive=False)[0]
    return answer == answer_key(term)


def _pos(member):
    return member.get('pos') or member['member_ref'].get('pos','')


def _de_morph(member):
    return de.morphology(_word(member),member.get('morphology'),_pos(member))


def _surface(answer, member, lang, bare, ascii_ok):
    word = _word(member)
    if lang == 'de':
        word = word.split('+')[0].strip()
    if _matches(answer, word, lang, ascii_ok):
        return True
    if bare:
        return False
    if lang=='de':
        return de.matches_surface(answer,_de_morph(member),ascii_ok)
    pos = _pos(member)
    return any(answer in en.paradigm(word,p,member.get('morphology')) for p in ([pos] if pos else ['v','n']))


@dataclass(frozen=True)
class _Pair:
    group: dict
    target: dict
    candidate: dict
    edge: dict
    target_is_narrow: bool = False

    @property
    def kind(self):
        return self.edge['type']

    def result(self, verdict, reason, note=''):
        hidden = {_word(m).lower() for m in self.group['members']} - {
            _word(self.candidate).lower(),_word(self.target).lower()}
        def profile(m):
            return comparison_text(m.get('profile') or m.get('cue_tag',''),hidden)
        return Derivation(verdict, reason, self.kind, note, self.group['cluster_id'],
                          profile(self.candidate), profile(self.target))


def _pairs(group, target, candidate, fallback):
    """Only homogeneous near/equiv groups imply missing pairwise edges."""
    def labels(member, default=''):
        return {s.lower() for s in (member.get('anchor'), member['member_ref'].get('sense_uid'),
                                    _word(member) or default) if s}
    left, right = labels(target,fallback), labels(candidate)
    found = False
    kinds = set()
    for edge in group['relations']:
        kinds.add(edge['type'])
        src, dst = edge.get('from','').lower(), edge.get('to','').lower()
        forward = src in left and dst in right
        if not src or forward or (dst in left and src in right):
            found = True
            yield _Pair(group,target,candidate,edge,forward)
    if not found and (not kinds or (len(kinds)==1 and kinds <= {'near','equiv'})):
        yield _Pair(group,target,candidate,{'type':next(iter(kinds),'near')})


def _candidates(groups, ref, answer, target, lang, bare, ascii_ok):
    pairs, near_groups = [], set()
    for group in groups:
        if group['kind'] != 'Subgroup':
            continue
        members = group['members']
        current = next((m for m in members if member_key(m['member_ref']) == member_key(ref)), None)
        if not current:
            continue
        for other in members:
            if other is current:
                continue
            edges = list(_pairs(group,current,other,target))
            if any(p.kind=='near' for p in edges):
                near_groups.add(group['cluster_id'])
            if _surface(answer,other,lang,bare,ascii_ok):
                pairs.extend(edges)
    return pairs, near_groups


def _form_check(lang, sentence, candidate, target, pair, ipa='', candidate_morph=None,
                target_morph=None, pos='', ascii_ok=False):
    group = pair.group if pair else {}
    member = pair.candidate if pair else {}
    rules = group.get('condition_rules') or group.get('condition','')
    if lang == 'en':
        if pair:
            pos = _pos(member) or _pos(pair.target) or pos
        return check_english_replacement(sentence,candidate,target,ipa=member.get('ipa') or ipa,
            condition=rules,part_of_speech=pos,
            candidate_lemma=_word(member) if pair else '',target_lemma=_word(pair.target) if pair else '',
            candidate_morph=member.get('morphology') or candidate_morph,historical=not pair,
            target_morph=(pair.target.get('morphology') if pair else None) or target_morph)
    if lang == 'de':
        return check_german_replacement(sentence,candidate,target,condition=rules,
            candidate_morph=_de_morph(member) if pair else candidate_morph,
            target_morph=_de_morph(pair.target) if pair else target_morph,ascii_ok=ascii_ok)
    return Derivation('unknown','没有此语种的替换检查器')


def project(group, current, other, sentence, target):
    """Project a member into a slot for the compiler/import audit, not a grading whitelist."""
    lang = group['lang']
    pair = _Pair(group,current,other,{})
    word = _word(other)
    if lang=='en':
        pos = _pos(other) or _pos(current)
        before,_,after = sentence.lower().partition('___')
        roles = en.required(before,after,target,pos,_word(current),current.get('morphology'))
        forms = [text for text,tags in en.paradigm(word,pos,other.get('morphology')).items() if roles & tags]
    else:
        forms = de.surfaces(sentence,target,_de_morph(current),_de_morph(other))
    result = None
    for form in forms or [word]:
        check = _form_check(lang,sentence,form,target,pair)
        if check.verdict=='valid_synonym':
            return form,check
        if not result or check.verdict=='unknown':
            result = form,check
    return result


def derive(store: RelationStore, *, member_ref: dict[str, Any], sentence: str | None,
           candidate: str, target: str, lang: str, fingerprint: str = '', ipa: str = '',
           candidate_morph: dict[str, Any] | None = None, target_morph: dict[str, Any] | None = None,
           pos: str = '', subgroup_id: str = '', legacy_allowed=False, legacy_confusable=False,
           personal_allow=False, ascii_ok=False) -> Derivation:
    """Decide a non-exact answer. Unknown delegates to the language plugin, never grants a retry."""
    answer = answer_key(candidate)
    if not answer:
        return Derivation('unknown','没有候选表达')
    locks, history = store.decisions_for(fingerprint, lambda term: _matches(answer,term,lang,ascii_ok))
    pin = locks.get('pin_note','')
    if 'deny' in locks:
        return Derivation('miss',locks['deny'] or '本题不接受这个表达','deny',pin)
    if 'allow' in locks or personal_allow:
        return Derivation('valid_synonym','本题允许这个表达','allow',pin or locks.get('allow',''))
    if history == 'confirmed_deny':
        return Derivation('miss','此题已核定不接受这个表达','confirmed_deny',pin)

    bare = not sentence
    approved = history == 'confirmed_allow' or legacy_allowed
    pairs, near_groups = _candidates(store.groups_for(member_ref,lang),member_ref,answer,target,lang,bare,ascii_ok)
    # A sentence selects the applicable near subgroup, not an exemption
    # from an independent confusable or directional restriction.
    conflict = next((p for p in pairs if p.kind=='confusable'),None)
    if conflict:
        return conflict.result('miss','所填词与目标义项容易混淆，不能互换。',pin)
    # The target is fixed. Only an explicit, unrestricted equivalence to the
    # very same candidate usage overrides a broader near group's bare veto.
    def restricted(pair):
        return any(x.get('context_required') or x.get('allow_bare') is False
                   for x in (pair.group, pair.edge))

    bare_equiv = {member_key(p.candidate['member_ref']) for p in pairs
                  if bare and p.kind == 'equiv' and not restricted(p)
                  and any(x.get('allow_bare') is True for x in (p.group, p.edge))}
    for pair in pairs:
        if pair.kind == 'narrower_of':
            if pair.target_is_narrow:
                return pair.result('miss','所填词范围过宽，缺少目标义项的限定。',pin)
            if bare or not approved:
                return pair.result('miss','所填词范围更窄，增加了题目未指定的限定。',pin)
    if bare:
        for pair in pairs:
            if pair.kind == 'near' and member_key(pair.candidate['member_ref']) in bare_equiv:
                continue
            if restricted(pair):
                return pair.result('miss','这两个词只在特定语境下可以互换。',pin)
    if legacy_confusable and not approved:
        return Derivation('miss','此用法标记为易混词。','confusable',pin)
    if subgroup_id and not bare:
        pairs = [p for p in pairs if p.group['cluster_id']==subgroup_id]
        near_groups.intersection_update({subgroup_id})
    if not pairs and not approved:
        return Derivation('unknown','没有适用于本义项和候选词的关系')

    # A spelling shared by different senses is not a shared member. Only
    # near subgroups compete for this reading; unrelated strict pairs do not.
    if not approved and not any(p.kind=='equiv' for p in pairs):
        membership = {}
        for p in pairs:
            membership.setdefault(member_key(p.candidate['member_ref']),set()).add(p.group['cluster_id'])
        pairs = [p for p in pairs if membership[member_key(p.candidate['member_ref'])] >= near_groups]
        if not pairs:
            return Derivation('unknown','未指定子组，候选不在各近义子组的交集内')

    if not bare:
        # An old book may register an alternative without a network. Look up
        # pronunciation only, never infer a semantic relation from spelling.
        if (lang=='en' and approved and not ipa and store.db and
                re.search(r'\ban?\s*$',sentence.partition('___')[0],re.I)):
            ipa = store.installed_ipa(lang,answer)
        for pair in pairs or [None]:
            check = _form_check(lang,sentence,candidate.strip(),target,pair,ipa,candidate_morph,target_morph,pos,ascii_ok)
            if check.verdict == 'miss':
                return Derivation('miss',check.reason,'form_conflict',pin)
            if check.verdict == 'unknown' and (not approved or (pair and pair.group.get('condition_rules'))):
                return Derivation('miss' if approved else 'unknown',check.reason,'condition',pin)
    if pairs:
        chosen = next((p for p in pairs if p.kind=='equiv' and
                       (not bare_equiv or member_key(p.candidate['member_ref']) in bare_equiv)), pairs[0])
        return chosen.result('valid_synonym','同组表达成立',pin)
    return Derivation('valid_synonym','已核准的替代表达','confirmed_allow',pin)
