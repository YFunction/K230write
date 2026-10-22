"""Offline trajectory JSON -> independent, return-to-origin paper-coordinate tasks."""
from __future__ import annotations
from dataclasses import asdict,dataclass
import hashlib
import json
import math
from pathlib import Path
import re
import sys
import numpy as np
from .gcode_loader import WORKSPACE_WINDOWS

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/'writeapi/engine'))
from core.char_coords import char_to_actual,_smooth_points

WORKSPACES={name:WORKSPACE_WINDOWS[name] for name in ('batch_couplet','front_fu')}


@dataclass(frozen=True)
class BatchSettings:
    cell_mm:float=150.
    pitch_mm:float=120.
    gap_mm:float=15.
    lift_mm:float=16.
    rail_span_mm:float=1000.
    rail_step_mm:float=10.
    draw_feed:int=3000
    travel_feed:int=6000
    rail_feed:int=1200


def sha(path):return hashlib.sha256(Path(path).read_bytes()).hexdigest()
def canonical(value):return json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':'))
def write_json(path,value):Path(path).write_text(json.dumps(value,ensure_ascii=False,indent=2),encoding='utf-8')
def slug(text):return re.sub(r'[<>:"/\\|?*\x00-\x1f]+','_',str(text)).strip(' .')[:90] or 'task'


def strict_resample(points,step=.5):
    if len(points)<2:return points
    import bisect
    arc=[0.]
    for a,b in zip(points,points[1:]):arc.append(arc[-1]+math.dist(a[:2],b[:2]))
    if not arc[-1]:return points[:1]
    count=math.ceil(arc[-1]/(step-math.sqrt(2)*.001-1e-8));out=[points[0]]
    for k in range(1,count):
        t=arc[-1]*k/count;j=min(len(points)-1,bisect.bisect_right(arc,t))
        q=(t-arc[j-1])/(arc[j]-arc[j-1])
        out.append(tuple(round(a+(b-a)*q,3) for a,b in zip(points[j-1],points[j])))
    return out+[points[-1]]


def normalize_character(c):
    if not isinstance(c,dict) or not isinstance(c.get('character'),str) or not c['character']:
        raise ValueError('Missing character label')
    if not isinstance(c.get('strokes'),list) or not c['strokes']:raise ValueError('Missing stroke list')
    result={'character':c['character'],'strokes':[]};seen=set()
    for index,s in enumerate(c['strokes'],1):
        if not isinstance(s,dict):raise ValueError('Stroke must be an object')
        order=s.get('order',index)
        if not isinstance(order,int) or order<1 or order in seen:raise ValueError('Invalid/duplicate stroke order')
        seen.add(order);pts=s.get('points')
        if not isinstance(pts,list) or not pts:raise ValueError('Empty stroke')
        clean=[]
        for p in pts:
            if not isinstance(p,dict):raise ValueError('Expected normalized point objects, not derived millimeter arrays')
            x,y=float(p['x']),float(p['y'])
            if not (math.isfinite(x) and math.isfinite(y) and 0<=x<=1 and 0<=y<=1):
                raise ValueError('x/y must be finite normalized coordinates in [0,1]')
            clean.append({'x':x,'y':y,'z':0.,'v':.5})
        result['strokes'].append({'order':order,'stroke_type':str(s.get('stroke_type','')),'points':clean})
    result['strokes'].sort(key=lambda s:s['order'])
    return result


def discover(inputs,output):
    """Group per-glyph line JSON; prefer canonical result over derived/vision duplicates."""
    paths=set();output=Path(output).resolve();skipped=[];errors=[];groups={};singles=[]
    for value in inputs:
        p=Path(value).resolve()
        if not p.exists():raise ValueError('Input not found: '+str(p))
        paths.update([p] if p.is_file() else p.rglob('*.json'))
    canonical_results={}
    for p in paths:
        if p.name=='result.json':
            try:canonical_results[p.parent]=json.loads(p.read_text(encoding='utf-8-sig'))
            except (ValueError,UnicodeError):pass
    for p in sorted(paths):
        if p.resolve().is_relative_to(output):continue
        try:
            data=json.loads(p.read_text(encoding='utf-8-sig'))
            if not isinstance(data,dict) or 'characters' not in data:
                skipped.append({'file':str(p),'reason':'not a character trajectory'});continue
            if data.get('units')=='mm':
                skipped.append({'file':str(p),'reason':'derived millimeter trajectory; normalized source is required'});continue
            raw=data['characters']
            if not isinstance(raw,list) or not raw:raise ValueError('Empty characters')
            chars=[normalize_character(c) for c in raw];meta=data.get('metadata',{})
            if not isinstance(meta,dict):raise ValueError('Metadata must be an object')
            base=canonical_results.get(p.parent)
            if p.name!='result.json' and isinstance(base,dict) and isinstance(base.get('characters'),list):
                basechars=[normalize_character(c) for c in base['characters']]
                same_points=any(canonical(chars)==canonical(basechars[i:i+len(chars)]) for i in range(len(basechars)-len(chars)+1))
                text=''.join(c['character'] for c in chars);base_text=''.join(c['character'] for c in basechars)
                vision_stage=p.name in ('vision_upper.json','vision_lower.json') and text in base_text
                if same_points or vision_stage:
                    skipped.append({'file':str(p),'reason':'covered by canonical result.json'});continue
            if meta.get('pair_id') and meta.get('line') in ('上联','下联'):
                if len(chars)!=1:raise ValueError('Per-glyph line metadata requires one character')
                position=meta.get('position')
                if not isinstance(position,int) or position<1:raise ValueError('Missing numeric line position')
                key=(str(p.parent.parent),meta['pair_id'],meta['line'])
                groups.setdefault(key,[]).append((position,chars[0],p,meta))
                continue
            title=meta.get('title',meta.get('char',''.join(c['character'] for c in chars)))
            if meta.get('kind')=='couplet':
                halves=re.split(r'[／/\n|]',str(title))
                if len(halves)==2 and sum(len(x.strip()) for x in halves)==len(chars):n=len(halves[0].strip())
                elif len(chars)%2==0:n=len(chars)//2
                else:raise ValueError('Cannot split couplet into two complete lines')
                for role,part in [('upper',chars[:n]),('lower',chars[n:])]:
                    singles.append({'id':p.parent.name+'_'+role,'kind':'couplet_line','role':role,'characters':part,'sources':[str(p)]})
            else:
                kind='fu' if len(chars)==1 and chars[0]['character']=='福' else 'text'
                singles.append({'id':p.parent.name+'_'+p.stem,'kind':kind,'role':'single','characters':chars,'sources':[str(p)]})
        except (ValueError,TypeError,KeyError,UnicodeError) as exc:errors.append({'file':str(p),'error':str(exc)})
    for key,items in sorted(groups.items()):
        items.sort(key=lambda row:row[0]);positions=[r[0] for r in items]
        if positions!=list(range(1,len(items)+1)):
            errors.append({'file':key[0],'error':'Missing or duplicate positions in '+key[2]});continue
        chars=[r[1] for r in items];text=''.join(c['character'] for c in chars)
        expected={r[3].get('line_text',text) for r in items}
        if expected!={text}:
            errors.append({'file':key[0],'error':'Incomplete or inconsistent line_text for '+key[2]});continue
        singles.append({'id':key[1]+'_'+key[2],'kind':'couplet_line','role':'upper' if key[2]=='上联' else 'lower',
                        'characters':chars,'sources':[str(r[2]) for r in items]})
    return singles,skipped,errors


def _dense(strokes,spacing=.5):
    pts=[p[:2] for s in strokes for p in s['points']];out=[]
    for a,b in zip(pts,pts[1:]):
        count=max(1,math.ceil(math.dist(a,b)/spacing))
        out.extend((a[0]+(b[0]-a[0])*i/count,a[1]+(b[1]-a[1])*i/count) for i in range(count))
    out.append(pts[-1]);return np.asarray(out)


def _yrange(points,workspace):
    xmin,xmax,ymin,ymax,rmin,rmax=workspace;x=points[:,0];y=points[:,1]
    if x.min()<xmin or x.max()>xmax:return math.inf,-math.inf
    lower=float(np.max(np.maximum(ymin,np.sqrt(np.maximum(rmin*rmin-x*x,0)))-y))
    upper=float(np.min(np.minimum(ymax,np.sqrt(np.maximum(rmax*rmax-x*x,0)))-y))
    return lower,upper


def make_couplet_character(char,settings):
    actual=char_to_actual(char,anchor=(-settings.cell_mm/2,240),size=settings.cell_mm,feed_depth=0,pressure_scale=0)
    strokes=[dict(s,points=_smooth_points(s['points'],.5)) for s in actual]
    pts=[p for s in strokes for p in s['points']]
    cx=(min(p[0] for p in pts)+max(p[0] for p in pts))/2;cy=(min(p[1] for p in pts)+max(p[1] for p in pts))/2
    rotated=[dict(s,points=[(round(y-cy,3),round(300-(x-cx),3),0.,v) for x,y,z,v in s['points']]) for s in strokes]
    lower,upper=_yrange(_dense(rotated),(-60,60,235.02,364.98,245.02,364.98))
    if lower>upper:raise ValueError('150 mm cell does not fit the centered workspace; refusing to shrink automatically')
    shift=min(max(0.,lower),upper)
    if abs(shift)>5:raise ValueError('Required character center shift exceeds 5 mm')
    final=[dict(s,points=strict_resample([(x,round(y+shift,3),0.,v) for x,y,z,v in s['points']])) for s in rotated]
    return final,{'reference_cell_mm':settings.cell_mm,'rotation_ccw_deg':-90,'center_y_shift_mm':round(shift,4)}


def fit_fu(char):
    actual=char_to_actual(char,anchor=(-50,250),size=100,feed_depth=0,pressure_scale=0)
    smooth=[dict(s,points=_smooth_points(s['points'],.5)) for s in actual]
    vertices=np.array([p[:2] for s in smooth for p in s['points']]);center=(vertices.min(0)+vertices.max(0))/2
    q=_dense(smooth)-center;extent=vertices.max(0)-vertices.min(0)
    if min(extent)<1e-6:raise ValueError('Cannot maximize a degenerate Fu glyph')
    xmin,xmax,ymin,ymax,rmin,rmax=WORKSPACES['front_fu']
    def ranges(centers,scales):
        x=centers[:,None]+q[:,0]*scales[:,None];y=q[:,1]*scales[:,None]
        low=np.max(np.maximum(ymin,np.sqrt(np.maximum(rmin*rmin-x*x,0)))-y,axis=1)
        high=np.min(np.minimum(ymax,np.sqrt(np.maximum(rmax*rmax-x*x,0)))-y,axis=1)
        valid=(x.min(1)>=xmin)&(x.max(1)<=xmax)&(low<=high)
        return valid,low,high
    def search(centers):
        low=np.zeros(len(centers));high=np.full(len(centers),min((xmax-xmin)/extent[0],(ymax-ymin)/extent[1]))
        for _ in range(34):
            mid=(low+high)/2;valid,*_=ranges(centers,mid)
            low=np.where(valid,mid,low);high=np.where(valid,high,mid)
        j=int(np.argmax(low));return float(centers[j]),float(low[j])
    tx,maxscale=search(np.arange(xmin,xmax+.01,1.))
    tx,maxscale=search(np.arange(max(xmin,tx-1.1),min(xmax,tx+1.1)+.001,.01))
    scale=maxscale*.998;_,low,high=ranges(np.array([tx]),np.array([scale]));ty=float((low[0]+high[0])/2)
    final=[dict(s,points=strict_resample([(round(tx+(x-center[0])*scale,3),round(ty+(y-center[1])*scale,3),0.,v)
        for x,y,z,v in s['points']])) for s in smooth]
    return final,{'method':'maximum uniform scale in checked front workspace; sampled X search + scale bisection',
        'rotation_ccw_deg':0,'reference_cell_mm':round(100*scale,4),'scale_vs_100mm':scale,
        'scale_upper_estimate':maxscale,'scale_reserve_fraction':.002,'center_xy_mm':[tx,ty]}


def generate_task(job,folder,settings):
    from .gcode_loader import Settings,compile_gcode
    profile='front_fu' if job['kind']=='fu' else 'batch_couplet'
    strokes=[];characters=[]
    for char in job['characters']:
        s,fit=fit_fu(char) if job['kind']=='fu' else make_couplet_character(char,settings)
        pts=[p for stroke in s for p in stroke['points']]
        bounds=[[min(p[i] for p in pts),max(p[i] for p in pts)] for i in (0,1)]
        strokes.append(s);characters.append({'character':char['character'],'fit':fit,'local_xy_bounds_mm':bounds,'strokes':len(s)})
    pitch=settings.pitch_mm
    if len(characters)>1:
        needed=max(a['local_xy_bounds_mm'][0][1]-b['local_xy_bounds_mm'][0][0]+settings.gap_mm for a,b in zip(characters,characters[1:]))
        pitch=max(pitch,math.ceil(needed/5)*5)
    travel=(len(characters)-1)*pitch
    if travel>settings.rail_span_mm:raise ValueError(f'Required {travel:g} mm rail travel exceeds configured planning limit {settings.rail_span_mm:g} mm; glyphs not resized')
    lines=['; PAPER-ZERO TASK: Z0=paper, E0=task rail origin; no implicit physical homing',
        '; Start/end: X0 Y300 Z16 E0. Top-down order follows E increasing.',
        'G21','G90','M82',f'G1 Z{settings.lift_mm:.3f} F600','G1 X0.000 Y300.000 F6000','M400']
    e=0.;ends={}
    def rail(target):
        nonlocal e
        while abs(target-e)>1e-7:
            e=round(e+math.copysign(min(settings.rail_step_mm,abs(target-e)),target-e),3)
            lines.extend([f'G1 E{e:.3f} F{settings.rail_feed}','M400'])
    for index,(record,ss) in enumerate(zip(characters,strokes)):
        target=index*pitch;rail(target);record['rail_e_mm']=target
        lines.append(f'; CHARACTER {index+1} {record["character"]}')
        for s in ss:
            pts=s['points'];lines.extend([f'; STROKE {s["order"]}',f'G1 Z{settings.lift_mm:.3f} F1800',
                f'G1 X{pts[0][0]:.3f} Y{pts[0][1]:.3f} F{settings.travel_feed}',
                'G1 Z2.000 F1800','G1 Z0.000 F600'])
            lines.extend(f'G1 X{x:.3f} Y{y:.3f} Z0.000 F{settings.draw_feed}' for x,y,z,v in pts[1:])
        lines.extend([f'G1 Z{settings.lift_mm:.3f} F1800','G1 X0.000 Y300.000 F6000','M400'])
        ends[str(len(lines))]=record['character']
    lines.append('; TASK END: pen lifted; return rail to task origin before stopping')
    if abs(e)<1e-7:lines.extend([f'G1 E0.000 F{settings.rail_feed}','M400'])
    else:rail(0.)
    lines.extend([f'G1 Z{settings.lift_mm:.3f} F600','G1 X0.000 Y300.000 F6000','M400'])
    text='\n'.join(lines)+'\n'
    config=Settings(paper_z=0.,initial=(0.,300.,settings.lift_mm,0.),e_min=0.,e_max=max(1.,travel),workspace=profile)
    _,summary=compile_gcode(text,config)
    folder.mkdir(parents=True,exist_ok=True);path=folder/'task.gcode';path.write_text(text,encoding='utf-8',newline='\n')
    manifest={'schema':1,'task_id':job['id'],'text':''.join(c['character'] for c in job['characters']),
        'kind':job['kind'],'role':job['role'],'coordinate_system':'paper_zero','paper_z':0.,
        'workspace':profile,'initial_work_xyze':[0,300,settings.lift_mm,0],
        'final_work_xyze':[0,300,settings.lift_mm,0],'rail_origin_work_mm':0,
        'rail_required_travel_mm':travel,'rail_hardware_total_assumed':False,
        'requires_calibrated_device_span_mm':travel,'rail_pitch_mm':pitch,
        'rail_direction_for_top_to_bottom':'E increasing; based on previous site confirmation',
        'pen_lift_mm':settings.lift_mm,'return_to_origin':True,'return_method':'bounded G1 E0, not automatic end-stop homing',
        'characters':characters,'character_end_source_lines':ends,
        'sources':[{'file':p,'sha256':sha(p)} for p in job['sources']],
        'gcode_file':'task.gcode','gcode_sha256':sha(path),'validation':summary,'generation_settings':asdict(settings)}
    write_json(folder/'task.plan.json',manifest)
    write_json(folder/'trajectory.json',{'units':'mm','characters':[{'character':r['character'],'strokes':s} for r,s in zip(characters,strokes)]})
    preview_svg(folder/'preview.svg',manifest,strokes)
    return manifest


def preview_svg(path,manifest,strokes):
    from html import escape
    records=manifest['characters'];pts=[(x+r['rail_e_mm'],y) for r,ss in zip(records,strokes) for s in ss for x,y,z,v in s['points']]
    xmin=min(-120,min(p[0] for p in pts)-20);xmax=max(120,max(p[0] for p in pts)+20)
    ymin=min(195,min(p[1] for p in pts)-15);ymax=max(395,max(p[1] for p in pts)+25)
    width=xmax-xmin;height=ymax-ymin+45
    lines=[f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{xmin} {-ymax} {width} {height}" width="1100" height="{max(260,int(1100*height/width))}">',
        f'<rect x="{xmin}" y="{-ymax}" width="{width}" height="{height}" fill="#fffaf0"/>',
        f'<text x="{xmin+8}" y="{-ymax+14}" font-size="9" font-family="Microsoft YaHei,sans-serif">{escape(manifest["text"])} | Z0=纸面 | E+ 为现场从上到下方向 | 完成后返回 E0</text>']
    for r,ss in zip(records,strokes):
        e=r['rail_e_mm']
        lines.append(f'<text x="{e-12}" y="{-ymin+15}" font-size="8">E{e:g}</text>')
        for s in ss:
            points=' '.join(f'{x+e:.3f},{-y:.3f}' for x,y,z,v in s['points'])
            if len(s['points'])==1:
                x,y,*_=s['points'][0];lines.append(f'<circle cx="{x+e:.3f}" cy="{-y:.3f}" r="0.8" fill="#352820"/>')
            else:lines.append(f'<polyline points="{points}" fill="none" stroke="#352820" stroke-width="0.8" stroke-linejoin="round"/>')
    lines.append('</svg>');Path(path).write_text('\n'.join(lines),encoding='utf-8')


def convert(inputs,output,settings=None):
    settings=settings or BatchSettings();output=Path(output).resolve()
    if not all(math.isfinite(v) for v in asdict(settings).values()):raise ValueError('Configuration values must be finite')
    if settings.cell_mm<=0 or settings.pitch_mm<=0 or settings.gap_mm<0 or not 14<=settings.lift_mm<=30:
        raise ValueError('Invalid cell/pitch/gap/lift configuration')
    if not 0<settings.rail_span_mm<=1000 or not .1<=settings.rail_step_mm<=10:
        raise ValueError('Invalid rail planning span or step')
    if not (60<=settings.draw_feed<=3000 and 60<=settings.travel_feed<=6000 and 60<=settings.rail_feed<=1200):
        raise ValueError('Invalid feed configuration')
    jobs,skipped,errors=discover(inputs,output);output.mkdir(parents=True,exist_ok=True);tasks=[]
    names=set()
    for job in jobs:
        name=slug(job['id']);suffix=hashlib.sha256(canonical(job['sources']).encode()).hexdigest()[:8]
        if name in names:name+='_'+suffix
        names.add(name)
        try:
            task=generate_task(job,output/name,settings)
            tasks.append({'task_id':task['task_id'],'text':task['text'],'kind':task['kind'],'role':task['role'],
                'directory':name,'gcode':str(output/name/'task.gcode'),'rail_required_travel_mm':task['rail_required_travel_mm'],
                'return_to_origin':True})
        except ValueError as exc:errors.append({'file':job['sources'],'error':str(exc)})
    converted_sources={str(p) for job in jobs for p in job['sources']}
    index={'inputs':[str(Path(p).resolve()) for p in inputs],'task_count':len(tasks),'tasks':tasks,'skipped':skipped,'errors':errors,
        'normalized_source_files':len(converted_sources),'accounted_input_files':len(converted_sources)+len(skipped)+len([r for r in errors if isinstance(r['file'],str)]),
        'coordinate_system':'paper_zero','note':'Each task is independent; upper and lower lines are never auto-chained; no serial port opened.'}
    write_json(output/'index.json',index)
    md=['# 批量 GCode 任务清单','',f'共 {len(tasks)} 个独立任务；Z0=纸面，E0=任务起点。每个任务结束均抬笔回 X0/Y300，再沿滑轨回 E0。上下联分别加载，禁止自动连写。','',
        '文件为工作坐标；使用 GCode 加载器读取配套 task.plan.json 后换算到设备坐标。规划上限不代表实机可用行程，加载器按实际配置检查。','',
        '|任务|类型|滑轨单向所需行程 mm|GCode|预览|','|---|---|---:|---|---|']
    for t in tasks:
        name=t['directory'];label={'fu':'最大福字','text':'成语','couplet_line':'上联' if t['role']=='upper' else '下联'}[t['kind']]
        md.append(f'|{t["text"]}|{label}|{t["rail_required_travel_mm"]:g}|[{name}]({name}/task.gcode)|[查看]({name}/preview.svg)|')
    md.extend(['',f'规范源 JSON：{len(converted_sources)}；去重/衍生文件跳过：{len(skipped)}；错误：{len(errors)}。详细源文件与跳过原因见 index.json。'])
    (output/'任务清单.md').write_text('\n'.join(md)+'\n',encoding='utf-8')
    return index
