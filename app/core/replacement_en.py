"""Compare two English slot surfaces. A lemma match is not permission to use every form."""
from __future__ import annotations

import re
from collections import defaultdict

from app.core.replacement import Derivation, rules_for
from app.core.relation_store import answer_key
from app.plugins.english_forms import COMMON_EN_IRREGULAR_VERBS
from app.plugins.english_inflection import _double, _IRREGULAR_NOUNS, _s_form

_WORD = re.compile(r"[^\W_]+(?:['’][^\W_]+)?")
_PREPS = set('about above across after against among around at before behind below beneath beside between beyond '
             'by down during for from in into of off on onto out over through to under up upon with without'.split())
_FRAMES = {'wait':{'for'}, 'listen':{'to'}, 'depend':{'on','upon'}, 'rely':{'on','upon'}, 'belong':{'to'},
           'apologize':{'to','for'}, 'reply':{'to','with'}, 'arrive':{'at','in'}, 'respond':{'to','with'},
           'look':{'at','for','after','into','through'}, 'ask':{'for','about','to'},
           'search':{'for','through'}, 'agree':{'with','to','on'}, 'hope':{'for','to'}}
_BLOCKED = {'await':{'for'}, 'expect':{'for'}, 'answer':{'to'}, 'trust':{'on'}, 'discuss':{'about'},
            'reach':{'at','to'}, 'approach':{'to'}, 'marry':{'with'}}
_OBJECT = set('a an the my your his her our their its this that these those me him them us you it'.split())
_INVARIANT = set('sheep fish deer series species aircraft means salmon offspring headquarters'.split())
_PLURALS = {w for values in _IRREGULAR_NOUNS.values() for w in values.split('/')} | {'men','women','people','feet'}
_AUX = set('can could will would must may might shall should did does do'.split())
_IRREGULAR = defaultdict(set)
for _base, _parts in COMMON_EN_IRREGULAR_VERBS.items():
    _IRREGULAR[_base].add('base')
    for _tag, _value in zip(('past','pp'), _parts):
        for _variant in _value.split('/'):
            _IRREGULAR[_variant].add(_tag)


def kind(pos):
    tag = pos.lower().strip().rstrip('.')
    if tag in ('n','noun','名词'):
        return 'n'
    if tag in ('verb','v','vi','vt','动词','动词短语','phrasal verb'):
        return 'v'
    return ''


def paradigm(lemma, pos, morph=None):
    """Return {complete expression: possible roles}, including coincident parts like cut/cut/cut."""
    morph = morph or {}
    lemma = answer_key(lemma)
    forms = defaultdict(set)
    if not lemma:
        return forms
    def add(tag, value, left='', right=''):
        for part in str(value or '').lower().split('/'):
            if part.strip():
                forms[' '.join((left,part.strip(),right)).strip()].add(tag)

    if kind(pos)=='n':
        left, _, head = lemma.rpartition(' ')
        add('sg',lemma)
        if morph.get('plural'):
            add('pl',morph['plural'])
        else:
            plural = _IRREGULAR_NOUNS.get(head,head if head in _INVARIANT else _s_form(head))
            add('pl',{'quiz':'quizzes','schoolchild':'schoolchildren'}.get(head,plural),left)
    elif kind(pos)=='v':
        head, _, rest = lemma.partition(' ')
        add('base',lemma)
        if head=='be':
            add('pres','am/are',right=rest)
        third = {'be':'is','have':'has','quiz':'quizzes'}.get(head,_s_form(head))
        add('3sg',morph.get('pres_3sg') or third,right=rest)
        stem = _double(head)
        if head.endswith('ie'):
            stem = head[:-2]+'y'
        elif head.endswith('e') and not head.endswith(('ee','ye','oe')) and head!='be':
            stem = head[:-1]
        add('ing',stem+'ing',right=rest)
        if re.search('[^aeiou]y$',head):
            regular = head[:-1]+'ied'
        else:
            regular = head+'d' if head.endswith('e') else _double(head)+'ed'
        past, pp = COMMON_EN_IRREGULAR_VERBS.get(head,(regular,regular))
        if morph.get('verb_class')=='regular':
            past = pp = regular
        if head=='cancel':
            add('ing','canceling',right=rest)
            past = pp = 'canceled/cancelled'
        for tag,key,default in [('past','past',past),('pp','past_participle',pp)]:
            special = morph.get(key)
            add(tag,special or default,right='' if special and ' ' in str(special) else rest)
    else:
        add('base',lemma)
    return forms


def roles(text, pos, lemma='', morph=None):
    value = answer_key(text)
    if lemma:
        return paradigm(lemma,pos,morph).get(value,set())
    if not value:
        return set()
    # Bare form API / legacy book: use high-confidence features of the surface.
    if kind(pos)=='n':
        noun = value.split()[-1]
        if noun in _INVARIANT:
            return {'sg','pl'}
        plural = noun in _PLURALS or (noun.endswith('s') and not noun.endswith(('ss','us','is'))
                                     and noun not in {'news','tennis','gas','bus','bias'})
        return {'pl' if plural else 'sg'}
    verb = value.split()[0]
    if verb in _IRREGULAR:
        return _IRREGULAR[verb]
    if verb.endswith('ing') and verb not in {'bring','ring','sing','swing','sting','spring','cling','fling'}:
        return {'ing'}
    if verb.endswith('ed') and not verb.endswith('eed'):
        return {'past','pp'}
    if verb in {'does','is','has'} or (verb.endswith('s') and not verb.endswith(('ss','us','is')) and verb not in {'bias','gas'}):
        return {'3sg'}
    return {'base'}


def required(before, after, target, pos, lemma='', morph=None):
    tags = roles(target,pos,lemma,morph)
    if kind(pos)=='n':
        if re.search(r'\b(these|those|both|many|several|few|two|three|four|five|six|seven|eight|nine|ten|[2-9]|\d{2,})\s*$',before):
            return {'pl'}
        if re.search(r'\b(a|an|each|every|one|this|that)\s*$',before):
            return {'sg'}
        if len(tags)>1:
            if re.match(r'\s*(are|were|have)\b',after): return {'pl'}
            if re.match(r'\s*(is|was|has)\b',after): return {'sg'}
    if kind(pos)=='v':
        words = _WORD.findall(before)
        while words and (words[-1] in {'not','never','just','ever','already','also'} or words[-1].endswith('ly')):
            words.pop()
        last = words[-1] if words else ''
        if last in _AUX or last=='to' and 'ing' not in tags:
            return {'base'}
        if 'pp' in tags:
            if last in {'has','have','had','was','were','is','are','be','been','being','am'} or last.endswith(("'s","'ve","'d")):
                return {'pp'}
            if 'past' in tags:
                return {'past'} if 'base' not in tags or 'yesterday' in before+after else tags-{'pp'}
    return tags


def _frame_error(candidate, lemma, right, morph, pos):
    tokens = _WORD.findall(answer_key(candidate))
    if not tokens:
        return ''
    tail = right[0] if right else ''
    if tail in _PREPS and (tokens[-1]==tail or (tokens==['used','to'] and tail=='with')):
        return f'空外残留介词 {tail} 与候选结构冲突'
    if kind(pos)!='v' and pos:
        return ''
    if morph.get('required_preposition') and tail != str(morph['required_preposition']).lower():
        return '候选动词缺少固定介词'
    if len(tokens)!=1:
        return ''
    if not lemma:
        lemma = next((v for v in _FRAMES.keys() | _BLOCKED.keys() if tokens[0] in paradigm(v,'v')),tokens[0])
    if tail in _BLOCKED.get(lemma,()) or (lemma in _FRAMES and tail in _PREPS and tail not in _FRAMES[lemma]):
        return f'候选词支配介词与空外 {tail} 冲突'
    if tail in _OBJECT and lemma in {'wait','listen','depend','rely','belong','reply','arrive','respond'}:
        return '候选动词不能直接接此宾语，缺少介词'
    return ''


def check_english_replacement(sentence, candidate, target, *, ipa='', condition='', part_of_speech='',
                              candidate_lemma='', target_lemma='', candidate_morph=None, target_morph=None,
                              historical=False, checked_slot=False):
    before, marker, after = sentence.lower().partition('___')
    if not marker or '___' in after:
        return Derivation('unknown','无法按单个英语题槽核对')
    rules = rules_for(condition)
    left = _WORD.findall(re.split(r'[,;.!?]',before)[-1])
    right = _WORD.findall(re.split(r'[,;.!?]',after)[0])
    if rules.get('required_preposition') and (not right or right[0]!=str(rules['required_preposition']).lower()):
        return Derivation('miss','本句不满足子组指定的介词条件')
    if left and left[-1] in {str(x).lower() for x in (rules.get('forbidden_left') or []) if x}:
        return Derivation('miss','空前结构不满足子组共同适用条件')
    if not answer_key(candidate):
        return Derivation('unknown','缺少候选词')
    pos = part_of_speech
    cm, tm = candidate_morph or {}, target_morph or {}
    candidate_lemma = answer_key(candidate_lemma or str(cm.get('base') or ''))
    target_lemma = answer_key(target_lemma or str(tm.get('base') or ''))
    if not pos and target.lower() in _IRREGULAR and target.lower() not in COMMON_EN_IRREGULAR_VERBS:
        pos = 'v'
    if error := _frame_error(candidate,candidate_lemma,right,cm,pos):
        return Derivation('miss',error)
    if kind(pos):
        expected = required(before,after,target,pos,target_lemma,tm)
        got = roles(candidate,pos,candidate_lemma,cm)
        if not expected or not got:
            return Derivation('unknown','未能确定词形')
        if not expected & got:
            # Old unbound registrations may be paraphrases rather than a
            # second lemma of the same POS. Do not reject on suffix guesses.
            if not historical or candidate_lemma or (kind(pos)=='v' and left and left[-1] in _AUX):
                return Derivation('miss','单复数与题面不符' if kind(pos)=='n' else '时态或屈折形式与题面不符')
    if left and left[-1] in {'a','an'}:
        sounds = ipa.lstrip(' /[.ˈˌ')
        if not sounds or not sounds[0].isalpha():
            return Derivation('unknown','缺少美音 IPA，不能判断 a/an')
        if (sounds[0].lower() in 'aeiouəɚɝɔɑæɛɪɒʌʊɜɐ') != (left[-1]=='an'):
            return Derivation('miss',f'美音 IPA 与空外冠词 {left[-1]} 冲突')
    tokens = _WORD.findall(answer_key(candidate))
    # A reviewed expression can legitimately finish with a particle before
    # another preposition (go on with, set up in). All hard checks still apply.
    if (not checked_slot and len(tokens)>1 and right and tokens[-1] in _PREPS and right[0] in _PREPS
            and not rules.get('required_preposition') and not cm.get('required_preposition')):
        return Derivation('unknown','短语末尾与空外介词相邻，需核对具体语境或使用题槽例外')
    return Derivation('valid_synonym','未发现英语局部形式冲突')
