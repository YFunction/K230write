"""Offline replay of geometry, unknown outcomes and cancellation. No physical port."""
import json
import itertools
from pathlib import Path
import re
import sys
import tempfile
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from dexarm.gcode_loader import Settings,GCodeError,UserStopped,compile_gcode,read_position,stream_file


class FakeArm:
    def __init__(self,*args,initial=(0.,300.,-57.74,-270.),fail_move=False,stop=None,**kwargs):
        self.pos=initial;self.fail_move=fail_move;self.stop=stop;self.sent=[];self.closed=False;self.raw=[]
        self.transport=SimpleNamespace(send_raw=self.raw.append)
    def connect(self):pass
    def close(self):self.closed=True
    def get_firmware_version(self):return 'Firmware V2.4.4'
    def get_hardware_version(self):return 'Hardware V3.2'
    def send(self,code,timeout_s=None):
        self.sent.append(code)
        if code=='M114':
            row='X:%.3f Y:%.3f Z:%.3f E:%.3f'%self.pos
            text=row+'\nReal position '+row+'\nok'
        elif code=='M888':text='The current module is PEN\nok'
        elif code=='M503':text='M92 X482.54 Y482.54 Z482.54 E170.40\nFRONT_MODULE_OFFSET101.50\nok'
        elif code=='M2014':text='Conveyor belt stop\nok'
        else:
            text='ok'
            if code.startswith('G1 '):
                if self.fail_move:raise TimeoutError('Outcome unknown')
                v=dict((a,float(x)) for a,x in re.findall(r'([XYZE])([-+\d.]+)',code))
                self.pos=tuple(v.get(a,self.pos[i]) for i,a in enumerate('XYZE'))
                if self.stop:self.stop.set()
        return SimpleNamespace(text=text)


class LoaderTests(unittest.TestCase):
    def test_actual_corrected_file(self):
        path=Path(__file__).resolve().parents[2]/'output/couplet_rail_top_down_150_20261021/upper.bounded.device.gcode'
        plan=json.loads(path.with_name('upper.ready.plan.json').read_text(encoding='utf-8'))
        settings=Settings(paper_z=plan['paper_device_z_mm'],initial=tuple(plan['initial_expected_xyze_mm']))
        cmds,stats=compile_gcode(path.read_text(encoding='utf-8'),settings)
        self.assertEqual(stats['final_xyze'],(0.,300.,-57.74,210.))
        self.assertGreater(stats['draw_segments'],3000)
        self.assertTrue(all(c.target is None or -270<=c.target[3]<=210 for c in cmds))

    def test_reject_coordinates_modes_and_continuous_motion(self):
        for bad in ['M2012 F1200 D0','M2005','G92 E0','G91','G20','M83',
                    'G1 X-250 Y20 F6000','G1 E211 F1200','G1 E-271 F1200',
                    'G1 X0 Y300 E-260 F1200','G1 Z-74.740 F600',
                    'G1 Z-73.740 F600\nG1 E-260 F1200',
                    'G1 Z-73.740 F600\nG1 X1 Y300 F3000']:
            with self.subTest(bad=bad),self.assertRaises(GCodeError):compile_gcode(bad,Settings())

    def test_split_long_rail_move_with_monotonic_endpoints(self):
        cmds,stats=compile_gcode('G1E-150F1200',Settings())
        e=-270
        for c in cmds:
            if c.rail_move:
                self.assertTrue(0<c.target[3]-e<=10.000001);e=c.target[3]
        self.assertEqual(e,-150)
        self.assertGreater(stats['rail_segments'],1)

    def stream(self,arm,text='G1 E-260 F1200',stop=None):
        folder=tempfile.TemporaryDirectory();self.addCleanup(folder.cleanup)
        path=Path(folder.name)/'sample.gcode';path.write_text(text,encoding='utf-8')
        return path,lambda:stream_file(path,Settings(),stop,run_root=Path(folder.name)/'runs',arm_factory=lambda *a,**k:arm)

    def test_unknown_move_outcome_never_retried_and_stop_attempted(self):
        arm=FakeArm(fail_move=True);path,run=self.stream(arm)
        with self.assertRaises(TimeoutError):run()
        self.assertEqual(len([c for c in arm.sent if c.startswith('G1 ')]),1)
        self.assertEqual(arm.raw,[b'M410\r\n']);self.assertTrue(arm.closed)
        record=json.loads(next((path.parent/'runs').glob('*/execution.json')).read_text(encoding='utf-8'))
        self.assertEqual(record['status'],'FAILED_AFTER_MOTION_ATTEMPT')
        self.assertTrue(record['last_attempted_command']['code'].startswith('G1 E'))

    def test_start_mismatch_sends_no_motion(self):
        arm=FakeArm(initial=(0,300,-57.74,0));_,run=self.stream(arm)
        ticks=itertools.count()
        with patch('dexarm.gcode_loader.time.monotonic',side_effect=lambda:next(ticks)*1.), \
                patch('dexarm.gcode_loader.time.sleep'),self.assertRaises(GCodeError):
            run()
        self.assertFalse(any(c.startswith('G1 ') for c in arm.sent));self.assertTrue(arm.closed)

    def test_cancellation_prevents_next_segment(self):
        stop=threading.Event();arm=FakeArm(stop=stop);_,run=self.stream(arm,'G1 E-150 F1200',stop)
        with self.assertRaises(UserStopped):run()
        self.assertEqual(len([c for c in arm.sent if c.startswith('G1 ')]),1)
        self.assertEqual(arm.raw,[b'M410\r\n'])

    def test_success_waits_for_motion_and_closes(self):
        arm=FakeArm();_,run=self.stream(arm);report=run()
        self.assertEqual(report['status'],'COMPLETED');self.assertTrue(arm.closed)
        self.assertEqual(arm.pos,(0.,300.,-57.74,-260.))
        self.assertIn('M400',arm.sent)

    def test_m114_uses_real_position_when_planner_is_ahead(self):
        class PositionArm:
            def send(self,code):
                self.code=code
                return SimpleNamespace(text=(
                    'X:12.95 Y:290.60 Z:-62.50 E:405.00\n'
                    'Real position X:13.42 Y:291.32 Z:-55.73 E:405.00\nok'))
        arm=PositionArm()
        self.assertEqual(read_position(arm),(13.42,291.32,-55.73,405.))
        self.assertEqual(arm.code,'M114')

    def test_m114_planned_only_is_not_accepted_as_real(self):
        class PlannerOnlyArm:
            calls=0
            def send(self,code):
                self.calls+=1
                return SimpleNamespace(text='X:0 Y:300 Z:-57.74 E:-270\nok')
        arm=PlannerOnlyArm()
        with patch('dexarm.gcode_loader.time.sleep'), \
                self.assertRaisesRegex(GCodeError,'实际位置'):
            read_position(arm)
        self.assertEqual(arm.calls,5)

    def test_checkpoint_waits_for_real_position(self):
        class LaggingArm(FakeArm):
            lag=0
            previous=None
            def send(self,code,timeout_s=None):
                if code.startswith('G1 '):
                    self.previous=self.pos
                    self.lag=2
                if code=='M114' and self.lag:
                    self.sent.append(code)
                    self.lag-=1
                    planned='X:%.3f Y:%.3f Z:%.3f E:%.3f'%self.pos
                    real='X:%.3f Y:%.3f Z:%.3f E:%.3f'%self.previous
                    return SimpleNamespace(text=planned+'\nReal position '+real+'\nok')
                return super().send(code,timeout_s)
        arm=LaggingArm();_,run=self.stream(arm,'G1 Z-58.740 F1800')
        with patch('dexarm.gcode_loader.time.sleep'):
            report=run()
        self.assertEqual(report['status'],'COMPLETED')
        self.assertEqual(report['verified_commands'],report['summary']['commands'])
        self.assertEqual(report['final_actual_xyze'],(0.,300.,-58.74,-270.))
        self.assertGreaterEqual(arm.sent.count('M114'),4)

    def test_long_drawing_never_sends_more_than_eight_unverified_moves(self):
        arm=FakeArm()
        drawing='\n'.join('G1 X%.3f Y300 Z-73.740 F3000'%(i*.2)
                          for i in range(1,26))
        text='G1 Z-73.740 F600\n'+drawing+'\nG1 Z-57.740 F1800'
        _,run=self.stream(arm,text)
        report=run()
        outstanding=0;maximum=0
        for code in arm.sent:
            if code.startswith('G1 '):
                outstanding+=1;maximum=max(maximum,outstanding)
            elif code=='M400':outstanding=0
        self.assertLessEqual(maximum,8)
        self.assertEqual(report['verified_commands'],report['summary']['commands'])

    def test_changed_file_rejected_before_connection(self):
        arm=FakeArm();path,_=self.stream(arm)
        with self.assertRaisesRegex(GCodeError,'改变'):
            stream_file(path,Settings(),arm_factory=lambda *a,**k:arm,expected_sha256='0'*64)
        self.assertEqual(arm.sent,[])


if __name__=='__main__':unittest.main()
