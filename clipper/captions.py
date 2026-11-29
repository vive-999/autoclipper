"""Auto-captions (Whisper) + on-screen title/credit, written as one .ass subtitle file."""
import re
from pathlib import Path

_model = None


def _patch_av():
    """Newer PyAV removed the `metadata_errors` argument that some faster-whisper versions pass."""
    try:
        import av
        if getattr(av.open, "_autoclipper", False):
            return
        orig = av.open

        def safe_open(*a, **k):
            try:
                return orig(*a, **k)
            except TypeError as e:
                if "metadata_errors" in str(e):
                    k.pop("metadata_errors", None)
                    return orig(*a, **k)
                raise
        safe_open._autoclipper = True
        av.open = safe_open
        import faster_whisper.audio as fwa
        if hasattr(fwa, "av"):
            fwa.av.open = safe_open
    except Exception:
        pass


def _whisper(model_name: str):
    global _model
    if _model is None:
        import os
        os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
        _patch_av()
        from faster_whisper import WhisperModel
        _model = WhisperModel(model_name, device="auto", compute_type="int8")
    return _model


def transcribe_words(clip: Path, model_name: str, language=None):
    """Return [(start, end, word)] for the clip."""
    segments, _ = _whisper(model_name).transcribe(
        str(clip), language=language, word_timestamps=True, vad_filter=True)
    words = []
    for seg in segments:
        for w in seg.words or []:
            text = w.word.strip()
            if text:
                words.append((w.start, w.end, text))
    return words


def _ts(t: float) -> str:
    h, rem = divmod(max(t, 0), 3600)
    m, s = divmod(rem, 60)
    return f"{int(h)}:{int(m):02d}:{s:05.2f}"


def _clean(text: str) -> str:
    """Drop emoji / symbols the subtitle renderer can't draw, escape braces."""
    text = re.sub(r"[^\w\s\.,!?'\"&:%#@\-ऀ-ॿ]", "", text)
    return text.replace("{", "(").replace("}", ")").strip()


def write_ass(path: Path, words, duration: float, title: str, credit: str,
              w: int, h: int, font: str, title_on: bool):
    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {w}
PlayResY: {h}
WrapStyle: 0

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Cap,{font},92,&H00FFFFFF,&H00FFFFFF,&H00000000,&H64000000,-1,0,0,0,100,100,0,0,1,6,2,5,60,60,0,1
Style: Title,{font},78,&H0000F0FF,&H00FFFFFF,&H00000000,&H00000000,-1,0,0,0,100,100,0,0,1,6,0,8,60,60,170,1
Style: Credit,{font},48,&H00FFFFFF,&H00FFFFFF,&H00000000,&H00000000,-1,0,0,0,100,100,0,0,1,4,0,2,60,60,150,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    lines = []
    if title_on and title:
        lines.append(f"Dialogue: 1,{_ts(0)},{_ts(duration)},Title,,0,0,0,,{_clean(title)}")
    if credit:
        lines.append(f"Dialogue: 1,{_ts(0)},{_ts(duration)},Credit,,0,0,0,,{_clean(credit)}")

    # Captions: 3 words at a time, placed just under the gameplay (y = 70%).
    pos = f"{{\\pos({w // 2},{int(h * 0.70)})}}"
    for i in range(0, len(words), 3):
        chunk = words[i:i + 3]
        text = _clean(" ".join(x[2] for x in chunk)).upper()
        if text:
            lines.append(f"Dialogue: 0,{_ts(chunk[0][0])},{_ts(chunk[-1][1] + 0.05)},Cap,,0,0,0,,{pos}{text}")

    path.write_text(header + "\n".join(lines) + "\n", encoding="utf-8")
