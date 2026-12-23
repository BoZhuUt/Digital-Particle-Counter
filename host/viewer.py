"""Standalone desktop viewer for live USB waveforms from the H743 board."""
import argparse
import queue
import threading
import time
from pathlib import Path
import tkinter as tk
from tkinter import ttk, filedialog, messagebox

import matplotlib
matplotlib.use('TkAgg')
matplotlib.rcParams['font.sans-serif'] = ['Microsoft YaHei', 'SimHei', 'DejaVu Sans']
matplotlib.rcParams['axes.unicode_minus'] = False
from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg, NavigationToolbar2Tk
from matplotlib.figure import Figure
import numpy as np

from device import default_reference, Device, Waveform, RATES, COUNTS, FUSIONS, ports, plot_indices, merge_display_samples
from particle_collection import ParticleCriteria, PulseCollection, detect_particles, load_saved_frame
from collection_view import CollectionWindow
from app_info import VERSION, DISPLAY_VERSION, collection_root
import json

FUSION_CHOICES = {'原始': 1, **{f'{n} 点': n for n in FUSIONS[1:]}}
BASELINE_CHOICES = {'固定': 0.0, **{f'跟踪 {ms:g} ms': ms for ms in (.25, .5, 1, 2, 5, 10, 20, 50)}}


def zoom_samples(left_ms, right_ms, cursor_ms, step, rate, samples, fusion):
    """Anchor the cursor in the current viewport and clamp to complete frame samples."""
    span = (right_ms-left_ms)*rate/1000
    fraction = (cursor_ms-left_ms)/(right_ms-left_ms)
    # On very narrow manual presets, scrolling up must never widen the window.
    minimum = min(round(span)+1, 4*fusion)
    scaled = round(span * 1.25**(-max(-20, min(20, step)))) + 1
    if step < 0:
        scaled = max(scaled, round(span)+2)
    count = min(samples, max(2, minimum, scaled))
    start = round(cursor_ms*rate/1000 - fraction*(count-1))
    return max(0, min(samples-count, start)), count


class Viewer:
    def __init__(self, root, autoconnect=False, output=None, load=None):
        self.root, self.output = root, output
        self.tasks, self.events = queue.Queue(), queue.Queue()
        self.stop_retries = threading.Event()
        self.recovered_frames = 0
        self.device = None
        self.frame = None
        self.connected = self.pending = self.running = self.closing = False
        self.total_frames = 0
        self.pulse_result = None
        self.pulse_cache_key = None
        self.collection = None
        self.collection_view = None
        self.collection_active = False
        self.close_after_pending = False
        self.y_limits = (1.20, 1.40)
        self._before_zoom = None
        root.title(f'Digital Particle Counter · PA6 波形与脉冲 · {DISPLAY_VERSION}')
        width = min(1240, max(900, root.winfo_screenwidth()-80))
        height = min(900, max(650, root.winfo_screenheight()-100))
        root.geometry(f'{width}x{height}')
        root.minsize(min(1180, width), min(780, height))
        root.protocol('WM_DELETE_WINDOW', self.close)
        style = ttk.Style()
        style.theme_use('vista')
        style.configure('TLabel', font=('Microsoft YaHei UI', 10))
        style.configure('TButton', font=('Microsoft YaHei UI', 10), padding=(10, 5))

        body = ttk.Frame(root, padding=18)
        body.pack(fill='both', expand=True)
        heading = ttk.Frame(body)
        heading.pack(fill='x')
        ttk.Label(heading, text='颗粒计数器 · 波形采集', font=('Microsoft YaHei UI', 17, 'bold')).pack(side='left')
        ttk.Button(heading, text=f'关于 · {DISPLAY_VERSION}', command=self.show_about).pack(side='right')
        ttk.Label(body, text='STM32H743  /  PA6 · ADC1  /  USB      图内滚轮缩放时间，双击恢复缩放前的窗口',
                  foreground='#64748b').pack(anchor='w', pady=(3, 14))

        controls = ttk.Frame(body)
        controls.pack(fill='x')
        ttk.Label(controls, text='串口').pack(side='left')
        self.port_var = tk.StringVar()
        self.port_box = ttk.Combobox(controls, textvariable=self.port_var, width=12, state='readonly')
        self.port_box.pack(side='left', padx=(7, 4))
        ttk.Button(controls, text='刷新', command=self.refresh_ports).pack(side='left')
        self.connect_button = ttk.Button(controls, text='连接', command=self.toggle_connection)
        self.connect_button.pack(side='left', padx=(5, 20))
        ttk.Label(controls, text='采样率').pack(side='left')
        self.rate_var = tk.StringVar(value='1000000')
        self.rate_box = ttk.Combobox(controls, textvariable=self.rate_var, values=[str(r) for r in RATES], width=11, state='readonly')
        self.rate_box.pack(side='left', padx=(7, 4))
        ttk.Label(controls, text='点/秒').pack(side='left', padx=(0, 17))
        ttk.Label(controls, text='参考电压').pack(side='left')
        self.reference_var = tk.StringVar(value='3.31')
        self.reference_entry = ttk.Entry(controls, textvariable=self.reference_var, width=6)
        self.reference_entry.pack(side='left', padx=(7, 4))
        ttk.Label(controls, text='V').pack(side='left')

        row = ttk.Frame(body)
        row.pack(fill='x', pady=(12, 12))
        ttk.Label(row, text='每帧点数').pack(side='left')
        self.count_var = tk.StringVar(value='100000')
        self.count_box = ttk.Combobox(row, textvariable=self.count_var, values=[str(n) for n in COUNTS], width=9, state='readonly')
        self.count_box.pack(side='left', padx=(7, 14))
        self.single_button = ttk.Button(row, text='单次采集', command=self.capture)
        self.single_button.pack(side='left')
        self.run_button = ttk.Button(row, text='开始刷新', command=self.toggle_run)
        self.run_button.pack(side='left', padx=7)
        self.csv_button = ttk.Button(row, text='保存 CSV', command=self.save_csv)
        self.csv_button.pack(side='left')
        self.png_button = ttk.Button(row, text='保存图片', command=self.save_png)
        self.png_button.pack(side='left', padx=7)
        self.load_button = ttk.Button(row, text='回放波形', command=self.load_csv)
        self.load_button.pack(side='left', padx=7)
        ttk.Button(row, text='累计统计…', command=self.show_collection).pack(side='left',padx=7)
        display_controls = ttk.Frame(body)
        display_controls.pack(fill='x', pady=(0, 9))
        ttk.Label(display_controls, text='显示窗口').pack(side='left', padx=(0, 7))
        self.window_var = tk.StringVar(value='1 ms')
        window_box = ttk.Combobox(display_controls, textvariable=self.window_var, values=['0.2 ms', '1 ms', '5 ms', '10 ms', '50 ms', '全帧'], width=11, state='readonly')
        window_box.pack(side='left')
        window_box.bind('<<ComboboxSelected>>', self.select_window)
        ttk.Label(display_controls, text='起点 ms').pack(side='left', padx=(15, 7))
        self.offset_var = tk.StringVar(value='0')
        ttk.Entry(display_controls, textvariable=self.offset_var, width=8).pack(side='left')
        self.offset_var.trace_add('write', lambda *_: self.plot())
        ttk.Button(display_controls, text='上一窗', command=lambda: self.pan_window(-1)).pack(side='left', padx=(12, 4))
        ttk.Button(display_controls, text='下一窗', command=lambda: self.pan_window(1)).pack(side='left', padx=4)
        ttk.Button(display_controls, text='DMA 衔接处', command=lambda: self.jump_window('middle')).pack(side='left', padx=4)
        ttk.Button(display_controls, text='帧尾', command=lambda: self.jump_window('tail')).pack(side='left', padx=4)
        ttk.Label(display_controls, text='融合').pack(side='left', padx=(12, 7))
        self.fusion_var = tk.StringVar(value='8 点')
        self.fusion_box = ttk.Combobox(display_controls, textvariable=self.fusion_var,
                                 values=list(FUSION_CHOICES), width=7, state='readonly')
        self.fusion_box.pack(side='left')
        self.fusion_box.bind('<<ComboboxSelected>>', lambda _: self.plot())
        self.fusion_info = tk.StringVar(value='相邻点均值')
        ttk.Label(display_controls, textvariable=self.fusion_info, foreground='#64748b').pack(side='left', padx=(8, 0))
        self.reference_var.trace_add('write', lambda *_: self.plot())

        voltage_controls = ttk.Frame(body)
        voltage_controls.pack(fill='x', pady=(0, 9))
        ttk.Label(voltage_controls, text='纵轴（绝对电压）').pack(side='left', padx=(0, 7))
        self.y_mode_var = tk.StringVar(value='手动')
        y_mode = ttk.Combobox(voltage_controls, textvariable=self.y_mode_var,
                             values=['手动', '全量程'], width=8, state='readonly')
        y_mode.pack(side='left', padx=(0, 15))
        y_mode.bind('<<ComboboxSelected>>', lambda _: self.apply_y_limits())
        self.y_min_var = tk.StringVar(value='1.20')
        self.y_max_var = tk.StringVar(value='1.40')
        for label, variable in [('下限 V', self.y_min_var), ('上限 V', self.y_max_var)]:
            ttk.Label(voltage_controls, text=label).pack(side='left')
            entry = ttk.Entry(voltage_controls, textvariable=variable, width=9)
            entry.pack(side='left', padx=(7, 15))
            entry.bind('<Return>', lambda _: self.apply_y_limits())
        ttk.Button(voltage_controls, text='应用纵轴', command=self.apply_y_limits).pack(side='left')
        ttk.Label(voltage_controls, text='基线模式').pack(side='left', padx=(18, 6))
        self.baseline_mode = tk.StringVar(value='固定')
        self.baseline_box = ttk.Combobox(voltage_controls, textvariable=self.baseline_mode,
                                        values=list(BASELINE_CHOICES), width=13, state='readonly')
        self.baseline_box.pack(side='left')
        self.baseline_box.bind('<<ComboboxSelected>>', self.change_baseline)
        ttk.Label(voltage_controls, text='容差 ±').pack(side='left', padx=(12, 4))
        self.tolerance_var = tk.StringVar(value='60')
        self.tolerance_entry = ttk.Entry(voltage_controls, textvariable=self.tolerance_var, width=6)
        self.tolerance_entry.pack(side='left')
        self.tolerance_var.trace_add('write', lambda *_: self.plot())
        ttk.Label(voltage_controls, text='mV（0 不限）').pack(side='left', padx=(4, 0))

        pulse_controls = ttk.Frame(body)
        pulse_controls.pack(fill='x', pady=(0, 9))
        self.analyze_var = tk.BooleanVar(value=True)
        self.analysis_check = ttk.Checkbutton(pulse_controls, text='融合统计', variable=self.analyze_var, command=self.plot)
        self.analysis_check.pack(side='left', padx=(0, 12))
        self.pulse_vars = {}
        self.pulse_entries = []
        for name, label, default in [('baseline_v', '基线 V', '1.25'), ('height_mv', '检出高度 mV', '20'),
                                      ('return_mv', '退出高度 mV', '10'), ('min_width_us', '宽度下限 μs', '24'),
                                      ('max_width_us', '上限 μs', '1200'), ('release_us', '退出确认 μs', '16')]:
            ttk.Label(pulse_controls, text=label).pack(side='left')
            variable = tk.StringVar(value=default)
            self.pulse_vars[name] = variable
            entry = ttk.Entry(pulse_controls, textvariable=variable, width=5)
            entry.pack(side='left', padx=(5, 12))
            self.pulse_entries.append(entry)
            variable.trace_add('write', lambda *_: self.plot())

        self.measurements = tk.StringVar(value='等待 PA6 实际采样数据')
        ttk.Label(body, textvariable=self.measurements, font=('Microsoft YaHei UI', 11, 'bold')).pack(anchor='w', pady=(2, 7))
        self.integrity = tk.StringVar(value='100,000 点 / 1,000,000 点每秒 = 100 ms；等待采集')
        ttk.Label(body, textvariable=self.integrity, foreground='#047857').pack(anchor='w', pady=(0, 5))
        self.pulse_text = tk.StringVar(value='脉冲统计仅覆盖采到的窗口；帧首/帧尾不完整脉冲不计入完整脉冲数')
        ttk.Label(body, textvariable=self.pulse_text, foreground='#9a3412').pack(anchor='w', pady=(0, 5))
        self.figure = Figure(figsize=(10, 4.8), dpi=100, layout='constrained', facecolor='white')
        self.axes = self.figure.subplots()
        self.axes.set(xlabel='时间 (ms)', ylabel='电压 (V)', title='PA6 / ADC1')
        self.axes.set_ylim(*self.y_limits)
        self.axes.ticklabel_format(axis='y', style='plain', useOffset=False)
        self.axes.grid(True, alpha=.2)
        self.trace, = self.axes.plot([], [], '.-', color='#0284c7', linewidth=1.2, markersize=2.5)
        self.peak_marks, = self.axes.plot([], [], '^', color='#ea580c', markersize=4, linestyle='none')
        self.baseline_line, = self.axes.plot([], [], color='#087f5b', linestyle='--', linewidth=1.25)
        self.high_line, = self.axes.plot([], [], color='#ea580c', alpha=.85, linestyle='--', linewidth=1)
        self.low_line, = self.axes.plot([], [], color='#64748b', alpha=.85, linestyle=':', linewidth=1)
        self.canvas = FigureCanvasTkAgg(self.figure, master=body)
        self.canvas.get_tk_widget().pack(fill='both', expand=True)
        self.toolbar = NavigationToolbar2Tk(self.canvas, body, pack_toolbar=False)
        self.toolbar.pack(fill='x')
        self.canvas.mpl_connect('scroll_event', self.zoom_time)
        self.canvas.mpl_connect('button_press_event', self.reset_time_zoom)
        self.status = tk.StringVar(value='未连接')
        ttk.Label(body, textvariable=self.status, foreground='#475569').pack(anchor='w', pady=(7, 3))
        ttk.Label(body, text='检测使用所选融合数据，高度相对基线；CSV 保留原始点。累计检出率按实际采样秒计算；帧间传输空档未被观测。', foreground='#64748b').pack(anchor='w')
        self.refresh_ports()
        self.update_buttons()
        if load:
            self.frame = load_saved_frame(load) if Path(load).suffix.lower()=='.npz' else Waveform.load_csv(load)
            self.reference_var.set(str(self.frame.header.get('reference_v', 3.31)))
            self.plot()
            self.status.set(f'离线回放 · {Path(load).name}')
            self.update_buttons()
        threading.Thread(target=self.worker, daemon=True).start()
        root.after(40, self.poll)
        if autoconnect:
            root.after(500, self.toggle_connection)
            self.start_when_connected = True
        else:
            self.start_when_connected = False

    def show_about(self):
        info = self.device.info if self.connected and self.device else {}
        firmware = info.get('firmware', '未连接')
        messagebox.showinfo('关于上位机',
                            f'颗粒计数器上位机 {DISPLAY_VERSION}\n'
                            f'当前固件 {firmware}  ·  支持 USB 协议 2\n\n'
                            f'默认累计保存位置\n{collection_root()}\n\n'
                            '反馈问题时请附上版本、操作步骤和异常截图。', parent=self.root)

    def refresh_ports(self):
        found = ports()
        values = [p.device for p in found]
        self.port_box['values'] = values
        if self.port_var.get() not in values:
            preferred = next((p.device for p in found if p.vid == 0x0483 and p.pid == 0x5740), '')
            self.port_var.set(preferred or (values[0] if values else ''))

    def worker(self):
        while True:
            task = self.tasks.get()
            try:
                if task[0] == 'close':
                    if self.device:
                        self.device.close()
                    return
                if task[0] == 'connect':
                    self.device = Device(task[1])
                    self.events.put(('connected', self.device.info))
                elif task[0] == 'disconnect':
                    if self.device:
                        self.device.close()
                    self.device = None
                    self.events.put(('disconnected', None))
                elif task[0] == 'capture':
                    collection = task[3] if len(task)>3 else None
                    frame = self.device.capture_with_retry(
                        task[1], task[2], self.stop_retries,
                        lambda n, limit, reason: self.events.put(('retry', (n, limit, reason))))
                    if frame is None:
                        if collection is not None:
                            collection.finish('manual')
                        self.events.put(('stopped', collection))
                        continue
                    if collection is not None:
                        detection = collection.accept(frame)
                        self.events.put(('collection_frame', (frame,detection,collection)))
                    else:
                        self.events.put(('frame', frame))
            except Exception as error:
                if task[0] == 'capture' and len(task)>3 and task[3] is not None:
                    try:
                        task[3].finish('error',str(error))
                    except Exception:
                        pass
                if self.device:
                    self.device.close()
                self.device = None
                self.events.put(('error', str(error)))

    def update_buttons(self):
        self.connect_button['state'] = 'disabled' if self.pending or self.collection_active else 'normal'
        self.connect_button['text'] = '断开' if self.connected else '连接'
        self.single_button['state'] = 'normal' if self.connected and not self.pending and not self.running else 'disabled'
        self.run_button['state'] = 'normal' if self.connected and (self.running or not self.pending) else 'disabled'
        self.run_button['text'] = '停止刷新' if self.running else '开始刷新'
        self.csv_button['state'] = self.png_button['state'] = 'normal' if self.frame is not None else 'disabled'
        self.rate_box['state'] = 'disabled' if self.running or self.collection_active else 'readonly'
        self.count_box['state'] = 'disabled' if self.running or self.collection_active else 'readonly'
        self.load_button['state'] = 'disabled' if self.running or self.pending else 'normal'
        self.fusion_box['state'] = 'disabled' if self.collection_active else 'readonly'
        self.baseline_box['state'] = 'disabled' if self.collection_active else 'readonly'
        self.tolerance_entry['state'] = 'disabled' if self.collection_active or self.baseline_mode.get() == '固定' else 'normal'
        self.reference_entry['state'] = self.analysis_check['state'] = 'disabled' if self.collection_active else 'normal'
        for entry in self.pulse_entries:
            entry['state'] = 'disabled' if self.collection_active else 'normal'
        if self.collection_view is not None:
            self.collection_view.update_buttons()

    def toggle_connection(self):
        if self.pending:
            return
        self.pending = True
        self.running = False
        self.status.set('正在断开…' if self.connected else '正在连接…')
        self.tasks.put(('disconnect',) if self.connected else ('connect', self.port_var.get() or None))
        self.update_buttons()

    def capture(self):
        if self.connected and not self.pending:
            self.stop_retries.clear()
            self.pending = True
            collection = self.collection if self.collection_active else None
            rate = collection.rate if collection is not None else int(self.rate_var.get())
            count = collection.samples if collection is not None else int(self.count_var.get())
            self.tasks.put(('capture', rate, count, collection))
            self.update_buttons()

    def toggle_run(self):
        if self.collection_active:
            self.stop_collection()
            return
        self.running = not self.running
        if not self.running:
            self.stop_retries.set()
        self.update_buttons()
        if self.running:
            self.capture()

    def poll(self):
        if self.closing:
            return
        try:
            while True:
                kind, value = self.events.get_nowait()
                if kind == 'retry':
                    # Progress only. Keep the request pending so another capture cannot start.
                    if not self.stop_retries.is_set():
                        n, limit, reason = value
                        text = f'自动重试 {n}/{limit} · 本帧不计入统计 · {reason[:90]}'
                        self.status.set(text)
                        if self.collection_active:
                            self.collection_view.timing.set(text)
                    continue
                self.pending = False
                if kind == 'connected':
                    self.connected = True
                    self.recovered_frames = 0
                    self.reference_var.set(str(default_reference(value)))
                    self.status.set(f"已连接 {self.port_var.get()} · 固件 {value['firmware']}")
                    if self.start_when_connected and not self.close_after_pending:
                        self.start_when_connected = False
                        self.running = True
                        self.capture()
                elif kind == 'disconnected':
                    self.connected = self.running = False
                    self.status.set('已断开，保留最后一帧')
                elif kind == 'stopped':
                    self.running = self.collection_active = False
                    if value is not None:
                        self.collection_view.refresh(value)
                        self.save_collection_plot()
                    self.status.set('已停止，未完成的帧未计入统计')
                elif kind in ('frame', 'collection_frame'):
                    if kind == 'collection_frame':
                        value, detection, collection = value
                        self.pulse_result = detection
                        self.pulse_cache_key = (id(value), collection.reference, collection.criteria, collection.fusion)
                        if not self.running and not collection.finished:
                            collection.finish('manual')
                        if collection.finished:
                            self.running = self.collection_active = False
                        self.collection_view.refresh(collection)
                        if collection.finished:
                            self.save_collection_plot()
                    if self.frame is not None and (len(value.codes) != len(self.frame.codes) or
                            value.header['sample_rate_hz'] != self.frame.header['sample_rate_hz']):
                        self.clear_time_zoom()
                    self.frame = value
                    self.total_frames += 1
                    self.plot()
                    h = value.header
                    if h.get('capture_retries'):
                        self.recovered_frames += 1
                    recovered = f' · 本次连接已自动恢复 {self.recovered_frames} 帧' if self.recovered_frames else ''
                    self.status.set(f"{self.port_var.get()} · 第 {h['sequence']} 帧 · CRC32 通过 · 收帧已确认 · 整帧耗时 {h['host_total_ms']:.1f} ms{recovered}")
                    if self.output and self.total_frames == 1:
                        self.output.parent.mkdir(parents=True, exist_ok=True)
                        self.figure.savefig(self.output, dpi=150)
                        value.save_csv(self.output.with_suffix('.csv'), float(self.reference_var.get()))
                        if self.pulse_result is not None:
                            self.pulse_result.save(self.output.with_suffix('.csv'))
                    if self.running:
                        self.root.after(80, lambda: self.capture() if self.running else None)
                elif kind == 'error':
                    self.connected = self.running = False
                    self.collection_active = False
                    if self.collection_view is not None and self.collection is not None:
                        self.collection_view.refresh(self.collection)
                        self.save_collection_plot()
                    self.status.set('连接或采集失败：' + value)
                    if not self.close_after_pending:
                        messagebox.showerror('采集失败', value)
                self.update_buttons()
        except queue.Empty:
            pass
        if self.close_after_pending and not self.pending:
            self.close_after_pending = False
            self.close()
            return
        self.root.after(40, self.poll)

    def plot(self):
        if self.frame is None:
            return
        try:
            reference = float(self.reference_var.get())
            if not .1 < reference <= 3.6:
                return
        except ValueError:
            return
        rate = self.frame.header['sample_rate_hz']
        window = self.window_var.get()
        try:
            offset = float(self.offset_var.get())
            if not np.isfinite(offset):
                return
        except ValueError:
            return
        start, count = 0, len(self.frame.codes)
        if window != '全帧':
            start = max(0, round(min(count-2, max(0, offset)*rate/1000)))
            count = min(count-start, max(2, round(float(window.split()[0])*rate/1000)))
        group_size = self.fusion_factor()
        centers, display_codes = merge_display_samples(self.frame.codes, group_size)
        # Average the whole frame first so panning never changes group boundaries.
        first = max(0, start // group_size - 1)
        last = min(len(display_codes), (start + count + group_size - 1) // group_size + 1)
        indices = plot_indices(display_codes[first:last]) + first
        self.trace.set_data(centers[indices] * 1000 / rate, display_codes[indices].astype(float) * reference / 65535)
        self.fusion_info.set(f'{group_size * 1_000_000 / rate:g} μs/显示点')
        self.axes.set_xlim(start * 1000 / rate, max((start+count-1) * 1000 / rate, start*1000/rate+.001))
        self.axes.set_ylim(*(self.y_limits if self.y_limits is not None else (-.15, reference * 1.08)))
        self.measurements.set(f"原始范围 {self.frame.codes.min()*reference/65535:.3f}～{self.frame.codes.max()*reference/65535:.3f} V · 融合中位电平 {np.median(display_codes)*reference/65535:.3f} V · {group_size} 点融合用于曲线和检测")
        h = self.frame.header
        duration = h['samples'] * 1000 / rate
        if h.get('synthetic'):
            self.integrity.set(f"模拟测试波形 · {h['samples']:,} 点 / {duration:g} ms · 仅供离线验证")
        elif h.get('protocol') == 2:
            self.integrity.set(f"整帧 {h['samples']:,} 点 / {duration:g} ms · 硬件触发 {h['trigger_count']:,} 次 · DMA {h['dma_segments']} 段 · USB {h.get('usb_send_ms', 0)} ms · ADC/DMA 错误 {h['adc_error']}/{h['dma_error']}")
        else:
            self.integrity.set(f"第一阶段历史数据 · {h['samples']:,} 点 / {duration:g} ms")
        clipped = int(np.count_nonzero(self.frame.codes >= 65530))
        self.plot_pulses(reference, start, count, rate)
        title = 'PA6 / ADC1'
        if group_size > 1:
            title += f' · {group_size} 点均值'
            if len(self.peak_marks.get_xdata()):
                title += ' · ▲ 融合脉冲峰值'
        if self.pulse_result is not None and self.pulse_result.baseline_points:
            result = self.pulse_result
            span = min(result.raw_samples, result.baseline_points*result.fusion)*1000/rate
            title += f' · 基线（绿，{span:.3g} ms） · 检出（橙） · 退出（灰）'
            if result.outside_baseline_s:
                title += f' · 基线越界 {result.outside_baseline_s*1000:.3g} ms，剔除 {result.rejected_baseline} 个'
        if clipped:
            title += f' · {clipped} 个原始满量程样点，峰值可能失真'
        self.axes.set_title(title, color='#b45309' if clipped else '#0f172a')
        self.canvas.draw_idle()

    def apply_y_limits(self):
        try:
            if self.y_mode_var.get() == '全量程':
                reference = float(self.reference_var.get())
                if not .1 < reference <= 3.6:
                    raise ValueError('参考电压需要在 0.1～3.6 V 之间')
                limits = None
                display_limits = (-.15, reference * 1.08)
            else:
                low, high = float(self.y_min_var.get()), float(self.y_max_var.get())
                if not np.isfinite(low) or not np.isfinite(high) or low >= high:
                    raise ValueError('纵轴上下限需要为有限数值，且下限小于上限')
                limits = display_limits = (low, high)
        except ValueError as error:
            messagebox.showerror('纵轴设置无效', str(error))
            return
        self.y_limits = limits
        self.axes.set_ylim(*display_limits)
        if self.frame is not None:
            self.plot()
        else:
            self.canvas.draw_idle()

    def plot_pulses(self, reference, start, count, rate):
        self.peak_marks.set_data([], [])
        self.baseline_line.set_visible(False)
        self.high_line.set_visible(False)
        self.low_line.set_visible(False)
        if not self.analyze_var.get():
            self.pulse_result = None
            self.pulse_cache_key = None
            self.pulse_text.set('脉冲分析已关闭')
            return
        try:
            settings = self.particle_criteria()
            fusion = self.fusion_factor()
            key = (id(self.frame), reference, settings, fusion)
            if key != self.pulse_cache_key:
                self.pulse_result = detect_particles(self.frame, reference, settings, fusion)
                self.pulse_cache_key = key
            result = self.pulse_result
            summary = result.summary()
            peak = '—' if summary['median_height_mv'] is None else f"{summary['median_height_mv']:.1f} mV"
            width = '—' if summary['median_width_us'] is None else f"{summary['median_width_us']:g} μs"
            self.pulse_text.set(f"融合 {fusion} 点 · 合格脉冲 {len(result.events):,} 个 / {summary['observed_duration_s']*1000:g} ms · 高度 {peak} / 脉宽 {width}（中位数）· 拒绝短/宽 {result.rejected_short}/{result.rejected_wide} · 边界 {int(result.partial_start)+int(result.partial_end)}")
            visible = [event for event in result.events if start <= event['peak_sample'] < start+count]
            self.peak_marks.set_data([event['peak_sample']*1000/rate for event in visible],
                                     [event['peak_v'] for event in visible])
            if result.baseline_points:
                first = max(0, start//fusion - 1)
                last = min(len(result.centers), (start+count-1)//fusion + 2)
                idx = plot_indices(result.baseline_v[first:last]) + first
                x = result.centers[idx]*1000/rate
                baseline = result.baseline_v[idx]
                self.baseline_line.set_data(x, baseline)
                self.baseline_line.set_visible(True)
            else:
                x = self.axes.get_xlim()
                baseline = np.full(2, settings.baseline_v)
            self.high_line.set_data(x, baseline+settings.height_mv/1000)
            self.low_line.set_data(x, baseline+settings.return_mv/1000)
            self.high_line.set_visible(True)
            self.low_line.set_visible(True)
        except (ValueError, OverflowError) as error:
            self.pulse_result = None
            self.pulse_cache_key = None
            self.pulse_text.set(f'脉冲参数待修正：{error}')

    def fusion_factor(self):
        return FUSION_CHOICES[self.fusion_var.get()]

    def change_baseline(self, event=None):
        self.update_buttons()
        self.plot()

    def particle_criteria(self):
        window = BASELINE_CHOICES[self.baseline_mode.get()]
        settings = {name:float(value.get()) for name,value in self.pulse_vars.items()}
        if window:
            settings.update(baseline_window_ms=window, baseline_tolerance_mv=float(self.tolerance_var.get()))
        return ParticleCriteria(**settings)

    def show_collection(self):
        if self.collection_view is None:
            self.collection_view = CollectionWindow(self)
        self.collection_view.show()

    def start_collection(self):
        if not self.connected or self.pending or self.running or self.collection_active:
            return
        self.show_collection()
        try:
            criteria = self.particle_criteria()
            reference = float(self.reference_var.get())
            target = int(self.collection_view.target_var.get())
            folder = self.collection_view.folder_var.get().strip()
            if not folder:
                raise ValueError('请选择保存目录')
            collection = PulseCollection(folder,target,criteria,reference,self.fusion_factor(),
                                         int(self.rate_var.get()),int(self.count_var.get()))
        except (ValueError,OSError) as error:
            messagebox.showerror('无法开始统计',str(error))
            return
        self.collection = collection
        self.collection_active = self.running = True
        self.analyze_var.set(True)
        self.collection_view.refresh(collection)
        self.capture()
        self.update_buttons()

    def stop_collection(self):
        if not self.collection_active:
            return
        self.running = False
        self.stop_retries.set()
        if not self.pending:
            self.collection.finish('manual')
            self.collection_active = False
            self.collection_view.refresh(self.collection)
            self.save_collection_plot()
        else:
            self.status.set('正在保存当前帧，完成后停止累计统计…')
        self.update_buttons()

    def save_collection_plot(self):
        try:
            self.collection_view.figure.savefig(self.collection.path/'plots.png',dpi=150)
        except OSError as error:
            self.status.set(f'统计图片未能保存，原始记录位置：{self.collection.path}；{error}')

    def select_window(self, event):
        self._before_zoom = None
        if self.window_var.get() == '全帧':
            self.offset_var.set('0')
        else:
            self.plot()

    def clear_time_zoom(self):
        if self._before_zoom is not None:
            self.window_var.set(self._before_zoom[0])
            self._before_zoom = None
            self.offset_var.set('0')

    def zoom_time(self, event):
        if self.frame is None or event.inaxes is not self.axes or self.toolbar.mode:
            return
        step = event.step or {'up':1, 'down':-1}.get(event.button, 0)
        if not step or event.xdata is None or not np.isfinite([event.xdata, step]).all():
            return
        left, right = self.axes.get_xlim()
        if right <= left:
            return
        rate = self.frame.header['sample_rate_hz']
        samples = len(self.frame.codes)
        start, count = zoom_samples(left, right, event.xdata, step, rate, samples, self.fusion_factor())
        if self._before_zoom is None:
            self._before_zoom = (self.window_var.get(), f'{left:.9g}')
        # The offset trace redraws from the full frame, including points skipped by plot_indices.
        vertical = self.axes.get_ylim()
        self.window_var.set('全帧' if count == samples else f'{count*1000/rate:.9g} ms')
        self.offset_var.set(f'{start*1000/rate:.9g}')
        self.axes.set_ylim(*vertical)

    def reset_time_zoom(self, event):
        if (event.inaxes is self.axes and event.button == 1 and event.dblclick
                and not self.toolbar.mode and self._before_zoom is not None):
            window, offset = self._before_zoom
            self._before_zoom = None
            self.window_var.set(window)
            self.offset_var.set(offset)

    def pan_window(self, direction):
        if self.frame is None:
            return
        try:
            width = self.frame.header['samples']*1000/self.frame.header['sample_rate_hz'] if self.window_var.get() == '全帧' else float(self.window_var.get().split()[0])
            limit = max(0, len(self.frame.codes)*1000/self.frame.header['sample_rate_hz']-width)
            self.offset_var.set(f'{max(0, min(limit, float(self.offset_var.get())+direction*width)):.9g}')
        except ValueError:
            pass

    def jump_window(self, where):
        if self.frame is None:
            return
        duration = len(self.frame.codes)*1000/self.frame.header['sample_rate_hz']
        self._before_zoom = None
        self.window_var.set('1 ms')
        self.offset_var.set(f'{max(0, duration/2-.5 if where == "middle" else duration-1):g}')
        self.plot()

    def load_csv(self):
        name = filedialog.askopenfilename(filetypes=[('波形 CSV 或统计命中帧 NPZ', '*.csv *.npz')])
        if name:
            try:
                frame = load_saved_frame(name) if Path(name).suffix.lower() == '.npz' else Waveform.load_csv(name)
                self.clear_time_zoom()
                self.frame = frame
                self.offset_var.set('0')
                self.reference_var.set(str(frame.header.get('reference_v', 3.31)))
                self.plot()
                self.status.set(f'回放已保存的实测数据：{Path(name).name}')
                self.update_buttons()
            except Exception as error:
                messagebox.showerror('回放失败', str(error))

    def save_csv(self):
        name = filedialog.asksaveasfilename(defaultextension='.csv', filetypes=[('CSV 数据', '*.csv')])
        if name:
            try:
                self.frame.save_csv(name, float(self.reference_var.get()))
                if self.pulse_result is not None:
                    self.pulse_result.save(name)
                self.status.set('已保存原始 CSV、JSON 帧信息及已启用的脉冲分析结果')
            except Exception as error:
                messagebox.showerror('保存失败', str(error))

    def save_png(self):
        name = filedialog.asksaveasfilename(defaultextension='.png', filetypes=[('PNG 图片', '*.png')])
        if name:
            self.figure.savefig(name, dpi=150)

    def close(self):
        if self.pending:
            self.running = False
            self.stop_retries.set()
            self.close_after_pending = True
            self.status.set('等待当前帧接收和保存完成后退出…')
            return
        if self.collection_active:
            self.stop_collection()
        self.closing = True
        self.running = False
        self.tasks.put(('close',))
        for job in self.root.tk.splitlist(self.root.tk.call('after','info')):
            try:
                self.root.tk.call('after','cancel',job)
            except tk.TclError:
                pass
        self.root.destroy()


def check_replay(root, source, folder):
    """Run the packaged GUI offline. Never connect to a port or reuse a test folder."""
    from particle_collection import load_collection
    folder.mkdir(parents=True, exist_ok=False)
    root.withdraw()
    app = Viewer(root, load=source)
    try:
        app.window_var.set('全帧')
        app.plot()
        app.canvas.draw()
        if app.frame.header.get('synthetic') and len(app.frame.codes) == 100000:
            from matplotlib.backend_bases import MouseEvent
            full, volts = app.axes.get_xlim(), app.axes.get_ylim()
            x, y = app.axes.transData.transform((np.mean(full), np.mean(volts)))
            for kind, options in [('scroll_event', dict(step=2)),
                                  ('button_press_event', dict(button=1, dblclick=True))]:
                event = MouseEvent(kind, app.canvas, x, y, **options)
                app.canvas.callbacks.process(kind, event)
                if app.axes.get_ylim() != volts or (app.axes.get_xlim() == full) != event.dblclick:
                    raise RuntimeError(f'时间轴缩放自检失败 {kind}')
        app.figure.savefig(folder/'waveform.png')
        reference = float(app.reference_var.get())
        frame = app.frame
        frame.save_csv(folder/'frame.csv', reference)
        app.pulse_result.save(folder/'frame.csv')
        app.baseline_mode.set('跟踪 1 ms')
        app.change_baseline()
        app.collection_view = CollectionWindow(app)
        app.collection_view.window.withdraw()
        run = PulseCollection(folder, 3, app.particle_criteria(), reference, app.fusion_factor(),
                              frame.header['sample_rate_hz'], len(frame.codes))
        run.accept(frame)
        run.finish()
        app.collection_view.refresh(loaded=(run.path, *load_collection(run.path)))
        app.collection_view.figure.savefig(folder/'overlay.png')
        report = dict(version=VERSION, title=root.title(), default_folder=app.collection_view.folder_var.get(),
                      samples=len(frame.codes), detected=run.detected, stored=len(run.records))
    finally:
        app.close()
    (folder/'check.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--autoconnect', action='store_true', help='Connect and refresh using the detected device')
    parser.add_argument('--snapshot', type=Path, help='Save the first actual capture as PNG/CSV/JSON')
    parser.add_argument('--load', type=Path, help='View a captured CSV with JSON metadata, or a saved hit-frame NPZ')
    parser.add_argument('--check-replay', type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    root = tk.Tk()
    if args.check_replay:
        if not args.load or args.autoconnect:
            parser.error('--check-replay requires --load without --autoconnect')
        check_replay(root, args.load, args.check_replay)
    else:
        Viewer(root, args.autoconnect, args.snapshot, args.load)
        root.mainloop()
