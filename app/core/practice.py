"""Optional local recall. No SessionManager, scheduler or database write path."""
from __future__ import annotations

import json
import re
import secrets
from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from threading import Lock
from typing import Literal

from pydantic import BaseModel, Field

from app.core.models import CardRecord, ContextItem, EntryItem
from app.core.relation_grading import apply_relations
from app.core.usages import bridge_gloss, bridge_only, for_context, cue_gloss
from app.plugins.base import synonym_retry
from app.plugins.german import noun_prompt
from app.plugins.registry import registry


_MISTAKE_SCOPES = ('recent_miss', 'high_lapse', 'error_tag')
_RECENT_MISS_DAYS = 30


class PracticeRequest(BaseModel):
    lang: str
    book_id: str = ''  # empty means the union of the current training selections
    scope: Literal['studied', 'all', 'family', 'recent_miss', 'high_lapse', 'error_tag'] = 'studied'
    root_id: str = Field('', max_length=256)
    error_tag: str = Field('', max_length=64)
    mode: Literal['zh', 'l2', 'bare', 'forms'] = 'l2'
    count: int = Field(10, ge=1, le=50)


class PracticeRef(BaseModel):
    round_id: str
    index: int = Field(ge=0, lt=50)


class PracticeAudioReq(PracticeRef):
    form_index: int | None = Field(default=None, ge=0, strict=True)


class PracticeAction(PracticeRef):
    action: Literal['hint', 'answer', 'reveal', 'preview']
    answers: list[str] = Field(default_factory=list)


@dataclass
class Question:
    entry: EntryItem
    context: ContextItem | None
    mode: str
    attempts: int = 0
    synonym_streak: int = 0
    can_preview: bool = False

    def cue(self, hint_level=0):
        entry = self.entry
        # Synthetic card, never a usable ID for the scheduled review API.
        card = CardRecord(card_id='', entry_id='', entry_source=entry.entry_source,
                          lang=entry.lang, stage=1 if self.mode == 'zh' else 2,
                          card_type='form_drill' if self.mode == 'forms' else 'concept_recall')
        if self.mode == 'forms':
            kind = 'form_drill'
        elif self.mode == 'bare' or self.context is None:
            kind = 'bare_cue'
        else:
            kind = 'cloze'
        # Both language plugins expect a context even in bare-cue mode.
        ctx = self.context or ContextItem(id='', entry_id='', sentence='___', target_form=entry.headword)
        cue = registry.get(entry.lang).build_cue(card, entry, ctx, kind, hint_level)
        if self.mode == 'zh':
            cue.gloss_zh, cue.gloss_l2 = cue_gloss(entry, entry.gloss_zh) if cue.bridge_lang == 'zh' else None, None
            cue.gloss_bridge = cue_gloss(entry, bridge_gloss(entry))
        return cue

    def _display_entry(self):
        # Keep the same verb senses in the question and its feedback (e.g. cost).
        entry = self.entry
        if self.mode != 'forms' or entry.lang != 'en':
            return entry
        readings = entry.extra_fields.get('usages', [])
        verbs = [u for u in readings if u['pos'].lower().rstrip('.') in ('v', 'verb', 'vt', 'vi')]
        if not verbs:
            return entry
        return entry.model_copy(update=dict(
            pos='v.', gloss_zh='；'.join(u['gloss_zh'] for u in verbs),
            gloss_l2=' / '.join(u['gloss_l2'] for u in verbs if u.get('gloss_l2'))
                     or (entry.gloss_l2 if len(readings) == 1 else '')))

    def prompt(self,db=None):
        cue = self.cue()
        prompt = dict(pos=self.entry.pos, gloss=cue.gloss_l2 or cue.gloss_bridge or cue.gloss_zh,
                      parts=cue.sentence_parts, blanks=cue.blank_count, counts=cue.blank_word_counts,
                      form_prompt=cue.form_prompt, labels=[f['label'] for f in cue.form_fields],
                      chars=cue.special_chars)
        if cue.mode == 'cloze' and (label := noun_prompt(self.entry.lang, cue.tense_hint)):
            prompt['tense_hint'] = label
        if self.entry.lang == 'en' and self.mode == 'forms':
            verb = self._display_entry()
            prompt.update(form_prompt=verb.headword, pos=verb.pos, gloss=bridge_gloss(verb),
                          labels=['过去式', '过去分词'])
        elif self.entry.lang == 'en' and self.mode == 'bare':
            # Only lengths, never the spelling or an example. Count hyphenated parts separately.
            parts = re.findall(r'[^\W_]+', self.entry.headword)
            if parts:
                prompt['lengths'] = list(map(len, parts))
        if self.mode!='forms' and db and prompt['gloss']:
            from app.core.relation_grading import equivalent_tag
            tag = equivalent_tag(db,self.entry,self.context,bare=self.mode=='bare' or self.context is None)
            if tag:
                prompt['gloss'] += f'（{tag}）'
        return prompt

    def evaluate(self, req, settings, *, db=None):
        if req.action == 'preview':
            if not self.can_preview or self.attempts:
                raise ValueError('当前题目不可预览。')
            reading = self._reading(db)
            self.can_preview = False
            return reading
        self.can_preview = False
        if req.action == 'hint':
            return {'skeletons': self.cue(2).skeleton_hints}
        e, ctx = self.entry, self.context
        plugin = registry.get(e.lang)
        if req.action == 'answer' and (len(req.answers) != self.cue().blank_count or
                                       not all(a.strip() for a in req.answers)):
            raise ValueError('请填完所有空，或直接揭晓。')
        reveal = req.action == 'reveal'
        self.attempts += 1
        grade = plugin.grade([] if reveal else req.answers, e, None if self.mode == 'bare' else ctx,
                             'form_drill' if self.mode == 'forms' else 'concept_recall',
                             settings, self.attempts)
        if not reveal and self.mode != 'forms':
            grade = apply_relations(db,grade,e,ctx,req.answers,settings,bare=self.mode=='bare' or ctx is None)
        self.synonym_streak = synonym_retry(grade, self.synonym_streak)
        if not reveal and grade.free_retry:
            return dict(retry=True, title=grade.feedback_title, detail=grade.feedback_detail)
        reading = self._reading(db)
        if self.mode == 'forms':
            reading['form_speech'] = plugin.form_drill_speech(e)
        return dict(retry=False, verdict='revealed' if reveal else grade.verdict,
                    title='已揭晓' if reveal else grade.feedback_title,
                    detail='' if reveal else grade.feedback_detail, expected=grade.expected_answers,
                    **reading)

    def _reading(self, db):
        e, ctx = self._display_entry(), self.context
        sentence = ctx.sentence if ctx else ''
        if ctx:
            for answer in ctx.blank_answers or [ctx.target_form]:
                sentence = sentence.replace('___', answer, 1)
        notes = db.display_notes(e,ctx.usage_id if ctx else '') if db else dict(
            relation_groups=[], sense_synonyms=e.sense_synonyms, confusables=e.confusables)
        return dict(headword=e.headword, ipa=e.ipa, pos=e.pos, gloss_zh=e.gloss_zh, gloss_l2=e.gloss_l2,
                    gloss_bridge=bridge_gloss(e), bridge_lang=e.extra_fields.get('bridge_lang', 'zh'),
                    sentence=sentence, translation=(ctx.translation_en if e.extra_fields.get('bridge_lang') == 'en'
                                                   else ctx.translation_zh) if ctx else '',
                    family_notes=e.extra_fields.get('family_notes', []),
                    collocations=e.morphology.get('collocations', []),
                    **notes)


class Practice:
    """Keep only bounded, in-memory rounds; grade the same snapshot the learner saw."""
    def __init__(self, db):
        self.db = db
        self._rounds = OrderedDict()
        self._lock = Lock()
        self._random = secrets.SystemRandom()

    def _mistake_entry_keys(self, lang: str, scope: str, error_tag: str = '') -> set[tuple[str, str]]:
        keys: set[tuple[str, str]] = set()
        with self.db._connect_user() as c:
            if scope == 'recent_miss':
                cutoff = (datetime.now(timezone.utc) - timedelta(days=_RECENT_MISS_DAYS)).isoformat()
                rows = c.execute(
                    """SELECT DISTINCT c.entry_source, c.entry_id
                       FROM review_logs rl JOIN cards c ON c.card_id = rl.card_id
                       WHERE c.lang = ? AND rl.reviewed_at >= ?
                         AND (rl.verdict IN ('miss', 'form_slip') OR rl.rating = 1)""",
                    (lang, cutoff),
                ).fetchall()
                keys.update((r['entry_source'], r['entry_id']) for r in rows)
            elif scope == 'high_lapse':
                for r in c.execute(
                    "SELECT DISTINCT entry_source, entry_id FROM cards WHERE lang = ? AND lapses >= 2",
                    (lang,),
                ):
                    keys.add((r['entry_source'], r['entry_id']))
                for r in c.execute(
                    """SELECT c.entry_source, c.entry_id
                       FROM review_logs rl JOIN cards c ON c.card_id = rl.card_id
                       WHERE c.lang = ? AND (rl.verdict IN ('miss', 'form_slip') OR rl.rating = 1)
                       GROUP BY c.entry_source, c.entry_id
                       HAVING count(*) >= 2""",
                    (lang,),
                ):
                    keys.add((r['entry_source'], r['entry_id']))
            elif scope == 'error_tag' and error_tag:
                for r in c.execute(
                    """SELECT c.entry_source, c.entry_id, rl.error_tags_json
                       FROM review_logs rl JOIN cards c ON c.card_id = rl.card_id
                       WHERE c.lang = ? AND rl.error_tags_json != '[]'""",
                    (lang,),
                ):
                    try:
                        tags = json.loads(r['error_tags_json'] or '[]')
                    except (json.JSONDecodeError, TypeError):
                        continue
                    if isinstance(tags, list) and error_tag in tags:
                        keys.add((r['entry_source'], r['entry_id']))
        return keys

    def mistake_summary(self, lang: str) -> dict:
        with self.db._connect_user() as c:
            live_rows = c.execute(
                """SELECT DISTINCT c.entry_source, c.entry_id
                   FROM cards c
                   JOIN book_entries m USING(entry_source, entry_id)
                   JOIN books b ON b.id = m.book_id
                   WHERE c.lang = ? AND c.card_type = 'concept_recall'
                     AND c.lifecycle_state != 'suspended'
                     AND b.lang = c.lang AND b.study_mode = 'recall' AND b.uninstalled = 0""",
                (lang,),
            ).fetchall()
            live_keys = {(r['entry_source'], r['entry_id']) for r in live_rows}
            tag_hits: dict[str, set[tuple[str, str]]] = {}
            for r in c.execute(
                """SELECT c.entry_source, c.entry_id, rl.error_tags_json
                   FROM review_logs rl JOIN cards c ON c.card_id = rl.card_id
                   WHERE c.lang = ? AND rl.error_tags_json != '[]'""",
                (lang,),
            ):
                key = (r['entry_source'], r['entry_id'])
                if key not in live_keys:
                    continue
                try:
                    tags = json.loads(r['error_tags_json'] or '[]')
                except (json.JSONDecodeError, TypeError):
                    continue
                if not isinstance(tags, list):
                    continue
                for tag in tags:
                    if isinstance(tag, str) and tag.strip():
                        tag_hits.setdefault(tag.strip(), set()).add(key)

        recent_miss_count = len(self._mistake_entry_keys(lang, 'recent_miss') & live_keys)
        high_lapse_count = len(self._mistake_entry_keys(lang, 'high_lapse') & live_keys)
        error_tags = [
            {'tag': tag, 'count': len(keys)}
            for tag, keys in sorted(tag_hits.items(), key=lambda item: (-len(item[1]), item[0]))
        ]
        return {
            'recent_miss_count': recent_miss_count,
            'high_lapse_count': high_lapse_count,
            'error_tags': error_tags,
        }

    def _candidates(self, req):
        books = {b['id']: b for b in self.db.book_catalog(req.lang)['books']
                 if b['study_mode']=='recall' and (b['id'] == req.book_id if req.book_id else b['enabled'])}
        if req.book_id and not books:
            raise ValueError('词书不存在或语种不匹配，请重新选择。')
        mistake_keys = None
        if req.scope in _MISTAKE_SCOPES:
            mistake_keys = self._mistake_entry_keys(req.lang, req.scope, req.error_tag.strip())
            if not mistake_keys:
                return
        offset = 0
        while books:
            rows, total = self.db.library_page(lang=req.lang, book_id=req.book_id,
                study_only=not req.book_id, include_suspended=False, offset=offset, limit=256)
            for row in rows:
                card = next((c for c in row['cards'] if c['card_type']=='concept_recall'), None)
                if not card:
                    continue
                if mistake_keys is not None:
                    if (row['entry']['entry_source'], row['entry']['id']) not in mistake_keys:
                        continue
                elif req.scope == 'studied' and not card['reps']:
                    continue
                allowed = {bid for bid in row['book_ids'] if bid in books and
                           (not books[bid]['level'] or books[bid]['level']==row['book_levels'][bid])}
                if not allowed or not bridge_gloss(row['entry']):
                    continue
                yield row, allowed, ()
            offset += len(rows)
            if not rows or offset >= total:
                break

    def _family_candidates(self, req):
        # Resolve aliases and edge visibility in the very same way as the reader.
        family = self.db.roots.family(req.root_id, req.lang)
        if not family:
            raise ValueError('找不到该语种的词根，请重新选择。')
        usage = {m['sense_uid']: m['usage_ids'] for m in family['members']}
        books = {b['id']: b['study_mode'] for b in self.db.book_catalog(req.lang)['books']}
        for offset in range(0, len(usage), 256):
            rows, _ = self.db.library_page(lang=req.lang, installed_only=True, sense_uids=usage,
                                           offset=offset, limit=256)
            for row in rows:
                live = {c['card_type'] for c in row['cards'] if c['lifecycle_state'] != 'suspended'}
                allowed = {bid for bid in row['book_ids'] if bid in books and
                           ('recognition' if books[bid]=='recognition' else 'concept_recall') in live}
                if allowed and bridge_gloss(row['entry']):
                    yield row, allowed, usage[row['entry']['sense_uid']]

    def _sample_course(self, req):
        """Choose identities before loading full cards. Mixed/custom decks use the general path."""
        from app.core.catalog import enrich
        if req.lang!='en':
            return None
        with self.db._connect_user() as c:
            c.execute('PRAGMA cache_size=-65536')
            if not c.in_transaction:
                c.execute('BEGIN')
            # Test the scope before sampling, and stop at the first live context.
            # A bare prompt also needs an example to disambiguate the reading.
            rows = c.execute('''SELECT k.entry_id,b.id book,e.gloss_zh,e.gloss_l2,e.cefr_level,
                    CASE WHEN :forms THEN e.morphology_json END morph,
                    json_extract(s.payload,'$.extra_fields.gloss_policy') policy,
                    json_array_length(s.payload,'$.extra_fields.usages') readings,
                    json_extract(s.payload,'$.extra_fields.bridge_lang') bridge,
                    CASE WHEN :forms THEN 1 ELSE EXISTS (
                        SELECT 1 FROM custom_contexts x JOIN context_meta n ON n.context_id=x.id
                        LEFT JOIN book_contexts bc ON bc.context_id=x.id
                        WHERE x.entry_source='custom' AND x.entry_id=k.entry_id AND trim(x.sentence)!='___'
                        AND coalesce(bc.book_id,json_extract(n.payload,'$.owner_book'),b.id)=b.id
                        AND NOT coalesce(json_extract(n.payload,'$._retired'),0)
                        AND json_extract(n.payload,'$.usage_id')!=''
                        AND (length(x.sentence)-length(replace(x.sentence,'___','')))=
                            3*max(1,json_array_length(x.blank_answers_json))
                    ) END playable
                FROM books b JOIN book_entries m ON b.id=m.book_id
                JOIN cards k USING(entry_source,entry_id) JOIN sense_index s USING(entry_source,entry_id)
                LEFT JOIN custom_entries e ON k.entry_source='custom' AND e.id=k.entry_id
                 WHERE b.lang=:lang AND b.study_mode='recall' AND k.lang=b.lang AND k.card_type='concept_recall'
                    AND k.lifecycle_state!='suspended' AND (:all_words OR k.reps>0)
                    AND (b.level='' OR b.level=m.level)
                    AND (CASE WHEN :book='' THEN b.enabled=1 ELSE b.id=:book END)''',
                dict(lang=req.lang,book=req.book_id,all_words=req.scope=='all',forms=req.mode=='forms')).fetchall()
            if not rows:
                # Let the general path distinguish an empty book from a missing one.
                return None if req.book_id else ([],0,0)
            if any(not r['readings'] or not (r['gloss_zh'] or '').strip() or r['bridge'] not in (None,'zh') for r in rows):
                return None
            allowed = {}
            for r in rows:
                if r['playable']:
                    allowed.setdefault(r['entry_id'],set()).add(r['book'])
            entries = {r['entry_id']:r for r in rows}
            if req.mode=='forms':
                plugin = registry.get(req.lang)
                verbs = []
                for eid,r in entries.items():
                    if json.loads(r['morph']).get('verb_class')!='irregular':
                        continue
                    row = c.execute('SELECT * FROM custom_entries WHERE id=?',(eid,)).fetchone()
                    entry = enrich(c,self.db._row_to_entry(row,'custom',[]))
                    if plugin.supports_form_drill(entry):
                        verbs.append(entry)
                sample = self._random.sample(verbs,min(req.count,len(verbs)))
                return [Question(e,None,'forms') for e in sample],len(verbs),len(entries)-len(verbs)
            eligible = [eid for eid,r in entries.items() if eid in allowed and
                        (req.mode=='zh' or r['gloss_l2'].strip() or bridge_only(dict(lang=req.lang,
                            cefr_level=r['cefr_level'],gloss_l2=r['gloss_l2'],extra_fields={'gloss_policy':r['policy']})))]
            sample = self._random.sample(eligible,min(req.count,len(eligible)))
            questions = []
            for eid in sample:
                row = c.execute('SELECT * FROM custom_entries WHERE id=?',(eid,)).fetchone()
                if not row:
                    return None
                contexts = [self.db._row_to_context(r,'custom') for r in c.execute(
                    "SELECT * FROM custom_contexts WHERE entry_source='custom' AND entry_id=?",(eid,))]
                self.db._merge_whitelist(contexts,self.db._get_whitelist_map(c,[x.id for x in contexts]))
                entry = enrich(c,self.db._row_to_entry(row,'custom',contexts))
                scopes = dict(c.execute('''SELECT x.id,coalesce(bc.book_id,json_extract(n.payload,'$.owner_book'))
                    FROM custom_contexts x LEFT JOIN context_meta n ON n.context_id=x.id
                    LEFT JOIN book_contexts bc ON bc.context_id=x.id WHERE x.entry_source='custom' AND x.entry_id=?''',(eid,)))
                choices = [x.model_dump() for x in entry.contexts if x.usage_id and x.sentence.strip()!='___' and
                           x.sentence.count('___')==len(x.blank_answers or [x.target_form]) and
                           (not scopes.get(x.id) or scopes[x.id] in allowed[eid])]
                if not choices:
                    return None
                # Both samplers choose from the same serialized example format.
                ctx = ContextItem.model_validate(self._random.choice(choices))
                entry.contexts = [ctx]
                questions.append(Question(for_context(entry,ctx),ctx,req.mode))
            return questions,len(eligible),len(entries)-len(eligible)

    def start(self, req):
        tag = req.error_tag.strip()
        if req.scope == 'error_tag' and not tag:
            raise ValueError('请选择一个错因标签。')
        if req.scope != 'error_tag' and tag:
            raise ValueError('请先选择按错因标签范围。')
        if req.scope == 'family':
            if not req.root_id or req.book_id or req.mode == 'forms':
                raise ValueError('请单独选择一个词族，使用语境、撤例句或桥接回忆。')
            sampled = self._sample_general(req)
        elif req.root_id:
            raise ValueError('请选择词族练习范围。')
        elif req.scope in _MISTAKE_SCOPES:
            sampled = self._sample_general(req)
        else:
            sampled = self._sample_course(req)
        questions,available,skipped = sampled if sampled is not None else self._sample_general(req)
        prompts = [q.prompt(self.db) for q in questions]
        key = secrets.token_hex(16)
        if questions:
            with self._lock:
                self._rounds[key] = questions
                if len(self._rounds) > 8:
                    self._rounds.popitem(last=False)
        return dict(round_id=key, available=available, skipped=skipped, questions=prompts)

    def _sample_general(self, req):
        plugin = registry.get(req.lang)
        questions = []
        available = skipped = 0
        family = req.scope == 'family'
        candidates = self._family_candidates(req) if family else self._candidates(req)
        for row, allowed, usage_ids in candidates:
            data = row['entry']
            if req.mode in ('l2', 'bare') and not data['gloss_l2'].strip() and not bridge_only(data):
                skipped += 1
                continue
            if req.mode == 'forms' and not plugin.supports_form_drill(EntryItem.model_validate(data)):
                skipped += 1
                continue
            grouped = bool(data.get('extra_fields', {}).get('usages')) and req.mode != 'forms'
            contexts = [c for c in data['contexts'] if c['sentence'].strip() != '___'
                        and c['sentence'].count('___') == len(c['blank_answers'] or [c['target_form']])
                        and (c['id'] not in row['scopes'] or row['scopes'][c['id']] in allowed)
                        and (not grouped or c.get('usage_id'))
                        and (not usage_ids or c.get('usage_id') in usage_ids)]
            if (grouped or usage_ids) and not contexts:
                skipped += 1
                continue
            # Reservoir sampling: every eligible sense has the same chance across pages.
            available += 1
            i = available - 1 if available <= req.count else self._random.randrange(available)
            if i >= req.count:
                continue
            # A grouped bare prompt still needs a scoped example to select one reading.
            chosen = self._random.choice(contexts) if contexts and (grouped or usage_ids or req.mode in ('zh', 'l2')) else None
            entry = EntryItem.model_validate({**data, 'contexts': [chosen] if chosen else []})
            ctx = entry.contexts[0] if chosen else None
            entry = for_context(entry, ctx)
            question = Question(entry, ctx, req.mode, can_preview=family)
            if i < len(questions):
                questions[i] = question
            else:
                questions.append(question)
        self._random.shuffle(questions)
        return questions,available,skipped

    def _question(self, req):
        questions = self._rounds.get(req.round_id, [])
        if req.index >= len(questions):
            raise ValueError('练习已失效，请重新开始。')
        return questions[req.index]

    def lookup_guard(self, req, lang):
        from app.core.lookup import hidden_forms
        with self._lock:
            question = self._question(req)
            if question.entry.lang != lang:
                raise ValueError('练习语种已变化')
            return hidden_forms(question.entry, question.context)

    def audio_target(self, req: PracticeAudioReq):
        # Keep the spelling server-side and release the lock before synthesis.
        with self._lock:
            question = self._question(req)
            entry = question.entry
            if req.form_index is not None:
                if question.mode != 'forms':
                    raise ValueError('当前练习不是形态专项')
                return entry.lang, registry.get(entry.lang).form_drill_speech(entry, req.form_index)
            return entry.lang, entry.headword

    def action(self, req):
        with self._lock:
            return self._question(req).evaluate(req, self.db.get_settings(), db=self.db)
