"""FSRS-6 scheduling wrapper, sibling burying, morphological tier gating,
and user-sovereignty familiarity calibration.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from math import ceil, isfinite
from typing import Any

from fsrs import Card as FSRSCard
from fsrs import Rating, Scheduler, State

from app.core.models import AppSettings, CardRecord, EntryItem

STAGE0_COOLDOWN_SECONDS = 180  # >= 3 minutes
STAGE0_COOLDOWN_REVIEWS = 5    # >= 5 other items
MASTERY_DAYS = 90


def parse_utc(iso_str: str | None) -> datetime | None:
    if not iso_str:
        return None
    dt = datetime.fromisoformat(iso_str)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def today_local_str() -> str:
    return date.today().isoformat()


def format_interval_human(due_iso: str | None, now: datetime | None = None) -> str:
    """Format next review interval into plain Chinese text."""
    due = parse_utc(due_iso)
    if not due:
        return "待安排"
    ref = now or datetime.now(timezone.utc)
    delta_sec = (due - ref).total_seconds()
    if delta_sec <= 60:
        return "即将复测"
    if delta_sec < 3600:
        mins = max(1, round(delta_sec / 60))
        return f"{mins} 分钟后"
    if delta_sec < 86400:
        hrs = max(1, round(delta_sec / 3600))
        return f"{hrs} 小时后"
    days = round(delta_sec / 86400)
    if days < 30:
        return f"{days} 天后"
    months = round(days / 30, 1)
    if months < 12:
        return f"约 {months:g} 个月后"
    years = round(days / 365, 1)
    return f"约 {years:g} 年后"


class FSRSEngine:
    """Thin, deterministic wrapper around py-fsrs (FSRS-6)."""

    def __init__(self, desired_retention: float = 0.95) -> None:
        self.desired_retention = max(0.70, min(0.97, desired_retention))
        self._scheduler = Scheduler(
            desired_retention=self.desired_retention,
            learning_steps=(timedelta(minutes=5),),
            relearning_steps=(timedelta(minutes=5),),
            enable_fuzzing=True,
        )

    def _to_fsrs_card(self, state_dict: dict[str, Any]) -> FSRSCard:
        if not state_dict:
            return FSRSCard()
        return FSRSCard.from_dict(state_dict)

    def get_retrievability(self, card: CardRecord, now: datetime | None = None) -> float:
        if not card.fsrs_state:
            return 0.0
        fcard = self._to_fsrs_card(card.fsrs_state)
        ref = now or datetime.now(timezone.utc)
        return float(self._scheduler.get_card_retrievability(fcard, ref))

    def get_stability(self, card: CardRecord) -> float:
        if not card.fsrs_state:
            return 0.0
        val = card.fsrs_state.get("stability")
        return float(val) if val is not None else 0.0

    def recall_forecast(self, card: CardRecord, now: datetime | None = None) -> dict | None:
        """Read-only projection from the last FSRS update, not a replay of review history."""
        if card.lifecycle_state != 'active' or not card.fsrs_state.get('last_review'):
            return None
        stability = self.get_stability(card)
        if not isfinite(stability) or stability <= 0:
            return None
        state = self._to_fsrs_card(card.fsrs_state)
        origin = parse_utc(card.fsrs_state['last_review'])
        state.last_review = origin
        ref = now or datetime.now(timezone.utc)
        due = parse_utc(card.due_at)
        elapsed = max(0., (ref - origin).total_seconds() / 86400)
        scheduled = (due - origin).total_seconds() / 86400 if due else None
        # Leave space after the actual due date; keep long intervals bounded in size.
        horizon = min(36500, max(7, ceil(max(elapsed, scheduled or 0, stability) * 1.35)))
        days = {round(i * horizon / 240) for i in range(241)}
        days.update(d for d in (1, 2, 3, 7, 14, 30, int(elapsed), int(scheduled or 0)) if 0 <= d <= horizon)

        def estimate(dt):
            return self._scheduler.get_card_retrievability(state, dt)

        # Render the same power law at fractional days; scheduling still uses whole days.
        decay = -self._scheduler.parameters[20]
        factor = 0.9 ** (1 / decay) - 1
        samples = {horizon * (i / 192) ** 3 for i in range(193)}
        samples.update(d for d in (elapsed, scheduled, 1, 7, 30) if d is not None and 0 <= d <= horizon)
        curve = [(d, (1 + factor * d / stability) ** decay) for d in sorted(samples)]
        return dict(origin=origin.isoformat(), now_day=elapsed, due_day=scheduled, due_at=card.due_at,
                    curve=curve,
                    target=self.desired_retention, current=estimate(ref),
                    at_due=estimate(due) if due and due >= origin else None,
                    points=[(d, estimate(origin + timedelta(days=d))) for d in sorted(days)])

    def review(
        self,
        card: CardRecord,
        rating_int: int,
        settings: AppSettings,
        review_duration_ms: int | None = None,
        now: datetime | None = None,
        prev_state_override: dict[str, Any] | None = None,
    ) -> tuple[CardRecord, dict[str, Any]]:
        """Apply FSRS-6 review and return (updated_card, prev_fsrs_state)."""
        ref = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        base_state = prev_state_override if prev_state_override is not None else card.fsrs_state
        fcard = self._to_fsrs_card(base_state)
        prev_snapshot = fcard.to_dict()

        rating = Rating(int(rating_int))
        new_fcard, _ = self._scheduler.review_card(
            fcard,
            rating,
            review_datetime=ref,
            review_duration=review_duration_ms,
        )

        card.lifecycle_state = "active"
        card.fsrs_state = new_fcard.to_dict()
        card.due_at = new_fcard.due.astimezone(timezone.utc).isoformat()
        if prev_state_override is None:
            card.reps += 1
            if rating == Rating.Again:
                card.lapses += 1

        stability = float(new_fcard.stability or 0.0)
        # Auto morphological tier progression (base form -> tier 1 -> tier 2)
        if card.card_type == "concept_recall":
            if prev_state_override is not None:
                # Only morphology uses stability. Language progression uses recall evidence.
                if rating in (Rating.Good, Rating.Easy) and stability >= 14.0:
                    card.unlocked_tier = 2
                elif rating in (Rating.Good, Rating.Easy) and (stability >= 2.2 or card.reps >= 2):
                    card.unlocked_tier = 1
                else:
                    card.unlocked_tier = 1 if stability >= 2.2 else 0
            else:
                if rating in (Rating.Good, Rating.Easy) and (stability >= 2.2 or card.reps >= 2):
                    card.unlocked_tier = max(card.unlocked_tier, 1)
                if rating in (Rating.Good, Rating.Easy) and stability >= 14.0:
                    card.unlocked_tier = max(card.unlocked_tier, 2)

        return card, prev_snapshot

    def _stability_for_interval(self, days: float) -> float:
        """Invert FSRS-6 power-law forgetting curve so R(days, S) == desired_retention."""
        try:
            decay = float(self._scheduler.parameters[20])
            if decay <= 0:
                decay = 0.1542
        except Exception:
            decay = 0.1542
        factor = (0.9 ** (-1.0 / decay)) - 1.0
        denom = (self.desired_retention ** (-1.0 / decay)) - 1.0
        if denom <= 1e-6:
            return max(1.0, round(days, 2))
        return max(1.0, round(days * (factor / denom), 2))

    def apply_manual_familiarity(
        self,
        card: CardRecord,
        settings: AppSettings,
        preset: str | None = None,
        custom_days: float | None = None,
        now: datetime | None = None,
    ) -> CardRecord:
        """User-sovereignty calibration: set intuitive familiarity preset or custom days.

        Also synchronizes morphological tiers in BOTH directions (upward & downward).
        """
        ref = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)

        if preset == "reset":
            fresh = FSRSCard()
            card.lifecycle_state = "new" if card.card_type == "concept_recall" else "active"
            card.stage = 1
            card.unlocked_tier = 0
            card.fsrs_state = fresh.to_dict()
            card.due_at = ref.isoformat()
            card.encoded_at = None
            card.encoded_after_reviews = 0
            card.buried_until = None
            card.lapses = 0
            card.reps = 0
            return card

        preset_days_map = {
            "fresh_1d": 1.0,
            "familiar_7d": 7.0,
            "known_30d": 30.0,
            "mastered_90d": float(MASTERY_DAYS),
        }
        if preset is not None and preset != "":
            if preset not in preset_days_map:
                raise ValueError(f"无效的熟练度预设档位：{preset}")
            days = preset_days_map[preset]
        elif custom_days is not None:
            val = float(custom_days)
            if val <= 0:
                raise ValueError("自定义天数必须大于 0。")
            days = max(0.5, min(3650.0, val))
        else:
            raise ValueError("必须提供有效的预设档位或自定义天数。")

        # Calibrate an FSRS Review-state card matching `days` under current desired_retention
        existing_diff = card.fsrs_state.get("difficulty") if card.fsrs_state else None
        difficulty = float(existing_diff) if existing_diff is not None else (
            3.5 if days >= 30 else (5.0 if days >= 7 else 6.0)
        )
        stability = self._stability_for_interval(days)
        due_dt = ref + timedelta(days=days)
        fcard = FSRSCard(
            state=State.Review,
            step=None,
            stability=stability,
            difficulty=difficulty,
            due=due_dt,
            last_review=ref,
        )
        card.lifecycle_state = "active"
        card.fsrs_state = fcard.to_dict()
        card.due_at = due_dt.isoformat()
        card.buried_until = None
        card.reps = max(card.reps, 1)

        # Sync morphological tiers & stage with manual mastery level (both up and down)
        if card.card_type == "concept_recall":
            if days >= 21.0:
                card.unlocked_tier = 2
                card.stage = 2 if settings.auto_stage2_enabled else 1
            elif days >= 5.0:
                card.unlocked_tier = 1
                card.stage = 1
            else:
                card.unlocked_tier = 0
                card.stage = 1
        return card


def is_stage0_cooled_down(card: CardRecord, now: datetime | None = None) -> tuple[bool, int, int]:
    """Check whether a Stage 0 encoded card meets BOTH >= 3 min AND >= 5 reviews.

    Returns (is_ready, remaining_seconds, remaining_reviews).
    """
    ref = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    encoded_at = parse_utc(card.encoded_at)
    if encoded_at is None:
        return True, 0, 0
    elapsed = (ref - encoded_at).total_seconds()
    rem_sec = max(0, int(STAGE0_COOLDOWN_SECONDS - elapsed))
    rem_rev = max(0, STAGE0_COOLDOWN_REVIEWS - int(card.encoded_after_reviews))
    return (rem_sec == 0 and rem_rev == 0), rem_sec, rem_rev


def is_card_due(card: CardRecord, now: datetime | None = None) -> bool:
    if card.lifecycle_state != "active":
        return False
    if card.buried_until == today_local_str():
        return False
    due = parse_utc(card.due_at)
    if due is None:
        return True
    ref = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    return due <= ref


def tomorrow_utc_iso(now: datetime | None = None) -> str:
    ref = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    return (ref + timedelta(days=1)).isoformat()


def should_unlock_form_drill(card: CardRecord, entry: EntryItem, supports_drill: bool) -> bool:
    """Unlock form_drill automatically once concept_recall base stability is solid."""
    if not supports_drill or card.card_type != "concept_recall":
        return False
    stability = float((card.fsrs_state or {}).get("stability") or 0.0)
    return card.unlocked_tier >= 1 and (stability >= 2.2 or card.reps >= 2)
