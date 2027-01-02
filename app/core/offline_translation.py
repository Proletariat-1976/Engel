"""CPU translation of short selections. All model files are installed separately."""
from __future__ import annotations

from functools import lru_cache
from importlib.util import find_spec
import logging
from pathlib import Path
import re
from threading import Lock
from typing import Any

from app import paths


EN_ZH = 'translate-en_zh-1_9'
DE_EN = 'translate-de_en-1_3'
_lock = Lock()


def runtime_available(components_dir: Path | None = None) -> bool:
    if _site_dir_if_complete(components_dir) is not None:
        return True
    try:
        return all(find_spec(name) is not None for name in ('ctranslate2', 'sentencepiece'))
    except (ImportError, ValueError):
        return False


def is_model_installed(model_name: str, models_dir: Path | None = None) -> bool:
    base = Path(models_dir) if models_dir is not None else paths.MODELS_DIR
    folder = base / model_name
    return (folder / 'model' / 'model.bin').is_file() and (folder / 'sentencepiece.model').is_file()


def clear_caches() -> None:
    from app.core.translation_worker import shutdown_translation_workers
    with _lock:
        shutdown_translation_workers()
        _step.cache_clear()
        _load.cache_clear()


def _site_dir_if_complete(components_dir: Path | None = None) -> Path | None:
    base = Path(components_dir) if components_dir is not None else paths.COMPONENTS_DIR
    site = base / 'translation'
    if site.is_dir() and all(
        (site / pkg).is_dir() or (site / f'{pkg}.py').is_file()
        for pkg in ('ctranslate2', 'sentencepiece')
    ):
        return site.resolve()
    return None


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


def translate(lang, text, *, components_dir: Path | None = None, models_dir: Path | None = None):
    if lang not in ('en', 'de'):
        return ''
    base_models = Path(models_dir) if models_dir is not None else paths.MODELS_DIR
    folders = [base_models / EN_ZH]
    if lang == 'de':
        folders.insert(0, base_models / DE_EN)
    if not all((folder / 'model/model.bin').is_file() for folder in folders):
        return ''
    site = _site_dir_if_complete(components_dir)
    if site is not None:
        from app.core.translation_worker import translate_via_worker
        try:
            with _lock:
                out = translate_via_worker(base_models, site, lang, text)
            return out if (out and '<unk>' not in out and len(out) <= 100 and re.search(r'[\u3400-\u9fff]', out)) else ''
        except (ImportError, OSError, RuntimeError, ValueError):
            logging.getLogger(__name__).warning('离线翻译子进程组件或模型不可用')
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


def self_test(lang: str, *, components_dir: Path | None = None, models_dir: Path | None = None) -> dict[str, Any]:
    if lang not in ('en', 'de'):
        raise ValueError('仅支持 en 或 de 离线翻译自检')
    sample = 'sunflower' if lang == 'en' else 'Sonnenblume'
    output = translate(lang, sample, components_dir=components_dir, models_dir=models_dir)
    ok = bool(output and re.search(r'[\u3400-\u9fff]', output))
    return {'ok': ok, 'lang': lang, 'sample_input': sample, 'sample_output': output}
