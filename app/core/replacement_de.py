"""German lexical substitution, not a parser. Intersect possible readings of the
original and replacement phrases, keeping all text outside the blanks fixed.
"""
from __future__ import annotations

import json
import re
import sqlite3
from contextlib import closing
from functools import lru_cache

from app import paths
from app.core.replacement import Derivation, rules_for
from app.plugins.german import match_german_token

_CASES = ('nom','akk','dat','gen')
_DEF = {'der':('der','den','dem','des'), 'das':('das','das','dem','des'),
        'die':('die','die','der','der'), 'pl':('die','die','den','der')}
_END = {'der':('','en','em','es'), 'das':('','','em','es'),
        'die':('e','e','er','er'), 'pl':('e','e','en','er')}
_STRONG = {'der':('er','en','em','en'), 'das':('es','es','em','en'),
           'die':('e','e','er','er'), 'pl':('e','e','en','er')}
_FUSED = {'im':'dem','am':'dem','beim':'dem','vom':'dem','zum':'dem','zur':'der',
          'ins':'das','ans':'das','aufs':'das','fürs':'das'}
_DEFINITE = {a for row in _DEF.values() for a in row}
_DET = re.compile(r'(ein|kein|mein|dein|sein|ihr|unser|eur|euer)(e|en|er|es|em)?$')
_DAT = set('aus bei mit nach seit von zu gegenüber'.split())
_AKK = set('durch für gegen ohne um bis'.split())
_TWO_WAY = set('auf an in über vor unter hinter neben zwischen'.split())
_PREPS = _AKK | _DAT | _TWO_WAY
_OBJECT_VERBS = set('brauchen brauche brauchst braucht brauchte suchen suche sucht kaufen kaufe kauft sehe siehst sieht habe hast hat haben nehme nimmt möchte möchten gibt'.split())
_PRONOUNS = {'mir','dir','ihm','ihnen','mich','dich','ihn','uns','euch','sie','es','ihr'}
_WORD = re.compile(r'[^\W_]+')
_PLURAL_QUANTIFIERS = {'einige', 'mehrere', 'manche'}
_GOV = {'helfen':'dat','unterstützen':'akk','antworten':'dat','folgen':'dat','danken':'dat',
        'fragen':'akk','kennen':'akk','besuchen':'akk'}


@lru_cache(maxsize=4096)
def _lookup(lemma, gender=''):
    for root in (paths.LEXICONS_DIR, paths.ASSETS_DIR/'build/output'):
        path = root/'de-replacements.db'
        if not path.is_file():
            continue
        try:
            with closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True)) as conn:
                if conn.execute('PRAGMA user_version').fetchone()[0]!=1:
                    continue
                row = (conn.execute('SELECT forms FROM nouns WHERE lemma=? AND gender=?',(lemma,gender))
                       if gender else conn.execute('SELECT forms FROM verbs WHERE lemma=?',(lemma,))).fetchone()
                if row:
                    return json.loads(row[0])
        except (sqlite3.Error,ValueError):
            continue
    return {}


def _words(text):
    return _WORD.findall(text.lower())


def _det(word):
    return word in _DEFINITE or bool(_DET.fullmatch(word))


def morphology(headword, morph=None, pos=''):
    m = dict(morph or {})
    head = headword.partition('+')[0].strip()
    parts = head.split()
    if parts[:1] == ['sich'] and m.get('infinitive'):
        m['reflexive'] = True
    if pos in ('adj','adjective','adv','adverb'):
        m['modifier'] = head.lower()
        m['attributive'] = pos in ('adj','adjective')
    if pos == 'determiner' and head.lower() in _PLURAL_QUANTIFIERS:
        m['plural_quantifier'] = head.lower()
    if len(parts)==2 and parts[0].lower() in ('der','das','die'):
        m.setdefault('gender',parts[0].lower())
    if m.get('gender') and parts:
        m.setdefault('lemma',parts[-1])
    elif head and ' ' not in head and (pos.lower().rstrip('.') in ('v','verb','vt','vi') or
                                       m.get('case_gov') or m.get('pres_3sg') or not pos and head.endswith(('en','eln','ern'))):
        m.setdefault('infinitive',head.lower())
    return m


def weak_singular_forms(lemma, plural):
    """Accusative/dative and genitive, without assuming a plural is taught."""
    if lemma.lower() in {'gedanke', 'wille', 'glaube', 'name', 'funke', 'friede'}:
        return lemma + 'n', lemma + 'ns'
    oblique = lemma + 'n' if lemma.lower() == 'herr' else plural or lemma + ('n' if lemma.endswith('e') else 'en')
    return oblique, oblique


def noun_forms(m):
    lemma, gender = str(m.get('lemma') or ''), str(m.get('gender') or '')
    if not lemma or gender not in _DEF:
        return {}
    if forms := _lookup(lemma,gender):
        return forms
    # Portable book fallback when the optional corpus isn't packaged.
    plural = str(m.get('plural') or '').removeprefix('die ')
    weak = m.get('weak') or lemma in ('Mensch','Student','Junge','Kollege','Herr','Kunde','Patient')
    oblique, genitive = weak_singular_forms(lemma, plural) if weak else (lemma, lemma)
    forms = {lemma:['noms']}
    forms.setdefault(oblique,[]).extend(['akks','dats'])
    if weak or gender=='die':
        forms.setdefault(genitive,[]).append('gens')
    else:
        if not lemma.endswith(('ß','s','z','x')):
            forms[lemma+'s'] = ['gens']
        if not lemma.endswith(('el','er','en','e')):
            forms[lemma+'es'] = ['gens']
    if plural and plural.isalpha():
        forms.setdefault(plural,[]).extend(['nomp','akkp','genp'])
        forms.setdefault(plural if plural.endswith(('s','n')) else plural+'n',[]).append('datp')
    return forms


def _left(before):
    words = _words(re.split(r'[,;.!?]',before)[-1])
    for i in range(len(words)-1,max(-1,len(words)-4),-1):
        w = words[i]
        if _det(w) or w in _FUSED:
            modifiers = words[i+1:]
            if any(x in _OBJECT_VERBS | _PREPS or x in {'ist','sind','war','waren'} for x in modifiers):
                break
            return words[:i]+([w] if w in _FUSED else []),_FUSED.get(w,w),modifiers
    if words and words[-1] not in _PREPS | _OBJECT_VERBS and words[-1].endswith(('es','em','er','en','e')):
        # Only treat a determiner-less word as an adjective when its position
        # supports that reading. Do not take an arbitrary verb ending as evidence.
        if len(words)==1 or words[-2] in _PREPS | _OBJECT_VERBS:
            return words[:-1],'',words[-1:]
    return words,'',[]


def _governed(words, after):
    last = words[-1] if words else ''
    if last in _TWO_WAY:
        return {'akk','dat'}
    if last in _DAT or last in ('im','am','beim','vom','zum','zur'):
        return {'dat'}
    if last in _AKK | _OBJECT_VERBS or last in ('ins','ans','aufs','fürs'):
        return {'akk'}
    if last in ('wegen','trotz','während','statt'):
        return {'gen'}
    if not words and re.match(r'\s*(?:ist|sind|war|waren|steht|liegt|hat|haben)\b',after,re.I):
        return {'nom'}
    return set(_CASES)


def _agree(article, adjectives, gender, case):
    i = _CASES.index(case)
    if article in _DEFINITE:
        if _DEF[gender][i]!=article:
            return False
        ending = 'e' if gender!='pl' and (i==0 or i==1 and gender!='der') else 'en'
    elif article:
        match = _DET.fullmatch(article)
        if not match or (gender=='pl' and match[1]=='ein') or (match[2] or '')!=_END[gender][i]:
            return False
        ending = 'en' if gender=='pl' or i>=2 else _STRONG[gender][i]
    else:
        ending = _STRONG[gender][i]
    return all(adj.endswith(ending) for adj in adjectives if adj not in ('sehr','ganz','besonders','wirklich','und','oder'))


def _readings(text,m,article,adjectives,cases,ascii_ok):
    parts = _words(text)
    if not parts:
        return set()
    if len(parts)>1:
        if article or not _det(parts[0]):
            return set()
        article, adjectives = parts[0],parts[1:-1]
    gender = str(m.get('gender') or '')
    forms = noun_forms(m)
    labels = {label for form,ls in forms.items() if match_german_token(parts[-1],form,ascii_ok,False)[0] for label in ls}
    if not forms:
        labels = {c+'s' for c in cases}
    return {label for label in labels if label[:3] in cases and
            (gender not in _DEF or _agree(article,adjectives,'pl' if label[-1]=='p' else gender,label[:3]))}


def _noun_check(before, after, target, candidate, cm, tm, rules, ascii_ok):
    words, article, adjectives = _left(before)
    cases = _governed(words,after)
    if rules.get('required_case'):
        cases &= _cases(rules['required_case'])
    tp, cp = _words(target), _words(candidate)
    if not tp or not cp or (len(tp)>1 and _det(tp[0])) != (len(cp)>1 and _det(cp[0])):
        return Derivation('miss','须保留题槽要求的冠词和名词')
    if len(tp)>1 and _det(tp[0]):
        def family(word):
            match = _DET.fullmatch(word)
            return match[1].replace('euer','eur') if match else 'definite'
        if family(tp[0])!=family(cp[0]):
            return Derivation('miss','替换不能改变原短语的限定或否定含义')
    original = _readings(target,tm,article,adjectives,cases,False)
    possible = _readings(candidate,cm,article,adjectives,cases,ascii_ok)
    if not possible:
        return Derivation('miss','替换后的冠词、形容词词尾或名词性数格不成立')
    if not original or str(cm.get('gender')) not in _DEF:
        return Derivation('unknown','缺少可核对的名词性数格')
    if not possible & original:
        return Derivation('miss','替换后无法保留原句的格位和单复数')
    return Derivation('valid_synonym','名词短语保留原句的格位和单复数')


def verb_forms(m):
    inf = str(m.get('infinitive') or '').lower()
    if not inf:
        return {}
    # A lemma-only index cannot distinguish stressed and unstressed homographs.
    forms = {} if m.get('explicit_paradigm_required') else dict(_lookup(inf))
    forms[inf] = [*forms.get(inf,[]),'inf']
    if len(forms)==1 and inf.endswith('en'):
        prefix = str(m.get('prefix') or '')
        stem = inf.removeprefix(prefix)[:-2]
        tail = ' '+prefix if prefix else ''
        if stem:
            forms[stem+'e'+tail] = ['pres1s']
            forms[stem+'en'+tail] = ['pres1p','pres3p']+([] if prefix else ['inf'])
            if not m.get('pres_3sg') and m.get('verb_class')=='regular':
                forms[stem+('et' if stem.endswith(('d','t')) else 't')+tail] = ['pres3s','pres2p']
    for key,labels in [('pres_3sg',['pres3s']),('praeteritum',['past1s','past3s']),('partizip_ii',['pp'])]:
        if m.get(key):
            forms.setdefault(str(m[key]).lower(),labels)
    return forms


def _prefix(m,forms):
    if m.get('separable') is False:
        return ''
    if m.get('prefix'):
        return str(m['prefix']).lower()
    return next((text.split()[1] for text in forms if len(text.split())==2 and
                 str(m.get('infinitive','')).startswith(text.split()[1])), '')


def _quantifier_forms(m):
    # Parallel plural slots: nominative/accusative, dative, genitive.
    head = m.get('plural_quantifier')
    return (head, head + 'n', head + 'r') if isinstance(head, str) and head in _PLURAL_QUANTIFIERS else ()


def _modifiers(m):
    base = m.get('modifier')
    if not base:
        return {}
    fallback = {'oft': ('öfter','am häufigsten')}.get(base, ('',''))
    stems = [base, m.get('comparative') or fallback[0], m.get('superlative') or fallback[1]]
    forms = {}
    for degree, stem in enumerate(stems):
        if not stem:
            continue
        if m.get('attributive') and base != 'super':
            if degree == 2:
                stem = stem.removeprefix('am ').removesuffix('en')
            for suffix in ('e','en','er','em','es'):
                forms.setdefault(stem+suffix,(degree,suffix))
            if degree == 2:
                forms['am '+stem+'en'] = (degree,'am')
        if degree != 2:
            forms[stem] = (degree,'')
        elif not m.get('attributive'):
            stem = stem.removeprefix('am ')
            forms[stem] = (degree,'')
            forms['am '+stem] = (degree,'am')
    return forms


def _prep(m):
    return next((w for w in _words(str(m.get('case_gov') or '')) if w in _PREPS), '')


def _frame_parts(text, m):
    words = _words(text)
    prep = _prep(m)
    if not prep or len(words) not in (2,3) or words[-1] != prep:
        return None
    return words[0], words[1:-1], prep


def _is_frame(m):
    return bool(m.get('infinitive') and _prep(m))


def matches_surface(answer,m,ascii_ok):
    parts = answer.split()
    if not parts:
        return False
    if forms := _quantifier_forms(m):
        return answer.lower() in forms
    if forms := _modifiers(m):
        return any(match_german_token(answer,form,ascii_ok,False)[0] for form in forms)
    if m.get('gender'):
        if len(parts)>2 or (len(parts)==2 and not _det(parts[0])):
            return False
        return any(match_german_token(parts[-1],form,ascii_ok,False)[0] for form in noun_forms(m))
    forms = verb_forms(m)
    prefix = _prefix(m,forms)
    if frame := _frame_parts(answer,m):
        answer = frame[0]
    elif len(parts) == 2 and parts[0] in {'habe','hast','hat','haben','habt','bin','bist','ist','sind','seid'}:
        return any('pp' in tags and match_german_token(parts[1],form,ascii_ok,False)[0]
                   for form,tags in forms.items())
    return any(match_german_token(answer,form,ascii_ok,False)[0] or
               (prefix and form.endswith(' '+prefix) and match_german_token(answer,form.split()[0],ascii_ok,False)[0])
               for form in forms)


def surfaces(sentence,target,tm,cm):
    parts = _words(target)
    if (source := _quantifier_forms(tm)) and (other := _quantifier_forms(cm)):
        return [other[source.index(target.lower())]] if target.lower() in source else []
    if (source := _modifiers(tm)) and (other := _modifiers(cm)):
        wanted = source.get(' '.join(_words(target)))
        if wanted:
            return [f for f,reading in other.items() if reading == wanted or
                    cm.get('modifier') == 'super' and wanted[0] == 0 and reading == (0,'')]
    if cm.get('gender'):
        if not parts:
            return []
        forms = noun_forms(cm)
        if len(parts)==1 or not _det(parts[0]):
            return sorted(forms,key=lambda f:(len(f),f))
        det = _DET.fullmatch(parts[0])
        result = []
        for form,labels in forms.items():
            for label in labels:
                g = 'pl' if label[-1]=='p' else cm['gender']
                i = _CASES.index(label[:3])
                art = det[1]+_END[g][i] if det else _DEF[g][i]
                result.append(art+' '+form)
        return list(dict.fromkeys(result))
    source,other = verb_forms(tm),verb_forms(cm)
    tp,cp = _prefix(tm,source),_prefix(cm,other)
    text = ' '.join(parts)
    if sentence.count('___') in (2,3) and _is_frame(tm) and _is_frame(cm) and (frame := _frame_parts(text,tm)):
        wanted = set(source.get(frame[0],()))
        return [' '.join((f,*frame[1],_prep(cm))) for f,tags in other.items()
                if ' ' not in f and (wanted - {'pp'}) & set(tags)]
    if sentence.count('___') == 2 and len(parts) == 2 and 'pp' in source.get(parts[1],()):
        aux = str(cm.get('perfekt_aux',''))
        same_aux = aux == tm.get('perfekt_aux')
        return [parts[0]+' '+f for f,tags in other.items() if same_aux and 'pp' in tags]
    if tp and _words(sentence.partition('___')[2])[-1:]==[tp]:
        text += ' '+tp
    before,_,after = sentence.partition('___')
    wanted = set(_usable(source.get(text,[]),before,after,tp))
    return [form.removesuffix(' '+cp) if cp and sentence.count('___')==1 and len(parts)==1 else form
            for form,tags in other.items() if wanted.intersection(_usable(tags,before,after,cp))]


def _usable(labels,before,after,prefix):
    # A joined finite form (anfängt) and a split one (fängt ... an) are
    # not interchangeable. Only infer clause order from local markers.
    subordinate = re.search(r'\b(?:weil|dass|wenn|ob|obwohl|bevor|nachdem|als|sobald)\b[^,;.!?]*$',before,re.I)
    words = _words(before)
    subject = words[-1] if words else ''
    person = {'ich':'1s','du':'2s','er':'3s','es':'3s','wir':'1p','ihr':'2p'}.get(subject)
    if (len(words)==2 and words[0] in ('der','das','ein')) or re.search(
            r'\b(?:weil|dass|wenn|ob|sobald)\s+(?:der|das|ein)\s+\w+\s*(?:heute|bald|jetzt|früh|spät)?\s*$',before,re.I):
        person = '3s'
    for label in labels:
        if person and label not in ('inf','pp') and not label.partition(':')[0].endswith(person):
            continue
        if prefix and label not in ('inf','pp') and bool(subordinate)!=label.endswith(':sub'):
            continue
        if label.endswith(':sub') and _words(after):
            continue
        yield label.partition(':')[0]


def _cases(text):
    text = str(text).lower().replace('acc','akk')
    return {c for i,c in enumerate(('nom','gen','dat','akk'),1) if c in text or f'第{i}格' in text}


def _government(m, surface):
    lemma = str(m.get('infinitive') or m.get('lemma') or surface).lower()
    if not m.get('case_gov') and not m.get('infinitive') and not m.get('lemma'):
        # Unbound historical answers do not carry an infinitive. Only
        # recover government from one unambiguous local paradigm.
        readings = {case for verb,case in _GOV.items() if surface in verb_forms({'infinitive':verb})}
        if len(readings)==1:
            return readings.pop()
    return str(m.get('case_gov') or _GOV.get(lemma,'')).lower()


def _object_cases(words):
    if not words:
        return set()
    obj = words[0]
    if obj in {'mir','dir','ihm','ihnen','ihr'}:
        return {'dat'}
    if obj in {'mich','dich','ihn','sie','es'}:
        return {'akk'}
    if obj in {'uns','euch'}:
        return {'dat','akk'}
    if _det(obj):
        cases = {case for gender in _DEF for case in ('akk','dat','gen') if _agree(obj,[],gender,case)}
        if cases=={'dat','akk'} and len(words)>1:
            # den/meinen can be accusative singular or dative plural. Only
            # narrow with an attested noun form, not just a guessed stem.
            noun = words[1].capitalize()
            readings = set()
            for suffix in ('','n','en','ern','s'):
                if not noun.endswith(suffix):
                    continue
                for gender in ('der','die','das'):
                    labels = _lookup(noun.removesuffix(suffix),gender).get(noun,[])
                    if 'datp' in labels:
                        readings.add('dat')
                    if gender=='der' and 'akks' in labels:
                        readings.add('akk')
            if readings:
                return readings
            if not noun.endswith(('n','s')):
                cases.remove('dat')
        return cases
    return set()


def _verb_check(before,after,candidate,target,cm,tm,rules,ascii_ok,split_slot):
    left, right = _words(before), _words(re.split(r'[,;.!?]',after)[0])
    cf, tf = verb_forms(cm), verb_forms(tm)
    cp, tp = _prefix(cm,cf), _prefix(tm,tf)
    if not tp and target in ('fängt','fing','fange','fangen','fängst') and right[-1:]==['an']:
        tp = 'an'
    if tp and right[-1:]==[tp] and (cp!=tp or candidate.endswith(' '+tp)):
        return Derivation('miss',f'题面残留可分前缀 {tp}')
    if cp and candidate.endswith(' '+cp) and right and not split_slot:
        return Derivation('miss','应将可分前缀放在句末')
    if cp and not (candidate.startswith(cp) or candidate.endswith(' '+cp) or right[-1:]==[cp]):
        return Derivation('miss',f'候选词缺少可分前缀 {cp}')
    if tm.get('reflexive') and not cm.get('reflexive') and right[:1] in (['sich'],['mich'],['dich'],['uns'],['euch']):
        return Derivation('miss','题面残留目标词的反身成分')
    def tags(forms,text,prefix):
        if prefix and right[-1:]==[prefix]:
            text += ' '+prefix
        return {tag for form,labels in forms.items() if match_german_token(text,form,ascii_ok,False)[0]
                for tag in _usable(labels,before,after,prefix)}
    if cf and tf:
        wanted, got = tags(tf,target,tp), tags(cf,candidate,cp)
        if not got and candidate in cf:
            return Derivation('miss','可分动词的前缀位置不符合题面' if cp else '动词人称与题面不符')
        if not wanted or not got:
            return Derivation('unknown','索引或词书没有收录该动词形式')
        if not wanted & got:
            return Derivation('miss','候选动词的人称、时态或形式不匹配')
    gov,original = _government(cm,candidate),_government(tm,target)
    expected = _cases(gov)
    required = _cases(rules.get('required_case',''))
    if required and not expected:
        return Derivation('unknown','缺少候选动词支配格')
    if required and not expected & required:
        return Derivation('miss','支配格与子组条件不符')
    prep = next((w for w in _words(gov) if w in _PREPS), '')
    target_prep = next((w for w in _words(original) if w in _PREPS), '')
    required_prep = str(rules.get('required_preposition') or '').lower()
    if required_prep and right[:1]!=[required_prep]:
        return Derivation('miss','本句不满足子组指定的介词条件')
    if (prep and right[:1]!=[prep]) or (target_prep and right[:1]==[target_prep] and expected and not prep):
        return Derivation('miss','候选动词要求的介词与空外结构不符')
    if prep:
        right = right[1:]
    visible = _object_cases(right)
    if not visible and not right:
        if left and left[-1] in _PRONOUNS:
            visible = _object_cases(left[-1:])
        elif len(left)>=2 and _det(left[-2]):
            visible = _object_cases(left[-2:])
    if not visible:
        visible = _cases(original)
    if expected and visible and not expected & visible:
        return Derivation('miss','候选动词的支配格与空外宾语不符')
    return Derivation('valid_synonym','未发现德语局部形式冲突')


def check_german_replacement(sentence,candidate,target,*,candidate_morph=None,target_morph=None,condition='',ascii_ok=False,
                             answer_slots=None):
    cm, tm = candidate_morph or {}, target_morph or {}
    rules = rules_for(condition)
    before, marker, after = sentence.partition('___')
    if not marker or not candidate.strip():
        return Derivation('unknown','缺少题槽或候选词')
    if bool(tm.get('reflexive')) != bool(cm.get('reflexive')) and tm.get('infinitive') and cm.get('infinitive'):
        return Derivation('miss','替换会改变原题的反身结构')
    target_slots = target.split(' ... ')
    left = _words(before)
    if left and left[-1] in {str(w).lower() for w in (rules.get('forbidden_left') or [])}:
        return Derivation('miss','空前结构不满足子组共同条件')
    if sentence.count('___') > 1 and _is_frame(tm) and (tf := _frame_parts(target,tm)):
        cf = _frame_parts(candidate,cm)
        if (not cf or len(cf[1]) != len(tf[1]) or cf[1] != tf[1] or
                answer_slots is not None and list(map(_words,answer_slots)) != [[w] for w in (cf[0],*cf[1],cf[2])]):
            return Derivation('miss','动词、反身代词或介词与原题空位不符')
        pieces = sentence.split('___')
        if (len(pieces) != len(target_slots)+1 or len(target_slots) != 2+len(tf[1]) or
                not tm.get('infinitive') or not cm.get('infinitive') or
                tm.get('separable') or cm.get('separable')):
            return Derivation('unknown','未支持的分散配价框架')
        if tf[1] and (not tm.get('reflexive') or tf[1][0] not in {'mich','dich','sich','uns','euch','mir','dir'}):
            return Derivation('unknown','未识别三空配价框架的中间成分')
        tcases, ccases = _cases(_government(tm,tf[0])), _cases(_government(cm,cf[0]))
        # Only trust unambiguous case evidence; “den” also admits dative plural.
        cases = _object_cases(_words(pieces[-1]))
        if tcases and ccases and not tcases & ccases and (not cases & tcases or not cases & ccases):
            return Derivation('miss','空外宾语不能同时满足两个配价框架')
        after = ' '+cf[2]+' '+pieces[-1]
        return _verb_check(before,after,cf[0],tf[0],cm,tm,rules,ascii_ok,False)
    if sentence.count('___') == len(target_slots) == 2:
        tf = verb_forms(tm)
        if 'pp' in tf.get(target_slots[1].lower(), ()) and tm.get('perfekt_aux'):
            given = (list(answer_slots) if answer_slots is not None else candidate.split())
            if (len(given) != 2 or given[0].lower() != target_slots[0].lower() or
                    cm.get('perfekt_aux') != tm.get('perfekt_aux')):
                return Derivation('miss','完成时助动词与原题不符')
            if not any('pp' in tags and match_german_token(given[1],form,ascii_ok,False)[0]
                       for form,tags in verb_forms(cm).items()):
                return Derivation('miss','完成时需要使用对应的过去分词')
            return Derivation('valid_synonym','保留原题助动词与过去分词结构')
    if '___' in after:
        middle, _, after = after.partition('___')
        if '___' in after or (middle.strip() and cm.get('gender')):
            return Derivation('unknown','未支持的分散题槽')
        if len(candidate.split())!=2:
            return Derivation('miss','双空题须同时填入两个成分')
        after = middle+' '+after
    candidate, target = ' '.join(_words(candidate)), ' '.join(_words(target))
    if (source := _modifiers(tm)) and (other := _modifiers(cm)):
        wanted = source.get(target)
        readings = {reading for form,reading in other.items() if match_german_token(candidate,form,ascii_ok,False)[0]}
        if wanted and (wanted in readings or cm.get('modifier') == 'super' and wanted[0] == 0 and (0,'') in readings):
            return Derivation('valid_synonym','修饰语保持原有比较级与词尾要求')
        return Derivation('miss' if wanted else 'unknown','修饰语的级别或词尾与题面不符')
    if _quantifier_forms(tm) and _quantifier_forms(cm):
        expected = surfaces(sentence, target, tm, cm)
        if not expected:
            return Derivation('unknown', '未识别的复数限定词形式')
        if candidate not in expected:
            return Derivation('miss', '限定词的格位与题面不符')
        return Derivation('valid_synonym', '复数限定词保留原句格位')
    if cm.get('gender') or tm.get('gender'):
        return _noun_check(before,after,target,candidate,cm,tm,rules,ascii_ok)
    return _verb_check(before,after,candidate,target,cm,tm,rules,ascii_ok,sentence.count('___')==2)
