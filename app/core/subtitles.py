"""字幕"""
import html
import re
import urllib.parse
from concurrent.futures import ThreadPoolExecutor


# 语言代码各网站写法不一样（zh-CN / zh-cn / zh_CN，TED 全是小写）：一律按小写、用「-」连接来认
SUB_ZH = ('zh-hans', 'zh-cn', 'zh-hans-cn', 'cmn-hans', 'chs', 'zh', 'zh-sg', 'zho', 'chi', 'cmn', 'ai-zh',
          'zh-hant', 'zh-tw', 'zh-hk', 'zh-hant-tw', 'zh-hant-hk', 'cmn-hant', 'cht')
SUB_NAMES = {'zh-hans': '简中', 'zh-cn': '简中', 'zh-hans-cn': '简中', 'cmn-hans': '简中', 'chs': '简中', 'zh': '中文', 'zh-sg': '简中',
             'zho': '中文', 'chi': '中文', 'cmn': '中文', 'ai-zh': 'AI中文', 'zh-hant': '繁中', 'zh-tw': '繁中', 'zh-hk': '繁中',
             'zh-hant-tw': '繁中', 'zh-hant-hk': '繁中', 'cmn-hant': '繁中', 'cht': '繁中',
             'en': '英文', 'ja': '日文', 'ko': '韩文', 'fr': '法文', 'de': '德文', 'es': '西文', 'ru': '俄文', 'pt': '葡文', 'it': '意文',
             'ar': '阿拉伯文', 'th': '泰文', 'vi': '越南文', 'id': '印尼文', 'ms': '马来文', 'tr': '土耳其文', 'hi': '印地文',
             'pl': '波兰文', 'nl': '荷兰文', 'uk': '乌克兰文'}
_ALL_SUBS = 20              # 「全部」最多下几种（TED 一个视频有 60 多种）


def _lang_key(lang):
    return lang.lower().replace('_', '-')


def _zh_sub(langs):
    """这些语言里最合适的中文（简体优先），没有返回 None"""
    by_key = {_lang_key(k): k for k in langs}
    return next((by_key[z] for z in SUB_ZH if z in by_key), None)


def sub_name(lang, auto=False):
    base = _lang_key(lang[:-5] if lang.endswith('-orig') else lang)
    name = SUB_NAMES.get(base) or SUB_NAMES.get(base.split('-')[0]) or lang
    return name + ('(自动)' if auto else '')


def _orig_lang(info):
    """视频原来说的是什么语言（en、ja…），不知道返回空的。有的网站只写在声音那条格式上，选中的格式不是它时 info 里就没有"""
    lang = info.get('language')
    if not lang:
        marked = [f for f in info.get('formats') or [] if f.get('language')]
        top = max((f.get('language_preference') or -1 for f in marked), default=-1)
        langs = {_lang_key(f['language']).split('-')[0] for f in marked if (f.get('language_preference') or -1) == top}
        lang = langs.pop() if len(langs) == 1 else ''           # 好几种语言的配音、没说哪个是原声：不猜
    return _lang_key(lang).split('-')[0]


def pick_subtitles(info, mode='zh_orig'):
    """按设置挑选要下载的字幕：返回 (人工字幕语言, 自动/机翻字幕语言)。"""
    subs = {k: v for k, v in (info.get('subtitles') or {}).items() if k not in ('danmaku', 'live_chat')}
    auto = info.get('automatic_captions') or {}
    zh = _zh_sub(subs)
    orig = _orig_lang(info)
    if mode == 'all':           # 太多的时候先保证有中文和原语言
        first = [zh, next((x for x in subs if _lang_key(x).split('-')[0] == orig), None),
                 next((x for x in subs if _lang_key(x).split('-')[0] == 'en'), None)]
        return list(dict.fromkeys([x for x in first if x] + list(subs)))[:_ALL_SUBS], []
    human, autos = [], []
    if zh:
        human.append(zh)
    else:
        a = next((lang for lang in ('zh-Hans', 'zh-CN', 'zh-Hant') if lang in auto), None)
        if a:
            autos.append(a)
    if (mode == 'zh_orig' or not (human or autos)) and orig and orig != 'zh':
        o = next((lang for lang in subs if _lang_key(lang) == orig), None) \
            or next((lang for lang in subs if _lang_key(lang).split('-')[0] == orig), None)
        if o:
            human.append(o)
        else:
            a = next((lang for lang in (f'{orig}-orig', orig) if lang in auto), None)
            if a:
                autos.append(a)
    if not (human or autos) and subs:
        human.append(next(iter(subs)))
    return human, autos


_CUE_RE = re.compile(r'((?:\d+:)?\d{2}:\d{2}[.,]\d{3})[ \t]+-->[ \t]+((?:\d+:)?\d{2}:\d{2}[.,]\d{3})[^\n]*\n(.*?)(?=\n\s*\n|\Z)', re.S)


def _hls_srt(playlist, fetch, offset):
    """一段一段的 HLS 字幕拼成 SRT。offset：每个断点后面的字幕时间要不要加上断点的位置。
    不是这种情况（没有断点、自己写了时间对照）返回 None，交给 yt-dlp"""
    if '#EXT-X-DISCONTINUITY' not in playlist.replace('#EXT-X-DISCONTINUITY-SEQUENCE', '') or '#EXT-X-STREAM-INF' in playlist:
        return None
    t = base = dur = 0.0
    segs = []                           # (地址, 这一段的时间从哪算起)
    for line in playlist.splitlines():
        line = line.strip()
        if line.startswith('#EXTINF:'):
            dur = float(re.match(r'#EXTINF:\s*([\d.]+)', line).group(1))
        elif line == '#EXT-X-DISCONTINUITY':
            base = t
        elif line.startswith('#EXT-X-KEY') and 'METHOD=NONE' not in line:
            return None
        elif line and not line.startswith('#'):
            segs.append((line, base))
            t += dur

    def sec(x):
        h, m, s = ('0:' + x if x.count(':') == 1 else x).replace(',', '.').split(':')
        return int(h) * 3600 + int(m) * 60 + float(s)

    def stamp(x):
        ms = round(x * 1000)
        return f'{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}'

    with ThreadPoolExecutor(6) as pool:
        texts = list(pool.map(lambda s: fetch(s[0]), segs))
    if any('X-TIMESTAMP-MAP' in x for x in texts):
        return None
    cues = {}                           # 跨两段的字幕两段里都有，只留一条
    for text, (_, base) in zip(texts, segs):
        for a, b, body in _CUE_RE.findall(text.replace('\r\n', '\n').replace('\r', '\n')):
            body = html.unescape(re.sub(r'</?(?!/?[ibu]>)[^>\n]*>', '', body)).replace('\xa0', ' ').strip()
            a, b = sec(a), sec(b)
            if body and b - a > 0.01:
                cues[(a + (base if offset else 0), b + (base if offset else 0), body)] = None
    return ''.join(f'{i}\n{stamp(a)} --> {stamp(b)}\n{body}\n\n' for i, (a, b, body) in enumerate(sorted(cues), 1)) or None


def fix_hls_subs(ydl, info, langs, option):
    """片头和正片分开做、拼在一起放的网站（TED 全站都是）：正片的字幕从正片开头算时间，yt-dlp 照原样拼起来，
    结果片头多长、字幕就早多久，第一句还会和占位的空字幕粘在一起。这种字幕自己拼好，换成现成的内容。
    TED 的 MP4 直链没有片头：下的是直链时不往后挪。返回 info（要改时是新的一份）"""
    from yt_dlp.networking import Request
    subs = info.get('subtitles') or {}
    fmt = next((f for f in info.get('formats') or [] if option.streams and f.get('format_id') == option.streams[0][0]), {})
    hls = (fmt.get('protocol') or '').startswith('m3u8')
    fixed = {}
    for lang in langs:
        e = (subs.get(lang) or [{}])[-1]
        if not (e.get('protocol') or '').startswith('m3u8') or e.get('ext') != 'vtt' or any(x.get('ext') == 'srt' for x in subs[lang]):
            continue
        try:
            def fetch(url):
                return ydl.urlopen(Request(url, headers=e.get('http_headers') or {})).read().decode('utf-8-sig', 'replace')
            text = _hls_srt(fetch(e['url']), lambda u, e=e, fetch=fetch: fetch(urllib.parse.urljoin(e['url'], u)), hls)
        except Exception as ex:  # noqa: BLE001 - 拼不成就还是交给 yt-dlp
            ydl.write_debug(f'字幕 {lang} 没拼成：{ex}')
            continue
        if text:
            fixed[lang] = [{'ext': 'srt', 'data': text}]
    return {**info, 'subtitles': {**subs, **fixed}} if fixed else info


BURNED_MARK = ' [弹幕版]'          # 弹幕版的文件名最后加的
PROMPT_MARK = ' [AI提示词]'        # 附带 AI 总结提示词的文字稿文件名后缀


def has_danmaku(info):
    return 'danmaku' in (info.get('subtitles') or {})


_ASS_TAG_RE = re.compile(r'\{\\[^}]*\}')
_ANY_TAG_RE = re.compile(r'<[^>\n]*>')
_WS_RE = re.compile(r'[ \t]+')
_VTT_SKIP_PREFIXES = ('WEBVTT', 'NOTE', 'STYLE', 'REGION', 'Kind:', 'Language:')
_TRACKING_PREFIXES = ('utm_', 'spm_', 'share_', 'xsec_')
_TRACKING_KEYS = frozenset({
    'vd_source', 'from_spmid', 'bbid', 'buvid', 'is_story_h5', 'unique_k',
    'plat_id', 'si', 'feature', 'pp', 'fbclid', 'gclid', 'yclid', 'igshid',
    'igsh', 'ref_src', 'ref_url', 'mc_cid', 'mc_eid', 'apptime', 'appname',
})
_DESC_EMPTY_MARKS = frozenset({'-', '—', '--', '无', '暂无简介'})
_PUNCT_STRIP_RE = re.compile(r'[\s\u3000\.,!?;:，。！？；：、（）()【】\[\]"\'“”‘’·—_-]+')
_SENTENCE_END_CHARS = '。！？.!?…；;'

AI_SUMMARY_PROMPT = (
    '你是一位严谨的研究助理。请阅读下方视频文字稿（含顶部的视频标题与简介），站在**学习者与研究者**的视角，输出一份高信息密度的结构化笔记。默认使用简体中文输出，专有名词、工具名、代码与关键参数保留英文原文。\n\n'
    '### 执行原则\n'
    '1. **分级纠错与防幻觉**：文字稿可能来自自动语音字幕（含谐音错词、漏标点，或中英混杂时把专有名词误识为普通英文单词/中文谐音）。请结合标题、简介与上下文静默修正**高确定性**错误（无需列出纠错过程）；对**无法确定原意**的术语、人名、工具名或数据，严禁臆测补全，必须标注为 `[疑似: 猜测词 / 原文: 字幕原词]`。严格忠于原文，不得编造视频未提及的细节。\n'
    '2. **按体量自适应，去噪保干**：自动跳过寒暄、过渡口水话、重复铺垫与广告植入；对核心内容**严禁过度压缩**，保留具体数据指标、推导逻辑、实操细节与反例，避免“介绍了几种优化方法”这类空泛概括。同时按视频类型与长度灵活详略——非论证类（如工具清单、操作教程）或原文未展开的维度**直接省略，严禁为凑结构而脑补**。\n'
    '3. **区分事实与观点**：明确区分说话人引用的**客观事实/实测数据**与**个人观点/推测**，保留关键结论的**适用前提与限制条件**。\n'
    '4. **时间戳严谨**：正文与提醒中引用的时间戳**只能使用文字稿中实际出现的小节标记**（如 `[00:17]`），严禁自行推算或编造未出现的秒数；若文字稿不含时间戳，则省略标注。\n\n'
    '### 输出结构\n'
    '1. **核心定位与主旨**\n'
    '   - **核心问题**：用 1 句话概括视频试图解决的核心问题或探讨的主题。\n'
    '   - **核心结论**：用 1–5 句话（视视频体量定）提炼最终论点与核心结论。\n\n'
    '2. **脉络拆解与论证逻辑**\n'
    '   - 按**逻辑模块**（而非机械按时间切分）提炼要点，关键节点标注对应小节时间戳。\n'
    '   - 对包含论证或方案分析的内容，写清**“结论 + 底层逻辑/依据 + 权衡取舍（Trade-off）或边界条件”**；若为纯清单/步骤类视频，则按分类或流程清晰展开，不硬凑论证。\n'
    '   - 若视频对多个工具、方案或概念做了横向比较，直接用 **Markdown 表格**整理对比维度。\n\n'
    '3. **视觉盲区提醒（需回看画面）**\n'
    '   - 仅筛选**不看画面就会丢失关键信息或无法复现**的片段（如架构图、数据图表、具体代码/参数、界面操作步骤等），标注对应小节时间戳及需查看的内容；若纯靠文字已可完整理解，则写“无明显画面依赖”。\n\n'
    '4. **结构化干货清单**（侧重可复用的实体与速查索引；按实际内容提取，无则省略；若第 2 部分已完整展开流程或清单，此处仅做精炼索引或省略，避免大段重复）\n'
    '   - **核心概念/框架**：重点解释的新术语、模型或心智模型。\n'
    '   - **工具/项目/参考源**：提及的具体工具、代码仓库、论文、书籍或案例。\n'
    '   - **关键数据/操作步骤**：具体指标、参数或可复现的流程。\n'
    '   - **避坑点/常见误区**：说话人强调的易错点或反直觉教训。\n\n'
    '5. **研究延伸（AI 辅助审视，与视频原意严格区分）**\n'
    '   - 按需给出 1–3 条高价值提示：优先指出视频中**缺乏充分证据的论断**或**未展开的局限性**；若为纯实操/清单类视频且无明显论证漏洞，改为给出最值得顺藤摸瓜查证的关键词或对比方向，不硬凑套话。\n\n'
    '请严格按以上要求处理下方文字稿：'
)

def build_ai_summary_payload(transcript_text):
    """把内置通用 AI 总结提示词与文字稿拼成可直接粘贴给任意 AI/Agent 的完整内容。"""
    body = (transcript_text or '').strip()
    if not body:
        return AI_SUMMARY_PROMPT
    return f'{AI_SUMMARY_PROMPT}\n\n---\n\n{body}\n'


def clean_video_url(url):
    """移除视频链接中常见的追踪参数，保留分 P、时间戳等有效定位参数。"""
    raw = (url or '').strip()
    if not raw:
        return ''
    parts = urllib.parse.urlsplit(raw)
    if parts.scheme.lower() not in ('http', 'https'):
        return raw
    kept = []
    for k, v in urllib.parse.parse_qsl(parts.query, keep_blank_values=False):
        kl = k.lower()
        if kl in _TRACKING_KEYS or kl.startswith(_TRACKING_PREFIXES):
            continue
        kept.append((k, v))
    query = urllib.parse.urlencode(kept)
    return urllib.parse.urlunsplit((parts.scheme, parts.netloc, parts.path, query, parts.fragment))


def _clean_description(description, title='', max_chars=400, max_lines=6):
    """清洗视频简介并格式化为单块 Markdown 引用，过滤空值与标题重复。"""
    text = (description or '').replace('\r\n', '\n').replace('\r', '\n')
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if not lines:
        return ''
    joined = '\n'.join(lines)
    if joined in _DESC_EMPTY_MARKS:
        return ''
    if title:
        norm_title = _PUNCT_STRIP_RE.sub('', title).lower()
        norm_desc = _PUNCT_STRIP_RE.sub('', joined).lower()
        if norm_title and norm_desc == norm_title:
            return ''
    kept = []
    total = 0
    truncated = False
    for ln in lines:
        if len(kept) >= max_lines:
            truncated = True
            break
        remain = max_chars - total
        if remain <= 0:
            truncated = True
            break
        if len(ln) > remain:
            kept.append(ln[:remain].rstrip())
            truncated = True
            break
        kept.append(ln)
        total += len(ln)
    if truncated and kept:
        kept[-1] = kept[-1].rstrip('。….,，;； ') + '…'
    out = [f'> **简介**：{kept[0]}']
    for ln in kept[1:]:
        out.append(f'> {ln}')
    return '\n'.join(out)


def _fmt_ts(sec):
    sec = max(0, int(sec))
    h, m, s = sec // 3600, (sec % 3600) // 60, sec % 60
    return f'{h}:{m:02d}:{s:02d}' if h else f'{m:02d}:{s:02d}'


def _parse_cue_sec(token):
    parts = token.replace(',', '.').split(':')
    if len(parts) == 2:
        h, m, s = 0, int(parts[0]), float(parts[1])
    else:
        h, m, s = int(parts[0]), int(parts[1]), float(parts[2])
    return h * 3600 + m * 60 + s


def _clean_sub_line(line):
    line = _ASS_TAG_RE.sub('', line)
    line = _ANY_TAG_RE.sub('', line)
    line = html.unescape(line).replace('\xa0', ' ')
    return _WS_RE.sub(' ', line).strip()


def _fmt_cue_bullet(text):
    if text.startswith(('- ', '* ', '+ ')):
        text = '— ' + text[2:]
    return f'- {text}'


def parse_subtitle_spans(raw_text):
    """解析 SRT / WebVTT 为有序的 [(开始秒, 结束秒, 文本), ...]，自动去重滚动字幕。"""
    text = (raw_text or '').lstrip('\ufeff').replace('\r\n', '\n').replace('\r', '\n')
    spans = []
    recent = []
    for block in re.split(r'\n{2,}', text):
        stripped = block.strip()
        if not stripped or stripped.startswith(_VTT_SKIP_PREFIXES):
            continue
        m = _CUE_RE.search(block)
        if not m:
            continue
        start = _parse_cue_sec(m.group(1))
        end = max(start, _parse_cue_sec(m.group(2)))
        raw_lines = [_clean_sub_line(ln) for ln in m.group(3).split('\n')]
        lines = [ln for ln in raw_lines if ln]
        if not lines:
            continue
        # 跳过与最近输出行尾部重叠的滚动字幕前缀（如两行滑动窗口）
        skip = 0
        max_k = min(len(lines), len(recent))
        for k in range(max_k, 0, -1):
            if lines[:k] == recent[-k:]:
                skip = k
                break
        lines = lines[skip:]
        for line in lines:
            if spans:
                prev_start, prev_end, prev_text = spans[-1]
                if line == prev_text:
                    spans[-1] = (prev_start, max(prev_end, end), prev_text)
                    continue
                if line.startswith(prev_text) and start - prev_start < 2.5:
                    spans[-1] = (prev_start, max(prev_end, end), line)
                    if recent:
                        recent[-1] = line
                    else:
                        recent.append(line)
                    continue
            spans.append((start, end, line))
            recent.append(line)
            if len(recent) > 4:
                recent.pop(0)
    return spans


def parse_subtitle_cues(raw_text):
    """解析 SRT / WebVTT 为有序的 [(开始秒, 文本), ...]，向后兼容旧调用方。"""
    return [(start, text) for start, _end, text in parse_subtitle_spans(raw_text)]


def format_transcript(raw_text, *, title='', uploader='', url='', duration=0, lang_label='', description=''):
    """把 SRT/VTT 清洗为高可读性的 Markdown 文字稿（人眼易读，也适合直接发给任意 AI/Agent 总结）。"""
    header_blocks = []
    if title and title.strip():
        header_blocks.append(f'# {title.strip()}')
    meta = []
    if uploader and uploader.strip():
        meta.append(f'- **作者**：{uploader.strip()}')
    if duration and duration > 0:
        meta.append(f'- **时长**：{_fmt_ts(duration)}')
    if lang_label and lang_label.strip():
        meta.append(f'- **字幕**：{lang_label.strip()}')
    cleaned_url = clean_video_url(url)
    if cleaned_url:
        meta.append(f'- **链接**：{cleaned_url}')
    if meta:
        header_blocks.append('\n'.join(meta))
    desc_block = _clean_description(description, title=title)
    if desc_block:
        header_blocks.append(desc_block)
    prefix = ('\n\n'.join(header_blocks) + '\n\n---\n\n') if header_blocks else ''

    spans = parse_subtitle_spans(raw_text)
    if not spans:
        raw_lines = [_clean_sub_line(ln) for ln in (raw_text or '').lstrip('\ufeff').splitlines()]
        body_lines = [ln for ln in raw_lines if ln and not ln.startswith(_VTT_SKIP_PREFIXES)]
        return prefix + '\n'.join(_fmt_cue_bullet(ln) for ln in body_lines) + ('\n' if body_lines else '')

    sections = []
    sec_start, prev_end, first_text = spans[0]
    sec_lines = [_fmt_cue_bullet(first_text)]
    prev_text = first_text
    for cue_start, cue_end, cue_text in spans[1:]:
        gap = max(0.0, cue_start - prev_end)
        elapsed = cue_start - sec_start
        line_count = len(sec_lines)
        ended_sentence = bool(prev_text) and prev_text[-1] in _SENTENCE_END_CHARS
        should_break = (
            gap >= 2.5
            or (gap >= 1.2 and (elapsed >= 15.0 or line_count >= 4))
            or ((elapsed >= 30.0 or line_count >= 10) and (gap >= 0.35 or ended_sentence))
            or elapsed >= 45.0
            or line_count >= 14
        )
        if should_break:
            sections.append(f'### {_fmt_ts(sec_start)}\n\n' + '\n'.join(sec_lines))
            sec_start = cue_start
            sec_lines = [_fmt_cue_bullet(cue_text)]
        else:
            sec_lines.append(_fmt_cue_bullet(cue_text))
        prev_end = max(prev_end, cue_end)
        prev_text = cue_text
    sections.append(f'### {_fmt_ts(sec_start)}\n\n' + '\n'.join(sec_lines))
    return prefix + '\n\n'.join(sections) + '\n'
