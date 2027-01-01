"""Thin CLI wrapper over app.core.learning_audit (strictly read-only)."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from app.core.learning_audit import (
    _retention_multiplier,
    audit_database,
    format_report,
    run_audit,
)

__all__ = ['_retention_multiplier', 'audit_database', 'format_report', 'run_audit', 'main']


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='Engel 学习数据离线只读诊断工具')
    src = parser.add_mutually_exclusive_group()
    src.add_argument('--profile', help='档案名称或 ID（默认当前活动档案）')
    src.add_argument('--db', type=Path, help='显式指定 SQLite 用户数据库路径')
    src.add_argument('--vprofile', type=Path, help='显式指定 .vprofile 备份归档路径')
    parser.add_argument('--data-dir', type=Path, help='自定义数据目录（默认 data/user）')
    parser.add_argument('--lang', default='all', help='语种代码或 all（默认 all）')
    parser.add_argument('--days', type=int, default=30, help='到期负荷预测天数（默认 30）')
    parser.add_argument('--json', action='store_true', help='输出 JSON 格式')
    parser.add_argument('--out', type=Path, help='将报告写入指定文件（不改动任何档案目录）')
    args = parser.parse_args(argv)

    if args.days < 1 or args.days > 365:
        print('--days 需在 1–365 之间', file=sys.stderr)
        return 2

    report = run_audit(
        db_path=args.db,
        vprofile_path=args.vprofile,
        profile_selector=args.profile,
        data_dir=args.data_dir,
        lang=args.lang,
        days=args.days,
    )
    text = json.dumps(report, ensure_ascii=False, indent=2) if args.json else format_report(report)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(text, encoding='utf-8')
    else:
        print(text)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
