"""CPU translation of short selections. All model files are installed separately."""
from functools import lru_cache
import logging
import re
from threading import Lock

from app import paths


EN_ZH = 'translate-en_zh-1_9'
DE_EN = 'translate-de_en-1_3'
_lock = Lock()


@lru_cache(maxsize=2)
def _load(folder):
    import ctranslate2
    import sentencepiece

    tokenizer = sentencepiece.SentencePieceProcessor(model_file=str(folder / 'sentencepiece.model'))
    model = ctranslate2.Translator(str(folder / 'model'), device='cpu', compute_type='int8', intra_threads=2)
    return tokenizer, model


@lru_cache(maxsize=512)
def _step(folder, text):
    tokenizer, model = _load(folder)
    pieces = tokenizer.encode(text, out_type=str)
    result = model.translate_batch([pieces], beam_size=4, max_decoding_length=40,
                                   no_repeat_ngram_size=3)[0]
    return ''.join(result.hypotheses[0]).replace('▁', ' ').strip()


def translate(lang, text):
    if lang not in ('en', 'de'):
        return ''
    folders = [paths.MODELS_DIR / EN_ZH]
    if lang == 'de':
        folders.insert(0, paths.MODELS_DIR / DE_EN)
    if not all((folder / 'model/model.bin').is_file() for folder in folders):
        return ''
    try:
        with _lock:  # avoid loading the same model twice on concurrent cold starts
            for folder in folders:
                text = _step(folder, text)
                if not text or '<unk>' in text or len(text) > 100:
                    return ''
        return text if re.search(r'[\u3400-\u9fff]', text) else ''
    except (ImportError, OSError, RuntimeError, ValueError):
        logging.getLogger(__name__).warning('离线翻译组件或模型不可用')
        return ''
