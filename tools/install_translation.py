"""Install pinned local Argos packages, without executing any package code or contacting the network."""
import hashlib
import shutil
import argparse
from pathlib import Path
from zipfile import ZipFile

from app.paths import MODELS_DIR


MODELS = {
    'translate-en_zh-1_9': '433e7c4f034d87fbe2353161e05f18646d7999452f801a4e1f0378522b9850ab',
    'translate-de_en-1_3': 'becc2b0011f8249fcb89be9ecb75ba0d876b1fab93c28ee6ff0420936897d637',
}


def install(folder):
    for name, expected in MODELS.items():
        with (folder / (name + '.argosmodel')).open('rb') as source:
            if hashlib.file_digest(source, 'sha256').hexdigest() != expected:
                raise ValueError(f'{name} 校验失败')
            source.seek(0)
            with ZipFile(source) as archive:
                for part in ('README.md', 'metadata.json', 'sentencepiece.model', 'model/config.json',
                             'model/shared_vocabulary.json', 'model/model.bin'):
                    target = MODELS_DIR / name / part
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with archive.open(f'{name}/{part}') as inp, target.open('wb') as out:
                        shutil.copyfileobj(inp, out)
            print(name, 'OK')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder', type=Path, help='包含两个 .argosmodel 文件的目录')
    install(parser.parse_args().folder)
