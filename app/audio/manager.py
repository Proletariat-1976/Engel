"""Profile-local audio files. Only a local configuration can opt into execution."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import struct
import subprocess
from tempfile import TemporaryDirectory, TemporaryFile
import threading
from typing import Any
import wave

from app import paths

MEDIA_TYPES = {'.wav': 'audio/wav', '.mp3': 'audio/mpeg', '.ogg': 'audio/ogg'}
LANG = re.compile(r'[a-z]{2,3}(?:-[A-Za-z0-9]{2,8})*')
FILENAME = re.compile(r'[0-9a-f]{24}\.(?:wav|mp3|ogg)')
MAX_SIZE = 32 << 20


def _validate_lang(lang: str) -> None:
    if not LANG.fullmatch(lang) or len(lang) > 24 or lang in {'aux', 'con', 'nul', 'prn'}:
        raise ValueError('无效的语种代码')


def clean_text_for_speech(lang: str, text: str, kind: str = 'sentence') -> str:
    """Remove cloze blanks, valency hints and Chinese glosses before playback."""
    _validate_lang(lang)
    if kind not in ('word', 'sentence') or len(text) > 4096 or '\0' in text:
        raise ValueError('请提供有效的单词或句子（最多 4096 个字符）')
    if kind == 'word':
        text = re.sub(r'\s*\+\s*(Akk|Dat|Gen|Nom)\b.*$', '', text, flags=re.IGNORECASE)
        text = text.replace('...', ' ').replace('…', ' ')
    text = re.sub(r'_{2,}', ' ', text)
    text = re.sub(r'\s*（[^）]*[\u4e00-\u9fff][^）]*）', '', text)
    text = re.sub(r'\s*\([^)]*[\u4e00-\u9fff][^)]*\)', '', text)
    return ' '.join(text.split())


def compute_audio_key(lang: str, text: str, kind: str = 'sentence') -> str:
    cleaned = clean_text_for_speech(lang, text, kind)
    if not cleaned:
        raise ValueError('待朗读文本为空')
    return hashlib.sha256(f'{lang}|{kind}|{cleaned}'.encode('utf-8')).hexdigest()[:24]


def _configuration(path: Path):
    """Read only local, per-language argv arrays. Never expose paths through status."""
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
    valid, invalid = {}, []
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
            exe = Path(argv[0])
            if (not exe.is_absolute() or str(exe).startswith(('\\\\', '//'))
                    or (os.name == 'nt' and exe.suffix.lower() != '.exe')
                    or not exe.is_file() or not os.access(exe, os.X_OK)):
                raise ValueError
            if argv[1:].count('{output}') != 1 or any(
                ('{' in arg or '}' in arg) and arg not in ('{output}', '{lang}') for arg in argv
            ):
                raise ValueError
            valid[lang] = (argv, timeout)
        except (OSError, ValueError):
            invalid.append(lang)
    return valid, sorted(invalid), False


def _check_audio(path: Path) -> None:
    if not 0 < path.stat().st_size <= MAX_SIZE:
        raise ValueError('音频为空或超过 32 MiB')
    with path.open('rb') as stream:
        header = stream.read(4)
        suffix = path.suffix.lower()
        if suffix == '.wav':
            stream.seek(0)
            try:
                with wave.open(stream, 'rb') as wav:
                    frames = wav.getnframes()
                    width = wav.getnchannels() * wav.getsampwidth()
                    if not frames or frames * width > MAX_SIZE or len(wav.readframes(frames)) != frames * width:
                        raise ValueError('WAV 音频缺失或截断')
            except (wave.Error, EOFError, struct.error, RuntimeError, OverflowError) as exc:
                raise ValueError('请使用 PCM WAV 文件') from exc
        elif suffix == '.ogg' and header == b'OggS':
            return
        elif suffix == '.mp3' and (header.startswith(b'ID3') or int.from_bytes(header[:2], 'big') & 0xffe0 == 0xffe0):
            return
        else:
            raise ValueError('不支持该音频格式')


class AudioManager:
    def __init__(self, cache_dir: Path | None = None, config_path: Path | None = None):
        self.cache_dir = (cache_dir or paths.USER_DATA_DIR / 'audio_cache').absolute()
        self.config_path = config_path or paths.AUDIO_CONFIG_PATH
        self._lock = threading.Lock()

    def _directory(self, lang: str) -> Path:
        _validate_lang(lang)
        directory = self.cache_dir / lang
        if directory.resolve() != directory:
            raise ValueError('缓存目录不能使用链接或重定向')
        return directory

    def resolve_cache_file(self, lang: str, filename: str) -> tuple[Path, str]:
        if not FILENAME.fullmatch(filename):
            raise ValueError('非法的音频文件名')
        path = self._directory(lang) / filename
        if path.is_symlink() or not path.is_file() or path.stat().st_nlink != 1:
            raise FileNotFoundError('音频文件不存在或不可用')
        _check_audio(path)
        return path, MEDIA_TYPES[path.suffix]

    def _generate(self, lang: str, cleaned: str, dest: Path) -> None:
        commands, invalid, error = _configuration(self.config_path)
        if error or lang in invalid:
            raise ValueError('请检查本机 data/audio.json 的格式和程序路径')
        if lang not in commands:
            raise FileNotFoundError('没有对应缓存，且未配置此语种的外部音频生成器。可继续无声学习。')
        command, timeout = commands[lang]
        dest.parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=dest.parent) as tmp:
            output = Path(tmp) / 'speech.wav'
            replacements = {'{output}': str(output), '{lang}': lang}
            argv = [replacements.get(arg, arg) for arg in command]
            try:
                # A full stdin pipe can block before the Windows subprocess timeout starts.
                with TemporaryFile(dir=tmp) as stdin:
                    stdin.write((cleaned + '\n').encode('utf-8'))
                    stdin.seek(0)
                    subprocess.run(argv, stdin=stdin, shell=False, timeout=timeout, check=True,
                                   cwd=tmp, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                   creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            except subprocess.TimeoutExpired as exc:
                raise ValueError('外部音频生成超时') from exc
            except (OSError, subprocess.CalledProcessError) as exc:
                raise ValueError('外部音频程序运行失败，请在本机单独验证命令') from exc
            if not output.is_file() or output.resolve() != output or output.stat().st_nlink != 1:
                raise ValueError('外部程序没有生成独立的 WAV 文件')
            _check_audio(output)
            output.replace(dest)

    def prepare_audio(self, lang: str, text: str, kind: str = 'sentence') -> dict[str, Any]:
        key = compute_audio_key(lang, text, kind)
        try:
            with self._lock:
                for suffix in MEDIA_TYPES:
                    try:
                        path, _ = self.resolve_cache_file(lang, key + suffix)
                    except FileNotFoundError:
                        continue
                    return dict(ok=True, lang=lang, filename=path.name, source='cache', cached=True)
                dest = self._directory(lang) / (key + '.wav')
                self._generate(lang, clean_text_for_speech(lang, text, kind), dest)
                return dict(ok=True, lang=lang, filename=dest.name, source='external', cached=False)
        except FileNotFoundError:
            raise
        except (OSError, RuntimeError) as exc:
            raise ValueError('音频缓存不可用，请检查本机目录权限和可用空间') from exc

    def get_status(self) -> dict[str, Any]:
        commands, invalid, error = _configuration(self.config_path)
        count = 0
        try:
            for folder in self.cache_dir.iterdir():
                if LANG.fullmatch(folder.name) and folder.is_dir() and folder.resolve() == folder:
                    count += sum(1 for f in folder.iterdir() if FILENAME.fullmatch(f.name)
                                 and not f.is_symlink() and f.is_file())
        except (OSError, RuntimeError):
            pass  # An absent or unavailable cache must not prevent opening a profile.
        return dict(configured=sorted(commands), invalid=invalid, config_error=error,
                    cache_only=not commands, cached_files=count)
