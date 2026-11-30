"""Find the most exciting moments in a VOD.

Score per second = loudness spike (streamer yelling / explosions / hype)
                 + scene-change activity (fast action).
The top-scoring peaks become clips, padded with build-up before the peak.
"""
import json
import subprocess
from pathlib import Path

import numpy as np

SR = 8000  # audio sample rate used for analysis (low = fast)


def duration(video: Path) -> float:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "json", str(video)], capture_output=True, text=True, check=True)
    return float(json.loads(out.stdout)["format"]["duration"])


def _loudness_per_second(video: Path) -> np.ndarray:
    raw = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(video), "-vn", "-ac", "1",
         "-ar", str(SR), "-f", "s16le", "-"], capture_output=True, check=True).stdout
    audio = np.frombuffer(raw, dtype=np.int16).astype(np.float32)
    n = len(audio) // SR
    if n == 0:
        return np.zeros(1)
    secs = audio[: n * SR].reshape(n, SR)
    rms = np.sqrt((secs ** 2).mean(axis=1)) + 1e-6
    return 20 * np.log10(rms)  # dB


def _scene_changes_per_second(video: Path, n: int) -> np.ndarray:
    """Count scene cuts per second (cheap: analyses a low-res, 4fps copy)."""
    proc = subprocess.run(
        ["ffmpeg", "-v", "info", "-i", str(video), "-an",
         "-vf", "fps=4,scale=160:-2,select='gt(scene,0.3)',showinfo",
         "-f", "null", "-"], capture_output=True, text=True)
    counts = np.zeros(n)
    for line in proc.stderr.splitlines():
        if "pts_time:" in line:
            t = float(line.split("pts_time:")[1].split()[0])
            if int(t) < n:
                counts[int(t)] += 1
    return counts


def _smooth(x: np.ndarray, k: int) -> np.ndarray:
    """Moving average with edge padding (no fake spikes at the start/end)."""
    if len(x) < 2:
        return x.copy()
    k = min(k, len(x))
    pad = np.pad(x, (k // 2, k - 1 - k // 2), mode="edge")
    return np.convolve(pad, np.ones(k) / k, mode="valid")


def _zscore(x: np.ndarray) -> np.ndarray:
    return (x - x.mean()) / (x.std() + 1e-6)


def find(video: Path, count: int, min_s: int, max_s: int,
         pre_roll: int, min_gap: int, boost: list[float] | None = None) -> list[tuple[float, float, float]]:
    """Return [(start, end, score)] sorted by start time.
    boost = seconds (relative to this media file) that viewers pointed at in comments ("1:23:45 😂");
    the moments just after those times get a strong score bonus."""
    loud = _loudness_per_second(video)
    n = len(loud)
    scenes = _scene_changes_per_second(video, n)

    # Excitement = sudden loudness compared to the surrounding 30s + action.
    baseline = _smooth(loud, 30)
    spike = loud - baseline
    score = 0.7 * _zscore(spike) + 0.3 * _zscore(_smooth(scenes, 5))
    score = _smooth(score, 3)
    for t in boost or []:
        t = int(t)
        if 0 <= t < n:
            score[max(0, t - 3):min(n, t + 25)] += 2.5   # comment timestamps usually mark the start of the moment

    picks: list[tuple[float, float, float]] = []
    peaks: list[int] = []
    for peak in np.argsort(score)[::-1]:
        if len(picks) >= count or score[peak] < 0.8:  # stop at boring moments
            break
        if any(abs(int(peak) - p) < min_gap for p in peaks):
            continue
        # Clip length: longer when excitement stays high after the peak.
        tail = 0
        while peak + tail < n - 1 and score[peak + tail] > 0.5 and tail < max_s:
            tail += 1
        length = int(np.clip(pre_roll + tail + 6, min_s, max_s))
        start = max(0, peak - pre_roll)
        end = min(n, start + length)
        if end - start < min_s:
            continue
        picks.append((float(start), float(end), float(score[peak])))
        peaks.append(int(peak))

    return sorted(picks)
