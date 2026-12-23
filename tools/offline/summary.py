"""总结素材（仅文字稿 + 轻量音频智能回落）的离线测试。"""
import os
import sys
import tempfile
import threading
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from app import core
from app.config import Settings


class TranscriptFormatTest(unittest.TestCase):
    def test_markdown_header_and_list_structure(self):
        srt = (
            '1\n00:00:01,000 --> 00:00:03,000\n大家好\n\n'
            '2\n00:00:03,200 --> 00:00:06,000\n今天聊 AI 视频总结\n\n'
            '3\n00:00:35,000 --> 00:00:38,000\n第二段开始\n'
        )
        out = core.format_transcript(
            srt,
            title='测试视频',
            uploader='UP主',
            url='https://www.bilibili.com/video/BV1x4mfz1EjF/?spm_id_from=333.337&vd_source=abc123',
            duration=3661,
            lang_label='简中',
            description='第一行简介\n第二行简介',
        )
        self.assertIn('# 测试视频', out)
        self.assertIn('- **作者**：UP主', out)
        self.assertIn('- **时长**：1:01:01', out)
        self.assertIn('- **字幕**：简中', out)
        self.assertIn('- **链接**：https://www.bilibili.com/video/BV1x4mfz1EjF/', out)
        self.assertNotIn('spm_id_from', out)
        self.assertNotIn('vd_source', out)
        self.assertIn('> **简介**：第一行简介\n> 第二行简介', out)
        self.assertIn('\n---\n', out)
        self.assertIn('### 00:01\n\n- 大家好\n- 今天聊 AI 视频总结', out)
        self.assertIn('### 00:35\n\n- 第二段开始', out)
        self.assertNotIn('-->', out)
        self.assertTrue(out.endswith('\n'))

    def test_clean_video_url(self):
        self.assertEqual(
            core.clean_video_url(
                'https://www.bilibili.com/video/BV1x4mfz1EjF/?spm_id_from=333.337.top_right_bar_window_history.content.click&vd_source=9fe840d11ab76336917a00f24b653c27'
            ),
            'https://www.bilibili.com/video/BV1x4mfz1EjF/',
        )
        self.assertEqual(
            core.clean_video_url('https://www.bilibili.com/video/BV1x4mfz1EjF/?p=2&spm_id_from=333.788&vd_source=abc'),
            'https://www.bilibili.com/video/BV1x4mfz1EjF/?p=2',
        )
        self.assertEqual(
            core.clean_video_url('https://www.youtube.com/watch?v=dQw4w9WgXcQ&si=xyz&feature=youtu.be&t=42'),
            'https://www.youtube.com/watch?v=dQw4w9WgXcQ&t=42',
        )
        self.assertEqual(core.clean_video_url('  not-a-url  '), 'not-a-url')

    def test_description_cleaning_and_truncation(self):
        srt = '1\n00:00:01,000 --> 00:00:02,000\n正文\n'
        for empty_desc in ('', '   ', '-', '—', '--', '无', '暂无简介', '测试标题！'):
            out = core.format_transcript(srt, title='测试标题', description=empty_desc)
            self.assertNotIn('> **简介**', out, msg=f'should skip {empty_desc!r}')

        long_lines = [f'第{i}行 ' + ('甲' * 100) for i in range(1, 9)]
        out = core.format_transcript(srt, title='长简介', description='\n'.join(long_lines))
        self.assertIn('> **简介**：', out)
        self.assertIn('…', out)
        quote_lines = [ln for ln in out.splitlines() if ln.startswith('>')]
        self.assertLessEqual(len(quote_lines), 6)

    def test_pause_aware_section_splitting(self):
        # 1) 自然停顿 >= 1.2s 且已累积 >= 4 条时切节
        srt_pause = (
            '1\n00:00:00,000 --> 00:00:02,000\n第一句\n\n'
            '2\n00:00:02,100 --> 00:00:04,000\n第二句\n\n'
            '3\n00:00:04,100 --> 00:00:06,000\n第三句\n\n'
            '4\n00:00:06,100 --> 00:00:08,000\n第四句\n\n'
            '5\n00:00:09,500 --> 00:00:11,000\n停顿后新段落\n'
        )
        spans = core.parse_subtitle_spans(srt_pause)
        self.assertEqual(len(spans), 5)
        self.assertEqual(spans[0], (0.0, 2.0, '第一句'))
        self.assertEqual(spans[4], (9.5, 11.0, '停顿后新段落'))
        self.assertEqual(len(core.parse_subtitle_cues(srt_pause)), 5)
        out_pause = core.format_transcript(srt_pause)
        self.assertIn('### 00:00', out_pause)
        self.assertIn('### 00:09', out_pause)

        # 2) 大静音 gap >= 2.5s 立即切节
        srt_big_gap = (
            '1\n00:00:00,000 --> 00:00:02,000\n开场\n\n'
            '2\n00:00:05,000 --> 00:00:07,000\n换话题\n'
        )
        out_gap = core.format_transcript(srt_big_gap)
        self.assertIn('### 00:00\n\n- 开场', out_gap)
        self.assertIn('### 00:05\n\n- 换话题', out_gap)

        # 3) 快节奏无停顿无标点 B 站自动字幕：每句独立成行，不粘连，且受硬上限切段
        fast_blocks = []
        for i in range(16):
            st = i * 2
            en = st + 2
            fast_blocks.append(f'{i+1}\n00:00:{st:02d},000 --> 00:00:{en:02d},000\n第{i+1}条无标点短句\n')
        out_fast = core.format_transcript('\n'.join(fast_blocks))
        self.assertEqual(out_fast.count('\n- 第'), 16)
        self.assertGreaterEqual(out_fast.count('### '), 2)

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
        spans = core.parse_subtitle_spans(vtt)
        self.assertEqual([t for _, _, t in spans], [
            'Hello world & friends',
            'Welcome to Gemini',
            'Let us begin',
            'One hour later',
        ])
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
        self.assertIn('### 00:01\n\n- Hello world & friends\n- Welcome to Gemini\n- Let us begin', out)
        self.assertIn('### 1:00:05\n\n- One hour later', out)
        self.assertNotIn('<c>', out)
        self.assertNotIn('WEBVTT', out)

    def test_dialog_bullet_escape(self):
        srt = (
            '1\n00:00:01,000 --> 00:00:02,000\n- 你好\n\n'
            '2\n00:00:02,100 --> 00:00:03,000\n* 星号开头\n\n'
            '3\n00:00:03,100 --> 00:00:04,000\n+ 加号开头\n'
        )
        out = core.format_transcript(srt)
        self.assertIn('- — 你好', out)
        self.assertIn('- — 星号开头', out)
        self.assertIn('- — 加号开头', out)

    def test_plain_text_fallback(self):
        out = core.format_transcript('第一行文字\n{\\an8}第二行文字\n', title='无时间轴')
        self.assertIn('# 无时间轴', out)
        self.assertIn('- 第一行文字\n- 第二行文字\n', out)

    def test_ai_summary_prompt_and_payload(self):
        prompt = core.AI_SUMMARY_PROMPT
        self.assertNotIn('Gemini', prompt)
        for marker in (
            '严谨的研究助理',
            '默认使用简体中文输出',
            '分级纠错与防幻觉',
            '[疑似: 猜测词 / 原文: 字幕原词]',
            '按体量自适应，去噪保干',
            '区分事实与观点',
            '时间戳严谨',
            '若文字稿不含时间戳，则省略标注',
            '核心定位与主旨',
            '脉络拆解与论证逻辑',
            '视觉盲区提醒（需回看画面）',
            '结构化干货清单',
            '避免大段重复',
            '研究延伸（AI 辅助审视，与视频原意严格区分）',
            '请严格按以上要求处理下方文字稿：',
        ):
            self.assertIn(marker, prompt)
        payload = core.build_ai_summary_payload('  # 示例\n\n### 00:00\n\n- 你好  ')
        self.assertEqual(payload, f'{prompt}\n\n---\n\n# 示例\n\n### 00:00\n\n- 你好\n')
        self.assertEqual(core.build_ai_summary_payload('   '), prompt)

class SummaryOptionTest(unittest.TestCase):
    def test_build_options_sub_langs_default_unchanged(self):
        info = {
            'formats': [{'format_id': 'v1', 'ext': 'mp4', 'height': 720, 'vcodec': 'avc1', 'acodec': 'mp4a'}],
            'subtitles': {'zh-Hans': [{'ext': 'srt', 'url': 'https://x/s.srt'}]},
        }
        self.assertFalse(any(o.kind == 'subtitle' for o in core.build_options(info)))
        opts = core.build_options(info, sub_langs='zh_orig')
        sub_opts = [o for o in opts if o.kind == 'subtitle']
        self.assertEqual(len(sub_opts), 2)
        self.assertEqual(sub_opts[0].tag, '文字稿')
        self.assertEqual(sub_opts[0].format, 'subtitle')
        self.assertIn('仅文字稿', sub_opts[0].label)
        self.assertIn('简中', sub_opts[0].label)
        self.assertIn('MD', sub_opts[0].label)
        self.assertNotIn('附 AI 提示词', sub_opts[0].label)
        self.assertNotIn('TXT', sub_opts[0].label)
        self.assertEqual(sub_opts[0].convert, 'md')
        self.assertEqual(sub_opts[1].tag, '文字稿+提示词')
        self.assertEqual(sub_opts[1].format, 'subtitle_prompt')
        self.assertIn('仅文字稿（附 AI 提示词）', sub_opts[1].label)
        self.assertIn('简中', sub_opts[1].label)
        self.assertIn('MD', sub_opts[1].label)
        self.assertEqual(sub_opts[1].convert, 'md_prompt')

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
        picked = opts[core.pick_summary_option(opts)]
        self.assertEqual(picked.kind, 'subtitle')
        self.assertEqual(picked.convert, 'md')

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
        ext = info.get('ext') or 'md'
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

    def _run_sub_task(self, info, sub_payloads=None, overwrite=False, sub_langs='zh_orig', out_dir='', with_prompt=False):
        logs = []
        s = Settings(download_dir=out_dir, sub_langs=sub_langs, filename_template='title')
        mgr = self._make_manager(s, logs)
        opt = (
            core.QualityOption('仅文字稿（附 AI 提示词） · 简中 · MD', '文字稿+提示词', 'subtitle_prompt', 'subtitle', convert='md_prompt')
            if with_prompt else
            core.QualityOption('仅文字稿 · 简中 · MD', '文字稿', 'subtitle', 'subtitle', convert='md')
        )
        video = core.ParsedVideo(
            url=info.get('webpage_url') or 'https://example.com/v',
            info=info,
            title=info.get('title') or 'sample',
            platform='YouTube',
            duration=info.get('duration') or 60,
            uploader=info.get('uploader') or 'Alice',
            options=[opt],
        )
        task = core.DownloadTask(video, video.options[0], out_dir, save_cover=False)
        task.overwrite = overwrite
        task.save_subs = False
        task.save_danmaku = False
        task._settled = threading.Event()
        with mock.patch.object(core, 'new_ydl', lambda opts: _FakeYdl(opts, sub_payloads)), \
                mock.patch.object(core, 'site_cookies_fresh', lambda *a, **k: None), \
                mock.patch.object(core, 'fix_hls_subs', lambda _ydl, i, _langs, _opt: i), \
                mock.patch.object(mgr, '_network_again', lambda _t: True):
            mgr._download_subtitle(task)
        return task, logs

    def test_single_language_writes_clean_md_and_removes_temp_srt(self):
        with tempfile.TemporaryDirectory() as d:
            info = {
                'id': 'abc',
                'title': 'Demo',
                'uploader': 'Alice',
                'webpage_url': 'https://www.bilibili.com/video/BV1x4mfz1EjF/?spm_id_from=333.337&vd_source=xyz',
                'description': '演示视频简介',
                'duration': 45,
                'subtitles': {'zh-Hans': [{'ext': 'srt', 'url': 'https://x/zh.srt'}]},
            }
            srt = '1\n00:00:01,000 --> 00:00:03,000\n你好世界\n'
            task, _ = self._run_sub_task(info, {'zh-Hans': srt}, out_dir=d)
            self.assertEqual(task.status, core.DONE)
            self.assertTrue(task.filepath.endswith('.md'))
            self.assertTrue(os.path.isfile(task.filepath))
            with open(task.filepath, 'r', encoding='utf-8') as f:
                body = f.read()
            self.assertIn('# Demo', body)
            self.assertIn('> **简介**：演示视频简介', body)
            self.assertIn('- **链接**：https://www.bilibili.com/video/BV1x4mfz1EjF/', body)
            self.assertNotIn('spm_id_from', body)
            self.assertIn('### 00:01\n\n- 你好世界', body)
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
            self.assertTrue(task.filepath.endswith('.md'))
            with open(task.filepath, 'r', encoding='utf-8') as f:
                self.assertIn('### 00:02\n\n- 内联字幕内容', f.read())

    def test_multi_language_creates_separate_md_files(self):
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
            self.assertTrue(task.filepath.endswith('.zh-Hans.md'))
            self.assertEqual(len(task.attachments), 1)
            en_path = next(iter(task.attachments))
            self.assertTrue(en_path.endswith('.en.md'))
            self.assertTrue(os.path.isfile(en_path))

    def test_existing_md_returns_exists_when_not_overwrite(self):
        with tempfile.TemporaryDirectory() as d:
            existing = os.path.join(d, 'Already.md')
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

    def test_prompt_subtitle_writes_marked_md_and_coexists_with_plain(self):
        with tempfile.TemporaryDirectory() as d:
            info = {
                'id': 'abc',
                'title': 'Demo',
                'uploader': 'Alice',
                'webpage_url': 'https://www.bilibili.com/video/BV1x4mfz1EjF/?spm_id_from=333.337&vd_source=xyz',
                'description': '演示视频简介',
                'duration': 45,
                'subtitles': {'zh-Hans': [{'ext': 'srt', 'url': 'https://x/zh.srt'}]},
            }
            srt = '1\n00:00:01,000 --> 00:00:03,000\n你好世界\n'
            t_plain, _ = self._run_sub_task(info, {'zh-Hans': srt}, out_dir=d, with_prompt=False)
            t_prompt, _ = self._run_sub_task(info, {'zh-Hans': srt}, out_dir=d, with_prompt=True)
            self.assertEqual(t_plain.status, core.DONE)
            self.assertEqual(t_prompt.status, core.DONE)
            self.assertTrue(t_plain.filepath.endswith('Demo.md'))
            self.assertTrue(t_prompt.filepath.endswith('Demo [AI提示词].md'))
            with open(t_plain.filepath, 'r', encoding='utf-8') as f:
                plain_body = f.read()
            with open(t_prompt.filepath, 'r', encoding='utf-8') as f:
                prompt_body = f.read()
            self.assertNotIn(core.AI_SUMMARY_PROMPT, plain_body)
            self.assertTrue(prompt_body.startswith(core.AI_SUMMARY_PROMPT))
            for marker in ('# Demo', '> **简介**：演示视频简介', '- **链接**：https://www.bilibili.com/video/BV1x4mfz1EjF/', '### 00:01\n\n- 你好世界'):
                self.assertIn(marker, plain_body)
                self.assertIn(marker, prompt_body)
            t_dup, _ = self._run_sub_task(info, {'zh-Hans': srt}, overwrite=False, out_dir=d, with_prompt=True)
            self.assertEqual(t_dup.status, core.EXISTS)

    def test_multi_language_prompt_subtitle_uses_prompt_mark(self):
        with tempfile.TemporaryDirectory() as d:
            info = {
                'id': 'ml2',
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
            task, _ = self._run_sub_task(info, payloads, out_dir=d, with_prompt=True)
            self.assertEqual(task.status, core.DONE)
            self.assertTrue(task.filepath.endswith('Bilingual [AI提示词].zh-Hans.md'))
            en_path = next(iter(task.attachments))
            self.assertTrue(en_path.endswith('Bilingual [AI提示词].en.md'))
            for fp, text in ((task.filepath, '- 你好'), (en_path, '- Hello')):
                with open(fp, 'r', encoding='utf-8') as f:
                    body = f.read()
                self.assertTrue(body.startswith(core.AI_SUMMARY_PROMPT))
                self.assertIn(text, body)

    def test_no_subtitles_fails_cleanly(self):
        with tempfile.TemporaryDirectory() as d:
            info = {'id': 'ns1', 'title': 'NoSubs'}
            task, _ = self._run_sub_task(info, {}, out_dir=d)
            self.assertEqual(task.status, core.FAILED)
            self.assertIn('没有可用的字幕', task.error)


class _FakeAndroidCallback:
    def __init__(self, cancelled=False):
        self._cancelled = cancelled
        self.stages = []

    def on_progress(self, done, total, speed, stage):
        self.stages.append(stage)

    def is_cancelled(self):
        return self._cancelled


class AndroidTranscriptBridgeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import json
        cls.json = json
        bridge_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), 'android', 'app', 'src', 'main', 'python')
        if bridge_dir not in sys.path:
            sys.path.insert(0, bridge_dir)
        import android_bridge as b
        import parse_results as results
        cls.b = b
        cls.results = results

    def test_phone_options_include_both_transcript_options(self):
        info = {
            'id': 'p1',
            'title': 'PhoneSub',
            'formats': [{'format_id': 'v1', 'ext': 'mp4', 'height': 720, 'vcodec': 'avc1', 'acodec': 'mp4a.40.2'}],
            'subtitles': {'zh-Hans': [{'ext': 'srt', 'url': 'https://x/s.srt'}]},
        }
        saved = self.b._core
        self.b._core = core
        try:
            _, opts = self.b._phone_options(info)
        finally:
            self.b._core = saved
        sub_opts = [o for o in opts if o.kind == 'subtitle']
        self.assertEqual([o.convert for o in sub_opts], ['md', 'md_prompt'])
        self.assertIn('仅文字稿', sub_opts[0].label)
        self.assertIn('仅文字稿（附 AI 提示词）', sub_opts[1].label)

    def test_android_download_transcript_plain_and_prompt(self):
        info = {
            'id': 'BV1p',
            'title': 'PhoneTranscript',
            'uploader': 'Bob',
            'webpage_url': 'https://www.bilibili.com/video/BV1p/?spm_id_from=333&vd_source=zzz',
            'description': '安卓端简介',
            'duration': 30,
            'subtitles': {'zh-Hans': [{'ext': 'srt', 'data': '1\n00:00:01,000 --> 00:00:03,000\n手机端文字稿测试\n'}]},
        }
        opts = [
            core.QualityOption('仅文字稿 · 简中 · MD', '文字稿', 'subtitle', 'subtitle', convert='md'),
            core.QualityOption('仅文字稿（附 AI 提示词） · 简中 · MD', '文字稿+提示词', 'subtitle_prompt', 'subtitle', convert='md_prompt'),
        ]
        key = self.results.remember(video=(info, opts))
        self.addCleanup(self.results.release_result, key)
        saved_core = self.b._core
        self.b._core = core
        try:
            with tempfile.TemporaryDirectory() as d, \
                    mock.patch.object(core, 'new_ydl', lambda o: _FakeYdl(o, {})), \
                    mock.patch.object(core, 'fix_hls_subs', lambda _ydl, i, _langs, _opt: i):
                r_plain = self.json.loads(self.b.download(key, 0, d, _FakeAndroidCallback()))
                self.assertTrue(r_plain['transcript'])
                self.assertFalse(r_plain['with_prompt'])
                with open(r_plain['files'][0], 'r', encoding='utf-8') as f:
                    plain_body = f.read()
                self.assertNotIn(core.AI_SUMMARY_PROMPT, plain_body)
                self.assertIn('# PhoneTranscript', plain_body)
                self.assertIn('> **简介**：安卓端简介', plain_body)
                self.assertIn('### 00:01\n\n- 手机端文字稿测试', plain_body)

                r_prompt = self.json.loads(self.b.download(key, 1, d, _FakeAndroidCallback()))
                self.assertTrue(r_prompt['transcript'])
                self.assertTrue(r_prompt['with_prompt'])
                with open(r_prompt['files'][0], 'r', encoding='utf-8') as f:
                    prompt_body = f.read()
                self.assertTrue(prompt_body.startswith(core.AI_SUMMARY_PROMPT))
                self.assertIn('### 00:01\n\n- 手机端文字稿测试', prompt_body)
        finally:
            self.b._core = saved_core

    def test_android_ai_summary_prompt_is_idempotent(self):
        saved_core = self.b._core
        self.b._core = core
        try:
            once = self.b.ai_summary_prompt('# 标题\n\n- 你好')
            twice = self.b.ai_summary_prompt(once)
            self.assertTrue(once.startswith(core.AI_SUMMARY_PROMPT))
            self.assertEqual(once, twice)
        finally:
            self.b._core = saved_core

    def test_android_app_check_uses_fork_repo(self):
        from app import app_update
        with mock.patch.object(app_update, 'resolve_update_repo', lambda: 'alice/link-downloader-summary'), \
                mock.patch.object(app_update, 'check', return_value={'version': '2.9.2-summary.3'}) as m:
            out = self.json.loads(self.b.app_check('2.9.2-summary.2'))
        m.assert_called_once_with('android', '2.9.2-summary.2', repo='alice/link-downloader-summary')
        self.assertTrue(out['ok'])
        self.assertEqual(out['version'], '2.9.2-summary.3')
        with mock.patch.object(app_update, 'resolve_update_repo', lambda: ''):
            empty = self.json.loads(self.b.app_check('2.9.2-summary.2'))
        self.assertEqual(empty, {'ok': True, 'version': ''})
