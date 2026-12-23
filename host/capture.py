"""Capture real PA6 data and export CSV, JSON metadata and a PNG."""
import argparse
import json
from pathlib import Path

import matplotlib
matplotlib.use('Agg')
from matplotlib.figure import Figure
import numpy as np

from device import default_reference, Device, RATES, COUNTS, plot_indices

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--port')
parser.add_argument('--rate', type=int, choices=RATES, default=1_000_000)
parser.add_argument('--samples', type=int, choices=COUNTS, default=100_000)
parser.add_argument('--reference', type=float, help='Measured VREF+ override; defaults to connected board nominal')
parser.add_argument('--output', type=Path, default=Path('captures/pa6.csv'))
args = parser.parse_args()
device = Device(args.port)
try:
    args.reference = default_reference(dict(device.info, reference_v=args.reference)) if args.reference is not None else default_reference(device.info)
    frame = device.capture(args.rate, args.samples)
finally:
    device.close()
frame.save_csv(args.output, args.reference)
figure = Figure(figsize=(11, 7), layout='constrained')
overview, axes = figure.subplots(2, 1)
indices = plot_indices(frame.codes)
overview.plot(indices * 1000 / args.rate, frame.codes[indices].astype(float) * args.reference / 65535,
              color='#0284c7', linewidth=.7)
overview.set(xlabel='Time (ms)', ylabel='Voltage (V)', title=f'Full frame: {len(frame.codes):,} samples / {len(frame.codes)*1000/args.rate:g} ms')
overview.grid(True, alpha=.25)
count = min(len(frame.codes), max(2, args.rate // 1000))
axes.plot(np.arange(count) * 1000 / args.rate, frame.volts(args.reference)[:count], '.-',
          color='#0284c7', linewidth=1, markersize=2)
axes.set(xlabel='Time (ms)', ylabel='Voltage (V)', title=f'PA6 / ADC1 - real USB capture, {args.rate:,} samples/s')
axes.set_ylim(-.15, args.reference * 1.08)
axes.grid(True, alpha=.25)
figure.savefig(args.output.with_suffix('.png'), dpi=150)
print(json.dumps(dict(frame.header, statistics=frame.statistics(args.reference)), indent=2))
