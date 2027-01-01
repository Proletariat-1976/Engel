"""Offline builder for the project's uv-managed CPython 3.12 / Windows x64 installation."""

import argparse
import base64
import hashlib
import os
import ssl
import subprocess
import sys
import sysconfig
import tempfile
import tomllib
from importlib import metadata
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
VENV = ROOT / '.venv'
BASE = Path(sys.base_prefix).resolve()  # uv's minor-version directory is a junction.
SITE = VENV / 'Lib/site-packages'
TOP = 'Engel'

# No recursive project copy. Extend these lists when adding runtime files.
PROJECT = '''
app/__init__.py app/main.py app/paths.py app/startup_trace.py
app/core/learning_audit.py app/core/maintenance.py
frontend/favicon.ico frontend/favicon.png docs/升级指南.md
docs/从零安装.md docs/给本机助手的安装任务单.md docs/离线词典安装指南.md
frontend/js/study.js frontend/js/capture.js frontend/js/settings.js frontend/js/shared.js frontend/js/audit.js
app/core/root_store.py app/core/lookup.py app/core/offline_translation.py
frontend/js/lookup.js frontend/js/roots.js tools/install_translation.py
docs/词根索引制备方案.md docs/离线翻译安装指南.md docs/语音安装指南.md
app/api/__init__.py app/api/server.py app/api/catalog.py
app/api/profiles.py app/core/profiles.py app/core/archive.py frontend/js/profiles.js
app/api/placement.py app/core/placement.py app/core/placement_backup.py
app/core/placement_pool.py app/core/placement_schedule.py app/core/placement_scoring.py
app/plugins/english_forms.py app/plugins/english_inflection.py
app/audio/__init__.py app/audio/manager.py app/audio/import_cache.py frontend/js/audio.js
tools/vbook_tool.py NOTICE
app/core/__init__.py app/core/books.py app/core/database.py app/core/importer.py
app/core/models.py app/core/quotes.py app/core/scheduler.py app/core/session.py
app/core/practice.py app/core/progression.py app/core/training.py frontend/js/practice.js
app/core/catalog.py app/core/migrations.py app/core/exchange.py app/core/extensions.py
app/plugins/__init__.py app/plugins/base.py app/plugins/english.py app/plugins/german.py app/plugins/registry.py
frontend/index.html frontend/css/style.css frontend/js/api.js frontend/js/app.js
frontend/js/placement.js frontend/js/timer.js frontend/js/catalog.js
frontend/js/cover.js frontend/js/cover-scope.js frontend/js/biography.js
frontend/css/cover.css frontend/css/cover-scope.css frontend/css/biography.css
frontend/css/EngelByline.woff2 frontend/css/EngelByline-OFL.txt
frontend/css/EngelFolio.woff2 frontend/css/EngelFolio-OFL.txt
frontend/css/prints/marx-engels.webp frontend/css/prints/marx.webp frontend/css/prints/engels.webp
frontend/css/prints/lenin.webp frontend/css/prints/stalin.webp frontend/css/prints/mao.webp
frontend/js/biographies/people.js frontend/js/biographies/marx.webp frontend/js/biographies/engels.webp
frontend/js/biographies/lenin.webp frontend/js/biographies/stalin.webp frontend/js/biographies/mao.webp
frontend/js/lexicon.js frontend/css/reader.css
frontend/css/folio.css
frontend/js/typography.js
frontend/js/library.js
frontend/js/answer-input.js
frontend/css/gentium-regular.css
frontend/css/gentium-bold.css
frontend/css/engel-arc.svg
frontend/css/engel-pen.svg
frontend/css/engel-arc-bold.svg
frontend/css/engel-pen-bold.svg
frontend/css/GentiumPlus-OFL.txt
app/core/holdouts.py app/core/usages.py app/core/relations.py app/core/relation_store.py
app/core/relation_sync.py app/core/relation_grading.py app/core/replacement.py
app/core/replacement_de.py app/core/replacement_en.py
'''.split()

CORE = set('''
annotated-doc annotated-types anyio bottle certifi cffi click clr-loader fastapi fsrs
h11 httpcore httpx idna opentelemetry-api proxy-tools pycparser pydantic pydantic-core
pythonnet pywebview starlette typing-extensions typing-inspection uvicorn
'''.split())
PYTHON_FILES = '''
python.exe pythonw.exe python3.dll python312.dll LICENSE.txt
'''.split()
DLLS = '''
libcrypto-3-x64.dll libffi-8.dll libssl-3-x64.dll sqlite3.dll pyexpat.pyd select.pyd
unicodedata.pyd _asyncio.pyd _bz2.pyd _ctypes.pyd _decimal.pyd _elementtree.pyd
_hashlib.pyd _lzma.pyd _multiprocessing.pyd _overlapped.pyd _queue.pyd _socket.pyd
_sqlite3.pyd _ssl.pyd _uuid.pyd _wmi.pyd _zoneinfo.pyd
'''.split()


def checked(root, relative):
    path = root / relative
    if not path.is_file() or path.resolve() != path or not path.is_relative_to(root):
        raise ValueError(f'Missing file or unexpected link: {path}')
    return path


def interpreter_files():
    for rel in PYTHON_FILES + ['DLLs/' + name for name in DLLS]:
        yield 'runtime/' + rel, checked(BASE, rel).read_bytes()
    # Only the standard library. Never copy the base installation's site-packages.
    excluded = {'ensurepip', 'idlelib', 'tkinter', 'turtle', 'turtledemo', 'venv', 'lib2to3'}
    for name in sorted(sys.stdlib_module_names - excluded):
        package = BASE / 'Lib' / name
        if package.is_dir():
            sources = sorted(package.rglob('*.py'))
        else:
            sources = [package.with_suffix('.py')] if package.with_suffix('.py').is_file() else []
        for path in sources:
            rel = path.relative_to(BASE).as_posix()
            yield 'runtime/' + rel, checked(BASE, rel).read_bytes()
    # Relative to python312.dll. No site initialization, .pth scripts, registry or user paths.
    yield 'runtime/python312._pth', b'.\nDLLs\nLib\nLib/site-packages\n..\n'


def include_record(f):
    if '..' in f.parts or f.is_absolute() or f.drive or ':' in str(f):
        return False  # console scripts and wheel install-time files outside site-packages
    if f.parts[0].endswith('.dist-info'):
        return f.parts[1] == 'licenses' or f.name in {'LICENSE', 'METADATA', 'entry_points.txt'}
    if {'__pycache__', 'tests', 'test'} & set(f.parts):
        return False
    return (f.suffix in {'.py', '.pyd', '.dll', '.js', '.json', '.pem', '.typed'}
            or f.name in {'LICENSE', 'LICENSE.md', 'LICENSE.txt', 'ThirdPartyNotices.txt'})


def dependencies():
    lock = tomllib.loads((ROOT / 'uv.lock').read_text(encoding='utf-8'))
    versions = {p['name']: p['version'] for p in lock['package']}
    lines = [f'CPython {sys.version.split()[0]} x64: runtime/LICENSE.txt', ssl.OPENSSL_VERSION,
             'Additional notices: NOTICES.txt and THIRD_PARTY.md at archive root.',
             'Package versions / license and notice locations (relative to runtime/Lib/site-packages):']
    for name in sorted(CORE):
        dist = metadata.distribution(name)
        if dist.version != versions[name] or Path(dist.locate_file('')).resolve() != SITE:
            raise ValueError(f'Wrong version or location for {name}; check uv.lock and packaging/README.md')
        notices = []
        for f in sorted(dist.files or []):
            if not include_record(f):
                continue
            rel = f.as_posix()
            data = checked(SITE, rel).read_bytes()
            digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).decode().rstrip('=')
            if not f.hash or f.hash.mode != 'sha256' or f.hash.value != digest:
                raise ValueError(f'Wheel RECORD mismatch: {rel}')
            if 'licenses' in f.parts or f.name.lower().startswith(('license', 'copying', 'notice', 'thirdpartynotices')):
                notices.append(rel)
            yield 'runtime/Lib/site-packages/' + rel, data
        if name == 'proxy-tools':
            notices += ['proxy_tools/__init__.py; upstream BSD text in NOTICES.txt (METADATA says MIT)']
        if not notices:
            raise ValueError(f'No license found: {name}')
        lines.append(f'{name} {dist.version}: ' + ', '.join(notices))
    yield 'COMPONENTS.txt', ('\r\n'.join(lines) + '\r\n').encode()


def files():
    yield from interpreter_files()
    yield from dependencies()
    for rel in ('LICENSE', 'docs/批量制作词包指南.md', 'docs/外部音频生成器下载与导入教程.md'):
        yield rel, checked(ROOT, rel).read_bytes()
    for rel in PROJECT:
        data = checked(ROOT, rel).read_bytes()
        if rel.endswith('.py'):
            compile(data, rel, 'exec')
        yield rel, data
    for name in ('Start.bat', 'Debug.bat', 'THIRD_PARTY.md', 'NOTICES.txt'):
        data = checked(HERE, name).read_bytes()
        if name.endswith('.bat'):
            data = data.replace(b'\r\n', b'\n').replace(b'\n', b'\r\n')
        yield name, data
    readme = checked(HERE, 'PORTABLE.txt').read_text(encoding='utf-8')
    yield 'README.txt', readme.replace('\n', '\r\n').encode('utf-8-sig')


def collect(archive=None):
    seen = set()
    size = 0
    for rel, data in files():
        if rel.casefold() in seen:
            raise ValueError(f'Duplicate ZIP entry: {rel}')
        seen.add(rel.casefold())
        size += len(data)
        if archive is not None:
            archive.writestr(f'{TOP}/{rel}', data)
    print(f'{len(seen)} files, {size / 2**20:.1f} MiB unpacked', flush=True)


def verify(candidate, args):
    # Never run inside the project, in a previous extraction, or in the archive itself.
    with tempfile.TemporaryDirectory(prefix='engel probe ') as work:
        with ZipFile(candidate) as archive:
            names = archive.namelist()
            if any(name.startswith(f'{TOP}/data/') or name.lower().endswith(
                    ('.db', '.sqlite', '.sqlite3', '.log', '.vprofile', '.vbook', '.onnx', '.mp3', '.ogg', '.wav'))
                   for name in names):
                raise ValueError('Unexpected data file in portable archive')
            archive.extractall(work)  # new, locally generated allow-listed entries only
        unpacked = Path(work) / TOP
        packages = metadata.distributions(path=[str(unpacked / 'runtime/Lib/site-packages')])
        actual = {dist.name.lower().replace('_', '-') for dist in packages}
        if actual != CORE:
            raise ValueError(f'Unexpected package set: {sorted(actual ^ CORE)}')
        flags = ['-E', '-s', '-B', '-X', 'utf8']
        for module in ('app.audio.import_cache', 'tools.vbook_tool'):
            subprocess.run([unpacked / 'runtime/python.exe', *flags, '-m', module, '--help'],
                           cwd=unpacked, check=True, timeout=30, stdout=subprocess.DEVNULL)
        cmd = [unpacked / 'runtime/python.exe', *flags, HERE / 'probe.py']
        if args.desktop:
            cmd.append('--desktop')
        subprocess.run(cmd, cwd=unpacked, check=True, timeout=120)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--check', action='store_true', help='Validate inputs only; do not write or launch')
    mode.add_argument('--desktop', action='store_true', help='Also verify .NET/WebView2 bindings at build time')
    args = parser.parse_args()
    if (sys.version_info[:2] != (3, 12) or sys.implementation.name != 'cpython'
            or sysconfig.get_platform() != 'win-amd64' or Path(sys.prefix).resolve() != VENV or BASE == VENV):
        raise RuntimeError('Use build_portable.bat with the project CPython 3.12 x64 .venv; see packaging/README.md')
    if args.check:
        collect()
        return
    dist = ROOT / 'dist'
    if dist.resolve() != dist:
        raise ValueError('dist must not be a junction or symlink')
    dist.mkdir(exist_ok=True)
    output = dist / f'{TOP}-win-x64.zip'
    with tempfile.TemporaryDirectory(dir=dist, prefix='build-') as staging:
        candidate = Path(staging) / output.name
        with ZipFile(candidate, 'x', ZIP_DEFLATED, compresslevel=5) as archive:
            collect(archive)
        verify(candidate, args)
        with candidate.open('rb') as src:
            digest = hashlib.file_digest(src, 'sha256').hexdigest()
        os.replace(candidate, output)  # do not replace a previous ZIP on validation failure
    print(f'{output} ({output.stat().st_size / 2**20:.1f} MiB)\nSHA256 {digest}')


if __name__ == '__main__':
    main()
