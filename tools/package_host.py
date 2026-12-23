"""Build and exercise a Windows x64 test release from an isolated Python environment."""
import hashlib
import json
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
import zlib

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
HOST = ROOT / 'host'
sys.path.insert(0, str(HOST))
from app_info import VERSION, DISPLAY_VERSION

NAME = f'DigitalParticleCounter-v{VERSION}-win-x64'


def version_text():
    if not re.fullmatch(r'\d+\.\d+\.\d+', VERSION):
        raise ValueError('Use major.minor.patch')
    numbers = tuple(map(int, VERSION.split('.'))) + (0,)
    return f"""VSVersionInfo(
  ffi=FixedFileInfo(filevers={numbers}, prodvers={numbers}, mask=0x3f, flags=2,
                    OS=0x40004, fileType=1, subtype=0, date=(0,0)),
  kids=[StringFileInfo([StringTable('040904B0', [
    StringStruct('FileDescription', 'Digital Particle Counter Desktop (Test)'),
    StringStruct('FileVersion', '{VERSION}.0'),
    StringStruct('InternalName', 'DigitalParticleCounter'),
    StringStruct('OriginalFilename', '{NAME}.exe'),
    StringStruct('ProductName', 'Digital Particle Counter'),
    StringStruct('ProductVersion', '{VERSION}')])]),
    VarFileInfo([VarStruct('Translation', [1033, 1200])])])"""


def make_sample(path):
    # Deterministic synthetic input. No hardware records or device identifiers.
    codes = np.full(100000, 27306, dtype='<u2')
    for start, width, height in [(160, 96, 765), (448, 160, 1530), (800, 112, 2295)]:
        codes[start:start+width] += height
    header = dict(synthetic=True, samples=len(codes), sequence=1, sample_rate_hz=1000000,
                  crc32=zlib.crc32(codes.tobytes()))
    np.savez_compressed(path, codes=codes, reference_v=3.0, header_json=json.dumps(header))


def notices():
    base = Path(sys.base_prefix)
    paths = [base/'LICENSE.txt', base/'tcl'/'tk8.6'/'license.terms']
    site = Path(sys.prefix)/'Lib'/'site-packages'
    paths.extend(sorted((site/'matplotlib'/'mpl-data'/'fonts').rglob('LICENSE*')))
    for spec in (HOST/'requirements-build.txt').read_text().splitlines():
        package, version = spec.split('==')
        metadata = site / f"{package.replace('-', '_')}-{version}.dist-info"
        if not metadata.is_dir():
            raise RuntimeError(f'Install the pinned build requirements first: {spec}')
        paths.extend(sorted(p for p in metadata.rglob('*') if p.is_file()
                            and re.search('license|copying|notice', p.name, re.I)))
    parts = [(HOST/'pyserial-license.txt').read_text(encoding='utf-8')]
    for p in paths:
        label = p.relative_to(site) if p.is_relative_to(site) else p.relative_to(base)
        parts.append(f'--- {label} ---\n' + p.read_text(encoding='utf-8', errors='replace'))
    return '\n\n'.join(parts)


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def archive_sources():
    """Keep a private snapshot outside the shareable release directory."""
    target = ROOT/'releases'/'source'/f'DigitalParticleCounter-host-v{VERSION}-source.zip'
    target.parent.mkdir(parents=True, exist_ok=True)
    sources = [*sorted(HOST.glob('*.py')), *sorted(HOST.glob('*.txt')),
               Path(__file__).resolve(), ROOT/'docs'/'上位机发布说明.md', ROOT/'启动上位机.cmd']
    with zipfile.ZipFile(target, 'x', compression=zipfile.ZIP_DEFLATED) as archive:
        for source in sources:
            archive.write(source, source.relative_to(ROOT))
        archive.writestr('BUILD.txt', f'Host {VERSION}\nPython {platform.python_version()} Windows x64\n')
    with zipfile.ZipFile(target) as archive:
        if archive.testzip():
            raise RuntimeError('Source archive check failed')
    return target


def build():
    if sys.platform != 'win32' or sys.maxsize < 2**32 or platform.machine().upper() not in ('AMD64','X86_64'):
        raise RuntimeError('Use Windows x64 Python')
    output = ROOT / 'releases' / NAME
    if output.exists():
        raise FileExistsError(f'Existing release preserved: {output}. Bump host/app_info.py VERSION.')
    build_root = ROOT/'.build'/'desktop'
    build_root.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(dir=build_root, prefix=f'v{VERSION}-'))
    print(f'Build directory: {work}', flush=True)
    bundle = work/'bundle'
    bundle.mkdir()
    version_file = work/'version.txt'
    version_file.write_text(version_text(), encoding='utf-8')
    (bundle/'ThirdPartyNotices.txt').write_text(notices(), encoding='utf-8')
    guide = (HOST/'测试说明.txt').read_text(encoding='utf-8')
    (bundle/'测试说明.txt').write_text(guide.replace('{version}', DISPLAY_VERSION).replace('{exe}', NAME+'.exe'),
                                       encoding='utf-8-sig')
    sample = bundle/'demo-3-pulses.npz'
    make_sample(sample)
    subprocess.run([sys.executable, '-B', '-m', 'unittest', 'discover', '-s', HOST], cwd=work, check=True)
    subprocess.run([sys.executable, '-m', 'PyInstaller', '--onefile', '--windowed', '--noupx',
                    '--name', NAME, '--version-file', version_file, '--specpath', work,
                    '--workpath', work/'build', '--distpath', bundle,
                    '--hidden-import', 'matplotlib.backends.backend_tkagg',
                    '--hidden-import', 'serial.tools.list_ports_windows', HOST/'viewer.py'],
                   cwd=work, check=True)
    exe = bundle/(NAME+'.exe')
    check = work/'check'
    subprocess.run([exe, '--load', sample, '--check-replay', check], cwd=bundle, check=True, timeout=120)
    report = json.loads((check/'check.json').read_text(encoding='utf-8'))
    if (report['version'] != VERSION or report['samples'] != 100000 or report['detected'] != 3
            or report['stored'] != 3 or DISPLAY_VERSION not in report['title']
            or Path(report['default_folder']) != Path.home()/'DigitalParticleCounter'/'captures'/'collections'):
        raise RuntimeError(f'Packaged replay check failed: {report}')
    for filename in ['waveform.png', 'overlay.png', 'frame.csv', 'frame.pulses.csv']:
        if not (check/filename).stat().st_size:
            raise RuntimeError(f'Missing output: {filename}')
    files = [exe, sample, bundle/'测试说明.txt', bundle/'ThirdPartyNotices.txt']
    sums = bundle/'SHA256SUMS.txt'
    sums.write_text(''.join(f'{digest(f)}  {f.name}\n' for f in files), encoding='utf-8')
    archive = work/(NAME+'.zip')
    with zipfile.ZipFile(archive, 'x', compression=zipfile.ZIP_DEFLATED) as package:
        for file in files + [sums]:
            package.write(file, file.name)
    with zipfile.ZipFile(archive) as package:
        if package.testzip() or package.read(exe.name) != exe.read_bytes():
            raise RuntimeError('ZIP verification failed')
    archive_sources()
    output.mkdir(parents=True)
    for file in [exe, archive]:
        shutil.copy2(file, output/file.name)
    (output/'SHA256SUMS.txt').write_text(''.join(f'{digest(f)}  {f.name}\n' for f in [exe,archive]),
                                        encoding='ascii')
    print(f'Checked release: {output}')


if __name__ == '__main__':
    build()
