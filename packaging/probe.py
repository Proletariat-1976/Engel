"""Runs only in a fresh extraction, under the relocated interpreter."""

import os
import sys
import wave
from importlib.util import find_spec
from pathlib import Path

root = Path.cwd().resolve()
if not sys.flags.isolated or not all(Path(p).resolve().is_relative_to(root) for p in sys.path):
    raise RuntimeError(f"Python path escaped the portable directory: {sys.path}")
if (root / 'data/user').exists() or (root / 'data/lexicons').exists():
    raise RuntimeError('Refusing to probe an existing profile')

import httpx
import webview
from app.main import start_background_server
from app.paths import BASE_DIR, DATA_DIR, RUNTIME_MODE, USER_DB_PATH, WORDBOOKS_DIR

installed_mode = '--installed' in sys.argv
wordbooks_mode = '--wordbooks' in sys.argv
if installed_mode:
    local_app = Path(os.environ['LOCALAPPDATA']).resolve()
    if RUNTIME_MODE != 'installed' or not DATA_DIR.resolve().is_relative_to(local_app):
        raise RuntimeError(f'Expected installed mode under {local_app}, got {RUNTIME_MODE}: {DATA_DIR}')
    if USER_DB_PATH.resolve().is_relative_to(root):
        raise RuntimeError('Installed profile unexpectedly located inside program directory')
else:
    if BASE_DIR.resolve() != root or not USER_DB_PATH.resolve().is_relative_to(root):
        raise RuntimeError('Unexpected profile location')
if wordbooks_mode and WORDBOOKS_DIR.resolve() != (root / 'wordbooks').resolve():
    raise RuntimeError(f'Unexpected wordbooks directory: {WORDBOOKS_DIR}')
audio_build = '--audio' in sys.argv
voice_dir = root / 'runtime/voice'
if voice_dir.is_dir() != audio_build or (root / 'data/models').exists() != audio_build:
    raise RuntimeError('Unexpected voice files or missing models for this edition')
for package in ('app.llm', 'pip', 'pytest', 'pygments', 'pluggy', 'piper_tts', 'edge_tts'):
    if find_spec(package) is not None:
        raise RuntimeError(f'Unexpected package: {package}')
for package in ('kokoro_onnx', 'numpy', 'onnxruntime', 'phonemizer', 'espeakng_loader'):
    spec = find_spec(package)
    if audio_build:
        if not spec or not spec.origin or not Path(spec.origin).resolve().is_relative_to(voice_dir):
            raise RuntimeError(f'Missing or misplaced voice component: {package}')
    elif spec:
        raise RuntimeError(f'Unexpected voice component in the light edition: {package}')

if '--desktop' in sys.argv:
    # Import the requested backend directly: winforms may fall back to IE and
    # update its registry settings on hosts without a WebView2 runtime.
    import ctypes
    from webview.platforms import edgechromium
    from webview.util import interop_dll_path

    loader = ctypes.WinDLL(str(Path(interop_dll_path('win-x64')) / 'WebView2Loader.dll'))
    version = ctypes.c_wchar_p()
    hr = loader.GetAvailableCoreWebView2BrowserVersionString(None, ctypes.byref(version))
    if hr != 0 or not version.value:
        raise RuntimeError('Microsoft Edge WebView2 Runtime or .NET Framework unavailable')
    print(f'WebView2 {version.value} and .NET bindings OK (no GUI opened)')
    ctypes.windll.ole32.CoTaskMemFree(version)

url, token, server, thread, _ = start_background_server()
try:
    with httpx.Client(base_url=url, trust_env=False, timeout=10) as client:
        client.get('/').raise_for_status()
        client.get('/api/health').raise_for_status()
        headers = {'X-Engel-Token': token}
        if client.get('/api/profiles', headers=headers).raise_for_status().json()['current'] != 'experiment':
            raise RuntimeError('Refusing to probe a non-experiment profile')
        index = client.get('/api/roots?status=active&limit=1', headers=headers).raise_for_status().json()
        if (root/'data/root_index.json.gz').exists() != audio_build or index['total'] != (396 if audio_build else 0):
            raise RuntimeError('Unexpected root index for this edition')
        if not (root/'词根索引制备方案.md').is_file():
            raise RuntimeError('Missing root authoring guide')
        status = client.get('/api/audio/status', headers=headers).raise_for_status().json()
        if status['capabilities']['kokoro'] != audio_build:
            raise RuntimeError(f'Unexpected Kokoro availability: {status["capabilities"]}')
        if wordbooks_mode:
            official = client.get('/api/wordbooks/official', headers=headers).raise_for_status().json()
            if official.get('errors') or len(official.get('books') or []) != 9:
                raise RuntimeError(f'Unexpected official wordbooks catalog: {official}')
            if not all(b.get('file_ok') for b in official['books']):
                raise RuntimeError('One or more official wordbook files failed verification')
            onboard = client.get('/api/onboarding/state', headers=headers).raise_for_status().json()
            if onboard.get('state') != 'fresh' or not onboard.get('needs_onboarding'):
                raise RuntimeError(f'Unexpected fresh onboarding state: {onboard}')
        data = client.get('/api/profiles/backup',headers=headers).raise_for_status().content
        restored = client.post('/api/profiles/restore',params={'name':'迁移检查','kind':'experiment'},headers=headers,
                               content=data).raise_for_status().json()
        assert not restored['active'] and restored['id']!='experiment'
    if not USER_DB_PATH.is_file():
        raise RuntimeError('New profile not created')
    if installed_mode and (root / 'data').exists():
        raise RuntimeError('Installed mode wrote data/ inside program directory')
    print('Relocated Python, fresh database, frontend and loopback API OK')
finally:
    server.should_exit = True
    thread.join(timeout=5)

if audio_build:
    from app.audio.manager import AudioManager

    audio = AudioManager()
    for lang, text in [('en', 'As it were, the decision was tacit.'),
                       ('de', 'Die Apotheke – wie erwartet – war noch geöffnet.')]:
        result = audio.synthesize_local_kokoro(lang, text)
        if not result or not result[0].resolve().is_relative_to(root / 'data/cache/audio'):
            raise RuntimeError(f'Offline audio failed: {lang}')
        with wave.open(str(result[0]), 'rb') as wav:
            if (wav.getnchannels(), wav.getsampwidth(), wav.getframerate()) != (1, 2, 24000) or wav.getnframes() < 12000:
                raise RuntimeError(f'Invalid Kokoro WAV: {lang}')
        if not audio.prepare_audio(lang, text)['cached']:
            raise RuntimeError(f'Kokoro cache miss after synthesis: {lang}')
    print('Offline Kokoro EN/DE synthesis, PCM WAV and cache lookup OK')
