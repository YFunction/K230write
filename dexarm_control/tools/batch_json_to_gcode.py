"""Batch normalized JSON trajectories into independent paper-Z0 GCode tasks."""
import argparse
import json
from pathlib import Path
import sys
ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/'dexarm_control'))
from dexarm.batch_gcode import BatchSettings,convert

DEFAULT_INPUTS=[ROOT/'character/trajectories',ROOT/'output/astra_text_json_split_20261021',ROOT/'output/calligraphy_10_deepseek_astra']
DEFAULT_OUTPUT=ROOT/'output/json_gcode_tasks_20261022'


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('inputs',nargs='*',type=Path,help='JSON 文件或目录；目录递归扫描')
    p.add_argument('--output','-o',type=Path,default=DEFAULT_OUTPUT)
    p.add_argument('--cell',type=float,default=150.,help='多字任务参考字格 mm，默认当前 1.5 倍：150')
    p.add_argument('--pitch',type=float,default=120.,help='最小字距 mm，必要时增大以防重叠')
    p.add_argument('--rail-span',type=float,default=1000.,help='生成规划上限 mm，不代表实机行程已标定')
    p.add_argument('--lift',type=float,default=16.)
    a=p.parse_args()
    result=convert(a.inputs or DEFAULT_INPUTS,a.output,BatchSettings(cell_mm=a.cell,pitch_mm=a.pitch,rail_span_mm=a.rail_span,lift_mm=a.lift))
    print(json.dumps({'task_count':result['task_count'],'skipped_files':len(result['skipped']),'errors':result['errors'],
        'index':str(a.output.resolve()/'index.json'),'coordinate_system':'Z0=paper, E0=task origin; every task returns to E0'},ensure_ascii=False,indent=2))
    if result['errors']:raise SystemExit(1)


if __name__=='__main__':main()
