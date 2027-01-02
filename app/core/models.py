"""Core Pydantic models for Engel."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


EntryType = Literal["word_sense", "chunk", "valency_frame"]
EntrySource = Literal["seed", "custom"]
CardType = Literal["concept_recall", "form_drill", "recognition"]
StudyMode = Literal['recall', 'recognition']
StudyFilter = Literal['all', 'recall', 'recognition']
LifecycleState = Literal["new", "encoded_pending_first_test", "active", "suspended"]
Verdict = Literal["exact", "typo", "valid_synonym", "form_slip", "miss"]
QuoteCategoryFilter = Literal["all", "revolutionary", "sla"]


class ContextItem(BaseModel):
    id: str
    entry_id: str
    entry_source: EntrySource = "seed"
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
    subgroup_id: str = Field(default='', max_length=256, pattern=r'^(?:\S(?:.*\S)?)?$')


class EntryItem(BaseModel):
    id: str
    entry_source: EntrySource = "seed"
    lang: str
    entry_type: EntryType = "word_sense"
    headword: str
    sense_key: str = "default"
    cue_tag: str = Field(default='', exclude=True)  # transient projection, never a card-wide tag
    pos: str = ""
    root_entry_id: str | None = None
    cefr_level: str = ""
    frequency_rank: int | None = None
    ipa: str = ""
    gloss_zh: str = ""
    gloss_l2: str = ""
    etymology_note: str = ""
    cognates: list[str] = Field(default_factory=list)
    morphology: dict[str, Any] = Field(default_factory=dict)
    audio_url: str | None = None
    lemma_uid: str = ''
    sense_uid: str = ''
    domain: str = ''
    sense_synonyms: dict[str, str] = Field(default_factory=dict)
    confusables: dict[str, str] = Field(default_factory=dict)
    extra_fields: dict[str, Any] = Field(default_factory=dict)
    provenance: dict[str, Any] = Field(default_factory=dict)
    contexts: list[ContextItem] = Field(default_factory=list)


class CardRecord(BaseModel):
    card_id: str
    entry_source: EntrySource
    entry_id: str
    lang: str
    card_type: CardType
    lifecycle_state: LifecycleState = "new"
    resume_state: LifecycleState | None = None
    stage: int = 1
    unlocked_tier: int = 0
    fsrs_version: str = "fsrs-6"
    fsrs_state: dict[str, Any] = Field(default_factory=dict)
    due_at: str | None = None
    encoded_at: str | None = None
    encoded_after_reviews: int = 0
    buried_until: str | None = None
    lapses: int = 0
    reps: int = 0
    last_context_id: str | None = None
    created_at: str = ""
    updated_at: str = ""


class DiffSpan(BaseModel):
    text: str
    kind: Literal["equal", "missing", "extra", "replace"]


class CuePayload(BaseModel):
    card_id: str
    card_type: CardType
    lifecycle_state: LifecycleState
    stage: int
    unlocked_tier: int
    lang: str
    entry_source: EntrySource
    entry_id: str
    entry_type: EntryType
    pos: str
    cefr_level: str
    mode: Literal["stage0_encode", "cloze", "bare_cue", "form_drill", "recognition"]
    context_id: str | None = None
    sentence_parts: list[str] = Field(default_factory=list)
    blank_count: int = 1
    blank_word_counts: list[int] = Field(default_factory=list)
    blank_placeholders: list[str] = Field(default_factory=list)
    tense_hint: str | None = None
    gloss_zh: str | None = None
    gloss_l2: str | None = None
    zh_only: bool = False
    bridge_lang: Literal['zh', 'en'] = 'zh'
    bridge_only: bool = False
    gloss_bridge: str | None = None
    collocation_hint: str | None = None
    form_prompt: str | None = None
    form_fields: list[dict[str, str]] = Field(default_factory=list)
    special_chars: list[str] = Field(default_factory=list)
    hint_level: int = 0
    hint_texts: list[str] = Field(default_factory=list)
    skeleton_hints: list[str] = Field(default_factory=list)
    # Only populated on stage0_encode (never during active blind recall!)
    encode_preview: dict[str, Any] | None = None
    root_hint: dict[str, Any] | None = None
    is_holdout: bool = False
    is_retest: bool = False
    retest_reason: str | None = None
    recognition: dict[str, Any] | None = None


class GradeResult(BaseModel):
    verdict: Verdict
    suggested_rating: int  # 1=Again, 2=Hard, 3=Good, 4=Easy
    diagnostics: list[str] = Field(default_factory=list)
    feedback_title: str
    feedback_detail: str
    expected_answers: list[str] = Field(default_factory=list)
    user_answers: list[str] = Field(default_factory=list)
    diff_spans: list[list[DiffSpan]] = Field(default_factory=list)
    require_retype: bool = False
    free_retry: bool = False
    trigger_form_drill: bool = False
    ascii_notice: str | None = None
    matched_synonym: str | None = None


class Typography(BaseModel):
    mark: Literal['pen', 'arc'] = 'pen'
    bold_mark: bool = True
    head: str = Field(default='', max_length=96)
    body: str = Field(default='', max_length=96)
    definition: str = Field(default='', max_length=96)
    chinese: str = Field(default='', max_length=96)
    ui: str = Field(default='', max_length=96)
    weight: Literal[400, 600, 700] = 400
    size: int = Field(default=17, ge=15, le=23)


EnglishVoice = Literal[
    'af_alloy', 'af_aoede', 'af_bella', 'af_heart', 'af_jessica', 'af_kore', 'af_nicole',
    'af_nova', 'af_river', 'af_sarah', 'af_sky', 'am_adam', 'am_echo', 'am_eric',
    'am_fenrir', 'am_liam', 'am_michael', 'am_onyx', 'am_puck', 'am_santa',
    'bf_alice', 'bf_emma', 'bf_isabella', 'bf_lily', 'bm_daniel', 'bm_fable', 'bm_george', 'bm_lewis',
]
AudioEngineMode = Literal['auto', 'kokoro', 'system', 'external', 'off']


class AppSettings(BaseModel):
    typography: Typography = Field(default_factory=Typography)
    library_page_size: Literal[5, 10, 20, 50, 100, 200] = 50
    desired_retention: float = Field(default=0.95, ge=0.70, le=0.98)
    daily_new_limit: int = Field(default=15, ge=0, le=500)
    daily_recognition_new_limit: int = Field(default=30, ge=0, le=500)
    daily_review_mode: Literal['due', 'cap', 'target'] = 'due'
    daily_review_limit: int = Field(default=50, ge=0, le=5000)
    stage0_batch_size: int = Field(default=4, ge=1, le=20)
    auto_easy_enabled: bool = True
    auto_stage2_enabled: bool = True
    bare_cue_enabled: bool = True
    bare_cue_probability: float = Field(default=0.35, ge=0.0, le=1.0)
    german_ascii_grading: bool = False
    quote_category: QuoteCategoryFilter = "all"
    pinned_quote_id: str | None = None
    theme: Literal["serika", "paper", "night", "gruvbox", "dark", "light"] = "paper"
    current_lang: str = "en"
    active_langs: list[str] = Field(default_factory=lambda: ["en"])
    idle_timeout_sec: int = Field(default=15, ge=5, le=300)
    # Audio & tactile SFX settings (Phase 2)
    audio_autoplay: bool = True
    muted: bool = False
    audio_speed: float = Field(default=1.0, ge=0.5, le=2.0)
    audio_volume: float = Field(default=1.0, ge=0.0, le=3.0)
    sfx_enabled: bool = True
    sfx_volume: float = Field(default=0.35, ge=0.0, le=1.0)
    english_voice: EnglishVoice = 'af_heart'
    audio_engine_en: AudioEngineMode = 'auto'
    audio_engine_de: AudioEngineMode = 'auto'
    wikimedia_enabled: bool = False
    proxy_url: str = ""

    def audio_engine_for(self, lang: str) -> AudioEngineMode:
        if lang == 'en':
            return self.audio_engine_en
        if lang == 'de':
            return self.audio_engine_de
        return 'auto'


class QuoteItem(BaseModel):
    id: str
    category: Literal["revolutionary", "sla"]
    sub_category: str = ""
    text: str
    translation: str | None = None
    author: str
    source: str
