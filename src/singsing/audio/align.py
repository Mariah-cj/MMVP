"""本地离线中文歌唱歌词强制对齐引擎（faster-whisper + 拼音感知全局序列对齐）。

核心优势：
1. 零错别字保证：严格以用户提供的纯文本歌词为 Ground Truth，绝不输出 ASR 错字；
2. 零 2.3GB PyTorch 冗余依赖：直接使用 faster-whisper (CTranslate2) 在本机离线运行；
3. 拼音同音字容错：唱歌常出现同音/近音识别偏移（如「游入/流入」「这里/这理」），
   通过 pypinyin 音节级全局 Needleman-Wunsch 动态规划精准锚定每一句与每一字时间戳；
4. 轻唱/哼唱插值兜底：对 ASR 漏听的柔声哼唱（如 hu~）自动按锚点单调插值并加呼吸留白。
"""

from __future__ import annotations

import os
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path

from pypinyin import Style, lazy_pinyin
from rich.console import Console

from singsing.audio.extract import prepare_vocal_track_for_alignment, probe_media_duration
from singsing.config import REPO_ROOT
from singsing.schemas import LyricLine, WordTiming

console = Console()

DEFAULT_HF_CACHE = REPO_ROOT / ".ml" / "hf-cache"

# 匹配 LRC 时间标签，例如 [01:12.34] 或 [00:05.2]
_LRC_LINE_RE = re.compile(r"^(?:\[(\d{1,2}):(\d{2}(?:\.\d{1,3})?)\])+\s*(.*)$")
_LRC_TAG_RE = re.compile(r"\[(\d{1,2}):(\d{2}(?:\.\d{1,3})?)\]")
# 匹配 SRT / WebVTT 时间轴行，例如 00:01:12,340 --> 00:01:15,800 或 01:12.340 --> 01:15.800
_SUB_TIME_RE = re.compile(
    r"^\s*(?:(\d{1,2}):)?(\d{1,2}):(\d{2})[,.](\d{1,3})\s*-->\s*(?:(\d{1,2}):)?(\d{1,2}):(\d{2})[,.](\d{1,3})"
)
_HTML_TAG_RE = re.compile(r"<[^>]+>")
# 段落注释标记（如 [主歌]、[副歌]、# 注释）
_SECTION_RE = re.compile(r"^[\[\(【（].*[\]\)】）]$")
# 匹配可对齐字符：中文汉字、英文字母、数字
_ALIGN_TOKEN_RE = re.compile(r"[\u4e00-\u9fff]|[a-zA-Z0-9]+")


@dataclass(frozen=True)
class AlignmentResult:
    """歌词强制对齐结果与质检指标。"""

    lyrics: list[LyricLine]
    audio_duration: float
    matched_units: int
    total_units: int
    backend: str
    raw_asr_text: str

    @property
    def match_ratio(self) -> float:
        return round(self.matched_units / max(1, self.total_units), 3)


def _parse_sub_timestamp(h: str | None, m: str, s: str, ms: str) -> float:
    hours = int(h) if h is not None else 0
    mins = int(m)
    secs = int(s)
    millis = int(ms.ljust(3, "0")[:3])
    return hours * 3600.0 + mins * 60.0 + secs + millis / 1000.0


def _parse_srt_or_vtt(raw: str, total_duration: float | None = None) -> tuple[list[str], list[LyricLine]] | None:
    """解析标准 SRT 或 WebVTT 时间轴字幕/歌词文件。"""
    blocks = re.split(r"\r?\n\s*\r?\n+", raw.strip())
    entries: list[tuple[float, float, str]] = []
    for blk in blocks:
        lines = [ln.strip() for ln in blk.splitlines() if ln.strip()]
        if not lines:
            continue
        first_upper = lines[0].upper()
        if first_upper.startswith("WEBVTT") or first_upper.startswith("NOTE"):
            continue
        time_idx = -1
        tm = None
        for idx, ln in enumerate(lines[:2]):
            m = _SUB_TIME_RE.match(ln)
            if m:
                time_idx = idx
                tm = m
                break
        if tm is None:
            continue
        t0 = _parse_sub_timestamp(tm.group(1), tm.group(2), tm.group(3), tm.group(4))
        t1 = _parse_sub_timestamp(tm.group(5), tm.group(6), tm.group(7), tm.group(8))
        body_lines = [_HTML_TAG_RE.sub("", ln).strip() for ln in lines[time_idx + 1 :]]
        body = " ".join(ln for ln in body_lines if ln).strip()
        if not body:
            continue
        entries.append((t0, max(t0 + 0.25, t1), body))

    if not entries:
        return None

    entries.sort(key=lambda x: x[0])
    clean_lines: list[str] = []
    timed: list[LyricLine] = []
    for i, (t0, t1, body) in enumerate(entries):
        if total_duration is not None:
            if t0 >= total_duration:
                continue
            t1 = min(total_duration, t1)
        if timed and t0 < timed[-1].end:
            # 若存在轻微重叠，收紧前一句结尾确保严格单调不交叉
            prev = timed[-1]
            if t0 > prev.start + 0.15:
                timed[-1] = LyricLine(index=prev.index, start=prev.start, end=round(t0 - 0.02, 3), text=prev.text)
            else:
                t0 = prev.end + 0.02
                t1 = max(t0 + 0.25, t1)
        if total_duration is not None:
            t1 = min(total_duration, t1)
        if t1 <= t0:
            continue
        idx_out = len(timed)
        clean_lines.append(body)
        timed.append(LyricLine(index=idx_out, start=round(t0, 3), end=round(t1, 3), text=body))

    if not timed:
        return None
    return clean_lines, timed


def parse_lyrics_input(
    *,
    lyrics_path: Path | str | None = None,
    lyrics_text: str | None = None,
    total_duration: float | None = None,
) -> tuple[list[str], list[LyricLine] | None]:
    """解析用户输入的纯文本歌词（每行一句）或 LRC / SRT / VTT 时间轴歌词文件。

    Returns:
        (clean_lines, pre_timed_lines)
        - 若输入是纯文本，返回 (lines, None)；
        - 若输入是带时间戳的 LRC/SRT/VTT，同时返回解析好的 LyricLine 列表供直接载入。
    """
    if lyrics_text is None:
        if lyrics_path is None:
            raise ValueError("必须提供 lyrics_path 或 lyrics_text。")
        raw = Path(lyrics_path).read_text(encoding="utf-8-sig")
    else:
        raw = lyrics_text

    # 优先识别 SRT / WebVTT 时间轴字幕/歌词
    sub_parsed = _parse_srt_or_vtt(raw, total_duration=total_duration)
    if sub_parsed is not None:
        return sub_parsed

    raw_lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]

    # 先尝试识别是否为带时间戳的 LRC
    lrc_entries: list[tuple[float, str]] = []
    for ln in raw_lines:
        m = _LRC_LINE_RE.match(ln)
        if m:
            body = m.group(3).strip()
            if not body:
                continue
            for mm, ss in _LRC_TAG_RE.findall(ln):
                t = int(mm) * 60.0 + float(ss)
                lrc_entries.append((t, body))

    if len(lrc_entries) >= 2:
        lrc_entries.sort(key=lambda x: x[0])
        clean_lines = [body for _, body in lrc_entries]
        timed: list[LyricLine] = []
        for i, (t0, body) in enumerate(lrc_entries):
            if i + 1 < len(lrc_entries):
                t1 = max(t0 + 0.5, lrc_entries[i + 1][0] - 0.08)
            else:
                end_cap = total_duration if total_duration is not None else (t0 + 4.0)
                t1 = max(t0 + 0.8, min(end_cap, t0 + 4.5))
            timed.append(LyricLine(index=i, start=round(t0, 3), end=round(t1, 3), text=body))
        return clean_lines, timed

    # 标准纯文本歌词：过滤空行、注释行与 [副歌] 段落标签
    clean_lines: list[str] = []
    for ln in raw_lines:
        if ln.startswith("#") or ln.startswith("//"):
            continue
        if _SECTION_RE.match(ln):
            continue
        # 去掉行首意外残留的编号（如 "1. 我记得"）
        ln = re.sub(r"^\d+[\.、\)]\s*", "", ln).strip()
        if ln:
            clean_lines.append(ln)

    if not clean_lines:
        raise ValueError("歌词内容为空，请提供至少一句有效歌词。")
    return clean_lines, None


def _unit_pinyin(unit: str) -> str:
    """将单个汉字或英文词归一化为无声调拼音/小写串，用于同音字匹配。"""
    if len(unit) == 1 and "\u4e00" <= unit <= "\u9fff":
        py = lazy_pinyin(unit, style=Style.NORMAL)
        return py[0].lower() if py else unit.lower()
    return unit.lower()


def _tokenize_line(text: str) -> list[str]:
    """把单行歌词拆分为对齐原子单元（单个汉字或完整英文/拟声词如 hu）。"""
    return _ALIGN_TOKEN_RE.findall(text)


@dataclass(frozen=True)
class _TimedUnit:
    text: str
    pinyin: str
    start: float
    end: float


def _flatten_asr_words(words: list[tuple[str, float, float]]) -> list[_TimedUnit]:
    """将 faster-whisper 输出的词级时间戳细分为单字/词级时间序列。"""
    units: list[_TimedUnit] = []
    for raw_w, t0, t1 in words:
        toks = _tokenize_line(raw_w)
        if not toks:
            continue
        dur = max(0.04, t1 - t0)
        step = dur / len(toks)
        for i, tok in enumerate(toks):
            u0 = t0 + i * step
            u1 = t0 + (i + 1) * step
            units.append(_TimedUnit(text=tok, pinyin=_unit_pinyin(tok), start=u0, end=u1))
    return units


def _unit_similarity(ref_u: tuple[str, str], asr_u: _TimedUnit) -> float:
    """计算参考歌词单元与 ASR 识别单元的匹配得分（支持中文同音字/近音字容错）。"""
    r_txt, r_py = ref_u
    if r_txt.lower() == asr_u.text.lower():
        return 3.6
    if r_py == asr_u.pinyin:
        return 2.5
    # 常见平翘舌 / 前后鼻音 / 边鼻音近音容错（如 l/n, z/zh, c/ch, s/sh, in/ing, en/eng）
    def _fuzzy(py: str) -> str:
        s = py
        for a, b in (("zh", "z"), ("ch", "c"), ("sh", "s"), ("ing", "in"), ("eng", "en"), ("ang", "an")):
            s = s.replace(a, b)
        if s.startswith("l"):
            s = "n" + s[1:]
        return s

    if len(r_py) >= 2 and _fuzzy(r_py) == _fuzzy(asr_u.pinyin):
        return 1.5
    # 歌唱连音常弱化声母（如 游/流 you/liu），韵母同族给温和正分帮助锚定
    r_tail = r_py[-2:] if len(r_py) >= 2 else r_py
    a_tail = asr_u.pinyin[-2:] if len(asr_u.pinyin) >= 2 else asr_u.pinyin
    if len(r_tail) == 2 and (r_tail == a_tail or {r_tail, a_tail} <= {"ou", "iu"}):
        return 0.8
    return -0.9


def align_units_dp(
    lines: list[str],
    asr_words: list[tuple[str, float, float]],
    audio_duration: float,
) -> tuple[list[LyricLine], int, int]:
    """核心纯算法强制对齐：Needleman-Wunsch 全局动态规划 + 单调锚点插值 + 呼吸感收边。

    该函数与 Whisper 推理完全解耦，可直接独立单元测试。
    """
    ref_units: list[tuple[int, str, str]] = []  # (line_idx, text, pinyin)
    line_unit_ranges: list[tuple[int, int]] = []
    for li, line in enumerate(lines):
        toks = _tokenize_line(line)
        if not toks:
            toks = [line.strip()]
        s_idx = len(ref_units)
        for tok in toks:
            ref_units.append((li, tok, _unit_pinyin(tok)))
        line_unit_ranges.append((s_idx, len(ref_units)))

    asr_units = _flatten_asr_words(asr_words)
    n = len(ref_units)
    m = len(asr_units)

    # 若 ASR 完全没有输出，按字数比例均匀兜底分布
    if m == 0:
        step = audio_duration / max(1, n)
        out_lines: list[LyricLine] = []
        for li, (a, b) in enumerate(line_unit_ranges):
            t0 = round(a * step, 3)
            t1 = round(max(t0 + 0.5, b * step - 0.05), 3)
            out_lines.append(LyricLine(index=li, start=t0, end=min(audio_duration, t1), text=lines[li]))
        return out_lines, 0, n

    # 全局序列对齐 DP（允许 ASR 头部/尾部多余静音词以较低代价跳过）
    gap_ref = -1.1  # 跳过参考字（漏听）
    gap_asr = -0.65  # 跳过 ASR 多余字（幻觉/杂音）

    dp = [[0.0] * (m + 1) for _ in range(n + 1)]
    bt = [[0] * (m + 1) for _ in range(n + 1)]  # 1=diag, 2=up(skip ref), 3=left(skip asr)
    for i in range(1, n + 1):
        dp[i][0] = i * gap_ref
        bt[i][0] = 2
    for j in range(1, m + 1):
        dp[0][j] = j * gap_asr
        bt[0][j] = 3

    for i in range(1, n + 1):
        ru = (ref_units[i - 1][1], ref_units[i - 1][2])
        row_dp = dp[i]
        prev_dp = dp[i - 1]
        row_bt = bt[i]
        for j in range(1, m + 1):
            sc = _unit_similarity(ru, asr_units[j - 1])
            d_val = prev_dp[j - 1] + sc
            u_val = prev_dp[j] + gap_ref
            l_val = row_dp[j - 1] + gap_asr
            if d_val >= u_val and d_val >= l_val:
                row_dp[j] = d_val
                row_bt[j] = 1
            elif u_val >= l_val:
                row_dp[j] = u_val
                row_bt[j] = 2
            else:
                row_dp[j] = l_val
                row_bt[j] = 3

    # 回溯：只采纳正分匹配（精确/同音/近音）作为可信时间锚点
    matched: list[tuple[float, float] | None] = [None] * n
    i, j = n, m
    matched_count = 0
    while i > 0 and j > 0:
        move = bt[i][j]
        if move == 1:
            ru = (ref_units[i - 1][1], ref_units[i - 1][2])
            if _unit_similarity(ru, asr_units[j - 1]) > 0.0:
                matched[i - 1] = (asr_units[j - 1].start, asr_units[j - 1].end)
                matched_count += 1
            i -= 1
            j -= 1
        elif move == 2:
            i -= 1
        else:
            j -= 1

    # 单调插值补全未命中的轻唱/哼唱单元
    anchor_indices = [idx for idx, val in enumerate(matched) if val is not None]
    resolved: list[tuple[float, float]] = [(0.0, 0.1)] * n

    if not anchor_indices:
        step = audio_duration / max(1, n)
        for idx in range(n):
            resolved[idx] = (idx * step, (idx + 1) * step)
    else:
        for idx in anchor_indices:
            assert matched[idx] is not None
            resolved[idx] = matched[idx]

        # 头部未命中单元：在 [0, first_anchor.start] 间按常规唱速倒推
        first_a = anchor_indices[0]
        if first_a > 0:
            a_start = resolved[first_a][0]
            est_span = min(a_start, first_a * 0.42)
            t_begin = max(0.0, a_start - est_span)
            step = max(0.05, (a_start - t_begin) / first_a)
            for k in range(first_a):
                resolved[k] = (t_begin + k * step, t_begin + (k + 1) * step)

        # 中间未命中单元：优先把跨句换气留白保留在句间，让未命中字紧贴各自所属句的锚点
        for p_idx in range(len(anchor_indices) - 1):
            a0 = anchor_indices[p_idx]
            a1 = anchor_indices[p_idx + 1]
            if a1 - a0 > 1:
                t0 = resolved[a0][1]
                t1 = max(t0 + 0.05 * (a1 - a0 - 1), resolved[a1][0])
                gap_cnt = a1 - a0 - 1
                line0 = ref_units[a0][0]
                line1 = ref_units[a1][0]
                # 若两个锚点跨句且空白大于正常唱速，按各自所属行分别靠拢前/后锚点，不跨句拉扯
                if line0 != line1 and (t1 - t0) > gap_cnt * 0.40:
                    prev_group = [k for k in range(a0 + 1, a1) if ref_units[k][0] == line0]
                    next_group = [k for k in range(a0 + 1, a1) if ref_units[k][0] == line1]
                    mid_group = [k for k in range(a0 + 1, a1) if ref_units[k][0] not in (line0, line1)]
                    char_dur = min(0.32, (t1 - t0) / (gap_cnt + 1.5))
                    cur = t0
                    for k in prev_group:
                        resolved[k] = (cur, cur + char_dur)
                        cur += char_dur
                    end_cur = t1
                    for k in reversed(next_group):
                        resolved[k] = (end_cur - char_dur, end_cur)
                        end_cur -= char_dur
                    if mid_group:
                        m_step = max(0.05, (end_cur - cur) / len(mid_group))
                        for m_i, k in enumerate(mid_group):
                            resolved[k] = (cur + m_i * m_step, cur + (m_i + 1) * m_step)
                else:
                    step = (t1 - t0) / gap_cnt
                    for offset in range(1, a1 - a0):
                        u0 = t0 + (offset - 1) * step
                        u1 = t0 + offset * step
                        resolved[a0 + offset] = (u0, u1)

        # 尾部未命中单元：在 [last_anchor.end, audio_duration] 间按常规唱速推演
        last_a = anchor_indices[-1]
        if last_a < n - 1:
            tail_cnt = n - 1 - last_a
            a_end = resolved[last_a][1]
            est_span = min(max(0.1, audio_duration - a_end), tail_cnt * 0.42)
            step = max(0.05, est_span / tail_cnt)
            for offset in range(1, tail_cnt + 1):
                u0 = min(audio_duration - 0.02, a_end + (offset - 1) * step)
                u1 = min(audio_duration, a_end + offset * step)
                resolved[last_a + offset] = (u0, max(u0 + 0.02, u1))

    # 汇总为逐句 LyricLine（含逐字 WordTiming + 呼吸感收边 + 严格单调无重叠）
    result_lines: list[LyricLine] = []
    raw_bounds: list[tuple[float, float, list[WordTiming]]] = []
    for li, (a, b) in enumerate(line_unit_ranges):
        words_out: list[WordTiming] = []
        for idx in range(a, b):
            u0, u1 = resolved[idx]
            u0 = max(0.0, min(audio_duration - 0.02, u0))
            u1 = max(u0 + 0.02, min(audio_duration, u1))
            words_out.append(WordTiming(word=ref_units[idx][1], start=round(u0, 3), end=round(u1, 3)))
        l_start = words_out[0].start
        l_end = max(l_start + 0.35, words_out[-1].end)
        raw_bounds.append((l_start, min(audio_duration, l_end), words_out))

    # 施加柔和提前淡入 (-0.06s) 与尾音保留 (+0.16s)，但绝不侵占下一句起点
    for li, (s0, e0, words_out) in enumerate(raw_bounds):
        prev_end = result_lines[-1].end if result_lines else 0.0
        next_start = raw_bounds[li + 1][0] if li + 1 < len(raw_bounds) else audio_duration

        s = max(prev_end, s0 - 0.06)
        e = min(audio_duration, e0 + 0.16)
        if li + 1 < len(raw_bounds):
            e = min(e, max(s + 0.25, next_start - 0.04))
        if e <= s:
            e = min(audio_duration, s + 0.25)

        result_lines.append(
            LyricLine(
                index=li,
                start=round(s, 3),
                end=round(e, 3),
                text=lines[li],
                words=words_out,
            )
        )

    return result_lines, matched_count, n


def _load_faster_whisper_model(model_size: str, device: str, cache_dir: Path):
    """加载本地 faster-whisper 模型（缓存至项目内 .ml/hf-cache，优先 GPU 并自动回退 CPU）。"""
    os.environ.setdefault("HF_ENDPOINT", "https://huggingface.co")
    os.environ.setdefault("HF_HUB_CACHE", str(cache_dir))
    cache_dir.mkdir(parents=True, exist_ok=True)

    # 若本机独立 Conda/ML 环境存在 CUDA/cuDNN DLL，预注册便于 CTranslate2 CUDA 直接命中
    nv_candidates = [
        Path(r"C:\Users\MCJ\miniconda3\envs\singsing-ml\Lib\site-packages\nvidia"),
        REPO_ROOT / ".ml" / "FasterLivePortrait" / ".venv" / "Lib" / "site-packages" / "nvidia",
    ]
    ml_py_env = os.environ.get("SINGSING_ML_PYTHON", "").strip()
    if ml_py_env:
        nv_candidates.insert(0, Path(ml_py_env).resolve().parent / "Lib" / "site-packages" / "nvidia")
    for fl_nv in nv_candidates:
        if fl_nv.exists():
            bins = [str(p / "bin") for p in fl_nv.iterdir() if (p / "bin").is_dir()]
            if bins:
                os.environ["PATH"] = os.pathsep.join(bins) + os.pathsep + os.environ.get("PATH", "")
                for b in bins:
                    if hasattr(os, "add_dll_directory"):
                        os.add_dll_directory(b)

    from faster_whisper import WhisperModel

    candidates: list[tuple[str, str]]
    if device == "cpu":
        candidates = [("cpu", "int8")]
    elif device == "cuda":
        candidates = [("cuda", "float16"), ("cuda", "int8_float16")]
    else:
        candidates = [("cuda", "float16"), ("cpu", "int8")]

    last_err: Exception | None = None
    for dev, ctype in candidates:
        try:
            model = WhisperModel(model_size, device=dev, compute_type=ctype, download_root=str(cache_dir))
            return model, f"faster-whisper/{model_size} ({dev}, {ctype})"
        except Exception as exc:  # noqa: BLE001
            last_err = exc
            console.print(f"[yellow]设备 {dev}({ctype}) 初始化失败，尝试回退... ({exc})[/yellow]")

    raise RuntimeError(f"无法初始化 faster-whisper 模型 {model_size}: {last_err}")


def align_lyrics_local(
    audio_path: Path | str,
    lines: list[str],
    *,
    model_size: str = "small",
    language: str = "zh",
    device: str = "auto",
    cache_dir: Path = DEFAULT_HF_CACHE,
    separate_vocals: bool = False,
) -> AlignmentResult:
    """使用本地离线 faster-whisper 对纯文本中文歌词执行高精度强制对齐。"""
    src = Path(audio_path).resolve()
    audio_duration = probe_media_duration(src)

    with tempfile.TemporaryDirectory(prefix="singsing_align_") as tmpdir:
        vocal_wav = prepare_vocal_track_for_alignment(
            src,
            Path(tmpdir) / "vocals_16k.wav",
            separate_vocals=separate_vocals,
        )

        console.print(f"[cyan]正在加载本地离线对齐模型[/cyan] (`{model_size}`, 缓存目录: {cache_dir})...")
        model, backend = _load_faster_whisper_model(model_size=model_size, device=device, cache_dir=cache_dir)

        # 将准确歌词作为 initial_prompt 引导 Whisper 解码与跨注意力对齐，显著提升歌唱识别精度
        prompt = "以下是中文翻唱歌曲的准确歌词，请按唱词逐字识别：\n" + "，".join(lines)
        console.print(f"[cyan]正在执行本地离线歌词对齐[/cyan] ({backend}, 时长 {audio_duration:.2f}s)...")

        def _run_transcribe(mdl):
            segs, _info = mdl.transcribe(
                str(vocal_wav),
                language=language,
                initial_prompt=prompt,
                word_timestamps=True,
                vad_filter=False,
                beam_size=5,
                condition_on_previous_text=True,
            )
            words_acc: list[tuple[str, float, float]] = []
            text_parts: list[str] = []
            for seg in segs:
                text_parts.append(seg.text.strip())
                if seg.words:
                    for w in seg.words:
                        if w.word and w.word.strip():
                            words_acc.append((w.word.strip(), float(w.start), float(w.end)))
                elif seg.text.strip():
                    words_acc.append((seg.text.strip(), float(seg.start), float(seg.end)))
            return words_acc, " ".join(text_parts)

        try:
            asr_words, raw_text = _run_transcribe(model)
        except Exception as exc:  # noqa: BLE001
            # 若运行时因 cuDNN 版本缺失在推理期抛错，自动回退到 CPU INT8 重试一次
            if "cpu" not in backend:
                console.print(f"[yellow]GPU 推理期触发运行时依赖回退 ({exc})，自动切换 CPU INT8 完成离线对齐...[/yellow]")
                model, backend = _load_faster_whisper_model(model_size=model_size, device="cpu", cache_dir=cache_dir)
                asr_words, raw_text = _run_transcribe(model)
            else:
                raise

    aligned_lines, matched_units, total_units = align_units_dp(lines, asr_words, audio_duration)
    return AlignmentResult(
        lyrics=aligned_lines,
        audio_duration=audio_duration,
        matched_units=matched_units,
        total_units=total_units,
        backend=backend,
        raw_asr_text=raw_text,
    )
