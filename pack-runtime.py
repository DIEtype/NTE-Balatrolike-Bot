"""Build the one-click Windows archive from a pinned CPython environment and compiled plugins."""
import argparse
from pathlib import Path
import sys
import sysconfig
from zipfile import ZIP_DEFLATED, ZipFile


ROOT = Path(__file__).resolve().parent
PRODUCT = 'NTE-Balatrolike-Bot'


def add_tree(archive, source, target, *, exclude=()):
    for path in sorted(source.rglob('*')):
        relative = path.relative_to(source)
        if path.is_file() and not set(relative.parts).intersection(exclude) and path.suffix != '.pyc':
            archive.write(path, f'{PRODUCT}/{target}/{relative.as_posix()}')


def pack(output):
    if sys.platform != 'win32' or sys.version_info[:2] != (3, 13):
        raise RuntimeError('需要 Windows x64 CPython 3.13')
    if sys.maxsize < 2**32:
        raise RuntimeError('需要 x64 Python')
    base = Path(sys.base_prefix)
    site = Path(sysconfig.get_path('purelib'))
    packages = [site / 'PIL', site / 'numpy', site / 'numpy.libs',
                *site.glob('pillow-*.dist-info'), *site.glob('numpy-*.dist-info')]
    packages = [p for p in packages if p.exists()]
    if not {p.name.split('-')[0].lower() for p in packages} >= {'pil', 'pillow', 'numpy'}:
        raise RuntimeError('请先在构建环境中安装 requirements.txt')

    plugins = ('NTEBalatroLikeTrainer', 'NTEBalatroLikeCollector')
    for name in plugins:
        for file in ('manifest.json', 'plugin.dll'):
            if not (ROOT / 'dist' / name / file).is_file():
                raise FileNotFoundError(f'先执行 build.ps1 生成 {name}')

    output.parent.mkdir(parents=True, exist_ok=True)
    with ZipFile(output, 'w', ZIP_DEFLATED, compresslevel=5) as archive:
        for name in ('一键安装.cmd', 'one-click.ps1', 'install.ps1',
                     'LICENSE', 'THIRD_PARTY.md', 'requirements.txt'):
            archive.write(ROOT / name, f'{PRODUCT}/{name}')
        archive.write(ROOT / 'execution/runtime-readme.md', f'{PRODUCT}/README.md')
        for name in plugins:
            for file in ('manifest.json', 'plugin.dll'):
                archive.write(ROOT / 'dist' / name / file, f'{PRODUCT}/dist/{name}/{file}')

        trainer = ROOT / 'execution/trainer'
        for p in sorted(trainer.glob('*.py')) + sorted(trainer.glob('*.json')):
            if not (p.suffix == '.json' and p.stem.startswith('pet_replay')):
                archive.write(p, f'{PRODUCT}/execution/trainer/{p.name}')
        add_tree(archive, trainer / 'model', 'execution/trainer/model')
        add_tree(archive, ROOT / 'execution/vendor', 'execution/vendor')
        add_tree(archive, ROOT / 'simulation/candidate', 'simulation/candidate')
        add_tree(archive, ROOT / 'simulation/simulator', 'simulation/simulator')
        add_tree(archive, ROOT / 'live2d/pet', 'live2d/pet')

        for file in ('LICENSE.txt', 'python.exe', 'pythonw.exe', 'python3.dll', 'python313.dll',
                     'vcruntime140.dll', 'vcruntime140_1.dll'):
            archive.write(base / file, f'{PRODUCT}/runtime/python/{file}')
        add_tree(archive, base / 'DLLs', 'runtime/python/DLLs')
        add_tree(archive, base / 'Lib', 'runtime/python/Lib', exclude=('site-packages', 'test', 'tests', 'idlelib', 'ensurepip'))
        add_tree(archive, base / 'tcl', 'runtime/python/tcl')
        for package in packages:
            add_tree(archive, package, f'runtime/python/Lib/site-packages/{package.name}', exclude=('tests',))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=ROOT / 'dist' / 'NTE-Balatrolike-Bot-Windows-x64.zip')
    args = parser.parse_args()
    pack(args.output)
    print(args.output.resolve())
