"""Read-only selection lookup. Resolve hidden forms on the server, never in the DOM."""
import json
import re

from app.core import catalog, holdouts, offline_translation
from app.core.extensions import Extensions
from app.core.importer import _normalized
from app.core.usages import bridge_gloss
from app.plugins.english_forms import COMMON_EN_IRREGULAR_VERBS
from app.plugins.english_inflection import _double, _IRREGULAR_NOUNS, _s_form
from app.plugins.german import DE_ARTICLES, DE_NOM_ARTICLES, GermanPlugin


TOKEN = r"[a-zäöüßà-öø-ÿ]+(?:['’-][a-zäöüßà-öø-ÿ]+)*"
IRREGULAR = {form: lemma for lemma, parts in COMMON_EN_IRREGULAR_VERBS.items()
             for part in parts for form in part.split('/')}
IRREGULAR.update({form: lemma for lemma, parts in _IRREGULAR_NOUNS.items() for form in parts.split('/')})
IRREGULAR.update({'am':'be', 'is':'be', 'are':'be', 'has':'have', 'being':'be'})


def _english(word):
    if word in IRREGULAR:
        yield IRREGULAR[word]
    if word.endswith("'s"):
        yield word[:-2]
    if word.endswith(('ies', 'ied')):
        yield word[:-3] + 'y'
    for suffix in ('s', 'es', 'ed', 'ing'):
        if not word.endswith(suffix) or len(word) < len(suffix) + 2:
            continue
        stem = word[:-len(suffix)]
        if suffix.endswith('s'):
            if _s_form(stem) == word:
                yield stem
            continue
        if _double(stem[:-1]) == stem:
            yield stem[:-1]
        if stem.endswith('i'):
            yield stem[:-1] + 'y'
        if stem.endswith('y') and suffix == 'ing':
            yield stem[:-1] + 'ie'
        yield stem
        yield stem + 'e'


def _german(word):
    yield word
    for suffix in ('ern', 'er', 'es', 'en', 'em', 'et', 'st', 'te', 'ten', 't', 'e', 'n', 's'):
        if word.endswith(suffix) and len(word) >= len(suffix) + 2:
            stem = word[:-len(suffix)]
            yield stem
            yield stem.translate(str.maketrans('äöü', 'aou'))
            if suffix in ('et', 'st', 'te', 'ten', 't', 'e'):
                yield stem + 'en'
                if stem.startswith('ge'):
                    yield stem[2:] + 'en'


def candidates(lang, text):
    text = _normalized(text).replace('’', "'")
    keys = [text]
    first, _, rest = text.partition(' ')
    if lang == 'en':
        keys.extend(' '.join(filter(None, (lemma, rest))) for lemma in _english(first))
    elif lang == 'de' and (not rest or first in DE_ARTICLES):
        for lemma in _german(rest or first):
            keys.append(lemma)
            keys.extend(f'{art} {lemma}' for art in sorted(DE_NOM_ARTICLES))
    return list(dict.fromkeys(keys))


def _tokens(lang, text):
    words = re.findall(TOKEN, _normalized(text).replace('’', "'"))
    if lang == 'de' and len(words) > 1 and words[0] in DE_ARTICLES:
        words.pop(0)
    words.extend(part for word in tuple(words) if '-' in word or "'" in word for part in re.split("[-']", word))
    return {key for word in words for key in candidates(lang, word) if ' ' not in key}


def hidden_forms(entry, context):
    texts = [entry.headword]
    if context:
        texts.extend([context.target_form, *context.blank_answers])
    if entry.lang == 'de':
        plugin = GermanPlugin()
        if entry.morphology.get('infinitive'):
            texts.extend(plugin._german_verb_family_forms(entry))
        elif entry.morphology.get('lemma'):
            for forms in plugin._german_noun_family_forms(entry):
                texts.extend(forms)
    return set().union(*(_tokens(entry.lang, text) for text in texts if text))


def study_guard(sessions, lang, question_id):
    db = sessions.db
    with db._connect_user() as conn:
        rows = conn.execute('''SELECT t.payload FROM study_turns t JOIN cards c USING(card_id)
            WHERE c.lang=? AND (?='' OR t.question_id=?)''', (lang, question_id, question_id)).fetchall()
    if question_id and not rows:
        raise ValueError('题目已变化')
    hidden = set()
    for row in rows:
        turn = json.loads(row[0])
        if turn.get('flipped'):
            continue
        card = db.get_card(turn['card_id'])
        entry = sessions._study_entry(card)
        cid = turn.get('context_id')
        if (cid or '').startswith(holdouts.PREFIX):
            context = holdouts.lookup(db, card, entry, resume_id=cid)
        else:
            context = next((c for c in entry.contexts if c.id == cid), None)
        if cid and not context:
            raise ValueError('例句已变化')
        hidden.update(hidden_forms(entry, context))
    return hidden


def _local_hit(db, lang, keys):
    with db._connect_user() as conn:
        catalog._attach(db, conn)
        conn.execute('BEGIN')
        def installed(e):
            return conn.execute('''SELECT 1 FROM book_entries m JOIN books b ON b.id=m.book_id
                WHERE m.entry_source=? AND m.entry_id=? AND b.lang=? AND b.uninstalled=0 LIMIT 1''',
                (e['entry_source'], e['id'], lang)).fetchone()

        grouped = catalog._local(db, conn, lang, keys)
        direct = next(((key, entry) for key in keys for entry in grouped[key] if installed(entry)), None)
        if direct and direct[0] == keys[0]:
            return direct[1], None
        conn.create_function('normalize_word', 1, _normalized)
        rows = conn.execute('''SELECT l.normalized,s.sense_uid,n.value FROM lemmas l
            JOIN sense_index s USING(lemma_uid), json_each(s.payload,'$.extra_fields.family_notes') n
            WHERE l.lang=? AND instr(s.payload,'"family_notes"') AND n.type='object' AND normalize_word(coalesce(n.value->>'word',''))
            IN (SELECT value FROM json_each(?))''', (lang, json.dumps(keys))).fetchall()
        parents = catalog._local(db, conn, lang, [r[0] for r in rows]) if rows else {}
        for key in keys:
            if direct and direct[0] == key:
                return direct[1], None
            for lemma, uid, raw in rows:
                note = json.loads(raw)
                if _normalized(note['word']) == key:
                    for entry in parents[lemma]:
                        if entry['sense_uid'] == uid and installed(entry):
                            return entry, note
        if lang == 'de':
            # Strong verbs and exceptional plurals recorded by the installed book.
            for source, table in [('custom','custom_entries'),('seed','lex.entries')]:
                rows = conn.execute(f'''SELECT e.* FROM {table} e WHERE e.lang='de' AND EXISTS (
                    SELECT 1 FROM json_each(e.morphology_json) m WHERE m.type='text'
                    AND m.key IN ('pres_3sg','praeteritum','partizip_ii','plural')
                    AND normalize_word(m.value) IN (SELECT value FROM json_each(?)))''', (json.dumps(keys),))
                for row in rows:
                    entry = catalog.enrich(conn, db._row_to_entry(row, source, [])).model_dump()
                    if installed(entry):
                        return entry, None
    return None, None


def _reading(db, entry, safe):
    # Only display fields. Do not transmit linked IDs, alternative answers, or unseen holdouts.
    examples = []
    for ctx in db.get_entry(entry['entry_source'], entry['id']).contexts:
        if ctx.sentence.strip() == '___':
            continue
        sentence = ctx.sentence
        for answer in ctx.blank_answers or [ctx.target_form]:
            sentence = sentence.replace('___', answer, 1)
        if safe(sentence):
            examples.append(dict(sentence=sentence, translation=safe(ctx.translation_zh or ctx.translation_en)))
    usages = entry['extra_fields'].get('usages', [])
    return dict(examples=examples, gloss_l2=safe(entry['gloss_l2']), etymology=safe(entry['etymology_note']),
                usages=[dict(pos=safe(u.get('pos')), gloss_zh=safe(u.get('gloss_zh') or u.get('gloss_en')),
                             gloss_l2=safe(u.get('gloss_l2'))) for u in usages],
                morphology={k:safe(v) for k,v in entry['morphology'].items() if isinstance(v,str) and safe(k)})


def lookup(db, lang, text, hidden, detail=False):
    miss = {'source': 'none'}
    selected = ' '.join(text.split())  # preserve German noun capitalization for translation
    text = _normalized(text)
    if not re.fullmatch(fr'{TOKEN}(?: {TOKEN}){{0,2}}', text) or _tokens(lang, text) & hidden:
        return miss
    keys = candidates(lang, text)
    entry, note = _local_hit(db, lang, keys)
    local = bool(entry)
    path = db.seed_db_path.with_name('extensions.db')
    if not local and path.is_file():
        hits = Extensions(path, readonly=True).lookup(lang, keys)
        entry = next((hits[k][0] for k in keys if hits.get(k)), None)
    if not entry:
        gloss = offline_translation.translate(lang, selected)
        if not gloss or _tokens(lang, gloss) & hidden:
            return miss
        return dict(source='translation', headword=selected, ipa='', pos='', gloss_zh=gloss,
                    via='en' if lang == 'de' else '')
    if _tokens(lang, entry['headword']) & hidden:
        return miss
    result = {k: entry.get(k) or '' for k in ('headword', 'ipa', 'pos', 'gloss_zh')}
    result['gloss_zh'] = result['gloss_zh'] or bridge_gloss(entry) or entry.get('gloss_l2', '')
    if note:
        result.update(family_word=note['word'], family_meaning=note.get('meaning', ''))

    def safe(value):
        return value if isinstance(value, str) and not (hidden and _tokens(lang, value) & hidden) else ''

    if hidden:
        result = {k:safe(v) for k,v in result.items()}
    if local:
        if not hidden:
            result['sense_uid'] = entry['sense_uid']
        elif detail:
            result['reading'] = _reading(db, entry, safe)
        roots = db.roots.for_entry(entry['sense_uid'], lang)['roots']
        result['roots'] = []
        for root in roots:
            if not safe(root['display_lemma']):
                continue
            tag = dict(display_lemma=root['display_lemma'], core_meaning=safe(root['core_meaning']))
            if not hidden:
                tag['root_id'] = root['root_id']
            elif detail:
                family = db.roots.family(root['root_id'],lang)
                tag['members'] = [dict(headword=m['headword'], gloss_zh=safe(m['gloss_zh']),
                                       breakdown=safe(m.get('breakdown'))) for m in family['members'] if safe(m['headword'])]
            result['roots'].append(tag)
    return dict(source='card' if local else 'dictionary', **result)
