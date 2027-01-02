"""Offline builder for the project's uv-managed CPython 3.12 / Windows x64 installation."""

import argparse
import base64
import hashlib
import json
import os
import runpy
import shutil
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
BASE = Path(sys.base_prefix).resolve()  # uv's minor-version directory is a junction.


def _resolve_venv() -> Path:
    override = os.environ.get('ENGEL_VENV', '').strip()
    if override:
        return Path(override).expanduser().resolve()
    prefix = Path(sys.prefix).resolve()
    if prefix != BASE and (prefix / 'Lib/site-packages').is_dir():
        return prefix
    local = ROOT / '.venv'
    if (local / 'Lib/site-packages').is_dir():
        return local.resolve()
    return prefix


VENV = _resolve_venv()
SITE = VENV / 'Lib/site-packages'
TOP = 'Engel'
WORDBOOK_EXTRAS = (
    'WORDBOOK-LICENSE.txt',
    'THIRD_PARTY_SOURCES.md',
    'OEWN.tsv',
    'WIKTIONARY.tsv',
    '词根索引制备方案.md',
)

# No recursive project copy. Extend these lists when adding runtime files.
PROJECT = '''
app/__init__.py app/main.py app/paths.py app/startup_trace.py
app/api/__init__.py app/api/server.py app/api/catalog.py
app/api/profiles.py app/core/profiles.py app/core/archive.py app/core/legacy_migration.py frontend/js/profiles.js
frontend/js/onboarding.js frontend/js/bookshelf.js frontend/js/legacy-migration.js
app/audio/__init__.py app/audio/manager.py app/audio/kokoro.py app/audio/kokoro_worker.py app/audio/import_cache.py
app/api/placement.py app/core/placement.py app/core/placement_backup.py app/core/placement_pool.py
app/core/placement_schedule.py app/core/placement_scoring.py frontend/js/placement.js
app/plugins/english_forms.py app/plugins/english_inflection.py
app/core/__init__.py app/core/books.py app/core/database.py app/core/importer.py
app/core/wordbook_catalog.py app/core/book_upgrade.py
app/core/root_store.py frontend/js/roots.js
app/core/lookup.py app/core/offline_translation.py app/core/translation_worker.py frontend/js/lookup.js
app/core/models.py app/core/quotes.py app/core/scheduler.py app/core/session.py
app/core/practice.py app/core/progression.py app/core/training.py app/core/learning_audit.py app/core/maintenance.py frontend/js/practice.js
app/core/catalog.py app/core/migrations.py app/core/exchange.py app/core/extensions.py
app/core/components.py app/api/components.py frontend/js/components.js
app/plugins/__init__.py app/plugins/base.py app/plugins/english.py app/plugins/german.py app/plugins/registry.py
frontend/index.html frontend/favicon.ico frontend/favicon.png frontend/css/style.css frontend/js/api.js frontend/js/app.js
frontend/js/shared.js frontend/js/study.js frontend/js/capture.js frontend/js/settings.js frontend/js/audit.js
frontend/js/audio.js frontend/js/timer.js frontend/js/catalog.js
frontend/js/lexicon.js frontend/css/reader.css
frontend/js/cover.js frontend/js/cover-scope.js frontend/js/biography.js
frontend/css/cover.css frontend/css/cover-scope.css frontend/css/biography.css
frontend/css/EngelByline.woff2 frontend/css/EngelByline-OFL.txt
frontend/css/EngelFolio.woff2 frontend/css/EngelFolio-OFL.txt
frontend/css/prints/marx-engels.webp frontend/css/prints/marx.webp frontend/css/prints/engels.webp
frontend/css/prints/lenin.webp frontend/css/prints/stalin.webp frontend/css/prints/mao.webp
frontend/js/biographies/people.js frontend/js/biographies/marx.webp frontend/js/biographies/engels.webp
frontend/js/biographies/lenin.webp frontend/js/biographies/stalin.webp frontend/js/biographies/mao.webp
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

# No bundled wordbooks or seed lists in release builds.
DATA = {'data/root_index.json.gz': '86a0f985b072cf5d225ce5a8a0a7b45b70ca51221727bd3dcb8197f90ee2b170'}

CORE = set('''
annotated-doc annotated-types anyio bottle certifi cffi click clr-loader fastapi fsrs
h11 httpcore httpx idna opentelemetry-api proxy-tools pycparser pydantic pydantic-core
pythonnet pywebview starlette typing-extensions typing-inspection uvicorn
'''.split())
AUDIO = set('''
attrs cloudpickle dlinfo espeakng-loader flatbuffers joblib kokoro-onnx numpy
onnxruntime packaging phonemizer protobuf
'''.split())
PYTHON_FILES = '''
python.exe pythonw.exe python3.dll python312.dll LICENSE.txt
'''.split()
DLLS = '''
libcrypto-3-x64.dll libffi-8.dll libssl-3-x64.dll sqlite3.dll pyexpat.pyd select.pyd
unicodedata.pyd winsound.pyd _asyncio.pyd _bz2.pyd _ctypes.pyd _decimal.pyd _elementtree.pyd
_hashlib.pyd _lzma.pyd _multiprocessing.pyd _overlapped.pyd _queue.pyd _socket.pyd
_sqlite3.pyd _ssl.pyd _uuid.pyd _wmi.pyd _zoneinfo.pyd
'''.split()


def checked(root, relative):
    path = root / relative
    if not path.is_file() or path.resolve() != path or not path.is_relative_to(root):
        raise ValueError(f'Missing file or unexpected link: {path}')
    return path


def private_data():
    # Use the application's exact pins without adding the checkout to the isolated import path.
    assets = runpy.run_path(str(checked(ROOT, 'app/audio/kokoro.py')))['ASSETS']
    data = {'data/quotes.json': '7cac56e8475425fe7e330e0acf6bfc15f596420fee72109d5fb0866676e01338'}
    for lang in ('en', 'de'):
        for name, (_, digest) in assets[lang].items():
            if Path(name).name != name or Path(name).suffix not in {'.onnx', '.bin', '.npz'}:
                raise ValueError(f'Unexpected model filename: {name}')
            data[f'data/models/{name}'] = digest
    return data


def interpreter_files(audio):
    # Only the private build includes app-local MSVC runtime binaries.
    private = ['vcruntime140.dll', 'vcruntime140_1.dll'] if audio else []
    for rel in PYTHON_FILES + private + ['DLLs/' + name for name in DLLS]:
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
    # The optional, app-local voice directory is last and absent in a clean light build.
    yield 'runtime/python312._pth', b'.\nDLLs\nLib\nLib/site-packages\n..\nvoice\n'


def include_record(f):
    if '..' in f.parts or f.is_absolute() or f.drive or ':' in str(f):
        return False  # console scripts and wheel install-time files outside site-packages
    if f.parts[0].endswith('.dist-info'):
        return f.parts[1] == 'licenses' or f.name in {'LICENSE', 'METADATA', 'entry_points.txt'}
    if f.parts[0] == 'docs' or {'__pycache__', 'tests', 'test'} & set(f.parts):
        return False
    if f.as_posix().startswith('espeakng_loader/espeak-ng-data/'):
        return True
    return (f.suffix in {'.py', '.pyd', '.dll', '.js', '.json', '.pem', '.typed'}
            or f.name in {'LICENSE', 'LICENSE.md', 'LICENSE.txt', 'ThirdPartyNotices.txt'})


def dependencies(audio):
    lock = tomllib.loads((ROOT / 'uv.lock').read_text(encoding='utf-8'))
    versions = {p['name']: p['version'] for p in lock['package']}
    lines = [f'CPython {sys.version.split()[0]} x64: runtime/LICENSE.txt', ssl.OPENSSL_VERSION,
             'Additional notices: NOTICES.txt and THIRD_PARTY.md at archive root.',
             'Package versions / license and notice locations (relative to each package directory below):']
    for name in sorted(CORE | (AUDIO if audio else set())):
        target = 'runtime/voice' if name in AUDIO else 'runtime/Lib/site-packages'
        dist = metadata.distribution(name)
        if dist.version != versions[name] or Path(dist.locate_file('')).resolve() != SITE:
            raise ValueError(f'Wrong version or location for {name}; check uv.lock and RUNTIME.md')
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
            yield f'{target}/{rel}', data
        if name == 'proxy-tools':
            notices += ['proxy_tools/__init__.py; upstream BSD text in NOTICES.txt (METADATA says MIT)']
        if name == 'espeakng-loader' and dist.version == '0.2.4':
            notices += ['archive root NOTICES.txt (loader); THIRD_PARTY.md (bundled eSpeak NG, GPLv3+)']
        if not notices:
            raise ValueError(f'No license found: {name}')
        lines.append(f'{name} {dist.version} [{target}]: ' + ', '.join(notices))
    yield 'COMPONENTS.txt', ('\r\n'.join(lines) + '\r\n').encode()


def _app_version():
    return runpy.run_path(str(checked(ROOT, 'app/__init__.py')))['__version__']


def wordbook_files():
    """Yield verified official wordbooks/ entries matching catalog.json SHA-256 pins."""
    wb_root = ROOT / 'wordbooks'
    manifest_bytes = checked(wb_root, 'catalog.json').read_bytes()
    manifest = json.loads(manifest_bytes.decode('utf-8-sig'))
    books = manifest.get('books') or []
    if not books:
        raise ValueError('wordbooks/catalog.json contains no books')
    yield 'wordbooks/catalog.json', manifest_bytes
    for item in books:
        name = item['file']
        if Path(name).name != name or not name.lower().endswith('.vbook'):
            raise ValueError(f'Invalid wordbook filename in catalog: {name}')
        data = checked(wb_root, name).read_bytes()
        digest = hashlib.sha256(data).hexdigest().lower()
        if digest != str(item['sha256']).lower():
            raise ValueError(f'Wordbook SHA-256 mismatch: {name}')
        yield f'wordbooks/{name}', data
    for name in WORDBOOK_EXTRAS:
        if (wb_root / name).is_file():
            yield f'wordbooks/{name}', checked(wb_root, name).read_bytes()


def files(audio, *, bundle_wordbooks=False, extra_files=None):
    yield from interpreter_files(audio)
    yield from dependencies(audio)
    for rel, expected in ((DATA | private_data()) if audio else {}).items():
        data = checked(ROOT, rel).read_bytes()
        if hashlib.sha256(data).hexdigest() != expected:
            raise ValueError(f'Unreviewed data change: {rel}. Review before updating fingerprints.')
        yield rel, data
    if bundle_wordbooks:
        yield from wordbook_files()
    for rel in PROJECT:
        data = checked(ROOT, rel).read_bytes()
        if rel.endswith('.py'):
            compile(data, rel, 'exec')
        yield rel, data
    for name in ('Start.bat', 'Debug.bat', 'THIRD_PARTY.md', 'NOTICES.txt', '词根索引制备方案.md'):
        data = checked(HERE, name).read_bytes()
        if name.endswith('.bat'):
            data = data.replace(b'\r\n', b'\n').replace(b'\n', b'\r\n')
        yield name, data
    for root_name in ('LICENSE', 'NOTICE'):
        yield root_name, checked(ROOT, root_name).read_bytes()
    shortcut_data = checked(ROOT, 'create_shortcut.vbs').read_bytes()
    yield 'create_shortcut.vbs', shortcut_data.replace(b'\r\n', b'\n').replace(b'\n', b'\r\n')
    if extra_files:
        yield from extra_files
    edition = '语音自用版（许可未核实，禁止外发）' if audio else '轻量版（不含语音引擎和模型，可选组件可在设置中按需安装）'
    readme = checked(HERE, 'PORTABLE.txt').read_text(encoding='utf-8')
    yield 'README.txt', (edition + '\n\n' + readme).replace('\n', '\r\n').encode('utf-8-sig')


def collect(audio, archive=None, *, bundle_wordbooks=False, extra_files=None, dest_dir=None):
    seen = set()
    size = 0
    for rel, data in files(audio, bundle_wordbooks=bundle_wordbooks, extra_files=extra_files):
        if rel.casefold() in seen:
            raise ValueError(f'Duplicate entry: {rel}')
        seen.add(rel.casefold())
        size += len(data)
        if archive is not None:
            archive.writestr(f'{TOP}/{rel}', data)
        if dest_dir is not None:
            target = dest_dir / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
    print(f'{len(seen)} files, {size / 2**20:.1f} MiB unpacked', flush=True)


def build_wordbooks_zip(output_path: Path) -> str:
    entries = sorted(wordbook_files(), key=lambda pair: pair[0].casefold())
    sums = [f'{hashlib.sha256(data).hexdigest()}  {Path(rel).name}' for rel, data in entries]
    sums_bytes = ('\n'.join(sums) + '\n').encode('utf-8')
    with tempfile.TemporaryDirectory(dir=output_path.parent, prefix='engel-wb-') as staging:
        candidate = Path(staging) / output_path.name
        with ZipFile(candidate, 'x', ZIP_DEFLATED, compresslevel=5) as archive:
            for rel, data in entries:
                archive.writestr(rel, data)
            archive.writestr('wordbooks/SHA256SUMS.txt', sums_bytes)
        with candidate.open('rb') as src:
            digest = hashlib.file_digest(src, 'sha256').hexdigest()
        os.replace(candidate, output_path)
    print(f'{output_path} ({output_path.stat().st_size / 2**20:.1f} MiB)\nSHA256 {digest}', flush=True)
    return digest


def find_iscc() -> Path | None:
    hit = shutil.which('ISCC.exe') or shutil.which('ISCC')
    if hit:
        return Path(hit)
    local_app_data = os.environ.get('LOCALAPPDATA', '')
    candidates = [
        Path(local_app_data) / 'Programs/Inno Setup 6/ISCC.exe' if local_app_data else None,
        Path(r'C:\Program Files (x86)\Inno Setup 6\ISCC.exe'),
        Path(r'C:\Program Files\Inno Setup 6\ISCC.exe'),
    ]
    for path in candidates:
        if path and path.is_file():
            return path
    return None


def verify_dir(unpacked: Path, args, *, wordbooks=False, installed=False):
    flags = ['-E', '-s', '-B', '-X', 'utf8']
    cmd = [unpacked / 'runtime/python.exe', *flags, HERE / 'probe.py']
    if args.audio:
        cmd.append('--audio')
    if args.desktop:
        cmd.append('--desktop')
    if wordbooks:
        cmd.append('--wordbooks')
    env = None
    temp_local = None
    try:
        if installed:
            cmd.append('--installed')
            temp_local = tempfile.TemporaryDirectory(prefix='engel localappdata ')
            env = {**os.environ, 'LOCALAPPDATA': temp_local.name}
        subprocess.run(cmd, cwd=unpacked, env=env, check=True, timeout=120)
    finally:
        if temp_local is not None:
            temp_local.cleanup()


def verify(candidate, args, *, wordbooks=False, installed=False):
    # Never run inside the project, in a previous extraction, or in the archive itself.
    with tempfile.TemporaryDirectory(prefix='engel probe ') as work:
        with ZipFile(candidate) as archive:
            archive.extractall(work)  # new, locally generated allow-listed entries only
        verify_dir(Path(work) / TOP, args, wordbooks=wordbooks, installed=installed)


def build_installer(dist: Path, args, version: str) -> tuple[Path, str]:
    iscc = find_iscc()
    if iscc is None:
        raise RuntimeError('Inno Setup 6 (ISCC.exe) not found. Install JRSoftware.InnoSetup first.')
    output = dist / 'Engel-Setup-x64.exe'
    marker = json.dumps({'mode': 'installed', 'version': version}, indent=2).encode('utf-8') + b'\n'
    # Stage outside the project checkout so CLR/WebView2 probing matches real installations.
    with tempfile.TemporaryDirectory(prefix='engel-setup-') as staging:
        stage_root = Path(staging) / TOP
        out_dir = Path(staging) / 'out'
        out_dir.mkdir()
        collect(False, bundle_wordbooks=True, extra_files=[('install_mode.json', marker)], dest_dir=stage_root)
        verify_dir(stage_root, args, wordbooks=True, installed=True)
        # Ensure probing never wrote anything into the program stage directory
        if (stage_root / 'data').exists():
            raise RuntimeError('Installed-mode probe unexpectedly wrote data/ inside program directory')
        cmd = [
            str(iscc),
            f'/DAppVersion={version}',
            f'/DSourceRoot={ROOT}',
            f'/DStageDir={stage_root}',
            f'/DOutputDir={out_dir}',
            str(HERE / 'installer.iss'),
        ]
        subprocess.run(cmd, check=True, timeout=300)
        built = out_dir / 'Engel-Setup-x64.exe'
        if not built.is_file():
            raise RuntimeError('ISCC finished without producing Engel-Setup-x64.exe')
        with built.open('rb') as src:
            digest = hashlib.file_digest(src, 'sha256').hexdigest()
        tmp_dest = dist / f'.{output.name}.partial'
        try:
            shutil.copy2(built, tmp_dest)
            os.replace(tmp_dest, output)
        finally:
            tmp_dest.unlink(missing_ok=True)
    print(f'{output} ({output.stat().st_size / 2**20:.1f} MiB)\nSHA256 {digest}', flush=True)
    return output, digest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--audio', action='store_true', help='Private use ONLY: include local voices and engines')
    parser.add_argument('--bundle-wordbooks', action='store_true', help='Include verified official wordbooks/ in portable ZIP')
    parser.add_argument('--wordbooks-zip', action='store_true', help='Build dist/Engel-Wordbooks.zip')
    parser.add_argument('--installer', action='store_true', help='Build dist/Engel-Setup-x64.exe via Inno Setup 6')
    parser.add_argument('--release', action='store_true', help='Build Portable ZIP, Wordbooks ZIP, Setup EXE, and SHA256SUMS.txt')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--check', action='store_true', help='Validate inputs only; do not write or launch')
    mode.add_argument('--verify-only', action='store_true', help='Build and probe a temporary ZIP without publishing')
    parser.add_argument('--desktop', action='store_true', help='Also verify .NET/WebView2 bindings at build time')
    args = parser.parse_args()
    if args.check and args.desktop:
        parser.error('--desktop requires a build or --verify-only')
    if args.audio and (args.release or args.installer):
        parser.error('--audio cannot be combined with --release or --installer (public builds exclude GPL voice components)')
    if (sys.version_info[:2] != (3, 12) or sys.implementation.name != 'cpython'
            or sysconfig.get_platform() != 'win-amd64' or Path(sys.prefix).resolve() != VENV or BASE == VENV):
        raise RuntimeError('Use build_portable.bat with a CPython 3.12 x64 virtual environment; see RUNTIME.md')
    if args.audio:
        print('PRIVATE USE ONLY. Redistribution rights for speech engines and voices are NOT cleared.', flush=True)
    if args.check:
        collect(args.audio, bundle_wordbooks=args.bundle_wordbooks or args.release)
        return
    dist = ROOT / 'dist'
    if not args.verify_only:
        if dist.resolve() != dist:
            raise ValueError('dist must not be a junction or symlink')
        dist.mkdir(exist_ok=True)
    version = _app_version()
    if args.release:
        checksums = []
        portable_out = dist / f'{TOP}-Portable-x64.zip'
        with tempfile.TemporaryDirectory(dir=dist, prefix='engel-build-') as staging:
            candidate = Path(staging) / portable_out.name
            with ZipFile(candidate, 'x', ZIP_DEFLATED, compresslevel=5) as archive:
                collect(False, archive, bundle_wordbooks=True)
            verify(candidate, args, wordbooks=True)
            with candidate.open('rb') as src:
                p_digest = hashlib.file_digest(src, 'sha256').hexdigest()
            os.replace(candidate, portable_out)
        print(f'{portable_out} ({portable_out.stat().st_size / 2**20:.1f} MiB)\nSHA256 {p_digest}', flush=True)
        checksums.append(f'{p_digest}  {portable_out.name}')

        wb_out = dist / f'{TOP}-Wordbooks.zip'
        wb_digest = build_wordbooks_zip(wb_out)
        checksums.append(f'{wb_digest}  {wb_out.name}')

        setup_out, s_digest = build_installer(dist, args, version)
        checksums.append(f'{s_digest}  {setup_out.name}')

        sums_path = dist / 'SHA256SUMS.txt'
        sums_path.write_text('\n'.join(checksums) + '\n', encoding='utf-8', newline='\n')
        print(f'Wrote {sums_path}', flush=True)
        return
    if args.wordbooks_zip:
        build_wordbooks_zip(dist / f'{TOP}-Wordbooks.zip')
        return
    if args.installer:
        build_installer(dist, args, version)
        return
    suffix = '-audio-private' if args.audio else ('-Portable-x64' if args.bundle_wordbooks else '')
    output = dist / (f'{TOP}{suffix}.zip' if args.bundle_wordbooks and not args.audio else f'{TOP}-win-x64{suffix}.zip')
    with tempfile.TemporaryDirectory(dir=None if args.verify_only else dist, prefix='engel-build-') as staging:
        candidate = Path(staging) / output.name
        with ZipFile(candidate, 'x', ZIP_DEFLATED, compresslevel=5) as archive:
            collect(args.audio, archive, bundle_wordbooks=args.bundle_wordbooks)
        verify(candidate, args, wordbooks=args.bundle_wordbooks)
        if args.verify_only:
            print('Temporary ZIP verified; no release archive written.')
            return
        with candidate.open('rb') as src:
            digest = hashlib.file_digest(src, 'sha256').hexdigest()
        os.replace(candidate, output)  # do not replace a previous ZIP on validation failure
    print(f'{output} ({output.stat().st_size / 2**20:.1f} MiB)\nSHA256 {digest}')


if __name__ == '__main__':
    main()
