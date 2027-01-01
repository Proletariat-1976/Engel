"""Strictly read-only learning diagnostics shared by the desktop API and CLI.

In-process callers use ``audit_database(db)`` over a read-only connection
(pure SELECT queries). Offline CLI callers use ``run_audit(...)`` which copies
SQLite files (including -wal/-shm sidecars) or extracts needed JSONL tables
from a .vprofile archive into a temporary directory before opening ?mode=ro.
"""
from __future__ import annotations

import json
import shutil
import sqlite3
import statistics
import zipfile
from collections import Counter, defaultdict
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from fsrs import Scheduler

from app.core.books import IN_SCOPE
from app.paths import USER_DATA_DIR

RATING_LABELS = {1: 'Again', 2: 'Hard', 3: 'Good', 4: 'Easy'}
SETTINGS_KEYS = (
    'desired_retention',
    'daily_new_limit',
    'daily_recognition_new_limit',
    'daily_review_mode',
    'daily_review_limit',
    'auto_stage2_enabled',
    'bare_cue_enabled',
    'bare_cue_probability',
)
DEFAULT_BUCKETS = (
    ('<0.85', 0.0, 0.85),
    ('0.85-0.92', 0.85, 0.92),
    ('0.92-0.96', 0.92, 0.96),
    ('>=0.96', 0.96, 1.01),
)


def _parse_utc(raw: str | None) -> datetime | None:
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _copy_sqlite_snapshot(src: Path, dst_dir: Path, name: str) -> Path:
    dst = dst_dir / name
    shutil.copy2(src, dst)
    for suffix in ('-wal', '-shm'):
        sidecar = Path(f'{src}{suffix}')
        if sidecar.is_file():
            shutil.copy2(sidecar, Path(f'{dst}{suffix}'))
    return dst


def _open_ro(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def _table_exists(conn: sqlite3.Connection, table: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
    ).fetchone()
    return row is not None


def _retention_multiplier(target_from: float, target_to: float, decay: float | None = None) -> dict[str, float]:
    """Compute theoretical FSRS-6 interval and steady-state load ratios."""
    if decay is None:
        decay = float(Scheduler().parameters[20])
    # R(t, S) = (1 + factor * t / S)^(-decay)
    inv_from = target_from ** (-1.0 / decay) - 1.0
    inv_to = target_to ** (-1.0 / decay) - 1.0
    interval_ratio = inv_to / inv_from if inv_from > 0 else 1.0
    load_ratio = 1.0 / interval_ratio if interval_ratio > 0 else 1.0
    return {
        'from': target_from,
        'to': target_to,
        'interval_ratio': round(interval_ratio, 3),
        'load_ratio': round(load_ratio, 3),
        'load_change_pct': round((load_ratio - 1.0) * 100.0, 1),
    }


def _resolve_profile_db(data_dir: Path, selector: str | None, tmp: Path) -> tuple[Path, dict[str, str]]:
    profiles_dir = data_dir / 'profiles'
    index_src = profiles_dir / 'index.db'
    if not index_src.is_file():
        legacy = data_dir / 'user_data.db'
        if not legacy.is_file():
            raise FileNotFoundError(f'未找到档案索引或用户数据库：{data_dir}')
        return legacy, {'id': 'legacy', 'name': 'user_data.db', 'kind': 'unknown'}

    index_copy = _copy_sqlite_snapshot(index_src, tmp, 'index.db')
    with closing(_open_ro(index_copy)) as conn:
        rows = [dict(r) for r in conn.execute('SELECT id, name, kind, active FROM profiles ORDER BY rowid')]
    if not rows:
        raise ValueError('档案索引为空')

    if selector:
        matches = [r for r in rows if r['id'] == selector or r['name'] == selector]
        if not matches:
            names = ', '.join(f"{r['name']} ({r['id']})" for r in rows)
            raise ValueError(f'未找到档案 {selector!r}；可选：{names}')
        chosen = matches[0]
    else:
        chosen = next((r for r in rows if r['active']), rows[0])

    if chosen['id'] == 'experiment':
        db_path = data_dir / 'user_data.db'
    else:
        db_path = profiles_dir / chosen['id'] / 'user.db'
    if not db_path.is_file():
        raise FileNotFoundError(f"档案 {chosen['name']} 数据库缺失：{db_path}")
    return db_path, {'id': chosen['id'], 'name': chosen['name'], 'kind': chosen['kind']}


def _load_vprofile_to_sqlite(archive_path: Path, dst_path: Path) -> dict[str, str]:
    """Load only the tables needed for auditing from a .vprofile ZIP into a temp SQLite DB."""
    needed = ('settings', 'books', 'book_entries', 'cards', 'review_logs', 'study_events')
    with closing(sqlite3.connect(dst_path)) as conn:
        conn.executescript('''
            CREATE TABLE settings (key TEXT PRIMARY KEY, value_json TEXT NOT NULL);
            CREATE TABLE books (
                id TEXT PRIMARY KEY, lang TEXT NOT NULL, title TEXT NOT NULL,
                kind TEXT NOT NULL, enabled INTEGER NOT NULL DEFAULT 1,
                level TEXT NOT NULL DEFAULT '', source TEXT NOT NULL DEFAULT '',
                study_mode TEXT NOT NULL DEFAULT 'recall', uninstalled INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE book_entries (
                book_id TEXT NOT NULL, entry_source TEXT NOT NULL,
                entry_id TEXT NOT NULL, level TEXT NOT NULL,
                PRIMARY KEY (book_id, entry_source, entry_id)
            );
            CREATE TABLE cards (
                card_id TEXT PRIMARY KEY, entry_source TEXT NOT NULL, entry_id TEXT NOT NULL,
                lang TEXT NOT NULL, card_type TEXT NOT NULL, lifecycle_state TEXT NOT NULL,
                stage INTEGER NOT NULL DEFAULT 1, unlocked_tier INTEGER NOT NULL DEFAULT 0,
                fsrs_version TEXT, fsrs_state_json TEXT, due_at TEXT,
                encoded_at TEXT, encoded_after_reviews INTEGER DEFAULT 0,
                buried_until TEXT, lapses INTEGER NOT NULL DEFAULT 0,
                reps INTEGER NOT NULL DEFAULT 0, last_context_id TEXT,
                created_at TEXT, updated_at TEXT
            );
            CREATE TABLE review_logs (
                id TEXT PRIMARY KEY, card_id TEXT NOT NULL, context_id TEXT,
                reviewed_at TEXT NOT NULL, card_type TEXT NOT NULL, stage INTEGER NOT NULL,
                hint_level INTEGER NOT NULL, user_input TEXT, verdict TEXT NOT NULL,
                rating INTEGER NOT NULL, overridden INTEGER NOT NULL DEFAULT 0,
                ttfk_ms INTEGER, active_duration_ms INTEGER, was_idle INTEGER NOT NULL DEFAULT 0,
                error_tags_json TEXT, prev_fsrs_state_json TEXT
            );
            CREATE TABLE study_events (
                seq INTEGER PRIMARY KEY, card_id TEXT NOT NULL, lang TEXT NOT NULL,
                occurred TEXT NOT NULL, question_id TEXT, kind TEXT NOT NULL, payload TEXT NOT NULL
            );
        ''')
        with zipfile.ZipFile(archive_path, 'r') as zf:
            manifest = json.loads(zf.read('manifest.json').decode('utf-8'))
            files = manifest.get('files', {})
            for table in needed:
                member = f'user/{table}.jsonl'
                if member not in files:
                    continue
                cols = files[member]['columns']
                schema_cols = {r[1] for r in conn.execute(f'PRAGMA table_info({table})')}
                keep = [(i, c) for i, c in enumerate(cols) if c in schema_cols]
                if not keep:
                    continue
                col_names = ', '.join(c for _, c in keep)
                placeholders = ', '.join('?' for _ in keep)
                sql = f'INSERT OR IGNORE INTO {table} ({col_names}) VALUES ({placeholders})'
                batch = []
                with zf.open(member, 'r') as fh:
                    for raw in fh:
                        if not raw.strip():
                            continue
                        row = json.loads(raw.decode('utf-8'))
                        batch.append(tuple(row[i] for i, _ in keep))
                        if len(batch) >= 2000:
                            conn.executemany(sql, batch)
                            batch.clear()
                if batch:
                    conn.executemany(sql, batch)
        conn.commit()
    return {'id': 'vprofile', 'name': archive_path.name, 'kind': 'archive'}


def _load_settings(conn: sqlite3.Connection) -> dict[str, Any]:
    out = {
        'desired_retention': 0.95,
        'daily_new_limit': 15,
        'daily_recognition_new_limit': 30,
        'daily_review_mode': 'due',
        'daily_review_limit': 50,
        'auto_stage2_enabled': True,
        'bare_cue_enabled': True,
        'bare_cue_probability': 0.35,
    }
    if not _table_exists(conn, 'settings'):
        return out
    for row in conn.execute('SELECT key, value_json FROM settings'):
        if row['key'] in SETTINGS_KEYS:
            try:
                out[row['key']] = json.loads(row['value_json'])
            except (json.JSONDecodeError, TypeError):
                pass
    return out


def _safe_rate(num: int, den: int) -> float | None:
    return round(num / den, 4) if den > 0 else None


def _summarize_group(rows: list[dict[str, Any]]) -> dict[str, Any]:
    total = len(rows)
    indep = sum(1 for r in rows if r['independent'])
    rated = [r for r in rows if r['rating'] is not None]
    fsrs_pass = sum(1 for r in rated if r['rating'] >= 2)
    cal = [r for r in rows if r['predicted'] is not None and r['rating'] is not None]
    pred_mean = round(sum(r['predicted'] for r in cal) / len(cal), 4) if cal else None
    fsrs_cal_rate = _safe_rate(sum(1 for r in cal if r['rating'] >= 2), len(cal))
    indep_cal_rate = _safe_rate(sum(1 for r in cal if r['independent']), len(cal))
    brier_fsrs = (
        round(sum((r['predicted'] - (1.0 if r['rating'] >= 2 else 0.0)) ** 2 for r in cal) / len(cal), 4)
        if cal else None
    )
    brier_indep = (
        round(sum((r['predicted'] - (1.0 if r['independent'] else 0.0)) ** 2 for r in cal) / len(cal), 4)
        if cal else None
    )
    gap_fsrs = round(fsrs_cal_rate - pred_mean, 4) if fsrs_cal_rate is not None and pred_mean is not None else None
    gap_indep = round(indep_cal_rate - pred_mean, 4) if indep_cal_rate is not None and pred_mean is not None else None
    assisted = sum(1 for r in rows if r['aids'])
    revealed = sum(1 for r in rows if r['reveal'])
    return {
        'total': total,
        'independent_count': indep,
        'independent_rate': _safe_rate(indep, total),
        'rated_count': len(rated),
        'fsrs_pass_count': fsrs_pass,
        'fsrs_retention_rate': _safe_rate(fsrs_pass, len(rated)),
        'calibrated_count': len(cal),
        'predicted_mean': pred_mean,
        'cal_fsrs_retention': fsrs_cal_rate,
        'cal_independent_rate': indep_cal_rate,
        'gap_fsrs': gap_fsrs,
        'gap_independent': gap_indep,
        'brier_fsrs': brier_fsrs,
        'brier_independent': brier_indep,
        'assisted_count': assisted,
        'assisted_rate': _safe_rate(assisted, total),
        'revealed_count': revealed,
        'revealed_rate': _safe_rate(revealed, total),
    }


def _audit_language(
    conn: sqlite3.Connection,
    lang: str,
    *,
    now: datetime,
    days: int,
    has_events: bool,
    has_books: bool,
    desired_retention: float,
    decay: float,
) -> dict[str, Any]:
    local_tz = now.astimezone().tzinfo
    today_local = now.astimezone(local_tz).date()

    # 1. Card inventory & due forecast
    in_scope_ids: set[str] = set()
    if has_books:
        try:
            for r in conn.execute(f'SELECT c.card_id FROM cards c WHERE c.lang=? AND {IN_SCOPE}', (lang,)):
                in_scope_ids.add(r[0])
        except sqlite3.OperationalError:
            in_scope_ids = set()

    inventory: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    stage_breakdown: dict[str, int] = Counter()
    high_lapse_cards = 0
    overdue_scope = 0
    overdue_all = 0
    daily_scope = [0] * days
    daily_all = [0] * days
    by_type_due: dict[str, dict[str, int]] = defaultdict(lambda: {'overdue': 0, 'today': 0, 'next_7d': 0, 'next_nd': 0})

    for row in conn.execute(
        'SELECT card_id, card_type, lifecycle_state, stage, due_at, lapses, reps FROM cards WHERE lang=?',
        (lang,),
    ):
        ctype = row['card_type']
        lstate = row['lifecycle_state']
        inventory[ctype][lstate] += 1
        if lstate == 'active' and ctype == 'concept_recall':
            stage_breakdown[str(row['stage'])] += 1
        if (row['lapses'] or 0) >= 3 and lstate != 'suspended':
            high_lapse_cards += 1
        if lstate != 'active':
            continue
        due = _parse_utc(row['due_at'])
        if due is None:
            continue
        due_day = due.astimezone(local_tz).date()
        delta = (due_day - today_local).days
        in_scope = (row['card_id'] in in_scope_ids) if has_books else True
        if delta < 0:
            overdue_all += 1
            if in_scope:
                overdue_scope += 1
                by_type_due[ctype]['overdue'] += 1
        elif 0 <= delta < days:
            daily_all[delta] += 1
            if in_scope:
                daily_scope[delta] += 1
                if delta == 0:
                    by_type_due[ctype]['today'] += 1
                if delta < 7:
                    by_type_due[ctype]['next_7d'] += 1
                by_type_due[ctype]['next_nd'] += 1

    peak_day_idx = max(range(days), key=lambda i: daily_scope[i]) if days > 0 else 0
    peak_date = (today_local + timedelta(days=peak_day_idx)).isoformat() if days > 0 else ''
    next_nd_scope = sum(daily_scope)
    next_nd_all = sum(daily_all)

    # 2. review_logs summary & daily workload
    rating_counts: dict[str, int] = {RATING_LABELS[k]: 0 for k in (1, 2, 3, 4)}
    total_logs = 0
    overridden_logs = 0
    logs_by_id: dict[str, dict[str, Any]] = {}
    daily_reviews: dict[str, int] = Counter()
    daily_active_ms: dict[str, int] = defaultdict(int)
    daily_non_idle_ms: dict[str, int] = defaultdict(int)
    ttfk_samples: list[int] = []
    rec_logs = 0

    for row in conn.execute(
        '''SELECT r.id, r.reviewed_at, r.card_type, r.rating, r.overridden,
                  r.ttfk_ms, r.active_duration_ms, r.was_idle
           FROM review_logs r JOIN cards c ON c.card_id = r.card_id
           WHERE c.lang = ?''',
        (lang,),
    ):
        total_logs += 1
        rating = row['rating']
        if rating in RATING_LABELS:
            rating_counts[RATING_LABELS[rating]] += 1
        if row['overridden']:
            overridden_logs += 1
        if row['card_type'] == 'recognition':
            rec_logs += 1
        logs_by_id[row['id']] = {'rating': rating, 'overridden': bool(row['overridden'])}
        dt = _parse_utc(row['reviewed_at'])
        if dt is not None:
            dkey = dt.astimezone(local_tz).date().isoformat()
            daily_reviews[dkey] += 1
            dur = int(row['active_duration_ms'] or 0)
            if dur > 0:
                daily_active_ms[dkey] += dur
                if not row['was_idle']:
                    daily_non_idle_ms[dkey] += dur
        if row['ttfk_ms'] is not None and not row['was_idle'] and int(row['ttfk_ms']) >= 0:
            ttfk_samples.append(int(row['ttfk_ms']))

    active_days = len(daily_reviews)
    rev_per_day = list(daily_reviews.values())
    mins_per_day = [round(v / 60000.0, 2) for v in daily_non_idle_ms.values()]
    mins_all_per_day = [round(v / 60000.0, 2) for v in daily_active_ms.values()]

    # 3. study_events first-attempt analysis (independent vs FSRS predicted & rating>=2)
    attempts_concept: list[dict[str, Any]] = []
    attempts_form: list[dict[str, Any]] = []
    attempts_holdout: list[dict[str, Any]] = []
    stage_groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    aid_counts: Counter[str] = Counter()

    if has_events:
        for row in conn.execute(
            "SELECT payload FROM study_events WHERE lang=? AND kind='attempt' ORDER BY seq",
            (lang,),
        ):
            try:
                ev = json.loads(row['payload'])
            except (json.JSONDecodeError, TypeError):
                continue
            if ev.get('number') != 1 or ev.get('retest'):
                continue
            log_info = logs_by_id.get(ev.get('log')) if ev.get('log') else None
            rating = log_info['rating'] if log_info else ev.get('rating')
            aids = [a for a in (ev.get('aids') or []) if isinstance(a, str)]
            item = {
                'mode': ev.get('mode') or '',
                'stage': str(ev.get('stage') or 1),
                'holdout': bool(ev.get('holdout')),
                'independent': bool(ev.get('independent')),
                'predicted': float(ev['predicted']) if ev.get('predicted') is not None else None,
                'rating': int(rating) if rating is not None else None,
                'aids': aids,
                'reveal': bool(ev.get('reveal')),
            }
            for a in aids:
                aid_counts[a] += 1
            if item['mode'] == 'form_drill':
                attempts_form.append(item)
            else:
                attempts_concept.append(item)
                stage_groups[item['stage']].append(item)
                if item['holdout']:
                    attempts_holdout.append(item)

    concept_summary = _summarize_group(attempts_concept)
    form_summary = _summarize_group(attempts_form)
    holdout_summary = _summarize_group(attempts_holdout)
    stage_summary = {k: _summarize_group(v) for k, v in sorted(stage_groups.items())}

    cal_items = [r for r in attempts_concept if r['predicted'] is not None and r['rating'] is not None]
    buckets = []
    for label, lo, hi in DEFAULT_BUCKETS:
        b_rows = [r for r in cal_items if lo <= r['predicted'] < hi]
        if not b_rows:
            continue
        buckets.append({
            'bucket': label,
            'count': len(b_rows),
            'predicted_mean': round(sum(r['predicted'] for r in b_rows) / len(b_rows), 4),
            'fsrs_retention': _safe_rate(sum(1 for r in b_rows if r['rating'] >= 2), len(b_rows)),
            'independent_rate': _safe_rate(sum(1 for r in b_rows if r['independent']), len(b_rows)),
        })

    n_all_first = len(attempts_concept) + len(attempts_form)
    aid_breakdown = {
        k: {'count': v, 'rate': _safe_rate(v, n_all_first)}
        for k, v in aid_counts.most_common()
    }

    assessment = _assess_retention(
        desired_retention=desired_retention,
        concept=concept_summary,
        overdue_scope=overdue_scope,
        daily_avg_scope=round(next_nd_scope / days, 2) if days > 0 else 0.0,
        median_mins=(round(statistics.median(mins_per_day), 2) if mins_per_day else None),
        decay=decay,
    )

    return {
        'lang': lang,
        'cards': {
            'inventory': {k: dict(v) for k, v in sorted(inventory.items())},
            'active_concept_stages': dict(sorted(stage_breakdown.items())),
            'high_lapse_cards_ge3': high_lapse_cards,
        },
        'review_logs': {
            'total': total_logs,
            'recognition_logs': rec_logs,
            'overridden': overridden_logs,
            'override_rate': _safe_rate(overridden_logs, total_logs),
            'ratings': rating_counts,
        },
        'first_attempts': {
            'total_all': n_all_first,
            'concept_recall': concept_summary,
            'form_drill': form_summary,
            'holdout': holdout_summary,
            'by_stage': stage_summary,
            'calibration_buckets': buckets,
            'aid_breakdown': aid_breakdown,
        },
        'due_forecast': {
            'days': days,
            'overdue_scope': overdue_scope,
            'overdue_all': overdue_all,
            'today_scope': daily_scope[0] if days > 0 else 0,
            'next_7d_scope': sum(daily_scope[:7]),
            'next_nd_scope': next_nd_scope,
            'next_nd_all': next_nd_all,
            'daily_avg_scope': round(next_nd_scope / days, 2) if days > 0 else 0.0,
            'peak_date': peak_date,
            'peak_due_scope': daily_scope[peak_day_idx] if days > 0 else 0,
            'by_type_scope': {k: dict(v) for k, v in sorted(by_type_due.items())},
            'daily_scope': [
                {'date': (today_local + timedelta(days=i)).isoformat(), 'due': daily_scope[i]}
                for i in range(days)
            ],
        },
        'workload': {
            'active_days': active_days,
            'reviews_per_day_mean': round(statistics.mean(rev_per_day), 2) if rev_per_day else None,
            'reviews_per_day_median': round(statistics.median(rev_per_day), 2) if rev_per_day else None,
            'active_minutes_per_day_mean': round(statistics.mean(mins_per_day), 2) if mins_per_day else None,
            'active_minutes_per_day_median': round(statistics.median(mins_per_day), 2) if mins_per_day else None,
            'all_duration_minutes_per_day_mean': round(statistics.mean(mins_all_per_day), 2) if mins_all_per_day else None,
            'median_ttfk_ms': round(statistics.median(ttfk_samples), 0) if ttfk_samples else None,
        },
        'retention_assessment': assessment,
    }


def _assess_retention(
    *,
    desired_retention: float,
    concept: dict[str, Any],
    overdue_scope: int,
    daily_avg_scope: float,
    median_mins: float | None,
    decay: float,
) -> dict[str, Any]:
    n_cal = concept['calibrated_count']
    comparisons = [
        _retention_multiplier(desired_retention, target, decay)
        for target in (0.92, 0.90)
        if target < desired_retention - 1e-6
    ]
    reasons: list[str] = []
    if n_cal < 50:
        verdict = '样本不足，暂维持现状继续采集'
        reasons.append(f'带 FSRS 预测值的概念卡首答样本仅 {n_cal} 条（< 50），不足以可靠判断校准偏差。')
    else:
        gap = concept['gap_fsrs']
        indep_gap = concept['gap_independent']
        assisted = concept['assisted_rate'] or 0.0
        if gap is not None and gap < -0.05:
            verdict = '实测留存低于预测，暂不建议下调；优先排查高失误/辅助依赖与词书难度'
            reasons.append(f"FSRS 口径（rating>=2）实测比预测低 {abs(gap)*100:.1f} 个百分点。")
        elif overdue_scope >= 150 or (median_mins is not None and median_mins >= 45):
            verdict = '复习负荷偏高，可考虑试调至 0.92'
            reasons.append(f'当前范围内逾期 {overdue_scope} 张，中位活跃用时 {median_mins} 分钟/天。')
        elif gap is not None and gap >= -0.03 and daily_avg_scope <= 40:
            verdict = '当前设置匹配度良好，可保持'
            reasons.append(f'FSRS 口径实测与预测偏差仅 {gap*100:+.1f} 个百分点，未来日均到期约 {daily_avg_scope:.1f} 张。')
        else:
            verdict = '指标接近合理区间，建议继续观察或按时间预算微调至 0.92'
            if gap is not None:
                reasons.append(f'FSRS 口径实测与预测偏差 {gap*100:+.1f} 个百分点。')
        if indep_gap is not None and indep_gap < -0.10:
            reasons.append(f'严格独立首答率比预测低 {abs(indep_gap)*100:.1f} 个百分点（提示依赖率 {assisted*100:.1f}%），注意「记得」与「无提示写对」是两项指标。')
    if overdue_scope > 0 and n_cal < 50:
        reasons.append(f'当前范围内已有逾期 {overdue_scope} 张（未来日均到期约 {daily_avg_scope:.1f} 张），若近期感到复习吃力，仅从负荷角度也可试降至 0.92。')
    return {
        'current_desired_retention': desired_retention,
        'sample_size': n_cal,
        'verdict': verdict,
        'reasons': reasons,
        'theoretical_comparisons': comparisons,
    }


def audit_connection(
    conn: sqlite3.Connection,
    *,
    profile_meta: dict[str, str],
    source_desc: str,
    lang: str = 'all',
    days: int = 30,
    now: datetime | None = None,
) -> dict[str, Any]:
    ref_now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    decay = float(Scheduler().parameters[20])
    prev_factory = conn.row_factory
    conn.row_factory = sqlite3.Row
    try:
        settings = _load_settings(conn)
        has_events = _table_exists(conn, 'study_events')
        has_books = _table_exists(conn, 'books') and _table_exists(conn, 'book_entries')
        langs = [r[0] for r in conn.execute('SELECT DISTINCT lang FROM cards ORDER BY lang')]
        if lang != 'all':
            langs = [l for l in langs if l == lang] or [lang]
        reports = {
            code: _audit_language(
                conn,
                code,
                now=ref_now,
                days=days,
                has_events=has_events,
                has_books=has_books,
                desired_retention=float(settings['desired_retention']),
                decay=decay,
            )
            for code in langs
        }
    finally:
        conn.row_factory = prev_factory
    return {
        'generated_at': ref_now.isoformat(),
        'profile': profile_meta,
        'source': source_desc,
        'fsrs_decay': decay,
        'settings': settings,
        'languages': reports,
    }


def audit_database(
    db: Any,
    *,
    profile_meta: dict[str, str] | None = None,
    lang: str = 'all',
    days: int = 30,
    now: datetime | None = None,
) -> dict[str, Any]:
    meta = profile_meta or {'id': 'current', 'name': '当前档案', 'kind': 'unknown'}
    with db._connect_user(write=False) as conn:
        return audit_connection(
            conn,
            profile_meta=meta,
            source_desc=str(db.user_db_path),
            lang=lang,
            days=days,
            now=now,
        )


def run_audit(
    *,
    db_path: Path | None = None,
    vprofile_path: Path | None = None,
    profile_selector: str | None = None,
    data_dir: Path | None = None,
    lang: str = 'all',
    days: int = 30,
    now: datetime | None = None,
) -> dict[str, Any]:
    with TemporaryDirectory(prefix='engel-audit-') as td:
        tmp = Path(td)
        if vprofile_path is not None:
            ro_db = tmp / 'vprofile.db'
            meta = _load_vprofile_to_sqlite(vprofile_path, ro_db)
            source_desc = str(vprofile_path)
        elif db_path is not None:
            ro_db = _copy_sqlite_snapshot(db_path, tmp, 'target.db')
            meta = {'id': 'custom', 'name': db_path.name, 'kind': 'file'}
            source_desc = str(db_path)
        else:
            base = data_dir or USER_DATA_DIR
            src_db, meta = _resolve_profile_db(base, profile_selector, tmp)
            ro_db = _copy_sqlite_snapshot(src_db, tmp, 'profile.db')
            source_desc = str(src_db)

        with closing(_open_ro(ro_db)) as conn:
            return audit_connection(
                conn,
                profile_meta=meta,
                source_desc=source_desc,
                lang=lang,
                days=days,
                now=now,
            )


def _pct(val: float | None) -> str:
    return '—' if val is None else f'{val * 100:.1f}%'


def _num(val: float | int | None, suffix: str = '') -> str:
    return '—' if val is None else f'{val}{suffix}'


def format_report(report: dict[str, Any]) -> str:
    lines: list[str] = []
    prof = report['profile']
    s = report['settings']
    lines.append('# Engel 学习数据只读诊断报告')
    lines.append(f"生成时间：{report['generated_at']}")
    lines.append(f"档案：{prof['name']} ({prof['id']}, {prof['kind']})")
    lines.append(
        f"当前设置：desired_retention={s['desired_retention']} | 每日新词={s['daily_new_limit']} "
        f"| 认读新词={s['daily_recognition_new_limit']} | 复习模式={s['daily_review_mode']} "
        f"(上限={s['daily_review_limit']}) | 自动 Stage2={s['auto_stage2_enabled']} | 撤例句={s['bare_cue_enabled']}"
    )
    if not report['languages']:
        lines.append('\n当前档案暂无卡片记录。')
        return '\n'.join(lines)

    for code, lang in report['languages'].items():
        c = lang['cards']
        rl = lang['review_logs']
        fa = lang['first_attempts']
        cr = fa['concept_recall']
        hd = fa['holdout']
        fc = lang['due_forecast']
        wl = lang['workload']
        ra = lang['retention_assessment']

        lines.append(f'\n## 语种：{code.upper()}')
        lines.append('### 1. 卡片库存与阶段')
        for ctype, states in c['inventory'].items():
            summary = ', '.join(f'{k}={v}' for k, v in sorted(states.items()))
            lines.append(f'- {ctype}: {summary}')
        if c['active_concept_stages']:
            st = ', '.join(f'Stage {k}={v}' for k, v in c['active_concept_stages'].items())
            lines.append(f'- 活跃 concept_recall 阶段分布：{st}')
        lines.append(f"- 高失误卡（lapses ≥ 3，未封存）：{c['high_lapse_cards_ge3']} 张")

        lines.append('### 2. 首答留存率 vs FSRS 预测')
        lines.append(
            f"- 历史复习日志：{rl['total']} 条（认读 {rl['recognition_logs']} 条，"
            f"改判 {rl['overridden']} 条 / {_pct(rl['override_rate'])}）｜"
            + ' '.join(f'{k}={v}' for k, v in rl['ratings'].items())
        )
        lines.append(
            f"- 正式首答（concept_recall）：共 {cr['total']} 次 | 严格独立答对 {_pct(cr['independent_rate'])} "
            f"({cr['independent_count']}/{cr['total']}) | FSRS 口径（rating≥2）{_pct(cr['fsrs_retention_rate'])} "
            f"({cr['fsrs_pass_count']}/{cr['rated_count']})"
        )
        gap_fsrs_str = '—' if cr['gap_fsrs'] is None else f"{cr['gap_fsrs'] * 100:+.1f} pp"
        gap_indep_str = '—' if cr['gap_independent'] is None else f"{cr['gap_independent'] * 100:+.1f} pp"
        lines.append(
            f"- 校准子集（带预测值）：n={cr['calibrated_count']} | 预测均值 {_pct(cr['predicted_mean'])} "
            f"| FSRS 实测 {_pct(cr['cal_fsrs_retention'])}（差 {gap_fsrs_str}，Brier={_num(cr['brier_fsrs'])}）"
            f"| 独立首答 {_pct(cr['cal_independent_rate'])}（差 {gap_indep_str}）"
        )
        if hd['total']:
            lines.append(
                f"- 独立留出题（holdout）：n={hd['total']} | 独立答对 {_pct(hd['independent_rate'])} | "
                f"FSRS 口径 {_pct(hd['fsrs_retention_rate'])}"
            )
        if fa['form_drill']['total']:
            fd = fa['form_drill']
            lines.append(
                f"- 形态专项（form_drill）：n={fd['total']} | 独立答对 {_pct(fd['independent_rate'])} | "
                f"FSRS 口径 {_pct(fd['fsrs_retention_rate'])}"
            )
        if fa['by_stage']:
            for sk, sv in fa['by_stage'].items():
                lines.append(
                    f"  - Stage {sk}: n={sv['total']}, 独立={_pct(sv['independent_rate'])}, "
                    f"rating≥2={_pct(sv['fsrs_retention_rate'])}, 辅助={_pct(sv['assisted_rate'])}, 揭晓={_pct(sv['revealed_rate'])}"
                )
        if fa['calibration_buckets']:
            lines.append('- 预测概率分桶（concept_recall）：')
            for b in fa['calibration_buckets']:
                lines.append(
                    f"  - {b['bucket']}: n={b['count']}, 预测={_pct(b['predicted_mean'])}, "
                    f"rating≥2={_pct(b['fsrs_retention'])}, 独立={_pct(b['independent_rate'])}"
                )

        lines.append('### 3. 提示与辅助依赖')
        lines.append(
            f"- concept_recall 首答辅助率：{_pct(cr['assisted_rate'])} ({cr['assisted_count']}/{cr['total']}) | "
            f"揭晓率：{_pct(cr['revealed_rate'])} ({cr['revealed_count']}/{cr['total']})"
        )
        if fa['aid_breakdown']:
            parts = [f"{k}={v['count']} ({_pct(v['rate'])})" for k, v in fa['aid_breakdown'].items()]
            lines.append('- 辅助类型分布（占全部首答）：' + ', '.join(parts))

        lines.append(f"### 4. 未来 {fc['days']} 天到期负荷与每日用时")
        lines.append(
            f"- 启用范围到期：逾期 {fc['overdue_scope']} | 今日 {fc['today_scope']} | 未来 7 天 {fc['next_7d_scope']} | "
            f"未来 {fc['days']} 天共 {fc['next_nd_scope']}（日均 {fc['daily_avg_scope']}，峰值 {fc['peak_date']} = {fc['peak_due_scope']}）"
        )
        if fc['overdue_all'] != fc['overdue_scope'] or fc['next_nd_all'] != fc['next_nd_scope']:
            lines.append(f"- 全量活跃卡（含未启用词书）：逾期 {fc['overdue_all']} | 未来 {fc['days']} 天 {fc['next_nd_all']}")
        lines.append(
            f"- 活跃学习天数：{wl['active_days']} 天 | 日均复习 {_num(wl['reviews_per_day_mean'])} 次"
            f"（中位 {_num(wl['reviews_per_day_median'])}） | 非挂机活跃用时均值 {_num(wl['active_minutes_per_day_mean'], ' 分钟/天')}"
            f"（中位 {_num(wl['active_minutes_per_day_median'], ' 分钟/天')}） | 中位首键延迟 {_num(wl['median_ttfk_ms'], ' ms')}"
        )

        lines.append(f"### 5. 目标留存率 {ra['current_desired_retention']} 评估")
        lines.append(f"- 结论：{ra['verdict']}")
        for reason in ra['reasons']:
            lines.append(f'- 依据：{reason}')
        for comp in ra['theoretical_comparisons']:
            lines.append(
                f"- 理论折算（FSRS-6 decay={report['fsrs_decay']}）：{comp['from']} → {comp['to']} "
                f"间隔约为原来的 {comp['interval_ratio']}×，稳态复习负荷约 {comp['load_change_pct']:+.1f}%"
            )

    return '\n'.join(lines)
