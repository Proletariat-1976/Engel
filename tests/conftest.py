"""Keep tests independent of installed dictionaries, audio and user profiles."""
import json

import pytest

from app import paths
from app.core import database, quotes


@pytest.fixture(autouse=True)
def private_storage(tmp_path, monkeypatch):
    root = tmp_path / 'runtime'
    user, lex = root / 'user', root / 'lexicons'
    # Isolate optional bundled indexes, without replacing the real frontend.
    monkeypatch.setattr(paths, 'ASSETS_DIR', root / 'assets')
    monkeypatch.setattr(paths, 'DATA_DIR', root)
    monkeypatch.setattr(paths, 'USER_DATA_DIR', user)
    monkeypatch.setattr(paths, 'LEXICONS_DIR', lex)
    monkeypatch.setattr(paths, 'AUDIO_CONFIG_PATH', root / 'audio.json')
    monkeypatch.setattr(paths, 'QUOTES_PATH', root / 'quotes.json')
    monkeypatch.setattr(quotes, 'QUOTES_PATH', paths.QUOTES_PATH)
    monkeypatch.setattr(paths, 'MODELS_DIR', root / 'models')
    monkeypatch.setattr(database, 'ROOT_INDEX_PATH', root / 'none.gz')
    # DatabaseManager imports the defaults by value.
    for module in (paths, database):
        monkeypatch.setattr(module, 'USER_DB_PATH', user / 'test.db')
        monkeypatch.setattr(module, 'SEED_DB_PATH', lex / 'seed.db')
        monkeypatch.setattr(module, 'SEEDS_DIR', root / 'seeds')


@pytest.fixture
def tiny_seeds(private_storage):
    """Opt in to a tiny read-only lexicon for legacy and mixed-source cases."""
    rows = []

    def add(uid, word, gloss, examples, **morphology):
        contexts = [dict(id=f'{uid}_c{i}', sentence=text, target_form=word, blank_answers=[word])
                    for i, text in enumerate(examples, start=1)]
        rows.append(dict(id=uid, lang=uid[:2], headword=word, gloss_zh=gloss,
                         gloss_l2='Test definition', morphology=morphology, contexts=contexts))

    add('de_fixture_a', 'der Tisch', '桌子', ['Hier ist ___.', 'Wo steht ___?'],
        gender='der', lemma='Tisch', plural='die Tische')
    add('de_fixture_b', 'die Straße', '街道', ['Dort ist ___.'],
        gender='die', lemma='Straße', plural='die Straßen')
    add('de_fixture_c', 'nehmen', '拿', ['Wir ___ das.'],
        verb_class='strong', infinitive='nehmen', pres_3sg='nimmt',
        praeteritum='nahm', partizip_ii='genommen', perfekt_aux='hat', separable=False)
    add('de_test', 'heute', '今天', ['Es regnet ___.'])
    add('en_fixture_a', 'bear', '承受', ['I can ___ it.'])
    add('en_fixture_b', 'optimistic', '乐观的', ['I am ___.', 'Stay ___.'])
    paths.SEEDS_DIR.mkdir(parents=True)
    (paths.SEEDS_DIR / 'test.json').write_text(json.dumps(rows), encoding='utf-8')
