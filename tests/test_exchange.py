"""Offline format round trips, without a database or filesystem extraction."""
import hashlib
import io
import json
import zipfile

import pytest

from app.core import exchange
from app.core.exchange import decode_book, encode_book, encode_txt
from app.core.importer import parse_batch_text
from app.core.models import EntryItem


META = dict(book_uid='book:01', title='出行 Wörter', lang='de', domain='交通', level='A2',
            author='示例作者', version='2.1', source='Beispiele', license_text='CC BY 4.0')
ENTRY = dict(
    lang='de', lemma_uid='lemma:1', sense_uid='de:1', sense_key='depart',
    headword='abfahren', gloss_zh='出发', gloss_l2='losfahren', pos='v.', domain='交通',
    cefr_level='A2', frequency_rank=500, ipa='ˈapˌfaːʁən', etymology_note='ab + fahren',
    cognates=['Fahrt'], sense_synonyms={'losfahren': '侧重出发'}, confusables={'anfahren': '起步'},
    morphology=dict(prefix='ab', separable=True, pres_3sg='fährt ab', collocations=['pünktlich abfahren']),
    extra_fields={'用法': {'语体': ['书面', '口语']}},
    provenance=dict(kind='extension', name='Reisen', license_text='CC BY 4.0', version='2', source_id=123),
    contexts=[dict(sentence='Der Zug ___ um fünf ___.', target_form='fährt ... ab', blank_answers=['fährt', 'ab'],
                   inflection_tier=1, tense_hint='Präsens', translation_zh='火车五点出发。', collocation_hint='时间',
                   valid_synonyms=['fährt ... los'], synonym_notes={'fährt ... los': '也可指启程'}, difficulty=1)],
)


def _unpack(data):
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        assert set(archive.namelist()) == {'manifest.json', 'entries.jsonl'}
        return json.loads(archive.read('manifest.json')), archive.read('entries.jsonl')


def _zip(manifest, body, *, extra=None, compression=zipfile.ZIP_DEFLATED):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', compression=compression) as archive:
        archive.writestr('manifest.json', json.dumps(manifest))
        archive.writestr('entries.jsonl', body)
        if extra:
            archive.writestr(extra, b'unexpected')
    return buf.getvalue()


def test_vbook_preserves_full_senses_examples_relations_and_order():
    entries = [ENTRY, dict(ENTRY, sense_uid='de:2', sense_key='leave', gloss_zh='离开\n某地 | ✓'),
               dict(lang='de', headword='die Straße', gloss_zh='', sense_uid='de:3')]
    data = encode_book(META, entries)
    manifest, body = _unpack(data)
    assert manifest['format'] == 'vbook' and manifest['format_version'] == 1
    assert manifest['metadata'] == META and manifest['entry_count'] == 3
    assert manifest['entries_sha256'] == hashlib.sha256(body).hexdigest()
    assert [json.loads(row) for row in body.splitlines()] == entries
    assert decode_book(data) == (META, entries)
    assert decode_book(encode_book(*decode_book(data))) == (META, entries)


def test_export_does_not_copy_local_identifiers_settings_or_study_history():
    private = 'LOCAL_ONLY'
    ctx = dict(ENTRY['contexts'][0], id=private, entry_id=private)
    entry = EntryItem(**dict(ENTRY, id=private, root_entry_id=private, entry_source='custom',
                             audio_url=private, contexts=[ctx])).model_dump()
    entry.update(card_id=private, fsrs_state=private, user_answers=private, progress=private)
    entry['contexts'][0].update(user_id=private, last_review=private)
    entry['provenance']['profile'] = private
    entry['extra_fields'].update(review_logs=[private], custom={'api_key': private, '语法': '可分动词'})
    entry['morphology']['cards'] = [private]
    metadata = dict(META, settings=private, id=private, studied=99, ai_api_key=private)
    data = encode_book(metadata, [entry])
    manifest, content = _unpack(data)
    assert private not in json.dumps(manifest) + content.decode() + encode_txt(metadata, [entry])
    assert 'entry_source' not in content.decode()
    meta, [clean] = decode_book(data)
    assert meta == META and clean['contexts'] == ENTRY['contexts']
    assert clean['extra_fields']['custom'] == {'语法': '可分动词'}
    assert entry['morphology']['cards'] == [private]  # no in-place redaction


def test_txt_headers_stable_ids_and_bare_words_round_trip():
    rows = [ENTRY, dict(lang='de', headword='A: B, C', gloss_zh='', sense_uid='de:2'),
            dict(lang='de', headword='die Straße', gloss_zh='街道', sense_uid='de:3')]
    text = encode_txt(META, rows)
    assert text.startswith('# 格式版本: 1\n')
    assert '# 义项标识: de:1\nabfahren | 出发\n' in text and 'A: B, C\n' in text
    assert 'Der Zug' not in text
    result = parse_batch_text(text, 'de', catalog_mode=True)
    assert not result['errors'] and not result['warnings']
    assert result['metadata'] == dict(META, format_version='1')
    for key in ('headword', 'gloss_zh', 'sense_uid'):
        assert [e[key] for e in result['entries']] == [e[key] for e in rows]


def test_txt_multiline_data_cannot_create_more_rows_or_headers():
    text = encode_txt(dict(META, title='Beispiele\n# 语种: en'), [dict(ENTRY, gloss_zh='出发｜启程\n跑 | 走')])
    result = parse_batch_text(text, 'de', catalog_mode=True)
    assert not result['errors'] and result['metadata']['lang'] == 'de'
    assert len(result['entries']) == 1 and result['entries'][0]['gloss_zh'] == '出发∣启程 跑 ∣ 走'


def test_english_words_that_resemble_txt_syntax_are_not_skipped():
    meta = dict(META, lang='en', title='Punctuation')
    words = ['word', '#hashtag', '//', '===', '---', 'café']
    rows = [dict(lang='en', headword=w, gloss_zh='释义' if i == 0 else '', sense_uid=f'en:{i}')
            for i, w in enumerate(words)]
    assert decode_book(encode_book(meta, rows)) == (meta, rows)
    parsed = parse_batch_text(encode_txt(meta, rows), 'en', catalog_mode=True)
    assert not parsed['errors'] and [e['headword'] for e in parsed['entries']] == words


@pytest.mark.parametrize('changes', [
    {'sense_uid': ''}, {'sense_uid': 'a\n# 语种: en'}, {'lang': 'en'}, {'headword': ' '},
    {'contexts': [None]}, {'contexts': [{'sentence': '', 'target_form': 'foo'}]},
    {'contexts': [dict(ENTRY['contexts'][0], inflection_tier=9)]},
    {'frequency_rank': 2**63}, {'sense_synonyms': ['x']}, {'extra_fields': {'x': float('inf')}},
])
def test_invalid_entries_rejected_on_both_paths(changes):
    with pytest.raises(ValueError):
        encode_book(META, [dict(ENTRY, **changes)])
    manifest, _ = _unpack(encode_book(META, [ENTRY]))
    body = json.dumps(dict(ENTRY, **changes)).encode()
    manifest['entries_sha256'] = hashlib.sha256(body).hexdigest()
    with pytest.raises(ValueError):
        decode_book(_zip(manifest, body))


def test_bad_version_count_integrity_and_duplicate_identifiers():
    manifest, body = _unpack(encode_book(META, [ENTRY]))
    for changes in ({'format_version': 2}, {'format_version': True}, {'format': 'other'},
                    {'entry_count': True}, {'entry_count': 2}, {'entry_count': 0},
                    {'metadata': dict(META, license_text='public domain')}):
        with pytest.raises(ValueError):
            decode_book(_zip(dict(manifest, **changes), body))
    with pytest.raises(ValueError, match='校验'):
        decode_book(_zip(manifest, body.replace(b'abfahren', b'anhalten')))
    with pytest.raises(ValueError, match='重复'):
        encode_book(META, [ENTRY, ENTRY])
    with pytest.raises(ValueError, match='重复'):
        decode_book(_zip(dict(manifest, entry_count=2, entries_sha256=hashlib.sha256(body * 2).hexdigest()), body * 2))
    ambiguous = b'{"lang":"en",' + body[1:]
    with pytest.raises(ValueError, match='JSON'):
        decode_book(_zip(dict(manifest, entries_sha256=hashlib.sha256(ambiguous).hexdigest()), ambiguous))


def test_zip_boundaries(monkeypatch):
    data = encode_book(META, [ENTRY])
    manifest, body = _unpack(data)
    for invalid in (b'not zip', data[:-5], _zip(manifest, body, extra='../bad'),
                    _zip(manifest, body, compression=zipfile.ZIP_BZIP2), _zip(manifest, b'\xff\n')):
        with pytest.raises(ValueError):
            decode_book(invalid)
    with pytest.warns(UserWarning, match='Duplicate'):
        duplicate = _zip(manifest, body, extra='manifest.json')
    with pytest.raises(ValueError, match='重复'):
        decode_book(duplicate)
    monkeypatch.setattr(exchange, '_MAX_LINE', len(body) - 1)
    with pytest.raises(ValueError, match='超限'):
        decode_book(data)
    monkeypatch.setitem(exchange._MEMBERS, 'entries.jsonl', len(body) - 1)
    with pytest.raises(ValueError, match='解压'):
        decode_book(data)
    monkeypatch.setattr(exchange, 'MAX_BOOK_BYTES', len(data) - 1)
    with pytest.raises(ValueError, match='过大'):
        decode_book(data)
