"""Desktop training controls opened by the Anomaly panel or the launch script."""
import ctypes
import json
import os
from pathlib import Path
from queue import Empty, Queue
import sys
from threading import Event, Thread
import time
import tkinter as tk
from tkinter import messagebox, ttk
from uuid import uuid4

from trainer_core import BLINDS, LABEL, MODES, TAG_NAMES, Live, fit, queue_request
from auto_play import Controller
from bridge_placement import run as run_bridge
from hand_inspect_tab import HandInspectTab
from scene_tab import SceneTab
from n10_tab import N10Tab
from result_screen import focus_game_client
from native_samples import convert, journal
from runtime_paths import SESSIONS

TITLE = "黑羽 N10 · BalatroLike"
HOME = SESSIONS
RECEIPTS = {"catalog_saved":"已取得活动控件目录", "ui_click_completed":"宿主已完成按钮调用，请核对游戏结果",
            "no_matching_control":"当前活动页没有匹配的可点击按钮", "ambiguous_control":"有多个匹配按钮",
            "service_unavailable":"当前宿主没有提供活动按钮服务","incomplete_catalog":"控件目录不完整",
            "expired":"请求已过期","click_outcome_unknown":"按钮执行结果未知，请查看游戏画面"}

class App:
    def __init__(self, root, folder, host="manual", execution_only=False):
        self.root, self.folder = root, Path(folder)
        self.live = Live(self.folder,host)
        self.events, self.cancel, self.job = Queue(), Event(), None
        self.auto_stop=Event();self.auto_job=None;self.import_job=None
        self.watch = None
        self.mode=tk.StringVar(value="联合")
        self.blind=tk.StringVar(value=BLINDS[0])
        self.kind=tk.StringVar(value="跳关")
        self.tag=tk.StringVar()
        self.card=tk.StringVar()
        self.detail=tk.StringVar()
        self.actual=tk.StringVar()
        self.outcome=tk.StringVar(value="通过底关")
        self.wallet=tk.StringVar()
        self.status=tk.StringVar(value="选择训练主题，或切换到「模拟训练」开始同种子比较。")
        self.header=tk.StringVar()
        self.advice=tk.StringVar()
        root.title(TITLE + (" · 独立模式" if host=="manual" else " · "+host))
        root.minsize(620,555)
        root.columnconfigure(0,weight=1);root.rowconfigure(0,weight=1)
        tabs=ttk.Notebook(root);tabs.grid(sticky="nsew",padx=12,pady=10)
        live=ttk.Frame(tabs,padding=12);sim=ttk.Frame(tabs,padding=12);auto=ttk.Frame(tabs,padding=12)
        self.hand_inspect=HandInspectTab(tabs,self.live.channel,
                lambda:bool(self.watch or self.auto_job and self.auto_job.is_alive() or self.n10.active()))
        self.scene=SceneTab(tabs,self.live.channel)
        self.n10=N10Tab(tabs,self.live.channel,self.folder,lambda:bool(
            self.watch or self.auto_job and self.auto_job.is_alive() or self.hand_inspect.busy
            or self.scene.pending or self.scene.reading), execution_only=execution_only)
        self.scene.other_busy=self.n10.active
        self.scene.on_observation=self.n10.pet.observe_reward
        tabs.add(self.n10,text="黑羽 N10")
        tabs.add(self.hand_inspect,text="实机核对")
        tabs.add(self.scene,text="局面/关卡")
        if not execution_only:
            tabs.add(auto,text="自动训练")
            tabs.add(live,text="手工对照")
            tabs.add(sim,text="模拟训练")
        for frame in (live,sim):
            frame.columnconfigure(1,weight=1)
        def row(frame,i,label,var,values=None,editable=False):
            ttk.Label(frame,text=label).grid(row=i,column=0,sticky="w",pady=4,padx=(0,12))
            if values is None:
                w=ttk.Entry(frame,textvariable=var)
            else:
                w=ttk.Combobox(frame,textvariable=var,values=tuple(values),state="normal" if editable else "readonly")
            w.grid(row=i,column=1,sticky="ew",pady=4)
            return w
        def buttons(frame,i,*pairs):
            bar=ttk.Frame(frame);bar.grid(row=i,columnspan=2,sticky="w",pady=4)
            for caption,fn in pairs:
                ttk.Button(bar,text=caption,command=lambda f=fn:self.guarded(f)).pack(side="left",padx=(0,6))
        def line(frame,i,var):
            ttk.Label(frame,textvariable=var,wraplength=600).grid(row=i,columnspan=2,sticky="w",pady=5)
        self.auto_state=tk.StringVar(value="进入活动页面后开始。训练器接收 Anomaly 数据，记录动作和后续局面。")
        self.import_state=tk.StringVar(value="训练样本按原生请求、游戏回执和记账分数导出。")
        line(auto,0,self.auto_state)
        buttons(auto,1,("桥接试放一张",lambda:self.autoplay(bridge=True,one_building=True)),
                ("桥接连续放建筑",lambda:self.autoplay(bridge=True)),("停止托管",self.auto_stop.set))
        buttons(auto,2,("宿主自动对局",self.autoplay),("转换已有 Anomaly 记录",self.import_samples))
        line(auto,3,self.import_state)
        self.no_pointer=tk.BooleanVar(value=False)
        ttk.Checkbutton(auto,text="无鼠标模式（仅使用已绑定控件，下次启动托管生效）",
                        variable=self.no_pointer).grid(row=4,columnspan=2,sticky="w",pady=4)
        row(live,0,"本章训练主题",self.mode,MODES)
        buttons(live,1,("开始黑羽 N1 首章",self.start),("冻结策略并进入验证",self.freeze),
                ("读取活动控件",self.scan))
        line(live,2,self.header)
        row(live,3,"当前关卡",self.blind,BLINDS)
        row(live,4,"决策时点",self.kind,("跳关","黑羽首次换牌"))
        row(live,5,"当前标签（选关时）",self.tag,TAG_NAMES.values())
        row(live,6,"首换候选（换牌前）",self.card,("无候选","已能离关"),True)
        ttk.Label(live,text="首换前填无词条建筑名，可附实例或手牌位置。多张可选时依次选小绿化带、街边小铺、丸子小摊、电玩店、一咖舍。",wraplength=570).grid(row=7,columnspan=2,sticky="w")
        buttons(live,8,("记录局面并取建议",self.plan),("用 Anomaly 执行本次建议",self.send))
        line(live,9,self.advice)
        self.actual_box=row(live,10,"游戏里实际采取的动作",self.actual,())
        row(live,11,"实见标签、词条或未看清",self.detail)
        buttons(live,12,("保存实际结果",self.confirm))
        row(live,13,"章末结果",self.outcome,("通过底关","本章失败","中止／缺少结局"))
        row(live,14,"章末金币（可留空）",self.wallet)
        buttons(live,15,("结束本章",self.end),("查看并导出真局成绩",self.export))
        self.sim_mode=tk.StringVar(value="联合");self.n=tk.StringVar(value="32")
        self.h=tk.StringVar(value="16");self.seed=tk.StringVar(value="74000")
        row(sim,0,"训练主题",self.sim_mode,MODES)
        row(sim,1,"训练种子数",self.n);row(sim,2,"独立验证种子数",self.h);row(sim,3,"起始种子",self.seed)
        buttons(sim,4,("开始模拟训练",self.simulate),("停止模拟",self.cancel.set))
        self.sim_status=tk.StringVar(value="使用已有 income 策略完成其他决策。每个候选使用相同的一组种子。")
        line(sim,5,self.sim_status)
        self.table=ttk.Treeview(sim,columns=("sample","arm","wins","wallet","skips","ed"),show="headings",height=9)
        for k,title,width in zip(self.table["columns"],("分组","路线 / 首换","通过 / 章","平均金币","跳关","强化"),(55,210,75,75,45,45)):
            self.table.heading(k,text=title);self.table.column(k,width=width,stretch=k=="arm")
        self.table.grid(row=6,columnspan=2,sticky="nsew",pady=8)
        foot=ttk.Frame(root,padding=(12,0,12,10));foot.grid(row=1,sticky="ew");foot.columnconfigure(0,weight=1)
        ttk.Label(foot,textvariable=self.status,wraplength=480).grid(sticky="w")
        ttk.Button(foot,text="打开结果目录",command=lambda:self.guarded(lambda:os.startfile(self.folder))).grid(row=0,column=1)
        root.protocol("WM_DELETE_WINDOW",self.close)
        self.refresh()
        self.root.after(200,self.poll)

    def guarded(self,fn):
        try: fn()
        except (ValueError,OSError,RuntimeError) as exc: self.status.set(str(exc))

    def refresh(self):
        r=self.live.current(); d=self.live.pending()
        if r:
            self.mode.set(r["mode"])
            phase="独立验证" if self.live.model(r["mode"]) else "训练"
            self.header.set(f"{phase} · 本章 {r['id'][:8]} · {LABEL[r['route']]} / {LABEL[r['swap']]}")
        else: self.header.set("本章尚未开始")
        if d:
            self.blind.set(BLINDS[d["blind"]]);self.kind.set("跳关" if d["kind"]=="route" else "黑羽首次换牌")
            context=TAG_NAMES.get(d["context"],d["context"])
            self.advice.set(f"{BLINDS[d['blind']]} · {context or '底关'} → {LABEL[d['advice']]}")
            ops=("play","skip") if d["kind"]=="route" and d["blind"]<2 else ("play",) if d["kind"]=="route" else ("swap","usual")
            self.actual_box["values"]=[LABEL[k] for k in ops]+["未确认"]
            if d["ticket"] and not self.watch and r["host"]==self.live.host and self.live.channel:
                self.watch=(d["ticket"],time.monotonic()+7)
        else:
            self.advice.set("等待登记决策");self.actual_box["values"]=()
        self.actual.set("")

    def start(self):
        if self.auto_job and self.auto_job.is_alive():raise ValueError("自动对局正在运行。")
        self.live.start(self.mode.get())
        self.blind.set(BLINDS[0]);self.kind.set("跳关");self.tag.set("");self.card.set("");self.wallet.set("")
        self.status.set("进入选关画面后，按界面显示选择标签。");self.refresh()

    def freeze(self):
        arm=self.live.freeze(self.mode.get())
        self.status.set(f"已冻结 {LABEL[arm[0]]} / {LABEL[arm[1]]}。后续新章单独验证。")

    def plan(self):
        i=BLINDS.index(self.blind.get());k="route" if self.kind.get()=="跳关" else "first"
        context=(next((tag for tag,name in TAG_NAMES.items() if name==self.tag.get()),"") if i<2 else "") if k=="route" else self.card.get().strip()
        self.live.plan(i,k,context);self.detail.set("");self.status.set("建议已落盘。可在游戏中直接操作并记录实见结果。");self.refresh()

    def scan(self):
        if self.n10.active():raise ValueError("黑羽N10正在使用同一宿主。")
        if self.hand_inspect.busy:raise ValueError("实机核对正在读取宿主。")
        if self.auto_job and self.auto_job.is_alive():raise ValueError("自动对局正在读取同一宿主。")
        if self.watch: raise ValueError("上一条宿主请求正在核对。")
        if not self.live.channel or not self.live.channel.is_dir():
            raise ValueError("从目标游戏的 Anomaly 面板打开，即可读取该实例的控件。")
        ticket=uuid4().hex;queue_request(self.live.channel,ticket,"scan")
        self.watch=ticket,time.monotonic()+7;self.status.set("等候 Anomaly 返回当前活动控件…")

    def send(self):
        if self.n10.active():raise ValueError("黑羽N10正在使用同一宿主。")
        if self.hand_inspect.busy:raise ValueError("实机核对正在使用同一宿主。")
        if self.auto_job and self.auto_job.is_alive():raise ValueError("自动对局正在使用同一宿主。")
        d=self.live.pending()
        if not d or d["advice"] not in ("skip","swap") or d["ticket"] or self.watch:
            raise ValueError("请先生成尚未发送的跳关或单换建议。")
        prompt=(f"游戏仍在{BLINDS[d['blind']]}的选关页面，按当前显示标签跳关？" if d["advice"]=="skip" else
                f"请在游戏中仅选中「{d['context']}」，确认本关首次换牌并且游戏显示可以换牌。现在请求单换？")
        if messagebox.askyesno("执行一次",prompt,parent=self.root):
            self.watch=self.live.dispatch(),time.monotonic()+7
            self.status.set("正在请求当前活动页的按钮。请在游戏中核对实际效果。")

    def confirm(self):
        if self.watch: raise ValueError("请等本次宿主请求返回或超时，再登记实见结果。")
        value=next((k for k,v in LABEL.items() if v==self.actual.get()),None)
        if self.actual.get()=="未确认": value="unknown"
        if not value: raise ValueError("请选择游戏里实际采取的动作。")
        self.live.confirm(value,self.detail.get());self.live.export()
        self.detail.set("");self.card.set("");self.tag.set("");self.status.set("已保存实际结果。");self.refresh()

    def end(self):
        if self.watch: raise ValueError("请等待宿主请求结束。")
        outcome={"通过底关":"won","本章失败":"failed","中止／缺少结局":"abandoned"}[self.outcome.get()]
        if not messagebox.askyesno("结束本章",f"按「{self.outcome.get()}」记录这一章？",parent=self.root):return
        self.live.finish(outcome,int(self.wallet.get()) if self.wallet.get().strip() else None)
        self.status.set("章节和真局报告均已保存。");self.refresh()

    def export(self):
        path=self.live.export();self.status.set(f"已导出 {path.name}，包含逐决策记录与分组结果。")
        groups=json.loads(path.read_bytes())["groups"]
        lines=[]
        for key,g in groups.items():
            topic,split,r,s=key.split("/")
            done=g["won"]+g["failed"]
            wallet="未登记" if g["mean_wallet"] is None else f"{g['mean_wallet']:.1f}"
            lines.append(f"{topic} · {'训练' if split=='train' else '验证'} · {LABEL[r]} / {LABEL[s]}\n"
                         f"  通过 {g['won']} / 已结 {done} 章，平均金币 {wallet}，中止 {g['abandoned']} 章")
        messagebox.showinfo("真局成绩","\n\n".join(lines) or "还没有真局记录。",parent=self.root)

    def simulate(self):
        if self.job and self.job.is_alive(): raise ValueError("模拟训练正在运行。")
        args=(self.folder,self.sim_mode.get(),int(self.seed.get()),int(self.n.get()),int(self.h.get()))
        self.cancel.clear()
        for item in self.table.get_children(): self.table.delete(item)
        def work():
            try:
                path,report=fit(*args,lambda a,b,c:self.events.put(("progress",(a,b,c))),self.cancel.is_set)
                self.events.put(("done",(path,report)))
            except Exception as exc: self.events.put(("error",str(exc)))
        self.sim_status.set("已开始模拟训练…")
        self.job=Thread(target=work,daemon=True);self.job.start()

    def import_samples(self):
        if self.import_job and self.import_job.is_alive():return
        def read():
            try:
                result=convert(journal.DEFAULT_LOGS,self.folder/"native-training")
                self.events.put(("imports",f"已导出 {result['requests']} 笔原生请求、{result['score_examples']} 条带记账分数的训练样本。"))
            except Exception as e:self.events.put(("imports",str(e)))
        self.import_job=Thread(target=read,daemon=True);self.import_job.start()

    def autoplay(self, *, bridge=False, one_building=False):
        if self.n10.active():raise ValueError("黑羽N10正在使用同一宿主。")
        if self.hand_inspect.busy:raise ValueError("实机核对正在使用同一宿主。")
        if self.auto_job and self.auto_job.is_alive():return
        if self.watch:raise ValueError("请等待上一条宿主请求结束。")
        if not self.live.channel or not self.live.channel.is_dir():raise ValueError("请从目标游戏的 Anomaly 面板打开。")
        if bridge:
            focus_game_client(int(self.live.channel.name.split("-")[0]))
        self.auto_stop.clear()
        if not bridge:self.import_samples()
        allow_pointer=not self.no_pointer.get()
        def work():
            try:
                controller=Controller(self.live.channel,self.auto_stop,lambda s:self.events.put(("auto",s)),allow_pointer=allow_pointer)
                if bridge:
                    try:result=run_bridge(controller,single=one_building)
                    finally:controller.db.db.close()
                else:result=controller.run()
                self.events.put(("auto",result or "已停止自动对局"))
            except Exception as e:self.events.put(("auto",f"托管已停止 · {e}"))
        self.auto_state.set("正在接收 Anomaly 活动内容…")
        self.auto_job=Thread(target=work,daemon=True);self.auto_job.start()

    def poll(self):
        self.hand_inspect.poll()
        while True:
            try: kind,data=self.events.get_nowait()
            except Empty: break
            if kind=="progress":
                a,b,c=data;self.sim_status.set(f"{'训练' if c=='train' else '验证'}中 · 已完成 {a} / {b} 章")
            elif kind=="error": self.sim_status.set(data)
            elif kind=="auto":self.auto_state.set(data)
            elif kind=="imports":self.import_state.set(data)
            else:
                path,r=data
                self.sim_status.set("训练选出 "+ " / ".join(LABEL[k] for k in r["selected"]))
                self.status.set("报告已保存为 "+path.name)
                for split,name in (("train","训练"),("holdout","验证")):
                    for e in r[split]:
                        self.table.insert("","end",values=(name," / ".join(LABEL[k] for k in e["arm"]),
                            f"{e['wins']} / {e['chapters']}",e["mean_wallet"],e["skips"],e["enhancements"]))
        if self.watch:
            ticket,deadline=self.watch;p=self.live.channel/(ticket+".json")
            if p.exists():
                r=json.loads(p.read_bytes());msg=RECEIPTS.get(r["status"],r["status"])
                if r["op"]=="scan" and r["status"]=="catalog_saved":
                    controls=json.loads((self.live.channel/(ticket+".catalog.json")).read_bytes())["controls"]
                    msg+=f"（{len(controls)} 个），详见 {ticket[:8]}…catalog.json"
                self.status.set(msg);self.watch=None
            elif time.monotonic()>=deadline:
                self.status.set("未收到宿主回执。请检查插件是否启用，并以游戏画面核对实际结果。");self.watch=None
        self.root.after(200,self.poll)

    def close(self):
        self.n10.stop.set();self.hand_inspect.stop.set();self.auto_stop.set();self.cancel.set();self.root.destroy()

def main():
    import argparse
    parser=argparse.ArgumentParser()
    parser.add_argument("--host",default="manual")
    parser.add_argument("--execution-only", action="store_true", help="只显示实机执行与核对页面")
    parser.add_argument("--autoplay",action="store_true",help="在指定宿主的训练窗口开始自动对局")
    args=parser.parse_args()
    host=args.host
    kernel=ctypes.WinDLL("kernel32",use_last_error=True)
    kernel.CreateMutexW.argtypes=[ctypes.c_void_p,ctypes.c_int,ctypes.c_wchar_p]
    kernel.CreateMutexW.restype=ctypes.c_void_p
    mutex=kernel.CreateMutexW(None,False,"Local\\NTEBalatrolikeBotV108")
    if mutex and ctypes.get_last_error()==183:
        user=ctypes.windll.user32
        user.FindWindowW.restype=ctypes.c_void_p
        handle=user.FindWindowW(None,TITLE + (" · 独立模式" if host=="manual" else " · "+host))
        if handle:
            user.ShowWindow(ctypes.c_void_p(handle),9);user.SetForegroundWindow(ctypes.c_void_p(handle))
        else:
            messagebox.showinfo(TITLE,"另一实例或独立训练窗口已打开。请关闭原训练窗口，再从目标 Anomaly 面板打开。")
        return
    root=tk.Tk();app=App(root,HOME,host,args.execution_only)
    if args.autoplay and host!="manual":
        root.after(300,app.autoplay)
    try:root.mainloop()
    finally:app.live.db.close()

if __name__=="__main__":
    try: main()
    except Exception:
        import traceback
        messagebox.showerror(TITLE,traceback.format_exc())
