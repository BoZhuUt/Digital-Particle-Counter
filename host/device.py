"""USB CDC protocol shared by the desktop viewer and capture script."""
from dataclasses import dataclass
import csv
import json
import time
import zlib
from pathlib import Path

import numpy as np
import serial
from app_info import VERSION
from serial.tools import list_ports

RATES = (100_000, 250_000, 500_000, 1_000_000)
COUNTS = (4096, 100_000)
FUSIONS = (1, 2, 4, 8, 16, 32, 64, 128, 256)
RETRY_DELAYS = (0.3, 0.8, 1.5)


class FrameError(RuntimeError):
    """A failed frame transaction that may be retried on the same connection."""


def default_reference(info):
    """Board nominal conversion reference, not a measured calibration."""
    value = float(info.get('reference_v', info.get('reference_nominal_v', 3.31)))
    if not np.isfinite(value) or not .1 < value <= 3.6:
        raise ValueError('参考电压必须在 0.1～3.6 V 之间')
    return value


def ports():
    return list(list_ports.comports())


def default_port():
    candidates = [p.device for p in ports() if p.vid == 0x0483 and p.pid == 0x5740]
    if len(candidates) != 1:
        raise RuntimeError(f"请选择串口；检测到的 DPC 设备：{candidates}")
    return candidates[0]


@dataclass
class Waveform:
    header: dict
    codes: np.ndarray

    @classmethod
    def load_csv(cls, path):
        path = Path(path)
        metadata = json.loads(path.with_suffix('.json').read_text(encoding='utf-8'))
        columns = np.loadtxt(path, delimiter=',', skiprows=1, usecols=(0, 2), dtype=float,
                             encoding='utf-8-sig', ndmin=2)
        indices, codes = columns[:, 0], columns[:, 1]
        if (not len(codes) or not np.all(np.isfinite(columns)) or
                not np.array_equal(indices, np.arange(len(codes))) or
                np.any(codes < 0) or np.any(codes > 65535) or np.any(codes != np.floor(codes))):
            raise ValueError('CSV 的序号或 ADC 原始码值无效')
        if metadata.get('samples') != len(codes) or metadata.get('sample_rate_hz', 0) <= 0:
            raise ValueError('CSV 点数或采样率与 JSON 帧信息不符')
        codes = codes.astype('<u2')
        if 'crc32' in metadata and zlib.crc32(codes.tobytes()) != metadata['crc32']:
            raise ValueError('保存波形的 CRC32 不匹配，文件可能已修改')
        return cls(metadata, codes)

    def volts(self, reference):
        return self.codes.astype(np.float64) * reference / 65535.0

    def statistics(self, reference):
        low, high = np.percentile(self.codes, [10, 90])
        midpoint = (low + high) / 2
        frequency = None
        if high - low > 256:
            # Hysteresis rejects ground noise; only complete rising edges count.
            bottom = low + (high - low) * .35
            top = low + (high - low) * .65
            # Keep only samples outside the hysteresis band, then find low -> high.
            indices = np.flatnonzero((self.codes < bottom) | (self.codes > top))
            levels = self.codes[indices] > top
            edges = indices[1:][~levels[:-1] & levels[1:]]
            if len(edges) >= 2:
                frequency = self.header['sample_rate_hz'] / np.median(np.diff(edges))
        return dict(low_v=float(low * reference / 65535),
                    high_v=float(high * reference / 65535),
                    min_v=float(self.codes.min() * reference / 65535),
                    max_v=float(self.codes.max() * reference / 65535),
                    frequency_hz=None if frequency is None else float(frequency),
                    frequency_method='median_hysteresis_edge_intervals',
                    high_fraction=float(np.mean(self.codes > midpoint)),
                    clipped_high_fraction=float(np.mean(self.codes >= 65530)))

    def save_csv(self, path, reference):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open('w', newline='', encoding='utf-8-sig') as file:
            writer = csv.writer(file)
            writer.writerow(['sample', 'time_s', 'adc_code', 'voltage_v'])
            rate = self.header['sample_rate_hz']
            for i, code in enumerate(self.codes):
                writer.writerow([i, f'{i/rate:.9f}', int(code), f'{int(code)*reference/65535:.7f}'])
        metadata = dict(self.header, reference_v=reference, export_host_version=VERSION,
                        reference_note='User-entered conversion reference; not an ADC calibration',
                        statistics=self.statistics(reference))
        path.with_suffix('.json').write_text(json.dumps(metadata, indent=2, ensure_ascii=False), encoding='utf-8')


class Device:
    def __init__(self, port=None):
        self.port = serial.Serial(port or default_port(), 115200, timeout=.5, write_timeout=2)
        self.port.reset_input_buffer()
        try:
            self.info = self.command('INFO')
            if not isinstance(self.info, dict) or not self.info.get('adc_enabled'):
                raise RuntimeError(f'设备尚未启用 ADC：{self.info}')
        except Exception:
            self.close()
            raise

    def close(self):
        self.port.close()

    def _line(self, timeout=3):
        data = bytearray()
        deadline = time.monotonic() + timeout
        while len(data) < 2048 and time.monotonic() < deadline:
            data.extend(self.port.read_until(b'\n', 2048 - len(data)))
            if data.endswith(b'\n'):
                break
        if not data.endswith(b'\n'):
            raise TimeoutError('设备响应超时或帧头不完整')
        return data.rstrip(b'\r\n').decode('ascii')

    def command(self, text):
        self.port.write(text.encode('ascii') + b'\n')
        response = self._line()
        return json.loads(response) if response.startswith('{') else response

    def acknowledge(self, frame):
        response = self.command(f"ACK {frame.header['sequence']} {frame.header['crc32']}")
        if (not isinstance(response, dict) or response.get('type') != 'ack'
                or response.get('sequence') != frame.header['sequence']
                or 'usb_send_ms' not in response or 'ack_wait_ms' not in response):
            raise FrameError(f'设备未确认收帧：{response}')
        frame.header.update(acknowledged=True, usb_send_ms=response['usb_send_ms'],
                            ack_wait_ms=response['ack_wait_ms'])
        return response

    def capture_with_retry(self, rate, count, stop, notify):
        """Retry only acquisition, never analysis or storage. None means manual stop."""
        for attempt in range(len(RETRY_DELAYS) + 1):
            try:
                if attempt:
                    # Discard late bytes and release any pending ACK before a fresh capture.
                    self.port.reset_input_buffer()
                    if self.command('ABORT') != 'OK ABORT':
                        raise FrameError('设备未确认清除上一帧')
                    if stop.is_set():
                        return None
                frame = self.capture(rate, count)
                frame.header['capture_retries'] = attempt
                return frame
            except (FrameError, OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
                if stop.is_set():
                    return None
                if attempt == len(RETRY_DELAYS):
                    raise RuntimeError(f'自动重试 {attempt} 次后仍未恢复，请检查 USB 连接。\n{error}') from error
                notify(attempt + 1, len(RETRY_DELAYS), str(error))
                if stop.wait(RETRY_DELAYS[attempt]):
                    return None

    def capture(self, rate=1_000_000, count=100_000, acknowledge=True):
        if rate not in RATES:
            raise ValueError(f'支持的采样率：{RATES}')
        if count not in COUNTS:
            raise ValueError(f'支持的帧点数：{COUNTS}')
        if self.info.get('protocol') != 2:
            raise RuntimeError('请先将开发板更新为第二阶段固件（协议 2）')
        started = time.monotonic()
        self.port.write(f'CAPTURE {rate} {count}\n'.encode('ascii'))
        line = self._line(timeout=count / rate + 3)
        header = json.loads(line) if line.startswith('{') else line
        if not isinstance(header, dict) or header.get('type') != 'waveform':
            raise FrameError(f'采集失败：{header}')
        if 'sequence' not in header or 'crc32' not in header:
            raise FrameError('波形帧头缺少序号或校验值')
        size = header.get('bytes')
        if header.get('protocol') != 2 or header.get('samples') != count or size != count * 2 or header.get('adc_bits') != 16:
            raise RuntimeError(f'不支持的帧格式：{header}')
        if header.get('sample_rate_hz') != rate:
            raise RuntimeError(f'采样率与请求不一致：{header}')
        if header.get('adc_error') or header.get('dma_error'):
            raise FrameError(f'设备报告采集错误：{header}')
        raw = bytearray()
        received_header = time.monotonic()
        deadline = received_header + 5
        while len(raw) < size and time.monotonic() < deadline:
            raw.extend(self.port.read(size - len(raw)))
        if len(raw) != size:
            raise TimeoutError(f'波形数据不完整：{len(raw)}/{size} 字节')
        received_payload = time.monotonic()
        if zlib.crc32(raw) != header['crc32']:
            self.command(f"NACK {header['sequence']}")
            raise FrameError('波形 CRC32 校验失败，本帧已丢弃')
        if (header.get('trigger_count') != count or header.get('dma_segments') != 2 or
                header.get('duration_us') != count * 1_000_000 // rate or not header.get('ack_required')):
            self.command(f"NACK {header['sequence']}")
            raise FrameError(f'采集完整性检查失败：{header}')
        header['capture_host_version'] = VERSION
        for key in ('board', 'reference_nominal_v', 'firmware'):
            if key in self.info:
                header[key] = self.info[key]
        header.update(host_header_ms=round((received_header - started) * 1000, 3),
                      host_receive_ms=round((received_payload - received_header) * 1000, 3),
                      acknowledged=False)
        frame = Waveform(header, np.frombuffer(raw, dtype='<u2').copy())
        if acknowledge:
            self.acknowledge(frame)
        header['host_total_ms'] = round((time.monotonic() - started) * 1000, 3)
        return frame


def merge_display_samples(codes, group_size=1):
    """Average non-overlapping groups anchored at sample zero, timed at their centers."""
    if group_size not in FUSIONS:
        raise ValueError('融合支持原始及 2～256 点的 2 次幂档位')
    if group_size == 1 or not len(codes):
        return np.arange(len(codes)), codes
    starts = np.arange(0, len(codes), group_size)
    counts = np.minimum(group_size, len(codes) - starts)
    # Float accumulation avoids uint16 overflow and retains fractional ADC codes.
    means = np.add.reduceat(codes, starts, dtype=np.float64) / counts
    centers = starts + (counts - 1) / 2
    return centers, means


def plot_indices(codes, max_points=6000):
    """Preserve per-bin extrema when drawing a long frame; CSV keeps every sample."""
    count = len(codes)
    if count <= max_points:
        return np.arange(count)
    width = int(np.ceil(count / (max_points // 2)))
    complete = count // width * width
    blocks = codes[:complete].reshape(-1, width)
    offsets = np.arange(len(blocks)) * width
    extrema = np.column_stack((offsets + blocks.argmin(axis=1),
                               offsets + blocks.argmax(axis=1))).reshape(-1)
    return np.unique(np.concatenate(([0], extrema, np.arange(complete, count), [count - 1])))
