"""Exercise the plugins with minimal, in-memory forms and no lexical assets."""
from app.core.models import AppSettings, ContextItem, EntryItem
from app.plugins.base import compute_diff_spans, make_word_skeleton
from app.plugins.registry import registry


def grade(entry, ctx, *answers, attempt=1):
    return registry.get(entry.lang).grade(list(answers), entry, ctx, 'concept_recall',
                                         AppSettings(), attempt_number=attempt)


def test_english_synonym_and_typo_retry():
    entry = EntryItem(id='e', lang='en', headword='optimistic', pos='adj.')
    ctx = ContextItem(id='c', entry_id='e', sentence='Stay ___.', target_form='optimistic',
                      blank_answers=['optimistic'], valid_synonyms=['hopeful'])
    synonym = grade(entry, ctx, 'hopeful')
    assert synonym.verdict == 'valid_synonym' and synonym.free_retry
    first = grade(entry, ctx, 'optimsitic')
    second = grade(entry, ctx, 'optimsitic', attempt=2)
    assert first.verdict == 'typo' and first.free_retry
    assert second.verdict == 'form_slip' and not second.free_retry
    assert 'spelling_error' in second.diagnostics


def test_english_preposition_and_irregular_verb():
    chunk = EntryItem(id='p', lang='en', entry_type='chunk', headword='comply with')
    ctx = ContextItem(id='c', entry_id='p', sentence='Please ___ this rule.',
                      target_form='comply with', blank_answers=['comply with'])
    prep = grade(chunk, ctx, 'comply to')
    assert prep.verdict == 'form_slip' and 'preposition_error' in prep.diagnostics
    verb = EntryItem(id='v', lang='en', headword='forbid', pos='v.',
                     morphology=dict(verb_class='irregular', past='forbade', past_participle='forbidden'))
    ctx = ContextItem(id='past', entry_id='v', sentence='They ___ it.', inflection_tier=2,
                      target_form='forbade', blank_answers=['forbade'])
    result = grade(verb, ctx, 'forbidded')
    assert result.verdict == 'form_slip' and result.trigger_form_drill
    assert 'irregular_verb_error' in result.diagnostics


def test_german_strong_verb_and_prefix():
    plugin = registry.get('de')
    verb = EntryItem(id='v', lang='de', headword='nehmen', morphology=dict(
        verb_class='strong', infinitive='nehmen', pres_3sg='nimmt', praeteritum='nahm', partizip_ii='genommen', perfekt_aux='hat'))
    ctx = ContextItem(id='past', entry_id='v', sentence='Er ___ es.', inflection_tier=2,
                      target_form='nahm', blank_answers=['nahm'])
    assert plugin.supports_form_drill(verb)
    result = grade(verb, ctx, 'nehmte')
    assert result.verdict == 'form_slip' and result.trigger_form_drill
    assert 'strong_verb_stem_error' in result.diagnostics
    assert grade(verb, ctx, 'nehmen').verdict == 'form_slip'
    compound = EntryItem(id='m', lang='de', headword='mitnehmen', morphology=dict(
        verb_class='strong', infinitive='mitnehmen', prefix='mit', pres_3sg='nimmt mit',
        praeteritum='nahm mit', partizip_ii='mitgenommen', perfekt_aux='hat'))
    preview = plugin.build_stage0_preview(compound, root_entry=verb)
    assert preview['principal_parts'] == ['nimmt mit', 'nahm mit', 'hat mitgenommen']
    assert preview['root_family']['headword'] == 'nehmen'
    split = ContextItem(id='split', entry_id='m', sentence='Er ___ es ___.', inflection_tier=2,
                        target_form='nahm mit', blank_answers=['nahm', 'mit'])
    assert grade(compound, split, 'nahm', 'mit').verdict == 'exact'
    wrong = grade(compound, split, 'nahm', 'ab')
    assert wrong.verdict == 'form_slip' and 'separable_prefix_error' in wrong.diagnostics


def test_partial_omissions_and_masked_hints():
    assert '助动词' in make_word_skeleton('hat', mask_aux=True)
    assert make_word_skeleton('bear') == 'b _ _ _'
    assert compute_diff_spans('put with', 'put up with')
    assert compute_diff_spans('Tish', 'der Tisch')
