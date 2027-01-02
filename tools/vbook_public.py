"""Offline authoring for Engel. Run python tools/vbook_public.py --help from the checkout."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from app.core import exchange
from app.core.importer import _finalize_entry_dict
from app.plugins.registry import registry


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError('JSON 对象中有重复字段')
    return result


def _read(path: Path):
    try:
        return json.loads(path.read_text(encoding='utf-8-sig'), object_pairs_hook=_unique)
    except ValueError as exc:
        raise ValueError(f'{path}: {exc}') from exc


def _rows(source: Path):
    batches_dir = source / 'batches'
    if not batches_dir.is_dir():
        return
    for path in sorted(batches_dir.glob('*.json')):
        rows = _read(path)
        if not isinstance(rows, list):
            raise ValueError(f'{path}: 分片顶层必须为数组')
        for index, row in enumerate(rows):
            location = f'{path}[{index}]'
            if not isinstance(row, dict):
                raise ValueError(f'{location}: 义项应为对象')
            yield location, row


def _check_entry(item: dict, meta: dict) -> None:
    recognition = meta.get('study_mode') == 'recognition'
    if not recognition:
        for n, context in enumerate(item.get('contexts', []), 1):
            answers = context.get('blank_answers') or [context.get('target_form', '')]
            sentence = context['sentence']
            if ('____' in sentence or sentence.count('___') != len(answers)
                    or not all(answer.strip() for answer in answers)):
                raise ValueError(f'第 {n} 句的 ___ 空位与答案不匹配')
            if context.get('target_form') and context['target_form'] != ' ... '.join(answers):
                raise ValueError(f'第 {n} 句的 target_form 与答案不符')
    _, error = _finalize_entry_dict(item, meta['lang'], recognition=recognition,
                                    allow_empty_gloss=not recognition)
    if error:
        raise ValueError(error)


def _load_roots(source: Path, config: dict) -> dict | None:
    has_inline = 'roots' in config
    has_file = 'roots_file' in config
    if has_inline and has_file:
        raise ValueError('book.json 不能同时指定 roots 和 roots_file')
    if has_inline:
        return config.pop('roots')
    if has_file:
        name = config.pop('roots_file')
        if not isinstance(name, str) or Path(name).name != name or '/' in name or '\\' in name or '..' in name:
            raise ValueError('roots_file 必须是源目录内的纯文件名')
        path = source / name
        if path.is_symlink() or not path.is_file() or not path.resolve().is_relative_to(source.resolve()):
            raise ValueError(f'找不到词根文件或路径异常：{name}')
        return _read(path)
    return None


def _compile(source: Path) -> tuple[bytes, dict, list[dict], dict | None]:
    config = _read(source / 'book.json')
    if not isinstance(config, dict):
        raise ValueError('book.json 顶层必须为对象')
    clusters = config.pop('clusters', None)
    roots = _load_roots(source, config)
    meta = exchange._metadata(config)
    if config != meta:
        raise ValueError(f'book.json 有不支持的字段：{sorted(config.keys() - meta.keys())}')
    if not registry.has(meta['lang']):
        raise ValueError('未安装对应语种插件')

    seen = set()
    entries = []
    for location, row in _rows(source):
        if len(entries) >= exchange.MAX_ENTRIES:
            raise ValueError('词条数量超限')
        # Editorial notes belong only in the editable source, never in the package.
        row.pop('_authoring', None)
        row.setdefault('gloss_zh', '')
        try:
            item = exchange._sense(row, meta['lang'], seen)
            if item != row:
                raise ValueError('存在不支持、被过滤或会被省略的字段，请检查词条及例句')
            _check_entry(item, meta)
        except (ValueError, TypeError, KeyError, AttributeError) as exc:
            raise ValueError(f'{location}: {exc}') from exc
        entries.append(item)
    if not entries and roots is None:
        raise ValueError('batches/*.json 中没有义项，且未提供词根包')
    data = exchange.encode_book(meta, entries, clusters, roots=roots)
    if exchange.decode_book_package(data) != (meta, entries, clusters or [], roots):
        raise ValueError('词包回读与源稿不符，请检查关系组或词根字段')
    return data, meta, entries, roots


def _decode(path: Path):
    with path.open('rb') as handle:
        return exchange.decode_book_package(handle.read(exchange.MAX_BOOK_BYTES + 1))


def _write_json(path: Path, value) -> None:
    with path.open('x', encoding='utf-8', newline='\n') as handle:
        json.dump(value, handle, ensure_ascii=False, indent=2, allow_nan=False)
        handle.write('\n')


def unpack(path: Path, out: Path, size: int) -> None:
    if size < 1:
        raise ValueError('分片大小必须为正整数')
    meta, entries, clusters, roots = _decode(path)
    meta = dict(meta)
    if clusters:
        meta['clusters'] = clusters
    out.mkdir(parents=True, exist_ok=False)
    batches = out / 'batches'
    batches.mkdir()
    if roots is not None:
        _write_json(out / 'roots.json', roots)
        meta['roots_file'] = 'roots.json'
    _write_json(out / 'book.json', meta)
    for i in range(0, len(entries), size):
        _write_json(batches / f'{i // size + 1:06}.json', entries[i:i + size])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='批量制作和检查 Engel 词包（不会覆盖已有输出）')
    commands = parser.add_subparsers(dest='command', required=True)
    lint = commands.add_parser('lint', help='校验源目录或已编译的词包')
    lint.add_argument('path', type=Path)
    build = commands.add_parser('build', help='校验并编译源目录')
    build.add_argument('source', type=Path)
    build.add_argument('--out', required=True, type=Path, help='新 .vbook 文件')
    split = commands.add_parser('unpack', help='按原序拆分为可编辑源稿')
    split.add_argument('path', type=Path)
    split.add_argument('--out', required=True, type=Path, help='新目录')
    split.add_argument('--batch-size', type=int, default=50)
    locate = commands.add_parser('locate', help='按词目或 sense_uid 查找源稿位置')
    locate.add_argument('source', type=Path)
    locate.add_argument('query')
    args = parser.parse_args(argv)
    try:
        if args.command == 'locate':
            found = False
            for location, row in _rows(args.source):
                if (row.get('sense_uid') == args.query
                        or str(row.get('headword', '')).casefold() == args.query.casefold()):
                    print(location, row.get('sense_uid'), row.get('headword'))
                    found = True
            if not found:
                raise ValueError('没有找到匹配的义项')
        elif args.command == 'unpack':
            unpack(args.path, args.out, args.batch_size)
            print(args.out)
        else:
            if args.command == 'build':
                if args.out.suffix.lower() != '.vbook':
                    raise ValueError('输出文件名必须以 .vbook 结尾')
                data, meta, entries, roots = _compile(args.source)
                args.out.parent.mkdir(parents=True, exist_ok=True)
                with args.out.open('xb') as handle:
                    handle.write(data)
            elif args.path.is_dir():
                _, meta, entries, roots = _compile(args.path)
            else:
                meta, entries, _, roots = _decode(args.path)
                for item in entries:
                    _check_entry(item, meta)
            root_note = f"，含词根 {len(roots['roots'])} 节点" if roots is not None else ''
            print(f"{meta['title']} ({meta['lang']}): {len(entries)} 个义项{root_note}")
    except (ValueError, OSError, TypeError, KeyError, AttributeError, RecursionError) as exc:
        print(f'错误：{exc}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
