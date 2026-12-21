"""Tempo estimation for performance mode.

Segment model: segments split at large inter-onset gaps; per-segment bpm from
the median inter-onset interval. Within a segment the tempo may now drift:
``estimate_tempo_map`` fits a linear bpm-over-time curve and attaches it to the segment when the fit
materially beats the constant-bpm median and the drift stays inside a sane
ratio band; otherwise the segment keeps the legacy constant bpm and the IOI
spread surfaces as a weak-confidence warning, never silent mangling.
"""

from __future__ import annotations

import itertools
import statistics
from dataclasses import dataclass
from fractions import Fraction

from engines.performance import PerformanceDocument, TempoEvent
from services.pipeline.midi_import import DEFAULT_TEMPO_BPM

_GAP_FACTOR = 1.5  # a gap > 1.5 × local median IOI starts a new segment
_MIN_NOTES = 4     # below this, the estimate is not trustworthy
_IOI_VARIANCE_FACTOR = 0.35  # stdev/median above this → weak
# rubato curve detection: a drift fit needs enough intervals to
# beat noise, must explain materially more variance than the constant median,
# and the drift it claims must stay musically sane
_MIN_CURVE_NOTES = 8        # onsets per segment below which no curve is fitted
_DRIFT_FRACTION = 0.15      # |bpm_end - bpm_start| ≥ 15% of the mean → drift
_FIT_IMPROVEMENT = 0.5      # linear fit must halve the constant model's RSS
_RATIO_BAND = (0.5, 2.0)    # end/start bpm ratio inside one segment
_BPM_RANGE = (40.0, 240.0)  # curve endpoints must stay in the musical range


CurvePoint = tuple[float, float]  # (sec, bpm), sec absolute and increasing


@dataclass(frozen=True)
class TempoSegment:
    """One gap-delimited stretch of performance time.

    ``bpm`` is the representative scalar (median-IOI estimate, or the mean of
    the curve endpoints for a curved segment) kept for summaries and reports.
    ``curve`` is the optional in-segment tempo curve: (sec, bpm)
    control points in absolute seconds, spanning the whole segment
    ([start_sec, end_sec]); None means the legacy steady-tempo segment, and
    every artefact/serialisation stays byte-identical to v1 when it is absent.
    """

    start_sec: float
    end_sec: float
    bpm: float
    note_count: int
    weak: bool
    curve: tuple[CurvePoint, ...] | None = None

    def __post_init__(self) -> None:
        if self.curve is None:
            return
        curve = self.curve
        if len(curve) < 2:
            raise ValueError("curve needs at least two control points")
        if curve[0][0] != self.start_sec or curve[-1][0] != self.end_sec:
            raise ValueError("curve must span [startSec, endSec]")
        for _sec, bpm in curve:
            if bpm <= 0:
                raise ValueError("curve bpm must be positive")
        for (s1, _), (s2, _) in itertools.pairwise(curve):
            if s2 <= s1:
                raise ValueError("curve control seconds must strictly increase")

    def as_dict(self) -> dict:
        payload: dict = {
            "startSec": self.start_sec,
            "endSec": self.end_sec,
            "bpm": self.bpm,
            "noteCount": self.note_count,
            "weak": self.weak,
        }
        if self.curve is not None:
            # optional field (tempo-map-1 schema): omitted entirely for the
            # legacy constant shape so v1 artefacts stay byte-identical
            payload["curve"] = [[sec, bpm] for sec, bpm in self.curve]
        return payload

    @classmethod
    def from_dict(cls, payload: dict) -> TempoSegment:
        curve = payload.get("curve")
        return cls(
            start_sec=payload["startSec"],
            end_sec=payload["endSec"],
            bpm=payload["bpm"],
            note_count=payload["noteCount"],
            weak=payload["weak"],
            curve=tuple((sec, bpm) for sec, bpm in curve) if curve is not None else None,
        )


def _exact(value: float) -> Fraction:
    """Parse a performance-time value exactly (same discipline as
    engines/deterministic/quantise.py)."""
    return Fraction(str(value))


def beats_between(
    segment: TempoSegment, start_sec: float, end_sec: float
) -> Fraction:
    """Exact musical beats elapsed between two absolute seconds under a
    segment's tempo: constant-bpm scaling for a curve-less
    segment; for a curve, the closed-form integral of the piecewise-linear
    bpm over time (bpm linear in t → beats quadratic in t). Fractions
    throughout — no float residue may reach a notation boundary because floats are read via ``str`` to preserve decimal literals.

    Raises ValueError when end precedes start (callers quantise note
    onsets/offsets, which are non-decreasing).
    """
    if end_sec < start_sec:
        raise ValueError("end_sec must be >= start_sec")
    if segment.curve is None:
        elapsed = _exact(end_sec) - _exact(start_sec)
        return elapsed * _exact(segment.bpm) / 60
    total = Fraction(0)
    curve = segment.curve
    cursor = _exact(start_sec)
    target = _exact(end_sec)
    if target <= _exact(curve[0][0]):
        # entirely before the first control point: clamp to its bpm
        return (target - cursor) * _exact(curve[0][1]) / 60
    if cursor < _exact(curve[0][0]):
        total += (_exact(curve[0][0]) - cursor) * _exact(curve[0][1]) / 60
        cursor = _exact(curve[0][0])
    for (s0, b0), (s1, b1) in itertools.pairwise(curve):
        seg_start, seg_end = _exact(s0), _exact(s1)
        if target <= seg_start:
            break
        lo, hi = max(cursor, seg_start), min(target, seg_end)
        if hi <= lo:
            continue
        if s1 == s0:  # excluded by __post_init__; guard the division anyway
            total += (hi - lo) * _exact(b0) / 60
        else:
            span = seg_end - seg_start
            db = _exact(b1) - _exact(b0)
            # ∫ bpm dt over [lo, hi] with bpm(t) = b0 + db·(t - s0)/span
            width = hi - lo
            total += _exact(b0) * width / 60
            total += db * (hi - seg_start) ** 2 / (2 * span) / 60
            total -= db * (lo - seg_start) ** 2 / (2 * span) / 60
        cursor = hi
        if target <= seg_end:
            break
    if cursor < target:
        # beyond the last control point: clamp to its bpm
        total += (target - cursor) * _exact(curve[-1][1]) / 60
    return total


def _split_groups(onsets: list[float], gap_factor: float, window: int = 4) -> list[list[float]]:
    """Locally adaptive splitting: a gap larger than gap_factor × the median of
    the last `window` IOIs starts a new segment (a global median is skewed by
    dense sections — two-tempo pieces would not split reliably)."""
    if not onsets:
        return []
    groups: list[list[float]] = [[onsets[0]]]
    recent: list[float] = []
    for prev, cur in itertools.pairwise(onsets):
        ioi = cur - prev
        if recent:
            threshold = statistics.median(recent) * gap_factor
        else:
            threshold = 2.0  # first gap: absolute floor (a 2 s gap ≥ a 30 bpm
            # single interval is a section boundary at any reasonable tempo)
            if ioi >= threshold:
                groups.append([])
                recent = []
                groups[-1].append(cur)
                continue
        if ioi > threshold:
            groups.append([])
            recent = []
            groups[-1].append(cur)
            continue
        recent.append(ioi)
        if len(recent) > window:
            recent.pop(0)
        groups[-1].append(cur)
    return groups


def _segment_bpm(group: list[float]) -> float:
    iois = [b - a for a, b in itertools.pairwise(group)]
    if not iois:
        # single-note segment: no interval to estimate from; report a nominal
        # 120 and mark weak (no musical claim is made)
        return 120.0
    median_ioi = statistics.median(iois)
    # a "note" is assumed to be a quarter-beat event at most; IOI may span
    # rests, so fold the median into 60/bpm by halving until ≤ 2.0 s and
    # doubling until the bpm sits in a musical range (40–240)
    beat = median_ioi
    while beat > 2.0:
        beat /= 2
    while beat < 0.25:
        beat *= 2
    return 60.0 / beat


def _is_weak(group: list[float], bpm: float) -> bool:
    if len(group) < _MIN_NOTES:
        return True
    iois = [b - a for a, b in itertools.pairwise(group)]
    median_ioi = 60.0 / bpm
    if not iois:
        return True
    spread = statistics.pstdev(iois) / median_ioi
    return spread > _IOI_VARIANCE_FACTOR


def _fit_drift_curve(
    group: list[float],
) -> tuple[CurvePoint, CurvePoint] | None:
    """Detect sustained in-segment tempo drift over a gap-delimited
    group of onsets.

    Model: bpm linear in time (accelerando/ritardando), so each inter-onset
    interval's instantaneous bpm — 60/IOI at the interval's midpoint — sits on
    a straight line. A least-squares fit of those bpm samples against time is
    compared with the constant-bpm null model: the linear fit must halve the
    null model's residual variance (materially better), claim at least 15%
    endpoint drift (sustained, not jitter), stay inside the sane ratio band
    (end/start bpm within 0.5–2.0) and the musical bpm range. Anything else —
    steady tempo, noise, a mis-fit (e.g. wrongly-folded multiples) — returns
    None and the caller keeps the legacy constant median + weak warning.
    """
    iois = [b - a for a, b in itertools.pairwise(group)]
    if len(group) < _MIN_CURVE_NOTES or not iois:
        return None
    mids = [(a + b) / 2 for a, b in itertools.pairwise(group)]
    bpms = [60.0 / ioi for ioi in iois]
    n = len(bpms)
    mean_mid = sum(mids) / n
    mean_bpm = sum(bpms) / n
    sxx = sum((m - mean_mid) ** 2 for m in mids)
    if sxx == 0:
        return None
    slope = sum((m - mean_mid) * (b - mean_bpm) for m, b in zip(mids, bpms)) / sxx
    intercept = mean_bpm - slope * mean_mid
    rss_linear = sum((b - (intercept + slope * m)) ** 2 for m, b in zip(mids, bpms))
    rss_const = sum((b - mean_bpm) ** 2 for b in bpms)
    if rss_const <= 0 or rss_linear > _FIT_IMPROVEMENT * rss_const:
        return None
    bpm_start = intercept + slope * group[0]
    bpm_end = intercept + slope * group[-1]
    if bpm_start <= 0 or bpm_end <= 0:
        return None
    mean_endpoint = (bpm_start + bpm_end) / 2
    if abs(bpm_end - bpm_start) / mean_endpoint < _DRIFT_FRACTION:
        return None
    ratio = bpm_end / bpm_start
    if not _RATIO_BAND[0] <= ratio <= _RATIO_BAND[1]:
        return None
    lo, hi = sorted((bpm_start, bpm_end))
    if lo < _BPM_RANGE[0] or hi > _BPM_RANGE[1]:
        return None
    return (
        (group[0], round(bpm_start, 2)),
        (group[-1], round(bpm_end, 2)),
    )


def exact_tempo_map(document: PerformanceDocument) -> list[TempoSegment]:
    """Exact tempo map for MIDI-sourced documents: segments cut at
    the file's consecutive set_tempo events instead of IOI-estimated. Segment 0
    starts at 0.0 s at the SMF default (120 bpm) unless an event sits at sec 0;
    each later event opens a segment at its absolute second; the final one runs
    to the last note onset. Same-second events are deduped keeping the last —
    the importer's tick→seconds map also lets the later event in deterministic
    merge order win, so this matches the timing actually used for the notes.
    Returns [] when the document carries no tempo events (caller falls back to
    the IOI estimator).

    Rubato deliberately does NOT apply here: a MIDI file's set_tempo
    events ARE the exact piecewise-constant timing the notes were placed with,
    so a fitted curve could only distort faithful SMF evidence. In-segment
    tempo variation is estimated from real performance timing by the audio
    estimator (``estimate_tempo_map``) alone."""
    deduped: list[TempoEvent] = []
    for event in document.tempo_events:
        if deduped and deduped[-1].sec == event.sec:
            deduped[-1] = event
        else:
            deduped.append(event)
    if not deduped:
        return []
    breakpoints: list[tuple[float, float]] = []  # (start_sec, bpm)
    if deduped[0].sec > 0.0:
        breakpoints.append((0.0, DEFAULT_TEMPO_BPM))
    breakpoints.extend((event.sec, event.bpm) for event in deduped)
    onsets = sorted(note.onset_sec for note in document.notes)
    segments: list[TempoSegment] = []
    for i, (start_sec, bpm) in enumerate(breakpoints):
        if i + 1 < len(breakpoints):
            end_sec = breakpoints[i + 1][0]  # half-open: [start, next start)
            note_count = sum(start_sec <= t < end_sec for t in onsets)
        else:
            trailing = [t for t in onsets if t >= start_sec]
            note_count = len(trailing)
            end_sec = trailing[-1] if trailing else start_sec
        segments.append(
            TempoSegment(
                start_sec=start_sec, end_sec=end_sec, bpm=bpm,
                note_count=note_count, weak=False,
            )
        )
    return segments


def estimate_tempo_map(
    document: PerformanceDocument, gap_factor: float = _GAP_FACTOR
) -> list[TempoSegment]:
    onsets = sorted(n.onset_sec for n in document.notes)
    if not onsets:
        return []
    groups = _split_groups(onsets, gap_factor)
    segments: list[TempoSegment] = []
    for group in groups:
        bpm = _segment_bpm(group)
        weak = _is_weak(group, bpm)
        fit = _fit_drift_curve(group)
        curve: tuple[CurvePoint, ...] | None = None
        if fit is not None:
            # the drift explains the IOI spread, so the curve replaces both
            # the constant median and the weak warning; the scalar
            # bpm stays a representative summary (mean of the endpoints)
            curve = fit
            bpm = round((fit[0][1] + fit[-1][1]) / 2, 2)
            weak = False
        segments.append(
            TempoSegment(
                start_sec=group[0],
                end_sec=group[-1],
                bpm=round(bpm, 2),
                note_count=len(group),
                weak=weak,
                curve=curve,
            )
        )
    return segments


# --- auto-tempo quality gate ---

_GATE_MIN_TOTAL_NOTES = 8  # mirrors _MIN_CURVE_NOTES: the smallest take the
# median-IOI machinery has been calibrated against in the fixtures/tests


def tempo_map_quality(segments: list[TempoSegment]) -> TempoMapQuality:
    """The auto-tempo quality gate, published in the ``tempo_map`` artefact and
    mirrored client-side (apps/web/src/pages/tempoMap.ts — keep the two in
    step).

    The gate decides whether a run's tempo evidence is trusted enough to
    enable automatic tempo (map-driven playback/exports). A map passes when
    ALL of:

    1. it has at least one segment (no evidence → no claim),
    2. the total notated evidence is at least ``_GATE_MIN_TOTAL_NOTES`` notes
       (the smallest take the segment estimator is calibrated against),
    3. every segment's ``weak`` flag is False (a weak segment is an explicit
       "do not trust this estimate" verdict — one weak segment fails the map),
    4. every segment bpm sits inside ``_BPM_RANGE`` (40–240; exact maps built
       from a file's set_tempo events can declare out-of-range tempos).

    Failing rules are reported as reasons; the UI shows the fixed-tempo
    fallback with the first reason as its one-line explanation."""

    reasons: list[str] = []
    if not segments:
        reasons.append("no tempo evidence")
    else:
        total = sum(s.note_count for s in segments)
        if total < _GATE_MIN_TOTAL_NOTES:
            reasons.append(f"only {total} notated notes (need ≥ {_GATE_MIN_TOTAL_NOTES})")
        weak = [s for s in segments if s.weak]
        if weak:
            reasons.append(
                f"{len(weak)} of {len(segments)} segments have weak tempo evidence"
            )
        out_of_range = [s for s in segments if not (_BPM_RANGE[0] <= s.bpm <= _BPM_RANGE[1])]
        if out_of_range:
            reasons.append(
                f"segment tempo outside the musical range "
                f"{_BPM_RANGE[0]:.0f}–{_BPM_RANGE[1]:.0f} bpm"
            )
    return TempoMapQuality(ok=not reasons, reasons=reasons)


@dataclass(frozen=True)
class TempoMapQuality:
    """Gate verdict published beside the map (artefact key ``quality``).

    ``ok`` True → automatic tempo is enabled; False → fixed-tempo fallback
    with ``reasons[0]`` as the explanation line."""

    ok: bool
    reasons: list[str]

    def as_dict(self) -> dict:
        return {"ok": self.ok, "reasons": list(self.reasons)}

    @classmethod
    def from_dict(cls, payload: dict) -> TempoMapQuality:
        return cls(ok=bool(payload["ok"]), reasons=list(payload.get("reasons", [])))
