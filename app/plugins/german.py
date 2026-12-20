"""German language plugin: strict article/preposition segmentation, strong verb gating,
optional submission-time ASCII umlaut/ß matching, and 5-tier grading.
"""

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
from app.core.usages import cue_gloss, bridge_gloss, bridge_only, for_context, zh_only
from app.plugins.base import (
    LanguagePlugin,
    compute_blank_word_counts,
    compute_diff_spans,
    damerau_levenshtein,
    expand_german_ascii,
    grade_lexical_relation,
    normalize_spaces,
    split_sentence_parts,
    strip_edge_punct,
)

DE_ARTICLES = {
    "der", "die", "das", "den", "dem", "des",
    "ein", "eine", "einen", "einem", "einer", "eines",
}
DE_NOM_ARTICLES = {"der", "die", "das"}
DE_PREPOSITIONS_AND_PREFIXES = {
    "an", "auf", "aus", "bei", "bis", "durch", "für", "gegen", "in", "mit",
    "nach", "ohne", "über", "um", "unter", "von", "vor", "zu", "ab", "ein",
    "weg", "zurück", "weiter", "her", "hin", "los", "statt", "teil", "vorbei",
    "zusammen", "wieder", "wegen", "trotz", "neben", "hinter", "gegenüber",
    "zwischen", "seit", "während", "hoch", "fest", "fort", "heim",
}
UMLAUT_CHARS = set("äöüÄÖÜß")
UMLAUT_PAIRS = {("a", "ä"), ("ä", "a"), ("o", "ö"), ("ö", "o"), ("u", "ü"), ("ü", "u")}


def _normalize_plural_expected(raw_plural: str) -> str:
    cleaned = normalize_spaces(raw_plural)
    if not cleaned:
        return ""
    parts = cleaned.split(" ")
    if len(parts) == 1:
        return f"die {cleaned}"
    return cleaned


def _is_missing_umlaut_only(u_low: str, e_low: str) -> bool:
    """Detect pure missing/extra umlaut errors (e.g. fahrt vs fährt) so they aren't excused as typos."""
    if len(u_low) != len(e_low):
        return False
    diffs = [(a, b) for a, b in zip(u_low, e_low) if a != b]
    return len(diffs) >= 1 and all(pair in UMLAUT_PAIRS for pair in diffs)


def match_german_token(
    user_tok: str,
    expected_tok: str,
    allow_ascii: bool,
    case_sensitive: bool = True,
) -> tuple[bool, str | None]:
    """Compare a German token with target-aware submission-time ASCII tolerance.

    Never mutates user input; only relaxes matching when expected_tok genuinely
    contains ä/ö/ü/ß AND the user explicitly enabled `german_ascii_grading`.
    """
    u = strip_edge_punct(user_tok)
    e = strip_edge_punct(expected_tok)
    if case_sensitive:
        if u == e:
            return True, None
    else:
        if u.lower() == e.lower():
            return True, None

    if allow_ascii and any(ch in UMLAUT_CHARS for ch in e):
        u_ascii = expand_german_ascii(u)
        e_ascii = expand_german_ascii(e)
        matched = (u_ascii == e_ascii) if case_sensitive else (u_ascii.lower() == e_ascii.lower())
        if matched:
            if "ß" in e and "ss" in u.lower():
                return True, f"已按设置识别 `ss` 为 `ß`（标准拼写：{e}，长元音/双元音后用 ß）"
            return True, f"已按设置识别 ASCII 变音转写（标准拼写：{e}）"
    return False, None


class GermanPlugin(LanguagePlugin):
    code = "de"
    display_name = "Deutsch"
    native_label = "德语 · Deutsch"
    special_chars = ["ä", "ö", "ü", "ß", "Ä", "Ö", "Ü"]
    supports_ascii_grading = True

    def supports_form_drill(self, entry: EntryItem) -> bool:
        morph = entry.morphology or {}
        # Nouns with gender (plural optional for singular-only nouns like die See)
        if morph.get("gender") and (morph.get("lemma") or " " in entry.headword):
            return True
        # Strong / mixed / irregular verbs (explicitly skips regular weak verbs!)
        if morph.get("verb_class") in {"strong", "mixed", "irregular"}:
            if morph.get("pres_3sg") and morph.get("praeteritum") and morph.get("partizip_ii"):
                return True
        return False

    def _get_form_drill_fields(self, entry: EntryItem) -> tuple[str, list[dict[str, str]]]:
        morph = entry.morphology or {}
        if morph.get("gender") and (morph.get("lemma") or " " in entry.headword):
            lemma = morph.get("lemma") or entry.headword.split(" ")[-1]
            plural_norm = _normalize_plural_expected(str(morph.get("plural") or ""))
            fields = [
                {
                    "key": "nom_sg",
                    "label": "单数第一格（冠词 + 名词）",
                    "placeholder": "如 der Tisch",
                    "expected": f"{morph['gender']} {lemma}",
                }
            ]
            if plural_norm:
                fields.append(
                    {
                        "key": "plural",
                        "label": "复数形式（die + 复数）",
                        "placeholder": "如 die Tische",
                        "expected": plural_norm,
                    }
                )
                prompt = f"名词形态专项 —— 请写出「{entry.gloss_zh}」的第一格定冠词+名词及复数形式："
            else:
                prompt = f"名词形态专项 —— 请写出「{entry.gloss_zh}」的第一格定冠词+名词（通常仅用单数）："
            return prompt, fields
        if morph.get("verb_class") in {"strong", "mixed", "irregular"}:
            aux = morph.get("perfekt_aux", "hat")
            p2 = morph.get("partizip_ii", "")
            inf = morph.get("infinitive") or entry.headword
            return (
                f"强变化动词四主干专项 —— 原型 {inf}（{entry.gloss_zh}），请补齐三项核心主干：",
                [
                    {
                        "key": "pres_3sg",
                        "label": "现在时三单 (er/sie/es)",
                        "placeholder": "如 nimmt / nimmt mit",
                        "expected": str(morph.get("pres_3sg", "")),
                    },
                    {
                        "key": "praeteritum",
                        "label": "过去时 (Präteritum)",
                        "placeholder": "如 nahm / nahm mit",
                        "expected": str(morph.get("praeteritum", "")),
                    },
                    {
                        "key": "perfekt",
                        "label": "完成时（助动词 + 过去分词）",
                        "placeholder": "如 hat genommen / ist gefahren",
                        "expected": f"{aux} {p2}".strip(),
                    },
                ],
            )
        return "", []

    def build_stage0_preview(
        self, entry: EntryItem, root_entry: EntryItem | None = None
    ) -> dict[str, Any]:
        morph = entry.morphology or {}
        principal_parts: list[str] = []
        if morph.get("pres_3sg") and morph.get("praeteritum") and morph.get("partizip_ii"):
            aux = morph.get("perfekt_aux", "hat")
            principal_parts = [
                str(morph.get("pres_3sg")),
                str(morph.get("praeteritum")),
                f"{aux} {morph.get('partizip_ii')}",
            ]
        noun_forms = None
        if morph.get("gender"):
            lemma = morph.get("lemma") or entry.headword.split(" ")[-1]
            noun_forms = {
                "singular": f"{morph['gender']} {lemma}",
                "plural": _normalize_plural_expected(str(morph.get("plural") or "")) or "仅单数",
                "gender": str(morph["gender"]),
            }
        sample_ctx = None
        if entry.contexts:
            tier0 = [c for c in entry.contexts if c.inflection_tier == 0]
            ctx = tier0[0] if tier0 else entry.contexts[0]
            filled = ctx.sentence
            for ans in ctx.blank_answers or [ctx.target_form]:
                filled = filled.replace("___", ans, 1)
            sample_ctx = {
                "sentence_filled": filled,
                "translation_zh": ctx.translation_zh,
                "translation_en": ctx.translation_en,
                "usage_id": ctx.usage_id,
            }
        root_family = None
        if root_entry:
            rm = root_entry.morphology or {}
            root_parts = []
            if rm.get("pres_3sg") and rm.get("praeteritum") and rm.get("partizip_ii"):
                root_parts = [
                    str(rm.get("pres_3sg")),
                    str(rm.get("praeteritum")),
                    f"{rm.get('perfekt_aux', 'hat')} {rm.get('partizip_ii')}",
                ]
            root_family = {
                "headword": root_entry.headword,
                "gloss_zh": root_entry.gloss_zh,
                "principal_parts": root_parts,
            }
        return {
            "headword": entry.headword,
            "ipa": entry.ipa,
            "pos": entry.pos,
            "cefr_level": entry.cefr_level,
            "gloss_zh": entry.gloss_zh,
            "gloss_l2": entry.gloss_l2,
            "bridge_lang": entry.extra_fields.get('bridge_lang', 'zh'),
            "gloss_bridge": bridge_gloss(entry),
            "false_friends": entry.extra_fields.get('false_friends', {}),
            "usages": entry.extra_fields.get('usages', []),
            "etymology_note": entry.etymology_note,
            "cognates": entry.cognates,
            "verb_class": morph.get("verb_class"),
            "separable": bool(morph.get("separable")),
            "prefix": morph.get("prefix"),
            "case_gov": morph.get("case_gov"),
            "principal_parts": principal_parts,
            "noun_forms": noun_forms,
            "root_family": root_family,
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
                bridge_lang=entry.extra_fields.get('bridge_lang', 'zh'),
                bridge_only=bridge_only(entry),
                special_chars=self.special_chars,
                encode_preview=self.build_stage0_preview(entry, root_entry),
            )

        if mode == "form_drill":
            prompt, fields = self._get_form_drill_fields(entry)
            expected = [f["expected"] for f in fields]
            aux_idx = {i for i, f in enumerate(fields) if f["key"] == "perfekt"}
            hint_texts, skeletons = self._build_hint_ladder(
                entry, None, expected, hint_level, root_entry, mask_aux_indices=aux_idx
            )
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
                form_prompt=prompt,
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
        bridge_lang = entry.extra_fields.get('bridge_lang', 'zh')
        show_bridge = (card.stage < 2 and mode != 'bare_cue') or not entry.gloss_l2.strip()
        definitions = dict(bridge_lang=bridge_lang, bridge_only=bridge_only(entry), zh_only=zh_only(entry),
                           gloss_bridge=cue_gloss(entry, bridge_gloss(entry)) if show_bridge else None,
                           gloss_zh=cue_gloss(entry, entry.gloss_zh) if show_bridge and bridge_lang == 'zh' else None,
                           gloss_l2=None if show_bridge else cue_gloss(entry, entry.gloss_l2))

        if mode == "bare_cue":
            base_hw = entry.headword.split("+")[0].strip()
            hint_texts, skeletons = self._build_hint_ladder(entry, None, [base_hw], hint_level, root_entry)
            morph = entry.morphology or {}
            fragment = None
            if morph.get("case_gov"):
                case_only = morph["case_gov"].split("+")[-1].strip() if "+" in str(morph["case_gov"]) else ""
                fragment = f"动词配价（支配 {case_only}）" if case_only else "动词配价表达"
            elif morph.get("gender"):
                fragment = "冠词 + 名词（第一格）"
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
                blank_word_counts=compute_blank_word_counts([base_hw]),
                blank_placeholders=["直接写出目标德语表达（无例句拐杖）"],
                tense_hint="撤例句直出",
                **definitions,
                collocation_hint=fragment,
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
        placeholders = []
        if len(expected) == 1:
            placeholders = ["输入德语目标形式"]
        else:
            placeholders = [f"空 {i + 1}" for i in range(len(expected))]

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
            blank_placeholders=placeholders,
            tense_hint=context.tense_hint,
            **definitions,
            collocation_hint=context.collocation_hint if hint_level >= 1 else None,
            special_chars=self.special_chars,
            hint_level=hint_level,
            hint_texts=hint_texts,
            skeleton_hints=skeletons,
            is_retest=is_retest,
            retest_reason=retest_reason,
        )

    def _german_verb_family_forms(self, entry: EntryItem) -> set[str]:
        """Collect legitimate & naive-regularized verb forms belonging to the same verb lemma."""
        morph = entry.morphology or {}
        inf = str(morph.get("infinitive") or "").lower().strip()
        if not inf:
            hw = entry.headword.lower().strip()
            if " " not in hw:
                inf = hw
            else:
                return set()

        prefix = str(morph.get("prefix") or "").lower().strip()
        base_inf = inf[len(prefix):] if (prefix and inf.startswith(prefix)) else inf
        stem = base_inf[:-2] if base_inf.endswith("en") else (base_inf[:-1] if base_inf.endswith("n") else base_inf)

        forms: set[str] = {inf, base_inf}
        for key in ("pres_3sg", "praeteritum", "partizip_ii"):
            val = morph.get(key)
            if val:
                raw = str(val).lower().strip()
                forms.add(raw)
                parts = raw.split(" ")
                first = parts[0]
                forms.add(first)
                if len(parts) > 1:
                    forms.add(parts[-1])
                # 2sg from pres_3sg (nimmt -> nimmst, fährt -> fährst)
                if key == "pres_3sg" and first.endswith("t") and len(first) >= 3:
                    forms.add(f"{first[:-1]}st")
                # Plural & 2sg/2pl from Präteritum (nahm -> nahmen/nahmst/nahmt)
                if key == "praeteritum" and len(first) >= 3:
                    forms.update({f"{first}en", f"{first}st", f"{first}t", f"{first}est", f"{first}et"})

        if len(stem) >= 2:
            endings = ("e", "st", "t", "en", "te", "test", "ten", "tet", "est", "et", "ete", "eten", "etet")
            for ending in endings:
                forms.add(f"{stem}{ending}")
                if prefix:
                    forms.add(f"{prefix}{stem}{ending}")
            forms.update({f"ge{stem}t", f"ge{stem}et", f"ge{stem}en"})
            if prefix:
                forms.update({f"{prefix}ge{stem}t", f"{prefix}ge{stem}et", f"{prefix}ge{stem}en"})
        return forms

    def _grade_noun_phrase_blank(
        self,
        user_raw: str,
        expected_raw: str,
        allow_ascii: bool,
        attempt_number: int,
        allow_typo: bool = True,
    ) -> tuple[str, list[str], str | None]:
        """Strict lexical segmentation for German `[article] + [Noun]`."""
        u_clean = strip_edge_punct(user_raw)
        e_clean = strip_edge_punct(expected_raw)
        e_tokens = [t for t in e_clean.split(" ") if t]
        u_tokens = [t for t in u_clean.split(" ") if t]
        if not u_tokens or not e_tokens:
            return "miss", [], None

        # Guard single-token expected nouns (e.g. legacy plural without "die ")
        if len(e_tokens) < 2:
            ok, note = match_german_token(u_clean, e_clean, allow_ascii, case_sensitive=True)
            if ok:
                return "exact", [], note
            ok_ci, note_ci = match_german_token(u_clean, e_clean, allow_ascii, case_sensitive=False)
            if ok_ci:
                return "form_slip", ["capitalization_error"], note_ci
            return "miss", [], None

        e_art, e_noun = e_tokens[0], e_tokens[1]

        # Case A: User omitted article entirely (e.g. typed "Tisch" instead of "der Tisch")
        if len(u_tokens) == 1:
            matched_ci, notice = match_german_token(u_tokens[0], e_noun, allow_ascii, case_sensitive=False)
            if matched_ci:
                return "form_slip", ["missing_article"], notice
            u_cmp = expand_german_ascii(u_tokens[0].lower()) if allow_ascii else u_tokens[0].lower()
            e_cmp = expand_german_ascii(e_noun.lower()) if allow_ascii else e_noun.lower()
            if len(e_noun) >= 5 and damerau_levenshtein(u_cmp, e_cmp) == 1:
                return "form_slip", ["missing_article"], None
            return "miss", [], None

        if len(u_tokens) != 2:
            return "miss", [], None

        u_art, u_noun = u_tokens[0], u_tokens[1]
        art_exact = u_art.lower() == e_art.lower()

        # Check noun stem match (case-sensitive, then case-insensitive, then typo)
        noun_exact, notice = match_german_token(u_noun, e_noun, allow_ascii, case_sensitive=True)
        noun_ci, notice_ci = match_german_token(u_noun, e_noun, allow_ascii, case_sensitive=False)

        if art_exact and noun_exact:
            return "exact", [], notice

        if art_exact and noun_ci and not noun_exact:
            return "form_slip", ["capitalization_error"], notice_ci

        # Article is WRONG (ZERO typo tolerance on articles: den Tisch != der Tisch!)
        if not art_exact and noun_ci:
            tags: list[str] = []
            if u_art.lower() in DE_ARTICLES and u_art.lower() not in DE_NOM_ARTICLES and e_art.lower() in DE_NOM_ARTICLES:
                tags.append("case_error")
            else:
                tags.append("gender_error")
            if not noun_exact:
                tags.append("capitalization_error")
            return "form_slip", tags, notice_ci

        # Article is exact, check content-stem typo (length >= 5, DL == 1, preserving capitalization check!)
        if art_exact and len(e_noun) >= 5:
            u_cmp = expand_german_ascii(u_noun.lower()) if allow_ascii else u_noun.lower()
            e_cmp = expand_german_ascii(e_noun.lower()) if allow_ascii else e_noun.lower()
            is_near = damerau_levenshtein(u_noun.lower(), e_noun.lower()) == 1 or (
                allow_ascii and damerau_levenshtein(u_cmp, e_cmp) == 1
            )
            if is_near:
                cap_wrong = bool(e_noun and e_noun[0].isupper() and (not u_noun or not u_noun[0].isupper()))
                if cap_wrong:
                    return "form_slip", ["capitalization_error", "spelling_error"], None
                if allow_typo and attempt_number == 1 and not _is_missing_umlaut_only(u_noun.lower(), e_noun.lower()):
                    return "typo", ["typo"], None
                return "form_slip", ["spelling_error"], None

        # Wrong article + near-miss noun
        if not art_exact and len(e_noun) >= 5 and damerau_levenshtein(u_noun.lower(), e_noun.lower()) == 1:
            return "form_slip", ["gender_error", "spelling_error"], None

        return "miss", [], None

    def _grade_single_blank(
        self,
        user_raw: str,
        expected_raw: str,
        entry: EntryItem,
        allow_ascii: bool,
        attempt_number: int,
    ) -> tuple[str, list[str], str | None]:
        u_clean = strip_edge_punct(user_raw)
        e_clean = strip_edge_punct(expected_raw)
        if not u_clean or not e_clean:
            return "miss", [], None

        e_tokens = e_clean.split(" ")

        # 1. German [Article] + [Noun] phrase (e.g. "der Tisch", "die Straße", "die Tische")
        if len(e_tokens) == 2 and e_tokens[0].lower() in DE_ARTICLES:
            return self._grade_noun_phrase_blank(u_clean, e_clean, allow_ascii, attempt_number)

        # 2. Multi-word phrase / chunk (e.g. "eine Rolle spielen", "eine Rolle")
        if len(e_tokens) > 1:
            u_tokens = u_clean.split(" ")
            if len(u_tokens) == len(e_tokens):
                notices: list[str] = []
                all_exact = True
                has_func_err = False
                has_cap_err = False
                has_typo = False
                has_miss = False
                content_matched = 0
                for tok_idx, (ut, et) in enumerate(zip(u_tokens, e_tokens)):
                    is_func_tok = et.lower() in DE_ARTICLES or et.lower() in DE_PREPOSITIONS_AND_PREFIXES
                    # Sentence-start non-noun tokens (e.g. "Eine" at position 0) are not German noun capitalization
                    is_noun_cap = bool(et) and et[0].isupper() and not (tok_idx == 0 and is_func_tok)
                    ok, note = match_german_token(ut, et, allow_ascii, case_sensitive=is_noun_cap)
                    if ok:
                        if note:
                            notices.append(note)
                        if not is_func_tok:
                            content_matched += 1
                        continue
                    all_exact = False
                    if is_noun_cap:
                        ok_ci, note_ci = match_german_token(ut, et, allow_ascii, case_sensitive=False)
                        if ok_ci:
                            has_cap_err = True
                            content_matched += 1
                            if note_ci:
                                notices.append(note_ci)
                            continue
                    if is_func_tok:
                        has_func_err = True
                    elif len(et) >= 5:
                        u_cmp = expand_german_ascii(ut.lower()) if allow_ascii else ut.lower()
                        e_cmp = expand_german_ascii(et.lower()) if allow_ascii else et.lower()
                        if damerau_levenshtein(ut.lower(), et.lower()) == 1 or (
                            allow_ascii and damerau_levenshtein(u_cmp, e_cmp) == 1
                        ):
                            has_typo = True
                            content_matched += 1
                        else:
                            has_miss = True
                    else:
                        has_miss = True
                merged_note = "；".join(notices) if notices else None
                if all_exact:
                    return "exact", [], merged_note
                if content_matched == 0:
                    return "miss", [], None
                if not has_miss and not has_func_err and not has_cap_err and has_typo:
                    if attempt_number == 1:
                        return "typo", ["typo"], merged_note
                    return "form_slip", ["spelling_error"], merged_note
                if not has_miss:
                    tags = []
                    if has_func_err:
                        tags.append("case_error")
                    if has_cap_err:
                        tags.append("capitalization_error")
                    if has_typo:
                        tags.append("spelling_error")
                    return "form_slip", tags or ["form_slip"], merged_note
            return "miss", [], None

        # 3. Single token (preposition / separable prefix / verb / noun / adj)
        is_func = e_clean.lower() in DE_ARTICLES or e_clean.lower() in DE_PREPOSITIONS_AND_PREFIXES
        is_noun = e_clean[0].isupper() and entry.pos.lower().startswith("n")
        ok, note = match_german_token(u_clean, e_clean, allow_ascii, case_sensitive=is_noun)
        if ok:
            return "exact", [], note

        if is_noun:
            ok_ci, note_ci = match_german_token(u_clean, e_clean, allow_ascii, case_sensitive=False)
            if ok_ci:
                return "form_slip", ["capitalization_error"], note_ci

        # Zero typo tolerance on prepositions, articles, and separable prefixes!
        if is_func:
            if u_clean.lower() in DE_PREPOSITIONS_AND_PREFIXES:
                return "form_slip", ["preposition_error"], None
            if u_clean.lower() in DE_ARTICLES:
                return "form_slip", ["case_error"], None
            return "miss", [], None

        # Strong / mixed / regular verb family check (NEVER misclassify as "doesn't know word")
        verb_forms = self._german_verb_family_forms(entry)
        u_low = u_clean.lower()
        u_expanded = expand_german_ascii(u_low)
        if verb_forms and (u_low in verb_forms or (allow_ascii and any(expand_german_ascii(vf) == u_expanded for vf in verb_forms))):
            morph = entry.morphology or {}
            prefix = str(morph.get("prefix") or "").lower().strip()
            e_low = e_clean.lower()
            # Distinguish missing separable prefix (e.g. typed "nehmen" for "mitnehmen") from stem error!
            if prefix and morph.get("separable") and e_low.startswith(prefix) and u_low == e_low[len(prefix):]:
                return "form_slip", ["separable_prefix_error"], None
            tags: list[str] = []
            if morph.get("verb_class") in {"strong", "mixed", "irregular"}:
                tags.append("strong_verb_stem_error")
            else:
                tags.append("tense_error")
            return "form_slip", tags, None

        # Content word typo check: length >= 5, DL == 1, not a function word, umlaut omission, or verb family form
        if len(e_clean) >= 5:
            e_low = e_clean.lower()
            e_ascii = expand_german_ascii(e_low) if allow_ascii else e_low
            if damerau_levenshtein(u_low, e_low) == 1 or (allow_ascii and damerau_levenshtein(u_expanded, e_ascii) == 1):
                if is_noun and not u_clean[0].isupper():
                    return "form_slip", ["capitalization_error", "spelling_error"], None
                if _is_missing_umlaut_only(u_low, e_low):
                    return "form_slip", ["spelling_error"], None
                if attempt_number == 1:
                    return "typo", ["typo"], None
                return "form_slip", ["spelling_error"], None

        return "miss", [], None

    def grade(
        self,
        user_answers: list[str],
        entry: EntryItem,
        context: ContextItem | None,
        card_type: CardType,
        settings: AppSettings,
        attempt_number: int = 1,
    ) -> GradeResult:
        allow_ascii = settings.german_ascii_grading

        if card_type == "form_drill":
            _, fields = self._get_form_drill_fields(entry)
            expected = [f["expected"] for f in fields]
            return self._grade_form_drill(user_answers, expected, entry, allow_ascii, attempt_number)

        entry = for_context(entry, context)
        if context is None:
            # Bare-cue mode: accept clean headword without "+ Akk / + Dat" annotation
            base_hw = entry.headword.split("+")[0].strip()
            expected = [base_hw]
        else:
            expected = context.blank_answers or [context.target_form]

        padded_user = [normalize_spaces(user_answers[i]) if i < len(user_answers) else "" for i in range(len(expected))]

        if context is None and len(padded_user) == 1 and "+" in entry.headword:
            # Allow user who explicitly typed full valency notation "sich erinnern an + Akk"
            ok_full, note_full = match_german_token(padded_user[0], entry.headword, allow_ascii, case_sensitive=False)
            if ok_full:
                return GradeResult(
                    verdict="exact",
                    suggested_rating=3,
                    feedback_title="正确",
                    feedback_detail="",
                    expected_answers=[entry.headword],
                    user_answers=padded_user,
                    diff_spans=[compute_diff_spans(padded_user[0], entry.headword)],
                    ascii_notice=note_full,
                )

        diffs = [compute_diff_spans(u, e) for u, e in zip(padded_user, expected)]

        blank_results = [
            self._grade_single_blank(u, e, entry, allow_ascii, attempt_number)
            for u, e in zip(padded_user, expected)
        ]
        verdicts = [r[0] for r in blank_results]
        all_tags: list[str] = []
        notices: list[str] = []
        for _, tags, note in blank_results:
            for t in tags:
                if t not in all_tags:
                    all_tags.append(t)
            if note and note not in notices:
                notices.append(note)
        ascii_notice = "；".join(notices) if notices else None

        if all(v == "exact" for v in verdicts):
            detail = ""
            if entry.morphology.get("verb_class") in {"strong", "mixed"} and context and context.inflection_tier > 0:
                detail = f"{entry.headword} → {' ... '.join(expected)}"
            return GradeResult(
                verdict="exact",
                suggested_rating=3,
                feedback_title="正确",
                feedback_detail=detail,
                expected_answers=expected,
                user_answers=padded_user,
                diff_spans=diffs,
                ascii_notice=ascii_notice,
            )

        relation = grade_lexical_relation(
            padded_user, entry, context, expected,
            lambda user, term: match_german_token(user, term, allow_ascii, case_sensitive=False)[0],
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
                ascii_notice=ascii_notice,
            )

        # Multi-blank separable verb / valency frame: distinguish content slots vs function slots regardless of order
        morph = entry.morphology or {}
        sep_prefix = str(morph.get("prefix") or "").lower().strip()
        content_indices = [
            i
            for i, exp in enumerate(expected)
            if strip_edge_punct(exp).lower() not in DE_PREPOSITIONS_AND_PREFIXES
            and strip_edge_punct(exp).lower() not in DE_ARTICLES
        ]
        if not content_indices:
            content_indices = list(range(len(expected)))
        has_content_hit = any(verdicts[i] in ("exact", "typo", "form_slip") for i in content_indices)

        if len(expected) > 1:
            if not has_content_hit:
                # Only preposition/prefix matched (or wrong preposition typed while verb missed) -> MISS!
                return GradeResult(
                    verdict="miss",
                    suggested_rating=1,
                    diagnostics=["recall_miss"],
                    feedback_title="未命中",
                    feedback_detail=f"原型：{entry.headword}",
                    expected_answers=expected,
                    user_answers=padded_user,
                    diff_spans=[],
                )
            for idx, (exp_slot, v_slot) in enumerate(zip(expected, verdicts)):
                if idx in content_indices or v_slot == "exact":
                    continue
                exp_low = strip_edge_punct(exp_slot).lower()
                if sep_prefix and exp_low == sep_prefix:
                    if "separable_prefix_error" not in all_tags:
                        all_tags.append("separable_prefix_error")
                elif exp_low in DE_PREPOSITIONS_AND_PREFIXES:
                    if "preposition_error" not in all_tags:
                        all_tags.append("preposition_error")

        if ("form_slip" in verdicts and has_content_hit) or (len(expected) > 1 and has_content_hit):
            trigger_drill = self.supports_form_drill(entry) and any(
                t in all_tags
                for t in ("gender_error", "missing_article", "case_error", "plural_error", "strong_verb_stem_error", "tense_error", "aux_verb_error")
            )
            full_expected = " ... ".join(expected)
            drill_note = "；形态卡已排入明日。" if trigger_drill else "。"
            detail = f"词义正确，形式应为：{full_expected}。"
            if "gender_error" in all_tags or "missing_article" in all_tags:
                pl = _normalize_plural_expected(str(morph.get("plural") or ""))
                pl_note = f"（复数 {pl}）" if pl else ""
                detail = f"词干正确，应为 {full_expected}{pl_note}{drill_note}"
            elif "separable_prefix_error" in all_tags:
                detail = f"动词词干正确，可分前缀搭配应为：{full_expected}（{entry.headword}）。"
            elif "strong_verb_stem_error" in all_tags or "tense_error" in all_tags:
                detail = f"词族正确（{entry.headword}），本句应为 {full_expected}{drill_note}"
            elif "preposition_error" in all_tags or "case_error" in all_tags:
                detail = f"词干正确，搭配应为 {full_expected}（{entry.headword}）。"
            elif "capitalization_error" in all_tags:
                detail = f"名词首字母需大写：{full_expected}"

            return GradeResult(
                verdict="form_slip",
                suggested_rating=2,
                diagnostics=all_tags or ["form_slip"],
                feedback_title="词义对 · 形态有误",
                feedback_detail=detail,
                expected_answers=expected,
                user_answers=padded_user,
                diff_spans=diffs,
                require_retype=True,
                trigger_form_drill=trigger_drill,
                ascii_notice=ascii_notice,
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
        allow_ascii: bool,
        attempt_number: int,
    ) -> GradeResult:
        padded_user = [normalize_spaces(user_answers[i]) if i < len(user_answers) else "" for i in range(len(expected))]
        diffs = [compute_diff_spans(u, e) for u, e in zip(padded_user, expected)]
        morph = entry.morphology or {}
        is_noun = bool(morph.get("gender") and (morph.get("lemma") or " " in entry.headword))
        verb_forms = self._german_verb_family_forms(entry) if not is_noun else set()

        tags: list[str] = []
        notices: list[str] = []
        exact_all = True
        typo_only = True

        for idx, (u, e) in enumerate(zip(padded_user, expected)):
            u_clean = strip_edge_punct(u)
            e_clean = strip_edge_punct(e)
            if is_noun:
                # Plural slot (idx == 1) must NEVER forgive missing plural suffix (-e/-n/-s) as typo!
                verdict, t, note = self._grade_noun_phrase_blank(
                    u_clean, e_clean, allow_ascii, attempt_number, allow_typo=(idx == 0)
                )
                if note:
                    notices.append(note)
                if verdict == "exact":
                    continue
                exact_all = False
                if verdict != "typo":
                    typo_only = False
                if idx == 1:
                    tags.append("plural_error")
                else:
                    tags.extend(t or ["gender_error"])
            else:
                # Verb 3 principal parts: pres_3sg, praeteritum, "hat/ist + partizip_ii"
                if idx == 2 and " " in e_clean:
                    e_aux, e_p2 = e_clean.split(" ", 1)
                    u_parts = u_clean.split(" ", 1)
                    if len(u_parts) == 2:
                        u_aux, u_p2 = u_parts[0], u_parts[1]
                        ok_p2, note = match_german_token(u_p2, e_p2, allow_ascii, case_sensitive=False)
                        if note:
                            notices.append(note)
                        if u_aux.lower() == e_aux.lower() and ok_p2:
                            continue
                        exact_all = False
                        if u_aux.lower() != e_aux.lower():
                            tags.append("aux_verb_error")
                            typo_only = False
                        else:
                            u_p2_cmp = expand_german_ascii(u_p2.lower()) if allow_ascii else u_p2.lower()
                            e_p2_cmp = expand_german_ascii(e_p2.lower()) if allow_ascii else e_p2.lower()
                            is_morph_err = (
                                u_p2.lower() in verb_forms
                                or _is_missing_umlaut_only(u_p2.lower(), e_p2.lower())
                            )
                            is_near = damerau_levenshtein(u_p2.lower(), e_p2.lower()) == 1 or (
                                allow_ascii and damerau_levenshtein(u_p2_cmp, e_p2_cmp) == 1
                            )
                            if len(e_p2) >= 5 and attempt_number == 1 and not is_morph_err and is_near:
                                pass
                            else:
                                tags.append("strong_verb_stem_error")
                                typo_only = False
                    else:
                        exact_all = False
                        typo_only = False
                        tags.append("aux_verb_error")
                else:
                    ok, note = match_german_token(u_clean, e_clean, allow_ascii, case_sensitive=False)
                    if note:
                        notices.append(note)
                    if ok:
                        continue
                    exact_all = False
                    # Separable form (e.g. "nimmt auf", "fängt an"): zero typo tolerance on prefix!
                    if " " in e_clean:
                        e_verb, e_pref = e_clean.rsplit(" ", 1)
                        u_parts = u_clean.rsplit(" ", 1)
                        if len(u_parts) == 2:
                            u_verb, u_pref = u_parts[0], u_parts[1]
                            if u_pref.lower() != e_pref.lower():
                                typo_only = False
                                tags.append("separable_prefix_error")
                                continue
                            u_v_cmp = expand_german_ascii(u_verb.lower()) if allow_ascii else u_verb.lower()
                            e_v_cmp = expand_german_ascii(e_verb.lower()) if allow_ascii else e_verb.lower()
                            is_morph_err = (
                                u_verb.lower() in verb_forms
                                or _is_missing_umlaut_only(u_verb.lower(), e_verb.lower())
                            )
                            is_near = damerau_levenshtein(u_verb.lower(), e_verb.lower()) == 1 or (
                                allow_ascii and damerau_levenshtein(u_v_cmp, e_v_cmp) == 1
                            )
                            if len(e_verb) >= 5 and attempt_number == 1 and not is_morph_err and is_near:
                                continue
                        typo_only = False
                        tags.append("strong_verb_stem_error")
                    else:
                        u_cmp = expand_german_ascii(u_clean.lower()) if allow_ascii else u_clean.lower()
                        e_cmp = expand_german_ascii(e_clean.lower()) if allow_ascii else e_clean.lower()
                        is_morph_err = (
                            u_clean.lower() in verb_forms
                            or _is_missing_umlaut_only(u_clean.lower(), e_clean.lower())
                        )
                        is_near = damerau_levenshtein(u_clean.lower(), e_clean.lower()) == 1 or (
                            allow_ascii and damerau_levenshtein(u_cmp, e_cmp) == 1
                        )
                        if len(e_clean) >= 5 and attempt_number == 1 and not is_morph_err and is_near:
                            pass
                        else:
                            typo_only = False
                            tags.append("strong_verb_stem_error")

        ascii_notice = "；".join(dict.fromkeys(notices)) if notices else None
        unique_tags = list(dict.fromkeys(tags))

        if exact_all:
            return GradeResult(
                verdict="exact",
                suggested_rating=3,
                feedback_title="正确",
                feedback_detail=" · ".join(expected),
                expected_answers=expected,
                user_answers=padded_user,
                diff_spans=diffs,
                ascii_notice=ascii_notice,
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
                ascii_notice=ascii_notice,
            )

        return GradeResult(
            verdict="miss",
            suggested_rating=1,
            diagnostics=unique_tags or ["form_slip"],
            feedback_title="形态有误",
            feedback_detail=f"标准：{' · '.join(expected)}",
            expected_answers=expected,
            user_answers=padded_user,
            diff_spans=diffs,
            require_retype=True,
            ascii_notice=ascii_notice,
        )

    def prompt_profile(self) -> dict[str, str]:
        return {
            "lang_focus": "德语（语种固定填 de）",
            "rules": (
                "1. 德语名词词目必须带第一格定冠词（如 der Mann / die Straße / das Ergebnis），并填写「名词复数: die ...」（仅用单数的名词可留空）。\n"
                "2. 德语名词例句优先使用第一格（Nominativ），用状语前置倒装避免冠词在句首大写。\n"
                "3. 德语动词词目写不定式原型；强变化/混合/不规则动词必须写「动词变化: strong | 三单 | 过去时 | hat/ist 过去分词」，可分动词加写「可分前缀: ...」，规则弱变化只需写「动词变化: regular」。\n"
                "4. 可分动词或配价双空例句用两个 ___ 挖空，答案用 ;; 分隔（如 nimmt ;; mit）。\n"
                "5. 若与英语存在明确同源关系（如 street ↔ Straße），可写在「同源词」或「词源」作为辅助记忆锚点，但词条本身严格保持德语；中文释义与近义词辨析中绝不泄露德语答案或冠词性别。\n"
            ),
            "examples": (
                "===\n语种: de\n词目: <德语词目>\n释义: <一个义项>\n"
                "例句: <场景一 ___> | <答案> | <译文> | | 0\n"
                "例句: <场景二 ___> | <答案> | <译文> | | 0\n==="
            ),
        }
