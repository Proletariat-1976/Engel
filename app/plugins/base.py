"""Abstract LanguagePlugin protocol and shared lexical/diff helpers."""

from __future__ import annotations

import difflib
import re
from abc import ABC, abstractmethod
from collections.abc import Callable
from typing import Any

from app.core.models import (
    AppSettings,
    CardRecord,
    CardType,
    ContextItem,
    CuePayload,
    DiffSpan,
    EntryItem,
    GradeResult,
)


def normalize_spaces(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").strip())


def expand_german_ascii(text: str) -> str:
    return (
        text.replace("ä", "ae")
        .replace("ö", "oe")
        .replace("ü", "ue")
        .replace("Ä", "Ae")
        .replace("Ö", "Oe")
        .replace("Ü", "Ue")
        .replace("ß", "ss")
    )


def strip_edge_punct(text: str) -> str:
    cleaned = (
        (text or "")
        .replace("’", "'")
        .replace("‘", "'")
        .replace("“", '"')
        .replace("”", '"')
    )
    return normalize_spaces(cleaned).strip(".,;:!?\"'()[]")


def damerau_levenshtein(a: str, b: str) -> int:
    """Optimal string alignment distance (counts adjacent transposition as 1 edit)."""
    la, lb = len(a), len(b)
    if a == b:
        return 0
    if la == 0:
        return lb
    if lb == 0:
        return la
    d = [[0] * (lb + 1) for _ in range(la + 1)]
    for i in range(la + 1):
        d[i][0] = i
    for j in range(lb + 1):
        d[0][j] = j
    for i in range(1, la + 1):
        for j in range(1, lb + 1):
            cost = 0 if a[i - 1] == b[j - 1] else 1
            d[i][j] = min(
                d[i - 1][j] + 1,      # deletion
                d[i][j - 1] + 1,      # insertion
                d[i - 1][j - 1] + cost,  # substitution
            )
            if i > 1 and j > 1 and a[i - 1] == b[j - 2] and a[i - 2] == b[j - 1]:
                d[i][j] = min(d[i][j], d[i - 2][j - 2] + cost)  # transposition
    return d[la][lb]


def _char_diff_spans(user_text: str, expected_text: str) -> list[DiffSpan]:
    matcher = difflib.SequenceMatcher(None, user_text, expected_text)
    spans: list[DiffSpan] = []
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            spans.append(DiffSpan(text=expected_text[j1:j2], kind="equal"))
        elif tag == "insert":
            spans.append(DiffSpan(text=expected_text[j1:j2], kind="missing"))
        elif tag == "delete":
            spans.append(DiffSpan(text=user_text[i1:i2], kind="extra"))
        elif tag == "replace":
            spans.append(DiffSpan(text=f"{user_text[i1:i2]}→{expected_text[j1:j2]}", kind="replace"))
    return spans


def compute_diff_spans(user_text: str, expected_text: str) -> list[DiffSpan]:
    """Compute readable, token-aware diff spans; return [] when inputs are unrelated."""
    u = normalize_spaces(user_text)
    e = normalize_spaces(expected_text)
    if not u or not e:
        return []
    if u == e:
        return [DiffSpan(text=e, kind="equal")]

    u_tokens = u.split(" ")
    e_tokens = e.split(" ")

    # Multi-word same token count: compare word-by-word so short prepositions/articles never mash letters
    if len(e_tokens) > 1 and len(u_tokens) == len(e_tokens):
        matched_words = sum(1 for ut, et in zip(u_tokens, e_tokens) if ut.lower() == et.lower())
        if matched_words == 0 and difflib.SequenceMatcher(None, u.lower(), e.lower()).ratio() < 0.45:
            return []
        spans: list[DiffSpan] = []
        for idx, (ut, et) in enumerate(zip(u_tokens, e_tokens)):
            if idx > 0:
                spans.append(DiffSpan(text=" ", kind="equal"))
            if ut == et:
                spans.append(DiffSpan(text=et, kind="equal"))
            elif len(et) <= 4 or difflib.SequenceMatcher(None, ut.lower(), et.lower()).ratio() < 0.55:
                spans.append(DiffSpan(text=f"{ut}→{et}", kind="replace"))
            else:
                spans.extend(_char_diff_spans(ut, et))
        return spans

    # Missing leading article on 2-word noun phrase (e.g. "Tisch"/"Tish" vs "der Tisch", "Strasse" vs "die Straße")
    if len(e_tokens) == 2 and len(u_tokens) == 1:
        noun_ratio = difflib.SequenceMatcher(None, u_tokens[0].lower(), e_tokens[1].lower()).ratio()
        if u_tokens[0].lower() == e_tokens[1].lower() or noun_ratio >= 0.65:
            tail_spans = (
                [DiffSpan(text=e_tokens[1], kind="equal")]
                if u_tokens[0] == e_tokens[1]
                else _char_diff_spans(u_tokens[0], e_tokens[1])
            )
            return [
                DiffSpan(text=e_tokens[0], kind="missing"),
                DiffSpan(text=" ", kind="equal"),
                *tail_spans,
            ]

    # Multi-word different token count (e.g. "put with" vs "put up with", "comply" vs "comply with")
    if len(e_tokens) > 1 and len(u_tokens) != len(e_tokens):
        u_low_toks = [t.lower() for t in u_tokens]
        e_low_toks = [t.lower() for t in e_tokens]
        matcher = difflib.SequenceMatcher(None, u_low_toks, e_low_toks)
        has_word_match = any(tag == "equal" for tag, *_ in matcher.get_opcodes())
        if has_word_match or difflib.SequenceMatcher(None, u.lower(), e.lower()).ratio() >= 0.55:
            spans = []
            for tag, i1, i2, j1, j2 in matcher.get_opcodes():
                if spans:
                    spans.append(DiffSpan(text=" ", kind="equal"))
                if tag == "equal":
                    seg = []
                    for ut, et in zip(u_tokens[i1:i2], e_tokens[j1:j2]):
                        if seg:
                            seg.append(DiffSpan(text=" ", kind="equal"))
                        seg.append(
                            DiffSpan(text=et, kind="equal")
                            if ut == et
                            else DiffSpan(text=f"{ut}→{et}", kind="replace")
                        )
                    spans.extend(seg)
                elif tag == "insert":
                    spans.append(DiffSpan(text=" ".join(e_tokens[j1:j2]), kind="missing"))
                elif tag == "delete":
                    spans.append(DiffSpan(text=" ".join(u_tokens[i1:i2]), kind="extra"))
                elif tag == "replace":
                    spans.append(
                        DiffSpan(
                            text=f"{' '.join(u_tokens[i1:i2])}→{' '.join(e_tokens[j1:j2])}",
                            kind="replace",
                        )
                    )
            return spans
        return []

    # Single-token: suppress garbled char soup when strings are unrelated
    ratio = difflib.SequenceMatcher(None, u.lower(), e.lower()).ratio()
    if ratio < 0.50:
        return []

    return _char_diff_spans(u, e)


def compute_blank_word_counts(expected: list[str]) -> list[int]:
    """Return the word count inside each blank slot (zero-spoiler structural cue)."""
    counts: list[int] = []
    for ans in expected:
        tokens = [t for t in normalize_spaces(ans).split(" ") if t]
        counts.append(max(1, len(tokens)))
    return counts


def build_synonym_feedback(
    user_input: str,
    matched_syn: str,
    entry: EntryItem,
    context: ContextItem | None,
    expected: list[str],
    *, override_note: str = '',
) -> str:
    """Build retry-only clues without changing the original notes used at reveal."""
    # A synonym can itself contain the answer (riverbank/bank) or share one blank.
    # Don't echo it. Unlike ordinary hints, protect even single-letter/function slots.
    scope = "你的表达在此句成立" if context is not None else "你的表达与目标义项相近"
    targets = {normalize_spaces(s).replace("’", "'") for s in [entry.headword, *expected] if s.strip()}
    for standard, aliases in entry.extra_fields.get('spelling_variants', {}).items():
        targets.update([standard, *aliases])
    forbidden = _extract_forbidden_hint_tokens(entry, expected) | targets

    def safe(text: str) -> str:
        masked = scrub_spoiler_text(
            normalize_spaces(text).replace("’", "'"), forbidden,
            mask_gender_zh=entry.lang == 'de' and bool(entry.morphology.get("gender")), lang=entry.lang,
        )
        # The hint scrubber intentionally lets short stems through in compounds.
        if any(len(t) >= 3 and t.casefold() in masked.casefold() for t in targets):
            return ""
        return masked if masked.strip("_ .,:;，。；：") else ""

    notes = context.synonym_notes if context is not None else entry.sense_synonyms
    lower_map = {k.strip().lower(): v.strip() for k, v in notes.items() if v.strip()}
    note = override_note or lower_map.get(matched_syn.strip().lower()) or lower_map.get(user_input.strip().lower())
    if note:
        # Discard answer-bearing clauses (including boilerplate like “target answer
        # here is ...”), but keep independently useful contrasts from the same note.
        note = normalize_spaces(note).replace("’", "'")
        if safe(note) != note:
            parts = (part.strip() for part in re.split(r"[；;。，]", note))
            note = "；".join(part for part in parts if part and safe(part) == part)
        if note:
            return f"{scope}。辨析：{note}"

    clues: list[str] = []
    total_words = sum(compute_blank_word_counts(expected))
    pos = safe(entry.pos)
    if total_words > 1:
        pos_tag = f"（{pos}）" if pos else ""
        clues.append(f"目标是 {total_words} 词表达{pos_tag}")
    elif pos:
        clues.append(f"词性为 {pos}")
    if gloss := safe(entry.gloss_l2):
        clues.append(f"侧重含义：{gloss}")
    if context and (collocation := safe(context.collocation_hint)):
        clues.append(f"搭配线索：{collocation}")
    if clues:
        return f"{scope}，但本题考的是另一表达：{'；'.join(clues)}。"
    return f"{scope}，请换一个表达再试。"


def synonym_retry(grade: GradeResult, previous: int) -> int:
    """Count only consecutive near-misses; never request a scored hint."""
    if grade.verdict != 'valid_synonym':
        return 0
    if previous:
        parts = re.findall(r'[^\W_]+', ' '.join(grade.expected_answers))
        if parts:
            lengths = ' + '.join(str(len(p)) for p in parts)
            grade.feedback_detail += f' 词长：{lengths} 个字母。'
    return previous + 1


def grade_lexical_relation(
    user_answers: list[str],
    entry: EntryItem,
    context: ContextItem | None,
    expected: list[str],
    matches: Callable[[str, str], bool],
    inflected_match: Callable[[str, str], bool] | None = None,
) -> GradeResult | None:
    """Check explicit relations after exact answers, before typo or inflection guesses."""
    answer = strip_edge_punct(" ".join(user_answers))
    if not answer:
        return None

    def is_match(term: str) -> bool:
        clean = strip_edge_punct(term.replace("...", ""))
        return bool(clean) and matches(answer, clean)

    # Exact sentence overrides apply to this slot only, never to a bare cue.
    syn = next((s for s in context.valid_synonyms if is_match(s)), None) if context is not None else None
    if syn is None:
        term = next((t for t in entry.confusables if is_match(t)), None)
        if term is None and inflected_match:
            term = next((t for t in entry.confusables if inflected_match(answer, t)), None)
        if term is not None:
            note = entry.confusables[term]
            detail = f"「{answer}」不符合本题要求。"
            if note.strip():
                detail += f"辨析：{note.strip()}"
            return GradeResult(
                verdict="miss",
                suggested_rating=1,
                diagnostics=["recall_miss", "confusable"],
                feedback_title="易混词辨析",
                feedback_detail=detail,
                expected_answers=expected,
                user_answers=user_answers,
            )
        if context is None:
            syn = next((s for s in entry.sense_synonyms if is_match(s)), None)
    if syn is None:
        return None
    return GradeResult(
        verdict="valid_synonym",
        suggested_rating=3,
        diagnostics=["valid_synonym"],
        feedback_title="近义词成立",
        feedback_detail=build_synonym_feedback(answer, syn, entry, context, expected),
        expected_answers=expected,
        user_answers=user_answers,
        free_retry=True,
        matched_synonym=syn,
    )


def make_word_skeleton(word: str, mask_aux: bool = False) -> str:
    """Create L2 morphological skeleton without giving away short function words or auxiliaries."""
    w = word.strip()
    if not w:
        return ""
    if mask_aux and w.lower() in {"hat", "ist", "war", "haben", "sein"}:
        return "_ _ _ (助动词)"
    if len(w) <= 2:
        return " ".join("_" for _ in w) + f" ({len(w)})"
    if len(w) <= 4:
        return f"{w[0]} " + " ".join("_" for _ in range(len(w) - 1))
    return f"{w[0]} " + " ".join("_" for _ in range(len(w) - 2)) + f" {w[-1]}"


def make_answer_skeleton(answer: str, mask_leading_aux: bool = False) -> str:
    tokens = [tok for tok in normalize_spaces(answer).split(" ") if tok]
    out: list[str] = []
    for idx, tok in enumerate(tokens):
        out.append(make_word_skeleton(tok, mask_aux=(mask_leading_aux and idx == 0)))
    return "   ".join(out)


def _extract_forbidden_hint_tokens(
    entry: EntryItem,
    expected_answers: list[str],
    root_entry: EntryItem | None = None,
) -> set[str]:
    """Collect target words, stems, and morphological principal parts that L1 hints must never leak."""
    raw_chunks: list[str] = list(expected_answers)
    raw_chunks.append(entry.headword)
    morph = entry.morphology or {}
    for key in (
        "base",
        "past",
        "past_participle",
        "infinitive",
        "pres_3sg",
        "praeteritum",
        "partizip_ii",
        "lemma",
        "plural",
        "prefix",
        "preposition",
        "gender",
    ):
        val = morph.get(key)
        if val:
            raw_chunks.append(str(val))
    if entry.lang == "de":
        # replacement_de imports the German plugin; resolve it only at hint time.
        from app.core.replacement_de import noun_forms, verb_forms
        for m in (morph, root_entry.morphology if root_entry else {}):
            raw_chunks.extend(str(m[k]) for k in ("comparative", "superlative") if m.get(k))
            if m.get("gender"):
                raw_chunks.extend(noun_forms(m))
            if m.get("infinitive") or m.get("verb_class"):
                raw_chunks.extend(verb_forms(m))
        for mapping in entry.extra_fields.get("usage_spellings", {}).values():
            if isinstance(mapping, str):
                raw_chunks.append(mapping)
            elif isinstance(mapping, dict):
                for spelling, aliases in mapping.items():
                    raw_chunks.extend([spelling, *aliases])
    if root_entry:
        raw_chunks.append(root_entry.headword)
        rm = root_entry.morphology or {}
        for key in ("base", "past", "past_participle", "infinitive", "pres_3sg", "praeteritum", "partizip_ii"):
            val = rm.get(key)
            if val:
                raw_chunks.append(str(val))

    tokens: set[str] = set()
    skip_generic = {"a", "an", "the", "to", "of", "in", "on", "at", "by", "as", "it", "sich", "akk", "dat", "gen"}
    for chunk in raw_chunks:
        cleaned = normalize_spaces(chunk.split("+")[0].replace("...", " "))
        if len(cleaned) >= 4 and " " in cleaned:
            tokens.add(cleaned)
        for tok in re.findall(r"[A-Za-zÄÖÜäöüß]{2,}", cleaned):
            low = tok.lower()
            if low in skip_generic and low not in {str(morph.get("preposition", "")).lower(), str(morph.get("prefix", "")).lower()}:
                continue
            tokens.add(tok)
    return tokens


# Function words that must only be masked as whole words, never as substrings ("eine" must not eat "keine"/"seine").
_NO_COMPOUND_MASK = {
    "eine", "einen", "einem", "einer", "eines", "sich", "etwas", "jemand", "jemanden", "jemandem",
    "with", "from", "into", "onto", "over", "upon", "some", "something", "someone", "somebody",
}


_ZH_GENDER = re.compile(r"（?(?:阳性|阴性|中性)(?:名词)?）?")


def _hint_pattern(token: str, lang: str) -> str:
    if lang != 'de' or token.isascii():
        return re.escape(token)
    # Each letter can be transliterated independently (Größe, Groeße, Grösse, Groesse).
    return ''.join(f'(?:{ch}|{expand_german_ascii(ch)})' if ch in 'äöüß' else re.escape(ch)
                   for ch in token.lower())


def scrub_spoiler_text(
    text: str,
    forbidden_tokens: set[str],
    mask_gender_zh: bool = False,
    *,
    lang: str = "",
) -> str:
    """Mask answers in hints. Outside German, gender-only calls affect Chinese labels only."""
    if not text:
        return ""
    if mask_gender_zh and lang != 'de':
        return _ZH_GENDER.sub('（词性略）', text)
    patterns = [(tok, _hint_pattern(tok, lang)) for tok in sorted(forbidden_tokens, key=len, reverse=True)]
    out = text
    for _, escaped in patterns:
        out = re.sub(rf"(?<![A-Za-zÄÖÜäöüß]){escaped}(?![A-Za-zÄÖÜäöüß])", "___", out, flags=re.IGNORECASE)
    # Also mask compound words embedding a >=4-char target token (e.g. "mitnehmen" when target is "nehmen")
    # and prefix/stem hyphen notations like "mit-" or "-hängen"
    for tok, escaped in patterns:
        if " " in tok or len(tok) < 2:
            continue
        if len(tok) >= 4 and tok.lower() not in _NO_COMPOUND_MASK:
            out = re.sub(
                rf"(?<![A-Za-zÄÖÜäöüß])[A-Za-zÄÖÜäöüß]*{escaped}[A-Za-zÄÖÜäöüß]*(?![A-Za-zÄÖÜäöüß])",
                "___",
                out,
                flags=re.IGNORECASE,
            )
        out = re.sub(rf"(?<![A-Za-zÄÖÜäöüß]){escaped}-(?![A-Za-zÄÖÜäöüß])", "___-", out, flags=re.IGNORECASE)
        out = re.sub(rf"(?<![A-Za-zÄÖÜäöüß])-{escaped}(?![A-Za-zÄÖÜäöüß])", "-___", out, flags=re.IGNORECASE)
    if mask_gender_zh:
        out = _ZH_GENDER.sub('（词性略）', out)
        out = re.sub(
            r"(?<![A-Za-zÄÖÜäöüß])(?:(?:weak|strong)\s+)?(?:masculine|feminine|neuter|maskulinum|femininum|neutrum)(?:\s+noun)?(?![A-Za-zÄÖÜäöüß])",
            "（词性略）",
            out,
            flags=re.IGNORECASE,
        )
    # Collapse redundant placeholder chains
    out = re.sub(r"(___\s*[/·,，]\s*)+___", "___", out)
    return out.strip()


def split_sentence_parts(sentence: str) -> list[str]:
    """Split a cloze sentence on '___' into N+1 surrounding text segments."""
    if "___" not in sentence:
        return [sentence, ""]
    return sentence.split("___")


class LanguagePlugin(ABC):
    """Abstract interface that every language module must implement."""

    code: str
    display_name: str
    native_label: str = ""
    special_chars: list[str]
    supports_ascii_grading: bool = False

    @abstractmethod
    def supports_form_drill(self, entry: EntryItem) -> bool:
        """Whether this entry warrants an independent form_drill card."""

    @abstractmethod
    def _form_drill_readings(self, entry: EntryItem) -> tuple[str, list[str]]:
        """Base pronunciation and one reading per answer field, in prompt order."""

    def form_drill_speech(self, entry: EntryItem, form_index: int | None = None) -> str:
        """Read one zero-based field for a clue, or the full paradigm for feedback."""
        base, forms = self._form_drill_readings(entry)
        if form_index is None:
            return ', '.join([base, *forms]) + '.'
        if not 0 <= form_index < len(forms):
            raise ValueError('词形空位无效')
        return forms[form_index]

    @abstractmethod
    def build_stage0_preview(
        self, entry: EntryItem, root_entry: EntryItem | None = None
    ) -> dict[str, Any]:
        """Structured encoding card data shown once on Stage 0 (never during blind recall)."""

    @abstractmethod
    def build_cue(
        self,
        card: CardRecord,
        entry: EntryItem,
        context: ContextItem | None,
        mode: str,
        hint_level: int,
        root_entry: EntryItem | None = None,
        is_retest: bool = False,
        retest_reason: str | None = None,
    ) -> CuePayload:
        """Build a zero-spoiler cue payload for the frontend stage."""

    @abstractmethod
    def grade(
        self,
        user_answers: list[str],
        entry: EntryItem,
        context: ContextItem | None,
        card_type: CardType,
        settings: AppSettings,
        attempt_number: int = 1,
    ) -> GradeResult:
        """Execute structured 5-tier diagnostic grading."""

    @abstractmethod
    def audio_profile(self) -> dict[str, Any]:
        """Declare voice model identifiers for Phase 2 TTS integration."""

    @abstractmethod
    def prompt_profile(self) -> dict[str, str]:
        """Declare language-specific rules and examples for zero-API-key batch import prompts."""

    def _build_hint_ladder(
        self,
        entry: EntryItem,
        context: ContextItem | None,
        expected_answers: list[str],
        hint_level: int,
        root_entry: EntryItem | None = None,
        mask_aux_indices: set[int] | None = None,
    ) -> tuple[list[str], list[str]]:
        """Assemble spoiler-free L1 (semantic/etymology/collocation) and L2 (skeleton) hints."""
        hint_texts: list[str] = []
        skeleton_hints: list[str] = []
        if hint_level >= 1:
            forbidden = _extract_forbidden_hint_tokens(entry, expected_answers, root_entry)
            is_noun_with_gender = entry.lang == 'de' and bool(entry.morphology.get('gender'))
            if entry.etymology_note:
                safe_ety = scrub_spoiler_text(
                    entry.etymology_note, forbidden, mask_gender_zh=is_noun_with_gender, lang=entry.lang
                )
                if safe_ety and safe_ety.replace("_", "").strip(" ：:()（）/·-，。；;"):
                    hint_texts.append(f"词源/构词：{safe_ety}")
            if entry.cognates:
                safe_cog = [
                    scrub_spoiler_text(c, forbidden, mask_gender_zh=is_noun_with_gender, lang=entry.lang)
                    for c in entry.cognates
                ]
                if entry.lang == 'de':
                    safe_cog = [c for c in safe_cog if c.replace('（词性略）', '').replace('_', '').strip(' ：:()（）/·-，。；;')]
                else:
                    safe_cog = [c for c in safe_cog if c]
                if safe_cog:
                    hint_texts.append("同源词：" + " / ".join(safe_cog))
            if context and context.collocation_hint:
                safe_col = scrub_spoiler_text(
                    context.collocation_hint, forbidden, mask_gender_zh=is_noun_with_gender, lang=entry.lang
                )
                if safe_col:
                    hint_texts.append(f"搭配线索：{safe_col}")
            if root_entry:
                root_gloss = root_entry.gloss_zh
                if entry.lang == "de":
                    from app.core.usages import bridge_gloss
                    root_gloss = scrub_spoiler_text(bridge_gloss(root_entry) or root_entry.gloss_l2,
                                                   forbidden, lang=entry.lang)
                if root_gloss.strip('_ '):
                    hint_texts.append(f"词族线索：与「{root_gloss}」对应的母词根同属一个词族")
            if not hint_texts and entry.gloss_l2:
                safe_l2 = scrub_spoiler_text(entry.gloss_l2, forbidden, mask_gender_zh=is_noun_with_gender, lang=entry.lang)
                if safe_l2:
                    hint_texts.append(f"释义补充：{safe_l2}")
        if hint_level >= 2:
            aux_idx = mask_aux_indices or set()
            skeleton_hints = [
                make_answer_skeleton(ans, mask_leading_aux=(i in aux_idx))
                for i, ans in enumerate(expected_answers)
            ]
        return hint_texts, skeleton_hints
