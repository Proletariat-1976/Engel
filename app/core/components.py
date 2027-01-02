"""Lightweight unified extension component manager for Engel 1.2.0.

Covers official direct downloads with HTTP Range resume, strict SHA-256 pinning,
local file reuse, safe wheel/model extraction, shared dependency ref-counting,
and real offline self-tests. Never modifies AppSettings voice engine preferences.
"""
from __future__ import annotations

import array
import hashlib
import json
import logging
import os
import shutil
import ssl
import stat
import tempfile
import threading
import uuid
import wave
from dataclasses import dataclass
from importlib.util import find_spec
from pathlib import Path
from typing import Any, BinaryIO
from zipfile import BadZipFile, ZipFile

import httpx

from app.audio import kokoro
from app.audio.kokoro_worker import get_shared_worker, shutdown_all_workers
from app.core import offline_translation
from app.core.extensions import (
    DEFAULT_ECDICT_LICENSE,
    DEFAULT_ECDICT_NAME,
    DEFAULT_ECDICT_VERSION,
    DEFAULT_WIKDICT_LICENSE,
    DEFAULT_WIKDICT_NAME,
    DEFAULT_WIKDICT_VERSION,
    Extensions,
)
from app.core.models import AppSettings

logger = logging.getLogger(__name__)

_ARGOS_PARTS = (
    'README.md',
    'metadata.json',
    'sentencepiece.model',
    'model/config.json',
    'model/shared_vocabulary.json',
    'model/model.bin',
)
_KOKORO_PACKAGES = ('kokoro_onnx', 'numpy', 'onnxruntime', 'phonemizer', 'espeakng_loader')
_TRANSLATION_PACKAGES = ('ctranslate2', 'sentencepiece')
_MAX_UPLOAD_BYTES = 512 * 1024 * 1024


@dataclass(frozen=True)
class AssetSpec:
    filename: str
    url: str
    sha256: str
    size: int = 0
    source_label: str = ''


@dataclass(frozen=True)
class ComponentSpec:
    id: str
    category: str  # 'runtime' | 'voice' | 'dictionary' | 'translation'
    user_facing: bool
    name: str
    version: str
    description: str
    purpose: str
    license_summary: str
    license_warning: str
    depends_on: tuple[str, ...]
    assets: tuple[AssetSpec, ...]


def _build_registry() -> dict[str, ComponentSpec]:
    kokoro_en_assets = tuple(
        AssetSpec(
            filename=fname,
            url=url,
            sha256=digest,
            size=0,
            source_label='GitHub Releases (thewh1teagle/kokoro-onnx)',
        )
        for fname, (url, digest) in kokoro.ASSETS['en'].items()
    )
    kokoro_de_assets = tuple(
        AssetSpec(
            filename=fname,
            url=url,
            sha256=digest,
            size=0,
            source_label='Hugging Face (Godelaune/Kokoro-82M-ONNX-German-Martin)',
        )
        for fname, (url, digest) in kokoro.ASSETS['de'].items()
    )
    items = (
        ComponentSpec(
            id='kokoro_runtime',
            category='runtime',
            user_facing=False,
            name='Kokoro 共享运行依赖',
            version='0.6.1',
            description='英德 Kokoro 语音共用的独立运行依赖（解包至 components/kokoro/，无虚拟环境硬编码路径）。',
            purpose='提供离线 ONNX 推理与 eSpeak NG 音素化能力。',
            license_summary='kokoro-onnx (MIT)、onnxruntime (MIT)、numpy (BSD)、phonemizer (GPL-3.0-or-later)、eSpeak NG (GPL-3.0-or-later)',
            license_warning='包含 GPL-3.0-or-later 组件，仅由用户从官方 PyPI 按需直链获取，不随公开安装包捆绑。',
            depends_on=(),
            assets=(
                AssetSpec('attrs-26.1.0-py3-none-any.whl', 'https://files.pythonhosted.org/packages/64/b4/17d4b0b2a2dc85a6df63d1157e028ed19f90d4cd97c36717afef2bc2f395/attrs-26.1.0-py3-none-any.whl', 'c647aa4a12dfbad9333ca4e71fe62ddc36f4e63b2d260a37a8b83d2f043ac309', 67548, 'PyPI'),
                AssetSpec('cloudpickle-3.1.3-py3-none-any.whl', 'https://files.pythonhosted.org/packages/a4/42/3b121b42b114919ffc6195a81c1c7065a465f62f46477fbdb87a07699e51/cloudpickle-3.1.3-py3-none-any.whl', '1654f4f18e416447210a63c5c25a135d65a292156aa5fa519dfa4baf7726dddb', 22399, 'PyPI'),
                AssetSpec('dlinfo-2.0.0-py3-none-any.whl', 'https://files.pythonhosted.org/packages/da/90/022c79d6e5e6f843268c10b84d4a021ee3afba0621d3c176d3ff2024bfc8/dlinfo-2.0.0-py3-none-any.whl', 'b32cc18e3ea67c0ca9ca409e5b41eed863bd1363dbc9dd3de90fedf11b61e7bc', 3654, 'PyPI'),
                AssetSpec('espeakng_loader-0.2.4-py3-none-win_amd64.whl', 'https://files.pythonhosted.org/packages/9d/ed/a3d872fbad4f3a3f3db0e8c31768ab14e77cd77306de16b8b20b1e1df7ea/espeakng_loader-0.2.4-py3-none-win_amd64.whl', '41f1e08ac9deda2efd1ea9de0b81dab9f5ae3c4b24284f76533d0a7b1dd7abd7', 9437292, 'PyPI'),
                AssetSpec('flatbuffers-26.12.11-py3-none-any.whl', 'https://files.pythonhosted.org/packages/e6/7f/bcc7654037a71c703a330be75a85a76b0b548c8d0edbfe092a662d268724/flatbuffers-26.12.11-py3-none-any.whl', 'd66fbef33012bcb895eed8254f91ced8c3d5ef4ed6019ae3fe96195edd53e6b3', 30962, 'PyPI'),
                AssetSpec('joblib-1.6.0-py3-none-any.whl', 'https://files.pythonhosted.org/packages/18/53/84099323c2ec4be98d935f63c033ac4151ee83836ca1050ede3b3aadf155/joblib-1.6.0-py3-none-any.whl', '3dbbf9f6e4b592a2357b854608e980fe6390d131d7a82f011a377ef2ebef7aba', 306115, 'PyPI'),
                AssetSpec('kokoro_onnx-0.6.1-py3-none-any.whl', 'https://files.pythonhosted.org/packages/60/e1/a27e5a70a525a5ee1fd5357596f07b724d02ff317f134e86cb6e3d9db968/kokoro_onnx-0.6.1-py3-none-any.whl', '50c8de4950d601df41428ee5462a48c8a78bef441bf671f2492e070ef44d8a32', 26084, 'PyPI'),
                AssetSpec('numpy-2.5.5-cp312-cp312-win_amd64.whl', 'https://files.pythonhosted.org/packages/d1/71/b1ce51834c21020d189332979d38ba7350eb6cd7ca8c8ec424a663b0ca6f/numpy-2.5.5-cp312-cp312-win_amd64.whl', '919eb420662b0b4ba34889df503f3d5329775b0c1d5f7e5f5af4fba8315b1e30', 12580189, 'PyPI'),
                AssetSpec('onnxruntime-1.32.0-cp312-cp312-win_amd64.whl', 'https://files.pythonhosted.org/packages/a9/3e/27039badc39a1b01628b6b40b1ff1bf4a886e6dfb2f311c483606b7c86f7/onnxruntime-1.32.0-cp312-cp312-win_amd64.whl', 'efe7456952c243a05a53d5b8732953625144642c2f3989094277f6217f0c0c40', 16698767, 'PyPI'),
                AssetSpec('packaging-26.4-py3-none-any.whl', 'https://files.pythonhosted.org/packages/ba/7b/5504f91c9c2733f693d7759e50ede5d27119d4da7e5836c46d3b5ff81d56/packaging-26.4-py3-none-any.whl', '81383611a09c1bc0b08b76e0fd5829d7c6824c65b27a6aee339da133f4233ea2', 140049, 'PyPI'),
                AssetSpec('phonemizer-3.6.0-py3-none-any.whl', 'https://files.pythonhosted.org/packages/9b/70/681cea1684270c8d70b4e0fd7f17aaeb4e97fa9fc17b7bc2a6dee6a74e96/phonemizer-3.6.0-py3-none-any.whl', 'efb0703d3204f334756cafc9c97390c588446469c69214af4092836ca128cbab', 125087, 'PyPI'),
                AssetSpec('protobuf-7.37.0-cp310-abi3-win_amd64.whl', 'https://files.pythonhosted.org/packages/2d/4f/8f5e5c666de369b3eb8d4db6419425c7bbc7dd1ff8cddad21b0030960772/protobuf-7.37.0-cp310-abi3-win_amd64.whl', 'ede61b5c93df06bbb412067ea5b07cd150e1eddafe368a4434186947a4ae4522', 473735, 'PyPI'),
            ),
        ),
        ComponentSpec(
            id='kokoro_en',
            category='voice',
            user_facing=True,
            name='Kokoro 英语高清语音',
            version='v1.0',
            description='提供 28 种英美音高清离线朗读声线。与德语语音共用引擎依赖。',
            purpose='离线合成英语单词与例句语音，不上传学习文本。',
            license_summary='模型与声线适用 Kokoro v1.0 上游条款；共享引擎含 phonemizer / eSpeak NG（GPL-3.0-or-later）。',
            license_warning='共享引擎含 GPL-3.0-or-later 组件；模型、训练语料及声音权利独立于 Engel 本身许可。',
            depends_on=('kokoro_runtime',),
            assets=kokoro_en_assets,
        ),
        ComponentSpec(
            id='kokoro_de',
            category='voice',
            user_facing=True,
            name='Kokoro 德语高清语音（Martin）',
            version='martin',
            description='提供 Martin 德语男声离线朗读。与英语语音共用引擎依赖。',
            purpose='离线合成德语单词与例句语音，不上传学习文本。',
            license_summary='模型来自 Godelaune/Kokoro-82M-ONNX-German-Martin；共享引擎含 phonemizer / eSpeak NG（GPL-3.0-or-later）。',
            license_warning='共享引擎含 GPL-3.0-or-later 组件；请勿将已安装模型或依赖与 Engel 重新打包外发。',
            depends_on=('kokoro_runtime',),
            assets=kokoro_de_assets,
        ),
        ComponentSpec(
            id='dict_ecdict',
            category='dictionary',
            user_facing=True,
            name='ECDICT 英汉离线词典',
            version=DEFAULT_ECDICT_VERSION,
            description='约 77 万条英汉词条（含音标与英英释义），下载 62.9 MiB 原始 CSV 后流式导入当前档案。',
            purpose='阅读划词查词与批量录入释义参考，不会自动加入每日训练队列。',
            license_summary=DEFAULT_ECDICT_LICENSE,
            license_warning='',
            depends_on=(),
            assets=(
                AssetSpec(
                    filename='ecdict.csv',
                    url='https://raw.githubusercontent.com/skywind3000/ECDICT/39cfb9672c0906b63569e0453c2e6abfb9ab182a/ecdict.csv',
                    sha256='d1ecbdf9ee2b920afb6f430ca6b6bb9f559588cf0dff86e04bd255f9390843cc',
                    size=66009548,
                    source_label='GitHub (skywind3000/ECDICT)',
                ),
            ),
        ),
        ComponentSpec(
            id='dict_wikdict_de',
            category='dictionary',
            user_facing=True,
            name='WikDict 德汉离线词典（精简版）',
            version=DEFAULT_WIKDICT_VERSION,
            description='直接读取 sqlite/2 精简库（合计 17.2 MiB，含德汉直译与汉德反查共 32,984 条），无需手工 convert.py。',
            purpose='德语划词查词参考，不会自动加入每日训练队列。',
            license_summary=DEFAULT_WIKDICT_LICENSE + '（含汉德反查）',
            license_warning='保留 Wiktionary / WikDict 署名与 CC BY-SA 4.0 同许可义务。',
            depends_on=(),
            assets=(
                AssetSpec(
                    filename='de-zh.sqlite3',
                    url='https://download.wikdict.com/dictionaries/sqlite/2/de-zh.sqlite3',
                    sha256='3b1cb1fca9c44506fa28fa7a48de6ae37cb53e76b5dd2cf42511dbded2e83cf9',
                    size=5660672,
                    source_label='WikDict 官方下载站 (sqlite/2)',
                ),
                AssetSpec(
                    filename='zh-de.sqlite3',
                    url='https://download.wikdict.com/dictionaries/sqlite/2/zh-de.sqlite3',
                    sha256='53d92326af0977fe6cf18070199bf8a037e413add70f63e8382fce4d71738bb4',
                    size=12398592,
                    source_label='WikDict 官方下载站 (sqlite/2)',
                ),
            ),
        ),
        ComponentSpec(
            id='translation_runtime',
            category='runtime',
            user_facing=False,
            name='Argos 离线翻译运行依赖',
            version='4.9.5 / 0.2.3',
            description='英译中与德译中模型共用的独立 CPU 推理依赖（解包至 components/translation/，无需安装 uv）。',
            purpose='提供 ctranslate2 与 sentencepiece 本地短语翻译能力。',
            license_summary='ctranslate2 (MIT)、sentencepiece (Apache-2.0)、numpy (BSD)、pyyaml (MIT)',
            license_warning='',
            depends_on=(),
            assets=(
                AssetSpec('ctranslate2-4.9.5-cp312-cp312-win_amd64.whl', 'https://files.pythonhosted.org/packages/43/41/6de68c7fa81a76d9807dd548d3fea8f62d42fe2158adbb3886e427ffd72a/ctranslate2-4.9.5-cp312-cp312-win_amd64.whl', '606b3b1cfe5a7ed4c67c1075f1d1ee64e7d0fb4827b290da855bd12941ceba30', 24416072, 'PyPI'),
                AssetSpec('numpy-2.5.5-cp312-cp312-win_amd64.whl', 'https://files.pythonhosted.org/packages/d1/71/b1ce51834c21020d189332979d38ba7350eb6cd7ca8c8ec424a663b0ca6f/numpy-2.5.5-cp312-cp312-win_amd64.whl', '919eb420662b0b4ba34889df503f3d5329775b0c1d5f7e5f5af4fba8315b1e30', 12580189, 'PyPI'),
                AssetSpec('pyyaml-6.0.5-cp312-cp312-win_amd64.whl', 'https://files.pythonhosted.org/packages/53/e8/1f393fa258c0f26d284e8d511b928106754871d2b62a1bb3365aaf220540/pyyaml-6.0.5-cp312-cp312-win_amd64.whl', 'f570b8a68c24563f835c398a63114daabc93edac6d96500018bf944ebe6b3e17', 154977, 'PyPI'),
                AssetSpec('sentencepiece-0.2.3-cp312-cp312-win_amd64.whl', 'https://files.pythonhosted.org/packages/b5/78/47be22c27976afed9f88cb9bcdb225abb37991c1ff442a9234e64e7a3d23/sentencepiece-0.2.3-cp312-cp312-win_amd64.whl', '972af959c63cde446210a8935524806820c253afa4b0a97d83c206b857085f44', 1655435, 'PyPI'),
            ),
        ),
        ComponentSpec(
            id='argos_en',
            category='translation',
            user_facing=True,
            name='Argos 英译中离线模型',
            version='1.9',
            description='词卡与词典均未命中时，在本地将 1–3 个英文词译为中文。德译中也依赖此中转模型。',
            purpose='离线英汉划词兜底翻译。',
            license_summary='OPUS-MT (Jörg Tiedemann, Santhosh Thottingal, 2020) · CC BY 4.0',
            license_warning='',
            depends_on=('translation_runtime',),
            assets=(
                AssetSpec(
                    filename='translate-en_zh-1_9.argosmodel',
                    url='https://argos-net.com/v1/translate-en_zh-1_9.argosmodel',
                    sha256='433e7c4f034d87fbe2353161e05f18646d7999452f801a4e1f0378522b9850ab',
                    size=0,
                    source_label='Argos Open Tech (argos-net.com)',
                ),
            ),
        ),
        ComponentSpec(
            id='argos_de',
            category='translation',
            user_facing=True,
            name='Argos 德译中离线模型',
            version='1.3',
            description='通过德→英→中两步在本地翻译德语短语（自动依赖并保留英译中模型）。',
            purpose='离线德汉划词兜底翻译。',
            license_summary='Argos translate-de_en-1_3（需搭配英译中模型）。',
            license_warning='德译英模型包说明未明确再分发许可，仅由用户自行从上游获取，不随公开安装包捆绑。',
            depends_on=('translation_runtime', 'argos_en'),
            assets=(
                AssetSpec(
                    filename='translate-de_en-1_3.argosmodel',
                    url='https://argos-net.com/v1/translate-de_en-1_3.argosmodel',
                    sha256='becc2b0011f8249fcb89be9ecb75ba0d876b1fab93c28ee6ff0420936897d637',
                    size=0,
                    source_label='Argos Open Tech (argos-net.com)',
                ),
            ),
        ),
    )
    return {item.id: item for item in items}


COMPONENTS: dict[str, ComponentSpec] = _build_registry()


def _sha256_file(path: Path) -> str:
    with path.open('rb') as fh:
        return hashlib.file_digest(fh, 'sha256').hexdigest()


def _dir_bytes(path: Path) -> int:
    if not path.exists():
        return 0
    if path.is_file():
        try:
            return int(path.stat().st_size)
        except OSError:
            return 0
    total = 0
    for child in path.rglob('*'):
        if child.is_file():
            try:
                total += int(child.stat().st_size)
            except OSError:
                continue
    return total


def _is_safe_zip_member(name: str) -> bool:
    if not name or '\0' in name or '\\' in name or name.startswith('/'):
        return False
    parts = Path(name).parts
    if any(p in ('..', '') or ':' in p for p in parts):
        return False
    if len(parts) >= 2 and parts[0].endswith('.data') and parts[1] == 'scripts':
        return False
    return True


def _replace_directory_atomic(staging: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    backup = target.parent / f'.backup-{target.name}-{uuid.uuid4().hex}'
    had_old = target.exists()
    if had_old:
        target.rename(backup)
    try:
        staging.rename(target)
    except BaseException:
        if had_old and backup.exists() and not target.exists():
            backup.rename(target)
        raise
    else:
        if backup.exists():
            shutil.rmtree(backup, ignore_errors=True)


def _extract_wheels(wheel_paths: list[Path], target_dir: Path) -> None:
    """Safely extract wheels into an isolated directory without executing code or .venv paths."""
    target_dir.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix='.staging-', dir=target_dir.parent))
    try:
        for wheel in wheel_paths:
            try:
                with ZipFile(wheel) as zf:
                    for info in zf.infolist():
                        mode = info.external_attr >> 16
                        if stat.S_ISLNK(mode):
                            raise ValueError(f'扩展包包含不安全的符号链接：{info.filename}')
                        if info.is_dir():
                            continue
                        if not _is_safe_zip_member(info.filename):
                            raise ValueError(f'扩展包包含非法路径：{info.filename}')
                        dest = (staging / info.filename).resolve()
                        if not dest.is_relative_to(staging.resolve()):
                            raise ValueError(f'扩展包路径越界：{info.filename}')
                        dest.parent.mkdir(parents=True, exist_ok=True)
                        with zf.open(info) as src, dest.open('wb') as out:
                            shutil.copyfileobj(src, out)
            except BadZipFile as exc:
                raise ValueError(f'无效的 wheel 压缩包：{wheel.name}') from exc
        _replace_directory_atomic(staging, target_dir)
    except BaseException:
        if staging.exists():
            shutil.rmtree(staging, ignore_errors=True)
        raise


def _extract_argos_model(archive_path: Path, model_name: str, models_dir: Path) -> None:
    models_dir.mkdir(parents=True, exist_ok=True)
    target = models_dir / model_name
    staging = Path(tempfile.mkdtemp(prefix='.staging-', dir=models_dir))
    try:
        try:
            with ZipFile(archive_path) as zf:
                for part in _ARGOS_PARTS:
                    member = f'{model_name}/{part}'
                    dest = (staging / part).resolve()
                    if not dest.is_relative_to(staging.resolve()):
                        raise ValueError('模型包路径越界')
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    with zf.open(member) as src, dest.open('wb') as out:
                        shutil.copyfileobj(src, out)
        except (BadZipFile, KeyError) as exc:
            raise ValueError(f'Argos 模型包损坏或缺少必要文件：{archive_path.name}') from exc
        _replace_directory_atomic(staging, target)
    except BaseException:
        if staging.exists():
            shutil.rmtree(staging, ignore_errors=True)
        raise


def _collect_dependencies(component_id: str) -> list[str]:
    ordered: list[str] = []
    visiting: set[str] = set()

    def visit(cid: str) -> None:
        if cid in ordered:
            return
        if cid in visiting:
            raise ValueError(f'循环依赖：{cid}')
        visiting.add(cid)
        for dep in COMPONENTS[cid].depends_on:
            visit(dep)
        visiting.remove(cid)
        ordered.append(cid)

    visit(component_id)
    return ordered


def _dependency_closure(roots: set[str]) -> set[str]:
    needed: set[str] = set()
    for cid in roots:
        if cid in COMPONENTS:
            needed.update(_collect_dependencies(cid))
    return needed


def _component_assets_map(component_id: str) -> dict[str, AssetSpec]:
    mapping: dict[str, AssetSpec] = {}
    for cid in _collect_dependencies(component_id):
        for asset in COMPONENTS[cid].assets:
            mapping[asset.filename] = asset
    return mapping


def _is_kokoro_site_complete(site_dir: Path) -> bool:
    if not site_dir.is_dir():
        return False
    return all((site_dir / pkg).is_dir() or (site_dir / f'{pkg}.py').is_file() for pkg in _KOKORO_PACKAGES)


def _is_translation_site_complete(site_dir: Path) -> bool:
    if not site_dir.is_dir():
        return False
    return all((site_dir / pkg).is_dir() or (site_dir / f'{pkg}.py').is_file() for pkg in _TRANSLATION_PACKAGES)


def _builtin_available(packages: tuple[str, ...]) -> bool:
    try:
        return all(find_spec(name) is not None for name in packages)
    except (ImportError, ValueError):
        return False


def _verify_wav_file(path: Path) -> bool:
    if not path.is_file() or path.stat().st_size <= 512:
        return False
    with wave.open(str(path), 'rb') as wf:
        if wf.getnchannels() != 1 or wf.getsampwidth() != 2 or wf.getframerate() != 24000:
            return False
        nframes = wf.getnframes()
        if nframes <= 0:
            return False
        samples = array.array('h')
        samples.frombytes(wf.readframes(nframes))
        return any(s != 0 for s in samples)


class ComponentManager:
    """Manages optional Engel components inside isolated runtime/data directories."""

    def __init__(
        self,
        *,
        components_dir: Path,
        models_dir: Path,
        cache_dir: Path,
        extensions: Extensions | None = None,
        extensions_path: Path | None = None,
        audio: Any = None,
    ) -> None:
        self.components_dir = Path(components_dir)
        self.models_dir = Path(models_dir)
        self.downloads_dir = Path(cache_dir) / 'downloads'
        self._extensions = extensions
        self._extensions_path = Path(extensions_path) if extensions_path is not None else None
        self.audio = audio
        self.state_path = self.components_dir / 'state.json'
        self._lock = threading.Lock()
        self._cancel = threading.Event()
        self._thread: threading.Thread | None = None
        self._job: dict[str, Any] = {
            'state': 'idle',
            'component_id': '',
            'step': '',
            'asset': '',
            'downloaded_bytes': 0,
            'total_bytes': 0,
            'error': '',
            'message': '',
        }

    @property
    def extensions(self) -> Extensions:
        if self._extensions is None:
            if self._extensions_path is None:
                raise RuntimeError('未配置扩展词典库路径')
            self._extensions = Extensions(self._extensions_path)
        return self._extensions

    def _list_dict_packs(self, lang: str) -> list[dict[str, Any]]:
        if self._extensions is not None:
            return self._extensions.list_packs(lang)
        if self._extensions_path is None or not self._extensions_path.is_file():
            return []
        return Extensions(self._extensions_path, readonly=True).list_packs(lang)

    def _load_state(self) -> dict[str, Any]:
        try:
            data = json.loads(self.state_path.read_text(encoding='utf-8'))
            if isinstance(data, dict):
                explicit = [x for x in data.get('explicit', []) if isinstance(x, str) and x in COMPONENTS]
                verified = data.get('verified', {}) if isinstance(data.get('verified'), dict) else {}
                return {'explicit': sorted(set(explicit)), 'verified': verified}
        except (OSError, ValueError):
            pass
        return {'explicit': [], 'verified': {}}

    def _save_state(self, state: dict[str, Any]) -> None:
        self.components_dir.mkdir(parents=True, exist_ok=True)
        tmp = self.state_path.with_suffix('.tmp')
        tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding='utf-8')
        tmp.replace(self.state_path)

    def _update_job(self, **changes: Any) -> None:
        with self._lock:
            self._job.update(changes)

    def get_job(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._job)

    def cancel_job(self) -> dict[str, Any]:
        with self._lock:
            self._cancel.set()
            if self._job['state'] == 'running':
                self._job['step'] = '正在取消并保留断点…'
            return dict(self._job)

    def _is_installed(self, cid: str) -> tuple[bool, str]:
        if cid == 'kokoro_runtime':
            if _is_kokoro_site_complete(self.components_dir / 'kokoro'):
                return True, 'component'
            if _builtin_available(_KOKORO_PACKAGES):
                return True, 'builtin'
            return False, 'missing'
        if cid == 'translation_runtime':
            if _is_translation_site_complete(self.components_dir / 'translation'):
                return True, 'component'
            if _builtin_available(_TRANSLATION_PACKAGES):
                return True, 'builtin'
            return False, 'missing'
        if cid in ('kokoro_en', 'kokoro_de'):
            lang = 'en' if cid == 'kokoro_en' else 'de'
            try:
                ok = all(
                    kokoro.verified(p, kokoro.ASSETS[lang][p.name][1])
                    for p in kokoro.model_paths(self.models_dir, lang)
                )
            except OSError:
                ok = False
            return (ok, 'model' if ok else 'missing')
        if cid == 'argos_en':
            ok = offline_translation.is_model_installed(offline_translation.EN_ZH, self.models_dir)
            return (ok, 'model' if ok else 'missing')
        if cid == 'argos_de':
            ok = offline_translation.is_model_installed(offline_translation.DE_EN, self.models_dir)
            return (ok, 'model' if ok else 'missing')
        if cid == 'dict_ecdict':
            packs = self._list_dict_packs('en')
            ok = any(p['name'] == DEFAULT_ECDICT_NAME for p in packs)
            return (ok, 'dictionary' if ok else 'missing')
        if cid == 'dict_wikdict_de':
            packs = self._list_dict_packs('de')
            ok = any(p['name'] == DEFAULT_WIKDICT_NAME for p in packs)
            return (ok, 'dictionary' if ok else 'missing')
        return False, 'missing'

    def _component_disk_bytes(self, cid: str) -> int:
        if cid == 'kokoro_runtime':
            return _dir_bytes(self.components_dir / 'kokoro')
        if cid == 'translation_runtime':
            return _dir_bytes(self.components_dir / 'translation')
        if cid in ('kokoro_en', 'kokoro_de'):
            lang = 'en' if cid == 'kokoro_en' else 'de'
            return sum(_dir_bytes(p) for p in kokoro.model_paths(self.models_dir, lang))
        if cid == 'argos_en':
            return _dir_bytes(self.models_dir / offline_translation.EN_ZH)
        if cid == 'argos_de':
            return _dir_bytes(self.models_dir / offline_translation.DE_EN)
        return 0

    def _effective_explicit(self, state: dict[str, Any]) -> set[str]:
        explicit = set(state.get('explicit', []))
        # Only auto-discover pre-existing manual installs before state.json exists.
        if not self.state_path.is_file():
            for cid, spec in COMPONENTS.items():
                if spec.user_facing and self._is_installed(cid)[0]:
                    explicit.add(cid)
        return explicit

    def _local_ready_files(self, cid: str) -> list[str]:
        ready: list[str] = []
        if not self.downloads_dir.is_dir():
            return ready
        for fname, asset in _component_assets_map(cid).items():
            candidate = self.downloads_dir / fname
            if candidate.is_file() and _sha256_file(candidate) == asset.sha256:
                ready.append(fname)
        return sorted(ready)

    def list_components(self) -> dict[str, Any]:
        state = self._load_state()
        explicit = self._effective_explicit(state)
        verified = state.get('verified', {})
        items: list[dict[str, Any]] = []
        for spec in COMPONENTS.values():
            if not spec.user_facing:
                continue
            payload_installed, origin = self._is_installed(spec.id)
            other_dependents = sorted(
                other_id
                for other_id in explicit
                if other_id != spec.id and spec.id in _collect_dependencies(other_id)
            )
            chain = _collect_dependencies(spec.id)
            missing_dep_ids = [
                dep_id for dep_id in chain
                if dep_id != spec.id and not self._is_installed(dep_id)[0]
            ]
            installed = payload_installed and not missing_dep_ids
            partial = payload_installed and bool(missing_dep_ids)
            dep_info = []
            for dep_id in spec.depends_on:
                dep_spec = COMPONENTS[dep_id]
                dep_ok, dep_origin = self._is_installed(dep_id)
                dep_info.append({
                    'id': dep_id,
                    'name': dep_spec.name,
                    'installed': dep_ok,
                    'origin': dep_origin,
                })
            asset_rows = [
                {
                    'filename': a.filename,
                    'url': a.url,
                    'sha256': a.sha256,
                    'size': a.size,
                    'source_label': a.source_label,
                }
                for cid in chain
                for a in COMPONENTS[cid].assets
                if cid == spec.id or not self._is_installed(cid)[0]
            ]
            # Deduplicate shared assets like numpy when listing preview.
            seen_files: set[str] = set()
            unique_assets = []
            for row in asset_rows:
                if row['filename'] not in seen_files:
                    seen_files.add(row['filename'])
                    unique_assets.append(row)
            items.append({
                'id': spec.id,
                'category': spec.category,
                'name': spec.name,
                'version': spec.version,
                'description': spec.description,
                'purpose': spec.purpose,
                'license_summary': spec.license_summary,
                'license_warning': spec.license_warning,
                'installed': installed,
                'partial': partial,
                'missing_deps': [COMPONENTS[d].name for d in missing_dep_ids],
                'origin': origin,
                'disk_bytes': self._component_disk_bytes(spec.id),
                'disk_mb': round(self._component_disk_bytes(spec.id) / 1048576, 1),
                'depends_on': dep_info,
                'required_by': other_dependents,
                'local_ready_files': self._local_ready_files(spec.id),
                'assets': unique_assets,
                'verified': verified.get(spec.id),
            })
        return {
            'components': items,
            'downloads_dir': str(self.downloads_dir),
            'job': self.get_job(),
        }

    def accept_local_file(self, component_id: str, filename: str, stream: BinaryIO) -> dict[str, Any]:
        if component_id not in COMPONENTS:
            raise ValueError('未知的扩展组件')
        if Path(filename).name != filename or not filename or '/' in filename or '\\' in filename:
            raise ValueError('非法的文件名')
        allowed = _component_assets_map(component_id)
        asset = allowed.get(filename)
        if asset is None:
            raise ValueError(f'此组件不接受文件：{filename}')
        self.downloads_dir.mkdir(parents=True, exist_ok=True)
        dest = self.downloads_dir / filename
        part = self.downloads_dir / f'.upload-{uuid.uuid4().hex}.part'
        hasher = hashlib.sha256()
        total = 0
        try:
            with part.open('wb') as out:
                while chunk := stream.read(262144):
                    total += len(chunk)
                    if total > _MAX_UPLOAD_BYTES:
                        raise ValueError('本地文件超过 512 MiB 上限')
                    hasher.update(chunk)
                    out.write(chunk)
            digest = hasher.hexdigest()
            if digest != asset.sha256:
                raise ValueError(
                    f'SHA-256 校验失败：{filename} 实际为 {digest[:12]}…，预期为 {asset.sha256[:12]}…，已拒绝保存'
                )
            part.replace(dest)
        except BaseException:
            part.unlink(missing_ok=True)
            raise
        return {'ok': True, 'filename': filename, 'size': total, 'sha256': digest}

    def fetch_asset(
        self,
        asset: AssetSpec,
        *,
        proxy_url: str = '',
        local_dir: Path | None = None,
        client: httpx.Client | None = None,
        cancel_event: threading.Event | None = None,
    ) -> Path:
        self.downloads_dir.mkdir(parents=True, exist_ok=True)
        dest = self.downloads_dir / asset.filename
        cancel = cancel_event or self._cancel

        # 1) Reuse local file if provided or already in downloads/.
        candidates = []
        if local_dir is not None:
            candidates.append(Path(local_dir) / asset.filename)
        candidates.append(dest)
        for cand in candidates:
            if cand.is_file() and not cand.is_symlink():
                digest = _sha256_file(cand)
                if digest != asset.sha256:
                    raise ValueError(
                        f'SHA-256 校验失败：{asset.filename}（上游文件可能已变更或本地文件损坏），已停止安装'
                    )
                if cand.resolve() != dest.resolve():
                    shutil.copy2(cand, dest)
                return dest

        part = self.downloads_dir / f'{asset.filename}.part'
        owns_client = client is None
        http = client or httpx.Client(
            verify=ssl.create_default_context(),
            follow_redirects=True,
            proxy=proxy_url.strip() or None,
            timeout=httpx.Timeout(120, connect=15),
        )
        try:
            for attempt in range(2):
                offset = part.stat().st_size if part.is_file() else 0
                headers = {'Accept-Encoding': 'identity'}
                if offset > 0:
                    headers['Range'] = f'bytes={offset}-'
                self._update_job(asset=asset.filename, downloaded_bytes=offset, total_bytes=asset.size)
                with http.stream('GET', asset.url, headers=headers) as resp:
                    if resp.status_code == 416 and offset > 0 and attempt == 0:
                        part.unlink(missing_ok=True)
                        continue
                    resp.raise_for_status()
                    if resp.status_code == 206 and offset > 0:
                        mode = 'ab'
                        current = offset
                        cr = resp.headers.get('content-range', '')
                        total = int(cr.split('/')[-1]) if '/' in cr and cr.split('/')[-1].isdigit() else asset.size
                    else:
                        mode = 'wb'
                        current = 0
                        cl = resp.headers.get('content-length', '')
                        total = int(cl) if cl.isdigit() else asset.size
                    self._update_job(total_bytes=total, downloaded_bytes=current)
                    with part.open(mode) as fh:
                        for chunk in resp.iter_bytes(chunk_size=262144):
                            if cancel.is_set():
                                raise InterruptedError('已取消下载，进度已保留以便下次断点续传')
                            fh.write(chunk)
                            current += len(chunk)
                            self._update_job(downloaded_bytes=current)
                digest = _sha256_file(part)
                if digest != asset.sha256:
                    part.unlink(missing_ok=True)
                    raise ValueError(
                        f'SHA-256 校验失败：{asset.filename} 上游文件可能已变更或下载损坏，已停止安装'
                    )
                part.replace(dest)
                return dest
            raise RuntimeError(f'下载失败：{asset.filename}')
        finally:
            if owns_client:
                http.close()

    def _install_single(
        self,
        cid: str,
        *,
        proxy_url: str,
        local_dir: Path | None,
        client: httpx.Client | None,
    ) -> None:
        spec = COMPONENTS[cid]
        if cid == 'kokoro_runtime':
            if self._is_installed(cid)[0]:
                return
            self._update_job(step='下载 Kokoro 共享运行依赖…')
            wheels = [self.fetch_asset(a, proxy_url=proxy_url, local_dir=local_dir, client=client) for a in spec.assets]
            self._update_job(step='解包 Kokoro 共享运行依赖…')
            _extract_wheels(wheels, self.components_dir / 'kokoro')
            return
        if cid == 'translation_runtime':
            if self._is_installed(cid)[0]:
                return
            self._update_job(step='下载离线翻译共享运行依赖…')
            wheels = [self.fetch_asset(a, proxy_url=proxy_url, local_dir=local_dir, client=client) for a in spec.assets]
            self._update_job(step='解包离线翻译运行依赖…')
            _extract_wheels(wheels, self.components_dir / 'translation')
            return
        if cid in ('kokoro_en', 'kokoro_de'):
            if self._is_installed(cid)[0]:
                return
            self._update_job(step=f'下载 {spec.name}…')
            self.models_dir.mkdir(parents=True, exist_ok=True)
            for asset in spec.assets:
                src = self.fetch_asset(asset, proxy_url=proxy_url, local_dir=local_dir, client=client)
                dest = self.models_dir / asset.filename
                tmp = dest.with_suffix(f'.{uuid.uuid4().hex}.tmp')
                try:
                    shutil.copy2(src, tmp)
                    tmp.replace(dest)
                finally:
                    tmp.unlink(missing_ok=True)
            return
        if cid == 'argos_en':
            if self._is_installed(cid)[0]:
                return
            self._update_job(step='下载 Argos 英译中模型…')
            src = self.fetch_asset(spec.assets[0], proxy_url=proxy_url, local_dir=local_dir, client=client)
            self._update_job(step='校验并解压英译中模型…')
            _extract_argos_model(src, offline_translation.EN_ZH, self.models_dir)
            return
        if cid == 'argos_de':
            if self._is_installed(cid)[0]:
                return
            self._update_job(step='下载 Argos 德译中模型…')
            src = self.fetch_asset(spec.assets[0], proxy_url=proxy_url, local_dir=local_dir, client=client)
            self._update_job(step='校验并解压德译中模型…')
            _extract_argos_model(src, offline_translation.DE_EN, self.models_dir)
            return
        if cid == 'dict_ecdict':
            self._update_job(step='下载 ECDICT 词典 CSV…')
            src = self.fetch_asset(spec.assets[0], proxy_url=proxy_url, local_dir=local_dir, client=client)
            self._update_job(step='流式导入 ECDICT 到当前档案词典库…')
            self.extensions.install_ecdict_file(src)
            return
        if cid == 'dict_wikdict_de':
            self._update_job(step='下载 WikDict 精简德汉词典…')
            primary = self.fetch_asset(spec.assets[0], proxy_url=proxy_url, local_dir=local_dir, client=client)
            reverse = self.fetch_asset(spec.assets[1], proxy_url=proxy_url, local_dir=local_dir, client=client)
            self._update_job(step='直读导入 WikDict 德汉词典…')
            self.extensions.install_wikdict_sqlite(primary, reverse)
            return
        raise ValueError(f'不支持的组件：{cid}')

    def install_sync(
        self,
        component_id: str,
        *,
        confirmed: bool = False,
        proxy_url: str = '',
        local_dir: Path | None = None,
        client: httpx.Client | None = None,
    ) -> dict[str, Any]:
        if component_id not in COMPONENTS or not COMPONENTS[component_id].user_facing:
            raise ValueError('未知的扩展组件')
        if not confirmed:
            raise ValueError('请先查看上游来源、体积与许可说明并确认后再开始安装')
        chain = _collect_dependencies(component_id)
        self._cancel = threading.Event()
        self._update_job(
            state='running',
            component_id=component_id,
            step='准备安装…',
            asset='',
            downloaded_bytes=0,
            total_bytes=0,
            error='',
            message='',
        )
        try:
            for cid in chain:
                if self._cancel.is_set():
                    raise InterruptedError('已取消安装，已下载的分片已保留')
                self._install_single(cid, proxy_url=proxy_url, local_dir=local_dir, client=client)
            state = self._load_state()
            explicit = set(state.get('explicit', []))
            explicit.add(component_id)
            state['explicit'] = sorted(explicit)
            self._update_job(step='正在运行安装后离线自检…')
            verify = self.self_test(component_id)
            state.setdefault('verified', {})[component_id] = verify
            self._save_state(state)
            msg = f"{COMPONENTS[component_id].name} 安装完成" + ('（自检通过）' if verify.get('ok') else '（请查看自检提示）')
            self._update_job(state='completed', step='已完成', message=msg, error='')
            return {'ok': True, 'component_id': component_id, 'verified': verify, 'message': msg}
        except InterruptedError as exc:
            self._update_job(state='cancelled', step='已取消', message=str(exc), error='')
            raise
        except Exception as exc:
            self._update_job(state='failed', step='安装失败', error=str(exc), message='')
            raise

    def start_install(
        self,
        component_id: str,
        *,
        confirmed: bool = False,
        proxy_url: str = '',
        local_dir: Path | None = None,
    ) -> dict[str, Any]:
        if component_id not in COMPONENTS or not COMPONENTS[component_id].user_facing:
            raise ValueError('未知的扩展组件')
        if not confirmed:
            raise ValueError('请先查看上游来源、体积与许可说明并确认后再开始安装')
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                raise ValueError('已有正在进行的扩展组件任务，请先等待完成或取消')
            self._cancel = threading.Event()
            self._job = {
                'state': 'running',
                'component_id': component_id,
                'step': '准备安装…',
                'asset': '',
                'downloaded_bytes': 0,
                'total_bytes': 0,
                'error': '',
                'message': '',
            }

            def _runner() -> None:
                try:
                    self.install_sync(component_id, confirmed=True, proxy_url=proxy_url, local_dir=local_dir)
                except InterruptedError:
                    pass
                except Exception:
                    logger.warning('Component install failed for %s', component_id, exc_info=True)
                finally:
                    with self._lock:
                        self._thread = None

            self._thread = threading.Thread(target=_runner, daemon=True, name=f'Engel Component {component_id}')
            self._thread.start()
            return dict(self._job)

    def self_test(self, component_id: str) -> dict[str, Any]:
        if component_id not in COMPONENTS or not COMPONENTS[component_id].user_facing:
            raise ValueError('未知的扩展组件')
        if component_id in ('kokoro_en', 'kokoro_de'):
            lang = 'en' if component_id == 'kokoro_en' else 'de'
            installed, _ = self._is_installed(component_id)
            rt_ok, _ = self._is_installed('kokoro_runtime')
            if not installed or not rt_ok:
                return {'ok': False, 'detail': '引擎或模型尚未就绪'}
            sample = 'hello' if lang == 'en' else 'hallo'
            voice = 'af_heart' if lang == 'en' else 'martin'
            site = self.components_dir / 'kokoro'
            site_arg = site.resolve() if _is_kokoro_site_complete(site) else None
            with tempfile.TemporaryDirectory() as tmp:
                out = Path(tmp) / 'selftest.wav'
                try:
                    if self.audio is not None and not site_arg:
                        res = self.audio.synthesize_local_kokoro(lang, sample, 'word', AppSettings())
                        if res and _verify_wav_file(res[0]):
                            return {'ok': True, 'detail': f'已离线合成测试语音（{sample}）'}
                        return {'ok': False, 'detail': '离线合成音频无效'}
                    worker = get_shared_worker(self.models_dir, site_arg)
                    worker.synthesize(lang, voice, sample + ('.' if lang == 'de' else ''), out, isolated_word=(lang == 'de'))
                    ok = _verify_wav_file(out)
                    return {'ok': ok, 'detail': f'已离线合成测试语音（{sample}）' if ok else '合成 WAV 为空或静音'}
                except Exception as exc:
                    return {'ok': False, 'detail': f'离线合成自检失败：{exc}'}
        if component_id == 'dict_ecdict':
            packs = [p for p in self._list_dict_packs('en') if p['name'] == DEFAULT_ECDICT_NAME]
            if not packs or not packs[0]['count']:
                return {'ok': False, 'detail': '当前档案未安装 ECDICT 词典'}
            hits = self.extensions.lookup('en', ['sunflower'])
            sample_ok = bool(hits.get('sunflower'))
            return {
                'ok': True,
                'detail': f"共 {packs[0]['count']} 条" + ('，样例词 sunflower 检索命中' if sample_ok else '，词典已写入'),
            }
        if component_id == 'dict_wikdict_de':
            packs = [p for p in self._list_dict_packs('de') if p['name'] == DEFAULT_WIKDICT_NAME]
            if not packs or not packs[0]['count']:
                return {'ok': False, 'detail': '当前档案未安装 WikDict 德汉词典'}
            hits = self.extensions.lookup('de', ['haus'])
            sample_ok = bool(hits.get('haus'))
            return {
                'ok': True,
                'detail': f"共 {packs[0]['count']} 条" + ('，样例词 haus 检索命中' if sample_ok else '，词典已写入'),
            }
        if component_id in ('argos_en', 'argos_de'):
            lang = 'en' if component_id == 'argos_en' else 'de'
            res = offline_translation.self_test(lang, components_dir=self.components_dir, models_dir=self.models_dir)
            if res['ok']:
                return {'ok': True, 'detail': f"{res['sample_input']} → {res['sample_output']}"}
            return {'ok': False, 'detail': '离线翻译自检未返回有效中文，请确认依赖和模型完整'}
        return {'ok': False, 'detail': '不支持自检'}

    def uninstall(self, component_id: str) -> dict[str, Any]:
        if component_id not in COMPONENTS or not COMPONENTS[component_id].user_facing:
            raise ValueError('未知的扩展组件')
        state = self._load_state()
        explicit = self._effective_explicit(state)
        explicit.discard(component_id)
        needed = _dependency_closure(explicit)
        retained: list[str] = []
        removed: list[str] = []

        if component_id in needed:
            dependents = sorted(cid for cid in explicit if component_id in _collect_dependencies(cid))
            retained.append(component_id)
            state['explicit'] = sorted(explicit)
            self._save_state(state)
            names = '、'.join(COMPONENTS[d].name for d in dependents)
            return {
                'ok': True,
                'component_id': component_id,
                'removed': [],
                'retained': retained,
                'message': f"仍被「{names}」依赖，已保留底层模型与运行依赖。",
            }

        # Remove target component's own payload, plus any orphan user-facing deps
        # that were only retained earlier as transitive dependencies.
        def _remove_payload(cid: str) -> None:
            if cid in ('kokoro_en', 'kokoro_de'):
                lang = 'en' if cid == 'kokoro_en' else 'de'
                shutdown_all_workers()
                for p in kokoro.model_paths(self.models_dir, lang):
                    if p.exists():
                        p.unlink()
            elif cid == 'argos_en':
                offline_translation.clear_caches()
                target = self.models_dir / offline_translation.EN_ZH
                if target.exists():
                    shutil.rmtree(target)
            elif cid == 'argos_de':
                offline_translation.clear_caches()
                target = self.models_dir / offline_translation.DE_EN
                if target.exists():
                    shutil.rmtree(target)
            elif cid == 'dict_ecdict':
                self.extensions.remove('en', DEFAULT_ECDICT_NAME)
            elif cid == 'dict_wikdict_de':
                self.extensions.remove('de', DEFAULT_WIKDICT_NAME)

        to_remove = [component_id]
        for dep_id in _collect_dependencies(component_id):
            if (dep_id != component_id and COMPONENTS[dep_id].user_facing
                    and dep_id not in needed and self._is_installed(dep_id)[0]):
                to_remove.append(dep_id)
        for cid in to_remove:
            _remove_payload(cid)
            removed.append(cid)
            state.get('verified', {}).pop(cid, None)

        # Clean up shared runtimes only when no remaining explicit component needs them.
        if 'kokoro_runtime' not in needed:
            site = self.components_dir / 'kokoro'
            if site.exists():
                shutdown_all_workers()
                shutil.rmtree(site)
                removed.append('kokoro_runtime')
        elif 'kokoro_runtime' in _collect_dependencies(component_id):
            retained.append('kokoro_runtime')

        if 'translation_runtime' not in needed:
            site = self.components_dir / 'translation'
            if site.exists():
                offline_translation.clear_caches()
                shutil.rmtree(site)
                removed.append('translation_runtime')
        elif 'translation_runtime' in _collect_dependencies(component_id):
            retained.append('translation_runtime')

        state['explicit'] = sorted(explicit)
        self._save_state(state)
        msg = f"已卸载 {COMPONENTS[component_id].name}"
        if retained:
            msg += f"（保留共享依赖：{'、'.join(COMPONENTS[r].name for r in retained)}）"
        return {
            'ok': True,
            'component_id': component_id,
            'removed': removed,
            'retained': retained,
            'message': msg,
        }
