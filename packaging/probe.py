"""Runs only in a fresh extraction, under the relocated interpreter."""

import re
import sys
from importlib.util import find_spec
from pathlib import Path

root = Path.cwd().resolve()
if not sys.flags.isolated or not all(Path(p).resolve().is_relative_to(root) for p in sys.path):
    raise RuntimeError(f"Python path escaped the portable directory: {sys.path}")
if (root / 'data').exists():
    raise RuntimeError('Unexpected data directory in new extraction')

import httpx
import webview
from app.main import start_background_server
from app.paths import BASE_DIR, USER_DB_PATH

if BASE_DIR.resolve() != root or not USER_DB_PATH.resolve().is_relative_to(root):
    raise RuntimeError('Unexpected profile location')
for package in ('app.llm', 'pip', 'pytest', 'pygments', 'pluggy'):
    if find_spec(package) is not None:
        raise RuntimeError(f'Unexpected package: {package}')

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
        index = client.get('/').raise_for_status().text
        for path in re.findall(r'(?:href|src)="(/(?:css|js)/[^"?]+)', index):
            client.get(path).raise_for_status()
        for module in (root / 'frontend/js').glob('*.js'):
            for dep in re.findall(r'''\bfrom\s+['"](\./[^'"]+\.js)['"]''', module.read_text('utf-8')):
                if not (module.parent / dep).is_file():
                    raise RuntimeError(f'Missing import {dep} in {module.name}')
        client.get('/api/health').raise_for_status()
        headers = {'X-Engel-Token': token}
        entries = client.get('/api/entries', headers=headers).raise_for_status().json()
        if entries['total'] != 0 or entries['items']:
            raise RuntimeError('Expected an empty library')
        assert client.get('/api/health').json()['version'] == '1.1.1'
        assert not client.get('/api/roots', headers=headers).raise_for_status().json()['total']
        data = client.get('/api/profiles/backup', headers=headers).raise_for_status().content
        restored = client.post('/api/profiles/restore', params={'name': '迁移检查'}, headers=headers,
                               content=data).raise_for_status().json()
        if restored['active'] or restored['id'] == 'experiment':
            raise RuntimeError('Backup was not restored as a separate profile')
    if not USER_DB_PATH.is_file():
        raise RuntimeError('New profile not created')
    print('Relocated Python, empty library, frontend, loopback API and profile restore OK')
finally:
    server.should_exit = True
    thread.join(timeout=5)
