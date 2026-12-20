"""Offline, throwaway databases only. No packaged/user dictionaries needed."""
import json
import sqlite3
from contextlib import closing

import pytest

from app.core.extensions import Extensions


@pytest.fixture
def ext(tmp_path):
    return Extensions(tmp_path / "lexicons #1" / "extensions.sqlite")


def lines(*rows):
    return "\r\n".join(json.dumps(row, ensure_ascii=False) for row in rows)


def test_multisense_roundtrip_normalization_and_source_isolation(ext):
    record = dict(id=0, headword="ＢＡＮＫ", gloss_zh="银行", sense_key="finance", domain="经济",
                  pos="n.", ipa="bæŋk", cefr_level="A2", frequency_rank=100,
                  contexts=[{"sentence": "The ___ closed.", "target_form": "bank"}],
                  morphology={"plural": "banks"}, custom_field={"origin": [1, 2]})
    other = dict(record, id=1, gloss_zh="河岸", sense_key="river", domain="自然",
                 sense_uid="spoofed", provenance={"source": "spoofed"})
    info = ext.install("\ufeff\n" + lines(record, other), "en", "Alpha", "v1", "CC0")
    assert info == dict(name="Alpha", version="v1", license_text="CC0", lang="en", count=2, skipped=0)
    ext.install(lines(record), "en", "Beta", "v2", "MIT")
    ext.install(lines(dict(record, lang="de", gloss_zh="长凳")), "de", "Alpha", "v1", "CC0")
    ext = Extensions(ext.path)  # reopen, no process-global cache
    assert [p["name"] for p in ext.list_packs("en")] == ["Alpha", "Beta"]
    assert ext.lookup("en", []) == {}
    result = ext.lookup("en", ["BANK", " bank ", "not found", "' OR 1=1;"])
    assert list(result) == ["bank"]
    a, b, c = result["bank"]
    d, = ext.lookup("de", ["bank"])["bank"]
    assert len({r["sense_uid"] for r in [a, b, c, d]}) == 4
    assert b["sense_uid"] != "spoofed" and b["provenance"]["source"] == "Alpha"
    assert {k: a[k] for k in record} == record
    assert a["provenance"] == dict(kind="extension", name="Alpha", source="Alpha", lang="en",
                                   version="v1", license_text="CC0", source_id=0)
    assert d["gloss_zh"] == "长凳" and d["lang"] == "de"
    assert ext.remove("en", "Alpha") and not ext.remove("en", "Alpha")
    assert ext.lookup("en", ["bank"]) == {"bank": [c]}
    assert ext.lookup("de", ["bank"]) == {"bank": [d]}


def test_stream_replacement_atomic_and_stable_identity(ext):
    original = dict(headword="go", gloss_zh="走", id="v-1")
    ext.install(lines(original, dict(original, id="v-2", gloss_zh="运转")), "en", "A", "1", "old")
    old = ext.lookup("en", ["go"])

    def stream():
        yield lines(dict(original, headword="Go   Out", gloss_zh="外出"))
        # Transaction already wrote the first replacement, but concurrent readers
        # must see the complete previous pack, never an empty or half-written one.
        assert ext.lookup("en", ["go", "go out"]) == old
        yield lines(dict(headword="come", gloss_zh="来"))

    ext.install(stream(), "en", "A", "2", "new")
    assert not ext.lookup("en", ["go"])
    item, = ext.lookup("en", ["go out"])["go out"]
    assert item["sense_uid"] == old["go"][0]["sense_uid"]
    assert item["provenance"]["license_text"] == "new"
    assert ext.list_packs("en") == [dict(lang="en", name="A", version="2", license_text="new", count=2)]
    assert old["go"][0]["provenance"]["version"] == "1"


def test_no_id_content_fallback(ext):
    item = dict(headword="gehen", gloss_zh="走")

    def identity(row):
        ext.install(lines(row), "de", "A", "1", "CC0")
        return ext.lookup("de", ["gehen"])["gehen"][0]["sense_uid"]

    original = identity(item)
    assert original == identity(dict(item, frequency_rank=100))
    assert original != identity(dict(item, gloss_zh="行走"))
    with pytest.raises(ValueError, match="重复"):
        ext.install(lines(item, item), "de", "A", "2", "CC0")


@pytest.mark.parametrize("bad", [
    "{", "[]", "null", "{}", '{"headword":"b","gloss_zh":"乙","num":NaN}',
    r'{"headword":"b","gloss_zh":"\ud800"}',
    *(lines(dict({"id": 2, "headword": "b", "gloss_zh": "乙"}, **override)) for override in [
        {"id": 1}, {"id": []}, {"id": True}, {"lang": "de"}, {"lang": 0},
        {"headword": " "}, {"gloss_zh": []}, {"contexts": [42]}, {"morphology": ""},
        {"frequency_rank": -1}, {"frequency_rank": True}, {"pos": {}},
    ]),
])
def test_bad_second_row_rolls_back_including_metadata(ext, bad):
    ext.install(lines(dict(headword="old", gloss_zh="旧")), "en", "A", "1", "MIT")
    raw = lines(dict(id=1, headword="new", gloss_zh="新")) + "\n" + bad
    with pytest.raises(ValueError, match="第 2 行"):
        ext.install(raw, "en", "A", "2", "CC0")
    assert ext.list_packs("en") == [dict(lang="en", name="A", version="1", license_text="MIT", count=1)]
    assert set(ext.lookup("en", ["old", "new"])) == {"old"}


def test_empty_unsupported_and_invalid_metadata(ext):
    raw = lines(dict(headword="go", gloss_zh="走"))
    for args in [("\ufeff\n  ", "en", "A", "1", "MIT"), (raw, "xx", "A", "1", "MIT"),
                 (raw, "en", " ", "1", "MIT"), (raw, "en", "A", "", "MIT"), (raw, "en", "A", "1", "")]:
        with pytest.raises(ValueError):
            ext.install(*args)
    assert not ext.list_packs("en")


def test_ecdict_english_csv(ext):
    header = "\ufeffword,phonetic,definition,translation,pos,frq,bnc,exchange\n"
    raw = header + 'read,riːd,"look,\nunderstand","读\\n阅读",v.,0,50,p:read\nmissing,,none,,,,,\n'
    info = ext.install(raw, "en", "ECDICT", "1", "MIT")
    assert (info["count"], info["skipped"]) == (1, 1)
    item, = ext.lookup("en", ["read"])["read"]
    assert item["ipa"] == "riːd" and item["gloss_l2"] == "look,\nunderstand"
    assert item["gloss_zh"] == "读\n阅读" and item["exchange"] == "p:read" and item["frequency_rank"] == 50
    for text in (header, header + "missing,,none,,,,,", header + "invalid,row", header + '"open'):
        with pytest.raises(ValueError):
            ext.install(text, "en", "ECDICT", "2", "CC0")
    with pytest.raises(ValueError, match="英语"):
        ext.install(raw, "de", "ECDICT", "1", "MIT")
    assert ext.lookup("en", ["read"])["read"] == [item]


def test_indexed_batches_cross_sql_variable_limits(ext):
    words = [f"item {i}" for i in range(1501)]
    ext.install((lines(dict(headword=w, gloss_zh="测试")) for w in words), "en", "A", "1", "MIT")
    assert set(ext.lookup("en", words + words)) == set(words)
    with closing(sqlite3.connect(ext.path)) as db:
        plan = db.execute("EXPLAIN QUERY PLAN SELECT normalized,source_key,payload FROM senses "
                          "WHERE pack_id=? AND normalized IN (?,?) ORDER BY normalized,rowid",
                          (1, "item 1", "item 2")).fetchall()
        assert any("SEARCH" in row[-1] and "by_word" in row[-1] for row in plan)


def test_refuse_existing_unrelated_database(tmp_path):
    path = tmp_path / "unrelated.db"
    with closing(sqlite3.connect(path)) as db:
        db.execute("CREATE TABLE progress (id INTEGER PRIMARY KEY)")
    before = path.read_bytes()
    with pytest.raises(ValueError, match="不是独立扩展词典库"):
        Extensions(path)
    assert path.read_bytes() == before
