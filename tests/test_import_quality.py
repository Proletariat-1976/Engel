"""Offline import preview tests; do not open either live database."""

import json

import pytest

from app.core.importer import parse_batch_text


def test_whole_answer_masking_and_thin_entries():
    result = parse_batch_text(
        "\ufeffhe | 他 | The boy said he was ready.\n"
        "art\t艺术\tArt makes the heart sing.\n"
        "take off｜起飞｜Planes take off here.\n"
        "word | 单词", "en",
    )
    assert not result["errors"]
    assert result["format_detected"] == "quick_lines"
    assert [e["contexts"][0]["sentence"] for e in result["entries"]] == [
        "The boy said ___ was ready.", "___ makes the heart sing.", "Planes ___ here.", "___",
    ]


def test_missing_or_exposed_answer_rejects_only_the_affected_entry():
    result = parse_batch_text(
        "he | 他 | The boy is ready.\n"
        "he | 他 | He says he is ready.\n"
        "he | 他 | T___ boy says he is ready.\n"
        "she | 她 | She is ready.", "en",
    )
    assert [e["headword"] for e in result["entries"]] == ["she"]
    assert [err["block_index"] for err in result["errors"]] == [1, 2, 3]
    assert "The boy is ready." in result["errors"][0]["reason"]
    german = parse_batch_text("Haus | 房屋 | Das Hochhaus steht hier.", "de")
    assert german["errors"] and not german["entries"]


def test_adjacent_entries_keep_language_and_context_ownership():
    result = parse_batch_text(
        "\ufeff语种: en\n词目: cat\n释义: 猫\n例句: A cat sleeps.\n"
        "语种: de\n词目: der Hund\n释义: 狗\n"
        "- **单词**：dog\n释义: 狗\n例句: A dog runs.\n"
        "headword: fox\ngloss_zh: 狐狸", "en",
    )
    assert [e["headword"] for e in result["entries"]] == ["cat", "dog", "fox"]
    assert [e["contexts"][0]["sentence"] for e in result["entries"]] == ["A ___ sleeps.", "A ___ runs.", "___"]
    assert len(result["errors"]) == 1
    assert result["errors"][0]["block_index"] == 2
    assert "不符" in result["errors"][0]["reason"]


def test_split_german_answers_and_explicit_wrong_example():
    result = parse_batch_text(
        "词目: abfahren\n释义: 出发\n例句: Der Zug fährt morgen ab. | fährt ;; ab\n"
        "===\n词目: der Apfel\n释义: 苹果\n例句: Hier liegt ______. | der Apfel\n例句: Der Bus kommt.\n"
        "===\n词目: Haus\n释义: 房屋\n例句:", "de",
    )
    assert len(result["entries"]) == 1
    ctx = result["entries"][0]["contexts"][0]
    assert ctx["sentence"] == "Der Zug ___ morgen ___."
    assert ctx["blank_answers"] == ["fährt", "ab"]
    assert [e["block_index"] for e in result["errors"]] == [2, 3]


def test_jsonl_invalid_lines_are_visible_and_numbered():
    result = parse_batch_text(
        '\ufeffnot json\n{"headword":"cat","gloss_zh":"猫"}\n\n'
        'garbage\nfalse\n{"headword":"broken"\n{"headword":"dog","gloss_zh":"狗"}', "en",
    )
    assert [ent["headword"] for ent in result["entries"]] == ["cat", "dog"]
    assert [err["block_index"] for err in result["errors"]] == [1, 4, 5, 6]


@pytest.mark.parametrize("invalid", [
    {"headword": ["word"]}, {"gloss_zh": {}}, {"morphology": "noun"}, {"morphology": []},
    {"morphology": {"x": float("inf")}}, {"cognates": 42}, {"contexts": {}}, {"contexts": [1]},
    {"contexts": [{}]}, {"contexts": [{"sentence": "A ___", "blank_answers": 7}]},
    {"contexts": [{"sentence": "A ___", "synonym_notes": [1]}]},
])
def test_json_bad_types_do_not_poison_other_items(invalid):
    good = {"headword": "cat", "gloss_zh": "猫"}
    result = parse_batch_text(json.dumps({"entries": [{**good, **invalid}, good]}), "en")
    assert len(result["entries"]) == len(result["errors"]) == 1
    assert result["errors"][0]["block_index"] == 1
    assert result["entries"][0]["headword"] == "cat"
    json.dumps(result, allow_nan=False, ensure_ascii=False).encode("utf-8")


def test_csv_quoted_fields_header_and_multiline():
    result = parse_batch_text(
        '\ufeff词性,Word,释义,级别,例句,答案,译文\r\n'
        'v.,go,"去,前往",A1,"He said, ""I went\nhome.""",went,"他说：我回家了。"\r\n'
        'n.,bad\r\n'
        'n.,dog,狗,A1,,,\r\n', "en",
    )
    assert result["format_detected"] == "csv"
    assert [err["block_index"] for err in result["errors"]] == [4]
    go, dog = result["entries"]
    assert go["pos"] == "v." and go["cefr_level"] == "A1" and go["gloss_zh"] == "去,前往"
    assert go["contexts"][0]["sentence"] == 'He said, "I ___\nhome."'
    assert go["contexts"][0]["blank_answers"] == ["went"]
    assert dog["headword"] == "dog"


def test_csv_no_header_and_pipe_sentences_with_commas():
    result = parse_batch_text('cat,"猫,猫咪","Look, a cat!",看猫！\ndog,狗', "en")
    assert not result["errors"]
    assert [e["gloss_zh"] for e in result["entries"]] == ["猫,猫咪", "狗"]
    assert result["entries"][0]["contexts"][0]["sentence"] == "Look, a ___!"
    pipe = parse_batch_text("cat | 猫 | Look, a cat!", "en")
    assert pipe["format_detected"] == "quick_lines" and not pipe["errors"]


def test_csv_quoted_pipe_bom_in_fence_and_bad_rows():
    result = parse_batch_text('```csv\n\ufeffcat,"猫|猫咪"\ndog,"狗"bad\nrat,鼠\n```', "en")
    assert result["format_detected"] == "csv"
    assert [e["gloss_zh"] for e in result["entries"]] == ["猫|猫咪", "鼠"]
    assert [err["block_index"] for err in result["errors"]] == [2]
    header = parse_batch_text("word,translation_zh\ncat,猫\ndog,狗", "en")
    assert [e["headword"] for e in header["entries"]] == ["cat", "dog"]
    bad_header = parse_batch_text("word,meaning,extra\ncat,猫,unexpected", "en")
    assert not bad_header["entries"] and "extra" in bad_header["errors"][0]["reason"]


def test_language_after_headword_is_not_moved_to_the_next_entry():
    result = parse_batch_text("headword: Katze\nlang: de\ngloss_zh: 猫\nheadword: dog\nlang: en\ngloss_zh: 狗", "en")
    assert [e["headword"] for e in result["entries"]] == ["dog"]
    assert [err["headword_hint"] for err in result["errors"]] == ["Katze"]


def test_existing_sense_references_and_batch_duplicates():
    class FakeDB:
        def list_dedup_keys_by_lang(self, lang):
            assert lang == "en"
            return [
                dict(lang="en", headword="bear", gloss_zh="承受", pos="verb", entry_source="seed", id="v", sense_key="endure"),
                dict(lang="en", headword="bear", gloss_zh="熊", pos="noun", entry_source="custom", id="n", sense_key="animal"),
                dict(lang="en", headword="bear", gloss_zh="熊（动物）", pos="n.", entry_source="custom", id="n2", sense_key="zoo"),
            ]

    result = parse_batch_text(
        "headword,gloss_zh,sense_key,pos\n"
        "bear,熊猫,,\nBear,熊（动物）,,n.\nbear,忍受,endure,v.\n"
        "bear,熊,other,n.\nbear,熊,other,n.\nbear,熊,,v.\nbear,承受（注释）,,", "en", FakeDB(),
    )
    assert not result["errors"]
    assert [d["index"] for d in result["duplicates"]] == [1, 2, 4, 6]
    assert [d.get("_existing_id") for d in result["duplicates"]] == ["n2", "v", None, "v"]
    assert result["entries"][1]["_existing_source"] == "custom"
    assert result["entries"][2]["_existing_id"] == "v"
    assert "_existing_source" not in result["entries"][4]
