"""Study session state machine for Engel.

Coordinates queue selection, Stage 0 delayed buffer (with instant-bypass fallback),
anti-sentence-laziness rotation & bare-cue mode, L0-L3 hint ladder, in-session L2
delayed retest queue, sibling burying, 5-tier grading, and exact rating overrides.
"""

from __future__ import annotations

import random
import threading
from copy import copy, deepcopy
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

from app.core.database import DatabaseManager, local_day_start_utc_iso, utc_now_iso
from app.core.models import AppSettings, CardRecord, ContextItem, CuePayload, EntryItem, GradeResult
from app.core import holdouts, progression
from app.core.relation_grading import apply_relations
from app.core.training import Training, PendingRetest, atomic, load_turn, record
from app.core.usages import bridge_gloss, bridge_only, for_context, cue_gloss
from app.plugins.base import synonym_retry
from app.core.scheduler import (
    FSRSEngine,
    format_interval_human,
    is_stage0_cooled_down,
    parse_utc,
    should_unlock_form_drill,
    today_local_str,
    tomorrow_utc_iso,
)
from app.plugins.registry import registry

SHORT_STEP_LEARN_AHEAD = timedelta(minutes=10)


@dataclass
class _AudioWindow:
    """Selections assumed finished for lookahead only. Never persisted or sent to the page."""
    settings: AppSettings
    summary: dict[str, Any]
    answered: set[str]
    retests: set[str]
    skipped: set[str] = field(default_factory=set)
    encoded: list[str] = field(default_factory=list)
    shown: list[str] = field(default_factory=list)


class SessionManager(Training):
    """Orchestrates active study sessions across HTTP calls."""

    _rng = random

    def __init__(self, db: DatabaseManager) -> None:
        self.db = db
        self._lock = threading.RLock()
        self._retest_queue: list[PendingRetest] = []
        self._stage0_draining: dict[str, bool] = {}
        self._stage0_order: dict[str, list[str]] = {}
        self._new_introduced_today_date: str = today_local_str()
        self._new_introduced_today_counts: dict[str, int] = {}
        with db._connect_user() as conn:
            self._load_runtime(conn)

    def _fsrs(self, settings: AppSettings) -> FSRSEngine:
        return FSRSEngine(desired_retention=settings.desired_retention)

    def _sync_daily_counter(self, lang: str | None = None) -> int:
        """Keep per-language daily new-word count consistent with persisted DB across restarts."""
        today = today_local_str()
        if self._new_introduced_today_date != today:
            self._new_introduced_today_date = today
            self._new_introduced_today_counts = {}
        if lang is None:
            return 0
        db_cnt = self.db.count_new_encoded_today(local_day_start_utc_iso(), lang)
        self._new_introduced_today_counts[lang] = db_cnt
        return db_cnt

    def _resolve_lang(
        self,
        lang: str | None,
        langs: list[str] | None,
        settings: AppSettings,
    ) -> str:
        """Strictly resolve to ONE active language pack (zero cross-language mixing)."""
        if lang and registry.has(lang):
            return lang
        if langs:
            for code in langs:
                if registry.has(code):
                    return code
        if settings.current_lang and registry.has(settings.current_lang):
            return settings.current_lang
        if settings.active_langs:
            for code in settings.active_langs:
                if registry.has(code):
                    return code
        return registry.default_code()

    def _queued_retest_ids(self, lang: str) -> set[str]:
        ids: set[str] = set()
        for rt in self._retest_queue:
            if (rt.lang == lang and self.db.in_scope(rt.card_id)
                    and (card := self.db.get_card(rt.card_id)) and card.lifecycle_state != 'suspended'):
                ids.add(rt.card_id)
        return ids

    def _prune_retest_queue(self) -> None:
        kept: list[PendingRetest] = []
        for rt in self._retest_queue:
            c = self.db.get_card(rt.card_id)
            if c:
                kept.append(rt)
        self._retest_queue = kept

    def _count_retests_for_lang(self, lang: str) -> int:
        self._prune_retest_queue()
        return sum(1 for rt in self._retest_queue if rt.lang == lang)

    def _tick_retest_gaps(self, answered_card_id: str, lang: str) -> None:
        for item in self._retest_queue:
            if item.lang == lang and item.card_id != answered_card_id and item.remaining_gap > 0:
                item.remaining_gap -= 1

    @atomic
    def purge_card_ids(self, card_ids: list[str]) -> None:
        if not card_ids:
            return
        drop = set(card_ids)
        with self._lock:
            self._retest_queue = [r for r in self._retest_queue if r.card_id not in drop]

    # ------------------------------------------------------------------
    # Queue summary & cover dashboard counts
    # ------------------------------------------------------------------

    def get_queue_summary(
        self,
        langs: list[str] | None = None,
        lang: str | None = None,
        study_filter: str = 'all',
    ) -> dict[str, Any]:
        with self._lock:
            with self.db._connect_user() as conn:
                self._load_runtime(conn)
            settings = self.db.get_settings()
            target_lang = self._resolve_lang(lang, langs, settings)
            return self._study_queue(target_lang, settings, today_local_str(), datetime.now(timezone.utc), study_filter)[0]

    def _study_queue(self, lang, settings, today, now, study_filter):
        if study_filter not in ('all', 'recall', 'recognition'):
            raise ValueError('无效的训练筛选')
        summary, answered, retests = self._daily_queue(lang, settings, today, now)
        recognition = self.db.recognition_counts(lang, local_day_start_utc_iso(), now, settings.daily_recognition_new_limit)
        if recognition['enabled'] or study_filter == 'recognition':
            summary['recognition'] = recognition
        if study_filter != 'recall':
            work = recognition['new_available'] + recognition['due_reviews']
            summary['actionable_now'] = work if study_filter == 'recognition' else summary['actionable_now'] + work
        return summary, answered, retests

    def _recognition_payload(self, card):
        entry = self.db.study_entry(card.entry_source, card.entry_id, 'recognition')
        if not entry or not entry.gloss_zh.strip():
            return None
        return dict(headword=entry.headword, ipa=entry.ipa, pos=entry.pos, gloss_zh=entry.gloss_zh,
                    gloss_l2=entry.gloss_l2, etymology_note=entry.etymology_note,
                    collocations=entry.morphology.get('collocations', []),
                    examples=[dict(sentence=c.sentence, translation_zh=c.translation_zh,
                                   collocation_hint=c.collocation_hint) for c in entry.contexts])

    def _recognition_item(self, lang, now, settings, summary, *, new=False, window=None):
        counts = summary.get('recognition', {})
        if not counts.get('new_available' if new else 'due_reviews'):
            return None
        for card in self.db.recognition_candidates(lang, now, new=new):
            if window and card.card_id in window.skipped:
                continue
            payload = self._recognition_payload(card)
            if payload is None:
                continue
            cue = CuePayload(card_id=card.card_id, card_type='recognition', mode='recognition',
                lifecycle_state=card.lifecycle_state, stage=1, unlocked_tier=0, lang=lang,
                entry_source=card.entry_source, entry_id=card.entry_id, entry_type='word_sense',
                pos=payload['pos'], cefr_level='', blank_count=0, recognition=payload).model_dump()
            if window:  # Scheduling intervals can consume FSRS fuzzing randomness.
                return dict(status='item', cue=cue, recognition_new=new)
            engine = self._fsrs(settings)
            cue['intervals'] = [format_interval_human(engine.review(card.model_copy(deep=True), rating,
                                settings, now=now)[0].due_at, now) for rating in range(1,5)]
            return dict(status='item', cue=cue, queue_summary=summary)
        return None

    def _daily_queue(self, lang, settings, today, now):
        self._prune_retest_queue()
        retests = self._queued_retest_ids(lang)
        total, reviewed, answered = self.db.daily_answers(lang, local_day_start_utc_iso())
        # Count today's short steps even before they are due: the session tail
        # can already serve them. Delayed hint retests are counted separately.
        counts = self.db.queue_counts(lang, today, now, retests, answered,
                                      learn_ahead_cutoff=now + SHORT_STEP_LEARN_AHEAD)
        introduced = self._sync_daily_counter(lang)
        new = min(counts['new_total'], max(0, settings.daily_new_limit - introduced))

        # A skeleton-assisted answer is committed only on the delayed retest.
        reserved = sum(1 for cid in retests - answered if (card := self.db.get_card(cid))
                       and card.lifecycle_state == 'active')
        mode = settings.daily_review_mode
        remaining = None if mode == 'due' else max(0, settings.daily_review_limit - reviewed - reserved)
        due = counts['due_words'] + counts['due_forms']
        deferred = 0 if remaining is None else max(0, due - remaining)
        early = min(counts['future_words'], max(0, remaining - due)) if mode == 'target' else 0
        summary = dict(lang=lang, **counts, pending_cooldown=0, in_session_retests=len(retests),
                       new_available=new, reviews_today=total, introduced_today=introduced,
                       reviewed_today=reviewed, daily_new_limit=settings.daily_new_limit,
                       daily_review_mode=mode, daily_review_limit=settings.daily_review_limit,
                       review_remaining=remaining, reserved_reviews=reserved,
                       deferred_reviews=deferred, early_reviews=early,
                       actionable_now=due - deferred + early + counts['ready_stage0']
                       + counts['pending_corrections'] + len(retests) + new)
        return summary, answered, retests

    # ------------------------------------------------------------------
    # Context selection (morphological tier gating + rotation)
    # ------------------------------------------------------------------

    def _select_context(
        self,
        card: CardRecord,
        entry: EntryItem,
        exclude_context_id: str | None = None,
    ) -> ContextItem | None:
        if not entry.contexts:
            return None
        eligible = [c for c in entry.contexts if c.inflection_tier <= card.unlocked_tier]
        if not eligible:
            min_tier = min(c.inflection_tier for c in entry.contexts)
            eligible = [c for c in entry.contexts if c.inflection_tier == min_tier]

        avoid_id = exclude_context_id or card.last_context_id
        if avoid_id and len(eligible) > 1:
            rotated = [c for c in eligible if c.id != avoid_id]
            if rotated:
                eligible = rotated

        # Prefer newly unlocked tier occasionally when multiple tiers exist
        return self._rng.choice(eligible)

    def _reading_notes(self, entry: EntryItem, usage_id: str = '') -> dict[str, Any]:
        # Only for preview and reveal, not the blind recall cue.
        notes = self.db.display_notes(entry,usage_id) if getattr(self.db,'relations',None) else dict(
            relation_groups=[],sense_synonyms=entry.sense_synonyms,confusables=entry.confusables)
        return dict(family_notes=entry.extra_fields.get('family_notes', []),
                    collocations=entry.morphology.get('collocations', []),
                    plural=entry.morphology.get('plural') if entry.lang == 'en' else None,
                    **notes)

    def _preview_cue(self, plugin, card, entry, root_entry):
        cue = plugin.build_cue(card, entry, None, 'stage0_encode', 0, root_entry=root_entry)
        if cue.encode_preview is not None:
            sample = cue.encode_preview.get('sample_context') or {}
            if sample.get('usage_id'):
                entry = for_context(entry, sample)
            cue.encode_preview.update(self._reading_notes(entry,sample.get('usage_id','')))
        return cue

    def _study_entry(self, card):
        entry = self.db.study_entry(card.entry_source, card.entry_id)
        if entry is None:
            raise ValueError(f"找不到卡片对应的词条：{card.entry_source}:{card.entry_id}")
        # An enabled membership can have no scoped examples. The database makes
        # a synthetic blank then. Bind it deterministically without borrowing a sentence.
        readings = entry.extra_fields.get('usages')
        if readings and len(entry.contexts) == 1:
            ctx = entry.contexts[0]
            if ctx.id.startswith('bare:') and ctx.sentence == '___' and not ctx.usage_id:
                entry.contexts = [ctx.model_copy(update={'usage_id': readings[0]['id']})]
        return entry

    def _build_cue_for_card(
        self,
        card: CardRecord,
        settings: AppSettings,
        hint_level: int = 0,
        forced_context_id: str | None = None,
        exclude_context_id: str | None = None,
        forced_mode: str | None = None,
        is_retest: bool = False,
        retest_reason: str | None = None,
        due_review: bool = False,
    ) -> CuePayload:
        entry = self._study_entry(card)
        plugin = registry.get(entry.lang)
        root_entry = self.db.resolve_root_entry(entry)

        if card.lifecycle_state == "new" and card.card_type == "concept_recall":
            return self._preview_cue(plugin, card, entry, root_entry)

        # Keep the root's forms available to the spoiler scrubber without
        # offering the legacy etymology and cognates as L1 clues.
        if hint_level:
            entry = entry.model_copy(update={'etymology_note':'', 'cognates':[]})
            if root_entry:
                root_entry = root_entry.model_copy(update={'gloss_zh':'', 'gloss_l2':'', 'extra_fields':{}})
        if card.card_type == "form_drill":
            return plugin.build_cue(
                card,
                entry,
                None,
                "form_drill",
                hint_level,
                root_entry=root_entry,
                is_retest=is_retest,
                retest_reason=retest_reason,
            )

        context: ContextItem | None = None
        if not is_retest and (due_review or (forced_context_id or '').startswith(holdouts.PREFIX)):
            context = holdouts.lookup(self.db, card, entry, resume_id=forced_context_id)
        is_holdout = context is not None
        if forced_context_id and not is_holdout:
            context = next((c for c in entry.contexts if c.id == forced_context_id), None)
        if context is None:
            context = self._select_context(card, entry, exclude_context_id=exclude_context_id)

        entry = for_context(entry, context)
        if not settings.auto_stage2_enabled:
            card = card.model_copy(update={'stage': 1})
        mode = 'cloze' if is_holdout else forced_mode
        if mode is None:
            if (
                card.stage >= 3 and (entry.gloss_l2.strip() or bridge_only(entry))
                and settings.bare_cue_enabled
                and not is_retest
                and settings.bare_cue_probability > 0
                and (progression.prior_state(card, self.db.get_latest_review_log_for_card(card.card_id)).get('just_promoted')
                     or self._rng.random() < settings.bare_cue_probability)
            ):
                mode = "bare_cue"
            else:
                mode = "cloze"

        cue = plugin.build_cue(
            card,
            entry,
            context,
            mode,
            hint_level,
            root_entry=root_entry,
            is_retest=is_retest,
            retest_reason=retest_reason,
        )
        # A missing L2 definition must not leave a stage-2 card with an empty prompt.
        cue.is_holdout = is_holdout
        if card.stage >= 2 and not entry.gloss_l2.strip():
            cue.gloss_l2 = None
            cue.gloss_zh = cue_gloss(entry, entry.gloss_zh) if cue.bridge_lang == 'zh' else None
            cue.gloss_bridge = cue_gloss(entry, bridge_gloss(entry))
        from app.core.relation_grading import equivalent_tag
        tag = equivalent_tag(self.db,entry,context,bare=mode=='bare_cue')
        if tag:
            for field in ('gloss_zh','gloss_l2','gloss_bridge'):
                if value := getattr(cue,field):
                    setattr(cue,field,f'{value}（{tag}）')
        return cue

    def _is_card_playable(self, card: CardRecord) -> bool:
        entry = self.db.get_entry(card.entry_source, card.entry_id)
        if entry is None:
            return False
        if not registry.has(entry.lang):
            return False
        if card.card_type == "form_drill":
            return registry.get(entry.lang).supports_form_drill(entry)
        return True

    # ------------------------------------------------------------------
    # Fetch next study item
    # ------------------------------------------------------------------

    def _select_item(
        self,
        langs: list[str] | None = None,
        force_cooldown_bypass: bool = False,
        lang: str | None = None,
        study_filter: str = 'all',
        *, window: _AudioWindow | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            settings = window.settings if window else self.db.get_settings()
            target_lang = self._resolve_lang(lang, langs, settings)
            now = datetime.now(timezone.utc)
            today = today_local_str()
            if window:
                summary, answered = window.summary, window.answered
                retest_ids = window.retests | window.skipped
            else:
                summary, answered, retest_ids = self._study_queue(target_lang, settings, today, now, study_filter)
            if study_filter == 'recognition':
                return (self._recognition_item(target_lang, now, settings, summary, window=window)
                        or self._recognition_item(target_lang, now, settings, summary, new=True, window=window)
                        or dict(status='done', queue_summary=summary))
            at_limit = summary['review_remaining'] == 0

            # 1. Ready in-session L2 delayed retests (PEEK, consumed only on commit!)
            for rt in list(self._retest_queue):
                if rt.card_id not in retest_ids or rt.remaining_gap > 0:
                    continue
                card = self.db.get_card(rt.card_id)
                if card is None or card.lifecycle_state == "suspended" or not self._is_card_playable(card):
                    self._retest_queue = [r for r in self._retest_queue if r.card_id != rt.card_id]
                    continue
                cue = self._build_cue_for_card(
                    card,
                    settings,
                    hint_level=0,
                    exclude_context_id=rt.context_id,
                    forced_mode="cloze" if card.card_type == "concept_recall" else "form_drill",
                    is_retest=True,
                    retest_reason=rt.reason,
                )
                return {
                    "status": "item",
                    "cue": cue.model_dump(),
                    "queue_summary": summary,
                }

            # Keep unfinished work ahead of newly due cards, but respect scope,
            # suspension, burial and the priority of a ready delayed retest.
            with self.db._connect_user() as conn:
                open_cards = conn.execute('''SELECT t.card_id FROM study_turns t JOIN cards c USING(card_id)
                    WHERE c.lang=? AND c.card_type!='recognition' AND c.lifecycle_state IN ('active','encoded_pending_first_test')
                    AND c.buried_until IS NOT ? ORDER BY t.rowid DESC''',(target_lang,today)).fetchall()
            for row in open_cards:
                if window and row[0] in window.skipped:
                    continue
                card = self.db.get_card(row[0])
                early = False
                if (card.lifecycle_state == 'active'
                        and card.card_id not in answered and card.card_id not in retest_ids):
                    early = bool(card.due_at and parse_utc(card.due_at) > now)
                    if at_limit or (early and (card.card_type != 'concept_recall' or not summary['early_reviews'])):
                        continue  # Keep this turn until its due date or a change of plan.
                if self.db.in_scope(row[0]) and self._is_card_playable(card):
                    retry = row[0] in retest_ids
                    cue = self._build_cue_for_card(card,settings,is_retest=retry,
                                                   retest_reason='l2_hint' if retry else None)
                    result = dict(status='item',cue=cue.model_dump(),queue_summary=summary)
                    if early:
                        result['early_review'] = True
                    if not retry and card.lifecycle_state=='encoded_pending_first_test':
                        result['stage0_quiz_remaining'] = summary['ready_stage0']
                    return result

            # 2. Due active review cards (excluding cards waiting in L2 retest queue)
            for card in self.db.candidates(target_lang, 'active', today, retest_ids, cutoff=now,
                                           card_ids=answered if at_limit else None, scheduled_only=True):
                if not self._is_card_playable(card):
                    continue
                cue = self._build_cue_for_card(card, settings, hint_level=0,
                                               due_review=holdouts.mastered_due(card, now))
                return {
                    "status": "item",
                    "cue": cue.model_dump(),
                    "queue_summary": summary,
                }

            if study_filter == 'all' and (recognition := self._recognition_item(target_lang, now, settings, summary, window=window)):
                return recognition

            # Imports that skipped preview share the review quota. Their creation
            # timestamps must not put thousands of unseen words ahead of reviews.
            if not at_limit and summary['due_words']:
                card = self.db.next_unseen(target_lang, today, retest_ids, settings.stage0_batch_size,
                    projected_recent=window.shown if window else (), direct_before=now)
                if card:
                    cue = self._build_cue_for_card(card, settings)
                    return dict(status='item', cue=cue.model_dump(), queue_summary=summary)

            # 3. Micro-batch Stage 0 loop (per-language isolated, excluding retest queue & buried!)
            batch_size = settings.stage0_batch_size
            order = self._stage0_order.get(target_lang, [])
            avail_new = summary['new_available']
            if order:
                eligible = {card.card_id: card for card in self.db.candidates(
                    target_lang, 'encoded_pending_first_test', today, retest_ids, card_ids=order)}
                order = [cid for cid in order if cid in eligible]
                if not order:
                    self._stage0_order.pop(target_lang, None)
                    self._stage0_draining[target_lang] = False
            pending_stage0 = list(eligible.values()) if order else list(self.db.candidates(
                target_lang, 'encoded_pending_first_test', today, retest_ids, limit=batch_size))

            if not pending_stage0:
                self._stage0_draining[target_lang] = False

            has_cooled_pending = any(is_stage0_cooled_down(c, now)[0] for c in pending_stage0)
            should_drill_stage0 = bool(pending_stage0) and (
                force_cooldown_bypass
                or self._stage0_draining.get(target_lang, False)
                or len(pending_stage0) >= batch_size
                or not avail_new
                or has_cooled_pending
            )

            if should_drill_stage0:
                self._stage0_draining[target_lang] = True
                if not order:
                    eligible = {card.card_id: card for card in pending_stage0}
                    original = list(eligible)
                    order = original.copy()
                    self._rng.shuffle(order)
                    if len(order) > 1 and order == original:
                        # Don't reproduce preview order, especially in a two-card batch.
                        swap = self._rng.randrange(1, len(order))
                        order[0], order[swap] = order[swap], order[0]
                self._stage0_order[target_lang] = order
                card = eligible[order[0]]
                cue = self._build_cue_for_card(card, settings, hint_level=0, forced_mode="cloze")
                return {
                    "status": "item",
                    "cue": cue.model_dump(),
                    "stage0_quiz_remaining": summary['ready_stage0'],
                    "queue_summary": summary,
                }

            # 4. Introduce next new word inside this language's Stage 0 micro-batch
            card = self.db.next_unseen(target_lang, today, retest_ids, batch_size,
                projected_recent=window.encoded if window else ()) if avail_new else None
            if card:
                cue = self._build_cue_for_card(card, settings, hint_level=0)
                target_size = min(batch_size, len(pending_stage0) + avail_new)
                current_index = len(pending_stage0) + 1
                if window:
                    current_index += len(window.encoded)
                    target_size = min(batch_size, target_size + len(window.encoded))
                return {
                    "status": "item",
                    "cue": cue.model_dump(),
                    "stage0_batch": {
                        "index": current_index,
                        "target_size": max(1, target_size),
                        "viewed_ids": [c.card_id for c in pending_stage0],
                        "is_last_in_batch": current_index >= target_size,
                    },
                    "queue_summary": summary,
                }

            # 5. Any remaining in-session L2 retests for this language at session tail (PEEK)
            for rt in list(self._retest_queue):
                if rt.card_id not in retest_ids:
                    continue
                card = self.db.get_card(rt.card_id)
                if card and card.lifecycle_state != "suspended" and self._is_card_playable(card):
                    cue = self._build_cue_for_card(
                        card,
                        settings,
                        hint_level=0,
                        exclude_context_id=rt.context_id,
                        forced_mode="cloze" if card.card_type == "concept_recall" else "form_drill",
                        is_retest=True,
                        retest_reason=rt.reason,
                    )
                    return {
                        "status": "item",
                        "cue": cue.model_dump(),
                        "queue_summary": summary,
                    }

            # 6. Learn-ahead for short-step (<= 10 min) Learning/Relearning cards at session tail
            learn_ahead_cutoff = now + SHORT_STEP_LEARN_AHEAD
            for card in self.db.candidates(target_lang, 'active', today, retest_ids, cutoff=learn_ahead_cutoff,
                                           card_ids=answered if settings.daily_review_mode != 'due' else None):
                if not self._is_card_playable(card):
                    continue
                cue = self._build_cue_for_card(card, settings, hint_level=0)
                return {
                    "status": "item",
                    "cue": cue.model_dump(),
                    "queue_summary": summary,
                }

            # Fill only after scheduled work. Early reviews use ordinary contexts, never holdouts.
            if summary['early_reviews']:
                for card in self.db.candidates(target_lang, 'active', today, retest_ids | answered, early_after=now):
                    if self._is_card_playable(card):
                        cue = self._build_cue_for_card(card, settings)
                        return dict(status='item', cue=cue.model_dump(), queue_summary=summary, early_review=True)

            if study_filter == 'all' and (recognition := self._recognition_item(target_lang, now, settings, summary, new=True, window=window)):
                return recognition
            return {
                "status": "done",
                "queue_summary": summary,
            }

    def _audio_texts(self, cue, *, current):
        """Resolve speech only on the server; never add filled answers to blind cues."""
        lang = cue['lang']
        if cue['mode'] == 'recognition':
            yield lang, cue['recognition']['headword'], 'word'
            return
        if cue['mode'] == 'stage0_encode':
            preview = cue['encode_preview']
            yield lang, preview['headword'], 'word'
            sample = preview.get('sample_context') or {}
            if sample.get('sentence_filled'):
                yield lang, sample['sentence_filled'], 'sentence'
            return
        entry = self.db.study_entry(cue['entry_source'], cue['entry_id'])
        if entry is None:
            return
        yield lang, entry.headword, 'word'
        if cue['mode'] == 'form_drill':
            yield lang, registry.get(lang).form_drill_speech(entry), 'sentence'
            return
        cid = cue['context_id']
        if not current:
            # An interrupted turn resumes its original context, not the random draw.
            with self.db._connect_user() as conn:
                turn = load_turn(conn, cue['card_id'])
            if turn:
                cid = turn['context_id']
        if not cid:
            return
        if cid.startswith(holdouts.PREFIX):
            # Do not cache an unseen holdout before the actual turn is opened.
            if not current:
                return
            ctx = holdouts.lookup(self.db, self.db.get_card(cue['card_id']), entry, resume_id=cid)
        else:
            ctx = next((c for c in entry.contexts if c.id == cid), None)
        if ctx:
            filled = ctx.sentence
            for answer in ctx.blank_answers or [ctx.target_form]:
                filled = filled.replace('___', answer, 1)
            yield lang, filled, 'sentence'

    def audio_lookahead(self, item, settings, study_filter='all') -> list[tuple[str, str, str]]:
        """Current card + up to three likely successors, never issuing another turn.

        Reuse the real selector on a private copy of its mutable state. Stop at the
        new-card batch boundary: the next quiz order isn't committed yet. Ratings,
        retries and time can change the forecast; every real draw refreshes it.
        """
        if item.get('status') != 'item':
            return []
        with self._lock:
            preview = copy(self)
            # The worker only shares the database; never hold the session lock for
            # a forecast query, or a slow disk would also delay the next answer.
            preview._lock = threading.RLock()
            preview._stage0_draining = self._stage0_draining.copy()
            preview._stage0_order = deepcopy(self._stage0_order)
            preview._retest_queue = deepcopy(self._retest_queue)
            preview._rng = random.Random(0)
            preview._rng.setstate(self._rng.getstate())
        return preview._forecast_audio(item, settings, study_filter)

    def _forecast_audio(self, item, settings, study_filter):
        lang = item['cue']['lang']
        summary = deepcopy(item['queue_summary'])
        answered = (self.db.daily_answers(lang, local_day_start_utc_iso())[2]
                    if settings.daily_review_mode != 'due' else set())
        window = _AudioWindow(settings, summary, answered, self._queued_retest_ids(lang))
        warm = list(self._audio_texts(item['cue'], current=True))
        for step in range(3):
            cue = item['cue']
            cid = cue['card_id']
            window.skipped.add(cid)
            if cue['mode'] == 'stage0_encode':
                if item['stage0_batch']['is_last_in_batch']:
                    break
                window.encoded.append(cid)
                summary['new_available'] -= 1
            elif cue['mode'] == 'recognition':
                counts = summary['recognition']
                new = item.get('recognition_new', not counts['due_reviews'])
                counts['new_available' if new else 'due_reviews'] -= 1
            else:
                # The real current item already has a persisted 'shown' event.
                if step and not cue.get('resumed'):
                    window.shown.append(cid)
                if (summary['review_remaining']
                        and cue['lifecycle_state'] == 'active' and cid not in answered | window.retests):
                    summary['review_remaining'] -= 1
                    if item.get('early_review'):
                        summary['early_reviews'] = max(0, summary['early_reviews'] - 1)
                self._tick_retest_gaps(cid, lang)
                card = self.db.get_card(cid)
                if card is None:
                    break
                window.skipped.update(c.card_id for c in self.db.get_sibling_cards(card)
                                      if c.card_type != 'recognition')
                self._retest_queue = [r for r in self._retest_queue if r.card_id not in window.skipped]
            item = self._select_item(lang=lang, study_filter=study_filter, window=window)
            if item['status'] != 'item':
                break
            warm.extend(self._audio_texts(item['cue'], current=False))
        return list(dict.fromkeys(warm))

    # ------------------------------------------------------------------
    # Stage 0 encoding completion & progressive hints
    # ------------------------------------------------------------------

    @atomic
    def complete_stage0(self, card_id: str) -> dict[str, Any]:
        with self._lock:
            card = self.db.get_card(card_id)
            if card is None:
                raise ValueError("卡片不存在")
            if card.lifecycle_state == "new":
                with self.db._connect_user() as conn:
                    if conn.execute('SELECT 1 FROM placement_pending WHERE card_id=?', (card_id,)).fetchone():
                        raise ValueError('此卡已进入独立复验，请刷新训练队列')
                card.lifecycle_state = "encoded_pending_first_test"
                card.encoded_at = utc_now_iso()
                card.encoded_after_reviews = 0
                self.db.update_card(card)
                with self.db._connect_user() as conn:
                    record(conn,card,'encoded')
                self._sync_daily_counter(card.lang)
            return {
                "ok": True,
                "card_id": card_id,
                "lifecycle_state": card.lifecycle_state,
                "queue_summary": self.get_queue_summary(lang=card.lang),
            }

    def get_stage0_card_preview(self, card_id: str) -> dict[str, Any]:
        """Re-fetch Stage 0 preview for an earlier card in the current new-word micro-batch."""
        with self._lock:
            card = self.db.get_card(card_id)
            if card is None:
                raise ValueError("卡片不存在")
            entry = self.db.study_entry(card.entry_source, card.entry_id)
            if entry is None:
                raise ValueError("词条不存在")
            plugin = registry.get(entry.lang)
            root_entry = self.db.resolve_root_entry(entry)
            cue = self._preview_cue(plugin, card, entry, root_entry)
            return {"cue": cue.model_dump()}

    def _hint_entry(self, card, context_id):
        """Resolve the same reading for a new or restored bridge aid, including holdouts."""
        entry = self._study_entry(card)
        if (context_id or '').startswith(holdouts.PREFIX):
            context = holdouts.lookup(self.db, card, entry, resume_id=context_id)
        else:
            context = next((c for c in entry.contexts if c.id == context_id), None)
        if not context and (context_id or entry.extra_fields.get('usages')):
            raise ValueError('例句已变化，请重新进入训练')
        return for_context(entry, context)

    def _hint(
        self,
        card_id: str,
        context_id: str | None,
        mode: str,
        next_hint_level: int,
        is_retest: bool = False,
        retest_reason: str | None = None,
        chinese: bool = False,
        bridge: bool = False,
    ) -> dict[str, Any]:
        if mode == "stage0_encode":
            raise ValueError("盲测阶段不支持请求编码预览")
        settings = self.db.get_settings()
        card = self.db.get_card(card_id)
        if card is None:
            raise ValueError("卡片不存在")
        if chinese or bridge:
            entry = self._hint_entry(card, context_id)
            gloss = bridge_gloss(entry)
            english = entry.extra_fields.get('bridge_lang') == 'en'
            if english and not bridge:
                raise ValueError('本题没有可切换的中文提示')
            if (not entry.gloss_l2.strip() or not gloss or not settings.auto_stage2_enabled
                    or card.card_type != 'concept_recall' or card.stage not in (2, 3)
                    or mode not in ('cloze', 'bare_cue')
                    or (english and (entry.lang != 'de' or entry.cefr_level not in ('B1', 'B2', 'C1', 'C2')))):
                raise ValueError('本题没有可切换的桥接释义')
            return {'gloss_en' if english else 'gloss_zh': gloss}
        level = max(0, min(2, int(next_hint_level)))
        cue = self._build_cue_for_card(
            card,
            settings,
            hint_level=level,
            forced_context_id=context_id,
            forced_mode=mode,
            is_retest=is_retest,
            retest_reason=retest_reason,
        )
        return {"cue": cue.model_dump()}

    # ------------------------------------------------------------------
    # Answer submission, 5-tier grading, FSRS commit & sibling burying
    # ------------------------------------------------------------------

    def _build_reveal_info(
        self,
        entry: EntryItem,
        context: ContextItem | None,
    ) -> dict[str, Any]:
        filled = ""
        sentence_template = ""
        blank_answers: list[str] = []
        if context:
            sentence_template = context.sentence
            blank_answers = list(context.blank_answers or [context.target_form])
            filled = context.sentence
            for ans in blank_answers:
                filled = filled.replace("___", ans, 1)
        root_entry = self.db.resolve_root_entry(entry)
        plugin = registry.get(entry.lang)
        preview = plugin.build_stage0_preview(entry, root_entry)
        return {
            "sense_uid": entry.sense_uid,
            "usage_id": context.usage_id if context else '',
            "headword": entry.headword,
            "ipa": entry.ipa,
            "pos": entry.pos,
            "gloss_zh": entry.gloss_zh,
            "gloss_l2": entry.gloss_l2,
            "bridge_lang": entry.extra_fields.get('bridge_lang', 'zh'),
            "gloss_bridge": bridge_gloss(entry),
            **{k: preview[k] for k in ('spelling_variants', 'false_friends', 'usage_ipa') if preview.get(k)},
            **{k: preview[k] for k in ('infinitive', 'separable', 'prefix', 'case_gov', 'comparative', 'superlative')
               if entry.lang == 'de' and preview.get(k)},
            "etymology_note": entry.etymology_note,
            "cognates": entry.cognates,
            "principal_parts": preview.get("principal_parts", []),
            "noun_forms": preview.get("noun_forms"),
            "root_family": preview.get("root_family"),
            **({"usages": preview["usages"]} if preview.get("usages") else {}),
            "sentence_filled": filled,
            "sentence_template": sentence_template,
            **self._reading_notes(entry,context.usage_id if context else ''),
            "blank_answers": blank_answers,
            "translation_zh": context.translation_zh if context else "",
            "translation_en": context.translation_en if context else "",
        }

    def _bury_siblings(self, card: CardRecord) -> None:
        if card.card_type == 'recognition':
            return
        today = today_local_str()
        for sib in self.db.get_sibling_cards(card):
            if sib.card_type != 'recognition' and sib.lifecycle_state != "suspended":
                sib.buried_until = today
                self.db.update_card(sib)

    def _resolve_form_drill_owner(self, entry: EntryItem, *, urgent: bool = False) -> EntryItem | None:
        if entry.lang == 'de':
            plugin = registry.get('de')
            if plugin.supports_form_drill(entry):
                return entry
            if entry.extra_fields.get('aux_diverged') is True or entry.morphology.get('gender'):
                return None
            root = self.db.resolve_root_entry(entry)
            if root is None or not plugin.supports_form_drill(root):
                return None
            if root.headword.strip().lower() == entry.headword.strip().lower():
                return root if plugin.same_form_drill_reading(entry, root) else None
            # A strong derived verb shares both natural and error-driven unlocks.
            # A valency frame can only route a stem slip, not unlock by stability.
            child_aux = entry.morphology.get('perfekt_aux')
            if child_aux and child_aux != root.morphology.get('perfekt_aux'):
                return None
            if urgent or (entry.entry_type == 'word_sense' and plugin.has_irregular_forms(entry) and child_aux):
                return root
            return None

        # Preserve the legacy same-headword local-root convention for other plugins.
        if not entry.root_entry_id:
            return entry
        root = self.db.find_root_entry(entry.lang, entry.root_entry_id)
        if root is None:
            return entry
        if root.headword.strip().lower() == entry.headword.strip().lower():
            return root
        return entry

    def _wake_or_unlock_form_drill(
        self,
        concept_card: CardRecord,
        entry: EntryItem,
        urgent_tomorrow: bool = False,
    ) -> bool:
        owner = self._resolve_form_drill_owner(entry, urgent=urgent_tomorrow)
        if owner is None:
            return False
        plugin = registry.get(owner.lang)
        if not plugin.supports_form_drill(owner):
            return False
        if owner.lang == 'de' and (owner.entry_source, owner.id) != (entry.entry_source, entry.id):
            root_card = self.db.get_card_by_entry(owner.entry_source, owner.id, 'concept_recall')
            if not root_card or root_card.lifecycle_state == 'suspended':
                return False
        drill = self.db.get_card_by_entry(owner.entry_source, owner.id, "form_drill")
        tomorrow = tomorrow_utc_iso()
        today = today_local_str()
        if drill is None:
            drill = self.db.ensure_card(
                owner.entry_source,
                owner.id,
                owner.lang,
                "form_drill",
                lifecycle_state="active",
                due_at=tomorrow,
            )
            drill.buried_until = today
            self.db.update_card(drill)
            return True
        if urgent_tomorrow and drill.lifecycle_state != "suspended":
            drill.lifecycle_state = "active"
            drill.due_at = tomorrow
            if isinstance(drill.fsrs_state, dict):
                drill.fsrs_state["due"] = tomorrow
            drill.buried_until = today
            self.db.update_card(drill)
            return True
        return False

    def _sync_related(self, card, entry, rating, evidence):
        """Reverse only effects owned by this review, never a subsequent study action."""
        supports = registry.get(entry.lang).supports_form_drill(entry)
        if entry.lang == 'de' and card.card_type == 'concept_recall' and not supports:
            supports = self._resolve_form_drill_owner(entry) is not None
        unlock = (not evidence.get('trigger_form') and should_unlock_form_drill(
            card,entry,supports))
        previous = evidence.get('related')
        if previous:
            if ('tier' in previous and rating>=3) or ('tier' not in previous and unlock):
                return  # unchanged effect: preserve the associated card's identity and due date
            evidence.pop('related')
            target = self.db.get_card(previous['id'])
            with self.db._connect_user() as conn:
                if not target or target.updated_at != previous['stamp'] or conn.execute(
                        'SELECT 1 FROM study_turns WHERE card_id=?',(target.card_id,)).fetchone():
                    raise ValueError('关联卡已发生变化，不能再改判这次记录')
                if 'tier' in previous:
                    target.unlocked_tier = previous['tier']
                    self.db.update_card(target)
                else:
                    if target.reps or target.card_type!='form_drill' or conn.execute(
                            'SELECT 1 FROM study_events WHERE card_id=?',(target.card_id,)).fetchone():
                        raise ValueError('关联形态卡已使用，不能撤销')
                    conn.execute('DELETE FROM cards WHERE card_id=?',(target.card_id,))
        if card.card_type=='form_drill':
            concept = self.db.get_card_by_entry(entry.entry_source,entry.id,'concept_recall')
            if rating>=3 and concept and concept.lifecycle_state=='active' and concept.unlocked_tier<2:
                tier = concept.unlocked_tier
                concept.unlocked_tier = 2
                self.db.update_card(concept)
                evidence['related'] = dict(id=concept.card_id,stamp=concept.updated_at,tier=tier)
        elif unlock:
            if self._wake_or_unlock_form_drill(card,entry):
                owner = self._resolve_form_drill_owner(entry)
                assert owner is not None
                drill = self.db.get_card_by_entry(owner.entry_source,owner.id,'form_drill')
                evidence['related'] = dict(id=drill.card_id,stamp=drill.updated_at)

    def _grade_answer(
        self,
        card_id: str,
        context_id: str | None,
        mode: str,
        user_answers: list[str],
        hint_level: int = 0,
        ttfk_ms: int | None = None,
        active_duration_ms: int | None = None,
        was_idle: bool = False,
        attempt_number: int = 1,
        is_retest: bool = False,
        retest_reason: str | None = None,
        reveal: bool = False,
        used_audio: bool = False,
        used_chinese: bool = False,
        used_bridge: bool = False,
        pasted: bool = False,
        used_text: bool = False,
        synonym_streak: int = 0,
    ) -> dict[str, Any]:
        with self._lock:
            settings = self.db.get_settings()
            card = self.db.get_card(card_id)
            if card is None:
                raise ValueError("卡片不存在")
            if card.lifecycle_state == "suspended":
                raise ValueError("该卡片已封存，请先恢复后再作答")
            entry = self._study_entry(card)
            plugin = registry.get(entry.lang)

            context: ContextItem | None = None
            if (context_id or '').startswith(holdouts.PREFIX):
                context = holdouts.lookup(self.db, card, entry, resume_id=context_id)
                if not context or mode != 'cloze' or is_retest:
                    raise ValueError('留出题已结束或训练范围已变化')
            elif context_id:
                context = next((c for c in entry.contexts if c.id == context_id), None)
            if context is None and card.card_type == "concept_recall" and entry.contexts:
                context = entry.contexts[0]
            # Bare grading drops the sentence to test the headword, but keeps its reading.
            entry = for_context(entry, context)

            # L3 direct reveal
            if reveal:
                if card.card_type == "form_drill":
                    cue_fields = plugin.build_cue(card, entry, None, "form_drill", 0).form_fields
                    # Use plugin grading with empty input to obtain expected answers cleanly
                    empty_res = plugin.grade([""] * max(1, len(cue_fields)), entry, None, "form_drill", settings, attempt_number)
                    expected = empty_res.expected_answers
                elif mode == "bare_cue":
                    expected = [entry.headword.split("+")[0].strip()]
                elif context:
                    expected = context.blank_answers or [context.target_form]
                else:
                    expected = [entry.headword]
                grade = GradeResult(
                    verdict="miss",
                    suggested_rating=1,
                    diagnostics=["revealed"],
                    feedback_title="已揭晓",
                    feedback_detail="",
                    expected_answers=expected,
                    user_answers=user_answers,
                    diff_spans=[],
                    require_retype=False,
                )
            else:
                grade = plugin.grade(
                    user_answers=user_answers,
                    entry=entry,
                    context=None if mode == "bare_cue" else context,
                    card_type=card.card_type,
                    settings=settings,
                    attempt_number=attempt_number,
                )

                if card.card_type == 'concept_recall':
                    grade = apply_relations(self.db,grade,entry,context,user_answers,settings,
                                            bare=mode=='bare_cue' or context is None)

            # Free retry cases (valid synonym or 1st-attempt typo): DO NOT commit FSRS yet!
            if grade.free_retry:
                synonym_retry(grade, synonym_streak)
                retry_blank = next((i for i, spans in enumerate(grade.diff_spans)
                                    if any(s.kind != 'equal' for s in spans)), 0)
                return {
                    "grade": {**grade.model_dump(), 'expected_answers': [], 'diff_spans': [],
                              'ascii_notice': None, 'retry_blank': retry_blank},
                    "committed": False,
                    "queued_retest": False,
                    "log_id": None,
                    "next_due_human": None,
                    "card_snapshot": card.model_dump(),
                    "reveal_info": None,  # Keep spoiler hidden during free retry!
                }

            reveal_info = self._build_reveal_info(entry, context)
            if card.card_type == 'form_drill':
                reveal_info['form_speech'] = plugin.form_drill_speech(entry)
            aids = set()
            if used_audio:
                aids.add('audio')
            if used_chinese:
                aids.add('zh')
            if used_bridge:
                aids.add('bridge')
            if used_text or hint_level == 1:
                aids.add('text')
            if hint_level == 2:
                aids.add('letters')
            if pasted:
                aids.add('paste')
            if reveal:
                aids.add('reveal')
            pending = next((rt for rt in self._retest_queue if rt.card_id == card_id), None)
            if pending:
                aids.update(pending.aids)
                is_retest, retest_reason = True, pending.reason

            # L2 skeleton hint passed on first pass: moderate in-session delayed retest (4-6 items)
            if grade.verdict == "exact" and hint_level >= 2 and not is_retest:
                self._retest_queue = [r for r in self._retest_queue if r.card_id != card.card_id]
                self._retest_queue.append(
                    PendingRetest(
                        card_id=card.card_id,
                        lang=card.lang,
                        context_id=context.id if context else None,
                        reason="l2_hint",
                        remaining_gap=random.randint(4, 6),
                        aids=tuple(sorted(aids)),
                    )
                )
                if context:
                    card.last_context_id = context.id
                    self.db.update_card(card)
                grade.feedback_title = "已补齐"
                grade.feedback_detail = "本轮稍后将换句再测一次。"
                grade.suggested_rating = 2
                self._tick_retest_gaps(card.card_id, card.lang)
                self.db.increment_encoded_counters(card.card_id, lang=card.lang)
                return {
                    "grade": grade.model_dump(),
                    "committed": False,
                    "queued_retest": True,
                    "log_id": None,
                    "next_due_human": "本轮 4–6 题后复测",
                    "card_snapshot": card.model_dump(),
                    "reveal_info": reveal_info,
                }

            now = datetime.now(timezone.utc)
            before = progression.prior_state(card, self.db.get_latest_review_log_for_card(card_id))
            event = progression.observation(card, entry, context, settings, mode=mode,
                day=now.astimezone().date().isoformat(), aids=aids, exact=grade.verdict=='exact',
                retry=attempt_number != 1, retest=is_retest)
            if context and context.id.startswith(holdouts.PREFIX):
                event['holdout'] = True
            # Determine final suggested rating (Anti-Idle TTFK: NEVER auto-downgrades for slowness!)
            rating = grade.suggested_rating
            if grade.verdict == "exact":
                if is_retest and retest_reason == "l2_hint":
                    rating = 2
                    grade.feedback_title = "复测通过"
                    grade.feedback_detail = ""
                elif aids:
                    rating = 2
                    grade.feedback_title = '辅助后答对'
                    grade.feedback_detail = '本次不计独立回忆，也不记为遗忘。'
                elif (settings.auto_easy_enabled and card.card_type == 'concept_recall'
                      and progression.qualifies_easy(before, event, ttfk=ttfk_ms, duration=active_duration_ms,
                            idle=was_idle, letters=sum(len(a.strip()) for a in user_answers))
                      and progression.advance(before, event, 3)['stage'] == card.stage):
                    rating = 4
                    grade.feedback_title = "流畅直出"
                    grade.feedback_detail = f"跨日独立答对 · 首键 {ttfk_ms / 1000:.1f} 秒 · 全题 {active_duration_ms / 1000:.1f} 秒"
                else:
                    rating = 3
            grade.suggested_rating = rating

            # Commit to FSRS-6
            engine = self._fsrs(settings)
            was_form_drill = card.card_type == "form_drill"
            prior_tier = card.unlocked_tier
            card, prev_snapshot = engine.review(
                card,
                rating_int=rating,
                settings=settings,
                review_duration_ms=active_duration_ms,
                now=now,
            )
            if context:
                card.last_context_id = context.id
            after = progression.advance(before, event, rating) if not was_form_drill else {}
            if not was_form_drill:
                card.stage = after['stage']
            evidence = dict(before=before, event=event, after=after, prior_tier=prior_tier,
                            retention=settings.desired_retention, trigger_form=grade.trigger_form_drill)
            self._bury_siblings(card)
            # A morphology error is an observation, independent of a later rating correction.
            woke_form_drill = bool(not was_form_drill and grade.trigger_form_drill and
                                   self._wake_or_unlock_form_drill(card,entry,urgent_tomorrow=True))
            if entry.lang == 'de' and woke_form_drill:
                grade.feedback_detail += ' 形态卡已排入明日。'
            self._sync_related(card,entry,rating,evidence)
            log_id = self.db.insert_review_log(dict(
                card_id=card.card_id, context_id=context.id if context else None, reviewed_at=now.isoformat(),
                card_type=card.card_type, stage=card.stage, hint_level=hint_level,
                user_input=' | '.join(user_answers), verdict=grade.verdict, rating=rating,
                ttfk_ms=ttfk_ms, active_duration_ms=active_duration_ms, was_idle=was_idle,
                error_tags=grade.diagnostics, prev_fsrs_state=prev_snapshot, evidence=evidence), card=card)
            self._retest_queue = [r for r in self._retest_queue if r.card_id != card.card_id]

            # Advance Stage 0 cooldown & L2 retest counters strictly within card.lang
            self.db.increment_encoded_counters(card.card_id, lang=card.lang)
            self._tick_retest_gaps(card.card_id, card.lang)

            return {
                "grade": grade.model_dump(),
                "committed": True,
                "recall": event,
                "queued_retest": False,
                "woke_form_drill": woke_form_drill,
                "log_id": log_id,
                "rating": rating,
                "next_due_human": format_interval_human(card.due_at),
                "card_snapshot": card.model_dump(),
                "reveal_info": reveal_info,
            }

    # ------------------------------------------------------------------
    # User Sovereignty: exact post-review override, suspend, familiarity
    # ------------------------------------------------------------------

    @atomic
    def override_review_rating(self, log_id: str, new_rating: int) -> dict[str, Any]:
        with self._lock:
            if new_rating not in (1, 2, 3, 4):
                raise ValueError("评级必须是 1–4（Again / Hard / Good / Easy）")
            log = self.db.get_review_log(log_id)
            if log is None:
                raise ValueError("找不到该复习记录")
            card = self.db.get_card(log["card_id"])
            if card is None:
                raise ValueError("找不到对应卡片")
            if card.lifecycle_state == "suspended":
                raise ValueError("该卡片已封存，无法改判")
            latest = self.db.get_latest_review_log_for_card(card.card_id)
            if latest and latest["id"] != log_id:
                raise ValueError("仅支持改判该卡片最近一次复习记录")
            evidence = log.get('evidence') or {}
            if evidence and card.fsrs_state.get('last_review') != log['reviewed_at']:
                raise ValueError('已手动调整熟练度，不能改判之前的记录')

            old_rating = int(log["rating"])
            if new_rating != old_rating:
                with self.db._connect_user() as conn:
                    if conn.execute('SELECT 1 FROM study_turns WHERE card_id=?',(card.card_id,)).fetchone() or any(
                            item.card_id==card.card_id for item in self._retest_queue):
                        raise ValueError('已开始下一题，不能再改判之前的记录')
            if new_rating == old_rating:
                return {
                    "ok": True,
                    "log_id": log_id,
                    "rating": new_rating,
                    "next_due_human": format_interval_human(card.due_at),
                    "card_snapshot": card.model_dump(),
                }

            settings = self.db.get_settings()
            settings.desired_retention = evidence.get('retention',settings.desired_retention)
            engine = self._fsrs(settings)

            if old_rating == 1 and new_rating != 1 and card.lapses > 0:
                card.lapses -= 1
            elif old_rating != 1 and new_rating == 1:
                card.lapses += 1

            review_time = parse_utc(log.get("reviewed_at")) or datetime.now(timezone.utc)
            card, _ = engine.review(
                card,
                rating_int=new_rating,
                settings=settings,
                now=review_time,
                prev_state_override=log.get("prev_fsrs_state") or {},
            )
            if evidence and card.card_type == 'concept_recall':
                evidence['after'] = progression.advance(evidence['before'], evidence['event'], new_rating)
                card.stage = evidence['after']['stage']
                if 'prior_tier' in evidence:
                    card.unlocked_tier = max(evidence['prior_tier'],card.unlocked_tier if new_rating>=3 else 0)
            entry = self.db.get_entry(card.entry_source,card.entry_id)
            if card.card_type != 'recognition' and entry and evidence and registry.has(entry.lang):
                self._sync_related(card,entry,new_rating,evidence)
            self.db.update_review_log_override(log_id, new_rating, card, evidence)
            with self.db._connect_user() as conn:
                record(conn,card,'override',log=log_id,previous=old_rating,rating=new_rating)

            return {
                "ok": True,
                "log_id": log_id,
                "rating": new_rating,
                "next_due_human": format_interval_human(card.due_at),
                "card_snapshot": card.model_dump(),
            }

    @atomic
    def set_card_suspended(self, card_id: str, suspended: bool) -> dict[str, Any]:
        with self._lock:
            card = self.db.get_card(card_id)
            if card is None:
                raise ValueError("卡片不存在")
            # Suspend/unsuspend all sibling cards of the same entry together so kicking a word truly kicks it!
            targets = [card] + ([c for c in self.db.get_sibling_cards(card) if c.card_type != 'recognition']
                                if card.card_type != 'recognition' else [])
            for c in targets:
                if suspended == (c.lifecycle_state == 'suspended'):
                    continue
                if suspended:
                    c.resume_state = c.lifecycle_state
                    c.lifecycle_state = "suspended"
                else:
                    if c.resume_state:
                        c.lifecycle_state = c.resume_state
                    elif c.card_type == "form_drill" or c.reps:
                        c.lifecycle_state = "active"
                    else:
                        c.lifecycle_state = 'encoded_pending_first_test' if c.encoded_at else 'new'
                    c.resume_state = None
                    c.buried_until = None
                self.db.update_card(c)
            return {
                "ok": True,
                "card_id": card_id,
                "suspended": suspended,
                "affected_cards": len(targets),
                "card_snapshot": card.model_dump(),
            }

    @atomic
    def set_card_familiarity(
        self,
        card_id: str,
        preset: str | None = None,
        custom_days: float | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            card = self.db.get_card(card_id)
            if card is None:
                raise ValueError("卡片不存在")
            settings = self.db.get_settings()
            engine = self._fsrs(settings)
            card = engine.apply_manual_familiarity(
                card,
                settings=settings,
                preset=preset,
                custom_days=custom_days,
            )
            self._retest_queue = [r for r in self._retest_queue if r.card_id != card.card_id]
            with self.db._connect_user() as conn:
                conn.execute('DELETE FROM study_turns WHERE card_id=?',(card_id,))
                conn.execute('DELETE FROM placement_pending WHERE card_id=?', (card_id,))
                record(conn,card,'calibration',preset=preset,days=custom_days)
            self.db.update_card(card)
            self._sync_daily_counter(card.lang)
            return {
                "ok": True,
                "card_id": card_id,
                "next_due_human": format_interval_human(card.due_at) if card.lifecycle_state == "active" else "新卡待学",
                "unlocked_tier": card.unlocked_tier,
                "stage": card.stage,
                "card_snapshot": card.model_dump(),
            }
