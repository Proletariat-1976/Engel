"""English inflection primitives shared with the course compiler."""
import re


_IRREGULAR_NOUNS = {
    'analysis': 'analyses',
    'thesis': 'theses',
    'mango': 'mangoes/mangos',
    'emphasis': 'emphases',
    'basis': 'bases',
    'calf': 'calves',
    'crisis': 'crises',
    'nucleus': 'nuclei',
    'phenomenon': 'phenomena',
    'penny': 'pence/pennies',
    'medium': 'media/mediums',
    'curriculum': 'curricula/curriculums',
    'formula': 'formulas/formulae',
    'series': 'series',
    'salmon': 'salmon',
    'cod': 'cod',
    'shrimp': 'shrimp/shrimps',
    'mosquito': 'mosquitoes/mosquitos',
    'volcano': 'volcanoes/volcanos',
    'child': 'children', 'person': 'people/persons', 'man': 'men', 'woman': 'women',
    'foot': 'feet', 'tooth': 'teeth', 'goose': 'geese', 'mouse': 'mice', 'ox': 'oxen',
    'sheep': 'sheep', 'deer': 'deer', 'fish': 'fish/fishes', 'life': 'lives',
    'leaf': 'leaves', 'knife': 'knives', 'wife': 'wives', 'half': 'halves',
    'wolf': 'wolves', 'shelf': 'shelves', 'loaf': 'loaves', 'thief': 'thieves',
}

def _s_form(word: str) -> str:
    if re.search('[^aeiou]y$', word):
        return word[:-1] + 'ies'
    if word.endswith(('sh', 'ch', 's', 'x', 'z')) or word in ('go', 'do', 'redo', 'outdo', 'hero', 'potato', 'tomato'):
        return word + 'es'
    return word + 's'


def _double(word: str) -> str:
    if word == 'panic':
        return 'panick'
    if word in (
        'begin', 'forget', 'prefer', 'admit', 'occur', 'permit', 'regret',
        'refer', 'forbid', 'quit', 'transfer', 'control', 'commit', 'submit',
        'equip', 'cancel', 'compel', 'omit', 'babysit', 'format', 'program', 'excel', 'rebel', 'infer', 'incur', 'overstep', 'transmit',
    ) or re.fullmatch(r'[^aeiou]*(?:qu)?[aeiou][bdfglmnprstz]', word):
        return word + word[-1]
    return word
