"""Offline speech, three-tier routing, recordings/cache separation, and manual book prewarm."""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import subprocess
import threading
import time
import uuid
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory, TemporaryFile
from typing import Any, get_args

import httpx

from app.audio import kokoro
from app.audio.kokoro_worker import get_shared_worker
from app.core.models import AppSettings, EnglishVoice
from app.paths import AUDIO_CONFIG_PATH, BASE_DIR, CACHE_DIR, COMPONENTS_DIR, DATA_DIR, MODELS_DIR, RECORDINGS_DIR, USER_DATA_DIR
from app.plugins.registry import registry

logger = logging.getLogger(__name__)
MEDIA_TYPES = {'.wav': 'audio/wav', '.ogg': 'audio/ogg', '.mp3': 'audio/mpeg'}
_LANG_RE = re.compile(r'[a-z]{2,3}(?:-[A-Za-z0-9]{2,8})*')
_KOKORO_PACKAGES = ('kokoro_onnx', 'numpy', 'onnxruntime', 'phonemizer', 'espeakng_loader')
_ORIG_KOKORO_LOAD = kokoro.load
_ORIG_KOKORO_WRITE_WAV = kokoro.write_wav
_ESTIMATED_WORD_BYTES = 52 * 1024
_synthesis_lock = threading.Lock()


def _validate_lang(lang: str) -> None:
    if not _LANG_RE.fullmatch(lang) or len(lang) > 24 or lang in {'aux', 'con', 'nul', 'prn'}:
        raise ValueError('非法的语种目录标识')


def clean_text_for_speech(lang: str, text: str, kind: str = 'sentence') -> str:
    t = (text or '').strip()
    if kind == 'word':
        t = re.sub(r'\s*\+\s*(Akk|Dat|Gen|Nom)\b.*$', '', t, flags=re.IGNORECASE)
        t = t.replace('...', ' ').replace('…', ' ')
    t = re.sub(r'_{2,}', ' ', t)
    t = re.sub(r'（[^）]*[\u4e00-\u9fff][^）]*）', '', t)
    t = re.sub(r'\([^)]*[\u4e00-\u9fff][^)]*\)', '', t)
    if lang == 'de' and kind == 'sentence':
        # Mark parenthetical pauses, not numeric ranges or compound hyphens.
        t = re.sub(r'\s+[–—]\s+', ', ', t)
        t = re.sub(r'([,.;:!?]),', r'\1', t)
    return ' '.join(t.split())


def _voice(lang: str, settings: AppSettings | None) -> str:
    if lang == 'en' and settings:
        return settings.english_voice
    return registry.get(lang).audio_profile()['kokoro_voice']


_DE_ARTICLE_NOUN = re.compile(r'(?:der|die|das)\s+[^\W\d_]+(?:-[^\W\d_]+)*', re.IGNORECASE)


def _local_prompt(lang: str, cleaned: str, kind: str) -> str:
    # Martin fronts the initial /a/ in the isolated phrase. Parentheses cue
    # the preferred prosody without changing the headword or sentence audio.
    if lang == 'de' and kind == 'word' and cleaned.casefold() == 'achten auf':
        return '(achten auf)'
    # Kokoro can add a stray sound after a final consonant (nicht, das Öl, peak).
    # Mark the stop only for synthesis; keep the spelling for recording lookups.
    if kind == 'word' and (
        (lang == 'de' and (cleaned.isalpha() or bool(_DE_ARTICLE_NOUN.fullmatch(cleaned))))
        or (lang == 'en' and cleaned.casefold() == 'peak')
    ):
        return cleaned + '.'
    return cleaned


def _isolated_martin_word(lang: str, cleaned: str, kind: str) -> bool:
    return lang == 'de' and kind == 'word' and _local_prompt(lang, cleaned, kind) == cleaned + '.'


def compute_audio_key(lang: str, text: str, kind: str = 'sentence', settings: AppSettings | None = None) -> str:
    cleaned = clean_text_for_speech(lang, text, kind)
    version = ':'.join(digest[:12] for _, digest in kokoro.ASSETS[lang].values())
    revision = 3 if _local_prompt(lang, cleaned, kind) != cleaned else 2
    if _isolated_martin_word(lang, cleaned, kind):
        revision = 4
    raw = f'kokoro:{revision}|{version}|{_voice(lang, settings)}|{lang}|{kind}|{cleaned}'
    return hashlib.sha256(raw.encode()).hexdigest()[:24]


def _resolve_external_exe(raw_exe: str, roots: tuple[Path, ...]) -> Path | None:
    if not raw_exe or '\0' in raw_exe or raw_exe.startswith(('\\\\', '//')):
        return None
    candidate = Path(raw_exe)
    if os.name == 'nt' and candidate.suffix.lower() != '.exe':
        return None
    if candidate.is_absolute():
        resolved = candidate.resolve()
        if resolved.is_file() and os.access(resolved, os.X_OK):
            return resolved
        return None
    # Require explicit relative path separator so bare names never resolve via PATH.
    if '/' not in raw_exe and '\\' not in raw_exe:
        return None
    for root in roots:
        try:
            root_resolved = root.resolve()
            resolved = (root_resolved / candidate).resolve()
            if resolved.is_relative_to(root_resolved) and resolved.is_file() and os.access(resolved, os.X_OK):
                return resolved
        except OSError:
            continue
    return None


def _external_configuration(path: Path, roots: tuple[Path, ...] | None = None) -> tuple[dict[str, tuple[list[str], int]], list[str], bool]:
    """Read local per-language argv arrays. Never expose filesystem paths in status."""
    search_roots = roots if roots is not None else (BASE_DIR, DATA_DIR)
    try:
        if path.is_symlink() or path.stat().st_size > 65536:
            raise ValueError
        data = json.loads(path.read_text(encoding='utf-8-sig'))
        if not isinstance(data, dict):
            raise ValueError
    except FileNotFoundError:
        return {}, [], False
    except (OSError, ValueError, RecursionError):
        return {}, [], True
    valid: dict[str, tuple[list[str], int]] = {}
    invalid: list[str] = []
    for lang, spec in data.items():
        try:
            _validate_lang(lang)
        except ValueError:
            return {}, [], True
        try:
            if not isinstance(spec, dict) or spec.keys() - {'command', 'timeout'}:
                raise ValueError
            argv = spec.get('command')
            timeout = spec.get('timeout', 20)
            if type(timeout) is not int or not 1 <= timeout <= 120:
                raise ValueError
            if not isinstance(argv, list) or not argv or not all(
                isinstance(arg, str) and arg and '\0' not in arg for arg in argv
            ):
                raise ValueError
            exe = _resolve_external_exe(argv[0], search_roots)
            if exe is None:
                raise ValueError
            if argv[1:].count('{output}') != 1 or any(
                ('{' in arg or '}' in arg) and arg not in ('{output}', '{lang}') for arg in argv
            ):
                raise ValueError
            valid[lang] = ([str(exe), *argv[1:]], timeout)
        except (OSError, ValueError):
            invalid.append(lang)
    return valid, sorted(invalid), False


class CircuitBreaker:
    def __init__(self, max_failures: int = 3, cooldown_sec: float = 300.0) -> None:
        self.max_failures = max_failures
        self.cooldown_sec = cooldown_sec
        self._failures: dict[str, int] = {}
        self._tripped_at: dict[str, float] = {}
        self._lock = threading.Lock()

    def is_open(self, source: str) -> bool:
        with self._lock:
            ts = self._tripped_at.get(source)
            if ts is None:
                return False
            if time.monotonic() - ts >= self.cooldown_sec:
                self._tripped_at.pop(source, None)
                self._failures[source] = max(0, self.max_failures - 1)
                return False
            return True

    def record_success(self, source: str) -> None:
        with self._lock:
            self._failures[source] = 0
            self._tripped_at.pop(source, None)

    def record_failure(self, source: str) -> None:
        with self._lock:
            cnt = self._failures.get(source, 0) + 1
            self._failures[source] = cnt
            if cnt >= self.max_failures:
                self._tripped_at[source] = time.monotonic()

    def reset(self) -> None:
        with self._lock:
            self._failures.clear()
            self._tripped_at.clear()

    def status(self) -> dict[str, Any]:
        with self._lock:
            now = time.monotonic()
            active = sorted(src for src, ts in self._tripped_at.items() if now - ts < self.cooldown_sec)
            return {'tripped': active, 'failures': dict(self._failures)}


# One profile owns its queues. Study predictions supersede one another; imports
# and optional book prewarm yield to active study audio. HTTP never occupies the
# synthesizer, even while Wikimedia is unreachable.
Job = tuple[str, str, str, AppSettings]


class AudioManager:
    def __init__(
        self,
        cache_dir: Path | None = None,
        models_dir: Path | None = None,
        *,
        recordings_dir: Path | None = None,
        legacy_cache_dirs: tuple[Path, ...] | list[Path] | None = None,
        config_path: Path | None = None,
        components_dir: Path | None = None,
    ) -> None:
        if cache_dir is None:
            self.cache_dir = CACHE_DIR / 'audio'
            self.recordings_dir = Path(recordings_dir) if recordings_dir is not None else RECORDINGS_DIR
            self.legacy_cache_dirs = (
                tuple(Path(p) for p in legacy_cache_dirs)
                if legacy_cache_dirs is not None
                else (USER_DATA_DIR / 'audio_cache',)
            )
        else:
            self.cache_dir = Path(cache_dir)
            self.recordings_dir = Path(recordings_dir) if recordings_dir is not None else self.cache_dir.parent / 'recordings'
            self.legacy_cache_dirs = (
                tuple(Path(p) for p in legacy_cache_dirs) if legacy_cache_dirs is not None else ()
            )
        self.models_dir = Path(models_dir) if models_dir is not None else MODELS_DIR
        self.components_dir = Path(components_dir) if components_dir is not None else COMPONENTS_DIR
        self.config_path = Path(config_path) if config_path is not None else AUDIO_CONFIG_PATH
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.models_dir.mkdir(parents=True, exist_ok=True)
        self._breaker = CircuitBreaker()
        self._lock = threading.Lock()
        self._external_lock = threading.Lock()
        self._study: dict[str, Job] = {}
        self._imports: dict[str, Job] = {}
        self._online: dict[str, Job] = {}
        self._workers: dict[bool, threading.Thread] = {}
        self._running: dict[bool, str] = {}
        # Optional manual book prewarm job state
        self._prewarm_thread: threading.Thread | None = None
        self._prewarm_cancel = threading.Event()
        self._prewarm_resume = threading.Event()
        self._prewarm_resume.set()
        self._prewarm_state: dict[str, Any] = {
            'state': 'idle',
            'book_id': '',
            'book_title': '',
            'lang': '',
            'total': 0,
            'done': 0,
            'skipped': 0,
            'failed': 0,
            'remaining': 0,
            'estimated_mb': 0.0,
            'error': '',
        }

    def _external_roots(self) -> tuple[Path, ...]:
        roots: list[Path] = []
        for candidate in (self.config_path.parent, BASE_DIR, DATA_DIR):
            resolved = candidate.resolve()
            if resolved not in roots:
                roots.append(resolved)
        return tuple(roots)

    def _kokoro_site_dir(self) -> Path | None:
        candidate = self.components_dir / 'kokoro'
        if not candidate.is_dir():
            return None
        for pkg in _KOKORO_PACKAGES:
            if not ((candidate / pkg).is_dir() or (candidate / f'{pkg}.py').is_file()):
                return None
        return candidate.resolve()

    def _kokoro_source(self) -> str | None:
        if self._kokoro_site_dir() is not None:
            return 'component'
        try:
            if all(find_spec(name) is not None for name in _KOKORO_PACKAGES):
                return 'builtin'
        except (ImportError, ValueError):
            pass
        return None

    def capabilities(self) -> dict[str, bool]:
        return {'kokoro': self._kokoro_source() is not None}

    def _safe_lang_subdir(self, base: Path, lang: str, create: bool = False) -> Path:
        _validate_lang(lang)
        d = (base / lang).resolve()
        if not d.is_relative_to(base.resolve()):
            raise ValueError('非法的语种缓存路径')
        if create:
            d.mkdir(parents=True, exist_ok=True)
        return d

    def _lang_cache_dir(self, lang: str, create: bool = True) -> Path:
        return self._safe_lang_subdir(self.cache_dir, lang, create=create)

    def is_model_installed(self, lang: str) -> bool:
        if lang not in kokoro.ASSETS:
            return False
        try:
            return all(kokoro.verified(p, kokoro.ASSETS[lang][p.name][1])
                       for p in kokoro.model_paths(self.models_dir, lang))
        except OSError:
            return False

    def download_voice_model(self, lang: str, proxy_url: str = '') -> tuple[Path, Path]:
        if not self.capabilities()['kokoro']:
            raise RuntimeError('当前版本未提供 Kokoro 引擎。')
        return kokoro.download(self.models_dir, lang, proxy_url)

    def _find_in_dir(self, directory: Path, candidates: list[tuple[str, str]]) -> tuple[Path, str] | None:
        for name, source in candidates:
            path = directory / name
            try:
                if path.stat().st_size > 512:
                    return path, source
            except FileNotFoundError:
                pass
        return None

    def find_cached(self, lang: str, key: str, human: bool = False) -> tuple[Path, str] | None:
        candidates = [(f'{key}_human.ogg', 'wikimedia')] if human else []
        candidates.append((f'{key}_kokoro.wav', 'kokoro'))
        roots = (self.cache_dir, *self.legacy_cache_dirs)
        for root in roots:
            if not root.is_dir():
                continue
            try:
                directory = self._safe_lang_subdir(root, lang, create=False)
            except ValueError:
                continue
            hit = self._find_in_dir(directory, candidates)
            if hit:
                return hit
        return None

    def _find_recording(self, lang: str, cleaned: str, kind: str) -> tuple[Path, str] | None:
        from app.audio.import_cache import compute_import_key
        try:
            import_key = compute_import_key(lang, cleaned, kind)
        except ValueError:
            return None
        candidates = [(f'{import_key}{ext}', 'recording') for ext in ('.wav', '.ogg', '.mp3')]
        roots = (self.recordings_dir, *self.legacy_cache_dirs)
        for root in roots:
            if not root.is_dir():
                continue
            try:
                directory = self._safe_lang_subdir(root, lang, create=False)
            except ValueError:
                continue
            for name, source in candidates:
                path = directory / name
                try:
                    if not path.is_symlink() and path.is_file() and path.stat().st_size > 0:
                        return path, source
                except FileNotFoundError:
                    pass
        return None

    def _find_external_cached(self, lang: str, import_key: str) -> tuple[Path, str] | None:
        directory = self._lang_cache_dir(lang, create=False)
        return self._find_in_dir(directory, [(f'{import_key}_external.wav', 'external')])

    def _generate_external(self, lang: str, cleaned: str, dest: Path) -> None:
        from app.audio.import_cache import _check_audio
        commands, invalid, error = _external_configuration(self.config_path, self._external_roots())
        if error or lang in invalid:
            raise ValueError('请检查本机 data/audio.json 的格式和程序路径')
        if lang not in commands:
            raise FileNotFoundError('未配置此语种的外部音频生成器。')
        command, timeout = commands[lang]
        dest.parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=dest.parent) as tmp:
            output = Path(tmp) / 'speech.wav'
            replacements = {'{output}': str(output), '{lang}': lang}
            argv = [replacements.get(arg, arg) for arg in command]
            try:
                with TemporaryFile(dir=tmp) as stdin:
                    stdin.write((cleaned + '\n').encode('utf-8'))
                    stdin.seek(0)
                    subprocess.run(
                        argv,
                        stdin=stdin,
                        shell=False,
                        timeout=timeout,
                        check=True,
                        cwd=tmp,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
                    )
            except subprocess.TimeoutExpired as exc:
                raise RuntimeError('外部音频生成超时') from exc
            except (OSError, subprocess.CalledProcessError) as exc:
                raise RuntimeError('外部音频程序运行失败，请在本机单独验证命令') from exc
            if not output.is_file() or output.resolve() != output or output.stat().st_nlink != 1:
                raise RuntimeError('外部程序没有生成独立的 WAV 文件')
            _check_audio(output)
            output.replace(dest)

    def synthesize_local_kokoro(self, lang: str, text: str, kind: str = 'sentence',
                                settings: AppSettings | None = None) -> tuple[Path, str] | None:
        cleaned = clean_text_for_speech(lang, text, kind)
        if not cleaned or not self.is_model_installed(lang) or not self.capabilities()['kokoro']:
            return None
        key = compute_audio_key(lang, cleaned, kind, settings)
        dest = self._lang_cache_dir(lang) / f'{key}_kokoro.wav'
        with _synthesis_lock:
            hit = self.find_cached(lang, key)
            if hit:
                return hit
            tmp = dest.with_suffix(f'.{uuid.uuid4().hex}.tmp')
            try:
                site_dir = self._kokoro_site_dir()
                use_worker = site_dir is not None or (
                    kokoro.load is _ORIG_KOKORO_LOAD and kokoro.write_wav is _ORIG_KOKORO_WRITE_WAV
                )
                prompt = _local_prompt(lang, cleaned, kind)
                isolated = _isolated_martin_word(lang, cleaned, kind)
                if use_worker:
                    get_shared_worker(self.models_dir, site_dir).synthesize(
                        lang, _voice(lang, settings), prompt, tmp, isolated_word=isolated
                    )
                else:
                    engine = kokoro.load(self.models_dir, lang)
                    kokoro.write_wav(engine, tmp, lang, _voice(lang, settings), prompt,
                                     isolated_word=isolated)
                if tmp.stat().st_size <= 512:
                    raise RuntimeError('不完整的语音文件')
                tmp.replace(dest)
            except FileNotFoundError:
                raise
            except Exception as exc:
                raise RuntimeError('Kokoro 本地合成失败，请检查语音组件和模型。') from exc
            finally:
                tmp.unlink(missing_ok=True)
        return dest, 'kokoro'

    @staticmethod
    def _human(text: str, kind: str, settings: AppSettings) -> bool:
        return settings.wikimedia_enabled and kind == 'word' and bool(re.fullmatch(r"[^\W\d_]+(?:[-'’][^\W\d_]+)*", text))

    def _prepare_kokoro(self, lang: str, cleaned: str, kind: str, settings: AppSettings) -> dict[str, Any] | None:
        key = compute_audio_key(lang, cleaned, kind, settings)
        human = self._human(cleaned, kind, settings)
        hit = self.find_cached(lang, key, human)
        if human and (not hit or hit[1] != 'wikimedia') and self.capabilities()['kokoro']:
            with self._lock:
                self._queue_online(key, (lang, cleaned, kind, settings))
        result = hit or self.synthesize_local_kokoro(lang, cleaned, kind, settings)
        if not result:
            return None
        if human and not hit:
            result = self.find_cached(lang, key, True) or result
        path, source = result
        return {'ok': True, 'lang': lang, 'filename': path.name, 'source': source, 'cached': bool(hit)}

    def _prepare_external(self, lang: str, cleaned: str, kind: str) -> dict[str, Any]:
        from app.audio.import_cache import compute_import_key
        import_key = compute_import_key(lang, cleaned, kind)
        with self._external_lock:
            hit = self._find_external_cached(lang, import_key)
            if hit:
                return {'ok': True, 'lang': lang, 'filename': hit[0].name, 'source': 'external', 'cached': True}
            dest = self._lang_cache_dir(lang) / f'{import_key}_external.wav'
            self._generate_external(lang, cleaned, dest)
            return {'ok': True, 'lang': lang, 'filename': dest.name, 'source': 'external', 'cached': False}

    def prepare_audio(
        self,
        lang: str,
        text: str,
        kind: str = 'sentence',
        settings: AppSettings | None = None,
        *,
        allow_system_fallback: bool = False,
    ) -> dict[str, Any]:
        settings = settings or AppSettings()
        cleaned = clean_text_for_speech(lang, text, kind)
        if not cleaned:
            raise ValueError('待朗读文本为空或语种不受支持')
        engine = settings.audio_engine_for(lang)
        if engine == 'off':
            raise FileNotFoundError('当前语种语音朗读已关闭。')
        if engine == 'system':
            if allow_system_fallback:
                return {'ok': True, 'lang': lang, 'source': 'system', 'speech_text': cleaned, 'cached': False, 'filename': None}
            raise FileNotFoundError('当前语种已设置为 Windows 本地语音。')

        if lang not in kokoro.ASSETS and engine == 'kokoro':
            raise ValueError('待朗读文本为空或语种不受支持')

        recording = self._find_recording(lang, cleaned, kind)
        if recording:
            path, source = recording
            return {'ok': True, 'lang': lang, 'filename': path.name, 'source': source, 'cached': True}

        if engine == 'external':
            return self._prepare_external(lang, cleaned, kind)

        if engine == 'kokoro':
            if lang not in kokoro.ASSETS:
                raise ValueError('待朗读文本为空或语种不受支持')
            res = self._prepare_kokoro(lang, cleaned, kind, settings)
            if res:
                return res
            if not self.capabilities()['kokoro']:
                raise FileNotFoundError('当前版本未提供 Kokoro 离线朗读。')
            raise FileNotFoundError('请先在设置页下载相应的 Kokoro 模型及声线。')

        # engine == 'auto': recording -> Kokoro/cache -> external -> optional system fallback
        if lang in kokoro.ASSETS:
            res = self._prepare_kokoro(lang, cleaned, kind, settings)
            if res:
                return res
        commands, _, _ = _external_configuration(self.config_path, self._external_roots())
        if lang in commands:
            return self._prepare_external(lang, cleaned, kind)
        if allow_system_fallback:
            return {'ok': True, 'lang': lang, 'source': 'system', 'speech_text': cleaned, 'cached': False, 'filename': None}
        if lang not in kokoro.ASSETS:
            raise ValueError('待朗读文本为空或语种不受支持')
        if not self.capabilities()['kokoro']:
            raise FileNotFoundError('当前版本未提供 Kokoro 离线朗读。')
        raise FileNotFoundError('请先在设置页下载相应的 Kokoro 模型及声线。')

    def resolve_cache_file(self, lang: str, filename: str) -> tuple[Path, str]:
        if Path(filename).name != filename or not re.fullmatch(r'[a-zA-Z0-9_.-]+', filename):
            raise ValueError('非法的音频文件名')
        roots = (self.recordings_dir, self.cache_dir, *self.legacy_cache_dirs)
        for root in roots:
            if not root.is_dir():
                continue
            directory = self._safe_lang_subdir(root, lang, create=False)
            path = (directory / filename).resolve()
            if (path.is_relative_to(directory) and not path.is_symlink()
                    and path.is_file() and path.suffix in MEDIA_TYPES):
                return path, MEDIA_TYPES[path.suffix]
        raise FileNotFoundError('音频文件不存在')

    def cancel_pending(self) -> None:
        with self._lock:
            self._study.clear()
            self._online.clear()
            self._imports.clear()
        self.cancel_book_prewarm()

    def shutdown(self) -> None:
        self.cancel_pending()
        worker = self._prewarm_thread
        if worker is not None and worker.is_alive():
            worker.join(timeout=5.0)

    def has_background_work(self) -> bool:
        with self._lock:
            prewarm_alive = self._prewarm_thread is not None and self._prewarm_thread.is_alive()
            return bool(self._workers) or prewarm_alive

    def _start(self, online: bool) -> None:
        if online not in self._workers:
            worker = threading.Thread(target=self._drain, args=(online,), daemon=True,
                                      name='Engel Wikimedia' if online else 'Engel Kokoro')
            worker.start()
            self._workers[online] = worker

    def _drain(self, online: bool) -> None:
        while True:
            with self._lock:
                self._running.pop(online, None)
                queue = self._online if online else (self._study or self._imports)
                if not queue:
                    del self._workers[online]
                    return
                key = next(iter(queue))
                lang, text, kind, settings = queue.pop(key)
                self._running[online] = key
            try:
                if online:
                    if not self._breaker.is_open('wikimedia'):
                        self._fetch_wikimedia_word(lang, text, key, settings)
                else:
                    self.synthesize_local_kokoro(lang, text, kind, settings)
            except Exception:
                logger.warning('Audio prefetch failed for %s:%s', lang, key)

    def _queue_online(self, key: str, job: Job) -> None:
        if key != self._running.get(True) and len(self._online) < 32:
            self._online[key] = job
            self._start(True)

    def prewarm_words(self, lang: str, words: list[str], settings: AppSettings | None = None) -> int:
        """Import is local-only, regardless of the Wikimedia preference."""
        if not words or not self.is_model_installed(lang) or not self.capabilities()['kokoro']:
            return 0
        settings = settings or AppSettings()
        queued = 0
        for word in dict.fromkeys(words):
            text = clean_text_for_speech(lang, word, 'word')
            if not text:
                continue
            key = compute_audio_key(lang, text, 'word', settings)
            try:
                if self.find_cached(lang, key):
                    continue
            except OSError:
                break
            with self._lock:
                if len(self._imports) >= 8192:
                    break
                if key in self._study or key in self._imports or self._running.get(False) == key:
                    continue
                self._imports[key] = (lang, text, 'word', settings)
                self._start(False)
                queued += 1
        return queued

    def estimate_book_audio(self, lang: str, words: list[str], settings: AppSettings | None = None) -> dict[str, Any]:
        settings = settings or AppSettings()
        deduped = []
        seen = set()
        for word in words:
            cleaned = clean_text_for_speech(lang, word, 'word')
            if not cleaned or cleaned in seen:
                continue
            seen.add(cleaned)
            deduped.append(cleaned)
        cached = 0
        pending = 0
        for cleaned in deduped:
            if lang not in kokoro.ASSETS:
                pending += 1
                continue
            key = compute_audio_key(lang, cleaned, 'word', settings)
            if self.find_cached(lang, key) or self._find_recording(lang, cleaned, 'word'):
                cached += 1
            else:
                pending += 1
        return {
            'total': len(deduped),
            'cached': cached,
            'pending': pending,
            'estimated_mb': round(pending * _ESTIMATED_WORD_BYTES / 1048576, 1),
        }

    def get_book_prewarm_status(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._prewarm_state)

    def start_book_prewarm(
        self,
        book_id: str,
        book_title: str,
        lang: str,
        words: list[str],
        settings: AppSettings | None = None,
    ) -> dict[str, Any]:
        if not self.capabilities()['kokoro']:
            raise RuntimeError('当前未安装 Kokoro 引擎，无法提前生成本册语音。')
        if not self.is_model_installed(lang):
            raise RuntimeError('请先下载对应语种的 Kokoro 离线模型。')
        settings = settings or AppSettings()
        self.cancel_book_prewarm()
        old = self._prewarm_thread
        if old is not None and old.is_alive():
            old.join(timeout=5.0)
        deduped: list[str] = []
        seen = set()
        for word in words:
            cleaned = clean_text_for_speech(lang, word, 'word')
            if cleaned and cleaned not in seen:
                seen.add(cleaned)
                deduped.append(cleaned)
        pending_words = []
        skipped = 0
        for cleaned in deduped:
            key = compute_audio_key(lang, cleaned, 'word', settings)
            if self.find_cached(lang, key) or self._find_recording(lang, cleaned, 'word'):
                skipped += 1
            else:
                pending_words.append(cleaned)
        with self._lock:
            self._prewarm_cancel = threading.Event()
            self._prewarm_resume = threading.Event()
            self._prewarm_resume.set()
            cancel_ev = self._prewarm_cancel
            resume_ev = self._prewarm_resume
            self._prewarm_state = {
                'state': 'completed' if not pending_words else 'running',
                'book_id': book_id,
                'book_title': book_title,
                'lang': lang,
                'total': len(deduped),
                'done': 0,
                'skipped': skipped,
                'failed': 0,
                'remaining': len(pending_words),
                'estimated_mb': round(len(pending_words) * _ESTIMATED_WORD_BYTES / 1048576, 1),
                'error': '',
            }
            if not pending_words:
                return dict(self._prewarm_state)
            worker = threading.Thread(
                target=self._run_book_prewarm,
                args=(lang, pending_words, settings, cancel_ev, resume_ev),
                daemon=True,
                name='Engel Book Prewarm',
            )
            self._prewarm_thread = worker
            worker.start()
            return dict(self._prewarm_state)

    def _run_book_prewarm(
        self,
        lang: str,
        pending_words: list[str],
        settings: AppSettings,
        cancel_ev: threading.Event,
        resume_ev: threading.Event,
    ) -> None:
        try:
            for cleaned in pending_words:
                while not cancel_ev.is_set():
                    if not resume_ev.is_set():
                        resume_ev.wait(timeout=0.1)
                        continue
                    with self._lock:
                        study_busy = bool(self._study)
                    if study_busy:
                        time.sleep(0.05)
                        continue
                    break
                if cancel_ev.is_set():
                    with self._lock:
                        if self._prewarm_cancel is cancel_ev:
                            self._prewarm_state['state'] = 'cancelled'
                    return
                try:
                    self.synthesize_local_kokoro(lang, cleaned, 'word', settings)
                    with self._lock:
                        if self._prewarm_cancel is cancel_ev:
                            self._prewarm_state['done'] += 1
                            self._prewarm_state['remaining'] = max(0, self._prewarm_state['remaining'] - 1)
                except Exception as exc:
                    logger.warning('Book prewarm failed for %s: %s', lang, type(exc).__name__)
                    with self._lock:
                        if self._prewarm_cancel is cancel_ev:
                            self._prewarm_state['failed'] += 1
                            self._prewarm_state['remaining'] = max(0, self._prewarm_state['remaining'] - 1)
                            self._prewarm_state['error'] = str(exc)
            with self._lock:
                if self._prewarm_cancel is cancel_ev:
                    self._prewarm_state['state'] = 'completed'
        finally:
            with self._lock:
                if self._prewarm_cancel is cancel_ev:
                    self._prewarm_thread = None

    def pause_book_prewarm(self) -> dict[str, Any]:
        with self._lock:
            if self._prewarm_state['state'] == 'running':
                self._prewarm_resume.clear()
                self._prewarm_state['state'] = 'paused'
            return dict(self._prewarm_state)

    def resume_book_prewarm(self) -> dict[str, Any]:
        with self._lock:
            if self._prewarm_state['state'] == 'paused':
                self._prewarm_resume.set()
                self._prewarm_state['state'] = 'running'
            return dict(self._prewarm_state)

    def cancel_book_prewarm(self) -> dict[str, Any]:
        with self._lock:
            self._prewarm_cancel.set()
            self._prewarm_resume.set()
            if self._prewarm_state['state'] in ('running', 'paused'):
                self._prewarm_state['state'] = 'cancelled'
            return dict(self._prewarm_state)

    def prefetch_queue_items(self, items: list[tuple[str, str, str]], settings: AppSettings) -> None:
        with self._lock:
            self._study.clear()
            self._online.clear()
            if not items or not self.capabilities()['kokoro']:
                return
            for lang, text, kind in items[:20]:
                if settings.audio_engine_for(lang) not in ('auto', 'kokoro'):
                    continue
                cleaned = clean_text_for_speech(lang, text, kind)
                if not cleaned or not self.is_model_installed(lang):
                    continue
                key = compute_audio_key(lang, cleaned, kind, settings)
                human = self._human(cleaned, kind, settings)
                hit = self.find_cached(lang, key, human)
                job = (lang, cleaned, kind, settings)
                if human and (not hit or hit[1] != 'wikimedia'):
                    self._queue_online(key, job)
                if not hit and key != self._running.get(False):
                    self._imports.pop(key, None)
                    self._study[key] = job
            if self._study:
                self._start(False)

    def _fetch_wikimedia_word(self, lang: str, word_text: str, key: str, settings: AppSettings) -> Path | None:
        if not self._human(word_text, 'word', settings):
            return None
        prefix = registry.get(lang).audio_profile()['wikimedia_lang']
        if lang == 'en' and settings.english_voice.startswith('b'):
            prefix = 'En-uk'
        title = f'File:{prefix}-{word_text}.ogg'
        try:
            with httpx.Client(timeout=httpx.Timeout(4, connect=2), proxy=settings.proxy_url.strip() or None,
                              headers={'User-Agent': 'Engel/0.1 (local study tool)'}) as client:
                response = client.get('https://commons.wikimedia.org/w/api.php', params={
                    'action': 'query', 'titles': title, 'prop': 'imageinfo', 'iiprop': 'url', 'format': 'json'})
                response.raise_for_status()
                pages = response.json()['query']['pages']
                url = next((info['url'] for page in pages.values() for info in page.get('imageinfo', [])), None)
                if not url:
                    self._breaker.record_success('wikimedia')
                    return None
                if not url.startswith('https://upload.wikimedia.org/'):
                    raise ValueError('Unexpected recording URL')
                response = client.get(url)
                response.raise_for_status()
                if len(response.content) <= 512 or not response.content.startswith(b'OggS'):
                    raise ValueError('Invalid Ogg recording')
            dest = self._lang_cache_dir(lang) / f'{key}_human.ogg'
            tmp = dest.with_suffix(f'.{uuid.uuid4().hex}.tmp')
            try:
                tmp.write_bytes(response.content)
                tmp.replace(dest)
            finally:
                tmp.unlink(missing_ok=True)
            self._breaker.record_success('wikimedia')
            return dest
        except (httpx.HTTPError, OSError, ValueError, KeyError, TypeError):
            self._breaker.record_failure('wikimedia')
            return None

    def reset_circuit_breaker(self) -> dict[str, Any]:
        self._breaker.reset()
        return self._breaker.status()

    def clear_cache(self, *, keep_human: bool = True) -> dict[str, Any]:
        """Clear synthesized cache files in cache_dir only. Never touch recordings_dir or legacy dirs."""
        self.cancel_pending()
        removed = 0
        freed = 0
        with _synthesis_lock:
            for p in list(self.cache_dir.rglob('*')):
                if not p.is_file():
                    continue
                if keep_human and p.name.endswith('_human.ogg'):
                    continue
                is_media = p.suffix in MEDIA_TYPES
                if not (is_media or p.suffix == '.tmp'):
                    continue
                try:
                    size = p.stat().st_size
                    p.unlink()
                    freed += size
                    if is_media:
                        removed += 1
                except FileNotFoundError:
                    pass
        return {
            'ok': True,
            'removed_files': removed,
            'freed_bytes': freed,
            'freed_mb': round(freed / 1048576, 1),
            'status': self.get_status(),
        }

    @staticmethod
    def _dir_media_stats(folder: Path) -> tuple[int, int]:
        if not folder.is_dir():
            return 0, 0
        count = 0
        total = 0
        for p in folder.rglob('*'):
            if p.is_file() and p.suffix in MEDIA_TYPES:
                count += 1
                try:
                    total += p.stat().st_size
                except OSError:
                    pass
        return count, total

    def get_status(self) -> dict[str, Any]:
        kokoro_source = self._kokoro_source()
        models = {}
        for lang in kokoro.ASSETS:
            installed = self.is_model_installed(lang)
            size = sum(p.stat().st_size for p in kokoro.model_paths(self.models_dir, lang)) if installed else 0
            models[lang] = {'voice_id': _voice(lang, None), 'installed': installed,
                            'size_mb': round(size / 1048576, 1),
                            'voices': list(get_args(EnglishVoice)) if lang == 'en' else ['martin']}
        cached, cache_bytes = self._dir_media_stats(self.cache_dir)
        recordings_files, recordings_bytes = self._dir_media_stats(self.recordings_dir)
        legacy_files = sum(self._dir_media_stats(d)[0] for d in self.legacy_cache_dirs if d != self.cache_dir)
        commands, invalid, config_error = _external_configuration(self.config_path, self._external_roots())
        return {
            'capabilities': {'kokoro': kokoro_source is not None},
            'kokoro_source': kokoro_source,
            'models': models,
            'external': {'configured': sorted(commands), 'invalid': invalid, 'config_error': config_error},
            'cached_files': cached,
            'cache_bytes': cache_bytes,
            'cache_mb': round(cache_bytes / 1048576, 1),
            'recordings_files': recordings_files,
            'recordings_bytes': recordings_bytes,
            'recordings_mb': round(recordings_bytes / 1048576, 1),
            'legacy_cache_files': legacy_files,
            'circuit_breaker': self._breaker.status(),
            'prewarm': self.get_book_prewarm_status(),
        }
