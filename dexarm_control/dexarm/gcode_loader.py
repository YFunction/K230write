"""Checked streaming of absolute device-coordinate GCode. No implicit homing."""
from __future__ import annotations
from dataclasses import asdict, dataclass
from pathlib import Path
import datetime
import hashlib
import json
import math
import re
import threading
import time
import uuid

WORKSPACE_WINDOWS={
    'centered':(-60.,60.,240.,360.,245.,365.),
    'batch_couplet':(-60.,60.,235.,365.,245.,365.),
    'front_fu':(-110.,110.,210.,379.,231.,379.),
}
MAX_UNVERIFIED_MOVES=8  # Below the firmware's 16-slot motion planner buffer.


@dataclass(frozen=True)
class Settings:
    port: str = 'COM3'
    baudrate: int = 115200
    paper_z: float = -73.74
    initial: tuple = (0., 300., -57.74, -270.)
    e_min: float = -270.
    e_max: float = 210.
    e_steps: float = 170.4
    firmware: str = 'Firmware V2.4.4'
    hardware: str = 'Hardware V3.2'
    workspace: str = 'centered'


@dataclass(frozen=True)
class Command:
    source_line: int
    code: str
    target: tuple | None = None
    rail_move: bool = False


class GCodeError(ValueError):pass
class UserStopped(RuntimeError):pass


def _radius(a,b):
    dx,dy=b[0]-a[0],b[1]-a[1];length=dx*dx+dy*dy
    t=max(0.,min(1.,-(a[0]*dx+a[1]*dy)/length)) if length else 0.
    return math.hypot(a[0]+t*dx,a[1]+t*dy),max(math.hypot(*a[:2]),math.hypot(*b[:2]))


def _words(raw,line_number):
    raw=raw.split(';',1)[0]
    raw=re.sub(r'\([^()]*\)','',raw).strip().upper()
    if not raw:return None,{}
    match=re.match(r'^(G\d+|M\d+)\s*',raw)
    if not match:raise GCodeError(f'第 {line_number} 行：指令格式无效')
    op=match[1];tail=raw[match.end():];values={};offset=0
    for word in re.finditer(r'([XYZEF])\s*([-+]?(?:\d+(?:\.\d*)?|\.\d+))',tail):
        if tail[offset:word.start()].strip():raise GCodeError(f'第 {line_number} 行：无法解析参数')
        axis=word[1]
        if axis in values:raise GCodeError(f'第 {line_number} 行：重复参数 {axis}')
        values[axis]=float(word[2]);offset=word.end()
    if tail[offset:].strip() or not all(math.isfinite(v) for v in values.values()):
        raise GCodeError(f'第 {line_number} 行：非法参数')
    return op,values


def compile_gcode(text,settings):
    """Validate every segment before opening a serial port; split E-only moves to <=10 mm."""
    nums=(*settings.initial,settings.paper_z,settings.e_min,settings.e_max,settings.e_steps)
    if not all(math.isfinite(x) for x in nums) or not 0<settings.e_max-settings.e_min<=1000 or settings.e_steps<=0:
        raise GCodeError('起点、纸面或滑轨参数无效')
    if settings.workspace not in WORKSPACE_WINDOWS:raise GCodeError('未知工作区配置')
    xmin,xmax,ymin,ymax,rmin,rmax=WORKSPACE_WINDOWS[settings.workspace]
    if not rmin<=math.hypot(*settings.initial[:2])<=rmax or not (xmin<=settings.initial[0]<=xmax and ymin<=settings.initial[1]<=ymax):
        raise GCodeError('预期起点不在所选正前方工作区内')
    if not settings.paper_z+14<=settings.initial[2]<=settings.paper_z+30:
        raise GCodeError('预期起点必须已抬笔至少 +14 mm，至多 +30 mm')
    if not settings.e_min<=settings.initial[3]<=settings.e_max:raise GCodeError('预期 E 起点超出滑轨边界')
    xyz_e=tuple(settings.initial);result=[];feed=None;moved=False
    # Establish explicit modes; relative, inch and reset instructions are rejected below.
    result.extend(Command(0,c) for c in ('G21','G90','M82'))
    points=[xyz_e];rail_count=0;draw_count=0;path_mm=0.
    if len(text.encode('utf-8'))>20_000_000:raise GCodeError('文件过大')
    for n,raw in enumerate(text.splitlines(),1):
        if n>200000:raise GCodeError('行数过多')
        op,words=_words(raw,n)
        if op is None:continue
        if op in ('G21','G90','M82','M400'):
            if words:raise GCodeError(f'第 {n} 行：{op} 不支持参数')
            result.append(Command(n,op));continue
        if op not in ('G0','G1'):raise GCodeError(f'第 {n} 行：不支持 {op}；禁止回零、重置坐标及连续传送带指令')
        if not words:raise GCodeError(f'第 {n} 行：空运动指令')
        feed=words.get('F',feed)
        if feed is None or not 60<=feed<=6000:raise GCodeError(f'第 {n} 行：F 需为 60–6000 mm/min')
        if not any(a in words for a in 'XYZE'):
            continue  # Modal feed only; each transmitted move gets an explicit F.
        target=tuple(words.get(a,xyz_e[i]) for i,a in enumerate('XYZE'))
        x,y,z,e=target
        if not (xmin<=x<=xmax and ymin<=y<=ymax):raise GCodeError(f'第 {n} 行：超出正前方 X/Y 窗口')
        low,high=_radius(xyz_e,target)
        if low<rmin or high>rmax:raise GCodeError(f'第 {n} 行：线段越出工作半环')
        if not settings.paper_z-1e-7<=z<=settings.paper_z+30:raise GCodeError(f'第 {n} 行：Z 超出纸面至 +30 mm 范围')
        if not settings.e_min<=e<=settings.e_max:raise GCodeError(f'第 {n} 行：E 超出滑轨边界')
        if 'E' in words:
            if any(a in words for a in 'XYZ'):raise GCodeError(f'第 {n} 行：禁止 E 与 XYZ 混合运动')
            if z<settings.paper_z+14 or abs(x)>.25 or abs(y-300)>.25:
                raise GCodeError(f'第 {n} 行：移轨前须回 X0/Y300 并抬笔至少 +14 mm')
            if feed>1200:raise GCodeError(f'第 {n} 行：滑轨速度不得超过 F1200')
            rail_delta=abs(e-xyz_e[3])
            if rail_delta<=1e-7:continue
            count=max(1,math.ceil(rail_delta/9.999))
            start=xyz_e[3]
            for i in range(1,count+1):
                end=round(start+(e-start)*i/count,3)
                if abs(end-xyz_e[3])>10.000001:raise GCodeError('滑轨分段精度异常')
                t=(*xyz_e[:3],end)
                result.append(Command(n,f'G1 E{end:.3f} F{feed:g}',t,True))
                path_mm+=abs(end-xyz_e[3]);xyz_e=t;points.append(t);rail_count+=1
            continue
        xy_move=math.dist(xyz_e[:2],target[:2])>1e-7
        if xy_move:
            if abs(z-xyz_e[2])>1e-7:raise GCodeError(f'第 {n} 行：禁止斜向升降笔')
            at_paper=abs(z-settings.paper_z)<1e-7 and abs(xyz_e[2]-settings.paper_z)<1e-7
            if at_paper:
                if op=='G0' or feed>3000 or math.dist(xyz_e[:2],target[:2])>.500001:
                    raise GCodeError(f'第 {n} 行：落笔线段需 ≤0.5 mm，F≤3000，使用 G1')
                draw_count+=1
            elif min(z,xyz_e[2])<settings.paper_z+14:
                raise GCodeError(f'第 {n} 行：空移必须抬笔至少 +14 mm')
        elif abs(z-xyz_e[2])>1e-7:
            if feed>1800 or (z<=settings.paper_z+1e-7 and feed>600):
                raise GCodeError(f'第 {n} 行：Z 速度过高（接触纸面 F≤600）')
        normalized='G1 '+' '.join(f'{a}{words[a]:.3f}' for a in 'XYZ' if a in words)+f' F{feed:g}'
        result.append(Command(n,normalized,target));path_mm+=math.dist(xyz_e[:3],target[:3])
        xyz_e=target;points.append(target);moved=True
    if not moved and not rail_count:raise GCodeError('文件没有运动指令')
    if xyz_e[2]<settings.paper_z+14:raise GCodeError('文件结束时必须抬笔至少 +14 mm')
    result.append(Command(0,'M400'))
    return result,{'commands':len(result),'draw_segments':draw_count,'rail_segments':rail_count,
        'path_length_mm':round(path_mm,3),'final_xyze':xyz_e,
        'bounds':{a:[min(p[i] for p in points),max(p[i] for p in points)] for i,a in enumerate('XYZE')}}


def read_position(arm):
    # The controller occasionally acknowledges M114 with a bare "ok" while
    # a queued move is finishing. Its first X/Y/Z/E row is the planner state,
    # which can differ from the later "Real position" row during motion.
    # Re-query the read-only state; never retry a motion command. The caller
    # checks the returned physical position against the intended target.
    last_reply=''
    for attempt in range(5):
        last_reply=arm.send('M114').text
        matches=re.findall(r'(?:^|\n)(Real position )?X:([-+\d.]+) Y:([-+\d.]+) Z:([-+\d.]+) E:([-+\d.]+)',last_reply)
        real=[tuple(map(float,parts)) for label,*parts in matches if label]
        if real:
            if (not all(math.isfinite(v) for pos in real for v in pos)
                    or any(math.dist(real[0],pos)>.5 for pos in real[1:])):
                raise GCodeError('M114 实际位置报告无效或相互不符')
            return real[-1]
        if attempt<4:time.sleep(.15)
    raise GCodeError('M114 连续五次未返回完整 XYZE 实际位置；末次响应: '+last_reply[:80])


def map_paper_coordinates(text,paper_z,e_origin):
    """Map logical Z0/E0 once without G92 or modifying the saved source file."""
    if not all(math.isfinite(x) for x in (paper_z,e_origin)):raise GCodeError('Invalid paper/rail origin')
    lines=[]
    for n,line in enumerate(text.splitlines(),1):
        op,words=_words(line,n)
        if op in ('G0','G1'):
            if 'Z' in words:words['Z']+=paper_z
            if 'E' in words:words['E']+=e_origin
            code=op+' '+' '.join(f'{a}{words[a]:.3f}' for a in 'XYZEF' if a in words)
            comment=line.split(';',1)[1] if ';' in line else ''
            lines.append(code+(' ;'+comment if comment else ''))
        else:lines.append(line)
    return '\n'.join(lines)+'\n'


def stream_file(path,settings,stop_event=None,progress=None,run_root=None,arm_factory=None,expected_sha256=None,work_origin=None,connected_arm=None):
    """Preflight complete file and live device, then stream with ACK; never retry motion."""
    from .arm import DexArm
    path=Path(path);payload=path.read_bytes();text=payload.decode('utf-8-sig')
    if expected_sha256 and hashlib.sha256(payload).hexdigest()!=expected_sha256:
        raise GCodeError('文件在检查后已改变；未连接设备，请重新检查')
    if work_origin is not None:text=map_paper_coordinates(text,*work_origin)
    commands,summary=compile_gcode(text,settings)
    stop_event=stop_event or threading.Event();progress=progress or (lambda value:None)
    run_root=Path(run_root or path.parent/'gcode_loader_runs')
    run_dir=run_root/(datetime.datetime.now().strftime('%Y%m%d_%H%M%S')+'_'+uuid.uuid4().hex[:8])
    run_dir.mkdir(parents=True)
    report={'status':'PREFLIGHT','file':str(path.resolve()),'sha256':hashlib.sha256(payload).hexdigest(),
        'settings':asdict(settings),'summary':summary,'acknowledged_commands':0,
        'verified_commands':0,'last_verified_xyze':None,
        'last_attempted_command':None,'started':datetime.datetime.now().astimezone().isoformat()}
    report['work_origin_z_e']=work_origin
    report['module_identity']='not checked; arm motion does not require a PEN module'
    started=time.monotonic();motion=False;expected=tuple(settings.initial)
    def save():
        report['elapsed_seconds']=round(time.monotonic()-started,3)
        (run_dir/'execution.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    def stopped():
        if stop_event.is_set():raise UserStopped('用户请求停止')
    def verify(arm):
        # M400's ACK does not guarantee that this firmware has physically
        # reached the target. Wait for measured XYZE before sending more.
        deadline=time.monotonic()+60
        while True:
            stopped()
            try:
                pos=read_position(arm)
            except GCodeError as exc:
                if not str(exc).startswith('M114 连续五次未返回完整 XYZE'):
                    raise
                if time.monotonic()>=deadline:
                    raise
                time.sleep(.2)
                continue
            if math.dist(pos[:3],expected[:3])<=.4 and abs(pos[3]-expected[3])<=.05:
                return pos
            if time.monotonic()>=deadline:
                raise GCodeError(f'位置未到达：预期 {expected}，实际 {pos}')
            time.sleep(.2)
    save()
    with (run_dir/'serial.log').open('w',encoding='utf-8',buffering=1) as log:
        logger=lambda s:log.write(f'{time.monotonic()-started:.3f} {s}\n')
        arm=connected_arm if connected_arm is not None else (arm_factory or DexArm)(
            settings.port,baudrate=settings.baudrate,default_timeout=10,logger=logger)
        transport=getattr(arm,'transport',None)
        attached_logger=getattr(transport,'logger',None)
        capture_attached=connected_arm is not None and hasattr(transport,'logger')
        if capture_attached:
            def log_both(line):
                logger(line)
                if attached_logger is not None:attached_logger(line)
            transport.logger=log_both
        try:
            stopped()
            if connected_arm is None:arm.connect()
            if arm.get_firmware_version()!=settings.firmware or arm.get_hardware_version()!=settings.hardware:
                raise GCodeError('设备身份与标定配置不符')
            calibration=arm.send('M503').text
            if not re.search(r'FRONT_MODULE_OFFSET\s*101\.50',calibration):raise GCodeError('笔模块偏移不是 101.50')
            if summary['rail_segments']:
                steps=re.search(r'M92[^\n]*\bE([\d.]+)',calibration)
                if not steps or abs(float(steps[1])-settings.e_steps)>.001:
                    # The controller restores its default E scale after reboot.
                    # The rail scale was physically verified with a 10 mm probe;
                    # reapply that volatile setting for this run and verify it.
                    arm.send(f'M92 E{settings.e_steps:g}')
                    calibration=arm.send('M503').text
                    steps=re.search(r'M92[^\n]*\bE([\d.]+)',calibration)
                if not steps or abs(float(steps[1])-settings.e_steps)>.001:
                    raise GCodeError('无法应用已验证的传送带 E 步距')
                if 'conveyor belt stop' not in arm.send('M2014').text.lower():raise GCodeError('连续传送带计时器尚未停止')
            report['initial_actual_xyze']=verify(arm)
            report['last_verified_xyze']=report['initial_actual_xyze']
            report['status']='RUNNING';save()
            moves_since_verify=0
            last_saved_verified=0
            for index,cmd in enumerate(commands,1):
                stopped();report['last_attempted_command']={'source_line':cmd.source_line,'code':cmd.code}
                if cmd.rail_move:save()  # Persist intent even if a rail move is interrupted.
                was_drawing=expected[2]<=settings.paper_z+.1
                motion |= cmd.target is not None
                arm.send(cmd.code,timeout_s=30);report['acknowledged_commands']=index
                if cmd.target is not None:expected=cmd.target
                if cmd.target is not None and not cmd.rail_move:
                    moves_since_verify+=1
                pen_lifted=(was_drawing and cmd.target is not None
                            and expected[2]>=settings.paper_z+1.)
                checkpoint=(cmd.rail_move or cmd.code=='M400' or pen_lifted
                            or moves_since_verify>=MAX_UNVERIFIED_MOVES)
                if checkpoint:
                    stopped()
                    if cmd.code!='M400':arm.send('M400',timeout_s=60)
                    actual=verify(arm)
                    report['verified_commands']=index
                    report['last_verified_xyze']=actual
                    moves_since_verify=0
                    if (cmd.rail_move or cmd.code=='M400'
                            or index-last_saved_verified>=64):
                        save();last_saved_verified=index
                if index%20==0 or index==len(commands) or cmd.code=='M400':
                    progress({'index':index,'total':len(commands),'source_line':cmd.source_line,'code':cmd.code})
            report['final_actual_xyze']=verify(arm)
            report['verified_commands']=len(commands)
            report['last_verified_xyze']=report['final_actual_xyze']
            report['status']='COMPLETED'
        except BaseException as exc:
            report['status']='USER_STOPPED' if isinstance(exc,UserStopped) else ('FAILED_AFTER_MOTION_ATTEMPT' if motion else 'PREFLIGHT_FAILED')
            report['error']=repr(exc)
            if motion:
                try:arm.transport.send_raw(b'M410\r\n');report['stop_sent_unconfirmed']=True
                except Exception as err:report['stop_error']=repr(err)
            save();progress({'error':str(exc),'report':str(run_dir/'execution.json')})
            raise
        finally:
            if capture_attached:transport.logger=attached_logger
            if connected_arm is None:arm.close()
            report['finished']=datetime.datetime.now().astimezone().isoformat();save()
    report['report_path']=str(run_dir/'execution.json')
    return report
