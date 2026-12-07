"""Difficulty-10 Black Feather training controls."""
from datetime import datetime
from pathlib import Path
from queue import Empty, Queue
from threading import Event, Thread
import tkinter as tk
from tkinter import filedialog, ttk
from uuid import uuid4

from n10_run import run_steps
from policy_panel import BUILTIN, V108, policy_choices, run_policy, training_root
from scene_view import Tables
from trainer_pet import TrainerPet


class N10Tab(ttk.Frame):
    def __init__(self, parent, channel, sessions, other_busy, *, execution_only=False):
        super().__init__(parent, padding=12)
        self.channel = Path(channel) if channel else None
        self.sessions = Path(sessions)
        self.other_busy = other_busy
        self.worker = None
        self.rack_pending = False
        self.stop = Event()
        self.messages = Queue()
        self.use_draw = tk.BooleanVar(value=True)
        self.use_widget = tk.BooleanVar(value=True)
        self.harvest = tk.BooleanVar(value=False)
        self.opening_shop = tk.BooleanVar(value=False)
        self.lookahead_tactics = tk.BooleanVar(value=True)
        self.columnconfigure(0, weight=1)
        self.rowconfigure(5, weight=1)
        ttk.Label(self, text="黑羽 · 无尽难度10").grid(row=0, column=0, sticky="w")
        ttk.Label(self, text="在游戏中选定角色和难度后开始。局面未导出角色或难度时，以此页选定的设置记录。",
                  wraplength=580).grid(row=1, column=0, sticky="w", pady=5)
        self.source = training_root()
        self.choices = policy_choices(self.source)
        self.selection = tk.StringVar(value=BUILTIN)
        picker = ttk.Frame(self)
        picker.grid(row=2, column=0, sticky="ew", pady=3)
        picker.columnconfigure(1, weight=1)
        ttk.Label(picker, text="实机策略").grid(row=0, column=0, padx=(0,6))
        self.combo = ttk.Combobox(picker, textvariable=self.selection, values=list(self.choices),
                                  state="readonly", width=26)
        self.combo.grid(row=0, column=1, sticky="ew")
        self.combo.bind("<<ComboboxSelected>>", lambda _: self.change_policy())
        self.browse = ttk.Button(picker, text="选择脚本…", command=self.browse_policy)
        self.browse.grid(row=0, column=2, padx=5)
        self.new_log = ttk.Button(picker, text="新局记录", command=self.reset_log)
        self.new_log.grid(row=0, column=3)
        self.has_dispatch = False
        self.current_selection = BUILTIN
        options = ttk.Frame(self)
        self.options = options
        options.grid(row=3, column=0, sticky="w")
        tactics = ttk.Frame(options)
        tactics.pack(side="bottom", anchor="w")
        ttk.Checkbutton(tactics, text="先打第一章小关（首店对照）",
                        variable=self.opening_shop).pack(side="left")
        ttk.Checkbutton(tactics, text="预判抽牌与联动",
                        variable=self.lookahead_tactics).pack(side="left", padx=8)
        ttk.Checkbutton(options, text="使用固定牌堆预知", variable=self.use_draw).pack(side="left")
        ttk.Checkbutton(options, text="跳关使用当前关的界面按钮", variable=self.use_widget).pack(side="left", padx=8)
        ttk.Checkbutton(options, text="达标后争取额外结算分", variable=self.harvest).pack(side="left")
        bar = ttk.Frame(self)
        bar.grid(row=4, column=0, sticky="w", pady=8)
        self.buttons = []
        for label, mode in (("只看建议","advise"), ("执行一步","step"), ("连续执行","run")):
            button = ttk.Button(bar, text=label, command=lambda m=mode: self.begin(m))
            button.pack(side="left", padx=(0, 5))
            self.buttons.append(button)
        ttk.Button(bar, text="停止", command=self.stop.set).pack(side="left")
        rack_button = ttk.Button(bar, text="策略牌调序", command=lambda: self.begin("rack"))
        rack_button.pack(side="left", padx=5)
        self.buttons.append(rack_button)
        self.rack_button = rack_button
        self.text = tk.Text(self, width=65, height=12, wrap="word", state="disabled")
        self.text.grid(row=5, column=0, sticky="nsew")
        self.logfile = None
        self.log_label = tk.StringVar(value="训练样本写入sessions/n10。")
        ttk.Label(self, textvariable=self.log_label, wraplength=580).grid(row=6, column=0, sticky="w", pady=6)
        self.pet = TrainerPet(self, execution_only=execution_only)
        self.pet.grid(row=7, column=0, sticky="ew")
        preferred = next((key for key,path in self.choices.items() if path == self.source / V108), BUILTIN)
        self.selection.set(preferred)
        self.change_policy()

    def reset_log(self):
        self.pet.reset_view()
        self.pet.brain.reset()
        self.logfile = None
        self.has_dispatch = False
        self.log_label.set("下一次操作将创建新局记录。")

    def change_policy(self):
        label = self.selection.get()
        if label == self.current_selection:
            return
        self.current_selection = label
        self.reset_log()
        if self.choices[label] is None:
            self.options.grid()
            self.rack_button.state(["!disabled"])
        else:
            self.options.grid_remove()
            self.rack_button.state(["disabled"])
        self.show(f"已选择 {label}" + (f" · {self.choices[label]}" if self.choices[label] else ""))

    def browse_policy(self):
        file = filedialog.askopenfilename(parent=self, title="选择训练策略", initialdir=str(self.source),
                                          filetypes=[("Python策略", "*.py")])
        if not file:
            return
        path = Path(file).resolve()
        label = next((name for name, p in self.choices.items() if p == path), str(path))
        self.choices[label] = path
        self.combo.configure(values=list(self.choices))
        self.selection.set(label)
        self.change_policy()

    def show(self, text):
        self.text.configure(state="normal")
        self.text.insert("end", text + "\n")
        self.text.see("end")
        self.text.configure(state="disabled")

    def active(self):
        return self.rack_pending or (self.worker is not None and self.worker.is_alive())

    def begin(self, mode):
        if self.active() or self.buttons[0].instate(["disabled"]) or self.other_busy():
            self.show("当前已有训练或局面操作在进行。")
            self.pet.details.set("当前有操作在进行。")
            if self.winfo_toplevel().state()=="iconic":
                self.winfo_toplevel().deiconify()
            return
        if self.channel is None or not (self.channel / "hand").is_dir():
            self.show("请从当前游戏的Anomaly面板打开训练器。")
            if self.winfo_toplevel().state()=="iconic":
                self.winfo_toplevel().deiconify()
            return
        if self.logfile is None:
            policy = self.choices[self.selection.get()]
            suffix = "-" + policy.stem if policy else ""
            name = datetime.now().strftime("%Y%m%d-%H%M%S") + suffix + "-" + uuid4().hex[:8] + ".jsonl"
            self.logfile = self.sessions / "n10" / name
        self.log_label.set(str(self.logfile))
        self.stop.clear()
        policy = self.choices[self.selection.get()]
        resume = self.has_dispatch
        if policy is not None:
            self.pet.begin(self.logfile)
        else:
            self.pet.reset_view()
        self.rack_pending = mode == "rack"
        options = dict(use_draw_order=self.use_draw.get(), use_skip_widget=self.use_widget.get(),
                       continuous=mode == "run", submit=mode != "advise",
                       config={"harvest_after_target": self.harvest.get(),
                               "play_opening_small_blind": self.opening_shop.get(),
                               "lookahead_tactics": self.lookahead_tactics.get(),
                               "defer_manual_rack": mode == "run"})
        def work():
            try:
                if policy is not None:
                    run_policy(self.source, policy, self.channel, mode, self.logfile, resume,
                               self.stop, self.messages.put, pet_events=True)
                elif mode == "rack":
                    from n10_rack import prepare
                    setup = prepare(self.channel, self.stop, options["use_draw_order"])
                    self.messages.put(("rack_setup", setup, options["use_draw_order"]))
                    return
                else:
                    run_steps(self.channel, tables=Tables(), stop=self.stop, notify=self.messages.put,
                              log_path=self.logfile, **options)
            except Exception as error:
                self.messages.put("本轮已停止 · " + str(error))
            self.messages.put(None)
        for button in [*self.buttons, self.combo, self.browse, self.new_log]:
            button.state(["disabled"])
        self.worker = Thread(target=work, daemon=True)
        self.worker.start()
        self.after(100, self.poll)

    def poll(self):
        try:
            while True:
                message = self.messages.get_nowait()
                if isinstance(message, tuple) and message[0] == "pet_event":
                    self.pet.observe(message[1])
                    continue
                if message == ("policy_dispatched",):
                    self.has_dispatch = True
                    continue
                if isinstance(message, tuple) and message[0] == "rack_setup":
                    from n10_rack import choose_points, execute
                    _, setup, draw_mode = message
                    self.rack_pending = True
                    def cancel():
                        self.rack_pending = False
                        self.messages.put(None)
                        self.after(0, self.poll)
                    def accept(source, destination, points):
                        def drag():
                            try:
                                result = execute(self.channel, setup, source, destination, points,
                                                 self.stop, self.logfile, draw_mode)
                                self.messages.put("调序 · " + {"observed":"已核对完整策略栏",
                                    "unverified":"后态未证实", "not_sent":"未发送"}[result["status"]]
                                    + (" · " + result["reason"] if result.get("reason") else ""))
                            except Exception as error:
                                self.messages.put("调序已停止 · " + str(error))
                            finally:
                                self.messages.put(None)
                        self.worker = Thread(target=drag, daemon=True)
                        self.worker.start()
                        self.after(100, self.poll)
                    if self.stop.is_set():
                        cancel()
                    else:
                        try:
                            choose_points(self, setup, accept, cancel)
                        except Exception as error:
                            self.show("打开选点视图失败 · " + str(error))
                            cancel()
                    return
                if message is None:
                    self.pet.finish()
                    self.rack_pending = False
                    for button in [*self.buttons, self.combo, self.browse, self.new_log]:
                        button.state(["!disabled"])
                    if self.choices[self.selection.get()] is not None:
                        self.rack_button.state(["disabled"])
                    if self.pet.wheel.window is not None:
                        self.pet.wheel.paint(self.pet.wheel.focus)
                    return
                self.show(message)
        except Empty:
            self.after(100, self.poll)
