"""Pinned voice assets. Importing this module does not require the voice group."""
from __future__ import annotations

import hashlib
import ssl
import threading
import wave
from functools import lru_cache
from pathlib import Path
from tempfile import NamedTemporaryFile

import httpx

EN = 'https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.1/'
DE = 'https://huggingface.co/Godelaune/Kokoro-82M-ONNX-German-Martin/resolve/main/'
ASSETS = {
    'en': {
        'kokoro-v1.0.onnx': (EN + 'kokoro-v1.0.onnx', 'beb0d1848dee9a49da392cc3df26958d46cfa35d321edf434f52949153f0df3a'),
        'voices-v1.0.bin': (EN + 'voices-v1.0.bin', 'bca610b8308e8d99f32e6fe4197e7ec01679264efed0cac9140fe9c29f1fbf7d'),
    },
    'de': {
        'kokoro-martin.onnx': (DE + 'kokoro-martin.onnx', 'c302f1d8bc7adf40a842cb550e18c39a5026bdb1afdd29dbb700b501cb49276b'),
        'voices-martin.npz': (DE + 'voices-martin.npz', '5b9c8553398d7abf67498ce500c186cefaa7b68fed3e3d415da5380670105acd'),
    },
}
_GITHUB_ASSETS = {'kokoro-v1.0.onnx': 520133700, 'voices-v1.0.bin': 520134664}
_download_lock = threading.Lock()


def model_paths(directory: Path, lang: str) -> tuple[Path, Path]:
    if lang not in ASSETS:
        raise ValueError('此语种没有可用的 Kokoro 模型')
    model, voices = ASSETS[lang]
    return directory / model, directory / voices


@lru_cache(maxsize=16)
def _digest(path: Path, size: int, modified: int) -> str:
    with path.open('rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def verified(path: Path, expected: str) -> bool:
    try:
        stat = path.stat()
        return _digest(path, stat.st_size, stat.st_mtime_ns) == expected
    except FileNotFoundError:
        return False


def _fetch(client, url, dest, expected):
    with NamedTemporaryFile(dir=dest.parent, suffix='.part', delete_on_close=False) as f:
        with client.stream('GET', url, headers={'Accept': 'application/octet-stream'}) as response:
            response.raise_for_status()
            for chunk in response.iter_bytes(chunk_size=262144):
                f.write(chunk)
        f.close()
        temp = Path(f.name)
        if not verified(temp, expected):
            raise ValueError('SHA-256 校验失败')
        temp.replace(dest)


def download(directory: Path, lang: str, proxy_url: str) -> tuple[Path, Path]:
    paths = model_paths(directory, lang)
    with _download_lock, httpx.Client(verify=ssl.create_default_context(), follow_redirects=True,
                                     proxy=proxy_url.strip() or None, timeout=httpx.Timeout(120, connect=10)) as client:
        for path in paths:
            url, digest = ASSETS[lang][path.name]
            if verified(path, digest):
                continue
            mirror = (url.replace('huggingface.co/', 'hf-mirror.com/') if lang == 'de' else
                      f'https://api.github.com/repos/thewh1teagle/kokoro-onnx/releases/assets/{_GITHUB_ASSETS[path.name]}')
            for source in (url, mirror):
                try:
                    _fetch(client, source, path, digest)
                    break
                except (httpx.HTTPError, ValueError) as exc:
                    if source == mirror:
                        raise RuntimeError(f'无法下载或校验 {path.name}。可从 {url} 下载，核对 SHA-256 为 {digest} 后放入 data/models/。') from exc
    return paths


# Share weights across profiles, never their cached recordings or settings.
@lru_cache(maxsize=2)
def load(directory: Path, lang: str):
    from kokoro_onnx import Kokoro
    model, voices = model_paths(directory, lang)
    for path in (model, voices):
        if not verified(path, ASSETS[lang][path.name][1]):
            raise FileNotFoundError(f'{path.name} 缺失或校验失败，请重新下载。')
    return Kokoro(str(model), str(voices))


def _fade_martin_tail(samples, rate, timings):
    """Fade only a quiet release after the final phone, never within it."""
    import numpy as np
    if not timings or len(timings) < 2 or timings[-1].phoneme != '.':
        return samples
    last = timings[-2]
    if not (0 <= last.start < last.end <= timings[-1].start <= len(samples) / rate):
        return samples
    end = round(last.end * rate)
    window = round(.020 * rate)
    fade = round(.045 * rate)
    if end < window or end + fade > len(samples):
        return samples
    # Timing estimates can fall inside a sustained fricative (e.g. ich).
    # Require a quiet boundary both in absolute terms and relative to speech.
    level = np.sqrt(np.mean(samples[end-window:end] ** 2))
    if level >= min(10 ** (-38 / 20), np.max(np.abs(samples)) * .02):
        return samples
    result = samples.copy()
    result[end:end+fade] *= np.cos(np.linspace(0, np.pi / 2, fade)) ** 2
    result[end+fade:] = 0
    return result


def write_wav(engine, path: Path, lang: str, voice: str, text: str, *, isolated_word: bool = False) -> None:
    import numpy as np
    locale = 'de' if lang == 'de' else ('en-gb' if voice.startswith('b') else 'en-us')
    if lang == 'de' and isolated_word:
        # Keep the stop for prosody but don't splice silence into a single word.
        samples, rate, timings = engine.create_timed(text, voice=voice, lang=locale,
                                                     sentence_pause=0, clause_pause=0)
    else:
        # Martin's default 100 ms clause gaps run parenthetical phrases together.
        samples, rate = engine.create(text, voice=voice, lang=locale,
                                      clause_pause=0.25 if lang == 'de' else 0.10)
    if not samples.size or not np.isfinite(samples).all():
        raise RuntimeError('Kokoro 未生成有效音频')
    if lang == 'de' and isolated_word:
        samples = _fade_martin_tail(samples, rate, timings)
    pcm = (np.clip(samples, -1, 1) * 32767).astype('<i2')
    with wave.open(str(path), 'wb') as wav:
        wav.setparams((1, 2, rate, 0, 'NONE', 'not compressed'))
        wav.writeframes(pcm.tobytes())
