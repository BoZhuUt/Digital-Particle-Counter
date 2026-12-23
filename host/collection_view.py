"""Live overlay, distributions and acquisition-rate history for a pulse collection."""
import json
from pathlib import Path
import tkinter as tk
from tkinter import ttk, filedialog, messagebox

import numpy as np
from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg, NavigationToolbar2Tk
from matplotlib.collections import LineCollection
from matplotlib.figure import Figure

from particle_collection import load_collection
from app_info import DISPLAY_VERSION, collection_root


class CollectionWindow:
    def __init__(self, viewer):
        self.viewer = viewer
        self.window = tk.Toplevel(viewer.root)
        self.window.title(f'颗粒脉冲 · 累计采集与过程值 · {DISPLAY_VERSION}')
        width = min(1250, self.window.winfo_screenwidth()-60)
        height = min(920, self.window.winfo_screenheight()-90)
        self.window.geometry(f'{width}x{height}')
        self.window.protocol('WM_DELETE_WINDOW', self.hide)
        body = ttk.Frame(self.window,padding=14)
        body.pack(fill='both',expand=True)
        row = ttk.Frame(body)
        row.pack(fill='x')
        ttk.Label(row,text='目标完整脉冲数').pack(side='left')
        self.target_var = tk.StringVar(value='100')
        self.target_entry = ttk.Entry(row,textvariable=self.target_var,width=7)
        self.target_entry.pack(side='left',padx=(7,14))
        self.start_button = ttk.Button(row,text='开始累计',command=viewer.start_collection)
        self.start_button.pack(side='left')
        self.stop_button = ttk.Button(row,text='停止并保存',command=viewer.stop_collection)
        self.stop_button.pack(side='left',padx=7)
        self.open_button = ttk.Button(row,text='打开已保存统计',command=self.open_saved)
        self.open_button.pack(side='left')
        self.save_button = ttk.Button(row,text='保存统计图片',command=self.save_image)
        self.save_button.pack(side='left',padx=7)
        ttk.Button(row,text='叠加图复位',command=self.reset_overlay_view).pack(side='left')
        row = ttk.Frame(body)
        row.pack(fill='x',pady=(8,4))
        ttk.Label(row,text='保存位置').pack(side='left')
        self.folder_var = tk.StringVar(value=str(collection_root()))
        self.folder_entry = ttk.Entry(row,textvariable=self.folder_var,width=72)
        self.folder_entry.pack(side='left',padx=7,fill='x',expand=True)
        self.folder_button = ttk.Button(row,text='选择目录',command=self.choose_folder)
        self.folder_button.pack(side='left')
        ttk.Label(body,text='使用主窗口的融合、基线、高度和脉宽参数，开始后锁定。达到目标自动停止；手动停止会先保存当前帧。',foreground='#475569').pack(anchor='w')
        self.progress = tk.StringVar(value='等待开始；也可打开历史统计')
        ttk.Label(body,textvariable=self.progress,font=('Microsoft YaHei UI',11,'bold')).pack(anchor='w',pady=(7,3))
        self.timing = tk.StringVar(value='检出率按实际采样时间计算，传输空档未被观测')
        ttk.Label(body,textvariable=self.timing,foreground='#047857').pack(anchor='w')
        self.destination = tk.StringVar(value='')
        ttk.Label(body,textvariable=self.destination,foreground='#64748b').pack(anchor='w',pady=(2,2))
        ttk.Label(body,text='叠加图：鼠标滚轮向上放大、向下缩小；双击或点击“叠加图复位”恢复全图。',foreground='#64748b').pack(anchor='w')
        self.figure = Figure(figsize=(11,6.5),layout='constrained',facecolor='white')
        grid = self.figure.add_gridspec(2,3,height_ratios=[1.3,1])
        self.overlay = self.figure.add_subplot(grid[0,:])
        self.height_axes = self.figure.add_subplot(grid[1,0])
        self.width_axes = self.figure.add_subplot(grid[1,1])
        self.rate_axes = self.figure.add_subplot(grid[1,2])
        self.lines = LineCollection([],colors='#0284c7',alpha=.3,linewidths=.8)
        self.overlay.add_collection(self.lines)
        self.overlay.set(title='合格脉冲叠加（融合后，起点对齐）',xlabel='相对脉冲起点时间 (μs)',ylabel='相对基线 (mV)')
        self.overlay.axvline(0,color='#fb923c',linewidth=.8,linestyle='--')
        self.overlay.set(xlim=(-100,100),ylim=(-10,100))
        self._overlay_full_limits = ((-100,100),(-10,100))
        self._overlay_view_locked = False
        self._setting_overlay_limits = False
        self.overlay.callbacks.connect('xlim_changed',self._overlay_limits_changed)
        self.overlay.callbacks.connect('ylim_changed',self._overlay_limits_changed)
        self.height_axes.set(title='脉冲高度分布',xlabel='融合峰高 (mV)',ylabel='保存脉冲数')
        self.width_axes.set(title='脉宽分布',xlabel='阈值脉宽 (μs)',ylabel='保存脉冲数')
        self.rate_line, = self.rate_axes.plot([],[],color='#047857')
        self.rate_axes.set(title='累计检出率过程值',xlabel='总耗时 (s)',ylabel='个 / 实际采样秒')
        for axes in self.figure.axes:
            axes.grid(alpha=.2)
        self.canvas = FigureCanvasTkAgg(self.figure,master=body)
        self.canvas.get_tk_widget().pack(fill='both',expand=True)
        self.toolbar = NavigationToolbar2Tk(self.canvas,body,pack_toolbar=False)
        self.toolbar.pack(fill='x')
        self.canvas.mpl_connect('scroll_event',self._zoom_overlay)
        self.canvas.mpl_connect('button_press_event',self._overlay_click)
        ttk.Label(body,text='目标数限制保存/叠加的 N 个脉冲；检出率含末帧全部合格脉冲。不是跨帧连续总数，也不是已标定的粒径或浓度。',foreground='#64748b').pack(anchor='w')
        self.shown_path = None
        self._plotted_records = -1
        self.update_buttons()

    def show(self):
        self.window.deiconify()
        self.window.lift()
        self.update_buttons()

    def hide(self):
        if self.viewer.collection_active:
            self.viewer.stop_collection()
        self.window.withdraw()

    def update_buttons(self):
        active = self.viewer.collection_active
        busy = self.viewer.pending or self.viewer.running
        self.start_button['state'] = 'normal' if self.viewer.connected and not busy and not active else 'disabled'
        self.stop_button['state'] = 'normal' if active else 'disabled'
        self.open_button['state'] = 'disabled' if active else 'normal'
        for widget in [self.target_entry,self.folder_entry,self.folder_button]:
            widget['state'] = 'disabled' if active else 'normal'

    def choose_folder(self):
        path = filedialog.askdirectory(parent=self.window,title='选择累计采集保存位置')
        if path:
            self.folder_var.set(path)

    def _overlay_limits_changed(self,axes):
        if not self._setting_overlay_limits:
            self._overlay_view_locked = True

    def _set_overlay_limits(self,xlim,ylim):
        self._setting_overlay_limits = True
        try:
            self.overlay.set_xlim(*xlim)
            self.overlay.set_ylim(*ylim)
        finally:
            self._setting_overlay_limits = False

    def _zoom_overlay(self,event):
        if event.inaxes is not self.overlay or self.toolbar.mode:
            return
        if event.xdata is None or event.ydata is None:
            return
        step = event.step
        if not step:
            step = {'up':1,'down':-1}.get(event.button,0)
        if not step or not np.all(np.isfinite([event.xdata,event.ydata,step])):
            return
        scale = 1.2 ** (-float(np.clip(step,-20,20)))
        xlim = tuple(event.xdata+(value-event.xdata)*scale for value in self.overlay.get_xlim())
        ylim = tuple(event.ydata+(value-event.ydata)*scale for value in self.overlay.get_ylim())
        if not np.all(np.isfinite([*xlim,*ylim])) or xlim[0]>=xlim[1] or ylim[0]>=ylim[1]:
            return
        self._overlay_view_locked = True
        self._set_overlay_limits(xlim,ylim)
        self.canvas.draw_idle()

    def _overlay_click(self,event):
        if event.inaxes is self.overlay and event.button==1 and event.dblclick and not self.toolbar.mode:
            self.reset_overlay_view()

    def reset_overlay_view(self):
        self._overlay_view_locked = False
        self._set_overlay_limits(*self._overlay_full_limits)
        self.canvas.draw_idle()

    def refresh(self, collection=None, loaded=None):
        if collection is not None:
            summary, records, curves, frames = collection.summary(), collection.records, collection.curves, collection.frames
            path = collection.path
        else:
            path, summary, records, curves, frames = loaded
        if self.shown_path != path:
            self._plotted_records = -1
            self._overlay_view_locked = False
        self.shown_path = path
        names = dict(running='正在累计',target_reached='已达目标',manual='手动停止',error='异常停止')
        state = names.get(summary['status'],summary['status'])
        if loaded is not None:
            state = '历史记录（未续采）· '+state
        excess = summary['final_frame_excess']
        if summary.get('recovered_frames'):
            state += f" · 自动恢复 {summary['recovered_frames']} 帧"
        self.progress.set(f"{state} · 已保存 {len(records)} / {summary['target']} 个 · 检出 {summary['detected_pulses']} 个 · 刷新 {summary['refreshes']} 次 / 命中 {summary['hit_refreshes']} 次 · 末帧超额 {excess}")
        self.timing.set(f"实际采样 {summary['acquired_s']:.3f} s · 总耗时 {summary['wall_elapsed_s']:.2f} s · 观测覆盖 {summary['acquisition_coverage']*100:.1f}% · 检出率 {summary['detected_per_sampled_s']:.3f} 个/采样秒")
        self.destination.set(str(path))
        window = summary.get('criteria', {}).get('baseline_window_ms', 0)
        mode = '固定基线'
        if window:
            mode = (f"跟踪 {window:g} ms，基线越界 {summary['outside_baseline_s']:.3f} s，"
                    f"剔除 {summary['rejected_baseline']} 个")
        self.overlay.set_title(f'合格脉冲叠加（起点对齐，{mode}）')
        if len(records) != self._plotted_records:
            self.lines.set_segments(curves)
            if curves:
                xlow = min(float(c[:,0].min()) for c in curves)
                xhigh = max(float(c[:,0].max()) for c in curves)
                ylow = min(float(c[:,1].min()) for c in curves)
                yhigh = max(float(c[:,1].max()) for c in curves)
                pad = max(1,(yhigh-ylow)*.1)
                self._overlay_full_limits = ((xlow,xhigh if xhigh>xlow else xlow+1),(ylow-pad,yhigh+pad))
            else:
                self._overlay_full_limits = ((-100,100),(-10,100))
            if not self._overlay_view_locked:
                self._set_overlay_limits(*self._overlay_full_limits)
            for axes,key,title,label in [(self.height_axes,'height_mv','脉冲高度分布','融合峰高 (mV)'),
                                          (self.width_axes,'width_us','脉宽分布','阈值脉宽 (μs)')]:
                axes.clear()
                axes.hist([float(r[key]) for r in records],bins=min(30,max(3,int(len(records)**.5))),color='#0284c7',alpha=.8)
                axes.set(title=title,xlabel=label,ylabel='保存脉冲数')
                axes.grid(alpha=.2)
            self._plotted_records = len(records)
        xs = [float(f['wall_elapsed_s']) for f in frames]
        counts = np.cumsum([int(f['detected']) for f in frames])
        exposure = np.array([float(f['sampled_s']) for f in frames])
        ys = counts/exposure if len(exposure) else []
        self.rate_line.set_data(xs,ys)
        self.rate_axes.relim()
        self.rate_axes.autoscale_view()
        self.canvas.draw_idle()
        self.update_buttons()

    def save_image(self):
        path = filedialog.asksaveasfilename(parent=self.window,defaultextension='.png',filetypes=[('PNG','*.png')])
        if path:
            self.figure.savefig(path,dpi=150)

    def open_saved(self):
        path = filedialog.askdirectory(parent=self.window,title='选择含 summary.json 的统计目录')
        if path:
            try:
                self.refresh(loaded=(Path(path),*load_collection(path)))
            except Exception as error:
                messagebox.showerror('统计回放失败',str(error),parent=self.window)
