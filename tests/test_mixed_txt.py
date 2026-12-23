"""Catalog parsing is offline: no database lookup, even when passed a DB handle."""

import json

import pytest

from app.core.importer import build_ai_batch_prompt, parse_batch_text


def catalog(text, lang="en"):
    class NoReads:
        def list_dedup_keys_by_lang(self, lang):
            pytest.fail("catalog parsing must not scan the database")

    return parse_batch_text(text, lang, NoReads(), catalog_mode=True)


def test_mixed_book_preserves_order_comments_and_unresolved_duplicates():
    result = catalog(
        "\ufeff# 格式版本: 1\r\n# 词书：日常练习\r\n# 语种: 英语\n# 领域: 通用\n"
        "# 等级: B1\n# 词书版本: 1.2\n# 作者: 编者\n# 自定义头: 保留我\n"
        "take off\ncat | 猫\nink\t墨水\tThe ink is blue.\t墨水是蓝的。\n"
        "===\n词目: train\n释义: 火车\n出处: 课本\n例句: The ___ is late. | train | 火车晚点了。\n===\n"
        "// 不要把注释当成词条\nart｜艺术｜Art matters.\ncat | 猫\n"
    )
    assert result["format_detected"] == "mixed_txt"
    assert not result["errors"] and not result["duplicates"]
    assert result["metadata"] == {
        "format_version": "1", "title": "日常练习", "lang": "en", "domain": "通用",
        "level": "B1", "version": "1.2", "author": "编者", "extra_fields": {"自定义头": "保留我"},
    }
    entries = result["entries"]
    assert [e["headword"] for e in entries] == ["take off", "cat", "ink", "train", "art", "cat"]
    assert not any(e["_is_duplicate"] for e in entries)
    assert entries[0]["gloss_zh"] == "" and entries[0]["entry_type"] == "chunk"
    assert entries[2]["contexts"][0]["sentence"] == "The ___ is blue."
    assert entries[3]["extra_fields"] == {"出处": "课本"}
    assert entries[4]["contexts"][0]["sentence"] == "___ matters."
    assert [w["line_number"] for w in result["warnings"]] == [8, 15]


def test_catalog_word_list_and_legacy_validation():
    result = catalog("run\nput up with\nrun")
    assert result["format_detected"] == "word_list"
    assert len(result["entries"]) == 3
    assert not result["duplicates"]
    assert not parse_batch_text("run", "en")["entries"]
    assert catalog("===\n词目: broken\n===")["errors"]
    assert catalog("===\n词目: run\n释义:\n===")["entries"][0]["gloss_zh"] == ""
    assert parse_batch_text("词目: run\n释义:", "en")["errors"]


def test_bad_rows_keep_physical_line_numbers_and_recover_unclosed_block():
    result = catalog(
        "\n# 词书: 练习\n\t没有词目\ncat|猫|example|译文|太多栏\ndog|狗\n"
        "===\n词目: art\n释义: 艺术\n例句: The heart is red. | art\n"
        "===\n词目: sun\n释义: 太阳\n"
    )
    assert [e["headword"] for e in result["entries"]] == ["dog", "sun"]
    assert [e["line_number"] for e in result["errors"]] == [3, 4, 9]
    assert result["warnings"][0]["line_number"] == 10
    assert "未闭合" in result["warnings"][0]["reason"]


def test_malformed_field_does_not_create_phantom_word_or_swallow_later_fields():
    result = catalog("===\n词目: train\n释义: 火车\n例句 缺冒号\n词性: n.\n===\nbicycle")
    assert [e["headword"] for e in result["entries"]] == ["train", "bicycle"]
    assert result["entries"][0]["pos"] == "n."
    assert [e["line_number"] for e in result["errors"]] == [4]


@pytest.mark.parametrize("header", ["# 格式版本: 2", "# 语种: 德语"])
def test_incompatible_header_fails_closed(header):
    result = catalog(f"# 词书: 练习\n{header}\nrun\ncat | 猫")
    assert not result["entries"]
    assert result["errors"][0]["line_number"] == 2


def test_exchange_uid_comment_applies_only_to_the_immediately_following_record():
    result = catalog(
        "# 格式版本: 1\n# 词书标识: book:1\n# 来源: 课堂\n# 授权: 自用\n"
        "# 义项标识: uid:01\nlisten, please: now | 请听\n"
        "# 义项标识：uid:02\nrun\nwalk\n# 义项标识: bad\n| 没有词目\ncat | 猫"
    )
    assert not result["warnings"]
    assert result["metadata"] == {"format_version": "1", "book_uid": "book:1", "source": "课堂", "license_text": "自用"}
    assert [e.get("sense_uid") for e in result["entries"]] == ["uid:01", "uid:02", None, None]
    assert result["entries"][0]["headword"] == "listen, please: now"
    assert result["errors"][0]["line_number"] == 11


@pytest.mark.parametrize("word", ["word | 释义", "#tag", "//path", "===", "---", "wait, please", "词目: 示例"])
def test_uid_comment_forces_literal_record_not_header_or_syntax(word):
    result = catalog(f"# 义项标识: a1\n{word}")
    assert not result["errors"] and not result["warnings"]
    entry, = result["entries"]
    assert entry["headword"] == word.split(" | ")[0] and entry["sense_uid"] == "a1"


def test_csv_catalog_keeps_quoted_examples_and_does_not_accept_stray_singletons():
    result = catalog('word,meaning,example\ncat,猫,"Look, a cat!"\nstray\nrat,鼠,"Look, a rat!"')
    assert result["format_detected"] == "csv"
    assert [e["headword"] for e in result["entries"]] == ["cat", "rat"]
    assert result["errors"][0]["line_number"] == 3


def test_word_relations_are_distinct_from_context_answers_in_txt_and_json():
    data = (
        "===\n词目: bear\n释义: 承受\n词义近义词: endure => 强调持续\n"
        "例句: I cannot ___ it. | bear\n近义词: stand => 口语\n"
        "易混词: bare => 裸露的\n词义近义词: tolerate => 容忍\n==="
    )
    entry, = parse_batch_text(data, "en")["entries"]
    assert entry["sense_synonyms"] == {"endure": "强调持续", "tolerate": "容忍"}
    assert entry["confusables"] == {"bare": "裸露的"}
    assert entry["contexts"][0]["valid_synonyms"] == ["stand"]
    assert entry["contexts"][0]["synonym_notes"] == {"stand": "口语"}
    payload = {k: v for k, v in entry.items() if not k.startswith("_")}
    payload.update(domain="日常", frequency_rank=45, sense_uid="example:1", extra_fields={"nested": [1, 2]})
    result = catalog(json.dumps({"entries": [payload]}))
    assert not result["warnings"] and not result["errors"]
    for key, value in payload.items():
        assert result["entries"][0][key] == value


@pytest.mark.parametrize("invalid", [
    {"sense_synonyms": ["bad"]}, {"confusables": {"adj": 123}}, {"frequency_rank": True},
    {"frequency_rank": 2**63}, {"extra_fields": "bad"}, {"domain": 123}, {"sense_uid": []},
])
def test_bad_jsonl_types_do_not_poison_later_entries(invalid):
    result = catalog(json.dumps({"headword": "bad", **invalid}) + '\n{"headword":"good","note":"kept"}')
    assert [e["block_index"] for e in result["errors"]] == [1]
    assert result["entries"][0]["extra_fields"] == {"note": "kept"}
    assert len(result["warnings"]) == 1


@pytest.mark.parametrize("lang", ["de", "en"])
def test_prompt_example_is_importable_and_uses_plugin_rules(lang):
    prompt = build_ai_batch_prompt(lang)
    assert "词义近义词: " in prompt and "易混词: " in prompt and "近义词: " in prompt
    example = prompt.split("【标准格式示例】\n")[1].split("【待生成词表】")[0]
    result = catalog(example, lang)
    assert result["metadata"]["lang"] == lang
    assert not result["errors"] and not result["warnings"]
    assert len(result["entries"]) == 2
    for entry in result["entries"]:
        assert entry["lang"] == lang
        assert len(entry["contexts"]) == 2
        assert all(ctx["sentence"].count("___") >= 1 and ctx["sentence"].count("___") == len(ctx["blank_answers"]) for ctx in entry["contexts"])


def test_jsonl_completion_prompt_preserves_identity_but_not_learning_data():
    inputs = [
        dict(lang="en", headword="bear", sense_uid="001", pos="noun", gloss_zh="熊"),
        dict(lang="en", headword="bear", sense_uid="002", pos="verb", gloss_zh=""),
    ]
    source = "\n".join(json.dumps(dict(e, review_logs=["not-for-export"])) for e in inputs)
    prompt = build_ai_batch_prompt("en", source, completion=True)
    assert "not-for-export" not in prompt and "review_logs" not in prompt
    assert "# 格式版本" not in prompt and "===" not in prompt
    rules, data = prompt.split("【待补全词表 JSONL】\n")
    for key in ("sense_uid", "contexts", "sentence", "target_form", "blank_answers", "translation_zh", "inflection_tier"):
        assert key in rules
    assert [json.loads(line) for line in data.splitlines()] == inputs
    with pytest.raises(ValueError, match="第 1 行"):
        build_ai_batch_prompt("de", source, completion=True)
