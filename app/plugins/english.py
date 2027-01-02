"""English language plugin: chunks, phrasal verbs, irregular verbs, and 5-tier grading."""

from __future__ import annotations

from typing import Any

from app.core.models import (
    AppSettings,
    CardRecord,
    CardType,
    ContextItem,
    CuePayload,
    EntryItem,
    GradeResult,
)
from app.core.usages import cue_gloss, equivalent_spelling, for_context, spelling_variants, zh_only
from app.plugins.english_forms import COMMON_EN_IRREGULAR_VERBS
from app.plugins.base import (
    LanguagePlugin,
    compute_blank_word_counts,
    compute_diff_spans,
    damerau_levenshtein,
    grade_lexical_relation,
    normalize_spaces,
    split_sentence_parts,
    strip_edge_punct,
)

EN_FUNCTION_WORDS = {
    "a", "an", "the", "in", "on", "at", "to", "for", "of", "with", "by", "up",
    "off", "out", "from", "into", "about", "over", "under", "down", "through",
    "as", "after", "before", "between", "against", "without", "within", "upon",
    "across", "around", "along", "away", "back", "behind", "despite", "during",
    "onto", "toward", "towards", "until", "aside", "apart", "forward", "ahead",
    "its", "it", "one's", "somebody", "something", "sb", "sth",
}

EN_IRREGULAR_CONFUSIONS: dict[str, set[str]] = {
    "bear": {"born", "beared", "bearing"},
    "lie": {"laid", "lying", "lied"},
    "forbid": {"forbad", "forbidding", "forbidded"},
}


# Diagnostic forms only. Never generate accepted answers or consult authoring data.
_IRREGULAR = {base: {v for group in forms for v in group.split('/')}
              for base, forms in COMMON_EN_IRREGULAR_VERBS.items()}
for _base, _forms in {'be': ('am', 'is', 'are'), 'have': ('has',), 'go': ('goes',), 'do': ('does',),
                      'child': ('children',), 'person': ('people',), 'man': ('men',), 'woman': ('women',)}.items():
    _IRREGULAR.setdefault(_base, set()).update(_forms)


def _inflected_form(answer: str, term: str) -> bool:
    word, base = answer.casefold(), term.strip().casefold()
    if not base.isascii() or not base.isalpha() or len(base) < 2:
        return False
    if word in _IRREGULAR.get(base, ()):
        return True
    y = base.endswith('y') and base[-2] not in 'aeiou'
    plural = base[:-1] + 'ies' if y else base + ('es' if base.endswith(('s', 'sh', 'ch', 'x', 'z')) else 's')
    if word == plural and base not in {'be', 'have', 'do', 'go'}:
        return True
    stem = base[:-1] if base != 'be' and base.endswith('e') and not base.endswith(('ee', 'ye', 'oe')) else base
    if base.endswith('ie'):
        stem = base[:-2] + 'y'
    if word == stem + 'ing':
        return True
    doubled = len(base) >= 3 and base[-1] not in 'aeiouwxy' and base[-2] in 'aeiou' and base[-3] not in 'aeiou'
    if doubled and word == base + base[-1] + 'ing':
        return True
    if base in _IRREGULAR:
        return False
    past = base[:-1] + 'ied' if y else base + ('d' if base.endswith('e') else 'ed')
    return word == past or (doubled and word == base + base[-1] + 'ed')


class EnglishPlugin(LanguagePlugin):
    code = "en"
    display_name = "English"
    native_label = "英语 · English"
    special_chars: list[str] = []
    supports_ascii_grading = False

    def supports_form_drill(self, entry: EntryItem) -> bool:
        morph = entry.morphology or {}
        if morph.get("verb_class") == "irregular" and morph.get("past") and morph.get("past_participle"):
            return True
        return False

    def _get_form_drill_fields(self, entry: EntryItem) -> list[dict[str, str]]:
        morph = entry.morphology or {}
        if morph.get("verb_class") == "irregular":
            return [
                {
                    "key": "past",
                    "label": "一般过去时 (Past Simple)",
                    "placeholder": "如 bore / forbade",
                    "expected": str(morph.get("past", "")),
                },
                {
                    "key": "past_participle",
                    "label": "过去分词 (Past Participle)",
                    "placeholder": "如 borne / forbidden",
                    "expected": str(morph.get("past_participle", "")),
                },
            ]
        return []

    def _form_drill_readings(self, entry: EntryItem) -> tuple[str, list[str]]:
        base = entry.morphology.get('base') or entry.headword
        forms = [field['expected'] for field in self._get_form_drill_fields(entry)]
        # Isolated "read" defaults to /riːd/ even in the two past-tense slots.
        if base.casefold() == 'read':
            forms = ['red' if form.casefold() == 'read' else form for form in forms]

        def variants(form):
            return ', '.join(part.strip() for part in form.split('/') if part.strip())

        return variants(base), [variants(form) for form in forms]

    def build_stage0_preview(
        self, entry: EntryItem, root_entry: EntryItem | None = None
    ) -> dict[str, Any]:
        morph = entry.morphology or {}
        principal_parts: list[str] = []
        if morph.get("verb_class") == "irregular":
            base = morph.get("base") or entry.headword
            past = morph.get("past")
            pp = morph.get("past_participle")
            if past and pp:
                principal_parts = [base, past, pp]
        sample_ctx = None
        examples = [c for c in entry.contexts if not c.id.startswith('bare:')]
        if examples:
            tier0 = [c for c in examples if c.inflection_tier == 0]
            ctx = tier0[0] if tier0 else examples[0]
            filled = ctx.sentence
            for ans in ctx.blank_answers or [ctx.target_form]:
                filled = filled.replace("___", ans, 1)
            sample_ctx = {
                "sentence_filled": filled,
                "translation_zh": ctx.translation_zh,
                "usage_id": ctx.usage_id,
            }
        return {
            "headword": entry.headword,
            "ipa": entry.ipa,
            "pos": entry.pos,
            "cefr_level": entry.cefr_level,
            "gloss_zh": entry.gloss_zh,
            "gloss_l2": entry.gloss_l2,
            "usage_ipa": entry.extra_fields.get('usage_ipa', {}),
            "spelling_variants": list(spelling_variants(entry, entry.headword)),
            "usages": [{key: usage.get(key, '') for key in ('id', 'pos', 'gloss_zh', 'gloss_l2')}
                       for usage in entry.extra_fields.get('usages', []) if isinstance(usage, dict)],
            "etymology_note": entry.etymology_note,
            "cognates": entry.cognates,
            "principal_parts": principal_parts,
            "verb_class": morph.get("verb_class"),
            "collocations": morph.get("collocations", []),
            "root_family": (
                {"headword": root_entry.headword, "gloss_zh": root_entry.gloss_zh}
                if root_entry
                else None
            ),
            "sample_context": sample_ctx,
        }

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
        if mode == "stage0_encode":
            return CuePayload(
                card_id=card.card_id,
                card_type=card.card_type,
                lifecycle_state=card.lifecycle_state,
                stage=card.stage,
                unlocked_tier=card.unlocked_tier,
                lang=self.code,
                entry_source=entry.entry_source,
                entry_id=entry.id,
                entry_type=entry.entry_type,
                pos=entry.pos,
                cefr_level=entry.cefr_level,
                mode="stage0_encode",
                special_chars=self.special_chars,
                encode_preview=self.build_stage0_preview(entry, root_entry),
            )

        if mode == "form_drill":
            fields = self._get_form_drill_fields(entry)
            expected = [f["expected"] for f in fields]
            hint_texts, skeletons = self._build_hint_ladder(entry, None, expected, hint_level, root_entry)
            return CuePayload(
                card_id=card.card_id,
                card_type="form_drill",
                lifecycle_state=card.lifecycle_state,
                stage=card.stage,
                unlocked_tier=card.unlocked_tier,
                lang=self.code,
                entry_source=entry.entry_source,
                entry_id=entry.id,
                entry_type=entry.entry_type,
                pos=entry.pos,
                cefr_level=entry.cefr_level,
                mode="form_drill",
                gloss_zh=entry.gloss_zh,
                gloss_l2=entry.gloss_l2,
                form_prompt=f"请写出不规则动词 {entry.headword} 的核心主干形态：",
                form_fields=[{"key": f["key"], "label": f["label"], "placeholder": f["placeholder"]} for f in fields],
                blank_count=len(fields),
                blank_placeholders=[f["placeholder"] for f in fields],
                special_chars=self.special_chars,
                hint_level=hint_level,
                hint_texts=hint_texts,
                skeleton_hints=skeletons,
                is_retest=is_retest,
                retest_reason=retest_reason,
            )

        assert context is not None
        entry = for_context(entry, context)
        chinese_only = zh_only(entry)
        show_zh = card.stage < 2 or not entry.gloss_l2.strip()
        if mode == "bare_cue":
            bare_target = normalize_spaces(entry.headword.replace("...", ""))
            hint_texts, skeletons = self._build_hint_ladder(entry, None, [bare_target], hint_level, root_entry)
            return CuePayload(
                card_id=card.card_id,
                card_type=card.card_type,
                lifecycle_state=card.lifecycle_state,
                stage=card.stage,
                unlocked_tier=card.unlocked_tier,
                lang=self.code,
                entry_source=entry.entry_source,
                entry_id=entry.id,
                entry_type=entry.entry_type,
                pos=entry.pos,
                cefr_level=entry.cefr_level,
                mode="bare_cue",
                context_id=context.id,
                sentence_parts=[],
                blank_count=1,
                blank_word_counts=compute_blank_word_counts([bare_target]),
                blank_placeholders=["直接写出目标表达（无例句拐杖）"],
                tense_hint=None,
                gloss_zh=cue_gloss(entry, entry.gloss_zh) if not entry.gloss_l2.strip() else None,
                gloss_l2=cue_gloss(entry, entry.gloss_l2) if entry.gloss_l2.strip() else None,
                zh_only=chinese_only,
                bridge_only=chinese_only,
                gloss_bridge=cue_gloss(entry, entry.gloss_zh) if not entry.gloss_l2.strip() else None,
                collocation_hint=None,
                special_chars=self.special_chars,
                hint_level=hint_level,
                hint_texts=hint_texts,
                skeleton_hints=skeletons,
                is_retest=is_retest,
                retest_reason=retest_reason,
            )

        expected = context.blank_answers or [context.target_form]
        hint_texts, skeletons = self._build_hint_ladder(entry, context, expected, hint_level, root_entry)

        parts = split_sentence_parts(context.sentence)
        return CuePayload(
            card_id=card.card_id,
            card_type=card.card_type,
            lifecycle_state=card.lifecycle_state,
            stage=card.stage,
            unlocked_tier=card.unlocked_tier,
            lang=self.code,
            entry_source=entry.entry_source,
            entry_id=entry.id,
            entry_type=entry.entry_type,
            pos=entry.pos,
            cefr_level=entry.cefr_level,
            mode="cloze",
            context_id=context.id,
            sentence_parts=parts,
            blank_count=len(expected),
            blank_word_counts=compute_blank_word_counts(expected),
            blank_placeholders=[f"空 {i + 1}" if len(expected) > 1 else "输入目标表达" for i in range(len(expected))],
            tense_hint=context.tense_hint,
            gloss_zh=cue_gloss(entry, entry.gloss_zh) if show_zh else None,
            gloss_l2=None if show_zh else cue_gloss(entry, entry.gloss_l2),
            zh_only=chinese_only,
            bridge_only=chinese_only,
            gloss_bridge=cue_gloss(entry, entry.gloss_zh) if show_zh else None,
            collocation_hint=context.collocation_hint if hint_level >= 1 else None,
            special_chars=self.special_chars,
            hint_level=hint_level,
            hint_texts=hint_texts,
            skeleton_hints=skeletons,
            is_retest=is_retest,
            retest_reason=retest_reason,
        )

    def _irregular_family_forms(self, entry: EntryItem) -> set[str]:
        morph = entry.morphology or {}
        if morph.get("verb_class") != "irregular":
            return set()
        base = str(morph.get("base") or entry.headword).lower().strip()
        forms = {base, f"{base}s", f"{base}ed", f"{base}d", f"{base}ing"}
        for key in ("past", "past_participle"):
            val = morph.get(key)
            if val:
                forms.add(str(val).lower().strip())
        if base.endswith("d") or base.endswith("t"):
            forms.add(f"{base}{base[-1]}ed")
            forms.add(f"{base}{base[-1]}ing")
        if base.endswith("e") and not base.endswith("ee"):
            forms.add(f"{base}d")
            if len(base) >= 3:
                forms.add(f"{base[:-1]}ing")
        if base.endswith("ie") and len(base) >= 3:
            forms.add(f"{base[:-2]}ying")
        forms.update(EN_IRREGULAR_CONFUSIONS.get(base, set()))
        return forms

    @staticmethod
    def _is_regular_inflection_pair(u: str, e: str) -> bool:
        """Detect regular English verb/noun inflections (-s/-es/-ed/-d/-ing/-ies/-ied)."""
        if u == e or min(len(u), len(e)) < 3:
            return False
        if e.startswith(u) and e[len(u):] in {"s", "es", "ed", "d", "ing"}:
            return True
        if u.startswith(e) and u[len(e):] in {"s", "es", "ed", "d", "ing"}:
            return True
        # Consonant + y -> ies / ied (comply -> complied / complies)
        if e.endswith("y") and len(e) >= 4 and u in {f"{e[:-1]}ies", f"{e[:-1]}ied"}:
            return True
        if u.endswith("y") and len(u) >= 4 and e in {f"{u[:-1]}ies", f"{u[:-1]}ied"}:
            return True
        # Silent -e + ing (take -> taking)
        if e.endswith("e") and len(e) >= 4 and u == f"{e[:-1]}ing":
            return True
        if u.endswith("e") and len(u) >= 4 and e == f"{u[:-1]}ing":
            return True
        return False

    def _check_single_blank(
        self,
        user_raw: str,
        expected_raw: str,
        entry: EntryItem,
        attempt_number: int,
    ) -> tuple[str, list[str]]:
        """Grade a single English blank with lexical segmentation for function words."""
        u = strip_edge_punct(user_raw).lower()
        e = strip_edge_punct(expected_raw).lower()
        if u == e or equivalent_spelling(entry, e, u):
            return "exact", []
        if not u:
            return "miss", []

        # Irregular verb form detection (e.g. forbid vs forbade, lie vs lay/lain, bear vs bore/borne/born)
        family = self._irregular_family_forms(entry)
        if family and u in family and u != e:
            return "form_slip", ["irregular_verb_error", "tense_error"]

        u_tokens = u.split(" ")
        e_tokens = e.split(" ")

        # Multi-word chunk / phrasal verb segmentation: strict check on prepositions/particles
        if len(e_tokens) > 1:
            if len(u_tokens) == len(e_tokens):
                prep_mismatch = False
                content_inflect = False
                content_typo = False
                content_matched = 0
                content_miss = 0
                for ut, et in zip(u_tokens, e_tokens):
                    if ut == et:
                        if et not in EN_FUNCTION_WORDS:
                            content_matched += 1
                        continue
                    if et in EN_FUNCTION_WORDS:
                        prep_mismatch = True
                    elif (family and ut in family) or self._is_regular_inflection_pair(ut, et):
                        content_inflect = True
                        content_matched += 1
                    elif len(et) >= 5 and damerau_levenshtein(ut, et) == 1:
                        content_typo = True
                        content_matched += 1
                    else:
                        content_miss += 1

                if content_matched > 0 and content_miss == 0:
                    if content_inflect:
                        tags = ["irregular_verb_error", "tense_error"] if family else ["tense_error"]
                        return "form_slip", tags
                    if prep_mismatch:
                        return "form_slip", ["preposition_error"]
                    if content_typo:
                        if attempt_number == 1:
                            return "typo", ["typo"]
                        return "form_slip", ["spelling_error"]
                # Only treat partial multi-word match as collocation_error when a CONTENT word actually matched
                if content_matched > 0:
                    return "form_slip", ["collocation_error"]
                return "miss", []

            # Different word count (e.g. omitted preposition "comply" for "comply with", or "put with" for "put up with")
            e_content = [t for t in e_tokens if t not in EN_FUNCTION_WORDS]
            if e_content:
                matched_content = 0
                for ec in e_content:
                    if any(
                        ut == ec
                        or self._is_regular_inflection_pair(ut, ec)
                        or (family and ut in family)
                        for ut in u_tokens
                    ):
                        matched_content += 1
                if matched_content == len(e_content):
                    return "form_slip", ["preposition_error"]
                if matched_content > 0 and len(u_tokens) >= 1:
                    return "form_slip", ["collocation_error"]
            return "miss", []

        # Single-word checks: check regular tense/number inflections BEFORE DL==1 typo forgiveness!
        if len(e_tokens) == 1 and len(u_tokens) == 1:
            if self._is_regular_inflection_pair(u, e):
                return "form_slip", ["tense_error"]
            # Two different inflections of one verb can be one edit apart (dedicates/dedicated).
            if (entry.pos.lower().rstrip('.') in {'v', 'verb', 'vt', 'vi'}
                    and _inflected_form(e, entry.headword) and _inflected_form(u, entry.headword)):
                return 'form_slip', ['tense_error']
            if len(e) >= 5 and e not in EN_FUNCTION_WORDS and damerau_levenshtein(u, e) == 1:
                if attempt_number == 1:
                    return "typo", ["typo"]
                return "form_slip", ["spelling_error"]

        return "miss", []

    def grade(
        self,
        user_answers: list[str],
        entry: EntryItem,
        context: ContextItem | None,
        card_type: CardType,
        settings: AppSettings,
        attempt_number: int = 1,
    ) -> GradeResult:
        if card_type == "form_drill":
            fields = self._get_form_drill_fields(entry)
            expected = [f["expected"] for f in fields]
            return self._grade_form_drill(user_answers, expected, entry, attempt_number)

        entry = for_context(entry, context)
        if context is None:
            expected = [entry.headword]
        else:
            expected = context.blank_answers or [context.target_form]

        padded_user = [normalize_spaces(user_answers[i]) if i < len(user_answers) else "" for i in range(len(expected))]
        diffs = [compute_diff_spans(u, e) for u, e in zip(padded_user, expected)]

        # Bare-cue mode check (single input box against headword, allowing omission of '...')
        if context is None and len(padded_user) == 1:
            cleaned_u = strip_edge_punct(padded_user[0]).lower()
            cleaned_no_dots = normalize_spaces(strip_edge_punct(entry.headword.replace("...", ""))).lower()
            cleaned_hw = strip_edge_punct(entry.headword).lower()
            if cleaned_u in (cleaned_hw, cleaned_no_dots) or equivalent_spelling(entry, cleaned_hw, cleaned_u):
                return GradeResult(
                    verdict="exact",
                    suggested_rating=3,
                    feedback_title="正确",
                    feedback_detail="",
                    expected_answers=[entry.headword],
                    user_answers=padded_user,
                    diff_spans=[compute_diff_spans(padded_user[0], entry.headword)],
                )
            expected = [normalize_spaces(entry.headword.replace("...", ""))]
            diffs = [compute_diff_spans(padded_user[0], expected[0])]

        blank_results = [
            self._check_single_blank(u, e, entry, attempt_number)
            for u, e in zip(padded_user, expected)
        ]
        verdicts = [r[0] for r in blank_results]
        all_tags: list[str] = []
        for _, tags in blank_results:
            for t in tags:
                if t not in all_tags:
                    all_tags.append(t)

        if all(v == "exact" for v in verdicts):
            return GradeResult(
                verdict="exact",
                suggested_rating=3,
                feedback_title="正确",
                feedback_detail="",
                expected_answers=expected,
                user_answers=padded_user,
                diff_spans=diffs,
            )

        relation = grade_lexical_relation(
            padded_user, entry, context, expected, lambda user, term: user.lower() == term.lower(), _inflected_form
        )
        if relation is not None:
            return relation

        if all(v in ("exact", "typo") for v in verdicts) and "typo" in verdicts:
            return GradeResult(
                verdict="typo",
                suggested_rating=3,
                diagnostics=["typo"],
                feedback_title="疑似手滑",
                feedback_detail="拼写差 1 处字符，请原地重敲确认。",
                expected_answers=expected,
                user_answers=padded_user,
                diff_spans=diffs,
                require_retype=True,
                free_retry=True,
            )

        # Partial multi-blank or morphology/preposition slip: require at least one CONTENT blank hit
        content_blank_indices = [
            i
            for i, exp in enumerate(expected)
            if any(tok not in EN_FUNCTION_WORDS for tok in strip_edge_punct(exp).lower().split(" ") if tok)
        ]
        if not content_blank_indices:
            content_blank_indices = list(range(len(expected)))
        has_content_hit = any(
            verdicts[i] in ("exact", "typo", "form_slip") for i in content_blank_indices
        )
        if ("form_slip" in verdicts and has_content_hit) or (len(expected) > 1 and has_content_hit):
            if len(expected) > 1 and "miss" in verdicts and "collocation_error" not in all_tags:
                all_tags.append("collocation_error")
            trigger_drill = "irregular_verb_error" in all_tags and self.supports_form_drill(entry)
            detail = f"词义正确，形式应为：{' ... '.join(expected)}。"
            if trigger_drill:
                detail = f"词义正确，本句应为 {' ... '.join(expected)}；形态卡已排入明日。"
            elif "preposition_error" in all_tags:
                detail = f"实词正确，介词搭配应为：{' ... '.join(expected)}。"
            return GradeResult(
                verdict="form_slip",
                suggested_rating=2,
                diagnostics=all_tags or ["form_slip"],
                feedback_title="词义对 · 形式有误",
                feedback_detail=detail,
                expected_answers=expected,
                user_answers=padded_user,
                diff_spans=diffs,
                require_retype=True,
                trigger_form_drill=trigger_drill,
            )

        return GradeResult(
            verdict="miss",
            suggested_rating=1,
            diagnostics=["recall_miss"],
            feedback_title="未命中",
            feedback_detail="",
            expected_answers=expected,
            user_answers=padded_user,
            diff_spans=[],
        )

    def _grade_form_drill(
        self,
        user_answers: list[str],
        expected: list[str],
        entry: EntryItem,
        attempt_number: int,
    ) -> GradeResult:
        padded_user = [normalize_spaces(user_answers[i]) if i < len(user_answers) else "" for i in range(len(expected))]
        diffs = [compute_diff_spans(u, e) for u, e in zip(padded_user, expected)]
        family = self._irregular_family_forms(entry)
        exact_all = True
        typo_only = True
        for u, e in zip(padded_user, expected):
            ul, el = strip_edge_punct(u).lower(), strip_edge_punct(e).lower()
            if ul == el or equivalent_spelling(entry, el, ul):
                continue
            exact_all = False
            # Never forgive genuine irregular verb confusions (bore/born, spoke/spoken, etc.) as free-retry typos!
            is_morph_confusion = (
                ul in family
                or self._is_regular_inflection_pair(ul, el)
                or (len(el) >= 4 and len(ul) >= 4 and ul[:-1] == el[:-1])
                or (len(el) >= 4 and ul == el[:-1] and el[-1] in {"e", "n", "d", "t"})
                or (len(ul) >= 4 and el == ul[:-1] and ul[-1] in {"e", "n", "d", "t"})
            )
            if not (attempt_number == 1 and len(el) >= 5 and not is_morph_confusion and damerau_levenshtein(ul, el) == 1):
                typo_only = False

        if exact_all:
            return GradeResult(
                verdict="exact",
                suggested_rating=3,
                feedback_title="正确",
                feedback_detail=f"{entry.headword} → {' · '.join(expected)}",
                expected_answers=expected,
                user_answers=padded_user,
                diff_spans=diffs,
            )
        if typo_only:
            return GradeResult(
                verdict="typo",
                suggested_rating=3,
                diagnostics=["typo"],
                feedback_title="疑似手滑",
                feedback_detail="拼写差 1 处字符，请重敲确认。",
                expected_answers=expected,
                user_answers=padded_user,
                diff_spans=diffs,
                require_retype=True,
                free_retry=True,
            )
        return GradeResult(
            verdict="miss",
            suggested_rating=1,
            diagnostics=["irregular_verb_error"],
            feedback_title="主干有误",
            feedback_detail=f"标准：{entry.headword} → {' · '.join(expected)}",
            expected_answers=expected,
            user_answers=padded_user,
            diff_spans=diffs,
            require_retype=True,
        )

    def audio_profile(self) -> dict[str, Any]:
        return {
            "kokoro_voice": "af_heart",
            "wikimedia_lang": "En-us",
        }

    def prompt_profile(self) -> dict[str, str]:
        return {
            "lang_focus": "英语（语种固定填 en）",
            "rules": (
                "1. 支持单词单义项与固定短语/短语动词（如 put up with、take ... for granted、bear a resemblance to）。仅在固定搭配中出现的引申义应直接建为完整短语词条，不要重复拆出同名裸单词。\n"
                "2. 英语不规则动词填写「动词变化: irregular | 过去式 | 过去分词」，规则动词可省略或写 regular。\n"
                "3. 间断短语双空用两个 ___ 挖空，答案用 ;; 分隔（如 take ;; for granted）。\n"
                "4. 中文释义、外文释义与近义词辨析中绝对不要出现目标词拼写或直接泄露答案。\n"
            ),
            "examples": (
                "===\n"
                "语种: en\n"
                "词目: evidently\n"
                "词性: adv.\n"
                "级别: B2\n"
                "音标: /ˈevɪdəntli/\n"
                "释义: 明显地；显然（据迹象推断）\n"
                "外文释义: used to say something appears true based on visible signs or evidence\n"
                "词源: 拉丁语 ex-（出）+ videre（看见），与 evidence（证据）同源\n"
                "例句: She was ___ exhausted after the overnight shift. | evidently | 经过通宵值班后，她显然精疲力竭了。 | | 0\n"
                "近义词: obviously => obviously 偏重「一眼就能看出或常识显而易见」；目标词更偏向「从迹象、表现或证据中推断得出」。\n"
                "近义词: clearly => clearly 侧重表达或画面「清晰不含糊」；目标词侧重基于线索作出的判断。\n"
                "例句: ___, the committee had never read the revised annex. | Evidently | 显然，委员会从未读过修订后的附件。 | 句首大写 | 0\n"
                "===\n"
                "语种: en\n"
                "词目: bear\n"
                "词性: v.\n"
                "级别: B2\n"
                "音标: /beə(r)/\n"
                "释义: 承受；忍受（成本、重担或痛苦）\n"
                "外文释义: to accept, endure, or take responsibility for something heavy or unpleasant\n"
                "词源: 古英语 beran（搬运、承受），与 burden（重担）同源\n"
                "动词变化: irregular | bore | borne\n"
                "例句: Small workshops cannot ___ the sudden rise in costs. | bear | 小型作坊承受不住成本的突然上涨。 | 原型 | 0\n"
                "近义词: afford => afford 专指经济上「支付得起」；目标词更广，既能接成本也能接重担或痛苦。\n"
                "例句: Throughout the crisis, local workers have ___ the heaviest burden. | borne | 危机期间当地工人承受了最沉重的负担。 | 现在完成时 | 1\n"
                "==="
            ),
        }
