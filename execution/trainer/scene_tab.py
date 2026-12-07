"""Read-only view of the newest collector artifact, plus the action surface."""
from datetime import datetime
from pathlib import Path
from queue import Empty, Queue
import json
import time
import tkinter as tk
from tkinter import ttk
from uuid import uuid4

import scene_view
from strategy_contract import action_request, write_request
from hand_inspect import read_candidate_ids
from result_screen import focus_game_client
from threading import Event, Thread

# Zero-argument actions: (op, label, predicate, phase fallback).
ACTIONS = (
    ("settle", "结算", None, 2),
    ("finish", "结束本关", "CanFinishCurrentBlind", 2),
    ("skip", "跳关", "CanSkipCurrentBlind", None),
    ("start", "进入当前关", None, 1),
    ("skip_shop", "离开商店", None, 4),
    ("play_all", "全部出牌", None, 2),
)


def take_named_pack_card(channel, tables, stop, initial, pack_id, uid, card_id):
    """Open once, rebind the selected instance, then verify its arrival on the rack."""
    import n10_run

    def read():
        return n10_run.live_view(channel, stop, n10_run.fresh_artifact(channel, stop), tables, False)

    def request(view, op, *args):
        action = action_request(view, op, *args)
        receipt = n10_run.dispatch(channel, view, action, use_skip_widget=False, stop=stop,
                                   ticket=uuid4().hex, tables=tables)
        if receipt.get("status") not in {"ui_click_completed", "click_sent", "confirmed", "submitted"}:
            raise ValueError(f"{op} 回执为 {receipt.get('status')}，请核对当前选中状态。")
        return action

    def same_pack(view):
        identity, pack = view["identity"], view["pack"]
        return (all(identity.get(k) == initial.get(k) for k in ("host", "run_id", "component_ref"))
                and identity.get("phase") == 4 and pack.get("pending") is True
                and pack.get("id") == pack_id and pack.get("config") == "PackJokerStandard"
                and pack.get("picks_left") == 1)

    view = read()
    if view["identity"].get("revision") != initial.get("revision") or not same_pack(view):
        raise ValueError("当前包、宿主或修订已变化，请重新选择。")
    if view["pack"].get("open") is False and "open_pack_ui" in view["capabilities"]:
        opening = view
        action = request(view, "open_pack_ui")
        for delay in (.2, .4, .8, 1.2):
            if stop.wait(delay):
                raise InterruptedError("已停止")
            view = read()
            if not same_pack(view):
                raise ValueError("开包后已切换到其他局面。")
            if n10_run.action_outcome(opening, view, action)["status"] == "observed":
                break
    candidates = view["pack"].get("candidates") or []
    chosen = [c for c in candidates if c.get("id") == uid and c.get("card") == card_id]
    if len(chosen) != 1 or "pack_take" not in view["capabilities"] or view["pack"].get("open") is not True:
        raise ValueError(view["pack"].get("selection_reason") or "当前包未能核对所选实例。")
    action = request(view, "pack_take", chosen[0]["index"])
    for delay in (.25, .6, 1.2):
        if stop.wait(delay):
            raise InterruptedError("已停止")
        outcome = n10_run.action_outcome(view, read(), action)
        if outcome.get("status") == "observed":
            return f"{card_id}（{uid[:8]}）已进入策略栏。"
        if outcome.get("reason") == "pack_candidate_mismatch":
            raise ValueError("实际入栏实例与所选候选不同，请核对策略栏。")
    return f"已提交 {card_id}（{uid[:8]}），尚未观测到该实例入栏。"


class SceneTab(ttk.Frame):
    def __init__(self, master, channel):
        super().__init__(master, padding=12)
        self.channel = channel
        self.tables = scene_view.Tables()
        self.columnconfigure(0, weight=1)
        self.rowconfigure(10, weight=1)
        self.revision = None
        self.phase = None
        self.legal = {}
        self.pending = None
        self.hand = []
        self.cells = []
        self.artifact = None
        self.retry = None
        self.shop = {"offers": [], "coupons": [], "generation": None, "reroll_cost": None}
        self.reading = False
        self.pack_stop = Event()
        self.other_busy = lambda: False
        self.loaded_file = None

        bar = ttk.Frame(self)
        bar.grid(row=0, column=0, sticky="w")
        ttk.Button(bar, text="刷新", command=self.refresh).pack(side="left")
        ttk.Button(bar, text="打开产物目录", command=self.open_folder).pack(side="left", padx=6)
        self.record_button = ttk.Button(bar, text="开始录制", command=self.toggle_record)
        self.record_button.pack(side="left", padx=6)
        self.watch_button = ttk.Button(bar, text="监听归档", command=self.toggle_watch)
        self.watch_button.pack(side="left", padx=6)
        self.read_button = ttk.Button(bar, text="读取一次", command=self.start_read)
        self.read_button.pack(side="left", padx=6)

        actions = ttk.Frame(self)
        actions.grid(row=1, column=0, sticky="w", pady=(8, 0))
        ttk.Label(actions, text="动作：").pack(side="left")
        self.buttons = {}
        for op, label, _predicate, _phase in ACTIONS:
            button = ttk.Button(actions, text=label, command=lambda op=op: self.send(op), state="disabled")
            button.pack(side="left", padx=(0, 6))
            self.buttons[op] = button

        # Selection row: pick a hand card, then set the game's own select flag.
        selection = ttk.Frame(self)
        selection.grid(row=2, column=0, sticky="w", pady=(6, 0))
        ttk.Label(selection, text="手牌：").pack(side="left")
        self.hand_choice = ttk.Combobox(selection, width=22, state="readonly")
        self.hand_choice.pack(side="left", padx=(0, 6))
        self.hand_choice.bind("<<ComboboxSelected>>", lambda _event: self.update_controls())
        self.select_button = ttk.Button(selection, text="选中本张", command=lambda: self.send_select(True),
                                        state="disabled")
        self.select_button.pack(side="left", padx=2)
        self.deselect_button = ttk.Button(selection, text="取消选中",
                                          command=lambda: self.send_select(False), state="disabled")
        self.deselect_button.pack(side="left", padx=2)
        self.toggle_button = ttk.Button(selection, text="按槽切换", command=self.send_toggle,
                                        state="disabled")
        self.toggle_button.pack(side="left", padx=2)
        self.discard_button = ttk.Button(selection, text="换掉选中牌", command=self.send_discard,
                                         state="disabled")
        self.discard_button.pack(side="left", padx=6)
        self.play_button = ttk.Button(selection, text="出牌（选中）", command=self.send_play,
                                      state="disabled")
        self.play_button.pack(side="left", padx=6)

        # Placement row: the chosen card onto one free cell, optionally rotated.
        placement = ttk.Frame(self)
        placement.grid(row=3, column=0, sticky="w", pady=(6, 0))
        ttk.Label(placement, text="落格：").pack(side="left")
        self.cell_choice = ttk.Combobox(placement, width=10, state="readonly")
        self.cell_choice.pack(side="left", padx=(0, 6))
        self.rotate = tk.BooleanVar(value=False)
        ttk.Checkbutton(placement, text="旋转", variable=self.rotate).pack(side="left")
        self.place_button = ttk.Button(placement, text="落格", command=self.send_place, state="disabled")
        self.place_button.pack(side="left", padx=6)
        ttk.Label(placement, text="（手牌取上一行选中的那张）").pack(side="left")

        # Shop row: buy one shelf slot, or reroll the shelf. Both carry the
        # expected price (and the reroll also the shelf generation) so the game
        # rejects a purchase made against a stale price.
        shop = ttk.Frame(self)
        shop.grid(row=4, column=0, sticky="w", pady=(6, 0))
        ttk.Label(shop, text="商店：").pack(side="left")
        self.offer_choice = ttk.Combobox(shop, width=34, state="readonly")
        self.offer_choice.pack(side="left", padx=(0, 6))
        self.offer_choice.bind("<<ComboboxSelected>>", lambda _event: self.update_controls())
        self.buy_button = ttk.Button(shop, text="买这张", command=self.send_buy, state="disabled")
        self.buy_button.pack(side="left", padx=2)
        self.buy_slot_button = ttk.Button(shop, text="按货位买", command=self.send_buy_slot,
                                          state="disabled")
        self.buy_slot_button.pack(side="left", padx=2)
        self.shop_note = tk.StringVar(value="")

        reroll = ttk.Frame(self)
        reroll.grid(row=5, column=0, sticky="w", pady=(4, 0))
        self.reroll_button = ttk.Button(reroll, text="刷新商店", command=self.send_reroll, state="disabled")
        self.reroll_button.pack(side="left")
        ttk.Label(reroll, textvariable=self.shop_note).pack(side="left", padx=6)

        extras = ttk.Frame(self)
        extras.grid(row=6, column=0, sticky="w", pady=(4, 0))
        ttk.Label(extras, text="卡包：").pack(side="left")
        self.pack_choice = ttk.Combobox(extras, width=26, state="readonly")
        self.pack_choice.pack(side="left", padx=(0, 4))
        self.buy_pack_button = ttk.Button(extras, text="买卡包", command=self.send_buy_pack,
                                          state="disabled")
        self.buy_pack_button.pack(side="left", padx=(0, 10))
        ttk.Label(extras, text="券：").pack(side="left")
        self.coupon_choice = ttk.Combobox(extras, width=22, state="readonly")
        self.coupon_choice.pack(side="left", padx=(0, 4))
        self.buy_coupon_button = ttk.Button(extras, text="买券", command=self.send_buy_coupon,
                                            state="disabled")
        self.buy_coupon_button.pack(side="left")

        # Pack selection: the choices live in PendingPackCards, so the same
        # select-then-confirm shape as the hand applies.
        packrow = ttk.Frame(self)
        packrow.grid(row=7, column=0, sticky="w", pady=(4, 0))
        ttk.Label(packrow, text="开包：").pack(side="left")
        self.pack_card_choice = ttk.Combobox(packrow, width=38, state="readonly")
        self.pack_card_choice.pack(side="left", padx=(0, 4))
        self.open_pack_button = ttk.Button(packrow, text="点开卡包", command=self.send_open_pack,
                                           state="disabled")
        self.open_pack_button.pack(side="left", padx=(0, 4))
        self.pack_select_button = ttk.Button(packrow, text="选中此牌", command=self.send_pack_pick,
                                             state="disabled")
        self.pack_select_button.pack(side="left", padx=2)
        self.pack_confirm_button = ttk.Button(packrow, text="确认", command=self.send_pack_confirm,
                                              state="disabled")
        self.pack_confirm_button.pack(side="left", padx=2)
        self.pack_take_button = ttk.Button(packrow, text="开包并选此牌",
                                           command=self.send_pack_take, state="disabled")
        self.pack_take_button.pack(side="left", padx=2)
        self.pack_skip_button = ttk.Button(packrow, text="跳过", command=self.send_pack_skip,
                                           state="disabled")
        self.pack_skip_button.pack(side="left", padx=2)

        # Generic control click: some steps are widgets, not component methods
        # (opening a pack, picking a card in it). Typing the visible text here
        # avoids a rebuild for every guess.
        clickrow = ttk.Frame(self)
        clickrow.grid(row=8, column=0, sticky="w", pady=(4, 0))
        ttk.Label(clickrow, text="按文字点控件：").pack(side="left")
        self.click_text_var = tk.StringVar(value="")
        self.click_entry = ttk.Entry(clickrow, textvariable=self.click_text_var, width=24)
        self.click_entry.pack(side="left", padx=(0, 4))
        self.click_button = ttk.Button(clickrow, text="点击", command=self.send_click_text,
                                       state="disabled")
        self.click_button.pack(side="left")
        ttk.Label(clickrow, text="第").pack(side="left")
        self.click_nth_var = tk.StringVar(value="0")
        ttk.Entry(clickrow, textvariable=self.click_nth_var, width=4).pack(side="left")
        ttk.Label(clickrow, text="个").pack(side="left")
        self.click_nth_button = ttk.Button(clickrow, text="按序点击", command=self.send_click_nth,
                                           state="disabled")
        self.click_nth_button.pack(side="left", padx=4)

        self.status = tk.StringVar(value="等待采集器产物。先在「实机核对」里读一次手牌。")
        ttk.Label(self, textvariable=self.status, wraplength=760).grid(row=9, column=0, sticky="w", pady=6)
        self.text = tk.Text(self, height=16, wrap="none", font=("Consolas", 10))
        self.text.grid(row=10, column=0, sticky="nsew")
        self.text.configure(state="disabled")
        ttk.Label(self, text="只读视图 + 动作。换牌取游戏里已选中的牌；落格用上一行的手牌和这里的空格；"
                             "商店动作带预期价格与货架代次。动作会真实改变牌局，并按当前修订校验。",
                  wraplength=760).grid(row=11, column=0, sticky="w", pady=4)
        self.after(200, self.periodic_refresh)

    def destroy(self):
        self.pack_stop.set()
        super().destroy()

    def periodic_refresh(self):
        self.refresh()
        self.after(1500, self.periodic_refresh)

    def clear_frame(self):
        self.revision = self.phase = self.artifact = self.loaded_file = None
        self.legal, self.hand, self.cells, self.shop = {}, [], [], {}
        self.update_controls()

    def toggle_watch(self):
        """Archive frames produced by whoever reads, without issuing reads."""
        if getattr(self, "watcher", None) is not None and self.watcher.running:
            self.watcher.stop()
            self.watch_button.configure(text="监听归档")
            self.status.set(f"监听停止，已归档 {self.watcher.count} 帧 → {self.watcher.folder}")
            return
        if self.channel is None:
            self.status.set("还没有绑定宿主。")
            return
        import recorder
        self.watcher = recorder.Watcher(self.channel)
        self.watcher.start()
        self.watch_button.configure(text="停止监听")
        self.status.set(f"监听中，收训练器/手动读取产生的帧 → {self.watcher.folder}")

    def toggle_record(self):
        """Record a hand-played match: one read per second into capture/."""
        if getattr(self, "recorder", None) is not None and self.recorder.running:
            self.recorder.stop()
            self.record_button.configure(text="开始录制")
            self.status.set(f"录制停止，已归档 {self.recorder.count} 帧 → {self.recorder.folder}")
            return
        if self.channel is None:
            self.status.set("还没有绑定宿主。")
            return
        import recorder
        self.recorder = recorder.Recorder(self.channel, interval=0.0)
        self.recorder.start()
        self.record_button.configure(text="停止录制")
        self.status.set(f"录制中，按采集器响应速度连续采样 → {self.recorder.folder}")

    def open_folder(self):
        if self.channel and (Path(self.channel) / "hand").is_dir():
            import os
            os.startfile(Path(self.channel) / "hand")

    def hand_dir(self):
        if not self.channel:
            return None
        folder = Path(self.channel) / "hand"
        return folder if folder.is_dir() else None

    def refresh(self):
        try:
            folder = self.hand_dir()
            if folder is None:
                self.clear_frame()
                self.status.set("没有绑定宿主：请从目标游戏的 Anomaly 面板打开训练器。")
                return
            path = scene_view.newest_artifact(Path(self.channel))
            if path is None:
                self.clear_frame()
                self.status.set("还没有产物。先在「实机核对」里点一次「读取候选组件手牌」。")
                return
            stamp_key = (path, path.stat().st_mtime_ns)
            if stamp_key == self.loaded_file:
                return
            artifact = json.loads(path.read_bytes())
            if artifact.get("host") != Path(self.channel).name:
                raise ValueError("局面的宿主身份不符")
            previous = self.artifact
            self.artifact = artifact
            state = artifact.get("state") or {}
            self.revision = state.get("revision")
            self.phase = state.get("CurrentPhase")
            self.legal = state.get("legal") or {}
            board = scene_view.board_view(artifact, self.tables)
            self.hand = board["hand"]
            self.cells = board["free_cells"]
            self.shop = scene_view.shop_view(artifact, self.tables)
            if previous is not None and previous.get("ticket") != artifact.get("ticket"):
                for field in (self.hand_choice, self.cell_choice, self.offer_choice, self.pack_choice,
                              self.coupon_choice, self.pack_card_choice):
                    field.set("")
            self.update_controls()
            body = scene_view.render(artifact, self.tables)
            stamp = datetime.fromtimestamp(path.stat().st_mtime).strftime("%H:%M:%S")
            self.status.set(f"产物 {path.name[:8]} · {stamp} · tick {artifact.get('game_tick')} · "
                            f"配置表{'已加载' if self.tables.available else '缺失'}")
            self.text.configure(state="normal")
            self.text.delete("1.0", "end")
            self.text.insert("1.0", body)
            self.text.configure(state="disabled")
            self.loaded_file = stamp_key
            observer = getattr(self,"on_observation",None)
            if observer:
                observer(artifact, stamp_key[1])
        except Exception as error:   # the tab must never take the trainer down
            self.clear_frame()
            self.status.set("读取产物失败：%s" % error)

    def update_controls(self):
        for op, _label, predicate, phase in ACTIONS:
            enabled = False
            if self.pending is None and self.revision is not None:
                if predicate and predicate in self.legal:
                    enabled = self.legal[predicate] is True
                elif phase is not None:
                    enabled = (not predicate and self.phase == phase)
                if op == "skip":
                    state = (self.artifact or {}).get("state") or {}
                    enabled = enabled and self.phase in (1, 5) and state.get("CurrentBlindType") in (0, 1)
            self.buttons[op].state(["!disabled"] if enabled else ["disabled"])

        self.hand_choice["values"] = [f"{card['card']} · {(card.get('id') or '')[:8]}" for card in self.hand]
        self.cell_choice["values"] = [f"({x},{y})" for x, y in self.cells]
        idle = self.pending is None and self.revision is not None
        has_choice = self.hand_choice.current() >= 0
        self.place_button.state(["!disabled"] if idle and has_choice and self.cells else ["disabled"])
        selected = [card for card in self.hand if card.get("selected")]
        can_discard = self.legal.get("CanDiscardHandCards")
        self.discard_button.state(
            ["!disabled"] if idle and selected and self.phase == 2 and can_discard is True else ["disabled"])
        self.play_button.state(
            ["!disabled"] if idle and selected and self.phase == 2 else ["disabled"])
        self.toggle_button.state(["!disabled"] if idle and has_choice else ["disabled"])
        offers = self.shop.get("offers") or []
        self.offer_choice["values"] = [f"{o['card']} · {o['price']}金 · {(o['id'] or '')[:8]}"
                                       for o in offers]
        cost = self.shop.get("reroll_cost")
        generation = self.shop.get("generation")
        shop_phase = self.phase == 4
        chosen_offer = self.offer_choice.current() >= 0
        self.buy_button.state(
            ["!disabled"] if idle and shop_phase and chosen_offer else ["disabled"])
        self.buy_slot_button.state(
            ["!disabled"] if idle and shop_phase and chosen_offer else ["disabled"])
        self.reroll_button.state(
            ["!disabled"] if idle and shop_phase and generation and isinstance(cost, int) and cost >= 0
            else ["disabled"])
        self.shop_note.set(f"刷新费用 {cost}" if shop_phase and isinstance(cost, int) else "")
        packs = self.shop.get("packs") or []
        coupons = self.shop.get("coupon_rows") or []
        self.pack_choice["values"] = [f"{p.get('content') or '?'} · {p.get('price')}金" for p in packs]
        self.coupon_choice["values"] = [f"{c.get('content') or '?'} · {c.get('price')}金" for c in coupons]
        self.buy_pack_button.state(
            ["!disabled"] if idle and shop_phase and self.pack_choice.current() >= 0 else ["disabled"])
        self.buy_coupon_button.state(
            ["!disabled"] if idle and shop_phase and self.coupon_choice.current() >= 0 else ["disabled"])
        pack_cards = (self.shop.get("pack") or {}).get("cards") or []
        self.pack_card_choice["values"] = [
            f"[{card['index']}] {card['card']}" + (f"（{card['name']}）" if card.get("name") else "")
            + f" · {scene_view.pack_effect_text(card, compact=True)} · {(card.get('id') or '?')[:8]}"
            for card in pack_cards]
        in_pack = bool(self.legal.get("IsPendingPackSelection"))
        pack_state = self.shop.get("pack") or {}
        pack_pending = bool(pack_state.get("config"))
        self.open_pack_button.state(
            ["!disabled"] if idle and pack_pending else ["disabled"])
        self.pack_select_button.state(
            ["!disabled"] if idle and in_pack and self.pack_card_choice.current() >= 0 else ["disabled"])
        self.pack_confirm_button.state(
            ["!disabled"] if idle and in_pack and self.pack_card_choice.current() >= 0 else ["disabled"])
        self.pack_skip_button.state(["!disabled"] if idle and in_pack else ["disabled"])
        self.pack_take_button.state(
            ["!disabled"] if idle and in_pack and pack_state.get("config") == "PackJokerStandard"
            and pack_state.get("id") and pack_state.get("picks") == 1
            and 0 <= self.pack_card_choice.current() < len(pack_cards)
            and pack_cards[self.pack_card_choice.current()].get("id") else ["disabled"])
        self.click_button.state(["!disabled"] if idle else ["disabled"])
        self.click_nth_button.state(["!disabled"] if idle else ["disabled"])
        self.select_button.state(["!disabled"] if idle and has_choice else ["disabled"])
        self.deselect_button.state(["!disabled"] if idle and has_choice else ["disabled"])

    def focus_game(self):
        """Bring the game window forward; a background game does not tick.

        Plugin callbacks run on the game's update loop, so a request written
        while the game is behind the trainer waits until the game is focused
        again and then arrives already expired.
        """
        try:
            pid = int(str(Path(self.channel).name).split("-", 1)[0])
        except (ValueError, AttributeError):
            return
        try:
            focus_game_client(pid)
        except Exception:
            pass

    def start_read(self):
        if self.reading or self.pending is not None or self.other_busy():
            return
        folder = self.hand_dir()
        if folder is None:
            self.status.set("没有绑定宿主。")
            return
        self.reading = True
        self.read_button.state(["disabled"])
        self.status.set("正在读取当前局面…")
        self.focus_game()

        def work():
            try:
                read_candidate_ids(self.channel, Event())
                message = "读取完成"
            except Exception as error:
                message = "读取失败：%s" % error
            self.after(0, lambda: self.finish_read(message))

        Thread(target=work, daemon=True).start()

    def finish_read(self, message):
        self.reading = False
        self.read_button.state(["!disabled"])
        self.status.set(message)
        self.after(150, self.refresh)

    def submit(self, op, arguments):
        folder = self.hand_dir()
        if folder is None or self.revision is None or self.pending or self.reading or self.other_busy():
            return
        ticket = uuid4().hex
        revision = self.revision
        try:
            path = scene_view.newest_artifact(Path(self.channel))
            if path is None or (path, path.stat().st_mtime_ns) != self.loaded_file:
                self.refresh()
                self.status.set("局面已变化，请按新局面重新选择动作。")
                return
            action = action_request({"identity":{"revision":revision,"host":Path(self.channel).name}}, op, *arguments)
            self.focus_game()
            write_request(folder, ticket, action)
        except (OSError, ValueError) as error:
            self.status.set(f"写入动作请求失败：{error}")
            return
        self.pending = {"op": op, "status": folder / f"{ticket}.action.status",
                        "receipt": folder / f"{ticket}.action.json",
                        "arguments": arguments, "ticket": ticket,
                        "deadline": time.monotonic() + (15.0 if op == "pack_take" else 8.0)}
        self.status.set(f"已提交 {op}（修订 {revision}），等待回执…")
        self.update_controls()
        self.after(250, self.poll)

    def send(self, op):
        self.submit(op, [])

    def send_discard(self):
        selected = [card["id"] for card in self.hand if card.get("selected")]
        if not selected:
            self.status.set("先选中要换掉的牌（用「选中本张」），再刷新本页。")
            return
        self.submit("discard", selected)

    def send_play(self):
        selected = [card["id"] for card in self.hand if card.get("selected")]
        if not selected:
            self.status.set("先选中要打出的牌（用「选中本张」）。")
            return
        self.submit("play", selected)

    def send_buy(self):
        offers = self.shop.get("offers") or []
        if self.offer_choice.current() < 0 or self.offer_choice.current() >= len(offers):
            self.status.set("先选一个货位。")
            return
        offer = offers[self.offer_choice.current()]
        if (not offer.get("id") or offer.get("price") is None
                or not offer.get("name_id")):
            self.status.set("这一行缺少实例、FName 索引或价格，无法购买。")
            return
        self.submit("buy_card", [offer["id"], offer["name_id"], offer.get("number") or 0,
                                 offer["price"]])

    def send_buy_slot(self):
        if self.offer_choice.current() < 0:
            self.status.set("先选一个货位。")
            return
        self.submit("buy_slot", [self.offer_choice.current()])

    def send_click_text(self):
        needle = self.click_text_var.get().strip()
        if not needle:
            self.status.set("先输入要点击的控件文字。")
            return
        self.submit("click_text", [needle])

    def send_click_nth(self):
        needle = self.click_text_var.get().strip()
        if not needle:
            self.status.set("先输入匹配文字或控件名（例如 Select、选择）。")
            return
        try:
            index = int(self.click_nth_var.get().strip())
        except ValueError:
            self.status.set("序号要填整数（0 起）。")
            return
        self.submit("click_nth", [needle, index])

    def send_open_pack(self):
        self.submit("click_nth", ["Button_OpenPack", 0])

    def send_pack_pick(self):
        cards = (self.shop.get("pack") or {}).get("cards") or []
        if self.pack_card_choice.current() < 0 or self.pack_card_choice.current() >= len(cards):
            self.status.set("先选一张包内卡。")
            return
        card = cards[self.pack_card_choice.current()]
        if not card.get("id"):
            self.status.set("这张包内卡没有实例 ID，无法选中。")
            return
        self.submit("select", [card["id"]])

    def send_pack_confirm(self):
        cards = (self.shop.get("pack") or {}).get("cards") or []
        if self.pack_card_choice.current() < 0 or self.pack_card_choice.current() >= len(cards):
            self.status.set("先选一张包内卡。")
            return
        self.submit("click_nth", ["Button_Confirm", 0])

    def send_pack_skip(self):
        # The skip control is a widget, not a component method.
        self.submit("click_nth", ["Button_PhantomSkip", 0])

    def send_pack_take(self):
        if self.pending or self.reading or self.other_busy() or not self.artifact:
            return
        choice = self.pack_card_choice.current()
        pack = self.shop.get("pack") or {}
        cards = pack.get("cards") or []
        if (pack.get("config") != "PackJokerStandard" or not pack.get("id")
                or not 0 <= choice < len(cards) or not cards[choice].get("id") or not cards[choice].get("card")):
            self.status.set("请先在标准双选卡包中选择有实例 ID 的牌。")
            return
        import n10_run
        initial = n10_run.policy_view(self.artifact, self.tables, False)["identity"]
        channel, tables, stop = Path(self.channel), self.tables, self.pack_stop
        pack_id, uid, card_id = pack["id"], cards[choice]["id"], cards[choice]["card"]
        result = Queue()
        self.pending = {"op": "manual_pack_take"}
        self.update_controls()
        self.status.set(f"正在核对卡包及 {card_id}（{uid[:8]}）的实例ID…")
        self.focus_game()

        def work():
            try:
                message = take_named_pack_card(channel, tables, stop, initial, pack_id, uid, card_id)
            except Exception as error:
                message = str(error)
            result.put(message)

        def poll_result():
            try:
                message = result.get_nowait()
            except Empty:
                self.after(150, poll_result)
                return
            self.pending = None
            self.refresh()
            self.update_controls()
            self.status.set(message)

        Thread(target=work, daemon=True).start()
        self.after(150, poll_result)

    def send_buy_pack(self):
        packs = self.shop.get("packs") or []
        if self.pack_choice.current() < 0 or self.pack_choice.current() >= len(packs):
            self.status.set("先选一个卡包。")
            return
        self.submit("buy_pack", [self.pack_choice.current()])

    def send_buy_coupon(self):
        coupons = self.shop.get("coupon_rows") or []
        if self.coupon_choice.current() < 0 or self.coupon_choice.current() >= len(coupons):
            self.status.set("先选一个券。")
            return
        self.submit("buy_coupon", [self.coupon_choice.current()])

    def send_reroll(self):
        generation = self.shop.get("generation")
        cost = self.shop.get("reroll_cost")
        if not generation or not isinstance(cost, int) or cost < 0:
            self.status.set("缺少货架代次或刷新费用，无法刷新。")
            return
        self.submit("reroll", [generation, cost])

    def send_toggle(self):
        if self.hand_choice.current() < 0:
            self.status.set("先在上面的手牌下拉里选一张。")
            return
        card = self.hand[self.hand_choice.current()]
        index = card.get("index")
        if index is None:
            self.status.set("这一帧没有数组下标，无法按槽切换。")
            return
        self.submit("toggle", [index])

    def send_select(self, selected):
        if self.hand_choice.current() < 0:
            self.status.set("先在上面的手牌下拉里选一张。")
            return
        card = self.hand[self.hand_choice.current()]
        self.submit("select" if selected else "deselect", [card["id"]])

    def send_place(self):
        if self.hand_choice.current() < 0 or self.cell_choice.current() < 0:
            self.status.set("先选一张手牌和一个空格。")
            return
        card = self.hand[self.hand_choice.current()]
        x, y = self.cells[self.cell_choice.current()]
        self.submit("place", [card["id"], x, y, 1 if self.rotate.get() else 0])

    def poll(self):
        if self.pending is None:
            return
        pending = self.pending
        if not pending["status"].is_file():
            # A request the collector never answered must not lock the panel:
            # without this, one lost reply greys every button out for good.
            if time.monotonic() > pending.get("deadline", 0):
                self.pending = None
                self.status.set(f"{pending['op']} 没有回执（采集器可能未运行或已重载），已解锁按钮。")
                self.update_controls()
                return
            self.after(250, self.poll)
            return
        try:
            receipt = json.loads(pending["receipt"].read_text(encoding="utf-8"))
            if (receipt.get("ticket") != pending["ticket"] or receipt.get("host") != Path(self.channel).name
                    or receipt.get("op") != pending["op"] or receipt.get("source") != "research.balatro-hand"):
                raise ValueError("回执来源、宿主、票号或动作不匹配")
        except Exception as error:
            self.status.set(f"{pending['op']} 回执不可读：{error}")
            self.pending = None
            self.after(600, self.refresh)
            return
        state = receipt.get("status")
        if state == "revision_mismatch":
            self.pending = None
            self.clear_frame()
            self.status.set("修订已变化，正在重读局面。请按新局面重新选择。")
            self.after(200, self.start_read)
            return
        self.status.set(f"{pending['op']} · 宿主回执 {state} · 修订 {receipt.get('before_revision')} → "
                        f"{receipt.get('after_revision')}")
        self.pending = None
        self.update_controls()
        if state in ("confirmed", "sent", "submitted", "click_sent", "pack_done") and not self.reading:
            self.after(400, self.start_read)
        else:
            self.after(600, self.refresh)
