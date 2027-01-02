"""Local, replaceable dictionary packs. No cards or progress live in this database.

The immutable identity of a supplied id is (language, pack name, id), NOT the
version, spelling or translation. With no id we can only fingerprint lexical
content: editing that content changes the identity. Identical fingerprints or
duplicate ids within a pack are rejected rather than silently coalesced.
"""
from __future__ import annotations

import csv
import hashlib
import json
import sqlite3
from collections.abc import Iterable, Iterator
from contextlib import closing, contextmanager
from itertools import chain
from pathlib import Path
from typing import Any

from app.core.importer import _normalize_lang, _normalized
from app.plugins.registry import registry

_APP_ID = 0x4C524558  # LREX, prevent accidental use of a user or seed database
_MAX_DICT_FILE_BYTES = 256 * 1024 * 1024
_SQLITE_MAGIC = b"SQLite format 3\x00"
DEFAULT_WIKDICT_NAME = "WikDict 德汉"
DEFAULT_WIKDICT_VERSION = "sqlite-v2"
DEFAULT_WIKDICT_LICENSE = "WikDict / Wiktionary contributors · CC BY-SA 4.0 · https://www.wikdict.com/de-zh/ · 德汉释义合并"
DEFAULT_ECDICT_NAME = "ECDICT"
DEFAULT_ECDICT_VERSION = "39cfb967"
DEFAULT_ECDICT_LICENSE = "ECDICT · Linwei · MIT · https://github.com/skywind3000/ECDICT"


def _check_sqlite_header(path: Path) -> Path:
    path = Path(path)
    if path.is_symlink() or not path.is_file():
        raise ValueError("词典 SQLite 文件不存在或包含符号链接")
    size = path.stat().st_size
    if not 0 < size <= _MAX_DICT_FILE_BYTES:
        raise ValueError("词典 SQLite 文件为空或超过 256 MiB")
    with path.open("rb") as fh:
        if fh.read(16) != _SQLITE_MAGIC:
            raise ValueError("所选文件不是有效的 SQLite 3 数据库")
    return path.resolve()


def _iter_wikdict_pairs(path: Path) -> Iterator[tuple[str, str]]:
    resolved = _check_sqlite_header(path)
    try:
        with closing(sqlite3.connect(resolved.as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
            db.execute("PRAGMA trusted_schema=OFF")
            has_table = db.execute(
                "SELECT 1 FROM sqlite_master WHERE type IN ('table','view') AND name='simple_translation' LIMIT 1"
            ).fetchone()
            if not has_table:
                raise ValueError("所选 SQLite 文件缺少 simple_translation 表，请确认来自 WikDict 官方下载站")
            query = "SELECT written_rep, trans_list FROM simple_translation ORDER BY max_score DESC, written_rep"
            for word, text in db.execute(query):
                if isinstance(word, str) and word.strip() and isinstance(text, str) and text.strip():
                    w = word.strip()
                    for part in text.split(" | "):
                        p = part.strip()
                        if p:
                            yield w, p
    except sqlite3.Error as exc:
        raise ValueError("读取 WikDict SQLite 词典失败，请确认文件完整且未损坏") from exc


def read_wikdict_sqlite(primary_path: Path, reverse_path: Path | None = None) -> Iterator[str]:
    """Read WikDict sqlite/2 (or wdweb) DBs read-only and yield unified Engel JSONL rows."""
    direct: dict[str, dict[str, None]] = {}
    for de, zh in _iter_wikdict_pairs(primary_path):
        direct.setdefault(de, {})[zh] = None
    if not direct:
        raise ValueError("未找到德汉记录，请核对下载来源和格式")

    reverse: dict[str, dict[str, None]] = {}
    if reverse_path is not None:
        for _zh, de in _iter_wikdict_pairs(reverse_path):
            if de not in direct:
                reverse.setdefault(de, {})[_zh] = None

    for word, meanings in direct.items():
        entry = {"id": word, "headword": word, "gloss_zh": "；".join(meanings)}
        yield json.dumps(entry, ensure_ascii=False) + "\n"
    for word, meanings in reverse.items():
        values = list(meanings)[:10]
        entry = {"id": word, "headword": word, "gloss_zh": "反查参考：" + "；".join(values)}
        yield json.dumps(entry, ensure_ascii=False) + "\n"


def _required(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} 应为非空文本")
    return value.strip()


def _language(lang: str) -> str:
    code = _required(lang, "lang").lower()
    if not registry.has(code):
        raise ValueError(f"未安装该语种插件：{code}")
    return code


def _lines(text: str) -> Iterator[str]:
    # splitlines() and StringIO(text) would allocate another whole dictionary.
    start = 0
    while start < len(text):
        end = text.find("\n", start)
        if end < 0:
            yield text[start:]
            return
        yield text[start:end + 1]
        start = end + 1


def _rows(raw: str | Iterable[str], lang: str) -> Iterator[tuple[int, dict | None]]:
    lines = _lines(raw) if isinstance(raw, str) else iter(raw)
    for first_no, first in enumerate(lines, 1):
        first = first.removeprefix("\ufeff")
        if first.strip():
            break
    else:
        return
    source = chain((first,), lines)
    if first.lstrip().startswith("{"):
        for n, line in enumerate(source, first_no):
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except (ValueError, RecursionError) as exc:
                raise ValueError(f"第 {n} 行：JSONL 格式错误") from exc
            if not isinstance(row, dict):
                raise ValueError(f"第 {n} 行：每行应为一个 JSON 对象")
            yield n, row
        return

    reader = csv.reader(source, strict=True)
    try:
        header = [key.strip().lower() for key in next(reader)]
        if not {"word", "translation"}.issubset(header) or len(set(header)) != len(header):
            raise ValueError(f"第 {first_no} 行：需要 JSONL 或带 word、translation 列的 ECDICT CSV")
        if lang != "en":
            raise ValueError("ECDICT CSV 只适用于英语词典")
        for fields in reader:
            if not fields:
                continue
            n = first_no - 1 + reader.line_num
            if len(fields) != len(header):
                raise ValueError(f"第 {n} 行：CSV 列数与表头不符")
            row = dict(zip(header, fields))
            row["headword"] = row.pop("word")
            row["gloss_zh"] = row.pop("translation").replace("\\n", "\n")
            if not row["gloss_zh"].strip():
                yield n, None  # ECDICT includes some English-only records
                continue
            row["gloss_l2"] = row.pop("definition", "").replace("\\n", "\n")
            row["ipa"] = row.pop("phonetic", "")
            for field in ("frq", "bnc"):
                rank = row.get(field, "").strip()
                if rank.isdecimal() and int(rank) > 0:
                    row["frequency_rank"] = int(rank)
                    break
            yield n, row
    except csv.Error as exc:
        raise ValueError(f"第 {first_no - 1 + reader.line_num} 行：CSV 格式错误：{exc}") from exc


def _prepare(row: dict, lang: str) -> tuple[str, str, str]:
    if "lang" in row and _normalize_lang(_required(row["lang"], "lang"), lang) != lang:
        raise ValueError(f"语种与当前词典（{lang}）不符")
    word = row["headword"] = _required(row.get("headword"), "headword")
    row["gloss_zh"] = _required(row.get("gloss_zh"), "gloss_zh")
    for key in ("pos", "sense_key", "domain", "cefr_level", "ipa", "gloss_l2", "entry_type"):
        if row.get(key) is not None and not isinstance(row[key], str):
            raise ValueError(f"{key} 应为文本")
    rank = row.get("frequency_rank")
    if rank is not None and (type(rank) is not int or not 0 <= rank <= 2**63 - 1):
        raise ValueError("frequency_rank 应为非负整数")
    if row.get("morphology") is not None and not isinstance(row["morphology"], dict):
        raise ValueError("morphology 应为对象")
    contexts = row.get("contexts")
    if contexts is not None and (not isinstance(contexts, list) or not all(isinstance(c, dict) for c in contexts)):
        raise ValueError("contexts 应为例句对象数组")
    source_id = row.get("id")
    if source_id is None:
        lexical = [word, *(row.get(k) or "" for k in ("pos", "sense_key", "domain", "gloss_zh"))]
        key = "fallback:" + hashlib.sha256(json.dumps(lexical, ensure_ascii=False).encode()).hexdigest()
    elif type(source_id) in (int, str) and str(source_id).strip():
        key = "id:" + str(source_id)
    else:
        raise ValueError("id 应为整数或非空文本")
    payload = json.dumps(row, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    return _normalized(word), key, payload


class Extensions:
    def __init__(self, path: Path, *, readonly=False):
        self.path = Path(path).resolve()
        self.readonly = readonly
        if not readonly:
            self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            app_id = db.execute("PRAGMA application_id").fetchone()[0]
            if app_id == _APP_ID:
                return
            if readonly or app_id or db.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone():
                raise ValueError("指定文件不是独立扩展词典库")
            db.execute("PRAGMA auto_vacuum=FULL")  # reclaim freed pages on uninstall
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("BEGIN IMMEDIATE")
            db.execute(f"PRAGMA application_id={_APP_ID}")
            db.execute("""CREATE TABLE IF NOT EXISTS packs (
                id INTEGER PRIMARY KEY, lang TEXT NOT NULL, name TEXT NOT NULL,
                version TEXT NOT NULL, license_text TEXT NOT NULL, count INTEGER NOT NULL,
                UNIQUE(lang, name))""")
            db.execute("""CREATE TABLE IF NOT EXISTS senses (
                pack_id INTEGER NOT NULL REFERENCES packs(id) ON DELETE CASCADE,
                normalized TEXT NOT NULL, source_key TEXT NOT NULL, payload TEXT NOT NULL,
                UNIQUE(pack_id, source_key))""")
            db.execute("CREATE INDEX IF NOT EXISTS by_word ON senses(pack_id, normalized)")

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        uri = self.path.as_uri() + ('?mode=ro' if self.readonly else '')
        with closing(sqlite3.connect(uri, uri=True, timeout=30)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            yield db

    def install(self, raw_text: str | Iterable[str], lang: str, name: str,
                version: str, license_text: str) -> dict:
        """Replace one pack atomically. Accept a string or an open UTF-8 text stream."""
        lang, name = _language(lang), _required(name, "name")
        version = _required(version, "version")
        license_text = _required(license_text, "license_text")
        with self._connect() as db:
            db.execute("DELETE FROM packs WHERE lang=? AND name=?", (lang, name))
            pack_id = db.execute("INSERT INTO packs(lang,name,version,license_text,count) VALUES(?,?,?,?,0)",
                                 (lang, name, version, license_text)).lastrowid
            count = skipped = 0
            for n, row in _rows(raw_text, lang):
                if row is None:
                    skipped += 1
                    continue
                try:
                    db.execute("INSERT INTO senses(pack_id,normalized,source_key,payload) VALUES(?,?,?,?)",
                               (pack_id, *_prepare(row, lang)))
                except sqlite3.IntegrityError as exc:
                    raise ValueError(f"第 {n} 行：同一词典的 id 重复或无 id 义项重复") from exc
                except (ValueError, RecursionError) as exc:
                    raise ValueError(f"第 {n} 行：{exc}") from exc
                count += 1
            if not count:
                raise ValueError("词典内容为空")
            db.execute("UPDATE packs SET count=? WHERE id=?", (count, pack_id))
        return dict(lang=lang, name=name, version=version, license_text=license_text, count=count, skipped=skipped)

    def install_wikdict_sqlite(
        self,
        primary_path: Path,
        reverse_path: Path | None = None,
        *,
        name: str = "",
        version: str = "",
        license_text: str = "",
    ) -> dict:
        """Install WikDict de-zh (and optional zh-de reverse) directly without convert.py."""
        final_name = (name or "").strip() or DEFAULT_WIKDICT_NAME
        final_version = (version or "").strip() or DEFAULT_WIKDICT_VERSION
        default_lic = DEFAULT_WIKDICT_LICENSE + ("（含汉德反查）" if reverse_path is not None else "")
        final_license = (license_text or "").strip() or default_lic
        return self.install(
            read_wikdict_sqlite(primary_path, reverse_path),
            "de",
            final_name,
            final_version,
            final_license,
        )

    def install_ecdict_file(
        self,
        csv_path: Path,
        *,
        name: str = "",
        version: str = "",
        license_text: str = "",
    ) -> dict:
        """Stream an ECDICT CSV file directly into the extension dictionary store."""
        path = Path(csv_path)
        if path.is_symlink() or not path.is_file():
            raise ValueError("ECDICT CSV 文件不存在或包含符号链接")
        final_name = (name or "").strip() or DEFAULT_ECDICT_NAME
        final_version = (version or "").strip() or DEFAULT_ECDICT_VERSION
        final_license = (license_text or "").strip() or DEFAULT_ECDICT_LICENSE
        with path.open("r", encoding="utf-8-sig", newline="") as stream:
            return self.install(stream, "en", final_name, final_version, final_license)

    def list_packs(self, lang: str) -> list[dict]:
        with self._connect() as db:
            return [dict(row) for row in db.execute(
                "SELECT lang,name,version,license_text,count FROM packs WHERE lang=? ORDER BY name",
                (_language(lang),))]

    def remove(self, lang: str, name: str) -> bool:
        with self._connect() as db:
            return bool(db.execute("DELETE FROM packs WHERE lang=? AND name=?",
                                   (_language(lang), _required(name, "name"))).rowcount)

    def lookup(self, lang: str, normalized_words: list[str]) -> dict[str, list[dict]]:
        lang = _language(lang)
        words = list(dict.fromkeys(map(_normalized, normalized_words)))
        result: dict[str, list[dict]] = {}
        if not words:
            return result
        with self._connect() as db:
            db.execute("BEGIN")  # pin one snapshot across all packs and batches
            for pack in db.execute("SELECT * FROM packs WHERE lang=? ORDER BY name", (lang,)):
                for start in range(0, len(words), 500):
                    batch = words[start:start + 500]
                    params = ",".join("?" for _ in batch)
                    rows = db.execute(f"""SELECT normalized,source_key,payload FROM senses
                        WHERE pack_id=? AND normalized IN ({params}) ORDER BY normalized,rowid""",
                                      (pack["id"], *batch))
                    for row in rows:
                        entry = json.loads(row["payload"])
                        # Only an actual local record may point at a card or a DB row.
                        entry.pop('entry_source', None)
                        entry.pop('_extension', None)
                        identity = json.dumps([lang, pack["name"], row["source_key"]], ensure_ascii=False)
                        entry["sense_uid"] = "ext:" + hashlib.sha256(identity.encode()).hexdigest()
                        entry["lang"] = lang
                        entry["provenance"] = dict(kind="extension", lang=lang, name=pack["name"],
                                                   source=pack["name"], version=pack["version"],
                                                   license_text=pack["license_text"], source_id=entry.get("id"))
                        result.setdefault(row["normalized"], []).append(entry)
        return result
