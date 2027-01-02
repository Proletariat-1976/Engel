"""FastAPI local HTTP server with startup token auth and static frontend serving."""

from __future__ import annotations

import logging
import os
import secrets
import sqlite3
import sys
import threading
from pathlib import Path
from typing import Any, Literal

from fastapi import BackgroundTasks, FastAPI, HTTPException, Request, Query
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app import __version__
from app.audio.manager import AudioManager
from app.core.database import DatabaseManager
from app.core.importer import build_ai_batch_prompt
from app.api.catalog import register_catalog
from app.api.components import register_components
from app.api.placement import register_placement
from app.core.models import AppSettings, EntrySource, EntryType, QuoteCategoryFilter, StudyFilter, StudyMode
from app.core.quotes import load_quotes, pick_random_quote
from app.core.scheduler import FSRSEngine, format_interval_human
from app.core.progression import prior_state
from app.core.practice import Practice, PracticeRequest, PracticeAction, PracticeAudioReq, PracticeRef
from app.core.session import SessionManager
from app.core.training import recent_recall
from app.core.learning_audit import audit_database, format_report
from app.core.maintenance import prune_backups, storage_status, vacuum_databases
from app.core.usages import bridge_gloss
from app.paths import FRONTEND_DIR
from app.plugins.registry import registry


# ------------------------------------------------------------------
# Request schemas
# ------------------------------------------------------------------


class Stage0CompleteReq(BaseModel):
    card_id: str


class HintReq(BaseModel):
    question_id: str | None = None
    chinese: bool = False
    bridge: bool = False
    card_id: str
    context_id: str | None = None
    mode: str = "cloze"
    next_hint_level: int = 1
    is_retest: bool = False
    retest_reason: str | None = None


class SubmitReq(BaseModel):
    question_id: str = Field(min_length=1,max_length=64)
    submission_id: str = Field(min_length=1,max_length=64)
    used_audio: bool = False
    used_chinese: bool = False
    used_text: bool = False
    pasted: bool = False
    card_id: str
    context_id: str | None = None
    mode: str = "cloze"
    user_answers: list[str] = Field(default_factory=list)
    hint_level: int = Field(default=0,ge=0,le=2)
    ttfk_ms: int | None = None
    active_duration_ms: int | None = None
    was_idle: bool = False
    attempt_number: int = 1
    is_retest: bool = False
    retest_reason: str | None = None
    reveal: bool = False


class AidReq(BaseModel):
    card_id: str
    question_id: str = Field(min_length=1,max_length=64)
    aid: str


class OverrideReq(BaseModel):
    log_id: str
    new_rating: int


class SuspendReq(BaseModel):
    suspended: bool


class FamiliarityReq(BaseModel):
    preset: str | None = None
    custom_days: float | None = None


class ContextInput(BaseModel):
    sentence: str
    target_form: str = ''
    blank_answers: list[str] = Field(default_factory=list)
    inflection_tier: int = 0
    tense_hint: str | None = None
    translation_zh: str = ""
    translation_en: str = ""
    collocation_hint: str = ""
    valid_synonyms: list[str] = Field(default_factory=list)
    synonym_notes: dict[str, str] = Field(default_factory=dict)
    difficulty: int = 1
    usage_id: str = ''
    subgroup_id: str = ''


class ExtraContextInput(ContextInput):
    book_id: str | None = None


class CreateEntryReq(BaseModel):
    book_id: str | None = None
    lang: str
    entry_type: EntryType = "word_sense"
    headword: str
    sense_key: str = "custom"
    pos: str = ""
    root_entry_id: str | None = None
    cefr_level: str = ""
    ipa: str = ""
    gloss_zh: str = ""
    gloss_l2: str = ""
    etymology_note: str = ""
    cognates: list[str] = Field(default_factory=list)
    morphology: dict[str, Any] = Field(default_factory=dict)
    extra_fields: dict[str, Any] = Field(default_factory=dict)
    contexts: list[ContextInput] = Field(default_factory=list)
    skip_stage0: bool = False


class SynonymAddReq(BaseModel):
    context_id: str
    synonym: str


class AudioPrepareReq(BaseModel):
    lang: str
    text: str
    kind: str = "sentence"
    local_only: bool = False


class AudioDownloadReq(BaseModel):
    lang: str


class AudioCacheClearReq(BaseModel):
    keep_human: bool = True


class BookPrewarmReq(BaseModel):
    book_id: str


class AudioCardCueReq(BaseModel):
    card_id: str
    context_id: str | None = None
    target: str = "word"  # "word" | "sentence"
    form_index: int | None = Field(default=None, ge=0, strict=True)


class ImportPromptReq(BaseModel):
    lang: str = "de"  # strictly single installed plugin code (e.g. "de" | "en")
    words_text: str = ""


class BookInput(BaseModel):
    lang: str
    title: str
    id: str | None = None
    enabled: bool = True
    level: str = ''
    study_mode: StudyMode | None = None


class BookSelection(BaseModel):
    lang: str
    ids: list[str] = Field(min_length=1)


class BookScope(BaseModel):
    lang: str
    changes: dict[str, bool] = Field(min_length=1)


class PersonalEdit(BaseModel):
    fields: dict[str, str] = Field(default_factory=dict)
    translations: dict[str, str] = Field(default_factory=dict)


class RecognitionTurn(BaseModel):
    card_id: str
    question_id: str = Field(min_length=1,max_length=64)


class RecognitionAction(RecognitionTurn):
    action: Literal['flip','example']


class RecognitionRating(RecognitionTurn):
    submission_id: str = Field(min_length=1,max_length=64)
    rating: int = Field(strict=True,ge=1,le=4)


class MemberInput(BaseModel):
    entry_source: EntrySource
    entry_id: str
    include: bool


class QuotePreferencePatch(BaseModel):
    quote_category: QuoteCategoryFilter | None = None
    pinned_quote_id: str | None = None


class BackupPruneReq(BaseModel):
    scope: Literal["profile", "shared"] = "profile"
    keep_latest: int = Field(default=2, ge=1, le=50)


# ------------------------------------------------------------------
# App factory
# ------------------------------------------------------------------


def create_app(
    db: DatabaseManager | None = None,
    session_token: str | None = None,
    frontend_dir: Path | None = None,
    audio_manager: AudioManager | None = None,
) -> FastAPI:
    from app.api.profiles import desktop_app
    return desktop_app(_profile_app,db,session_token,frontend_dir,audio_manager)


def _profile_app(db,session_token,frontend_dir,audio_manager) -> FastAPI:
    from app.startup_trace import record_startup
    record_startup("profile initialization begin")
    database = db or DatabaseManager()
    database.init_all()
    record_startup("database and relation index initialized")
    sessions = SessionManager(database)
    practice = Practice(database)
    audio = audio_manager or AudioManager()
    token = session_token or secrets.token_urlsafe(24)
    fe_dir = frontend_dir or FRONTEND_DIR

    app = FastAPI(title="Engel", version=__version__)
    app.state.db = database
    app.state.sessions = sessions
    app.state.audio = audio
    app.state.token = token

    @app.middleware("http")
    async def token_auth_middleware(request: Request, call_next):
        path = request.url.path
        if path.startswith("/api/") and path != "/api/health":
            req_token = request.headers.get("X-Engel-Token")
            if not req_token and path.startswith("/api/audio/stream/"):
                req_token = request.query_params.get("t")
            token_ok = False
            if req_token:
                try:
                    token_ok = secrets.compare_digest(
                        req_token.encode("utf-8"), token.encode("utf-8")
                    )
                except Exception:
                    token_ok = False
            if not token_ok:
                return JSONResponse(
                    status_code=403,
                    content={"detail": "无效的本地会话令牌（X-Engel-Token）"},
                )
        return await call_next(request)

    # ------------------------------------------------------------------
    # Health & Cover
    # ------------------------------------------------------------------

    @app.get("/api/health")
    def health() -> dict[str, Any]:
        return {"status": "ok", "app": "Engel", "version": __version__}

    @app.get("/api/ready", include_in_schema=False)
    async def ready() -> dict[str, str]:
        # The profile is initialized before serving. Verify HTTP and the startup
        # token without probing audio, touching the database or using a worker.
        return {"status": "ready"}

    def _pick_single_lang(lang: str | None = None, langs: str | None = None) -> str:
        settings = database.get_settings()
        if lang and registry.has(lang.strip()):
            return lang.strip()
        if langs:
            for item in langs.split(","):
                code = item.strip()
                if code and registry.has(code):
                    return code
        if settings.current_lang and registry.has(settings.current_lang):
            return settings.current_lang
        return registry.default_code()

    @app.get("/api/cover")
    def get_cover(lang: str | None = None, langs: str | None = None) -> dict[str, Any]:
        settings = database.get_settings()
        active_lang = _pick_single_lang(lang, langs)
        quotes = load_quotes()
        pinned = next((q for q in quotes if q.id == settings.pinned_quote_id), None)
        quote = pinned or pick_random_quote(category=settings.quote_category, quotes=quotes)
        summary = sessions.get_queue_summary(lang=active_lang)
        plugins_list = registry.list_plugins()
        counts = {p['code']:database.count_entries_by_lang(str(p['code'])) for p in plugins_list}
        _, scope_count = database.library_page(lang=active_lang, limit=0, study_only=True, include_suspended=False)

        return {
            "app_name": "Engel",
            "profile": next(p for p in app.state.profiles.list() if p['id']==app.state.profile_id),
            "version": __version__,
            "current_lang": active_lang,
            "quote": quote.model_dump(),
            "quotes": [q.model_dump() for q in quotes],
            "quote_categories": sorted({q.category for q in quotes}),
            "single_quote": len(quotes) == 1,
            "queue_summary": summary,
            "total_entries": counts[active_lang],
            "scope_count": scope_count,
            "reading": database.reading_progress(active_lang),
            "all_total_entries": sum(counts.values()),
            "plugins": plugins_list,
            "audio_status": audio.get_status(),
            "settings_summary": {
                "theme": settings.theme,
                "current_lang": active_lang,
                "active_langs": [active_lang],
                "quote_category": settings.quote_category,
                "pinned_quote_id": pinned.id if pinned else None,
                "german_ascii_grading": settings.german_ascii_grading,
                "idle_timeout_sec": settings.idle_timeout_sec,
                "audio_autoplay": settings.audio_autoplay,
                "audio_speed": settings.audio_speed,
                "sfx_enabled": settings.sfx_enabled,
            },
        }

    @app.get("/api/quote/next")
    def next_quote(exclude_id: str | None = None) -> dict[str, Any]:
        settings = database.get_settings()
        quote = pick_random_quote(category=settings.quote_category, exclude_id=exclude_id)
        return {"quote": quote.model_dump()}

    @app.patch("/api/quote/preferences")
    def update_quote_preferences(patch: QuotePreferencePatch) -> dict[str, Any]:
        changes = patch.model_dump(exclude_unset=True)
        if patch.quote_category is None:
            changes.pop('quote_category', None)
        if patch.pinned_quote_id is not None and not any(q.id == patch.pinned_quote_id for q in load_quotes()):
            raise HTTPException(status_code=404, detail="这条语录已不在目录中")
        if changes:
            database.save_setting_values(changes)
        settings = database.get_settings()
        return {"quote_category": settings.quote_category, "pinned_quote_id": settings.pinned_quote_id}

    # ------------------------------------------------------------------
    # Study Session Flow
    # ------------------------------------------------------------------

    # Latest request wins even if older forecasts finish out of order. No database
    # queries or model work run under this lock on the foreground path.
    forecast_lock = threading.Lock()
    forecast_id = None

    def forecast_speech(ticket, result, active_lang, study_filter):
        try:
            if ticket is not forecast_id or not audio.capabilities()['kokoro']:
                return
            settings = database.get_settings()
            if settings.audio_engine_for(active_lang) not in ('auto', 'kokoro'):
                return
            warm = []
            if result.get('status') == 'item' and audio.is_model_installed(active_lang):
                warm = sessions.audio_lookahead(result, settings, study_filter)
            with app.state.profiles.lock:
                if not app.state.is_current():
                    return
                with forecast_lock:
                    if ticket is forecast_id:
                        # An empty window clears only session work, not book imports.
                        audio.prefetch_queue_items(warm, settings)
        except Exception as exc:
            # Optional audio must not drop an issued question or log its answers.
            logging.getLogger(__name__).warning('Audio prefetch skipped: %s', type(exc).__name__)

    @app.get("/api/session/next")
    def session_next(
        background_tasks: BackgroundTasks,
        lang: str | None = None,
        langs: str | None = None,
        force_cooldown_bypass: bool = False,
        study_filter: StudyFilter = 'all',
    ) -> dict[str, Any]:
        nonlocal forecast_id
        with forecast_lock:
            forecast_id = ticket = object()
        active_lang = _pick_single_lang(lang, langs)
        res = sessions.next_item(lang=active_lang, force_cooldown_bypass=force_cooldown_bypass, study_filter=study_filter)
        background_tasks.add_task(forecast_speech, ticket, res, active_lang, study_filter)
        return res

    @app.post("/api/session/stage0/complete")
    def stage0_complete(req: Stage0CompleteReq) -> dict[str, Any]:
        try:
            return sessions.complete_stage0(req.card_id)
        except ValueError as exc:
            status = 400 if "盲测" in str(exc) else 404
            raise HTTPException(status_code=status, detail=str(exc)) from exc

    @app.get("/api/session/stage0/card/{card_id}")
    def stage0_card_preview(card_id: str) -> dict[str, Any]:
        try:
            return sessions.get_stage0_card_preview(card_id)
        except ValueError as exc:
            status = 400 if "盲测" in str(exc) else 404
            raise HTTPException(status_code=status, detail=str(exc)) from exc

    @app.post("/api/session/hint")
    def session_hint(req: HintReq) -> dict[str, Any]:
        try:
            return sessions.request_hint(**req.model_dump())
        except ValueError as exc:
            status = 400 if "盲测" in str(exc) else 404
            raise HTTPException(status_code=status, detail=str(exc)) from exc

    @app.post('/api/session/aid')
    def session_aid(req: AidReq):
        try:
            return sessions.mark_aid(**req.model_dump())
        except ValueError as exc:
            raise HTTPException(400,str(exc)) from exc

    @app.post("/api/session/submit")
    def session_submit(req: SubmitReq) -> dict[str, Any]:
        try:
            return sessions.submit_answer(**req.model_dump())
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get('/api/session/queue')
    def session_queue(lang: str | None = None, study_filter: StudyFilter = 'all'):
        return sessions.get_queue_summary(lang=_pick_single_lang(lang, None), study_filter=study_filter)

    @app.post('/api/session/recognition/action')
    def recognition_action(req: RecognitionAction):
        try:
            return sessions.recognition_action(**req.model_dump())
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.post('/api/session/recognition/submit')
    def recognition_submit(req: RecognitionRating):
        try:
            return sessions.submit_recognition(**req.model_dump())
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.get('/api/practice/filters')
    def practice_filters(lang: str):
        if not registry.has(lang):
            raise HTTPException(400, '未安装该语种')
        return practice.mistake_summary(lang)

    @app.post('/api/practice/start')
    def start_practice(req: PracticeRequest):
        if not registry.has(req.lang):
            raise HTTPException(400, '未安装该语种')
        try:
            return practice.start(req)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.post('/api/practice/action')
    def practice_action(req: PracticeAction):
        try:
            return practice.action(req)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.post("/api/review/override")
    def review_override(req: OverrideReq) -> dict[str, Any]:
        try:
            return sessions.override_review_rating(req.log_id, req.new_rating)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    # ------------------------------------------------------------------
    # User Sovereignty Controls
    # ------------------------------------------------------------------

    @app.get('/api/cards/{card_id}/forecast')
    def recall_forecast(card_id: str):
        card = database.get_card(card_id)
        if not card or card.card_type != 'concept_recall':
            raise HTTPException(404, '找不到概念回忆卡')
        engine = FSRSEngine(database.get_settings().desired_retention)
        progress = prior_state(card, database.get_latest_review_log_for_card(card_id))
        return {'forecast': engine.recall_forecast(card), 'has_example': bool(progress.get('example'))}

    @app.post("/api/cards/{card_id}/suspend")
    def card_suspend(card_id: str, req: SuspendReq) -> dict[str, Any]:
        try:
            return sessions.set_card_suspended(card_id, req.suspended)
        except ValueError as exc:
            status = 400 if "盲测" in str(exc) else 404
            raise HTTPException(status_code=status, detail=str(exc)) from exc

    @app.post("/api/cards/{card_id}/familiarity")
    def card_familiarity(card_id: str, req: FamiliarityReq) -> dict[str, Any]:
        try:
            return sessions.set_card_familiarity(
                card_id=card_id,
                preset=req.preset,
                custom_days=req.custom_days,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    # ------------------------------------------------------------------
    # Entries, Quick Capture, Extra Contexts & Synonyms
    # ------------------------------------------------------------------

    @app.get('/api/books')
    def books(lang: str):
        if not registry.has(lang):
            raise HTTPException(400, '未安装该语种')
        return database.book_catalog(lang)

    @app.post('/api/books')
    def save_book(req: BookInput):
        if not registry.has(req.lang):
            raise HTTPException(400, '未安装该语种')
        try:
            return {'id':database.save_book(req.lang,req.title,req.id,req.enabled,req.level,req.study_mode)}
        except sqlite3.IntegrityError as exc:
            raise HTTPException(400, '该语种已经有同名词书') from exc
        except ValueError as exc:
            raise HTTPException(400,str(exc)) from exc

    @app.patch('/api/books/scope')
    def update_book_scope(req: BookScope):
        if not registry.has(req.lang):
            raise HTTPException(400, '未安装该语种')
        try:
            database.update_book_scope(req.lang, req.changes)
            return {'ok': True}
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.post('/api/books/remove')
    def remove_books(req: BookSelection):
        try:
            database.delete_books(req.ids, lang=req.lang)
            return {'ok': True}
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.patch('/api/entries/personal/{entry_id}')
    def edit_personal(entry_id: str, req: PersonalEdit):
        try:
            return database.edit_personal(entry_id, req.fields, req.translations).model_dump()
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.delete('/api/books/{book_id}')
    def remove_book(book_id: str):
        try:
            database.delete_book(book_id)
            return {'ok':True}
        except ValueError as exc:
            raise HTTPException(400,str(exc)) from exc

    @app.put('/api/books/{book_id}/member')
    def update_member(book_id: str, req: MemberInput):
        try:
            database.set_membership(book_id,req.entry_source,req.entry_id,req.include)
            return {'ok':True}
        except ValueError as exc:
            raise HTTPException(400,str(exc)) from exc

    @app.get('/api/lookup')
    def lookup_selection(lang: str, text: str = Query(max_length=80), question_id: str = '',
                         round_id: str = '', index: int = Query(0, ge=0, lt=50), detail: bool = False):
        from app.core.lookup import lookup, study_guard
        if not registry.has(lang):
            raise HTTPException(400, '未安装该语种')
        try:
            hidden = (practice.lookup_guard(PracticeRef(round_id=round_id, index=index), lang)
                      if round_id else study_guard(sessions, lang, question_id))
            return lookup(database, lang, text, hidden, detail)
        except ValueError as exc:
            raise HTTPException(400, '本次划词不可用') from exc

    @app.get("/api/entries")
    def list_entries(
        lang: str | None = None,
        q: str | None = None,
        include_suspended: bool = True, book_id: str = '', level: str = '',
        offset: int = Query(0,ge=0), limit: int = Query(50,ge=1,le=200), lemma_uid: str = '',
        sense_uid: str = '', installed_only: bool = False,
    ) -> dict[str, Any]:
        rows, total = database.library_page(lang,q or '',include_suspended,book_id,level,offset,limit,
                                            lemma_uid=lemma_uid,sense_uid=sense_uid,installed_only=installed_only,
                                            study_only=bool(sense_uid) and not installed_only)
        non_active_labels = {
            "new": "未开始",
            "encoded_pending_first_test": "待首测",
            "suspended": "已封存",
        }
        prefs = database.get_settings()
        for row in rows:
            for c in row["cards"]:
                if c['card_type'] == 'concept_recall':
                    c['auto_stage2'] = prefs.auto_stage2_enabled
                    c['bare_enabled'] = prefs.bare_cue_enabled and prefs.bare_cue_probability > 0
                c["next_due_human"] = (
                    format_interval_human(c.get("due_at"))
                    if c["lifecycle_state"] == "active"
                    else non_active_labels.get(c["lifecycle_state"], "—")
                )
        return {"items": rows, "total": total, "offset":offset, "limit":limit}

    @app.get('/api/entries/{entry_source}/{entry_id}/relations')
    def entry_relations(entry_source: EntrySource, entry_id: str, usage_id: str = '', dictionary: bool = False):
        entry=database.get_entry(entry_source,entry_id)
        if not entry:
            raise HTTPException(404,'词条不存在')
        notes = database.display_notes(entry, usage_id, dictionary=dictionary)
        return {'groups':notes.pop('relation_groups'), **notes}

    @app.get('/api/roots')
    def roots(lang: str = 'en', q: str = '', branch: str = '', status: str = '',
              progress: str = '', size: str = '', installed_only: bool = False,
              offset: int = Query(0, ge=0), limit: int = Query(100, ge=1, le=2000)):
        if not registry.has(lang):
            raise HTTPException(400, '未安装该语种')
        return database.roots.list_roots(lang, q, branch, status, limit, offset, progress, size, installed_only)

    @app.get('/api/roots/entry/{sense_uid:path}')
    def entry_roots(sense_uid: str, lang: str = 'en', usage_id: str = ''):
        entry = database.find_by_sense_uid(lang, sense_uid)
        if not entry:
            raise HTTPException(404, '词条不存在')
        return database.roots.for_entry(entry.sense_uid, lang, usage_id)

    @app.get('/api/roots/{root_id:path}')
    def root_family(root_id: str, lang: str = 'en'):
        item = database.roots.family(root_id, lang)
        if item is None:
            raise HTTPException(404, '词根不存在')
        return item

    @app.patch('/api/entries/custom/{entry_id}')
    def revise_entry(entry_id: str, patch: dict):
        try:
            return database.revise_entry(entry_id,patch).model_dump()
        except ValueError as exc:
            raise HTTPException(400,str(exc)) from exc

    @app.patch('/api/contexts/{context_id}')
    def revise_context(context_id: str, patch: dict):
        try:
            return database.revise_context(context_id,patch).model_dump()
        except ValueError as exc:
            raise HTTPException(400,str(exc)) from exc

    @app.patch('/api/relations/{cluster_id}')
    def revise_group(cluster_id: str, patch: dict):
        try:
            return database.relations.revise(cluster_id,patch)
        except ValueError as exc:
            raise HTTPException(400,str(exc)) from exc

    @app.get('/api/relations/pending-locks')
    def pending_locks():
        return {'items':database.relations.pending_locks()}

    @app.post("/api/entries")
    def create_entry(req: CreateEntryReq) -> dict[str, Any]:
        if not registry.has(req.lang):
            raise HTTPException(status_code=400, detail=f"暂不支持语种：{req.lang}")
        if not req.headword.strip() or not bridge_gloss(req):
            raise HTTPException(status_code=400, detail="词目与桥接释义不能为空")
        payload = req.model_dump(exclude_unset=True)
        skip = payload.pop("skip_stage0", False)
        try:
            entry, card, reused = database.capture_entry(payload,req.book_id,skip)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {
            "ok": True,
            "entry": entry.model_dump(),
            "card": card.model_dump(),
            "reused": reused,
        }

    @app.delete("/api/entries/{entry_id}")
    def delete_entry(entry_id: str) -> dict[str, Any]:
        card_ids = database.get_card_ids_for_custom_entry(entry_id)
        try:
            ok = database.delete_custom_entry(entry_id)
        except ValueError as exc:
            raise HTTPException(400,str(exc)) from exc
        if not ok:
            raise HTTPException(status_code=404, detail="未找到该自定义词条（内置种子词请使用封存踢出队列）")
        sessions.purge_card_ids(card_ids)
        return {"ok": True, "deleted_id": entry_id}

    @app.post("/api/entries/{entry_source}/{entry_id}/contexts")
    def add_context(
        entry_source: EntrySource,
        entry_id: str,
        req: ExtraContextInput,
    ) -> dict[str, Any]:
        entry = database.get_entry(entry_source, entry_id)
        if entry is None:
            raise HTTPException(status_code=404, detail="词条不存在")
        try:
            ctx = database.add_extra_context(entry_source, entry_id, req.model_dump(exclude_unset=True), book_id=req.book_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"ok": True, "context": ctx.model_dump()}

    @app.post("/api/synonyms")
    def add_synonym(req: SynonymAddReq) -> dict[str, Any]:
        if not req.synonym.strip():
            raise HTTPException(status_code=400, detail="近义词不能为空")
        if not database.context_exists(req.context_id):
            raise HTTPException(status_code=404, detail="目标例句不存在")
        database.add_synonym_whitelist(req.context_id, req.synonym, source="user")
        return {"ok": True}

    # ------------------------------------------------------------------
    # Zero-API-Key Batch Prompt & .txt / JSON Importer
    # ------------------------------------------------------------------

    @app.post("/api/import/prompt")
    def import_prompt(req: ImportPromptReq) -> dict[str, Any]:
        try:
            return {
                "prompt": build_ai_batch_prompt(lang=req.lang, words_text=req.words_text),
            }
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    register_catalog(app, database, audio)
    register_components(app, database, audio)

    # ------------------------------------------------------------------
    # Settings, Stats, Backup & Phase 2 Audio Stub
    # ------------------------------------------------------------------

    @app.get("/api/settings")
    def get_settings() -> dict[str, Any]:
        return database.get_settings().model_dump()

    @app.put("/api/settings")
    def update_settings(new_settings: AppSettings) -> dict[str, Any]:
        nonlocal forecast_id
        if new_settings.current_lang and not registry.has(new_settings.current_lang):
            raise HTTPException(status_code=400, detail=f"未安装该语种插件：{new_settings.current_lang}")
        # Only the dedicated cover action may change the pin. In-flight general
        # settings requests (theme, language, sound, etc.) must not overwrite it.
        database.save_setting_values(new_settings.model_dump(exclude={'pinned_quote_id'}))
        with forecast_lock:
            forecast_id = None
            audio.cancel_pending()
        return database.get_settings().model_dump()

    @app.get("/api/stats/summary")
    def stats_summary(lang: str | None = None) -> dict[str, Any]:
        active_lang = _pick_single_lang(lang, None)
        return {
            "lang": active_lang,
            "queue_summary": sessions.get_queue_summary(lang=active_lang),
            "error_tags": database.get_error_tag_stats(lang=active_lang),
            "recall": recent_recall(database,active_lang),
        }

    @app.get("/api/stats/audit")
    def stats_audit(lang: str | None = None, days: int = 30) -> dict[str, Any]:
        if days < 1 or days > 365:
            raise HTTPException(status_code=400, detail="days 需在 1–365 之间")
        target_lang = "all" if lang == "all" else _pick_single_lang(lang, None)
        profile_meta = {"id": "current", "name": "当前档案", "kind": "unknown"}
        profiles = getattr(app.state, "profiles", None)
        profile_id = getattr(app.state, "profile_id", None)
        if profiles is not None and profile_id is not None:
            try:
                profile_meta = next(
                    (p for p in profiles.list() if p["id"] == profile_id),
                    profile_meta,
                )
            except Exception:
                pass
        report = audit_database(database, profile_meta=profile_meta, lang=target_lang, days=days)
        return {**report, "markdown": format_report(report)}

    @app.get("/api/backup/export")
    def export_backup() -> dict[str, Any]:
        return database.export_user_backup()

    def prepare_speech(
        lang: str,
        text: str,
        kind: str,
        *,
        local_only: bool = False,
        allow_system_fallback: bool = False,
    ) -> dict[str, Any]:
        try:
            settings = database.get_settings()
            if local_only:
                # Scrolling through the index must not send the visible vocabulary online.
                settings = settings.model_copy(update={'wikimedia_enabled': False})
            try:
                res = audio.prepare_audio(
                    lang=lang,
                    text=text,
                    kind=kind,
                    settings=settings,
                    allow_system_fallback=allow_system_fallback,
                )
            except TypeError:
                # Backward compatibility for simple test doubles without allow_system_fallback.
                res = audio.prepare_audio(lang=lang, text=text, kind=kind, settings=settings)
            if res.get("source") == "system":
                return res
            res["url"] = f"/api/audio/stream/{res['lang']}/{res['filename']}?t={token}"
            return res
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail='朗读请求无效') from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=503, detail='本地语音合成失败，请检查语音组件与模型') from exc

    @app.post("/api/audio/prepare")
    def audio_prepare(req: AudioPrepareReq) -> dict[str, Any]:
        return prepare_speech(
            req.lang,
            req.text,
            req.kind if req.kind in ('word', 'sentence') else 'sentence',
            local_only=req.local_only,
            allow_system_fallback=not req.local_only,
        )

    register_placement(app, sessions, lambda lang, word: prepare_speech(
        lang, word, 'word', allow_system_fallback=True))

    @app.post('/api/practice/audio')
    def practice_audio(req: PracticeAudioReq):
        try:
            lang, word = practice.audio_target(req)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        return prepare_speech(lang, word, 'word', allow_system_fallback=True)

    @app.post("/api/audio/card-cue")
    def audio_card_cue(req: AudioCardCueReq) -> dict[str, Any]:
        """Zero-spoiler server-side audio cue lookup for an active card."""
        card = database.get_card(req.card_id)
        if card is None:
            raise HTTPException(status_code=404, detail="卡片不存在")
        entry = database.get_entry(card.entry_source, card.entry_id)
        if entry is None:
            raise HTTPException(status_code=404, detail="词条不存在")
        if req.form_index is not None:
            if card.card_type != 'form_drill' or req.target != 'word':
                raise HTTPException(400, '当前题目不支持按词形听音')
            try:
                text = registry.get(entry.lang).form_drill_speech(entry, req.form_index)
            except ValueError as exc:
                raise HTTPException(400, str(exc)) from exc
            kind = 'word'
        elif req.target == "sentence" and req.context_id:
            ctx = next((c for c in entry.contexts if c.id == req.context_id), None)
            from app.core import holdouts
            if req.context_id.startswith(holdouts.PREFIX):
                ctx = holdouts.lookup(database, card, database.study_entry(card.entry_source, card.entry_id),
                                      resume_id=req.context_id)
            if ctx is not None:
                filled = ctx.sentence
                for ans in ctx.blank_answers or [ctx.target_form]:
                    filled = filled.replace("___", ans, 1)
                text = filled
                kind = "sentence"
            else:
                text = entry.headword
                kind = "word"
        else:
            text = entry.headword
            kind = "word"
        return prepare_speech(entry.lang, text, kind, allow_system_fallback=True)

    @app.get("/api/audio/stream/{lang}/{filename}")
    def audio_stream(lang: str, filename: str, request: Request) -> Response:
        """Serve cached audio with RFC 9110 HTTP Range support for WebView2 seeking/replay."""
        try:
            path, media_type = audio.resolve_cache_file(lang, filename)
        except (ValueError, FileNotFoundError) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

        data = path.read_bytes()
        total = len(data)
        range_header = request.headers.get("range")
        if range_header and range_header.startswith("bytes="):
            if total == 0:
                return Response(
                    status_code=416,
                    headers={"Content-Range": "bytes */0", "Accept-Ranges": "bytes"},
                )
            spec = range_header[6:].split(",")[0].strip()
            if "-" not in spec:
                return Response(
                    status_code=416,
                    headers={"Content-Range": f"bytes */{total}", "Accept-Ranges": "bytes"},
                )
            start_s, _, end_s = spec.partition("-")
            try:
                if not start_s and end_s:
                    # Suffix byte range: bytes=-N -> last N bytes
                    suffix_len = int(end_s)
                    if suffix_len <= 0:
                        return Response(
                            status_code=416,
                            headers={"Content-Range": f"bytes */{total}", "Accept-Ranges": "bytes"},
                        )
                    start = max(0, total - suffix_len)
                    end = total - 1
                elif start_s:
                    start = int(start_s)
                    end = int(end_s) if end_s else total - 1
                else:
                    return Response(
                        status_code=416,
                        headers={"Content-Range": f"bytes */{total}", "Accept-Ranges": "bytes"},
                    )
            except ValueError:
                return Response(
                    status_code=416,
                    headers={"Content-Range": f"bytes */{total}", "Accept-Ranges": "bytes"},
                )
            if start < 0 or start >= total or end < start:
                return Response(
                    status_code=416,
                    headers={"Content-Range": f"bytes */{total}", "Accept-Ranges": "bytes"},
                )
            end = min(end, total - 1)
            chunk = data[start : end + 1]
            return Response(
                content=chunk,
                status_code=206,
                media_type=media_type,
                headers={
                    "Content-Range": f"bytes {start}-{end}/{total}",
                    "Accept-Ranges": "bytes",
                    "Content-Length": str(len(chunk)),
                    "Cache-Control": "private, max-age=86400",
                },
            )
        return Response(
            content=data,
            status_code=200,
            media_type=media_type,
            headers={
                "Accept-Ranges": "bytes",
                "Content-Length": str(total),
                "Cache-Control": "private, max-age=86400",
            },
        )

    @app.get("/api/audio/status")
    def audio_status() -> dict[str, Any]:
        return audio.get_status()

    @app.post("/api/audio/cache/clear")
    def audio_cache_clear(req: AudioCacheClearReq) -> dict[str, Any]:
        return audio.clear_cache(keep_human=req.keep_human)

    @app.get("/api/maintenance/storage")
    def maintenance_storage() -> dict[str, Any]:
        return storage_status(database)

    @app.post("/api/maintenance/backups/prune")
    def maintenance_backups_prune(req: BackupPruneReq) -> dict[str, Any]:
        try:
            return prune_backups(database, scope=req.scope, keep_latest=req.keep_latest)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except OSError as exc:
            raise HTTPException(status_code=409, detail=f"清理旧快照失败：{exc}") from exc

    @app.post("/api/maintenance/vacuum")
    def maintenance_vacuum() -> dict[str, Any]:
        try:
            return vacuum_databases(database)
        except (RuntimeError, sqlite3.Error, OSError) as exc:
            raise HTTPException(status_code=409, detail=f"整理数据库失败：{exc}") from exc

    @app.post("/api/audio/breaker/reset")
    def audio_breaker_reset() -> dict[str, Any]:
        return {"ok": True, "circuit_breaker": audio.reset_circuit_breaker()}

    @app.post("/api/audio/models/download")
    def audio_download_model(req: AudioDownloadReq) -> dict[str, Any]:
        settings = database.get_settings()
        try:
            prof = registry.get(req.lang).audio_profile()
            vid = str(prof["kokoro_voice"])
            audio.download_voice_model(req.lang, proxy_url=settings.proxy_url)
            return {"ok": True, "voice_id": vid, "status": audio.get_status()}
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/audio/prewarm/books")
    def audio_prewarm_books(lang: str | None = None) -> dict[str, Any]:
        from app.core import catalog as cat_mod
        active_lang = _pick_single_lang(lang, None)
        settings = database.get_settings()
        books = database.book_catalog(active_lang).get("books", [])
        items = []
        for b in books:
            try:
                _meta, entries = cat_mod.export_data(database, b["id"])
                words = [str(e.get("headword") or "") for e in entries]
            except (ValueError, KeyError, sqlite3.Error):
                continue
            est = audio.estimate_book_audio(active_lang, words, settings)
            items.append({
                "id": b["id"],
                "title": b["title"],
                "lang": active_lang,
                "study_mode": b.get("study_mode", "recall"),
                **est,
            })
        return {"lang": active_lang, "books": items, "job": audio.get_book_prewarm_status()}

    @app.post("/api/audio/prewarm/start")
    def audio_prewarm_start(req: BookPrewarmReq) -> dict[str, Any]:
        from app.core import catalog as cat_mod
        settings = database.get_settings()
        try:
            meta, entries = cat_mod.export_data(database, req.book_id)
            words = [str(e.get("headword") or "") for e in entries]
            job = audio.start_book_prewarm(req.book_id, meta["title"], meta["lang"], words, settings)
            return {"ok": True, "job": job}
        except (ValueError, RuntimeError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/audio/prewarm/pause")
    def audio_prewarm_pause() -> dict[str, Any]:
        return {"ok": True, "job": audio.pause_book_prewarm()}

    @app.post("/api/audio/prewarm/resume")
    def audio_prewarm_resume() -> dict[str, Any]:
        return {"ok": True, "job": audio.resume_book_prewarm()}

    @app.post("/api/audio/prewarm/cancel")
    def audio_prewarm_cancel() -> dict[str, Any]:
        return {"ok": True, "job": audio.cancel_book_prewarm()}

    @app.get("/api/audio/prewarm/status")
    def audio_prewarm_status() -> dict[str, Any]:
        return {"job": audio.get_book_prewarm_status()}

    @app.post("/api/system/open-speech-settings")
    def open_speech_settings() -> dict[str, Any]:
        if sys.platform != "win32":
            raise HTTPException(status_code=400, detail="请在系统设置中管理本地语音包。")
        try:
            os.startfile("ms-settings:speech")  # type: ignore[attr-defined]
            return {"ok": True}
        except OSError as exc:
            raise HTTPException(status_code=400, detail="无法打开 Windows 语音设置，请手动前往「设置 → 时间和语言 → 语音」。") from exc

    # ------------------------------------------------------------------
    # Frontend entry + static assets (injects random startup token safely)
    # ------------------------------------------------------------------

    @app.get("/", response_class=HTMLResponse)
    def serve_index() -> HTMLResponse:
        index_path = fe_dir / "index.html"
        if not index_path.exists():
            return HTMLResponse("<h1>Engel frontend not found</h1>", status_code=404)
        html = index_path.read_text(encoding="utf-8")
        injected = f'<meta name="engel-token" content="{token}">'
        if "</head>" in html:
            html = html.replace("</head>", f"  {injected}\n</head>", 1)
        else:
            html = injected + html
        return HTMLResponse(html, headers={"Cache-Control": "no-store"})

    @app.get("/favicon.ico", include_in_schema=False)
    def serve_favicon_ico() -> Response:
        icon_path = fe_dir / "favicon.ico"
        if not icon_path.is_file():
            return Response(status_code=404)
        return FileResponse(icon_path, media_type="image/x-icon")

    @app.get("/favicon.png", include_in_schema=False)
    def serve_favicon_png() -> Response:
        icon_path = fe_dir / "favicon.png"
        if not icon_path.is_file():
            return Response(status_code=404)
        return FileResponse(icon_path, media_type="image/png")

    if (fe_dir / "css").exists():
        app.mount("/css", StaticFiles(directory=str(fe_dir / "css")), name="css")
    if (fe_dir / "js").exists():
        app.mount("/js", StaticFiles(directory=str(fe_dir / "js")), name="js")

    return app
