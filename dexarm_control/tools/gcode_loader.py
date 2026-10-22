"""Windows GUI / CLI for checked DexArm GCode streaming."""
from __future__ import annotations
import argparse
from dataclasses import asdict,replace
import hashlib
import json
from pathlib import Path
import queue
import sys
import threading

CONTROL=Path(__file__).resolve().parents[1]
ROOT=CONTROL.parent
sys.path.insert(0,str(CONTROL))
sys.path.append(str(ROOT/'output/astra_gcode_20261021/_deps'))
from dexarm.arm import DexArm
from dexarm.gcode_loader import Settings,compile_gcode,read_position,stream_file,map_paper_coordinates

DEFAULT=ROOT/'output/couplet_rail_top_down_150_20261021/upper.bounded.device.gcode'
PROFILE=ROOT/'output/astra_gcode_20261021/paper_height.json'
RUNS=ROOT/'output/gcode_loader_runs'


def defaults():
    values=asdict(Settings())
    if PROFILE.exists():
        p=json.loads(PROFILE.read_text(encoding='utf-8'))
        values.update(paper_z=p['device_zero_z_mm'],firmware=p['firmware'],hardware=p['hardware'])
        values['initial']=(0.,300.,round(values['paper_z']+16,3),-270.)
    return values


def companion(path,require_current_profile=True):
    path=Path(path)
    if path.name=='task.gcode' and path.with_name('task.plan.json').exists():
        plan=json.loads(path.with_name('task.plan.json').read_text(encoding='utf-8'))
        if plan.get('coordinate_system')!='paper_zero':raise ValueError('未知任务坐标格式')
        if hashlib.sha256(path.read_bytes()).hexdigest()!=plan['gcode_sha256']:raise ValueError('任务文件哈希不符')
        if plan.get('workspace')=='front_fu' and plan.get('kind')!='fu':raise ValueError('放大工作区仅用于单个福字')
        return plan
    manifest=path.parent/'upper.ready.plan.json'
    if path.name!='upper.bounded.device.gcode' or not manifest.exists():return None
    plan=json.loads(manifest.read_text(encoding='utf-8'))
    if hashlib.sha256(path.read_bytes()).hexdigest()!=plan['combined_sha256']:
        raise ValueError('GCode 与配套计划的哈希不符，请重新生成轨迹')
    if require_current_profile and PROFILE.exists() and hashlib.sha256(PROFILE.read_bytes()).hexdigest()!=plan['profile_sha256']:
        raise ValueError('纸面标定已改变，请重新生成 GCode')
    if 'initial_expected_xyze_mm' not in plan:raise ValueError('旧版计划缺少明确起点，请使用修正后的上联')
    return plan


def is_work(plan):return bool(plan and plan.get('coordinate_system')=='paper_zero')


def file_settings(path,port='COM3',baudrate=115200,require_current_profile=True):
    values=defaults();plan=companion(path,require_current_profile)
    if is_work(plan):
        work=plan['initial_work_xyze'];origin=-270.
        values.update(initial=(work[0],work[1],round(work[2]+values['paper_z'],3),work[3]+origin),workspace=plan['workspace'])
    elif plan:
        values.update(initial=tuple(plan['initial_expected_xyze_mm']),paper_z=plan['paper_device_z_mm'],
            e_min=plan['rail_reserved_e_bounds_mm'][0],e_max=plan['rail_reserved_e_bounds_mm'][1],
            e_steps=plan['rail_reference']['steps_per_mm'])
    values.update(port=port,baudrate=baudrate)
    return Settings(**values),plan


def input_text(path,settings,plan,e_origin=-270.):
    text=Path(path).read_text(encoding='utf-8-sig')
    return map_paper_coordinates(text,settings.paper_z,e_origin) if is_work(plan) else text


def source_digest(plan,path):
    if is_work(plan):return plan['gcode_sha256']
    return plan['combined_sha256'] if plan else hashlib.sha256(Path(path).read_bytes()).hexdigest()


class LoaderWindow:
    def __init__(self,root,initial_path):
        import tkinter as tk
        from tkinter import ttk
        self.root=root;self.tk=tk;self.ttk=ttk;self.events=queue.Queue();self.stop=threading.Event()
        self.busy=False;self.closing=False;self.manifest=None;self.last_report=None
        root.title('DexArm GCode 加载器');root.geometry('940x760');root.minsize(850,700)
        outer=ttk.Frame(root,padding=14);outer.pack(fill='both',expand=True)
        self.path=tk.StringVar(value=str(initial_path));self.confirmed=tk.BooleanVar(value=False)
        row=ttk.Frame(outer);row.pack(fill='x')
        ttk.Label(row,text='GCode 文件').pack(side='left')
        self.path_entry=ttk.Entry(row,textvariable=self.path);self.path_entry.pack(side='left',fill='x',expand=True,padx=8)
        self.browse_button=ttk.Button(row,text='选择文件',command=self.choose);self.browse_button.pack(side='left')
        fields=ttk.LabelFrame(outer,text='设备与轨迹起点',padding=10);fields.pack(fill='x',pady=12)
        values=defaults();self.vars={};self.entries=[]
        specs=[('port','串口','COM3'),('baudrate','波特率','115200'),('paper_z','纸面设备 Z',values['paper_z']),
            ('e_min','E 下界',values['e_min']),('e_max','E 上界',values['e_max']),('e_steps','E 步距',values['e_steps']),
            ('x','预期起点 X',values['initial'][0]),('y','预期起点 Y',values['initial'][1]),
            ('z','预期起点 Z',values['initial'][2]),('e','预期起点 E',values['initial'][3]),
            ('e_origin','任务 E0 对应设备 E',-270.)]
        for i,(key,label,value) in enumerate(specs):
            r,c=divmod(i,5);self.vars[key]=tk.StringVar(value=str(value))
            ttk.Label(fields,text=label).grid(row=r*2,column=c,sticky='w',padx=4)
            entry=ttk.Entry(fields,textvariable=self.vars[key],width=16)
            entry.grid(row=r*2+1,column=c,sticky='ew',padx=4,pady=(2,8));self.entries.append(entry)
            fields.columnconfigure(c,weight=1)
        ttk.Label(outer,text='抬笔至少 +14 mm；滑轨每段最多 10 mm；工作区由配套任务指定并检查。').pack(anchor='w')
        ttk.Label(outer,text='纸面 Z0 任务会按纸面设备 Z 和任务 E0 偏置换算；不重置坐标，不自动回零。').pack(anchor='w',pady=(3,8))
        self.confirm_box=ttk.Checkbutton(outer,text='空白纸已固定，纸面高度与滑轨参考坐标仍有效',variable=self.confirmed)
        self.confirm_box.pack(anchor='w',pady=(0,10))
        buttons=ttk.Frame(outer);buttons.pack(fill='x')
        self.check_button=ttk.Button(buttons,text='检查文件（不连接）',command=self.check);self.check_button.pack(side='left')
        self.read_button=ttk.Button(buttons,text='读取设备状态',command=self.read);self.read_button.pack(side='left',padx=8)
        self.send_button=ttk.Button(buttons,text='开始发送',command=self.send);self.send_button.pack(side='left')
        self.stop_button=tk.Button(buttons,text='停止',command=self.request_stop,bg='#b82929',fg='white',width=12,state='disabled')
        self.stop_button.pack(side='right')
        self.status=tk.StringVar(value='未连接；没有发送任何运动指令')
        ttk.Label(outer,textvariable=self.status).pack(anchor='w',pady=(12,4))
        self.bar=ttk.Progressbar(outer,maximum=100);self.bar.pack(fill='x')
        self.output=tk.Text(outer,height=14,wrap='word',state='disabled');self.output.pack(fill='both',expand=True,pady=(10,0))
        self.editables=[self.path_entry,self.browse_button,self.confirm_box,*self.entries,
                        self.check_button,self.read_button,self.send_button]
        root.protocol('WM_DELETE_WINDOW',self.close);root.after(100,self.poll)
        if Path(initial_path).exists():self.load_plan()

    def log(self,text):
        self.output.configure(state='normal');self.output.insert('end',text+'\n');self.output.see('end');self.output.configure(state='disabled')

    def choose(self):
        from tkinter import filedialog
        path=filedialog.askopenfilename(title='选择设备坐标 GCode',filetypes=[('GCode','*.gcode *.nc *.txt'),('全部文件','*.*')])
        if path:self.path.set(path);self.confirmed.set(False);self.load_plan()

    def load_plan(self):
        try:
            settings,self.manifest=file_settings(self.path.get(),require_current_profile=False)
            for key in ('paper_z','e_min','e_max','e_steps'):self.vars[key].set(str(getattr(settings,key)))
            for key,value in zip('xyze',settings.initial):self.vars[key].set(str(value))
            self.vars['e_origin'].set('-270.0')
            self.log('已加载配套计划：起点、纸面及滑轨范围须保持一致。' if self.manifest else '无配套计划：请填写该文件所需的起点和已标定滑轨范围。')
            if is_work(self.manifest):
                self.log(f"纸面坐标任务：{self.manifest['text']}；需要滑轨行程 {self.manifest['rail_required_travel_mm']:g} mm；完成后返回任务 E0。")
                self.log('任务 E0 默认对应旧标定的设备 E=-270；设备移动、回零或重启后需重新标定。')
            if self.manifest:
                try:companion(self.path.get())
                except ValueError as exc:self.log('发送前需处理：'+str(exc))
        except Exception as exc:
            self.manifest=None;self.log(str(exc))

    def settings(self,require_current_profile=True):
        path=Path(self.path.get());base,plan=file_settings(path,self.vars['port'].get(),int(self.vars['baudrate'].get()),require_current_profile)
        values=asdict(base);values.update(port=self.vars['port'].get(),baudrate=int(self.vars['baudrate'].get()),
            initial=tuple(float(self.vars[a].get()) for a in 'xyze'),
            **{k:float(self.vars[k].get()) for k in ('paper_z','e_min','e_max','e_steps')})
        result=Settings(**values)
        if is_work(plan):
            origin=float(self.vars['e_origin'].get());work=plan['initial_work_xyze']
            if any(abs(result.initial[i]-(work[i]+(origin if i==3 else 0)))>1e-6 for i in (0,1,3)):
                raise ValueError('起点 XY/E 应与任务起点一致；修改任务 E0 偏置后也需更新预期起点 E')
        elif plan:
            planned,_=file_settings(path,result.port,result.baudrate,require_current_profile)
            if result!=planned:raise ValueError('参数与配套计划不符；改变起点或纸面后需重新生成 GCode')
        return path,result

    def check(self):
        try:
            path,settings=self.settings(False);plan=companion(path,False)
            _,summary=compile_gcode(input_text(path,settings,plan,float(self.vars['e_origin'].get())),settings)
            self.log('检查通过（未连接串口）：\n'+json.dumps(summary,ensure_ascii=False,indent=2))
            try:companion(path)
            except ValueError as exc:self.log('尚不能实机发送：'+str(exc))
        except Exception as exc:self.log('检查未通过：'+str(exc))

    def set_busy(self,value):
        self.busy=value
        for widget in self.editables:widget.configure(state='disabled' if value else 'normal')
        self.stop_button.configure(state='normal' if value else 'disabled')

    def worker(self,fn):
        self.stop.clear();self.set_busy(True)
        def task():
            try:result=fn();self.events.put(('done',result))
            except BaseException as exc:self.events.put(('failure',str(exc)))
        threading.Thread(target=task,daemon=False).start()

    def read(self):
        try:
            port=self.vars['port'].get();baud=int(self.vars['baudrate'].get())
            def query():
                with DexArm(port,baudrate=baud,default_timeout=6) as arm:
                    return {'仅查询，无运动':True,'位置 XYZE':read_position(arm),
                        '固件':arm.get_firmware_version(),'硬件':arm.get_hardware_version(),
                        '模块':arm.get_module(),'滑轨回零状态':arm.send('M2006').text}
            self.status.set('正在读取设备状态');self.worker(query)
        except Exception as exc:self.log(str(exc))

    def send(self):
        try:
            if not self.confirmed.get():raise ValueError('请先核对并勾选纸张、纸面高度与滑轨参考状态')
            path,settings=self.settings()
            plan=companion(path)
            origin=float(self.vars['e_origin'].get())
            compile_gcode(input_text(path,settings,plan,origin),settings)
            expected_sha=source_digest(plan,path)
            self.bar['value']=0;self.status.set('正在预检设备，随后发送')
            self.worker(lambda:stream_file(path,settings,self.stop,
                lambda event:self.events.put(('progress',event)),RUNS,expected_sha256=expected_sha,
                work_origin=(settings.paper_z,origin) if is_work(plan) else None))
        except Exception as exc:self.log('未开始发送：'+str(exc))

    def request_stop(self):
        self.stop.set();self.status.set('已请求停止；等待当前事务结束并尝试 M410')

    def close(self):
        if self.busy:self.closing=True;self.request_stop()
        else:self.root.destroy()

    def poll(self):
        try:
            while True:
                kind,data=self.events.get_nowait()
                if kind=='progress':
                    if 'error' in data:self.log(data['error']+'\n执行记录：'+data.get('report',''))
                    else:
                        self.bar['value']=100*data['index']/data['total']
                        self.status.set(f"已确认 {data['index']}/{data['total']}，源文件第 {data['source_line']} 行")
                else:
                    self.set_busy(False);self.confirmed.set(False)
                    self.status.set('完成，串口已关闭' if kind=='done' else '已停止或失败，串口已关闭；不自动重试')
                    self.log(json.dumps(data,ensure_ascii=False,indent=2) if isinstance(data,dict) else data)
                    if self.closing:self.root.destroy();return
        except queue.Empty:pass
        self.root.after(100,self.poll)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('file',nargs='?',type=Path,default=DEFAULT)
    group=parser.add_mutually_exclusive_group();group.add_argument('--check',action='store_true');group.add_argument('--send',action='store_true')
    parser.add_argument('--confirmed-setup',action='store_true',help='纸张、纸面与临时滑轨参考均已核实')
    parser.add_argument('--port',default='COM3');parser.add_argument('--baud',type=int,default=115200)
    parser.add_argument('--initial',type=float,nargs=4,metavar=('X','Y','Z','E'),help='无配套计划时的预期设备起点')
    parser.add_argument('--paper-z',type=float,help='无配套计划时的纸面设备 Z')
    parser.add_argument('--e-range',type=float,nargs=2,metavar=('MIN','MAX'),help='无配套计划时已标定的 E 边界')
    parser.add_argument('--e-origin',type=float,default=-270.,help='纸面坐标任务 E0 对应的设备 E（需现场标定）')
    parser.add_argument('--smoke-gui',action='store_true',help=argparse.SUPPRESS)
    args=parser.parse_args()
    if args.check or args.send:
        settings,plan=file_settings(args.file,args.port,args.baud,require_current_profile=not args.check)
        overrides={}
        if args.initial is not None:overrides['initial']=tuple(args.initial)
        if args.paper_z is not None:overrides['paper_z']=args.paper_z
        if args.e_range is not None:overrides.update(e_min=args.e_range[0],e_max=args.e_range[1])
        if is_work(plan) and args.initial is None:
            work=plan['initial_work_xyze'];paper=overrides.get('paper_z',settings.paper_z)
            overrides['initial']=(work[0],work[1],round(work[2]+paper,3),work[3]+args.e_origin)
        adjusted=replace(settings,**overrides)
        if plan and not is_work(plan) and adjusted!=settings:parser.error('参数不能覆盖配套计划；请重新生成轨迹')
        settings=adjusted
        if is_work(plan) and (abs(settings.initial[3]-args.e_origin)>.001 or settings.initial[:2]!=(0,300)):
            parser.error('纸面坐标任务需从 X0/Y300 和任务 E0 起点开始')
        if args.check:
            _,summary=compile_gcode(input_text(args.file,settings,plan,args.e_origin),settings)
            try:companion(args.file)
            except ValueError as exc:summary['send_blocked_reason']=str(exc)
            print(json.dumps(summary,ensure_ascii=False,indent=2));return
        if not args.confirmed_setup:parser.error('--send 需 --confirmed-setup；不会自动定位或回零')
        stop=threading.Event()
        try:
            expected_sha=source_digest(plan,args.file)
            report=stream_file(args.file,settings,stop,run_root=RUNS,expected_sha256=expected_sha,
                work_origin=(settings.paper_z,args.e_origin) if is_work(plan) else None)
            print(json.dumps(report,ensure_ascii=False,indent=2))
        except KeyboardInterrupt:stop.set();raise
    else:
        import tkinter as tk
        root=tk.Tk();app=LoaderWindow(root,args.file)
        if args.smoke_gui:
            app.check();app.send()
            assert not app.busy and '未开始发送' in app.output.get('1.0','end')
            root.after(350,root.destroy)
        root.mainloop()
        if args.smoke_gui:print('GUI_SMOKE_OK: opened, checked, unconfirmed send refused; no serial connection')


if __name__=='__main__':main()
