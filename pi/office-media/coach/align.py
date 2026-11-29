"""Where in a known recording a few seconds of live audio come from.

The coach records what goes to the SMSL (the track, plus the guitar on top)
and matches it against the stored recording of the track. That gives the song
position as heard, including any playback delay, without asking Music
Assistant.

Features are onsets in 8 log-spaced bands, 20 ms apart: the rhythm of the
record survives a guitar played over it better than its spectrum does.
"""

import itertools

import numpy as np

RATE = 48000
HOP = 960                 # 20 ms
FFT = 2048
BAND_EDGES_HZ = np.geomspace(100, 8000, 9)
# Correlation peak, in standard deviations above the median, below which a match is rejected.
MIN_CONFIDENCE = 6.0
# Mean per-band correlation of the window with the reference at the peak. On
# 2026-11-28 the track with a guitar played over it scored 0.68-0.91 and the
# guitar alone 0.17-0.41, with peak confidences that passed MIN_CONFIDENCE.
MIN_LOCAL_CORRELATION = 0.55

_FREQS = np.fft.rfftfreq(FFT, 1 / RATE)
_BAND_BINS = [np.flatnonzero((_FREQS >= lo) & (_FREQS < hi)) for lo, hi in itertools.pairwise(BAND_EDGES_HZ)]
_WINDOW = np.hanning(FFT)


def features(x):
    """(frames, 8) band onsets of mono audio x at RATE, one row per HOP samples."""
    n = max(0, (len(x) - FFT) // HOP + 1)
    if n < 2:
        return np.zeros((0, len(_BAND_BINS)))
    idx = np.arange(FFT)[None, :] + HOP * np.arange(n)[:, None]
    spec = np.abs(np.fft.rfft(x[idx] * _WINDOW, axis=1)) ** 2
    energy = np.log(np.stack([spec[:, b].sum(axis=1) for b in _BAND_BINS], axis=1) + 1e-12)
    onsets = np.maximum(np.diff(energy, axis=0, prepend=energy[:1]), 0.0)
    return onsets


def _standardize(f):
    sd = f.std(axis=0)
    return (f - f.mean(axis=0)) / np.where(sd > 0, sd, 1.0)


class Aligner:
    """Locates live feature windows in a reference recording's features."""

    def __init__(self, reference_features):
        if len(reference_features) == 0:
            raise ValueError("reference has no frames")
        self.ref = _standardize(reference_features)

    def locate(self, live_features):
        """(seconds into the reference where the window starts, confidence), or (None, confidence).

        A match needs both a distinct correlation peak and MIN_LOCAL_CORRELATION there.
        """
        m, n = len(live_features), len(self.ref)
        if m < 50 or m >= n:
            raise ValueError(f"live window has {m} frames; need 50 to {n - 1}")
        live = _standardize(live_features)
        size = 1 << int(np.ceil(np.log2(n + m)))
        corr = np.zeros(n - m + 1)
        for b in range(self.ref.shape[1]):
            full = np.fft.irfft(np.fft.rfft(self.ref[:, b], size) * np.conj(np.fft.rfft(live[:, b], size)), size)
            corr += full[: n - m + 1]
        k = int(np.argmax(corr))
        spread = corr.std()
        confidence = float((corr[k] - np.median(corr)) / spread) if spread > 0 else 0.0
        if confidence < MIN_CONFIDENCE or self.local_correlation(live, k) < MIN_LOCAL_CORRELATION:
            return None, confidence
        return k * HOP / RATE, confidence

    def local_correlation(self, live, k):
        """Mean over bands of the correlation between standardized live features and the reference from frame k."""
        ref = self.ref[k:k + len(live)]
        ref = ref - ref.mean(axis=0)
        live = live - live.mean(axis=0)
        denom = np.linalg.norm(ref, axis=0) * np.linalg.norm(live, axis=0)
        return float(np.mean(np.sum(ref * live, axis=0) / np.where(denom > 0, denom, np.inf)))
