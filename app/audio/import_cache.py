"""Import a local JSON manifest without invoking a speech program or opening a database."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import shutil
import struct
import wave

from app import paths
from app.audio.manager import MEDIA_TYPES, clean_text_for_speech

LANG = re.compile(r'[a-z]{2,3}(?:-[A-Za-z0-9]{2,8})*')
MAX_SIZE = 32 << 20


def _validate_lang(lang: str) -> None:
    if not LANG.fullmatch(lang) or len(lang) > 24 or lang in {'aux', 'con', 'nul', 'prn'}:
        raise ValueError('无效的语种代码')


def compute_import_key(lang: str, text: str, kind: str = 'sentence') -> str:
    """Match the public 1.1.1 manifest import naming scheme."""
    _validate_lang(lang)
    if kind not in ('word', 'sentence') or len(text) > 4096 or '\0' in text:
        raise ValueError('请提供有效的单词或句子（最多 4096 个字符）')
    cleaned = clean_text_for_speech(lang, text, kind)
    if not cleaned:
        raise ValueError('待朗读文本为空')
    return hashlib.sha256(f'{lang}|{kind}|{cleaned}'.encode('utf-8')).hexdigest()[:24]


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


def _target_directory(base: Path, lang: str) -> Path:
    _validate_lang(lang)
    directory = base.absolute() / lang
    if directory.resolve() != directory:
        raise ValueError('缓存目录不能使用链接或重定向')
    return directory


def import_cache(manifest: Path, cache_dir: Path | None = None) -> tuple[int, int]:
    root = manifest.resolve().parent
    entries = json.loads(manifest.read_text(encoding='utf-8-sig'))
    if not isinstance(entries, list):
        raise ValueError('清单必须是 JSON 数组')
    target_base = (cache_dir or paths.RECORDINGS_DIR).absolute()
    imported = skipped = 0
    for n, row in enumerate(entries, start=1):
        try:
            fields = {'lang', 'text', 'kind', 'file'}
            if not isinstance(row, dict) or set(row) != fields or not all(isinstance(v, str) for v in row.values()):
                raise ValueError('每项需包含 lang、text、kind、file 四个字符串')
            lang = row['lang']
            key = compute_import_key(lang, row['text'], row['kind'])
            rel = Path(row['file'])
            if (rel.anchor or '..' in rel.parts or ':' in row['file'] or '\\' in row['file']
                    or rel.suffix.lower() not in MEDIA_TYPES):
                raise ValueError('需要清单目录内的相对路径，使用 / 分隔')
            source = root / rel
            if source.resolve() != source or not source.is_file():
                raise ValueError('找不到音频或路径包含链接')
            _check_audio(source)
            folder = _target_directory(target_base, lang)
            folder.mkdir(parents=True, exist_ok=True)
            if any((folder / (key + suffix)).exists() for suffix in MEDIA_TYPES):
                skipped += 1
                continue
            dest = folder / (key + rel.suffix.lower())
            with dest.open('xb') as out:
                try:
                    with source.open('rb') as stream:
                        shutil.copyfileobj(stream, out)
                    out.flush()
                except OSError:
                    out.close()
                    dest.unlink(missing_ok=True)
                    raise
            imported += 1
        except (ValueError, OSError, RuntimeError) as exc:
            raise ValueError(f'清单第 {n} 项：{exc}') from exc
    return imported, skipped


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('manifest', type=Path)
    parser.add_argument('--cache-dir', type=Path, help='Target recordings directory (defaults to data/recordings)')
    args = parser.parse_args()
    try:
        imported, skipped = import_cache(args.manifest, args.cache_dir)
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
    print(f'已导入 {imported} 项，跳过 {skipped} 项已有缓存')


if __name__ == '__main__':
    main()
