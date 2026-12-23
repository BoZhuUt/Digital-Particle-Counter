"""Fused weak-pulse detection and bounded, persistent acquisition records."""
from dataclasses import asdict, dataclass
from datetime import datetime
import csv
import json
import math
from pathlib import Path
import time
import zlib

import numpy as np
from device import Waveform, FUSIONS, merge_display_samples
from pulses import PulseSettings, analyze_pulses
from app_info import VERSION


@dataclass(frozen=True)
class ParticleCriteria:
    baseline_v: float = 1.25
    height_mv: float = 20.0
    return_mv: float = 10.0
    min_width_us: float = 24.0
    max_width_us: float = 1200.0
    release_us: float = 16.0
    baseline_window_ms: float = 0.0  # zero selects the original fixed baseline
    baseline_tolerance_mv: float = 60.0

    def validate(self, reference):
        if not all(math.isfinite(v) for v in [reference, *asdict(self).values()]):
            raise ValueError('统计参数需要为有限数值')
        if not 0 <= self.baseline_window_ms <= 1000:
            raise ValueError('基线窗口需要在 0～1000 ms 之间，0 表示固定基线')
        if not 0 <= self.baseline_tolerance_mv <= 3600:
            raise ValueError('跟踪容差需要在 0～3600 mV 之间，0 表示不限')
        center = self.baseline_v if not self.baseline_window_ms or self.baseline_tolerance_mv else 0
        if not 0 < reference <= 3.6 or not 0 <= center < reference:
            raise ValueError('请核对参考电压和基线')
        if not 0 < self.return_mv < self.height_mv:
            raise ValueError('需要 0 < 退出高度 < 检出高度（mV）')
        if center + self.height_mv/1000 >= reference:
            raise ValueError('基线加检出高度需要小于参考电压')
        if not 0 < self.min_width_us <= self.max_width_us or self.release_us <= 0:
            raise ValueError('需要 0 < 最小脉宽 ≤ 最大脉宽，退出确认时间 > 0')


@dataclass
class ParticleDetection:
    criteria: ParticleCriteria
    reference_v: float
    fusion: int
    raw_rate_hz: int
    raw_samples: int
    centers: np.ndarray
    volts: np.ndarray
    baseline_v: np.ndarray
    baseline_points: int
    events: list
    partial_start: bool
    partial_end: bool
    rejected_short: int
    rejected_wide: int
    rejected_baseline: int
    outside_baseline_s: float
    clipped_samples: int

    def summary(self):
        heights = [e['height_mv'] for e in self.events]
        widths = [e['width_us'] for e in self.events]
        duration = self.raw_samples/self.raw_rate_hz
        return dict(complete_pulses=len(self.events), observed_duration_s=duration,
                    detected_per_sampled_s=len(self.events)/duration,
                    median_height_mv=float(np.median(heights)) if heights else None,
                    median_width_us=float(np.median(widths)) if widths else None,
                    partial_start=self.partial_start, partial_end=self.partial_end,
                    rejected_short=self.rejected_short, rejected_wide=self.rejected_wide,
                    rejected_baseline=self.rejected_baseline, outside_baseline_s=self.outside_baseline_s,
                    clipped_samples=self.clipped_samples, fusion=self.fusion,
                    baseline_points=self.baseline_points,
                    baseline_min_v=float(self.baseline_v.min()), baseline_max_v=float(self.baseline_v.max()),
                    sample_resolution_us=self.fusion*1_000_000/self.raw_rate_hz)

    def save(self, waveform_csv):
        path = Path(waveform_csv)
        event_path = path.with_name(path.stem+'.pulses.csv')
        write_table(event_path, self.events, EVENT_FIELDS)
        event_path.with_suffix('.json').write_text(json.dumps(dict(
            host_version=VERSION, criteria=asdict(self.criteria), reference_v=self.reference_v,
            summary=self.summary(), analysis_source='fused adjacent-point means',
            note='Detected positive pulses in acquired windows; no particle-size calibration'),
            ensure_ascii=False, indent=2), encoding='utf-8')
        return event_path


EVENT_FIELDS = ['start_sample', 'end_sample', 'peak_sample', 'start_us', 'width_us',
                'peak_v', 'height_mv', 'area_v_us', 'raw_peak_v', 'clipped', 'peak_baseline_v']


def baseline_trace(volts, centers, criteria, fused_rate):
    """Estimate independently per frame. Bound median work to about 32 frame lengths."""
    if not criteria.baseline_window_ms:
        return np.full(len(volts), criteria.baseline_v, dtype=float), 0
    half = int(criteria.baseline_window_ms * fused_rate / 2000)
    size = min(len(volts), max(9, 2*half + 1))
    if size == len(volts):
        return np.full(size, np.median(volts)), size
    # Evaluate centered medians at sparse knots, including the last full window.
    # Keep the nearest full estimate at the edges; never pad with zero or another frame.
    stride = math.ceil(size / 32)
    windows = np.lib.stride_tricks.sliding_window_view(volts, size)
    knots = centers[size//2 : len(volts)-size//2 : stride]
    levels = np.median(windows[::stride], axis=1)
    if (len(windows)-1) % stride:
        knots = np.append(knots, centers[-1-size//2])
        levels = np.append(levels, np.median(windows[-1]))
    return np.interp(centers, knots, levels), size


def detect_particles(frame, reference=3.31, criteria=None, fusion=8):
    criteria = criteria or ParticleCriteria()
    criteria.validate(reference)
    rate = int(frame.header['sample_rate_hz'])
    if rate <= 0 or not len(frame.codes):
        raise ValueError('波形为空或采样率无效')
    if fusion not in FUSIONS:
        raise ValueError('当前采样率不支持所选融合倍数')
    centers, codes = merge_display_samples(frame.codes, fusion)
    fused = Waveform(dict(sample_rate_hz=rate/fusion), codes)
    volts = fused.volts(reference)
    baseline, points = baseline_trace(volts, centers, criteria, rate/fusion)
    offset = 0.0 if points else criteria.baseline_v
    settings = PulseSettings(offset+criteria.height_mv/1000, offset+criteria.return_mv/1000,
                             criteria.min_width_us, criteria.release_us, offset)
    spans_us = np.minimum(fusion,len(frame.codes)-np.arange(len(codes))*fusion)*1_000_000/rate
    found = analyze_pulses(fused, reference, settings,
                          sample_times_us=centers*1_000_000/rate, sample_spans_us=spans_us,
                          baseline_trace_v=baseline if points else None)
    outside = np.zeros(len(volts), dtype=bool)
    if points and criteria.baseline_tolerance_mv:
        outside = np.abs(baseline-criteria.baseline_v) > criteria.baseline_tolerance_mv / 1000
    events, rejected_wide, rejected_baseline = [], 0, 0
    for event in found.events:
        if event['width_us'] > criteria.max_width_us + 1e-9:
            rejected_wide += 1
            continue
        a, b, p = event['start_sample'], event['end_sample'], event['peak_sample']
        if points and outside[a:b].any():
            rejected_baseline += 1
            continue
        raw_start, raw_end = a*fusion, min(b*fusion, len(frame.codes))
        raw_region = frame.codes[raw_start:raw_end]
        events.append(dict(start_sample=raw_start, end_sample=raw_end,
                           peak_sample=float(centers[p]), start_us=float(centers[a]*1e6/rate),
                           width_us=event['width_us'], peak_v=event['peak_v'],
                           peak_baseline_v=float(baseline[p]),
                           height_mv=float((event['peak_v']-baseline[p])*1000),
                           area_v_us=event['area_v_us'],
                           raw_peak_v=float(raw_region.max())*reference/65535,
                           clipped=bool(np.any(raw_region >= 65530))))
    return ParticleDetection(criteria, reference, fusion, rate, len(frame.codes), centers,
                             volts, baseline, points, events,
                             found.partial_start, found.partial_end, found.rejected_short,
                             rejected_wide, rejected_baseline, float(spans_us[outside].sum()/1e6),
                             int(np.count_nonzero(frame.codes >= 65530)))


def write_table(path, rows, fields):
    with Path(path).open('w', encoding='utf-8-sig', newline='') as file:
        writer = csv.DictWriter(file, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


class PulseCollection:
    """One acquisition worker owns writes; UI reads only after its frame event."""
    record_fields = ['pulse_id', 'refresh', 'frame_sequence', 'frame_file', 'pulse_file', *EVENT_FIELDS]
    frame_fields = ['refresh', 'frame_sequence', 'samples', 'sample_rate_hz', 'sampled_s',
                    'wall_elapsed_s', 'detected', 'stored', 'frame_file', 'crc32',
                    'baseline_points', 'outside_baseline_s', 'rejected_baseline']

    def __init__(self, output_root, target, criteria, reference, fusion, rate, samples, clock=time.monotonic):
        criteria.validate(reference)
        if isinstance(target, bool) or int(target) != target or not 1 <= target <= 10000:
            raise ValueError('目标完整脉冲数需要为 1～10000 的整数')
        if rate <= 0 or samples <= 0 or fusion not in FUSIONS:
            raise ValueError('采样参数无效')
        self.criteria, self.reference, self.fusion = criteria, reference, fusion
        self.rate, self.samples, self.target = rate, samples, int(target)
        self.clock, self.started = clock, clock()
        self.started_at = datetime.now().astimezone().isoformat()
        self.path = Path(output_root)/('session-'+datetime.now().strftime('%Y%m%d-%H%M%S-%f'))
        self.path.mkdir(parents=True, exist_ok=False)
        (self.path/'frames').mkdir()
        (self.path/'pulses').mkdir()
        self.records, self.curves, self.frames = [], [], []
        self.detected = 0
        self.recovered_frames = 0
        self.rejected_baseline = 0
        self.outside_baseline_s = 0.0
        self.sampled_s = 0.0
        self.reason = 'running'
        self.firmware = None
        self.error = None
        self.stopped_elapsed = None
        self._last_sequence = None
        self._save_summary()
        write_table(self.path/'events.csv', [], self.record_fields)
        write_table(self.path/'frames.csv', [], self.frame_fields)

    @property
    def finished(self):
        return self.reason != 'running'

    def summary(self):
        elapsed = self.stopped_elapsed if self.finished else self.clock()-self.started
        return dict(format_version=2, host_version=VERSION, firmware=self.firmware, overlay_alignment='pulse_start',
                    status=self.reason, error=self.error, started_at=self.started_at,
                    target=self.target, stored_pulses=len(self.records), detected_pulses=self.detected,
                    recovered_frames=self.recovered_frames,
                    final_frame_excess=self.detected-len(self.records), refreshes=len(self.frames),
                    hit_refreshes=sum(f['detected']>0 for f in self.frames),
                    acquired_s=self.sampled_s, wall_elapsed_s=elapsed,
                    rejected_baseline=self.rejected_baseline, outside_baseline_s=self.outside_baseline_s,
                    acquisition_coverage=self.sampled_s/elapsed if elapsed>0 else 0,
                    detected_per_sampled_s=self.detected/self.sampled_s if self.sampled_s else 0,
                    stored_per_sampled_s=len(self.records)/self.sampled_s if self.sampled_s else 0,
                    observed_count_per_wall_s=self.detected/elapsed if elapsed>0 else 0,
                    fusion=self.fusion, reference_v=self.reference, criteria=asdict(self.criteria),
                    sample_rate_hz=self.rate, samples_per_frame=self.samples,
                    note='Rate counts all qualifying detections in complete acquired frames, including final-frame excess. Transmission gaps are unobserved; this is not a continuous total or calibrated particle concentration.')

    def _save_summary(self):
        temp = self.path/'summary.tmp'
        temp.write_text(json.dumps(self.summary(), ensure_ascii=False, indent=2), encoding='utf-8')
        temp.replace(self.path/'summary.json')

    def finish(self, reason='manual', error=None):
        if not self.finished:
            self.stopped_elapsed = self.clock()-self.started
            self.reason, self.error = reason, error
            self._save_summary()

    def accept(self, frame):
        if self.finished:
            raise RuntimeError('统计已停止')
        if frame.header['sample_rate_hz'] != self.rate or len(frame.codes) != self.samples:
            raise ValueError('采集参数与本次统计锁定参数不符')
        sequence = frame.header['sequence']
        if not isinstance(sequence,int) or isinstance(sequence,bool) or not 0 < sequence <= 0xFFFFFFFF:
            raise ValueError('帧序号无效')
        if self._last_sequence is not None and sequence <= self._last_sequence:
            raise ValueError('帧序号重复或倒退，停止统计以免重复计数')
        result = detect_particles(frame, self.reference, self.criteria, self.fusion)
        if not self.frames:
            self.firmware = frame.header.get('firmware')
        refresh = len(self.frames)+1
        keep = result.events[:max(0,self.target-len(self.records))]
        frame_file = ''
        if result.events:
            frame_file = f'frames/frame-{refresh:06d}-seq-{sequence}.npz'
            np.savez_compressed(self.path/frame_file, codes=frame.codes,
                                header_json=json.dumps(frame.header), reference_v=self.reference)
        new_records = []
        for event in keep:
            ident = len(self.records)+len(new_records)+1
            pulse_file = f'pulses/pulse-{ident:06d}.npz'
            # Store surrounding samples as well as the threshold-defined pulse interval.
            pad = max(2*self.fusion, math.ceil(100*self.rate/1e6))
            a = max(0,event['start_sample']-pad)
            b = min(self.samples,event['end_sample']+pad)
            mask = (result.centers >= a) & (result.centers < b)
            relative_us = result.centers[mask]*1e6/self.rate-event['start_us']
            delta_mv = (result.volts[mask]-result.baseline_v[mask])*1000
            record = dict(pulse_id=ident, refresh=refresh, frame_sequence=sequence,
                          frame_file=frame_file, pulse_file=pulse_file, **event)
            np.savez_compressed(self.path/pulse_file, raw_codes=frame.codes[a:b],
                                raw_start_sample=a, raw_sample_rate_hz=self.rate,
                                time_us=relative_us, fused_v=result.volts[mask], delta_mv=delta_mv,
                                record_json=json.dumps(record), fusion=self.fusion,
                                alignment='pulse_start', alignment_time_us=event['start_us'],
                                reference_v=self.reference, baseline_v=event['peak_baseline_v'],
                                baseline_trace_v=result.baseline_v[mask],
                                baseline_window_ms=self.criteria.baseline_window_ms,
                                baseline_points=result.baseline_points)
            new_records.append(record)
            self.curves.append(np.column_stack((relative_us,delta_mv)))
        if new_records:
            with (self.path/'events.csv').open('a',encoding='utf-8',newline='') as file:
                csv.DictWriter(file,fieldnames=self.record_fields).writerows(new_records)
            self.records.extend(new_records)
        self.detected += len(result.events)
        self.rejected_baseline += result.rejected_baseline
        self.outside_baseline_s += result.outside_baseline_s
        self.sampled_s += self.samples/self.rate
        self._last_sequence = sequence
        if frame.header.get('capture_retries'):
            self.recovered_frames += 1
        row = dict(refresh=refresh, frame_sequence=sequence, samples=self.samples,
                   sample_rate_hz=self.rate, sampled_s=self.sampled_s,
                   wall_elapsed_s=self.clock()-self.started, detected=len(result.events),
                   stored=len(keep), frame_file=frame_file, crc32=frame.header.get('crc32'),
                   baseline_points=result.baseline_points, outside_baseline_s=result.outside_baseline_s,
                   rejected_baseline=result.rejected_baseline)
        self.frames.append(row)
        with (self.path/'frames.csv').open('a',encoding='utf-8',newline='') as file:
            csv.DictWriter(file,fieldnames=self.frame_fields).writerow(row)
        if len(self.records) >= self.target:
            self.finish('target_reached')
        else:
            self._save_summary()
        return result


def load_collection(path):
    """Read persisted data only; no resume of an interrupted hardware run."""
    path = Path(path).resolve()
    summary = json.loads((path/'summary.json').read_text(encoding='utf-8'))
    with (path/'events.csv').open(encoding='utf-8-sig',newline='') as file:
        records = list(csv.DictReader(file))
    curves = []
    for record in records:
        pulse_path = (path/record['pulse_file']).resolve()
        if not pulse_path.is_relative_to(path):
            raise ValueError('脉冲路径超出本次统计目录')
        with np.load(pulse_path,allow_pickle=False) as data:
            times = data['time_us'].copy()
            alignment = str(data['alignment']) if 'alignment' in data.files else 'pulse_peak'
            if alignment == 'pulse_peak':
                # Legacy files store time relative to the fused peak. Shift only the
                # replay view; leave their saved waveforms and event measurements intact.
                rate = float(data['raw_sample_rate_hz'])
                times += float(record['peak_sample'])*1e6/rate-float(record['start_us'])
            elif alignment != 'pulse_start':
                raise ValueError('无法识别保存脉冲的时间对齐方式')
            curves.append(np.column_stack((times,data['delta_mv'])))
        for key in ['pulse_id','refresh','frame_sequence','start_sample','end_sample']:
            record[key] = int(record[key])
        for key in ['peak_sample','start_us','width_us','peak_v','height_mv','area_v_us','raw_peak_v']:
            record[key] = float(record[key])
        if 'peak_baseline_v' in record:
            record['peak_baseline_v'] = float(record['peak_baseline_v'])
    with (path/'frames.csv').open(encoding='utf-8-sig',newline='') as file:
        frames = list(csv.DictReader(file))
    summary['overlay_alignment'] = 'pulse_start'
    return summary, records, curves, frames


def load_saved_frame(path):
    with np.load(path,allow_pickle=False) as data:
        codes = data['codes'].copy()
        header = json.loads(str(data['header_json']))
        reference = float(data['reference_v'])
    if codes.ndim != 1 or codes.dtype.kind != 'u' or codes.dtype.itemsize != 2 or not len(codes):
        raise ValueError('保存帧的 ADC 数据格式无效')
    if header.get('samples') != len(codes) or header.get('sample_rate_hz',0) <= 0:
        raise ValueError('保存帧的点数/采样率不符')
    codes = codes.astype('<u2')
    if 'crc32' in header and zlib.crc32(codes.tobytes()) != header['crc32']:
        raise ValueError('保存帧 CRC32 不匹配')
    header['reference_v'] = reference
    return Waveform(header,codes)
