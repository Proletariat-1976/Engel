"""Bridge catalog identities to the relation database on the same connection.

No FSRS writes. The cache records local compatibility, not final grades: locks,
history, relation direction and the typed surface form belong to the evaluator.
"""
from __future__ import annotations

import json

from app.core import usages
from app.core.relation_store import _digest, _json, answer_key, context_fingerprint, member_key


def local_entry(db, c, uid):
    from app.core.catalog import enrich
    index = c.execute('''SELECT * FROM sense_index s WHERE sense_uid=? AND EXISTS
        (SELECT 1 FROM book_entries m JOIN books b ON b.id=m.book_id WHERE m.entry_source=s.entry_source
         AND m.entry_id=s.entry_id AND b.study_mode='recall')''', (uid,)).fetchone()
    if index is None:
        return None
    src = index['entry_source']
    table = 'lex.entries' if src == 'seed' else 'custom_entries'
    row = c.execute(f'SELECT * FROM {table} WHERE id=?', (index['entry_id'],)).fetchone()
    return enrich(c, db._row_to_entry(row, src, []), index) if row else None


def _contexts(db, c, entry):
    if entry.entry_source == 'seed':
        for row in c.execute('SELECT * FROM lex.contexts WHERE entry_id=?',(entry.id,)):
            yield db._row_to_context(row,'seed')
    rows = c.execute('''SELECT x.*, n.payload FROM custom_contexts x
        LEFT JOIN context_meta n ON n.context_id=x.id LEFT JOIN book_contexts b ON b.context_id=x.id
        LEFT JOIN books k ON k.id=b.book_id
        WHERE x.entry_source=? AND x.entry_id=? AND coalesce(json_extract(n.payload,'$._retired'),0)=0
        AND ((b.book_id IS NOT NULL AND k.study_mode='recall') OR
             (b.book_id IS NULL AND json_extract(n.payload,'$.owner_book') IS NULL))''',
        (entry.entry_source,entry.id))
    for row in rows:
        ctx = db._row_to_context(row,entry.entry_source)
        notes = json.loads(row['payload'] or '{}')
        ctx.usage_id = notes.get('usage_id','')
        ctx.subgroup_id = notes.get('subgroup_id','')
        yield ctx


def recheck(db, c, group, contexts=None):
    from app.core.relations import _allows_bound_sentence, _pairs, project
    contexts = {} if contexts is None else contexts
    checks = []
    for target in group['members']:
        ref = target['member_ref']
        if 'sense_uid' not in ref or target.get('candidate_only'):
            continue
        uid = ref['sense_uid']
        if uid not in contexts:
            contexts[uid] = list(_contexts(db,c,local_entry(db,c,uid)))
        for ctx in contexts[uid]:
            if ctx.sentence == '___' or (ctx.usage_id or 'default') != ref['usage_id']:
                continue
            bound_elsewhere = ctx.subgroup_id and ctx.subgroup_id != group['cluster_id']
            if bound_elsewhere and group['lang'] != 'de':
                continue
            fp = context_fingerprint(ctx.sentence,ctx.target_form,ctx.usage_id,
                                     sense_uid=uid,blank_answers=ctx.blank_answers,subgroup_id=ctx.subgroup_id)
            for other in group['members']:
                if other is target:
                    continue
                relation = next(_pairs(group,target,other,ctx.target_form),None)
                if bound_elsewhere and (not relation or not _allows_bound_sentence(relation,ctx.sentence)):
                    continue
                candidate,check = project(group,target,other,ctx.sentence,ctx.target_form,relation_pair=relation)
                checks.append((group['cluster_id'],ctx.id,member_key(other['member_ref']),fp,candidate,
                               check.verdict,check.reason))
    c.executemany('INSERT INTO net_checks VALUES(?,?,?,?,?,?,?)',checks)


def entry_hash(entry):
    from app.core.catalog import FIELDS
    return _digest(_json({k:entry.get(k) for k in FIELDS}))


def protect(c, entry):
    uid = entry['sense_uid']
    row = c.execute('SELECT payload_hash,user_edited FROM entry_baselines WHERE entry_key=?',(uid,)).fetchone()
    if not row:
        return False
    if row[1]:
        return True
    if row[0] != entry_hash(entry):
        c.execute('UPDATE entry_baselines SET user_edited=1 WHERE entry_key=?',(uid,))
        return True
    return False


def baseline(c, entry):
    c.execute('''INSERT INTO entry_baselines VALUES(?,?,0) ON CONFLICT(entry_key)
                 DO UPDATE SET payload_hash=excluded.payload_hash WHERE user_edited=0''',
              (entry['sense_uid'], entry_hash(entry)))


def invalidate_context(db, c, context_id):
    row = c.execute('''SELECT x.sentence,x.target_form,x.blank_answers_json,n.payload,s.sense_uid FROM custom_contexts x
        JOIN sense_index s USING(entry_source,entry_id)
        LEFT JOIN context_meta n ON n.context_id=x.id WHERE x.id=?''',(context_id,)).fetchone()
    if not row:
        raise ValueError('例句不存在或为不可修改的内置例句')
    notes = json.loads(row['payload'] or '{}')
    usage = notes.get('usage_id','')
    fp = context_fingerprint(row['sentence'],row['target_form'],usage,sense_uid=row['sense_uid'],
                             blank_answers=json.loads(row['blank_answers_json']),subgroup_id=notes.get('subgroup_id',''))
    # Move legacy personal approvals to the review queue before changing text.
    for syn, in c.execute('SELECT synonym FROM synonym_whitelist WHERE context_id=?',(context_id,)):
        if answer_key(syn) and not c.execute('''SELECT 1 FROM relation_locks WHERE context_fingerprint=?
                AND candidate=? AND state IN ('allow','deny')''',(fp,answer_key(syn))).fetchone():
            db.relations.put_lock(fp,syn,'allow',conn=c)
    c.execute('DELETE FROM synonym_whitelist WHERE context_id=?',(context_id,))
    db.relations.mark_context_changed(fp,conn=c)
    db.relations.mark_context_changed(context_fingerprint(row['sentence'],row['target_form'],usage),conn=c)


def _editable(c,eid,source='custom'):
    row = c.execute('''SELECT s.sense_uid, EXISTS(SELECT 1 FROM study_turns t JOIN cards k USING(card_id)
        WHERE k.entry_id=s.entry_id AND k.entry_source=s.entry_source) AS active FROM sense_index s
        WHERE s.entry_source=? AND s.entry_id=?''',(source,eid)).fetchone()
    if not row:
        raise ValueError('词条不存在或为不可修改的内置词条')
    if row['active']:
        raise ValueError('此题尚未提交，请完成当前题后再编辑')
    return row['sense_uid']


def revise_entry(db,eid,patch):
    allowed = {'ipa','gloss_zh','gloss_l2','etymology_note','morphology','cognates','bridge_edits'}
    if not patch or patch.keys()-allowed:
        raise ValueError('不允许修改词条身份或未支持的字段')
    with db.study_transaction() as c, db.relations.preserving_clean(c):
        uid = _editable(c,eid)
        entry = db.get_entry('custom',eid)
        patch = dict(patch)
        if 'bridge_edits' in patch:
            edits = patch.pop('bridge_edits')
            extra = entry.model_dump()['extra_fields']
            readings = extra.get('usages', [])
            by_id = {u['id']: u for u in readings}
            field = 'gloss_en' if extra.get('bridge_lang') == 'en' else 'gloss_zh'
            if not readings:
                by_id[''] = extra
            if (not isinstance(edits, dict) or not edits or edits.keys() - by_id.keys()
                    or any(not isinstance(v, str) or not v.strip() for v in edits.values())):
                raise ValueError('请核对用法并填写对应释义')
            for key, value in edits.items():
                by_id[key][field] = value.strip()
            summary = '；'.join(u[field] for u in by_id.values())
            if field == 'gloss_zh':
                patch[field] = summary
            else:
                extra[field] = summary
            if readings or field == 'gloss_en':
                patch['extra_fields'] = extra
        updated = type(entry).model_validate({**entry.model_dump(),**patch},strict=True)
        if not usages.bridge_gloss(updated):
            raise ValueError('桥接释义不能为空')
        if not updated.gloss_zh.strip() and c.execute('''SELECT 1 FROM book_entries m JOIN books b ON b.id=m.book_id
                WHERE m.entry_source='custom' AND m.entry_id=? AND b.study_mode='recognition' ''', (eid,)).fetchone():
            raise ValueError('认读册中的词条必须保留中文释义')
        usages.validate(updated.model_dump())
        for key,value in patch.items():
            if key == 'extra_fields':
                c.execute("UPDATE sense_index SET payload=json_set(payload,'$.extra_fields',json(?)) WHERE sense_uid=?",
                          (_json(value), uid))
                continue
            if key in ('morphology','cognates'):
                key, value = key+'_json',_json(value)
            c.execute(f'UPDATE custom_entries SET {key}=?,updated_at=CURRENT_TIMESTAMP WHERE id=?',(value,eid))
        db.relations.mark_entry_edited(uid,updated.model_dump(exclude={'contexts'}),conn=c)
        db.relations.refresh(c,[uid])
        return db.get_entry('custom',eid)


def revise_context(db,context_id,patch):
    allowed = {'sentence','target_form','blank_answers','translation_zh','translation_en','collocation_hint','tense_hint','usage_id','subgroup_id'}
    if not patch or patch.keys()-allowed:
        raise ValueError('不允许修改例句身份或未支持的字段')
    with db.study_transaction() as c, db.relations.preserving_clean(c):
        row = c.execute('''SELECT x.*,n.payload FROM custom_contexts x LEFT JOIN context_meta n ON n.context_id=x.id
            WHERE x.id=? AND coalesce(json_extract(n.payload,'$._retired'),0)=0''',
            (context_id,)).fetchone()
        if not row:
            raise ValueError('例句不存在或为不可修改的内置例句')
        src, eid = row['entry_source'], row['entry_id']
        uid = _editable(c,eid,src)
        old = db._row_to_context(row,src)
        notes = json.loads(row['payload'] or '{}')
        scope = c.execute('SELECT book_id FROM book_contexts WHERE context_id=?', (context_id,)).fetchone()
        if not scope and notes.get('owner_book'):
            raise ValueError('历史例句只供查阅，不能编辑')
        book = scope[0] if scope else None
        recognition = bool(book and db.book_mode(c, book) == 'recognition')
        old.usage_id = notes.get('usage_id','')
        old.subgroup_id = notes.get('subgroup_id','')
        old.translation_en = notes.get('translation_en','')
        data = {**old.model_dump(),**patch}
        if 'target_form' in patch and 'blank_answers' not in patch and len(old.blank_answers)==1:
            data['blank_answers'] = [patch['target_form']]
        type(old).model_validate(data,strict=True)
        if recognition:
            for key in ('valid_synonyms','synonym_notes'):
                data.pop(key, None)
            if set(patch) - {'sentence','translation_zh','translation_en','collocation_hint'}:
                raise ValueError('认读例句不能设置挖空、时态或用法绑定')
        ctx = db._normalize_context_item(src,eid,data,recognition=recognition,default_id=context_id)
        db._validate_context_scope(c, ctx, book, recognition, exclude=context_id)
        entry = db.get_entry(src,eid)
        if not recognition:
            contexts = [x.model_dump() for x in entry.contexts if x.blank_answers and x.id != context_id]
            usages.validate({**entry.model_dump(exclude={'contexts'}), 'contexts': [*contexts, ctx.model_dump()]})
        db.relations.attach(c)
        changed = any(getattr(ctx,k) != getattr(old,k) for k in ('sentence','target_form','blank_answers','usage_id','subgroup_id'))
        preserve = (changed or ctx.tense_hint != old.tense_hint) and c.execute(
            'SELECT 1 FROM review_logs WHERE context_id=? LIMIT 1', (context_id,)).fetchone()
        if changed:
            invalidate_context(db,c,context_id)
            ctx.valid_synonyms, ctx.synonym_notes = [], {}
            for k in ('valid_synonyms','synonym_notes'):
                notes.pop(k,None)
        for key in patch:
            notes.pop(key,None)
        notes['_user_edited'] = True
        if ctx.usage_id:
            notes['usage_id'] = ctx.usage_id
        if ctx.subgroup_id:
            notes['subgroup_id'] = ctx.subgroup_id
        if ctx.translation_en:
            notes['translation_en'] = ctx.translation_en
        if preserve:
            c.execute('''INSERT INTO context_meta VALUES(?,?) ON CONFLICT(context_id) DO UPDATE SET
                payload=json_patch(context_meta.payload,excluded.payload)''', (context_id, _json({'_retired': 1})))
            data = ctx.model_dump(exclude={'id','valid_synonyms','synonym_notes'} if recognition else {'id'})
            saved = db.add_extra_context(src,eid,data,book_id=book,connection=c)
            c.execute('INSERT OR REPLACE INTO context_meta VALUES(?,?)',(saved.id,_json(notes)))
            db.relations.refresh(c,[uid])
            return saved
        c.execute('''UPDATE custom_contexts SET sentence=?,target_form=?,blank_answers_json=?,translation_zh=?,
            collocation_hint=?,tense_hint=?,valid_synonyms_json=?,synonym_notes_json=? WHERE id=?''',
            (ctx.sentence,ctx.target_form,_json(ctx.blank_answers),ctx.translation_zh,ctx.collocation_hint,
             ctx.tense_hint,_json(ctx.valid_synonyms),_json(ctx.synonym_notes),context_id))
        c.execute('INSERT OR REPLACE INTO context_meta VALUES(?,?)',(context_id,_json(notes)))
        db.relations.refresh(c,[uid])
        return ctx
