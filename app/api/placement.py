"""One placement controller per live profile. Reset previews never cross a profile switch."""
from __future__ import annotations

import secrets
from time import monotonic

from pydantic import BaseModel

from app.api.profiles import errors
from app.core import placement_backup
from app.core.books import LEVELS
from app.core.placement import Placement, PlacementRequest
from app.core.placement_schedule import clear_turn, set_pending
from app.plugins.registry import registry


class PlacementAudio(BaseModel):
    lang: str
    run_id: str
    question_id: str


class Relearn(BaseModel):
    lang: str
    book_id: str = ''
    level: str = ''
    token: str = ''


def register_placement(app, sessions, prepare_word):
    controller = Placement(sessions)
    db = sessions.db
    previews = {}

    @app.post('/api/placement/audio')
    def audio(req: PlacementAudio):
        with errors():
            word = controller.audio_target(req.lang, req.run_id, req.question_id)
        return prepare_word(req.lang, word)

    @app.get('/api/placement')
    def overview(lang: str, counts_only: bool = False):
        with errors():
            return controller.overview(lang, counts_only)

    @app.post('/api/placement')
    def placement(req: PlacementRequest):
        with errors():
            return controller.command(req)

    @app.post('/api/placement/reset')
    def reset(req: Relearn):
        with errors(), sessions._command() as conn:
            if (not registry.has(req.lang) or bool(req.level) == bool(req.book_id)
                    or (req.level and req.level not in LEVELS[:-1])):
                raise ValueError('请选择当前语种的一本主动词书或一个级别')
            rows = conn.execute('''SELECT DISTINCT c.card_id, c.updated_at FROM cards c
                JOIN book_entries m USING(entry_source,entry_id) JOIN books b ON b.id=m.book_id
                LEFT JOIN placement_pending p ON p.card_id=c.card_id
                WHERE c.lang=? AND b.lang=c.lang AND b.study_mode='recall' AND b.uninstalled=0
                AND c.card_type='concept_recall' AND c.lifecycle_state!='suspended'
                AND (c.lifecycle_state!='new' OR p.card_id IS NOT NULL)
                AND (b.id=? OR (?!='' AND m.level=?)) ORDER BY c.card_id''',
                (req.lang, req.book_id, req.level, req.level)).fetchall()
            scope = (req.lang, req.book_id, req.level, [tuple(row) for row in rows])
            if not req.token:
                token = secrets.token_urlsafe(24)
                previews.clear()
                previews[token] = (scope, monotonic() + 300)
                return dict(count=len(rows), token=token if rows else '')
            before, expires = previews.pop(req.token, (None, 0))
            if before != scope or monotonic() > expires or not rows:
                raise ValueError('确认已过期或进度已变化，请重新查看影响范围')
            placement_backup.snapshot(db, 'reset')
            cfg = db.get_settings()
            engine = sessions._fsrs(cfg)
            for cid, _ in rows:
                card = db.get_card(cid)
                engine.apply_manual_familiarity(card, cfg, preset='reset')
                card.last_context_id = None
                clear_turn(sessions, conn, cid)
                set_pending(conn, cid, None)
                db.update_card(card)
            return dict(count=len(rows))
