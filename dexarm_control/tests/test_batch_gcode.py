"""Offline invariants for all batch inputs, task separation, bounds and origin return."""
import json
from pathlib import Path
import re
import sys
import tempfile
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from dexarm.batch_gcode import BatchSettings,discover,generate_task,normalize_character
from dexarm.gcode_loader import Settings,compile_gcode,map_paper_coordinates,stream_file

ROOT=Path(__file__).resolve().parents[2]
OUTPUT=ROOT/'output/json_gcode_tasks_20261022'


class BatchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):cls.index=json.loads((OUTPUT/'index.json').read_text(encoding='utf-8'))

    def test_all_sources_covered_and_couplet_glyphs_grouped(self):
        self.assertEqual(self.index['errors'],[])
        self.assertEqual(self.index['task_count'],18)
        plans=[json.loads((OUTPUT/t['directory']/'task.plan.json').read_text(encoding='utf-8')) for t in self.index['tasks']]
        self.assertEqual(sum(p['kind']=='fu' for p in plans),5)
        grouped=[p for p in plans if any('/character/trajectories/' in s['file'].replace('\\','/') for s in p['sources'])]
        self.assertEqual(len(grouped),6)
        self.assertEqual(sum(len(p['characters']) for p in grouped),38)
        for artist in ('01_zhaomengfu_xingshu','02_qigong_xingshu','03_yuyouren_caoshu'):
            pair=[p for p in grouped if p['task_id'].startswith(artist)]
            self.assertEqual({p['role'] for p in pair},{'upper','lower'})
        # The Fu inside a seven-character lower line remains a normal 150 mm cell.
        embedded=[c for p in grouped for c in p['characters'] if c['character']=='福']
        self.assertEqual(embedded[0]['fit']['reference_cell_mm'],150)

    def test_every_task_finishes_lifted_at_same_rail_origin(self):
        for task in self.index['tasks']:
            folder=OUTPUT/task['directory'];p=json.loads((folder/'task.plan.json').read_text(encoding='utf-8'))
            text=(folder/'task.gcode').read_text(encoding='utf-8')
            settings=Settings(paper_z=0,initial=(0,300,16,0),e_min=0,e_max=max(1,p['rail_required_travel_mm']),workspace=p['workspace'])
            commands,stats=compile_gcode(text,settings)
            self.assertEqual(stats['final_xyze'],(0.,300.,16.,0.))
            self.assertIn('G1 E0.000 F1200',text)
            self.assertNotRegex(text,r'\b(?:G92|M2005|M2012|G91|M83)\b')
            self.assertGreaterEqual(stats['bounds']['Z'][0],0)
            self.assertEqual(stats['bounds']['Z'][1],16)
            # A return-to-E0 segment occurs after the final character completion.
            last_char=max(map(int,p['character_end_source_lines']))
            if p['rail_required_travel_mm']:
                self.assertTrue(any(c.rail_move and c.source_line>last_char and c.target[3]==0 for c in commands))
            else:
                self.assertFalse(any(c.rail_move for c in commands))

    def test_current_couplet_geometry_and_orientation_preserved(self):
        task=next(t for t in self.index['tasks'] if t['text']=='春风迎新岁')
        folder=OUTPUT/task['directory'];p=json.loads((folder/'task.plan.json').read_text(encoding='utf-8'))
        self.assertEqual(p['rail_pitch_mm'],120)
        self.assertEqual([c['rail_e_mm'] for c in p['characters']],[0,120,240,360,480])
        old=next((ROOT/'output/couplet_rail_top_down_z7474_20261021').glob('1_*.gcode')).read_text(encoding='utf-8')
        new=(folder/'task.gcode').read_text(encoding='utf-8')
        drawing=lambda t:re.findall(r'^G1 X([-+\d.]+) Y([-+\d.]+) Z[-+\d.]+ F3000$',t,re.M)
        expected=drawing(old)
        self.assertEqual(drawing(new)[:len(expected)],expected)

    def test_insufficient_rail_span_never_shrinks_glyphs(self):
        f=ROOT/'output/calligraphy_10_deepseek_astra/06_春风迎新岁/result.json'
        chars=[normalize_character(c) for c in json.loads(f.read_text(encoding='utf-8'))['characters'][:5]]
        job={'id':'too_long','kind':'couplet_line','role':'upper','characters':chars,'sources':[str(f)]}
        with tempfile.TemporaryDirectory() as tmp,self.assertRaisesRegex(ValueError,'not resized'):
            generate_task(job,Path(tmp)/'task',BatchSettings(rail_span_mm=300))

    def test_fu_near_maximum_and_larger_than_current_couplet_cell(self):
        for t in self.index['tasks']:
            if t['kind']!='fu':continue
            p=json.loads((OUTPUT/t['directory']/'task.plan.json').read_text(encoding='utf-8'))
            fit=p['characters'][0]['fit']
            self.assertAlmostEqual(fit['scale_vs_100mm'],fit['scale_upper_estimate']*.998,places=8)
            self.assertGreater(fit['reference_cell_mm'],150)
            self.assertEqual(fit['rotation_ccw_deg'],0)

    def test_work_coordinates_map_once_and_stay_bounded(self):
        text='G21\nG90\nM82\nG1 Z16 F600\nG1 E10 F600\nM400\nG1 E0 F600\nM400\n'
        mapped=map_paper_coordinates(text,-74.74,-270)
        self.assertIn('Z-58.740',mapped);self.assertIn('E-260.000',mapped);self.assertIn('E-270.000',mapped)
        settings=Settings(paper_z=-74.74,initial=(0,300,-58.74,-270))
        _,stats=compile_gcode(mapped,settings)
        self.assertEqual(stats['final_xyze'],(0,300,-58.74,-270))
        # Existing 480 mm site envelope must reject a seven-character 720 mm task.
        seven=next(t for t in self.index['tasks'] if t['rail_required_travel_mm']>=720)
        p=json.loads((OUTPUT/seven['directory']/'task.plan.json').read_text(encoding='utf-8'))
        mapped=map_paper_coordinates((OUTPUT/seven['directory']/'task.gcode').read_text(encoding='utf-8'),-74.74,-270)
        with self.assertRaisesRegex(ValueError,'E 超出'):
            compile_gcode(mapped,Settings(paper_z=-74.74,initial=(0,300,-58.74,-270),workspace=p['workspace']))

    def test_malformed_sources_and_missing_line_positions_reported(self):
        source=ROOT/'character/trajectories/01_zhaomengfu_xingshu/上联/01_天.json'
        data=json.loads(source.read_text(encoding='utf-8'))
        data['metadata']['position']=2
        with tempfile.TemporaryDirectory() as tmp:
            f=Path(tmp)/'bad.json';f.write_text(json.dumps(data),encoding='utf-8')
            jobs,skip,errors=discover([f],Path(tmp)/'output')
            self.assertFalse(jobs);self.assertTrue(errors)
        data['characters'][0]['strokes'][0]['points'][0]['x']=float('nan')
        with self.assertRaises(ValueError):normalize_character(data['characters'][0])

    def test_stream_maps_original_bytes_without_mutation(self):
        from test_gcode_loader import FakeArm
        import hashlib
        arm=FakeArm(initial=(0.,300.,-58.74,-270.))
        settings=Settings(paper_z=-74.74,initial=arm.pos)
        with tempfile.TemporaryDirectory() as tmp:
            f=Path(tmp)/'task.gcode';payload=b'G21\nG90\nM82\nG1 Z16 F600\nG1 E10 F600\nM400\nG1 E0 F600\nM400\n';f.write_bytes(payload)
            result=stream_file(f,settings,arm_factory=lambda *a,**kw:arm,work_origin=(-74.74,-270),expected_sha256=hashlib.sha256(payload).hexdigest())
            self.assertEqual(result['status'],'COMPLETED');self.assertEqual(arm.pos,(0.,300.,-58.74,-270.))
            self.assertEqual(f.read_bytes(),payload);self.assertFalse(any('G92' in c for c in arm.sent))


if __name__=='__main__':unittest.main()
