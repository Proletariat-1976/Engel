# THIRD_PARTY_SOURCES — Engel Official Wordbooks (EN A1–B1, DE A1)

Each official Engel `.vbook` package incorporates selected facts, pronunciations, inflections, or cited items from third-party resources. Those third-party items remain governed solely by their respective upstream licenses. Nothing in the Engel Official Wordbook License restricts rights granted directly by those upstream licenses.

## 英语册共用来源 / English A1, A2, B1 Common Sources

- **CEFR-J Vocabulary Profile 1.5** — Used for headword selection and level calibration (not verbatim definitions or examples).
  - Citation: *The CEFR-J Wordlist Version 1.5. Compiled by Yukio Tono, Tokyo University of Foreign Studies. Retrieved from http://www.cefr-j.org/download.html on 1/20/2020.*
  - Source & terms: https://github.com/openlanguageprofiles/olp-en-cefrj#terms-of-use
- **ipa-dict (`en_US`) / cmudict-ipa / CMUdict** — Used for US English pronunciation references.
  - Source & credits: https://github.com/open-dict-data/ipa-dict#credits
- **Kaikki / English Wiktionary** — Used for pronunciation (IPA) and selected inflection/morphology facts (including cross-book relation-member IPA and family notes).
  - Source: https://kaikki.org/dictionary/English/index.html
  - License: Wikimedia Wiktionary licensing terms (CC BY-SA 4.0 / dual-licensed per upstream entry; see https://foundation.wikimedia.org/wiki/Policy:Terms_of_Use#7._Licensing_of_Content).

## 按册补充来源 / Per-Volume Additions

### `English-A1.vbook` (`lr:en:a1`, 1,069 cards)
- Incorporates the English common sources above (CEFR-J 1.5, ipa-dict `en_US`, Kaikki / English Wiktionary IPA in relation members and family notes).
- No OEWN sentences or glosses identified in the main cards.

### `English-A2.vbook` (`lr:en:a2`, 1,314 cards)
- Incorporates the English common sources above.
- **Open English WordNet 2025 (CC BY 4.0)** — https://en-word.net/
  - Selected example sentences (47 inherited slots, including 2 adapted with cloze blanks and Chinese translations authored by Engel), 5 family-note examples, and 120 aligned English glosses. Note: `sound` carries a revised gloss marked for upstream review.

### `English-B1.vbook` (`lr:en:b1`, 2,251 cards)
- Incorporates the English common sources above.
- **Open English WordNet 2025 (CC BY 4.0)** — https://en-word.net/
  - Selected example sentences (157 inherited slots, including 2 adapted with cloze blanks and Chinese translations authored by Engel), 2 family-note examples, and 13 aligned English glosses. Note: `someplace` carries a revised gloss marked for upstream review.

### `German-A1.vbook` (`lr:de:a1`, 850 cards)
- **gambolputty/german-nouns & German Wiktionary contributors (CC BY-SA 4.0)** — https://github.com/gambolputty/german-nouns
  - Noun gender, nominative singular/plural, and derived case-form index (`cases`).
- **Kaikki / Wiktionary contributors (CC BY-SA)** — https://kaikki.org/
  - Verb/adjective/noun inflectional morphology, IPA references, and comparative degree facts.
- **german-ipa-dict / Wiktionary contributors (CC BY-SA)** — Pronunciation (IPA) references.
- **Hermit Dave / FrequencyWords / OpenSubtitles 2018 (CC BY-SA 4.0)** — Word-frequency ranking used during candidate selection.
- Local reference-only tools (not redistributed inside the `.vbook`): Frank Richter / TU Chemnitz `de_ding` (GPL 2.0+) and Daniel Naber / OpenThesaurus (CC BY-SA 4.0 / LGPL, used only for candidate contrast discovery).

## 改动说明 / Modifications

All training prompts, cloze blanks, Chinese translations, pedagogical structure, holdout separation, and synonym/relation annotations in Engel wordbooks were edited, verified, and compiled specifically for active-recall study in Engel. Source facts and upstream citations remain attributed to their respective creators above.
