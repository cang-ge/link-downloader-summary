"""Windows-only release builder for GitHub Actions (PyInstaller + Go pan-engine + Inno Setup 6).

Reuses upstream build.spec, installer.iss, make_portable_zip, and notices without requiring
author-private Android signing keys, mandatory Telegram secrets, or exact patch-pinned Python/Go.
"""
import argparse
from datetime import datetime, timezone
import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile

TOOLS_DIR = Path(__file__).resolve().parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from make_portable_zip import EXE_NAME, FOLDER_NAME, find_personal, make_zip, version
import notices

ROOT = Path(__file__).resolve().parents[1]
_SAFE_VER_RE = re.compile(r'^[A-Za-z0-9._-]+$')
_INNO_VER_RE = re.compile(r'^(\d+(?:\.\d+){0,3})')
_GO_TAGS = 'nowebtorrent,purego_utp,nosqlite'
_UPSTREAM_REPO = 'MoyerZhang-Claude/link-downloader'
_REPO_RE = re.compile(r'^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$')


def normalize_repo(raw):
    text = (raw or '').strip().strip('/')
    if text.lower().endswith('.git'):
        text = text[:-4]
    if '/' not in text or '..' in text or not _REPO_RE.fullmatch(text):
        return ''
    return text


def normalize_release_version(raw=None):
    ver = (raw or '').strip()
    if ver[:1] in ('v', 'V'):
        ver = ver[1:].strip()
    if not ver:
        ver = version()
    if not _SAFE_VER_RE.fullmatch(ver) or '..' in ver:
        raise ValueError(f'版本号格式不合法：{raw!r}')
    return ver


def normalize_inno_version(release_ver):
    m = _INNO_VER_RE.match(release_ver or '')
    if not m:
        raise ValueError(f'无法提取 Inno Setup 数字版本号：{release_ver!r}')
    return m.group(1)


def setup_stamp(stamp):
    commit, _, rest = stamp.partition(' ')
    return (commit[:12] + ' ' + rest).rstrip()


def find_iscc():
    for folder in ('LOCALAPPDATA', 'ProgramFiles(x86)', 'ProgramFiles'):
        base_str = os.getenv(folder)
        if not base_str:
            continue
        base = Path(base_str)
        candidate = (base / 'Programs' if folder == 'LOCALAPPDATA' else base) / 'Inno Setup 6/ISCC.exe'
        if candidate.is_file():
            return candidate
    if exe := shutil.which('ISCC.exe'):
        return Path(exe)
    raise ValueError('找不到 Inno Setup 6（ISCC.exe），请先安装 Inno Setup 6')


def collect_ffmpeg_files(ffmpeg_dir):
    ffmpeg_dir = Path(ffmpeg_dir)
    for req in ('ffmpeg.exe', 'ffprobe.exe'):
        p = ffmpeg_dir / req
        if not p.is_file() or p.stat().st_size == 0:
            raise ValueError(f'缺少或为空的 FFmpeg 文件：{p}')
    files = []
    for entry in sorted(ffmpeg_dir.iterdir(), key=lambda item: item.name.lower()):
        if not entry.is_file():
            continue
        if entry.suffix.lower() in ('.exe', '.dll') or entry.name.lower() == 'license.txt':
            files.append(entry)
    return files


def git_commit(root=ROOT):
    try:
        commit = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=root, stderr=subprocess.DEVNULL).decode('ascii').strip()
        dirty = subprocess.check_output(['git', 'status', '--porcelain'], cwd=root, stderr=subprocess.DEVNULL).strip()
        return f'{commit}-dirty' if dirty else commit
    except (OSError, subprocess.CalledProcessError, UnicodeDecodeError):
        return 'unknown'


def verify_setup_exe(path, stamp):
    path = Path(path)
    if not path.is_file() or path.stat().st_size == 0:
        raise ValueError(f'安装包不存在或为空：{path}')
    with path.open('rb') as f:
        data = f.read(4 * 1024 * 1024)
    if not (data.startswith(b'MZ') and b'Inno Setup Setup Data' in data
            and setup_stamp(stamp).encode('utf-16le') in data):
        raise ValueError(f'安装包校验失败（非本次构建产物）：{path.name}')
    notices.check_installer(path)


def verify_portable_zip(path, stamp, expected_repo='', expected_version=''):
    path = Path(path)
    if not path.is_file() or path.stat().st_size == 0:
        raise ValueError(f'便携版压缩包不存在或为空：{path}')
    required = [
        f'{FOLDER_NAME}/{EXE_NAME}',
        f'{FOLDER_NAME}/_internal/pan-engine.exe',
        f'{FOLDER_NAME}/_internal/build-info.txt',
        f'{FOLDER_NAME}/_internal/notices/common.txt',
        f'{FOLDER_NAME}/_internal/notices/windows.txt',
        f'{FOLDER_NAME}/ffmpeg/ffmpeg.exe',
        f'{FOLDER_NAME}/ffmpeg/ffprobe.exe',
    ]
    with zipfile.ZipFile(path) as z:
        bad = z.testzip()
        if bad is not None:
            raise ValueError(f'压缩包损坏：{bad}')
        sizes = {info.filename.replace('\\', '/'): info.file_size for info in z.infolist()}
        missing = [name for name in required if not sizes.get(name)]
        if missing:
            raise ValueError('便携版压缩包缺少必要文件：' + ', '.join(missing))
        marker_name = f'{FOLDER_NAME}/_internal/build-info.txt'
        if z.read(marker_name) != stamp.encode('ascii'):
            raise ValueError(f'便携版压缩包构建标记不匹配：{path.name}')
        if expected_repo:
            repo_name = f'{FOLDER_NAME}/_internal/update_repo.txt'
            if not sizes.get(repo_name) or z.read(repo_name).decode('ascii').strip() != expected_repo:
                raise ValueError(f'便携版压缩包内置更新源仓库不匹配：{path.name}')
        if expected_version:
            ver_name = f'{FOLDER_NAME}/_internal/release_version.txt'
            if not sizes.get(ver_name) or z.read(ver_name).decode('ascii').strip() != expected_version:
                raise ValueError(f'便携版压缩包内置发行版本号不匹配：{path.name}')


def write_sha256sums(files, out_file):
    out_file = Path(out_file)
    lines = []
    for item in files:
        p = Path(item)
        with p.open('rb') as f:
            digest = hashlib.file_digest(f, 'sha256').hexdigest()
        lines.append(f'{digest}  {p.name}')
    out_file.write_text('\n'.join(lines) + '\n', encoding='utf-8', newline='\n')
    return out_file


def _copy_ffmpeg(files, dest_dir):
    dest_dir.mkdir(parents=True, exist_ok=True)
    for src in files:
        shutil.copyfile(src, dest_dir / src.name)


def build_windows_release(release_ver, out_dir=None, update_repo=''):
    release_ver = normalize_release_version(release_ver)
    inno_ver = normalize_inno_version(release_ver)
    if not shutil.which('go'):
        raise ValueError('找不到 Go（go.exe），无法编译网盘引擎 pan-engine.exe')
    compiler = find_iscc()
    ffmpeg_files = collect_ffmpeg_files(ROOT / 'ffmpeg')

    commit = git_commit(ROOT)
    utc_iso = datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
    stamp = f'{commit[:12]} {utc_iso} {release_ver}'

    if out_dir:
        out = Path(out_dir).resolve()
        out.mkdir(parents=True, exist_ok=True)
    else:
        dist = ROOT / 'dist'
        dist.mkdir(exist_ok=True)
        out = Path(tempfile.mkdtemp(prefix=commit[:8] + '-', dir=dist))
    installer_dir = out / 'installer'
    installer_dir.mkdir(parents=True, exist_ok=True)

    (ROOT / 'build').mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=ROOT / 'build') as work_str:
        work = Path(work_str)
        assets = work / 'assets'
        assets.mkdir()
        (assets / 'build-info.txt').write_bytes(stamp.encode('ascii'))
        (assets / 'release_version.txt').write_bytes(release_ver.encode('ascii'))
        norm_repo = normalize_repo(update_repo)
        expected_repo = norm_repo if norm_repo and norm_repo.lower() != _UPSTREAM_REPO.lower() else ''
        if expected_repo:
            (assets / 'update_repo.txt').write_bytes(expected_repo.encode('ascii'))

        print(f'[1/5] 编译 Go 网盘引擎 (pan-engine.exe)...', flush=True)
        subprocess.run(
            ['go', 'build', '-buildvcs=true', '-tags', _GO_TAGS, '-trimpath',
             '-ldflags', '-s -w', '-o', str(work / 'pan-engine.exe'), './cmd/pan-engine'],
            cwd=ROOT / 'pan',
            check=True,
        )

        print(f'[2/5] PyInstaller 打包桌面端...', flush=True)
        subprocess.run(
            [sys.executable, '-m', 'PyInstaller', 'build.spec', '--distpath', str(out), '--workpath', str(work / 'pyi')],
            cwd=ROOT,
            env={**os.environ, 'LD_BUILD': str(work), 'LD_SKIP_NOTICE_AUDIT': '1'},
            check=True,
        )

        folder = out / FOLDER_NAME
        if not (folder / EXE_NAME).is_file():
            raise ValueError(f'缺少主程序：{folder / EXE_NAME}')
        if not (folder / '_internal/pan-engine.exe').is_file():
            raise ValueError('缺少内置网盘引擎：_internal/pan-engine.exe')

        print(f'[3/5] 拷入 FFmpeg（{len(ffmpeg_files)} 个文件）并检查隐私文件...', flush=True)
        _copy_ffmpeg(ffmpeg_files, folder / 'ffmpeg')
        leaked = find_personal(folder)
        if leaked:
            raise ValueError('发现个人数据文件，已中止打包：' + ', '.join(leaked))

        print(f'[4/5] Inno Setup 6 生成安装包 (version={inno_ver})...', flush=True)
        subprocess.run(
            [str(compiler), '/Q', f'/DAppVersion={inno_ver}', f'/DSrcDir={folder}',
             f'/DBuildStamp={setup_stamp(stamp)}', f'/O{installer_dir}', 'installer.iss'],
            cwd=ROOT,
            check=True,
        )
        built_setup = installer_dir / f'LinkDownloader-{inno_ver}-windows-setup.exe'
        setup_exe = installer_dir / f'LinkDownloader-{release_ver}-windows-setup.exe'
        if not built_setup.is_file():
            raise ValueError(f'Inno Setup 未生成预期安装包：{built_setup}')
        if built_setup != setup_exe:
            os.replace(built_setup, setup_exe)

        print(f'[5/5] 生成免安装便携版 zip 与 SHA256SUMS.txt...', flush=True)
        portable_zip = installer_dir / f'LinkDownloader-{release_ver}-windows.zip'
        make_zip(str(folder), str(portable_zip))

        verify_setup_exe(setup_exe, stamp)
        verify_portable_zip(portable_zip, stamp, expected_repo=expected_repo, expected_version=release_ver)
        sums_file = write_sha256sums([setup_exe, portable_zip], installer_dir / 'SHA256SUMS.txt')
        return setup_exe, portable_zip, sums_file


def main(argv=None):
    parser = argparse.ArgumentParser(description='构建 Windows 安装包与便携版压缩包')
    parser.add_argument('--version', default='', help='发布版本号（如 v2.9.2-summary.1 或 2.9.2）')
    parser.add_argument('--out-dir', default='', help='输出根目录（默认新建 dist/<commit>-*）')
    parser.add_argument('--update-repo', default=os.environ.get('GITHUB_REPOSITORY', ''), help='写入内置更新源的 GitHub 仓库（owner/repo）')
    args = parser.parse_args(argv)
    try:
        setup_exe, portable_zip, sums_file = build_windows_release(args.version, args.out_dir or None, args.update_repo)
        for p in (setup_exe, portable_zip, sums_file):
            mb = p.stat().st_size / (1024 * 1024)
            print(f'OK: {p} ({mb:.1f} MB)', flush=True)
        return 0
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError, zipfile.BadZipFile) as exc:
        print(f'Windows 打包失败：{exc}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
