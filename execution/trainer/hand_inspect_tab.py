from datetime import datetime
from queue import Queue, Empty
from threading import Event, Thread
import tkinter as tk
from tkinter import ttk

from game_knowledge import catalog as card_catalog
from hand_inspect import ROLES, last_logged_hand, read_for_display, read_candidate_ids, run_button
from native_samples import journal


class HandInspectTab(ttk.Frame):
    def __init__(self, master, channel, host_busy):
        super().__init__(master,padding=12)
        self.channel,self.host_busy=channel,host_busy
        self.stop=Event()
        self.results=Queue()
        self.busy=False
        self.frame=None
        self.catalog=None
        self.columnconfigure(0,weight=1)
        self.rowconfigure(2,weight=1)
        bar=ttk.Frame(self)
        bar.grid(row=0,column=0,sticky="w")
        ttk.Button(bar,text="读取当前玩家手牌",command=lambda:self.start("read")).pack(side="left")
        ttk.Button(bar,text="读取候选组件手牌",command=lambda:self.start("ids")).pack(side="left",padx=6)
        ttk.Button(bar,text="查看 CityPaver 历史手牌",command=lambda:self.start("log")).pack(side="left",padx=6)
        self.summary=tk.StringVar(value="先读取当前手牌。核对出牌或换牌前，请在游戏中选中一张，再读取一次。")
        ttk.Label(self,textvariable=self.summary,wraplength=640).grid(row=1,column=0,sticky="w",pady=7)
        self.cards=ttk.Treeview(self,columns=("name","id","selection","widget","config"),show="headings",height=7,
                                displaycolumns=("name","id","selection"))
        for col,title,width in (("name","牌名",120),("id","实例 ID",320),("selection","选中",60),
                                ("widget","手牌控件",160),("config","CardID（配置行）",145)):
            self.cards.heading(col,text=title)
            self.cards.column(col,width=width,stretch=col=="id")
        self.cards.grid(row=2,column=0,sticky="nsew")
        actions=ttk.Frame(self)
        actions.grid(row=3,column=0,sticky="w",pady=(12,4))
        self.buttons={}
        for op,label in ROLES.items():
            b=ttk.Button(actions,text="点击并核对"+label,command=lambda op=op:self.start(op),state="disabled")
            b.pack(side="left",padx=(0,6))
            self.buttons[op]=b
        self.detail=tk.StringVar(value="点击核对会向当前游戏发一次按钮请求，并保存前后两帧。")
        ttk.Label(self,textvariable=self.detail,wraplength=640).grid(row=4,column=0,sticky="w",pady=4)

    def start(self, mode):
        if self.busy:return
        if not self.channel or not self.channel.is_dir():
            self.detail.set("请从目标游戏的 Anomaly 面板打开训练器。");return
        if mode!="log" and self.host_busy():
            self.detail.set("当前宿主正在执行另一笔训练器请求。");return
        previous,previous_catalog=self.frame,self.catalog
        if mode in ROLES and previous is None:return
        self.frame=self.catalog=None
        self.cards.delete(*self.cards.get_children())
        for button in self.buttons.values():button.state(["disabled"])
        self.busy=True
        if mode=="ids":
            self.summary.set("正在读取候选组件的手牌实例和配置 ID…")
        elif mode=="read":
            self.summary.set("正在读取手牌。需要从画面补读牌名时，请现在切回游戏手牌页。")
        else:
            self.summary.set("正在回放该宿主的日志…" if mode=="log" else "正在核对当前宿主、手牌页与组件修订…")
        self.detail.set("")
        def work():
            try:
                if mode=="read":
                    data=read_for_display(self.channel,self.stop,
                                          lambda catalog:self.results.put(("catalog",catalog)))
                elif mode=="ids":data=read_candidate_ids(self.channel,self.stop)
                elif mode=="log":data=last_logged_hand(self.channel,journal.DEFAULT_LOGS/"anomaly-runtime.jsonl")
                else:data=run_button(self.channel,self.stop,previous,mode,shown_catalog=previous_catalog)
                self.results.put((mode,data))
            except Exception as exc:self.results.put(("error",str(exc)))
        Thread(target=work,daemon=True).start()

    def show_cards(self,rows,selection=None):
        self.cards.delete(*self.cards.get_children())
        columns=("name","config","id") if selection is None else ("name","id","selection")
        self.cards.configure(displaycolumns=columns)
        for card in rows:
            matches=card_catalog().resolve(row_id=card["card"])
            name=matches[0].name if len(matches)==1 else "卡表未唯一匹配"
            mark="" if selection is None else ("是" if card["id"] in selection else "否")
            self.cards.insert("","end",values=(name,card["id"],mark,"",card["card"]))

    def show_slots(self, slots):
        self.cards.delete(*self.cards.get_children())
        self.cards.configure(displaycolumns=("widget","name","id"))
        for slot in slots:
            widget = slot["widget"] or "手牌控件"
            if widget.startswith("UI_BalatroLikeHandCardItem_C_"):
                widget = "HandCardItem · " + widget.rsplit("_", 1)[1]
            self.cards.insert("", "end", values=(slot["name"] or "控件未提供", "未取得", "", widget))

    def poll(self):
        try:mode,data=self.results.get_nowait()
        except Empty:return
        self.busy=mode=="catalog"
        if mode=="catalog":
            data=(None,data,"正在等待玩家组件。需要从画面补读牌名时，请切回游戏手牌页。")
            mode="read"
        if mode=="error":
            self.summary.set("未取得可用于操作的实时手牌")
            self.detail.set(data);return
        if mode=="ids":
            self.show_cards(data["hand"])
            source = "HandCards 属性" if data.get("read_method")=="component_property" else "GetHandCards()"
            self.summary.set(f"候选组件 · 归属未核对 · 共 {len(data['hand'])} 张")
            tick = f"游戏 tick {data['game_tick']}。" if type(data.get("game_tick")) is int else ""
            self.detail.set(f"{tick}按 {source} 的数组顺序显示。实例 ID 来自本次读取，牌名按配置行查询。")
            return
        if mode=="log":
            at=datetime.fromisoformat(data["timestamp"]).astimezone().strftime("%m-%d %H:%M:%S")
            self.summary.set(f"CityPaver 历史记录 · {at} · 修订 {data['revision']} · {len(data['hand'])} 张")
            self.show_cards(data["hand"])
            self.detail.set("这些 ID 来自该次 CityPaver 请求的日志，仅供回放。");return
        if mode=="read":
            s,catalog,issue=data
            if s:
                self.summary.set(f"当前玩家组件 · 修订 {s['revision']} · {len(s['hand'])} 张 · 换牌 {s['discards']} · 结算 {s['plays']} · 记账分 {s['score']}")
                self.show_cards(s["hand"],s["selected"])
            elif catalog:
                self.show_slots(catalog["slots"])
                self.summary.set(f"Anomaly 控件目录 · {catalog['hand']} 个手牌槽 · 组件实例 ID 未取得（原因见下方）")
            else:self.summary.set("本次未取得手牌或控件目录")
            if not issue:self.frame,self.catalog=s,catalog
            roles=[]
            for op,label in ROLES.items() if catalog else ():
                rows=catalog["buttons"][op]
                name=(rows[0]["name"] or rows[0]["text"]) if len(rows)==1 else "未唯一定位"
                roles.append(label+" "+name)
                if issue or len(rows)!=1:continue
                available=(op!="discard" or s["discards"]>0) and (op!="settle" or s["plays"]>0)
                if available and (op=="settle" or len(s["selected"])==1):
                    self.buttons[op].state(["!disabled"])
            screen_note = catalog.get("screen_note") if catalog else None
            self.detail.set("\n".join(line for line in ("　".join(roles), screen_note, issue) if line));return
        after=data.get("after")
        if after:self.show_cards(after["hand"],after["selected"])
        effect=ROLES.get(data["effect"])
        outcome="后态与"+effect+"一致" if effect else "后态待核实"
        self.summary.set(f"请求{ROLES[mode]} · {outcome}")
        self.detail.set(f"{data['reason']}。记录 {data['ticket']}.trial.json。再次操作前请重新读取。")
