"""German language plugin: strict article/preposition segmentation, strong verb gating,
optional submission-time ASCII umlaut/ß matching, and 5-tier grading.
"""

from __future__ import annotations

import re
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
DE_DRILL_VERB_LABELS = {
    "strong": "强变化动词",
    "mixed": "混合变化动词（不规则弱变化）",
    "irregular": "不规则动词",
    "modal": "情态动词",
}
DE_PRINCIPAL_PART_KEYS = ("pres_3sg", "praeteritum", "perfekt_aux", "partizip_ii")
DE_PERFECT_AUX_FORMS = {
    "haben", "habe", "hast", "hat", "habt", "hatte", "hattest", "hatten", "hattet",
    "sein", "bin", "bist", "ist", "sind", "seid", "war", "warst", "waren", "wart",
}
DE_PREPOSITIONS_AND_PREFIXES = {
    "an", "auf", "aus", "bei", "bis", "durch", "für", "gegen", "in", "mit",
    "nach", "ohne", "über", "um", "unter", "von", "vor", "zu", "ab", "ein",
    "weg", "zurück", "weiter", "her", "hin", "los", "statt", "teil", "vorbei",
    "zusammen", "wieder", "wegen", "trotz", "neben", "hinter", "gegenüber",
    "zwischen", "seit", "während", "hoch", "fest", "fort", "heim",
}
UMLAUT_CHARS = set("äöüÄÖÜß")
UMLAUT_PAIRS = {("a", "ä"), ("ä", "a"), ("o", "ö"), ("ö", "o"), ("u", "ü"), ("ü", "u")}


def noun_prompt(lang: str, hint: str | None) -> str | None:
    """Only pass a standard German noun label to other blind exercises."""
    if lang == 'de' and re.fullmatch(r'(?:单数|复数)?(?:第[一二三四]格)?冠词\s*\+\s*名词', hint or ''):
        return hint
    return None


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

    @staticmethod
    def has_irregular_forms(entry: EntryItem) -> bool:
        return (not entry.morphology.get("gender")
                and entry.morphology.get("verb_class") in DE_DRILL_VERB_LABELS)

    def _verb_form_error_tag(self, entry: EntryItem) -> str:
        if not self.has_irregular_forms(entry):
            return "tense_error"
        if entry.morphology.get("verb_class") == "strong":
            return "strong_verb_stem_error"
        return "irregular_verb_error"

    @staticmethod
    def has_root_reference(entry: EntryItem) -> bool:
        return bool(entry.root_entry_id or entry.extra_fields.get("root_sense_uid"))

    @staticmethod
    def same_form_drill_reading(entry: EntryItem, root: EntryItem) -> bool:
        """Same spelling is insufficient to share the paradigm of a different reading."""
        def pronunciations(item):
            extra = item.extra_fields
            scoped = extra.get("usage_ipa") or {}
            base = extra.get("_base_ipa", item.ipa)
            return {ipa.strip() for ipa in [base, *scoped.values()] if ipa.strip()}

        keys = (*DE_PRINCIPAL_PART_KEYS, "prefix", "separable")
        return (all(entry.morphology.get(key) == root.morphology.get(key) for key in keys)
                and pronunciations(entry) == pronunciations(root))

    def supports_form_drill(self, entry: EntryItem) -> bool:
        morph = entry.morphology
        return (self.has_irregular_forms(entry) and entry.entry_type == "word_sense"
                and "+" not in entry.headword
                and morph.get("perfekt_aux") in ("hat", "ist")
                and all(isinstance(morph.get(key), str) and morph[key].strip() for key in DE_PRINCIPAL_PART_KEYS)
                and (not self.has_root_reference(entry) or entry.extra_fields.get("aux_diverged") is True))

    def _get_form_drill_fields(self, entry: EntryItem) -> tuple[str, list[dict[str, str]]]:
        if not self.supports_form_drill(entry):
            raise ValueError("该词条没有独立形态专项")
        morph = entry.morphology
        inf = morph.get("infinitive") or entry.headword
        gloss = bridge_gloss(entry) or entry.gloss_l2
        gloss_note = f"（{gloss}）" if gloss else ""
        verb_label = DE_DRILL_VERB_LABELS[morph["verb_class"]]
        return (
            f"{verb_label} · 不定式 {inf}{gloss_note}，请补齐三项核心主干：",
            [
                {
                    "key": "pres_3sg",
                    "label": "现在时三单 (er/sie/es)",
                    "placeholder": "现在时第三人称单数",
                    "expected": str(morph["pres_3sg"]),
                },
                {
                    "key": "praeteritum",
                    "label": "过去时 (Präteritum)",
                    "placeholder": "简单过去时",
                    "expected": str(morph["praeteritum"]),
                },
                {
                    "key": "perfekt",
                    "label": "完成时（助动词 + 过去分词）",
                    "placeholder": "助动词 + 过去分词",
                    "expected": f"{morph['perfekt_aux']} {morph['partizip_ii']}",
                },
            ],
        )

    def _form_drill_readings(self, entry: EntryItem) -> tuple[str, list[str]]:
        infinitive = entry.morphology.get('infinitive') or entry.headword
        _, fields = self._get_form_drill_fields(entry)
        return infinitive, [field['expected'] for field in fields]

    def build_stage0_preview(
        self, entry: EntryItem, root_entry: EntryItem | None = None
    ) -> dict[str, Any]:
        morph = entry.morphology or {}

        def parts(m):
            if not all(m.get(key) for key in DE_PRINCIPAL_PART_KEYS):
                return []
            return [str(m["pres_3sg"]), str(m["praeteritum"]), f"{m['perfekt_aux']} {m['partizip_ii']}"]

        principal_parts = parts(morph)
        noun_forms = None
        if morph.get("gender"):
            lemma = morph.get("lemma") or entry.headword.split(" ")[-1]
            noun_forms = {
                "singular": f"{morph['gender']} {lemma}",
                "plural": _normalize_plural_expected(str(morph.get("plural") or "")) or "仅单数",
                "gender": str(morph["gender"]),
            }
        sample_ctx = None
        contexts = [c for c in entry.contexts if not c.id.startswith('bare:') and c.sentence.strip() != '___']
        if contexts:
            tier0 = [c for c in contexts if c.inflection_tier == 0]
            ctx = tier0[0] if tier0 else contexts[0]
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
            root_family = {
                "headword": root_entry.headword,
                "gloss_zh": root_entry.gloss_zh,
                "gloss_bridge": bridge_gloss(root_entry),
                "principal_parts": parts(rm),
            }
        else:
            root_headword = entry.extra_fields.get("root_headword")
            if isinstance(root_headword, str) and root_headword.strip():
                root_family = {"headword": root_headword.strip(), "principal_parts": []}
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
            "usage_ipa": entry.extra_fields.get('usage_ipa', {}),
            "etymology_note": entry.etymology_note,
            "cognates": entry.cognates,
            "verb_class": morph.get("verb_class"),
            "verb_class_label": DE_DRILL_VERB_LABELS.get(morph.get("verb_class")),
            "infinitive": morph.get("infinitive"),
            "separable": bool(morph.get("separable")),
            "prefix": morph.get("prefix"),
            "case_gov": morph.get("case_gov"),
            "comparative": morph.get("comparative"),
            "superlative": morph.get("superlative"),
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
                bridge_lang=entry.extra_fields.get('bridge_lang', 'zh'),
                gloss_bridge=bridge_gloss(entry),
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
        if (card.stage >= 2 and bridge_lang == 'en' and entry.cefr_level in ('B1', 'B2', 'C1', 'C2')
                and not entry.gloss_l2.strip()):
            raise ValueError(f'德语 {entry.cefr_level} 词卡缺少 gloss_l2，不能用英文桥接替代德语释义')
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
            # Cloze collocations are already scrubbed in hint_texts. Never send a second raw copy.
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
                # The detached prefix in "nimmt mit" is not a stem on its own.
                first = raw.partition(" ")[0]
                forms.add(first)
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

    def _german_noun_family_forms(self, entry: EntryItem) -> tuple[set[str], set[str]]:
        """Collect singular and plural/oblique forms of a German noun for same-lemma grading."""
        sg_forms: set[str] = set()
        pl_forms: set[str] = set()
        morph = entry.morphology or {}
        lemma = str(morph.get("lemma") or "").strip()
        if lemma:
            sg_forms.add(lemma)
        head_parts = entry.headword.partition("+")[0].strip().split()
        if len(head_parts) == 2 and head_parts[0].lower() in DE_NOM_ARTICLES:
            sg_forms.add(head_parts[1])
        plural_raw = str(morph.get("plural") or "").strip()
        if plural_raw:
            pl_tok = plural_raw.split()[-1] if plural_raw.lower().startswith("die ") else plural_raw
            if all(part.isalpha() for part in pl_tok.split('-')):
                pl_forms.add(pl_tok)
        # The optional index can also list an unchanged plural (Laden, WC).
        # Keep the card's explicit singular/plural contrast for this exercise.
        distinct_plural = bool(pl_forms) and lemma not in pl_forms
        from app.core.replacement_de import noun_forms
        for form, labels in noun_forms(morph).items():
            if any(lbl.endswith("s") for lbl in labels):
                sg_forms.add(form)
            if any(lbl.endswith("p") for lbl in labels) and not (distinct_plural and form == lemma):
                pl_forms.add(form)
        return sg_forms, pl_forms

    @staticmethod
    def _match_noun_form_set(
        token: str,
        forms: set[str],
        allow_ascii: bool,
    ) -> tuple[bool, str | None]:
        for form in forms:
            ok, note = match_german_token(token, form, allow_ascii, case_sensitive=False)
            if ok:
                return True, note
        return False, None

    def _grade_noun_phrase_blank(
        self,
        user_raw: str,
        expected_raw: str,
        allow_ascii: bool,
        attempt_number: int,
        gender: str = "",
        sg_forms: set[str] | None = None,
        pl_forms: set[str] | None = None,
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
        sg_set = sg_forms or set()
        pl_set = pl_forms or set()
        all_forms = sg_set | pl_set
        e_in_sg, _ = self._match_noun_form_set(e_noun, sg_set, allow_ascii)
        e_in_pl, _ = self._match_noun_form_set(e_noun, pl_set, allow_ascii)
        exp_is_plural = (e_in_pl and not e_in_sg) or (
            e_in_pl and e_in_sg and gender in ("der", "das") and e_art.lower() == "die"
        )

        # Case A: User omitted article entirely (e.g. typed "Tisch" instead of "der Tisch")
        if len(u_tokens) == 1:
            matched_ci, notice = match_german_token(u_tokens[0], e_noun, allow_ascii, case_sensitive=False)
            if matched_ci:
                return "form_slip", ["missing_article"], notice
            fam_hit, fam_note = self._match_noun_form_set(u_tokens[0], all_forms, allow_ascii)
            if fam_hit:
                u_in_sg, _ = self._match_noun_form_set(u_tokens[0], sg_set, allow_ascii)
                u_in_pl, _ = self._match_noun_form_set(u_tokens[0], pl_set, allow_ascii)
                if (exp_is_plural and u_in_sg and not u_in_pl) or (not exp_is_plural and u_in_pl and not u_in_sg):
                    num_tag = "plural_error"
                else:
                    num_tag = "case_error"
                return "form_slip", ["missing_article", num_tag], fam_note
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

        paradigm = {
            "der": {"der", "den", "dem", "des"},
            "die": {"die", "der"},
            "das": {"das", "dem", "des"},
            "plural": {"die", "den", "der"},
        }
        articles = {u_art.lower(), e_art.lower()}
        case_error = articles <= paradigm.get("plural" if exp_is_plural else gender, set()) or (
            not gender and u_art.lower() in DE_ARTICLES - DE_NOM_ARTICLES
            and e_art.lower() in DE_NOM_ARTICLES)
        art_tag = "case_error" if case_error else "gender_error"

        # Article is WRONG (ZERO typo tolerance on articles: den Tisch != der Tisch!)
        if not art_exact and noun_ci:
            tags = [art_tag]
            if not noun_exact:
                tags.append("capitalization_error")
            return "form_slip", tags, notice_ci

        # Same-lemma inflected/number form (e.g. "die Tisch" for "die Tische", "der Mann" for "die Männer")
        fam_hit, notice_fam = self._match_noun_form_set(u_noun, all_forms, allow_ascii)
        if fam_hit and not noun_ci:
            u_in_sg, _ = self._match_noun_form_set(u_noun, sg_set, allow_ascii)
            u_in_pl, _ = self._match_noun_form_set(u_noun, pl_set, allow_ascii)
            if (exp_is_plural and u_in_sg and not u_in_pl) or (not exp_is_plural and u_in_pl and not u_in_sg):
                tags = ["plural_error"]
            else:
                tags = ["case_error"]
            if not art_exact and "plural_error" not in tags and art_tag not in tags:
                tags.append(art_tag)
            if e_noun and e_noun[0].isupper() and (not u_noun or not u_noun[0].isupper()):
                tags.append("capitalization_error")
            return "form_slip", tags, notice_fam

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
                if attempt_number == 1 and not _is_missing_umlaut_only(u_noun.lower(), e_noun.lower()):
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
            sg_forms, pl_forms = self._german_noun_family_forms(entry)
            return self._grade_noun_phrase_blank(
                u_clean,
                e_clean,
                allow_ascii,
                attempt_number,
                entry.morphology.get("gender", ""),
                sg_forms=sg_forms,
                pl_forms=pl_forms,
            )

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
                    is_func_tok = (
                        et.lower() in DE_ARTICLES
                        or et.lower() in DE_PREPOSITIONS_AND_PREFIXES
                        or (entry.morphology.get('verb_class') and et.lower() in DE_PERFECT_AUX_FORMS)
                    )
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
            return "form_slip", [self._verb_form_error_tag(entry)], None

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

        # Grade the same Perfekt pair identically across one or two blanks. Keep
        # the original slots for feedback and relations. A lone hat/ist is lexical.
        irregular = self.has_irregular_forms(entry)
        morph = entry.morphology
        slots = expected[0].split() if len(expected) == 1 else expected
        participle = str(morph.get('partizip_ii') or '').strip().lower()
        # Regular verbs may supply the participle only in the example itself.
        if (len(slots) == 2 and strip_edge_punct(slots[0]).lower() in DE_PERFECT_AUX_FORMS
                and (irregular or morph.get('verb_class') == 'regular')
                and strip_edge_punct(slots[1]).lower() != morph.get('prefix')
                and (not participle or strip_edge_punct(slots[1]).lower() == participle)):
            if len(expected) == 1:
                aux, _, part = padded_user[0].partition(' ')
            else:
                aux, part = padded_user
            content = self._grade_single_blank(part, slots[1], entry, allow_ascii, attempt_number)
            actual_aux = strip_edge_punct(aux).lower()
            if actual_aux != strip_edge_punct(slots[0]).lower() and content[0] in ('exact', 'typo'):
                aux_error = content[0] == 'exact' and actual_aux in DE_PERFECT_AUX_FORMS
                tag = 'aux_verb_error' if aux_error else 'spelling_error'
                content = ('form_slip', [tag], content[2])
            blank_results = [content]
            graded_slots = [slots[1]]
        else:
            graded_slots = expected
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
        sep_prefix = str(morph.get("prefix") or "").lower().strip()
        content_indices = [
            i
            for i, exp in enumerate(graded_slots)
            if strip_edge_punct(exp).lower() not in DE_PREPOSITIONS_AND_PREFIXES
            and strip_edge_punct(exp).lower() not in DE_ARTICLES
        ]
        if not content_indices:
            content_indices = list(range(len(graded_slots)))
        has_content_hit = any(verdicts[i] in ("exact", "typo", "form_slip") for i in content_indices)

        if len(graded_slots) > 1:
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
            for idx, (exp_slot, v_slot) in enumerate(zip(graded_slots, verdicts)):
                if idx in content_indices or v_slot == "exact":
                    continue
                exp_low = strip_edge_punct(exp_slot).lower()
                if sep_prefix and exp_low == sep_prefix:
                    if "separable_prefix_error" not in all_tags:
                        all_tags.append("separable_prefix_error")
                elif exp_low in DE_PREPOSITIONS_AND_PREFIXES:
                    if "preposition_error" not in all_tags:
                        all_tags.append("preposition_error")

        if has_content_hit and ("form_slip" in verdicts or len(graded_slots) > 1):
            verb_form_error = self._verb_form_error_tag(entry) in all_tags
            trigger_drill = irregular and (verb_form_error or "aux_verb_error" in all_tags)
            full_expected = " ... ".join(expected)
            detail = f"词义正确，形式应为：{full_expected}。"
            if "gender_error" in all_tags or "missing_article" in all_tags:
                pl = _normalize_plural_expected(str(morph.get("plural") or ""))
                pl_note = f"（复数 {pl}）" if pl else ""
                detail = f"词干正确，应为 {full_expected}{pl_note}。"
            elif "separable_prefix_error" in all_tags:
                detail = f"动词词干正确，可分前缀搭配应为：{full_expected}（{entry.headword}）。"
            elif verb_form_error:
                detail = f"词族正确（{entry.headword}），本句应为 {full_expected}。"
            elif "aux_verb_error" in all_tags:
                detail = f"完成时助动词有误，本句应为 {full_expected}。"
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
        verb_forms = self._german_verb_family_forms(entry)

        tags: list[str] = []
        notices: list[str] = []
        exact_all = True
        typo_only = True

        for idx, (u, e) in enumerate(zip(padded_user, expected)):
            u_clean = strip_edge_punct(u)
            e_clean = strip_edge_punct(e)
            ok, note = match_german_token(u_clean, e_clean, allow_ascii, case_sensitive=False)
            if ok:
                if note:
                    notices.append(note)
                continue
            exact_all = False

            # Auxiliaries and separable prefixes are lexical components, not free typos.
            if idx == 2:
                e_aux, _, e_clean = e_clean.partition(" ")
                u_aux, _, u_clean = u_clean.partition(" ")
                if not u_clean or u_aux.lower() != e_aux.lower():
                    tags.append("aux_verb_error")
                    typo_only = False
                    continue
            elif " " in e_clean:
                e_clean, _, e_prefix = e_clean.rpartition(" ")
                u_clean, _, u_prefix = u_clean.rpartition(" ")
                if not u_clean or u_prefix.lower() != e_prefix.lower():
                    tags.append("separable_prefix_error" if u_clean else self._verb_form_error_tag(entry))
                    typo_only = False
                    continue

            u_low, e_low = u_clean.lower(), e_clean.lower()
            u_cmp = expand_german_ascii(u_low) if allow_ascii else u_low
            e_cmp = expand_german_ascii(e_low) if allow_ascii else e_low
            is_morph_err = u_low in verb_forms or _is_missing_umlaut_only(u_low, e_low)
            is_near = (damerau_levenshtein(u_low, e_low) == 1 or
                       (allow_ascii and damerau_levenshtein(u_cmp, e_cmp) == 1))
            if not (len(e_clean) >= 5 and attempt_number == 1 and not is_morph_err and is_near):
                typo_only = False
                tags.append(self._verb_form_error_tag(entry))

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

    def audio_profile(self) -> dict[str, Any]:
        return {
            "kokoro_voice": "martin",
            "wikimedia_lang": "De",
        }

    def prompt_profile(self) -> dict[str, str]:
        return {
            "lang_focus": "德语（语种固定填 de）",
            "rules": (
                "1. 德语名词词目必须带第一格定冠词（如 der Mann / die Straße / das Ergebnis），并填写「名词复数: die ...」（仅用单数的名词可留空）。\n"
                "2. 德语名词例句优先使用第一格（Nominativ），用状语前置倒装避免冠词在句首大写（如 An der Ecke wartet ___ auf den Bus.）。\n"
                "3. 德语动词词目写不定式原型；强变化/混合/不规则动词必须写「动词变化: strong | 三单 | 过去时 | hat/ist 过去分词」，可分动词加写「可分前缀: ...」，规则弱变化只需写「动词变化: regular」。\n"
                "4. 可分动词或配价双空例句用两个 ___ 挖空，答案用 ;; 分隔（如 nimmt ;; mit）。\n"
                "5. 若与英语存在明确同源关系（如 street ↔ Straße），可写在「同源词」或「词源」作为辅助记忆锚点，但词条本身严格保持德语；中文释义与近义词辨析中绝不泄露德语答案或冠词性别。\n"
            ),
            "examples": (
                "===\n"
                "语种: de\n"
                "词目: der Mann\n"
                "词性: Nomen\n"
                "级别: A1\n"
                "音标: /deːɐ̯ man/\n"
                "释义: 男人；成年男性\n"
                "外文释义: eine erwachsene männliche Person\n"
                "词源: 古日耳曼词根，与英语 man 同源\n"
                "同源词: en: man\n"
                "名词复数: die Männer\n"
                "例句: An der Ecke wartet ___ auf den Bus. | der Mann | 街角那位男士正在等公交车。 | 第一格 | 0\n"
                "近义词: der Herr => der Herr 偏礼貌尊称「先生」；目标词是中性泛指「男人、成年男性」。\n"
                "例句: Im Konzertsaal spricht ___ sehr ruhig. | der Mann | 音乐厅里那位男士说话很平静。 | 第一格 | 0\n"
                "===\n"
                "语种: de\n"
                "词目: abfahren\n"
                "词性: Verb\n"
                "级别: A1\n"
                "音标: /ˈapˌfaːʁən/\n"
                "释义: （车船）出发；启程\n"
                "外文释义: mit einem Fahrzeug einen Ort verlassen\n"
                "词源: 可分前缀 ab-（离开）+ 强变化词根 fahren（a → ä → u → a）\n"
                "动词变化: strong | fährt ab | fuhr ab | ist abgefahren\n"
                "可分前缀: ab\n"
                "例句: Wann will der Nachtzug nach München ___? | abfahren | 去慕尼黑的夜班火车什么时候发车？ | 不定式原型 | 0\n"
                "例句: Der Zug ___ pünktlich um acht Uhr ___. | fährt ;; ab | 火车八点整准时发车。 | 现在时三单·可分双空 | 1\n"
                "==="
            ),
        }
