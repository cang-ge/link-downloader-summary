"""Windows GitHub Actions 打包脚本与工作流的离线测试。"""
import hashlib
from pathlib import Path
import sys
import tempfile
import unittest
import zipfile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'tools'))

import build_win_release as bwr
from make_portable_zip import EXE_NAME, FOLDER_NAME


class WinReleaseBuildTest(unittest.TestCase):
    def test_normalize_release_version(self):
        self.assertEqual(bwr.normalize_release_version('v2.9.2-summary.1'), '2.9.2-summary.1')
        self.assertEqual(bwr.normalize_release_version('  V2.9.2  '), '2.9.2')
        self.assertEqual(bwr.normalize_release_version(''), bwr.version())
        with self.assertRaises(ValueError):
            bwr.normalize_release_version('../evil')
        with self.assertRaises(ValueError):
            bwr.normalize_release_version('2.9.2/bad')

    def test_normalize_inno_version(self):
        self.assertEqual(bwr.normalize_inno_version('2.9.2'), '2.9.2')
        self.assertEqual(bwr.normalize_inno_version('2.9.2-summary.1'), '2.9.2')
        self.assertEqual(bwr.normalize_inno_version('2.9.2.1'), '2.9.2.1')
        with self.assertRaises(ValueError):
            bwr.normalize_inno_version('summary-only')

    def test_collect_ffmpeg_files(self):
        with tempfile.TemporaryDirectory() as d:
            folder = Path(d)
            (folder / 'ffmpeg.exe').write_bytes(b'MZ')
            with self.assertRaises(ValueError):
                bwr.collect_ffmpeg_files(folder)
            (folder / 'ffprobe.exe').write_bytes(b'MZ')
            (folder / 'avcodec-63.dll').write_bytes(b'DLL')
            (folder / 'LICENSE.txt').write_text('GPL', encoding='utf-8')
            (folder / 'notes.md').write_text('skip', encoding='utf-8')
            names = [p.name for p in bwr.collect_ffmpeg_files(folder)]
            self.assertEqual(names, ['avcodec-63.dll', 'ffmpeg.exe', 'ffprobe.exe', 'LICENSE.txt'])

    def test_write_sha256sums(self):
        with tempfile.TemporaryDirectory() as d:
            folder = Path(d)
            f1 = folder / 'a.exe'
            f1.write_bytes(b'hello world')
            out = bwr.write_sha256sums([f1], folder / 'SHA256SUMS.txt')
            want = hashlib.sha256(b'hello world').hexdigest()
            self.assertEqual(out.read_text(encoding='utf-8'), f'{want}  a.exe\n')

    def test_verify_portable_zip(self):
        stamp = 'abc123def456 2026-12-23T06:00:00Z 2.9.2-summary.1'
        required = {
            f'{FOLDER_NAME}/{EXE_NAME}': b'MZ',
            f'{FOLDER_NAME}/_internal/pan-engine.exe': b'MZ',
            f'{FOLDER_NAME}/_internal/build-info.txt': stamp.encode('ascii'),
            f'{FOLDER_NAME}/_internal/notices/common.txt': b'common',
            f'{FOLDER_NAME}/_internal/notices/windows.txt': b'windows',
            f'{FOLDER_NAME}/ffmpeg/ffmpeg.exe': b'MZ',
            f'{FOLDER_NAME}/ffmpeg/ffprobe.exe': b'MZ',
        }
        with tempfile.TemporaryDirectory() as d:
            zp = Path(d) / 'ok.zip'
            with zipfile.ZipFile(zp, 'w') as z:
                for name, data in required.items():
                    z.writestr(name, data)
            bwr.verify_portable_zip(zp, stamp)
            with self.assertRaises(ValueError):
                bwr.verify_portable_zip(zp, stamp, expected_repo='alice/link-downloader-summary')
            with_repo = Path(d) / 'ok_repo.zip'
            with zipfile.ZipFile(with_repo, 'w') as z:
                for name, data in required.items():
                    z.writestr(name, data)
                z.writestr(f'{FOLDER_NAME}/_internal/update_repo.txt', b'alice/link-downloader-summary')
                z.writestr(f'{FOLDER_NAME}/_internal/release_version.txt', b'2.9.2-summary.3')
            bwr.verify_portable_zip(with_repo, stamp, expected_repo='alice/link-downloader-summary', expected_version='2.9.2-summary.3')
            with self.assertRaises(ValueError):
                bwr.verify_portable_zip(with_repo, stamp, expected_version='2.9.2-summary.9')

            with self.assertRaises(ValueError):
                bwr.verify_portable_zip(zp, 'wrong-stamp')

            bad = Path(d) / 'missing.zip'
            with zipfile.ZipFile(bad, 'w') as z:
                for name, data in required.items():
                    if name.endswith('pan-engine.exe'):
                        continue
                    z.writestr(name, data)
            with self.assertRaises(ValueError):
                bwr.verify_portable_zip(bad, stamp)

    def test_workflow_and_build_spec_contract(self):
        wf = (ROOT / '.github/workflows/windows-release.yml').read_text(encoding='utf-8')
        for token in (
            'windows-latest',
            'contents: write',
            'actions/setup-go',
            'tools/ci_ffmpeg.py',
            'tools/build_win_release.py',
            'gh release',
            '--update-repo',
        ):
            self.assertIn(token, wf)
        spec = (ROOT / 'build.spec').read_text(encoding='utf-8')
        self.assertIn('notices.check_analysis', spec)
        self.assertIn('LD_SKIP_NOTICE_AUDIT', spec)
