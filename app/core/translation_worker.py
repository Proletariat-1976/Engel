"""Persistent subprocess worker for isolated Argos/CTranslate2 translation.

Keeping ctranslate2.dll inside a child process allows clean Windows uninstalls
without WinError 5 file-lock failures in the main desktop server process.
"""
from __future__ import annotations

import argparse
import atexit
import importlib
import json
import os
import subprocess
import sys
import threading
from functools import lru_cache
from pathlib import Path
from typing import Any

DEFAULT_APP_ROOT = Path(__file__).resolve().parents[2]
_POOL_LOCK = threading.Lock()
_WORKERS: dict[tuple[Path, Path | None], TranslationWorkerClient] = {}


def _worker_python() -> str:
    exe = Path(sys.executable)
    if exe.name.lower() == 'pythonw.exe':
        sibling = exe.with_name('python.exe')
        if sibling.is_file():
            return str(sibling)
    return str(exe)


class TranslationWorkerClient:
    """Thread-safe JSON-lines client managing one long-lived translation subprocess."""

    def __init__(
        self,
        models_dir: Path,
        site_dir: Path | None = None,
        app_root: Path | None = None,
        timeout: float = 30.0,
    ) -> None:
        self.models_dir = Path(models_dir).resolve()
        self.site_dir = Path(site_dir).resolve() if site_dir is not None else None
        self.app_root = Path(app_root).resolve() if app_root is not None else DEFAULT_APP_ROOT
        self.timeout = float(timeout)
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[str] | None = None

    def _build_command(self) -> list[str]:
        cmd = [
            _worker_python(),
            '-u',
            '-X',
            'utf8',
            str(Path(__file__).resolve()),
            '--models-dir',
            str(self.models_dir),
            '--app-root',
            str(self.app_root),
        ]
        if self.site_dir is not None:
            cmd.extend(['--site-dir', str(self.site_dir)])
        return cmd

    def _read_line(self, proc: subprocess.Popen[str], timeout: float) -> str:
        result: list[str] = []
        error: list[BaseException] = []

        def _reader() -> None:
            try:
                assert proc.stdout is not None
                result.append(proc.stdout.readline())
            except BaseException as exc:
                error.append(exc)

        thread = threading.Thread(target=_reader, daemon=True, name='Engel Translation Pipe Reader')
        thread.start()
        thread.join(timeout)
        if thread.is_alive():
            raise TimeoutError('离线翻译子进程响应超时')
        if error:
            raise error[0]
        return result[0] if result else ''

    def _spawn(self) -> subprocess.Popen[str]:
        kwargs: dict[str, Any] = {
            'stdin': subprocess.PIPE,
            'stdout': subprocess.PIPE,
            'stderr': subprocess.DEVNULL,
            'text': True,
            'encoding': 'utf-8',
            'bufsize': 1,
            'cwd': str(self.app_root),
        }
        if sys.platform == 'win32':
            kwargs['creationflags'] = getattr(subprocess, 'CREATE_NO_WINDOW', 0x08000000)
        return subprocess.Popen(self._build_command(), **kwargs)

    def _ensure_proc(self) -> subprocess.Popen[str]:
        if self._proc is None or self._proc.poll() is not None:
            self._proc = self._spawn()
        return self._proc

    def _stop_proc(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is None:
            return
        try:
            if proc.poll() is None and proc.stdin is not None:
                proc.stdin.write(json.dumps({'op': 'shutdown'}) + '\n')
                proc.stdin.flush()
                proc.wait(timeout=3.0)
        except Exception:
            pass
        if proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=3.0)
            except Exception:
                try:
                    proc.kill()
                    proc.wait(timeout=2.0)
                except Exception:
                    pass
        for stream in (proc.stdin, proc.stdout):
            if stream is not None:
                try:
                    stream.close()
                except Exception:
                    pass

    def translate(self, lang: str, text: str) -> str:
        with self._lock:
            payload = json.dumps({'op': 'translate', 'lang': lang, 'text': text}, ensure_ascii=False) + '\n'
            for attempt in range(2):
                proc = self._ensure_proc()
                try:
                    assert proc.stdin is not None
                    proc.stdin.write(payload)
                    proc.stdin.flush()
                    line = self._read_line(proc, self.timeout)
                    if not line:
                        raise RuntimeError('离线翻译子进程意外退出')
                    resp = json.loads(line)
                    if not resp.get('ok'):
                        raise RuntimeError(str(resp.get('error') or '离线翻译失败'))
                    return str(resp.get('text') or '')
                except Exception:
                    self._stop_proc()
                    if attempt == 1:
                        raise
            return ''

    def close(self) -> None:
        with self._lock:
            self._stop_proc()


def get_translation_worker(models_dir: Path, site_dir: Path | None = None) -> TranslationWorkerClient:
    key = (Path(models_dir).resolve(), Path(site_dir).resolve() if site_dir is not None else None)
    with _POOL_LOCK:
        worker = _WORKERS.get(key)
        if worker is None:
            worker = TranslationWorkerClient(models_dir=key[0], site_dir=key[1])
            _WORKERS[key] = worker
        return worker


def translate_via_worker(models_dir: Path, site_dir: Path | None, lang: str, text: str) -> str:
    return get_translation_worker(models_dir, site_dir).translate(lang, text)


def shutdown_translation_workers() -> None:
    with _POOL_LOCK:
        workers = list(_WORKERS.values())
        _WORKERS.clear()
    for worker in workers:
        worker.close()


atexit.register(shutdown_translation_workers)


def _worker_main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument('--models-dir', required=True)
    parser.add_argument('--site-dir', default='')
    parser.add_argument('--app-root', default='')
    args = parser.parse_args()

    models_dir = Path(args.models_dir).resolve()
    dll_handles: list[Any] = []
    if args.site_dir:
        site = Path(args.site_dir).resolve()
        if str(site) not in sys.path:
            sys.path.insert(0, str(site))
            importlib.invalidate_caches()
        if hasattr(os, 'add_dll_directory'):
            for sub in (site / 'ctranslate2', site / 'sentencepiece'):
                if sub.is_dir():
                    try:
                        dll_handles.append(os.add_dll_directory(str(sub.resolve())))
                    except OSError:
                        pass

    import ctranslate2
    import sentencepiece

    EN_ZH = 'translate-en_zh-1_9'
    DE_EN = 'translate-de_en-1_3'

    @lru_cache(maxsize=2)
    def _load(folder: str):
        base = Path(folder)
        tok = sentencepiece.SentencePieceProcessor(model_file=str(base / 'sentencepiece.model'))
        model = ctranslate2.Translator(str(base / 'model'), device='cpu', compute_type='int8', intra_threads=2)
        return tok, model

    @lru_cache(maxsize=512)
    def _step(folder: str, text: str) -> str:
        tok, model = _load(folder)
        pieces = tok.encode(text, out_type=str)
        result = model.translate_batch([pieces], beam_size=4, max_decoding_length=40, no_repeat_ngram_size=3)[0]
        return ''.join(result.hypotheses[0]).replace('▁', ' ').strip()

    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
            op = req.get('op')
            if op == 'shutdown':
                break
            if op != 'translate':
                raise ValueError(f'Unknown op: {op}')
            lang = req.get('lang')
            text = str(req.get('text') or '')
            folders = [str(models_dir / EN_ZH)]
            if lang == 'de':
                folders.insert(0, str(models_dir / DE_EN))
            for folder in folders:
                text = _step(folder, text)
                if not text or '<unk>' in text or len(text) > 100:
                    text = ''
                    break
            resp = {'ok': True, 'text': text}
        except Exception as exc:
            resp = {'ok': False, 'error': str(exc)}
        sys.stdout.write(json.dumps(resp, ensure_ascii=False) + '\n')
        sys.stdout.flush()
    return 0


if __name__ == '__main__':
    raise SystemExit(_worker_main())
