import csv
import json
from pathlib import Path
import tempfile
import unittest
import zlib

import numpy as np
from device import Waveform
from particle_collection import (ParticleCriteria, PulseCollection, detect_particles,
                                 load_collection, load_saved_frame)


def make_frame(starts=(), width=96, height=.03, sequence=1, samples=4096, noise=False):
    volts = np.full(samples,1.25)
    if noise:
        volts += np.tile([.03]*4+[-.03]*4,(samples+7)//8)[:samples]
    for start in starts:
        volts[start:min(samples,start+width)] += height
    codes = np.rint(volts*65535/3.31).astype('<u2')
    return Waveform(dict(samples=samples,sample_rate_hz=1_000_000,sequence=sequence,
                         crc32=zlib.crc32(codes.tobytes()),adc_error=0,dma_error=0),codes)


def drifting_frame():
    volts = np.full(4096, 1.25)
    volts[:2048] = 1.21
    volts[2048:] = 1.27
    for start in [800, 2800]:
        volts[start:start+46] += .060
    codes = np.rint(volts*65535/3.31).astype('<u2')
    return Waveform(dict(samples=len(codes), sample_rate_hz=1_000_000, sequence=1,
                         crc32=zlib.crc32(codes.tobytes())), codes)


class DetectionChecks(unittest.TestCase):
    def test_tracking_recovers_equal_pulses_at_two_levels(self):
        frame = drifting_frame()
        before = frame.codes.copy()
        thresholds = dict(height_mv=50, return_mv=30)
        fixed = detect_particles(frame, criteria=ParticleCriteria(**thresholds), fusion=2)
        self.assertEqual(len(fixed.events), 1)
        tracked = detect_particles(frame, criteria=ParticleCriteria(**thresholds, baseline_window_ms=.5), fusion=2)
        self.assertEqual([e['start_sample'] for e in tracked.events], [800, 2800])
        for event, base in zip(tracked.events, [1.21, 1.27]):
            self.assertAlmostEqual(event['peak_baseline_v'], base, delta=.0001)
            self.assertAlmostEqual(event['peak_v'], base+.060, delta=.0001)
            self.assertAlmostEqual(event['height_mv'], 60, delta=.1)
            self.assertEqual(event['width_us'], 46)
            self.assertAlmostEqual(event['area_v_us'], .060*46, delta=.005)
        np.testing.assert_array_equal(before, frame.codes)

    def test_slow_drift_and_dip_do_not_trigger(self):
        frame = make_frame()
        volts = np.interp(np.arange(4096), [0, 1400, 2600, 3400, 4095], [1.25, 1.28, 1.20, 1.25, 1.25])
        frame.codes = np.rint(volts*65535/3.31).astype('<u2')
        result = detect_particles(frame, criteria=ParticleCriteria(baseline_window_ms=.5), fusion=2)
        self.assertEqual(result.events, [])
        self.assertLess(result.baseline_v.min(), 1.22)
        self.assertGreater(result.baseline_v.max(), 1.27)

    def test_tracking_window_is_time_based_and_handles_large_fusion(self):
        for rate in (100000, 250000, 500000, 1000000):
            for fusion in (1, 2, 8, 32, 128, 256):
                frame = make_frame()
                frame.header['sample_rate_hz'] = rate
                result = detect_particles(frame, criteria=ParticleCriteria(baseline_window_ms=1), fusion=fusion)
                self.assertEqual(len(result.baseline_v), len(result.volts))
                self.assertEqual(result.events, [])
                self.assertGreaterEqual(result.baseline_points, 9)
                if result.baseline_points > 9:
                    self.assertAlmostEqual(result.baseline_points*fusion/rate, .001, delta=1.01*fusion/rate)
        short = detect_particles(frame, criteria=ParticleCriteria(baseline_window_ms=50), fusion=256)
        self.assertEqual(short.baseline_points, len(short.volts))

    def test_tracking_still_rejects_edge_fragments(self):
        frame = make_frame([0, 4000], width=96)
        result = detect_particles(frame, criteria=ParticleCriteria(baseline_window_ms=1))
        self.assertTrue(result.partial_start and result.partial_end)
        self.assertEqual(result.events, [])
        for params in [dict(baseline_window_ms=-1),dict(baseline_window_ms=1, baseline_tolerance_mv=-1)]:
            with self.assertRaises(ValueError):
                detect_particles(frame, criteria=ParticleCriteria(**params))

    def test_unrestricted_tracking_ignores_nominal_level(self):
        criteria = ParticleCriteria(baseline_v=.8, baseline_window_ms=.5, baseline_tolerance_mv=0,
                                    height_mv=50, return_mv=30)
        result = detect_particles(drifting_frame(), criteria=criteria, fusion=2)
        self.assertEqual(len(result.events), 2)
        self.assertEqual(result.rejected_baseline, 0)
        self.assertEqual(result.outside_baseline_s, 0)

    def test_large_fusions_keep_exact_width_at_all_hardware_sample_rates(self):
        criteria = ParticleCriteria(max_width_us=50000)
        for rate in [100000,250000,500000,1000000]:
            for fusion in [16,32,64,128,256]:
                with self.subTest(rate=rate,fusion=fusion):
                    frame = make_frame([4096],width=1024,samples=100000)
                    frame.header['sample_rate_hz'] = rate
                    result = detect_particles(frame,criteria=criteria,fusion=fusion)
                    self.assertEqual(len(result.events),1)
                    self.assertAlmostEqual(result.events[0]['width_us'],1024*1e6/rate)
                    self.assertAlmostEqual(result.summary()['observed_duration_s'],100000/rate)

    def test_partial_tail_does_not_supply_a_full_group_of_release_time(self):
        frame = make_frame([386*256],width=3*256,samples=100000)
        too_short = detect_particles(frame,criteria=ParticleCriteria(release_us=448),fusion=256)
        enough = detect_particles(frame,criteria=ParticleCriteria(release_us=400),fusion=256)
        self.assertEqual(too_short.events,[])
        self.assertTrue(too_short.partial_end)
        self.assertEqual(len(enough.events),1)

    def test_partial_tail_width_uses_actual_group_center(self):
        frame = make_frame([388*256],width=512,samples=100000)
        found = detect_particles(frame,fusion=256)
        self.assertEqual(len(found.events),1)
        self.assertAlmostEqual(found.events[0]['width_us'],464)
        self.assertAlmostEqual(found.events[0]['area_v_us'],.03*512,delta=.03)
        rejected = detect_particles(frame,criteria=ParticleCriteria(min_width_us=480),fusion=256)
        self.assertEqual(rejected.events,[])
        self.assertEqual(rejected.rejected_short,1)

    def test_fusion_recovers_weak_pulse_and_preserves_raw_codes(self):
        frame = make_frame([320],height=.02,noise=True)
        original = frame.codes.copy()
        criteria = ParticleCriteria(height_mv=15,return_mv=5,release_us=8)
        raw = detect_particles(frame,criteria=criteria,fusion=1)
        fused = detect_particles(frame,criteria=criteria,fusion=8)
        self.assertEqual(len(raw.events),0)
        self.assertEqual(len(fused.events),1)
        self.assertAlmostEqual(fused.events[0]['height_mv'],20,delta=.1)
        self.assertEqual(fused.events[0]['width_us'],96)
        self.assertEqual(fused.events[0]['peak_sample']%8,3.5)
        np.testing.assert_array_equal(frame.codes,original)

    def test_both_width_limits_are_enforced(self):
        criteria = ParticleCriteria(min_width_us=24,max_width_us=128,release_us=8)
        self.assertEqual(len(detect_particles(make_frame([320],width=96),criteria=criteria).events),1)
        short = detect_particles(make_frame([320],width=8),criteria=criteria)
        wide = detect_particles(make_frame([320],width=400),criteria=criteria)
        self.assertEqual(short.rejected_short,1)
        self.assertEqual(wide.rejected_wide,1)
        self.assertEqual(short.events+wide.events,[])

    def test_boundary_fragments_are_not_counted(self):
        result = detect_particles(make_frame([0,4000],width=96))
        self.assertEqual(result.events,[])
        self.assertTrue(result.partial_start and result.partial_end)

    def test_invalid_relative_threshold_and_width_are_rejected(self):
        for criteria in [ParticleCriteria(height_mv=5,return_mv=10),ParticleCriteria(min_width_us=100,max_width_us=50),ParticleCriteria(baseline_v=float('nan'))]:
            with self.assertRaises(ValueError):
                detect_particles(make_frame(),criteria=criteria)


class CollectionChecks(unittest.TestCase):
    def setUp(self):
        self.temp_root = Path.cwd().resolve()
        self.temp = tempfile.TemporaryDirectory(dir=self.temp_root,prefix='.dpc-collection-test-')
        self.path = Path(self.temp.name).resolve()
        self.assertEqual(self.path.parent,self.temp_root)
        self.addCleanup(self.temp.cleanup)
        self.now = [0.0]

    def collection(self,target=3):
        return PulseCollection(self.path,target,ParticleCriteria(),3.31,8,1_000_000,4096,clock=lambda:self.now[0])

    def test_tracking_excludes_out_of_range_and_replays_relative_overlay(self):
        criteria = ParticleCriteria(baseline_window_ms=.5, baseline_tolerance_mv=30,
                                    height_mv=50, return_mv=30)
        run = PulseCollection(self.path,1,criteria,3.31,2,1_000_000,4096)
        original = drifting_frame()
        result = run.accept(original)
        self.assertEqual(result.rejected_baseline, 1)
        summary, records, curves, frames = load_collection(run.path)
        self.assertEqual(summary['criteria']['baseline_window_ms'], .5)
        self.assertEqual(summary['rejected_baseline'], 1)
        self.assertEqual(int(frames[0]['rejected_baseline']), 1)
        self.assertAlmostEqual(summary['outside_baseline_s'], .002048, delta=.000016)
        self.assertAlmostEqual(summary['acquired_s'], .004096)
        self.assertEqual(records[0]['start_sample'], 2800)
        self.assertAlmostEqual(records[0]['peak_baseline_v'], 1.27, delta=.0001)
        np.testing.assert_array_equal(curves[0], run.curves[0])
        self.assertAlmostEqual(curves[0][:,1].max(), 60, delta=.1)
        with np.load(run.path/records[0]['pulse_file'], allow_pickle=False) as data:
            np.testing.assert_allclose((data['fused_v']-data['baseline_trace_v'])*1000, data['delta_mv'])
        np.testing.assert_array_equal(load_saved_frame(run.path/records[0]['frame_file']).codes, original.codes)

    def test_target_multiple_hits_empty_frames_and_unbiased_final_frame_rate(self):
        run = self.collection()
        for number,starts in enumerate([[],[320,960],[320,960]],1):
            self.now[0] = number
            run.accept(make_frame(starts,sequence=number))
        summary = run.summary()
        self.assertEqual(summary['status'],'target_reached')
        self.assertEqual(summary['stored_pulses'],3)
        self.assertEqual(summary['detected_pulses'],4)
        self.assertEqual(summary['final_frame_excess'],1)
        self.assertEqual(summary['refreshes'],3)
        self.assertEqual(summary['hit_refreshes'],2)
        self.assertAlmostEqual(summary['acquired_s'],.012288)
        self.assertAlmostEqual(summary['wall_elapsed_s'],3)
        self.assertAlmostEqual(summary['detected_per_sampled_s'],4/.012288)
        self.assertEqual(len(list((run.path/'frames').glob('*.npz'))),2)
        self.assertEqual(len(list((run.path/'pulses').glob('*.npz'))),3)
        with self.assertRaises(RuntimeError):
            run.accept(make_frame([320],sequence=4))

    def test_persisted_overlay_replay_and_raw_frame_crc(self):
        run = self.collection(1)
        original = make_frame([320],sequence=1)
        self.now[0] = .5
        run.accept(original)
        summary,records,curves,frames = load_collection(run.path)
        self.assertEqual(summary['stored_pulses'],1)
        self.assertEqual(len(records),1)
        np.testing.assert_array_equal(curves[0],run.curves[0])
        self.assertIn(0,curves[0][:,0])
        loaded = load_saved_frame(run.path/records[0]['frame_file'])
        np.testing.assert_array_equal(loaded.codes,original.codes)
        self.assertEqual(len(frames),1)

    def test_large_fusion_stores_baseline_context_on_both_sides(self):
        run = PulseCollection(self.path,1,ParticleCriteria(),3.31,256,1_000_000,100000)
        run.accept(make_frame([4096],width=1024,samples=100000))
        self.assertEqual(run.summary()['status'],'target_reached')
        self.assertAlmostEqual(run.curves[0][0,1],0,delta=.1)
        self.assertAlmostEqual(run.curves[0][-1,1],0,delta=.1)
        self.assertLess(run.curves[0][0,0],0)

    def rising_frame(self):
        frame = make_frame()
        volts = np.full(4096,1.25)
        volts[320:368] += np.repeat([.025,.035,.055,.045,.030,.025],8)
        frame.codes = np.rint(volts*65535/3.31).astype('<u2')
        frame.header['crc32'] = zlib.crc32(frame.codes.tobytes())
        return frame

    def test_overlay_zero_is_threshold_start_and_peak_remains_later(self):
        run = self.collection(1)
        run.accept(self.rising_frame())
        curve = run.curves[0]
        self.assertEqual(curve[curve[:,1].argmax(),0],16)
        self.assertIn(0,curve[:,0])
        self.assertEqual(run.summary()['overlay_alignment'],'pulse_start')
        _,_,curves,_ = load_collection(run.path)
        np.testing.assert_array_equal(curves[0],curve)
        with np.load(run.path/run.records[0]['pulse_file'],allow_pickle=False) as data:
            self.assertEqual(str(data['alignment']),'pulse_start')

    def test_legacy_peak_aligned_files_replay_at_start_without_rewriting(self):
        run = self.collection(1)
        run.accept(self.rising_frame())
        curve = run.curves[0].copy()
        record = run.records[0]
        path = run.path/record['pulse_file']
        with np.load(path,allow_pickle=False) as data:
            legacy = {key:data[key].copy() for key in data.files if key not in ('alignment','alignment_time_us')}
        peak_delay = record['peak_sample']*1e6/run.rate-record['start_us']
        legacy['time_us'] -= peak_delay
        np.savez_compressed(path,**legacy)
        before = path.read_bytes()
        _,records,curves,_ = load_collection(run.path)
        np.testing.assert_allclose(curves[0],curve,atol=1e-9)
        self.assertEqual(records[0]['width_us'],record['width_us'])
        self.assertEqual(records[0]['height_mv'],record['height_mv'])
        self.assertEqual(path.read_bytes(),before)

    def test_manual_stop_without_hits_is_saved_and_does_not_divide_by_zero(self):
        run = self.collection()
        run.finish('manual')
        saved = json.loads((run.path/'summary.json').read_text(encoding='utf-8'))
        self.assertEqual(saved['detected_per_sampled_s'],0)
        self.assertEqual(saved['status'],'manual')

    def test_duplicate_frame_cannot_be_counted_twice(self):
        run = self.collection()
        run.accept(make_frame([320],sequence=7))
        with self.assertRaises(ValueError):
            run.accept(make_frame([320],sequence=7))
        self.assertEqual(run.summary()['stored_pulses'],1)

    def test_error_stop_keeps_existing_pulses(self):
        run = self.collection()
        run.accept(make_frame([320],sequence=1))
        run.finish('error','test transport failure')
        saved,records,_,_ = load_collection(run.path)
        self.assertEqual(saved['status'],'error')
        self.assertEqual(saved['error'],'test transport failure')
        self.assertEqual(len(records),1)
