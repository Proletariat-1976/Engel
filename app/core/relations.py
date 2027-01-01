"""Local replacement checks and relationship decisions."""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from app.core.relation_store import (
    RelationStore, RelationType, answer_key, comparison_text, context_fingerprint, member_key, validate_network,
)
from app.core.replacement import Derivation, rules_for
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
        def profile(m, side):
            return comparison_text(self.edge.get('profile_'+side) or m.get('profile') or m.get('cue_tag',''),hidden)
        target, candidate = ('from', 'to') if self.target_is_narrow else ('to', 'from')
        return Derivation(verdict, reason, self.kind, note, self.group['cluster_id'],
                          profile(self.candidate,candidate), profile(self.target,target))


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
    if not found and not group.get('explicit_only') and (not kinds or (len(kinds)==1 and kinds <= {'near','equiv'})):
        yield _Pair(group,target,candidate,{'type':next(iter(kinds),'near')})


def _ambiguous_german_form(answer, current, other, bare, ascii_ok):
    # Keep the article and the ß/ss distinction. Only the case annotation
    # after '+' is omitted when the learner types a German headword.
    head = answer_key(_word(current).partition('+')[0])
    alternative = answer_key(_word(other).partition('+')[0])
    if not head:
        return False
    if head == alternative:
        return True
    # An explicit alternative (der See / die See) identifies the other word.
    # A shared form alone (See, or hält without the prefix of einhalten)
    # cannot identify it: keep the language plugin's original diagnosis.
    if _matches(answer, alternative, 'de', ascii_ok):
        return False
    return _surface(answer, current, 'de', bare, ascii_ok)


def _candidates(groups, ref, answer, target, lang, bare, ascii_ok):
    pairs = []
    for group in groups:
        if group['kind'] != 'Subgroup':
            continue
        members = group['members']
        current = next((m for m in members if member_key(m['member_ref']) == member_key(ref)), None)
        if not current:
            continue
        for other in members:
            if other is current or not _surface(answer,other,lang,bare,ascii_ok):
                continue
            if lang == 'de' and _ambiguous_german_form(answer, current, other, bare, ascii_ok):
                continue
            pairs.extend(_pairs(group,current,other,target))
    return pairs


def english_slot(member, sentence, target):
    """Bind an editorial decision to one reading and prompt without exporting holdout text."""
    return context_fingerprint(sentence, target, member['member_ref'].get('usage_id', ''),
                               sense_uid=member.get('anchor', ''))


def _applicable(pair, sentence, target):
    rules = pair.edge.get('condition_rules', {})
    if not sentence:
        return pair.target.get('anchor') not in rules.get('skip_bare_for', ())
    return 'skip_slots' not in rules or english_slot(pair.target, sentence, target) not in rules['skip_slots']


def _form_check(lang, sentence, candidate, target, pair, ipa='', candidate_morph=None,
                target_morph=None, pos='', ascii_ok=False, answer_slots=None):
    group = pair.group if pair else {}
    member = pair.candidate if pair else {}
    checked_slot = False
    rules = group.get('condition_rules') or group.get('condition','')
    if pair and pair.edge.get('condition_rules'):
        rules = {**rules_for(rules), **pair.edge['condition_rules']}
    if isinstance(rules,dict):
        if lang == 'en' and pair and 'only_slots' in rules:
            key = english_slot(pair.target, sentence, target)
            if key not in rules['only_slots']:
                return Derivation('miss','本句不满足用法对的语境限制')
            forms = rules.get('slot_forms', {}).get(key)
            if forms and answer_key(candidate) not in forms:
                return Derivation('miss','候选词形与本题语境不符')
            checked_slot = True
        if (('only_sentences' in rules and sentence not in rules['only_sentences']) or
                sentence in rules.get('excluded_sentences', ())):
            return Derivation('miss','本句不满足用法对的语境限制')
    if lang == 'en':
        if pair:
            pos = _pos(member) or _pos(pair.target) or pos
        return check_english_replacement(sentence,candidate,target,ipa=member.get('ipa') or ipa,
            condition=rules,part_of_speech=pos,checked_slot=checked_slot,
            candidate_lemma=_word(member) if pair else '',target_lemma=_word(pair.target) if pair else '',
            candidate_morph=member.get('morphology') or candidate_morph,historical=not pair,
            target_morph=(pair.target.get('morphology') if pair else None) or target_morph)
    if lang == 'de':
        return check_german_replacement(sentence,candidate,target,condition=rules,
            candidate_morph=_de_morph(member) if pair else candidate_morph,
            target_morph=_de_morph(pair.target) if pair else target_morph,ascii_ok=ascii_ok,answer_slots=answer_slots)
    return Derivation('unknown','没有此语种的替换检查器')


def _allows_bound_sentence(pair, sentence):
    return pair.group['lang'] == 'de' and sentence in pair.edge.get('condition_rules', {}).get('bound_sentences', ())


def project(group, current, other, sentence, target, *, relation_pair=None):
    """Project a member into a slot for the compiler/import audit, not a grading whitelist."""
    lang = group['lang']
    word = _word(other)
    pair = relation_pair or next(_pairs(group,current,other,target),None)
    if lang == 'en' and pair and not _applicable(pair,sentence,target):
        return word,Derivation('unknown','此辨析不适用于本题')
    if not pair and group.get('explicit_only'):
        return word,Derivation('unknown','此子组未登记该用法对')
    pair = pair or _Pair(group,current,other,{})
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
           personal_allow=False, ascii_ok=False, answer_slots=None) -> Derivation:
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
    pairs = _candidates(store.groups_for(member_ref,lang),member_ref,answer,target,lang,bare,ascii_ok)
    if lang == 'en':
        # Suppressing an irrelevant competing sense never grants credit on its
        # own: an actual positive edge or an approved alternative is still required.
        pairs = [p for p in pairs if _applicable(p,sentence,target)]
    # A sentence selects the applicable near subgroup, not an exemption
    # from an independent confusable or directional restriction.
    conflict = next((p for p in pairs if p.kind=='confusable'),None)
    if conflict:
        return conflict.result('miss','所填词与目标义项容易混淆，不能互换。',pin)
    # The target is fixed. In bare mode no sentence context is shown, so near
    # and equiv expressions grant a free retry with contrast notes instead of
    # penalizing the learner; confusable and narrower_of remain strict misses.
    for pair in pairs:
        if pair.kind == 'narrower_of':
            if pair.target_is_narrow:
                return pair.result('miss','所填词范围过宽，缺少目标义项的限定。',pin)
            if bare or not approved:
                return pair.result('miss','所填词范围更窄，增加了题目未指定的限定。',pin)
    if legacy_confusable and not approved:
        return Derivation('miss','此用法标记为易混词。','confusable',pin)
    if subgroup_id and not bare:
        pairs = [p for p in pairs if p.group['cluster_id']==subgroup_id or _allows_bound_sentence(p,sentence)]
    if not pairs and not approved:
        return Derivation('unknown','没有适用于本义项和候选词的关系')

    if not bare:
        # An old book may register an alternative without a network. Look up
        # pronunciation only, never infer a semantic relation from spelling.
        if (lang=='en' and approved and not ipa and store.db and
                re.search(r'\ban?\s*$',sentence.partition('___')[0],re.I)):
            ipa = store.installed_ipa(lang,answer)
        if not pairs:
            check = _form_check(lang,sentence,candidate.strip(),target,None,ipa,candidate_morph,target_morph,pos,ascii_ok)
            if check.verdict == 'miss':
                return Derivation('miss',check.reason,'form_conflict',pin)
        else:
            passing, failure = [], None
            for pair in pairs:
                check = _form_check(lang,sentence,candidate.strip(),target,pair,ipa,candidate_morph,target_morph,pos,
                                    ascii_ok,answer_slots)
                if check.verdict == 'valid_synonym':
                    passing.append(pair)
                elif check.verdict == 'miss':
                    if failure is None or failure.relation != 'form_conflict':
                        failure = Derivation('miss',check.reason,'form_conflict',pin)
                elif check.verdict == 'unknown':
                    # A historical paraphrase may have an undecidable frame
                    # (e.g. go on with). An editorial slot match has already
                    # been checked above; it must never override a form miss.
                    edge_rules = pair.edge.get('condition_rules', {})
                    if approved and not pair.group.get('condition_rules') and (
                            not edge_rules or (lang == 'en' and 'only_slots' in edge_rules
                                               and edge_rules.keys() <= {'only_slots', 'slot_forms', 'skip_bare_for'})):
                        passing.append(pair)
                    elif failure is None:
                        failure = Derivation('miss' if approved else 'unknown',check.reason,'condition',pin)
            if not passing:
                return failure
            pairs = passing
    if pairs:
        chosen = next((p for p in pairs if p.kind == 'equiv'), pairs[0])
        return chosen.result('valid_synonym','同组表达成立',pin)
    return Derivation('valid_synonym','已核准的替代表达','confirmed_allow',pin)
