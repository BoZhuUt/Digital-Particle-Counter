"""Offline positive-pulse measurements. Counts apply only to acquired frame windows."""
from dataclasses import asdict, dataclass
import csv
import json
import math
from pathlib import Path

import numpy as np


@dataclass(frozen=True)
class PulseSettings:
    high_v: float = 1.0
    low_v: float = .5
    min_width_us: float = 2.0
    release_us: float = 3.0
    baseline_v: float = 0.0

    def validate(self, reference):
        values = asdict(self).values()
        if not all(math.isfinite(v) for v in values):
            raise ValueError('脉冲参数需要为有限数值')
        if not 0 <= self.baseline_v <= self.low_v < self.high_v < reference:
            raise ValueError('需要 0 ≤ 基线 ≤ 退出阈值 < 进入阈值 < 参考电压')
        if self.min_width_us <= 0 or self.release_us <= 0:
            raise ValueError('最小脉宽和退出确认时间需要大于 0')


@dataclass
class PulseResult:
    settings: PulseSettings
    events: list
    duration_s: float
    partial_start: bool
    partial_end: bool
    rejected_short: int
    clipped_samples: int
    sample_rate_hz: float

    def summary(self):
        widths = [e['width_us'] for e in self.events]
        peaks = [e['peak_v'] for e in self.events]
        intervals = np.diff([e['start_us'] for e in self.events])
        return dict(complete_pulses=len(self.events), observed_duration_s=self.duration_s,
                    observed_rate_hz=len(self.events)/self.duration_s if self.duration_s else 0,
                    median_width_us=float(np.median(widths)) if widths else None,
                    median_peak_v=float(np.median(peaks)) if peaks else None,
                    interval_frequency_hz=float(1_000_000/np.median(intervals)) if len(intervals) else None,
                    partial_start=self.partial_start, partial_end=self.partial_end,
                    rejected_short=self.rejected_short, clipped_samples=self.clipped_samples,
                    sample_resolution_us=1_000_000/self.sample_rate_hz)

    def save(self, waveform_csv):
        path = Path(waveform_csv)
        events_path = path.with_name(path.stem + '.pulses.csv')
        fields = ['start_sample', 'end_sample', 'peak_sample', 'start_us', 'width_us',
                  'peak_v', 'area_v_us', 'clipped']
        with events_path.open('w', encoding='utf-8-sig', newline='') as file:
            writer = csv.DictWriter(file, fieldnames=fields)
            writer.writeheader()
            writer.writerows(self.events)
        metadata = dict(settings=asdict(self.settings), summary=self.summary(),
                        note='Complete positive pulses in acquired windows only; not calibrated particle sizes or continuous wall-clock counts')
        events_path.with_suffix('.json').write_text(json.dumps(metadata, ensure_ascii=False, indent=2), encoding='utf-8')
        return events_path


def analyze_pulses(frame, reference=3.31, settings=None, *, sample_times_us=None,
                   sample_spans_us=None, baseline_trace_v=None):
    """With a baseline trace, thresholds are relative; peak_v stays absolute."""
    settings = settings or PulseSettings()
    settings.validate(reference)
    rate = float(frame.header['sample_rate_hz'])
    if not math.isfinite(rate) or rate <= 0:
        raise ValueError('采样率需要大于 0')
    codes = frame.codes
    volts = frame.volts(reference)
    signal = volts
    if baseline_trace_v is not None:
        baseline = np.asarray(baseline_trace_v, dtype=float)
        if settings.baseline_v != 0 or baseline.shape != volts.shape or not np.all(np.isfinite(baseline)):
            raise ValueError('跟踪基线需要逐点对应波形，阈值相对零点设置')
        signal = volts - baseline
    step_us = 1_000_000 / rate
    times = np.arange(len(codes))*step_us if sample_times_us is None else np.asarray(sample_times_us,dtype=float)
    spans = np.full(len(codes),step_us) if sample_spans_us is None else np.asarray(sample_spans_us,dtype=float)
    if (times.shape != (len(codes),) or spans.shape != (len(codes),) or
            not np.all(np.isfinite(times)) or not np.all(np.isfinite(spans)) or
            np.any(np.diff(times)<=0) or np.any(spans<=0)):
        raise ValueError('采样时间或时间跨度无效')
    events = []
    armed = False
    start = None
    low_start = 0
    low_duration_us = 0.0
    partial_start = partial_end = False
    rejected = 0
    for index, value in enumerate(signal):
        if start is None:
            if value <= settings.low_v:
                low_duration_us += spans[index]
                if low_duration_us + 1e-9 >= settings.release_us:
                    armed = True
            elif value >= settings.high_v:
                low_duration_us = 0.0
                if armed:
                    start = index
                else:
                    partial_start = True
            else:
                low_duration_us = 0.0
        else:
            if value <= settings.low_v:
                if low_duration_us == 0:
                    low_start = index
                low_duration_us += spans[index]
                if low_duration_us + 1e-9 >= settings.release_us:
                    end = low_start
                    width = float(times[end]-times[start])
                    if width + 1e-9 >= settings.min_width_us:
                        region = signal[start:end]
                        peak = start + int(region.argmax())
                        events.append(dict(start_sample=start, end_sample=end, peak_sample=peak,
                                           start_us=float(times[start]), width_us=width,
                                           peak_v=float(volts[peak]),
                                           area_v_us=float((np.maximum(region-settings.baseline_v, 0)*spans[start:end]).sum()),
                                           clipped=bool(np.any(codes[start:end] >= 65530))))
                    else:
                        rejected += 1
                    start = None
                    armed = True
            else:
                low_duration_us = 0.0
    if start is not None:
        # A low tail shorter than release time cannot prove the pulse ended.
        partial_end = True
    return PulseResult(settings, events, float(spans.sum()/1_000_000), partial_start, partial_end,
                       rejected, int(np.sum(codes >= 65530)), rate)
