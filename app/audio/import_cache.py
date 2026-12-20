"""Import a local JSON manifest without invoking a speech program or opening a database."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import shutil

from app.audio.manager import AudioManager, MEDIA_TYPES, _check_audio, compute_audio_key


def import_cache(manifest: Path, cache_dir: Path | None = None) -> tuple[int, int]:
    root = manifest.resolve().parent
    entries = json.loads(manifest.read_text(encoding='utf-8-sig'))
    if not isinstance(entries, list):
        raise ValueError('清单必须是 JSON 数组')
    manager = AudioManager(cache_dir)
    imported = skipped = 0
    for n, row in enumerate(entries, start=1):
        try:
            fields = {'lang', 'text', 'kind', 'file'}
            if not isinstance(row, dict) or set(row) != fields or not all(isinstance(v, str) for v in row.values()):
                raise ValueError('每项需包含 lang、text、kind、file 四个字符串')
            lang = row['lang']
            key = compute_audio_key(lang, row['text'], row['kind'])
            rel = Path(row['file'])
            if (rel.anchor or '..' in rel.parts or ':' in row['file'] or '\\' in row['file']
                    or rel.suffix.lower() not in MEDIA_TYPES):
                raise ValueError('需要清单目录内的相对路径，使用 / 分隔')
            source = root / rel
            if source.resolve() != source or not source.is_file():
                raise ValueError('找不到音频或路径包含链接')
            _check_audio(source)
            folder = manager._directory(lang)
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
    parser.add_argument('--cache-dir', type=Path, help='Target profile audio_cache directory')
    args = parser.parse_args()
    try:
        imported, skipped = import_cache(args.manifest, args.cache_dir)
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
    print(f'已导入 {imported} 项，跳过 {skipped} 项已有缓存')


if __name__ == '__main__':
    main()
