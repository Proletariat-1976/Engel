"""One teaching group shares scheduling. Each prompt selects one reading."""
from __future__ import annotations

import re


def _fields(obj):
    return obj if isinstance(obj, dict) else vars(obj)


def bridge_gloss(entry) -> str:
    e = _fields(entry)
    extra = e.get('extra_fields') or {}
    if not isinstance(extra, dict):
        return ''
    gloss = extra.get('gloss_en') if extra.get('bridge_lang') == 'en' else e.get('gloss_zh')
    return gloss.strip() if isinstance(gloss, str) else ''


def bridge_only(entry) -> bool:
    e = _fields(entry)
    extra = e.get('extra_fields') or {}
    policy = extra.get('gloss_policy')
    if e.get('gloss_l2', '') != '':
        return False
    if policy == 'a1_zh':
        return (e.get('lang') == 'en' and e.get('cefr_level') == 'A1'
                and extra.get('bridge_lang', 'zh') == 'zh')
    return (policy == 'bridge_only' and e.get('cefr_level') in ('A1', 'A2')
            and extra.get('bridge_lang', 'zh') in ('zh', 'en'))


def zh_only(entry) -> bool:
    return bridge_only(entry) and _fields(entry)['extra_fields'].get('bridge_lang', 'zh') == 'zh'


def _spelling_key(value: str) -> str:
    return ' '.join(value.replace('’', "'").split()).casefold()


def _spelling_groups(entry):
    e = _fields(entry)
    if e.get('lang') != 'en':
        return ()
    extra = e.get('extra_fields') or {}
    mapping = extra.get('spelling_variants', {})
    per_usage = extra.get('usage_spellings', {})
    if isinstance(per_usage, dict) and e.get('sense_key') in per_usage:
        mapping = {**mapping, **per_usage[e['sense_key']]}
    return mapping.items()


def spelling_variants(entry, form: str) -> tuple[str, ...]:
    """List aliases for display only when form is the canonical spelling."""
    key = _spelling_key(form)
    for standard, aliases in _spelling_groups(entry):
        if key == _spelling_key(standard):
            return tuple(aliases)
    return ()


def equivalent_spelling(entry, expected: str, answer: str) -> bool:
    """Accept any two different spellings within one explicitly declared form."""
    pair = {_spelling_key(expected), _spelling_key(answer)}
    return len(pair) == 2 and any(pair <= {_spelling_key(word) for word in (standard, *aliases)}
                                  for standard, aliases in _spelling_groups(entry))


def _validate_variants(mapping) -> None:
    if not isinstance(mapping, dict):
        raise ValueError('Expected a spelling_variants mapping')
    seen = set()
    for form, aliases in mapping.items():
        if not isinstance(aliases, list) or not aliases:
            raise ValueError('Expected a nonempty list of spelling variants')
        for word in [form, *aliases]:
            if (not isinstance(word, str) or not word.strip() or word != word.strip()
                    or len(word.splitlines()) != 1 or _spelling_key(word) in seen):
                raise ValueError('Invalid or ambiguous spelling variant')
            seen.add(_spelling_key(word))


def _nonempty(value) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _chinese(value) -> bool:
    return isinstance(value, str) and bool(re.search('[一-鿿]', value))


RELATIONS = ('sense_synonyms', 'confusables')


def cue_gloss(entry, gloss):
    tag = _fields(entry).get('cue_tag')
    return f'{gloss}（{tag}）' if tag and gloss else gloss


def _validate_relations(entry, usage, grouped):
    for name in RELATIONS:
        if name not in usage:
            continue
        items = usage[name]
        if (not isinstance(items, dict) or not items
                or not all(_nonempty(k) and _nonempty(v) for k, v in items.items())
                or len({_spelling_key(k) for k in items}) != len(items)):
            raise ValueError(f'Invalid usage {name}')
    if 'cue_tag' not in usage and not any(k in usage for k in RELATIONS):
        return
    effective = [usage.get(name, {} if grouped else entry.get(name, {})) for name in RELATIONS]
    if not all(isinstance(items, dict) and all(_nonempty(k) for k in items) for items in effective):
        raise ValueError('Invalid usage relation fallback')
    if set(map(_spelling_key, effective[0])) & set(map(_spelling_key, effective[1])):
        raise ValueError('Conflicting bare usage relations')
    tag = usage.get('cue_tag', '')
    if 'cue_tag' in usage and (not tag or len(tag) > 8 or tag != tag.strip() or not tag.isprintable()):
        raise ValueError('Invalid cue_tag')
    # These fields are shown before reveal. Protect aliases and inflected answers, including H.
    from app.plugins.base import scrub_spoiler_text
    targets = {entry.get('headword', '')}
    for form, aliases in _spelling_groups(entry):
        targets.update([form, *aliases])
    contexts = entry.get('contexts', [])
    if not isinstance(contexts, list):
        raise ValueError('Invalid training examples')
    for ctx in [*contexts, entry.get('holdout')]:
        if isinstance(ctx, dict) and ctx.get('usage_id') == usage['id']:
            answers = ctx.get('blank_answers') or []
            if not isinstance(answers, list) or not all(isinstance(a, str) for a in answers):
                raise ValueError('Invalid blank answers')
            if isinstance(ctx.get('target_form'), str):
                targets.add(ctx['target_form'])
            targets.update(answers)
    targets.discard('')
    for text in [tag, *usage.get('sense_synonyms', {}).values()]:
        if scrub_spoiler_text(text.strip(), targets) != text.strip():
            raise ValueError('Target spoiler in cue_tag or sense_synonyms')


def validate(entry: dict) -> None:
    """Check a complete group before publishing or installing it, including H."""
    extra = entry.get('extra_fields', {})
    if not isinstance(extra, dict):
        raise ValueError('Invalid extra_fields')
    lang = extra.get('bridge_lang', 'zh')
    if lang not in ('zh', 'en') or (lang == 'en' and entry.get('lang') == 'en'):
        raise ValueError('Invalid bridge_lang')
    only = bridge_only(entry)
    if 'gloss_policy' in extra and not only:
        raise ValueError('Invalid gloss_policy: a1_zh requires English A1; bridge_only requires A1/A2 and empty gloss_l2')
    if lang == 'en':
        if not bridge_gloss(entry) or (entry.get('gloss_zh') and not _chinese(entry['gloss_zh'])):
            raise ValueError('English bridge requires gloss_en; gloss_zh is Chinese only')
    elif only and not _chinese(entry.get('gloss_zh')):
        raise ValueError('Chinese bridge requires a Chinese gloss')
    for name in ('root_sense_uid', 'root_headword', 'gloss_en'):
        if name in extra and not _nonempty(extra[name]):
            raise ValueError(f'Invalid {name}')
    friends = extra.get('false_friends', {})
    if not isinstance(friends, dict) or not all(_nonempty(k) and _nonempty(v) for k, v in friends.items()):
        raise ValueError('Invalid false_friends')
    if 'spelling_variants' in extra:
        if entry.get('lang') != 'en':
            raise ValueError('spelling_variants requires English')
        _validate_variants(extra['spelling_variants'])
    usages = extra.get('usages', [])
    if 'usages' in extra and (not isinstance(usages, list) or not usages):
        raise ValueError('Expected nonempty usages')
    a2 = entry.get('lang') == 'en' and entry.get('cefr_level') == 'A2'
    if 'gloss_exempt_reason' in extra and (usages or not a2 or not only or not _nonempty(extra['gloss_exempt_reason'])):
        raise ValueError('Card gloss_exempt_reason requires an ungrouped English A2 bridge_only card')
    if a2 and only and not usages and not _nonempty(extra.get('gloss_exempt_reason')):
        raise ValueError('Missing gloss_exempt_reason')
    ids = set()
    exempt = 0
    for u in usages:
        fields = {'id', 'pos', 'gloss_zh', 'gloss_en', 'gloss_l2', 'gloss_exempt_reason', 'cue_tag'}
        if (not isinstance(u, dict) or set(u) - fields - set(RELATIONS)
                or not all(isinstance(v, str) for k, v in u.items() if k in fields)
                or not re.fullmatch(r'[A-Za-z0-9_-]{1,64}', u.get('id', '')) or u['id'] in ids
                or not u.get('pos', '').strip() or (lang == 'en' and not _nonempty(u.get('gloss_en')))
                or ((lang == 'zh' or u.get('gloss_zh')) and not _chinese(u.get('gloss_zh')))):
            raise ValueError('Invalid or duplicate usage id, POS or gloss')
        if only and u.get('gloss_l2'):
            raise ValueError('Bridge-only usage cannot supply gloss_l2')
        if 'gloss_exempt_reason' in u:
            if not a2 or not _nonempty(u['gloss_exempt_reason']) or u.get('gloss_l2'):
                raise ValueError('Invalid usage gloss_exempt_reason')
            exempt += 1
        elif a2 and only:
            raise ValueError('Missing usage gloss_exempt_reason')
        elif len(usages) > 1 and entry.get('gloss_l2') and not u.get('gloss_l2', '').strip():
            raise ValueError('Supply a separate gloss_l2 for each usage')
        _validate_relations(entry, u, len(usages) > 1)
        ids.add(u['id'])
    if exempt and not only and (exempt == len(usages) or not _nonempty(entry.get('gloss_l2'))):
        raise ValueError('Use bridge_only for a fully exempt card; mixed cards require gloss_l2')
    for name in ("usage_ipa", "usage_spellings"):
        data = extra.get(name, {})
        if not isinstance(data, dict) or not data.keys() <= ids:
            raise ValueError(f"Invalid {name} binding")
        for value in data.values():
            if name == "usage_spellings":
                _validate_variants(value)
            elif not _nonempty(value):
                raise ValueError("Invalid usage pronunciation")
    notes = extra.get("family_notes", [])
    if not isinstance(notes, list) or not all(
            isinstance(note, dict) and all(_nonempty(note.get(k)) for k in
                                           ("word", "pos", "meaning", "example", "translation"))
            and isinstance(note.get("ipa", ""), str) for note in notes):
        raise ValueError("Invalid family notes")
    seen = set()
    holdout = [entry['holdout']] if 'holdout' in entry else []
    for role, examples in [('training', entry.get('contexts', [])), ('holdout', holdout)]:
        if not isinstance(examples, list) or not all(isinstance(c, dict) for c in examples):
            raise ValueError(f'Invalid {role} examples')
        for ctx in examples:
            if lang == 'en' and ctx.get('translation_zh') and not _chinese(ctx['translation_zh']):
                raise ValueError('Use translation_en for English translations')
            key = ctx.get('usage_id', '')
            if not isinstance(key, str) or key not in (ids or {''}):
                raise ValueError(f'Unknown or missing {role} usage_id: {key!r}')
            if role == 'training' and key:
                seen.add(key)
    if ids != seen:
        raise ValueError(f'Every usage needs a training example: {sorted(ids - seen)}')


def for_context(entry, context):
    """Return a temporary, sentence-specific view. Never mutate the stored group."""
    e = _fields(entry)
    extra = e.get('extra_fields') or {}
    variants = extra.get('usages', [])
    if context is None:
        # A single reading is unambiguous even for direct, context-free plugin calls.
        if len(variants) != 1:
            return entry
        key = variants[0]['id']
    else:
        key = _fields(context).get('usage_id', '')
    if not variants and not key:
        return entry
    for u in variants:
        if u['id'] == key:
            view = dict(pos=u['pos'], gloss_zh=u.get('gloss_zh', ''),
                        gloss_l2=u.get('gloss_l2') or (e.get('gloss_l2', '') if len(variants) == 1 else ''))
            if extra.get('bridge_lang') == 'en':
                view['extra_fields'] = {**extra, 'gloss_en': u['gloss_en']}
            if u.get('gloss_exempt_reason'):
                view['extra_fields'] = {**extra, 'gloss_policy': 'bridge_only'}
                view['gloss_l2'] = ''
            elif view['gloss_l2'] and extra.get('gloss_policy') == 'bridge_only':
                # A previously selected mixed-card view can be re-scoped.
                view['extra_fields'] = {k: v for k, v in extra.items() if k != 'gloss_policy'}
            if extra.get('usage_spellings'):
                view['sense_key'] = key
            if extra.get('usage_ipa'):
                fields = dict(view.get('extra_fields', extra))
                # Re-selecting another reading must not inherit the previous pronunciation.
                base = fields.setdefault('_base_ipa', e.get('ipa', ''))
                view['ipa'] = extra['usage_ipa'].get(key, base)
                view['extra_fields'] = fields
            view['cue_tag'] = u.get('cue_tag', '')
            for name in RELATIONS:
                if name in u or len(variants) > 1:
                    view[name] = u.get(name, {})
            if isinstance(entry, dict):
                # The group's original bridge must not override a sentence's scope.
                return {**entry, **view, 'sense_key': key,
                        '_authoring': {**(e.get('_authoring') or {}), 'original_gloss': u.get('gloss_zh', '')}}
            return entry.model_copy(update=view)
    raise ValueError(f'Unknown or missing usage_id: {key!r}')
