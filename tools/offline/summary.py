"""总结素材（仅文字稿 + 轻量音频智能回落）的离线测试。"""
import os
import sys
import tempfile
import threading
import unittest
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from app import core
from app.config import Settings


class TranscriptFormatTest(unittest.TestCase):
    def test_srt_with_metadata_header(self):
        srt = (
            '1\n00:00:01,000 --> 00:00:03,000\n大家好\n\n'
            '2\n00:00:03,500 --> 00:00:06,000\n今天聊 Gemini 视频总结\n\n'
            '3\n00:00:35,000 --> 00:00:38,000\n第二段开始\n'
        )
        out = core.format_transcript(
            srt,
            title='测试视频',
            uploader='UP主',
            url='https://example.com/v/1',
            duration=3661,
            lang_label='简中',
        )
        self.assertIn('标题：测试视频', out)
        self.assertIn('作者：UP主', out)
        self.assertIn('时长：1:01:01', out)
        self.assertIn('语言：简中', out)
        self.assertIn('链接：https://example.com/v/1', out)
        self.assertIn('---', out)
        self.assertIn('[00:01] 大家好今天聊 Gemini 视频总结', out)
        self.assertIn('[00:35] 第二段开始', out)
        self.assertNotIn('-->', out)
        self.assertTrue(out.endswith('\n'))

    def test_vtt_rolling_captions_dedup_and_tags(self):
        vtt = (
            'WEBVTT\n'
            'Kind: captions\n'
            'Language: en\n\n'
            'NOTE this is a comment\n\n'
            '00:01.000 --> 00:02.500 align:start position:0%\n'
            'Hello <00:01.200><c>world</c> &amp; friends\n\n'
            '00:02.500 --> 00:04.000\n'
            'Hello world &amp; friends\n'
            'Welcome to <i>Gemini</i>\n\n'
            '00:04.000 --> 00:06.000\n'
            'Welcome to Gemini\n'
            'Let us begin\n\n'
            '01:00:05.000 --> 01:00:08.000\n'
            'One hour later\n'
        )
        cues = core.parse_subtitle_cues(vtt)
        self.assertEqual([t for _, t in cues], [
            'Hello world & friends',
            'Welcome to Gemini',
            'Let us begin',
            'One hour later',
        ])
        out = core.format_transcript(vtt)
        self.assertEqual(out.count('Hello world & friends'), 1)
        self.assertEqual(out.count('Welcome to Gemini'), 1)
        self.assertIn('[00:01] Hello world & friends Welcome to Gemini Let us begin', out)
        self.assertIn('[1:00:05] One hour later', out)
        self.assertNotIn('<c>', out)
        self.assertNotIn('WEBVTT', out)

    def test_plain_text_fallback(self):
        out = core.format_transcript('第一行文字\n{\\an8}第二行文字\n', title='无时间轴')
        self.assertIn('标题：无时间轴', out)
        self.assertIn('第一行文字\n第二行文字\n', out)


class SummaryOptionTest(unittest.TestCase):
    def test_build_options_sub_langs_default_unchanged(self):
        info = {
            'formats': [{'format_id': 'v1', 'ext': 'mp4', 'height': 720, 'vcodec': 'avc1', 'acodec': 'mp4a'}],
            'subtitles': {'zh-Hans': [{'ext': 'srt', 'url': 'https://x/s.srt'}]},
        }
        self.assertFalse(any(o.kind == 'subtitle' for o in core.build_options(info)))
        opts = core.build_options(info, sub_langs='zh_orig')
        sub_opts = [o for o in opts if o.kind == 'subtitle']
        self.assertEqual(len(sub_opts), 1)
        self.assertEqual(sub_opts[0].tag, '文字稿')
        self.assertIn('仅文字稿', sub_opts[0].label)
        self.assertIn('简中', sub_opts[0].label)
        self.assertEqual(sub_opts[0].convert, 'txt')

    def test_build_options_omits_subtitle_for_live_or_no_subs(self):
        base = {'formats': [{'format_id': 'v1', 'ext': 'mp4', 'height': 720, 'vcodec': 'avc1', 'acodec': 'mp4a'}]}
        self.assertFalse(any(o.kind == 'subtitle' for o in core.build_options(base, sub_langs='zh_orig')))
        live = {**base, 'is_live': True, 'subtitles': {'en': [{'ext': 'srt', 'url': 'https://x/s.srt'}]}}
        self.assertFalse(any(o.kind == 'subtitle' for o in core.build_options(live, sub_langs='zh_orig')))

    def test_pick_summary_option_prefers_subtitle(self):
        info = {
            'formats': [
                {'format_id': 'v1', 'ext': 'mp4', 'height': 1080, 'vcodec': 'avc1', 'acodec': 'none'},
                {'format_id': 'a1', 'ext': 'm4a', 'vcodec': 'none', 'acodec': 'mp4a.40.2', 'filesize': 5_000_000},
            ],
            'subtitles': {'zh-Hans': [{'ext': 'srt', 'url': 'https://x/s.srt'}]},
        }
        opts = core.build_options(info, sub_langs='zh_orig')
        self.assertEqual(opts[core.pick_summary_option(opts)].kind, 'subtitle')

    def test_pick_summary_option_skips_flac_and_dolby(self):
        opts = [
            core.QualityOption('1080P · H.264 · 120 MB', '1080P', 'v1', 'video', res=1080, size=120_000_000),
            core.QualityOption('仅音频 · FLAC 无损 · 300 MB', 'FLAC', 'a_flac', 'audio', size=300_000_000, convert='flac'),
            core.QualityOption('仅音频 · 杜比全景声 · 80 MB', '杜比', 'a_dolby', 'audio', size=80_000_000),
            core.QualityOption('仅音频 · Opus · 12 MB', 'Opus', 'a_opus', 'audio', size=12_000_000),
            core.QualityOption('仅音频 · AAC · 15 MB', '音频', 'a_aac', 'audio', size=15_000_000),
            core.QualityOption('仅音频 · 转为 MP3', 'MP3', 'a_aac', 'audio', size=15_000_000, convert='mp3'),
        ]
        self.assertEqual(opts[core.pick_summary_option(opts)].format, 'a_aac')

    def test_pick_summary_option_combined_stream_fallback(self):
        opts_m4a = [
            core.QualityOption('720P · H.264', '720P', 'v1', 'video', res=720),
            core.QualityOption('仅音频 · 提取 M4A', '音频', 'v1', 'audio', convert='m4a'),
            core.QualityOption('仅音频 · 转为 MP3', 'MP3', 'v1', 'audio', convert='mp3'),
        ]
        self.assertEqual(opts_m4a[core.pick_summary_option(opts_m4a)].convert, 'm4a')

        opts_mp3 = [
            core.QualityOption('720P · VP9', '720P', 'v1', 'video', res=720),
            core.QualityOption('仅音频 · 转为 MP3', 'MP3', 'v1', 'audio', convert='mp3'),
        ]
        self.assertEqual(opts_mp3[core.pick_summary_option(opts_mp3)].convert, 'mp3')


class _FakeYdl:
    def __init__(self, opts, sub_payloads=None):
        self.opts = opts
        self.sub_payloads = sub_payloads or {}

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def prepare_filename(self, info):
        import re
        outtmpl = self.opts['outtmpl']['default']
        ext = info.get('ext') or 'txt'
        title = info.get('title') or 'video'
        out = re.sub(r'%\(title\)(?:\.\d+)?s', title, outtmpl)
        return out.replace('%(ext)s', ext)

    def process_ie_result(self, info, download=True):
        if self.opts.get('skip_download'):
            req = {}
            out_base = self.opts['outtmpl']['default'].replace('.%(ext)s', '')
            for lang, content in self.sub_payloads.items():
                if lang in (self.opts.get('subtitleslangs') or []):
                    fp = f'{out_base}.{lang}.srt'
                    with open(fp, 'w', encoding='utf-8') as f:
                        f.write(content)
                    req[lang] = {'filepath': fp}
            return {'requested_subtitles': req}
        raise AssertionError('video download should not happen for subtitle-only tasks')


class SubtitleDownloadManagerTest(unittest.TestCase):
    def _make_manager(self, settings, logs):
        mgr = core.DownloadManager(lambda: settings, lambda task: None, lambda level, msg: logs.append((level, msg)))
        return mgr

    def _run_sub_task(self, info, sub_payloads=None, overwrite=False, sub_langs='zh_orig', out_dir=''):
        logs = []
        s = Settings(download_dir=out_dir, sub_langs=sub_langs, filename_template='title')
        mgr = self._make_manager(s, logs)
        video = core.ParsedVideo(
            url=info.get('webpage_url') or 'https://example.com/v',
            info=info,
            title=info.get('title') or 'sample',
            platform='YouTube',
            duration=info.get('duration') or 60,
            uploader=info.get('uploader') or 'Alice',
            options=[core.QualityOption('仅文字稿 · 简中 · TXT', '文字稿', 'subtitle', 'subtitle', convert='txt')],
        )
        task = core.DownloadTask(video, video.options[0], out_dir, save_cover=False)
        task.overwrite = overwrite
        task.save_subs = False
        task.save_danmaku = False
        with mock.patch.object(core, 'site_cookies_fresh', return_value=False), \
             mock.patch.object(core, 'fix_hls_subs', side_effect=lambda ydl, src, langs, opt: src), \
             mock.patch.object(core, 'new_ydl', side_effect=lambda opts: _FakeYdl(opts, sub_payloads)):
            mgr._download_subtitle(task)
        return task, logs

    def test_single_language_writes_txt_and_cleans_temp_srt(self):
        with tempfile.TemporaryDirectory() as d:
            info = {
                'id': 'abc',
                'title': 'Demo',
                'uploader': 'Alice',
                'webpage_url': 'https://example.com/abc',
                'duration': 45,
                'subtitles': {'zh-Hans': [{'ext': 'srt', 'url': 'https://x/zh.srt'}]},
            }
            srt = '1\n00:00:01,000 --> 00:00:03,000\n你好世界\n'
            task, _ = self._run_sub_task(info, {'zh-Hans': srt}, out_dir=d)
            self.assertEqual(task.status, core.DONE)
            self.assertTrue(task.filepath.endswith('.txt'))
            self.assertTrue(os.path.isfile(task.filepath))
            with open(task.filepath, 'r', encoding='utf-8') as f:
                body = f.read()
            self.assertIn('标题：Demo', body)
            self.assertIn('[00:01] 你好世界', body)
            # 确认无残留 .srt 或临时目录
            leftovers = [name for name in os.listdir(d) if name.endswith('.srt') or name.startswith('.vd_sub_')]
            self.assertEqual(leftovers, [])

    def test_inline_bilibili_subtitle_fallback(self):
        with tempfile.TemporaryDirectory() as d:
            info = {
                'id': 'BV1',
                'title': 'BiliInline',
                'subtitles': {'zh-Hans': [{'ext': 'srt', 'data': '1\n00:00:02,000 --> 00:00:04,000\n内联字幕内容\n'}]},
            }
            task, _ = self._run_sub_task(info, {}, out_dir=d)
            self.assertEqual(task.status, core.DONE)
            with open(task.filepath, 'r', encoding='utf-8') as f:
                self.assertIn('[00:02] 内联字幕内容', f.read())

    def test_multi_language_creates_separate_txt_files(self):
        with tempfile.TemporaryDirectory() as d:
            info = {
                'id': 'ml1',
                'title': 'Bilingual',
                'language': 'en',
                'subtitles': {
                    'zh-Hans': [{'ext': 'srt', 'url': 'https://x/zh.srt'}],
                    'en': [{'ext': 'srt', 'url': 'https://x/en.srt'}],
                },
            }
            payloads = {
                'zh-Hans': '1\n00:00:01,000 --> 00:00:02,000\n你好\n',
                'en': '1\n00:00:01,000 --> 00:00:02,000\nHello\n',
            }
            task, _ = self._run_sub_task(info, payloads, out_dir=d)
            self.assertEqual(task.status, core.DONE)
            self.assertTrue(task.filepath.endswith('.zh-Hans.txt'))
            self.assertEqual(len(task.attachments), 1)
            en_path = next(iter(task.attachments))
            self.assertTrue(en_path.endswith('.en.txt'))
            self.assertTrue(os.path.isfile(en_path))

    def test_existing_txt_returns_exists_when_not_overwrite(self):
        with tempfile.TemporaryDirectory() as d:
            existing = os.path.join(d, 'Already.txt')
            with open(existing, 'w', encoding='utf-8') as f:
                f.write('OLD')
            info = {
                'id': 'ex1',
                'title': 'Already',
                'subtitles': {'zh-Hans': [{'ext': 'srt', 'url': 'https://x/zh.srt'}]},
            }
            task, _ = self._run_sub_task(info, {'zh-Hans': '1\n00:00:01,000 --> 00:00:02,000\nNEW\n'}, overwrite=False, out_dir=d)
            self.assertEqual(task.status, core.EXISTS)
            with open(existing, 'r', encoding='utf-8') as f:
                self.assertEqual(f.read(), 'OLD')

    def test_no_subtitles_fails_cleanly(self):
        with tempfile.TemporaryDirectory() as d:
            info = {'id': 'ns1', 'title': 'NoSubs'}
            task, _ = self._run_sub_task(info, {}, out_dir=d)
            self.assertEqual(task.status, core.FAILED)
            self.assertIn('没有可用的字幕', task.error)
