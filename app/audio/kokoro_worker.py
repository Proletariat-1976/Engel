"""Persistent background subprocess worker for isolated Kokoro synthesis."""
from __future__ import annotations

import argparse
import atexit
import json
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

DEFAULT_APP_ROOT = Path(__file__).resolve().parents[2]
_POOL_LOCK = threading.Lock()
_WORKERS: dict[tuple[Path, Path | None], KokoroWorkerClient] = {}


def _worker_python() -> str:
    exe = Path(sys.executable)
    if exe.name.lower() == 'pythonw.exe':
        sibling = exe.with_name('python.exe')
        if sibling.is_file():
            return str(sibling)
    return str(exe)


class KokoroWorkerClient:
    """Thread-safe JSON-lines client managing one long-lived Kokoro subprocess."""

    def __init__(
        self,
        models_dir: Path,
        site_dir: Path | None = None,
        app_root: Path | None = None,
        timeout: float = 60.0,
    ) -> None:
        self.models_dir = Path(models_dir).resolve()
        self.site_dir = Path(site_dir).resolve() if site_dir is not None else None
        self.app_root = Path(app_root).resolve() if app_root is not None else DEFAULT_APP_ROOT
        self.timeout = float(timeout)
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[str] | None = None
        self._closed = False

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

    def _read_line_with_timeout(self, proc: subprocess.Popen[str], timeout: float) -> str:
        result: list[str] = []
        error: list[BaseException] = []

        def _reader() -> None:
            try:
                assert proc.stdout is not None
                result.append(proc.stdout.readline())
            except BaseException as exc:
                error.append(exc)

        thread = threading.Thread(target=_reader, daemon=True, name='Engel Kokoro Pipe Reader')
        thread.start()
        thread.join(timeout)
        if thread.is_alive():
            raise TimeoutError('Kokoro 语音子进程响应超时')
        if error:
            raise error[0]
        return result[0] if result else ''

    def _stop_locked(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is None:
            return
        try:
            if proc.poll() is None and proc.stdin is not None:
                try:
                    proc.stdin.write(json.dumps({'cmd': 'quit'}) + '\n')
                    proc.stdin.flush()
                except OSError:
                    pass
                try:
                    proc.wait(timeout=5.0)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=5.0)
        except OSError:
            pass
        finally:
            for stream in (proc.stdin, proc.stdout, proc.stderr):
                if stream is not None:
                    try:
                        stream.close()
                    except OSError:
                        pass

    def _ensure_started_locked(self) -> subprocess.Popen[str]:
        if self._closed:
            raise RuntimeError('Kokoro 语音子进程客户端已关闭')
        if self._proc is not None and self._proc.poll() is None:
            return self._proc
        self._stop_locked()
        creationflags = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
        proc = subprocess.Popen(
            self._build_command(),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding='utf-8',
            cwd=str(self.app_root),
            bufsize=1,
            creationflags=creationflags,
        )
        try:
            raw = self._read_line_with_timeout(proc, 30.0)
            if not raw:
                stderr = ''
                if proc.stderr is not None:
                    try:
                        stderr = proc.stderr.read().strip()
                    except OSError:
                        stderr = ''
                raise RuntimeError(stderr or 'Kokoro 语音子进程启动后立即退出')
            hello = json.loads(raw)
            if not isinstance(hello, dict) or not hello.get('ready'):
                raise RuntimeError(str(hello.get('error') or 'Kokoro 语音子进程握手失败'))
        except Exception:
            self._proc = proc
            self._stop_locked()
            raise
        self._proc = proc
        return proc

    def _exchange_once_locked(self, payload: dict[str, Any], timeout: float) -> dict[str, Any]:
        proc = self._ensure_started_locked()
        assert proc.stdin is not None
        proc.stdin.write(json.dumps(payload, ensure_ascii=False) + '\n')
        proc.stdin.flush()
        raw = self._read_line_with_timeout(proc, timeout)
        if not raw:
            raise BrokenPipeError('Kokoro 语音子进程意外断开')
        resp = json.loads(raw)
        if not isinstance(resp, dict):
            raise RuntimeError('Kokoro 语音子进程返回了无效响应')
        return resp

    def _request(self, payload: dict[str, Any], *, timeout: float | None = None, retry: bool = True) -> dict[str, Any]:
        wait = self.timeout if timeout is None else float(timeout)
        with self._lock:
            last_exc: Exception | None = None
            attempts = 2 if retry else 1
            for attempt in range(attempts):
                try:
                    return self._exchange_once_locked(payload, wait)
                except TimeoutError as exc:
                    self._stop_locked()
                    raise RuntimeError('Kokoro 本地合成超时，已重置语音子进程。') from exc
                except (BrokenPipeError, OSError, json.JSONDecodeError) as exc:
                    last_exc = exc
                    self._stop_locked()
                    if attempt + 1 >= attempts:
                        break
                    time.sleep(0.05)
            raise RuntimeError('Kokoro 语音子进程异常退出，请检查语音组件和模型。') from last_exc

    def ping(self) -> dict[str, Any]:
        return self._request({'cmd': 'ping'}, timeout=15.0, retry=True)

    def synthesize(
        self,
        lang: str,
        voice: str,
        text: str,
        output: Path,
        *,
        isolated_word: bool = False,
    ) -> None:
        resp = self._request(
            {
                'cmd': 'synth',
                'lang': lang,
                'voice': voice,
                'text': text,
                'output': str(Path(output).resolve()),
                'isolated_word': bool(isolated_word),
            },
            timeout=self.timeout,
            retry=True,
        )
        if not resp.get('ok'):
            msg = str(resp.get('error') or 'Kokoro 本地合成失败，请检查语音组件和模型。')
            if resp.get('not_found'):
                raise FileNotFoundError(msg)
            raise RuntimeError(msg)

    def close(self) -> None:
        with self._lock:
            self._closed = True
            self._stop_locked()


def get_shared_worker(
    models_dir: Path,
    site_dir: Path | None = None,
    *,
    app_root: Path | None = None,
) -> KokoroWorkerClient:
    key = (
        Path(models_dir).resolve(),
        Path(site_dir).resolve() if site_dir is not None else None,
    )
    with _POOL_LOCK:
        worker = _WORKERS.get(key)
        if worker is None or worker._closed:
            worker = KokoroWorkerClient(key[0], site_dir=key[1], app_root=app_root)
            _WORKERS[key] = worker
        return worker


def shutdown_all_workers() -> None:
    with _POOL_LOCK:
        workers = list(_WORKERS.values())
        _WORKERS.clear()
    for worker in workers:
        worker.close()


atexit.register(shutdown_all_workers)


def _worker_main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='Engel persistent Kokoro synthesis worker')
    parser.add_argument('--models-dir', type=Path, required=True)
    parser.add_argument('--app-root', type=Path, default=DEFAULT_APP_ROOT)
    parser.add_argument('--site-dir', type=Path, default=None)
    args = parser.parse_args(argv)

    app_root = str(args.app_root.resolve())
    if app_root not in sys.path:
        sys.path.insert(0, app_root)
    if args.site_dir is not None:
        site = str(args.site_dir.resolve())
        if site not in sys.path:
            sys.path.insert(0, site)

    from app.audio import kokoro

    models_dir = args.models_dir.resolve()
    stdout = sys.stdout
    stdout.write(json.dumps({'ready': True}, ensure_ascii=False) + '\n')
    stdout.flush()

    for raw in sys.stdin:
        line = raw.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
            cmd = req.get('cmd')
            if cmd == 'quit':
                stdout.write(json.dumps({'ok': True}, ensure_ascii=False) + '\n')
                stdout.flush()
                return 0
            if cmd == 'ping':
                stdout.write(json.dumps({'ok': True, 'kokoro': True}, ensure_ascii=False) + '\n')
                stdout.flush()
                continue
            if cmd == 'synth':
                lang = str(req['lang'])
                voice = str(req['voice'])
                text = str(req['text'])
                output = Path(str(req['output']))
                isolated_word = bool(req.get('isolated_word', False))
                engine = kokoro.load(models_dir, lang)
                kokoro.write_wav(engine, output, lang, voice, text, isolated_word=isolated_word)
                stdout.write(json.dumps({'ok': True}, ensure_ascii=False) + '\n')
                stdout.flush()
                continue
            stdout.write(json.dumps({'ok': False, 'error': f'未知指令: {cmd}'}, ensure_ascii=False) + '\n')
            stdout.flush()
        except FileNotFoundError as exc:
            stdout.write(json.dumps({'ok': False, 'error': str(exc), 'not_found': True}, ensure_ascii=False) + '\n')
            stdout.flush()
        except Exception as exc:
            stdout.write(json.dumps({'ok': False, 'error': str(exc), 'not_found': False}, ensure_ascii=False) + '\n')
            stdout.flush()
    return 0


if __name__ == '__main__':
    raise SystemExit(_worker_main())
