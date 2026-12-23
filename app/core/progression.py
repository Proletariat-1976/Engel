"""Language cues progress on observed recall, independently of FSRS intervals."""
from __future__ import annotations

import hashlib
from datetime import datetime

from app.core.usages import bridge_only, zh_only


def context_key(context):
    # Different book ids for the same sentence are not evidence of transfer.
    sentence = ' '.join(context.sentence.casefold().split()) if context else ''
    if not sentence.replace('___', '').strip():
        return None
    return hashlib.sha256(sentence.encode()).hexdigest()


def observation(card, entry, context, settings, *, mode, day, aids, exact, retry, retest):
    return dict(day=day, mode=mode, stage=card.stage, aids=sorted(aids), exact=exact,
                retry=retry, retest=retest, independent=exact and not (aids or retry or retest),
                enabled=settings.auto_stage2_enabled, has_l2=bool(entry.gloss_l2.strip()),
                zh_only=zh_only(entry), bridge_only=bridge_only(entry),
                context=context_key(context) if mode == 'cloze' else None)


def _can_progress(event):
    # Older review logs have no explicit Chinese-only policy. Keep their replay unchanged.
    return event['has_l2'] or event.get('bridge_only', False) or event.get('zh_only', False)


def qualifies_easy(before, event, *, ttfk, duration, idle, letters):
    """Only upgrade an established retrieval. Slow typing never lowers a grade."""
    return (event['independent'] and not idle and before.get('streak', 0) >= 2
            and event['day'] > before['day'] and not before.get('just_promoted')
            and (not event['enabled'] or not _can_progress(event) or event['stage'] >= 2)
            and ttfk is not None and 0 < ttfk < 2500 and duration is not None
            and ttfk <= duration <= 3000 + 650 * letters)


def advance(before, event, rating):
    """Replayable decision. Never credit retries, hints or a manual score alone."""
    day, stage = event['day'], event['stage']
    cross_day = bool(before.get('day') and day > before['day'])
    independent = event['independent'] and rating >= 3
    streak = 0
    if independent:
        streak = min(3, before.get('streak', 0) + 1) if cross_day else max(1, before.get('streak', 0))
    state = dict(day=day, stage=stage, streak=streak)
    if not event['enabled']:
        state['stage'] = 1
    elif not _can_progress(event):
        state['stage'] = min(stage, 2)
    elif (rating == 1 or (stage >= 2 and not {'zh', 'bridge'}.isdisjoint(event['aids']))
          or (stage == 3 and rating <= 2)):
        state['stage'] = max(1, stage - 1)
    elif stage == 1:
        if independent and cross_day:
            state['stage'] = 2
    elif stage == 2:
        first = before.get('example')
        if first:
            state['example'] = first
        if independent and event['context']:
            if not first:
                state['example'] = [day, event['context']]
            elif day > first[0] and first[1] != event['context']:
                state['stage'] = 3
                state.pop('example')
    state['just_promoted'] = state['stage'] > stage
    return state


def prior_state(card, log):
    """A manual calibration/reset must not count as a successful retrieval."""
    last = card.fsrs_state.get('last_review')
    if not last or not log:
        return {}
    if log.get('evidence'):
        return log['evidence']['after'] if log['reviewed_at'] == last else {}
    # Legacy commits recorded a second timestamp just after updating the card.
    # Use it as a day anchor only, never infer assistance or a success streak.
    timestamp = datetime.fromisoformat(last)
    if datetime.fromisoformat(log['reviewed_at']) >= timestamp:
        return {'day': timestamp.astimezone().date().isoformat()}
    return {}
