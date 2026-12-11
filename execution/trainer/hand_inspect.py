"""Host-bound, ticketed hand observations and single-button verification."""
from datetime import datetime
from hashlib import sha256
import json
import re
from pathlib import Path
import subprocess
import time
from uuid import uuid4

from auto_play import read_frame
from game_knowledge import identity
from native_samples import HostFeed, journal, samples
from result_screen import visible_client
from trainer_core import queue_request, write_json
from visual_actions import readers
from runtime_paths import ANOMALY_ROOT

ROLES = {"play_selected":"出牌", "discard":"换牌", "settle":"结算"}


def validate(frame, host, ticket, started, now, *, source="owned_activity", ids_only=False):
    if (not isinstance(frame,dict) or frame.get("schema") != 1 or frame.get("source") != source or frame.get("ticket") != ticket
            or frame.get("host") != host or type(frame.get("at_ms")) != int
            or not started <= frame["at_ms"] <= now):
        raise ValueError("组件回执的来源、宿主、票号或采样时间不符")
    if frame.get("status") != "ok":
        raise ValueError("组件尚未确认当前玩家与局面 · " + str(frame.get("status")))
    if ids_only:
        if frame.get("scope") != "hand_ids" or frame.get("owner_match") is not True:
            raise ValueError("读取端未回报 GetHTPlayerState 与 GetOwner 的比对结果")
        keys = ("revision",)
    else:
        if frame.get("scope") == "hand_ids" or not isinstance(frame.get("session"),str) or not frame["session"]:
            raise ValueError("组件未给出可核对动作的完整局面")
        keys = ("revision","phase","ante","floor","plays","discards","score")
    for key in keys:
        if type(frame.get(key)) != int or frame[key] < 0:
            raise ValueError("组件字段缺失或无效 · " + key)
    if frame.get("hand") is None:
        raise ValueError("该修订没有手牌分区")
    if not isinstance(frame["hand"],list):
        raise ValueError("手牌列表格式错误")
    ids=set()
    for card in frame["hand"]:
        if not isinstance(card,dict) or not all(isinstance(card.get(k),str) and card[k] for k in ("id","card")):
            raise ValueError("有手牌缺少牌种或实例 ID")
        if card["id"] in ids:raise ValueError("组件返回了重复的手牌实例 ID")
        ids.add(card["id"])
    if ids_only:
        return frame
    selected=frame.get("selected")
    if not isinstance(selected,list):raise ValueError("选中列表格式错误")
    if not all(isinstance(i,str) and i in ids for i in selected) or len(set(selected))!=len(selected):
        raise ValueError("选中列表与同帧手牌不符")
    return frame


def _component_from_cache(channel):
    """Read the component index/serial the collector remembers for this session."""
    try:
        parts = (channel / "hand" / "component.txt").read_text(encoding="ascii").split()
        index, serial = int(parts[0]), int(parts[1])
    except (OSError, ValueError, IndexError):
        return None
    if not (0 < index < 2**32 and 0 < serial < 2**32):
        return None
    return index, serial


def _component_from_cli(channel, stop):
    """Enumerate the component with Anomaly Tools when that optional pack exists."""
    tool = Path(ANOMALY_ROOT) / "Tools/anomaly-cli.exe"
    if not tool.is_file():
        return None
    pid, created = channel.name.split("-", 1)
    if not pid.isdecimal() or not created.isdecimal():
        raise ValueError("游戏宿主标识无效")
    name = "HTBalatroLikeComponent"
    cursor, matches = 0, []
    deadline = time.monotonic() + 20
    while True:
        if stop.is_set():
            raise InterruptedError("已停止核对")
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("候选组件目录查询超时")
        try:
            raw = subprocess.run(
                [str(tool), "--pid", pid, "ue", "objects", name, "192", str(cursor)],
                capture_output=True, check=True, timeout=min(8, remaining),
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except FileNotFoundError:
            return None
        page = json.loads(raw.stdout)
        if page.get("ok") is not True or not isinstance(page.get("objects"), list):
            raise ValueError("宿主没有返回对象目录")
        for obj in page["objects"]:
            if obj.get("class") == name and obj.get("name") and not obj["name"].startswith("Default__"):
                matches.append((obj.get("index"), obj.get("serial")))
        if page.get("complete") is True:
            break
        nxt = page.get("nextCursor")
        if type(nxt) is not int or nxt <= cursor:
            raise ValueError("候选组件目录分页不完整")
        cursor = nxt
    if len(matches) != 1:
        raise ValueError(f"当前有 {len(matches)} 个候选组件，无法唯一定位")
    index, serial = matches[0]
    if type(index) is not int or not 0 <= index < 2**32 or type(serial) is not int or not 0 < serial < 2**32:
        raise ValueError("候选组件缺少有效的目录序号")
    return index, serial


def _warm_component(channel, stop, *, forget=False, timeout=15.0):
    """Ask the collector to locate and cache the current component."""
    if stop.is_set():
        raise InterruptedError("已停止核对")
    folder = channel / "hand"
    if not folder.is_dir():
        return False
    if forget:
        (folder / "component.txt").unlink(missing_ok=True)
    ticket = uuid4().hex
    request = folder / f"action.request.{ticket}"
    temporary = folder / f".component-{ticket}.tmp"
    receipt = folder / f"{ticket}.action.json"
    try:
        # Older collectors discover before checking the revision and reject
        # this negative revision without executing an action.
        temporary.write_text(f"{ticket} find_component -1\n", encoding="ascii")
        temporary.rename(request)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if stop.is_set():
                raise InterruptedError("已停止核对")
            if receipt.is_file():
                return True
            stop.wait(.15)
        return False
    except InterruptedError:
        raise
    except OSError:
        return False
    finally:
        temporary.unlink(missing_ok=True)
        request.unlink(missing_ok=True)
        receipt.unlink(missing_ok=True)
        (folder / f"{ticket}.action.status").unlink(missing_ok=True)


def _component_from_warm(channel, stop, *, forget=False):
    if not _warm_component(channel, stop, forget=forget):
        return None
    return _component_from_cache(channel)


def candidate_reference(channel, stop, *, stale=None):
    """Resolve the one live component without requiring Anomaly Tools."""
    cached = _component_from_cache(channel)
    if cached and cached != stale:
        return cached
    cli_issue = None
    try:
        found = _component_from_cli(channel, stop)
    except InterruptedError:
        raise
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        cli_issue = str(error)
        found = None
    if found and found != stale:
        return found
    cached = _component_from_warm(channel, stop, forget=stale is not None)
    if cached and cached != stale:
        return cached
    message = (
        "手牌采集插件还没有记录当前牌局组件。请确认 Balatro 手牌采集已启用并进入过牌局；"
        "如果仍未取得，可把 Anomaly 的 tools 包解压到 Runtime 根目录后重试。")
    if cli_issue:
        message += " 组件目录查询：" + cli_issue
    raise ValueError(message)


def host_request(channel, stop, op, selector=None, ticket=None, *, fixture_candidate=False):
    ticket=ticket or uuid4().hex
    queue_request(channel,ticket,op,selector)
    deadline=time.monotonic()+7.0
    path=channel/(ticket+".json")
    while not path.is_file() and time.monotonic()<deadline:
        if op in ("scan","player_probe","candidate_hand") and stop.is_set():raise InterruptedError("已停止核对")
        time.sleep(.06)
    if not path.is_file():
        if op=="candidate_hand":raise TimeoutError(f"游戏线程未返回候选手牌回执 · 票号 {ticket}")
        raise TimeoutError("宿主没有返回本地玩家回执" if op=="player_probe" else "宿主没有返回控件回执")
    receipt=json.loads(path.read_bytes())
    source = {"player_probe":"anomaly.nte.player", "candidate_hand":"black_feather.candidate_hand"}.get(op,"anomaly.nte.ui-buttons")
    if fixture_candidate and op=="candidate_hand":
        source="fixture.candidate_hand"
    if (receipt.get("ticket")!=ticket or receipt.get("op")!=op
            or receipt.get("source")!=source):
        raise ValueError("控件回执的来源、票号或动作不符")
    return receipt


def _candidate_reply(channel, stop, candidate, *, required=False):
    try:
        reply = host_request(channel, stop, "candidate_hand", selector=candidate)
    except TimeoutError:
        if required:
            raise
        return None
    if reply.get("status") in {"candidate_changed", "stale_object_serial", "object_identity_changed",
                               "object_index_out_of_range", "collector_timeout"}:
        return None
    return validate_candidate_reply(reply, channel, candidate)


def read_candidate_ids(channel, stop, *, candidate=None):
    if stop.is_set():
        raise InterruptedError("已停止核对")
    if candidate is not None:
        reply = _candidate_reply(channel, stop, candidate)
        if reply is not None:
            return reply
    # A successful action pins the component only for its own follow-up observation.
    # Rediscover it when that read fails, without repeating the action.
    candidate = candidate_reference(channel, stop)
    reply = _candidate_reply(channel, stop, candidate)
    if reply is not None:
        return reply
    candidate = candidate_reference(channel, stop, stale=candidate)
    reply = _candidate_reply(channel, stop, candidate, required=True)
    if reply is None:
        raise ValueError("候选组件已变化，请在牌局中重新读取")
    return reply


def _hand_frame(artifact, channel, ticket, source):
    """Shape one collector artifact like the frame this tab has always shown."""
    state = artifact.get("state") or {}
    rows = artifact.get("hand")
    if not isinstance(rows, list):
        raise ValueError("手牌产物缺少手牌数组")
    hand, selected = [], []
    for row in rows:
        if (not isinstance(row, dict) or not isinstance(row.get("id"), str)
                or not isinstance(row.get("card"), str)):
            raise ValueError("手牌产物包含无效的实例或牌种")
        hand.append({"id": row["id"], "card": row["card"]})
        if row.get("bIsSelected") is True:
            selected.append(row["id"])
    return dict(schema=1, source=source, ticket=ticket, host=channel.name,
                at_ms=time.time_ns() // 1000000, status="ok",
                session=str(state.get("SessionID") or channel.name),
                revision=state.get("revision"), phase=state.get("CurrentPhase"),
                ante=state.get("CurrentAct") if type(state.get("CurrentAct")) is int else 0,
                floor=state.get("CurrentFloor"), plays=state.get("PlaysLeft"),
                discards=state.get("DiscardsLeft"), score=state.get("TotalScore"),
                hand=hand, selected=selected)


def snapshot(channel, stop, *, source="owned_activity"):
    """Read the current hand through the same collector that serves live play.

    The old hand-inspect inbox had no writer in either plugin, so every read
    timed out even though both plugins were running. The collector already
    publishes the ordered instance IDs; reuse that artifact.
    """
    reply = read_candidate_ids(channel, stop)
    ticket = reply.get("ticket")
    path = channel / "hand" / (str(ticket) + ".json")
    try:
        artifact = json.loads(path.read_bytes())
    except (OSError, ValueError) as error:
        raise ValueError("手牌产物不可读 · " + str(error))
    if (not isinstance(artifact, dict) or artifact.get("source") != "research.balatro-hand"
            or artifact.get("ticket") != ticket or artifact.get("host") != channel.name):
        raise ValueError("手牌产物与本次票号或宿主不符")
    frame = _hand_frame(artifact, channel, ticket, source)
    return validate(frame, channel.name, ticket, 0, time.time_ns() // 1000000, source=source)


def merge_reflection(reply, channel, candidate):
    """把黑羽回执与采集器自己的产物合并。

    回执只说产物在哪里；下面每一行、每个序号都对着同一次票号交换里采集器写下的
    文件核对，产物自身再带 GObjects 地址、对象数与字段偏移。
    """
    name = reply.get("hand_file")
    if not isinstance(name, str) or not re.fullmatch(r"[0-9a-f]{32}\.json", name):
        raise ValueError("反射回执缺少有效的产物文件名")
    path = channel / "hand" / name
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise ValueError("反射采集产物不可读 · " + str(error))
    if (not isinstance(document, dict) or document.get("source") != "research.balatro-hand"
            or document.get("ticket") != reply.get("ticket")
            or document.get("host") != reply.get("host")
            or (document.get("candidate_index"), document.get("candidate_serial")) != candidate):
        raise ValueError("反射采集产物与本次票号或候选组件不符")
    if document.get("read_state") != reply.get("read_state"):
        raise ValueError("反射回执与产物的读取状态不一致")
    cards = document.get("hand")
    if not isinstance(cards, list):
        raise ValueError("反射采集产物缺少手牌数组")
    seen = set()
    for index, card in enumerate(cards):
        if (not isinstance(card, dict) or not isinstance(card.get("card"), str) or not card["card"]
                or not isinstance(card.get("id"), str) or not re.fullmatch(r"[0-9A-Fa-f]{32}", card["id"])
                or int(card["id"], 16) == 0 or card.get("array_index") != index):
            raise ValueError("反射采集产物的第 %d 行缺少顺序、实例或牌种" % (index + 1))
        if card["id"].lower() in seen:
            raise ValueError("反射采集产物包含重复的卡实例 ID")
        seen.add(card["id"].lower())
    if bool(cards) != (reply.get("read_state") == "success"):
        raise ValueError("反射回执的元素数与读取状态不一致")
    merged = dict(reply)
    merged["hand"] = cards
    merged["collector"] = {
        "gobjects": document.get("gobjects"),
        "object_count": document.get("object_count"),
        "property": document.get("hand_property"),
        "at_ms": document.get("at_ms"),
        "game_tick": document.get("game_tick"),
    }
    return merged


def validate_candidate_reply(reply, channel, candidate):
    status = reply.get("status")
    state = reply.get("read_state")
    method = reply.get("read_method", "getter")
    if status not in ("ok","empty_hand"):
        reason = {
            "typed_hand_reader_unavailable":"游戏线程已核对候选组件。当前加载的黑羽没有绑定手牌数组读取端，GetHandCards 未执行",
            "candidate_changed":"候选组件的对象标识已变化",
            "object_catalog_unavailable":"游戏线程没有取得对象目录服务",
            "outside_game_thread":"宿主回调没有进入游戏线程",
            "getter_call_failed":"已尝试调用 GetHandCards，调用失败",
            "hand_parse_failed":"GetHandCards 已返回，解析手牌时失败",
            "invalid_card_ids":"GetHandCards 已返回，实例或配置 ID 解析失败",
            "invalid_card_attributes":"GetHandCards 已返回，动态属性解析失败",
            "activity_class_unavailable":"当前引擎未找到活动组件类",
            "hand_property_schema_mismatch":"当前组件的 HandCards 或其元素字段与读取声明不符",
            "invalid_property_count":"HandCards 返回的元素数无效",
            "invalid_property_ids":"HandCards 中出现无效或重复的卡实例，或缺少配置名",
            "collector_timeout":"手牌采集器未在期限内回执，本次没有读到任何字段",
            "registry_not_opened":"采集器尚未定位对象表",
            "registry_unreadable":"对象表头字段不可读，当前构建的布局声明可能不匹配",
            "registry_inconsistent":"对象表头字段互相矛盾，拒绝继续读取",
            "registry_chunks_missing":"对象表的分块数少于元素数所需",
            "gobjects_signature_unresolved":"签名服务没有在 HTGame.exe 中唯一匹配到对象表指令",
            "gobjects_unreadable":"对象表指令的相对位移不可读",
            "signature_service_unavailable":"采集器没有取得签名服务",
            "object_index_out_of_range":"候选组件索引已超出对象表当前范围",
            "stale_object_serial":"候选组件的对象序号已变化",
            "object_identity_changed":"对象槽内的 InternalIndex 与请求索引不符",
            "hand_property_missing":"组件类沿自身与父类属性链都未找到 HandCards",
            "hand_not_array":"HandCards 不是数组属性",
            "hand_element_not_struct":"HandCards 的元素不是结构体数组",
            "hand_element_struct_unreadable":"HandCards 的元素结构不可读",
        }.get(status, str(status))
        raise ValueError(f"{reason} · 票号 {reply['ticket']}")
    if (reply.get("host") != channel.name or (reply.get("candidate_index"), reply.get("candidate_serial")) != candidate
            or not all(reply.get(k) is True for k in ("game_thread","candidate_matched"))):
        raise ValueError("回执未确认本次游戏线程或候选组件")
    if method == "component_property":
        if reply.get("property_read") is not True or reply.get("getter_called") is not False:
            raise ValueError("回执未确认本次 HandCards 属性读取")
    elif method == "reflection_property":
        if reply.get("property_read") is not True or reply.get("getter_called") is not False:
            raise ValueError("回执未确认本次反射字段读取")
        return merge_reflection(reply, channel, candidate)
    elif method != "getter" or reply.get("getter_called") is not True:
        raise ValueError("回执未确认本次手牌读取来源")
    cards = reply.get("hand")
    if not isinstance(cards, list) or any(not isinstance(c, dict)
            or not all(isinstance(c.get(k), str) and c[k] for k in ("id","card")) for c in cards):
        raise ValueError("手牌返回值缺少 InstanceID 或 CardID")
    if len({c["id"] for c in cards}) != len(cards):
        raise ValueError("手牌返回值包含重复 InstanceID")
    if method == "component_property" or state is not None or status=="empty_hand":
        if (state, status) != (("success","ok") if cards else ("empty","empty_hand")):
            raise ValueError("手牌读取状态与返回数组不一致")
        if method == "component_property":
            for index, row in enumerate(cards):
                if type(row.get("array_index")) is not int or row["array_index"] != index:
                    raise ValueError("手牌原始数组下标不连续")
                if not re.fullmatch(r"[0-9A-Fa-f]{32}",row["id"]) or int(row["id"],16)==0:
                    raise ValueError("字段回执缺少有效的卡实例 GUID")
            if len({row["id"].lower() for row in cards}) != len(cards):
                raise ValueError("字段回执包含重复的卡实例 GUID")
            return reply
        for c in cards:
            effects = c.get("AttachEffects")
            if (type(c.get("bIsSelected")) is not bool or type(c.get("ShopFinalPrice")) is not int
                    or not isinstance(effects,list) or not all(isinstance(e,str) and e for e in effects)):
                raise ValueError("手牌动态字段解析失败")
    return reply


def read_verified_ids(channel, stop):
    """Instance IDs already verified against the live component by the collector."""
    return read_candidate_ids(channel, stop)


def scan(channel, stop):
    receipt=host_request(channel,stop,"scan")
    if receipt.get("status")!="catalog_saved":raise ValueError("控件目录未取得 · "+str(receipt.get("status")))
    path=channel/(receipt["ticket"]+".catalog.json")
    cat=json.loads(path.read_bytes())
    return inspect_catalog(cat)


def inspect_catalog(cat):
    if cat.get("source")!="anomaly.nte.ui-buttons" or not cat.get("frame"):
        raise ValueError("控件目录来源或帧标识无效")
    state=read_frame(cat)
    scene=any("balatrolikesceneform" in b.get("window","").lower() for b in state["active"])
    slots = [dict(widget=c["widget"], name=c["name"]) for c in state["cards"]]
    return dict(frame=cat["frame"],hand=len(slots),slots=slots,scene=scene,paused=state["paused"] or state["result_visible"],
                buttons={op:[{k:b.get(k) for k in ("key","name","text","window","owner")} for b in state["buttons"][op]]
                         for op in ROLES})


def compare(before, after):
    def result(kind, reason):
        return {"effect":kind,"reason":reason}
    if any(before[k]!=after[k] for k in ("host","session","ante","floor")):
        return result(None,"宿主、本局或关卡已切换")
    if after["revision"]!=before["revision"]+1:
        return result(None,"没有相邻的两个局面修订")
    old={c["id"]:c["card"] for c in before["hand"]}
    new={c["id"]:c["card"] for c in after["hand"]}
    if any(old[k]!=new[k] for k in old.keys() & new.keys()):
        return result(None,"保留实例的牌种冲突")
    removed=set(old)-set(new)
    added=set(new)-set(old)
    plays=before["plays"]-after["plays"]
    discards=before["discards"]-after["discards"]
    score=after["score"]-before["score"]
    if plays==1 and discards==0 and score>=0:
        return result("settle",f"结算 {before['plays']} → {after['plays']}，记账分 {before['score']} → {after['score']}")
    if (before["phase"]==after["phase"]==2 and plays==0 and score==0 and len(before["selected"])==1
            and removed==set(before["selected"])):
        if discards==1:
            return result("discard",f"选定实例离手，换牌 {before['discards']} → {after['discards']}，新增 {len(added)} 张")
        if discards==0 and not added:
            return result("play_selected","仅选定实例离手，换牌次数和结算次数均未变化")
    return result(None,"手牌、剩余次数和已记账分数不足以区分动作")


def same_hand(a,b):
    return all(a[k]==b[k] for k in ("host","session","revision","ante","floor","phase","hand","selected",
                                      "plays","discards","score"))


def check_page(state,catalog):
    if state["phase"]!=2 or not catalog["scene"] or catalog["paused"] or catalog["hand"]!=len(state["hand"]):
        raise ValueError("当前活动控件与组件快照未对齐到同一手牌页")


def live_read(channel,stop,*,source="owned_activity"):
    catalog=scan(channel,stop)
    state=snapshot(channel,stop,source=source)
    check_page(state,catalog)
    return state,catalog


def screen_names(image, count):
    _, _, read_hand = readers()
    view = read_hand(image, checkpoint={"phase":"Playing"}, captured_at=None,
                     evidence="game_client", hwnd=None, foreground=True)
    names = view.get("hand_slots") or []
    if view.get("hand_view") != "对局候选" or len(names) != count:
        return "画面未核对到相同数量的手牌。"
    labels = [identity(name, "building")["name"] or "未识别" for name in names]
    return "画面牌名候选（从左到右） " + "、".join(labels)


def read_visible_names(channel, stop, count):
    pid = int(channel.name.split("-")[0])
    end = time.monotonic() + 2
    while not stop.is_set():
        image = visible_client(pid)
        if image is not None:
            return screen_names(image, count)
        if time.monotonic() >= end:
            return "未取得前台游戏画面。需要画面牌名时，请在点读取后切回手牌页。"
        stop.wait(.15)
    raise InterruptedError("已停止核对")


def read_for_display(channel,stop,on_catalog=None):
    state=catalog=None
    issues=[]
    try:
        catalog=scan(channel,stop)
        if on_catalog is not None:
            on_catalog(catalog.copy())
    except (OSError,ValueError) as error:
        issues.append(str(error))
    if stop.is_set():raise InterruptedError("已停止核对")
    try:
        state=snapshot(channel,stop)
        if catalog:check_page(state,catalog)
    except (OSError,ValueError) as error:
        issues.append(str(error))
    if (state is None and catalog and catalog.get("scene") and not catalog["paused"]
            and any(slot["name"] is None for slot in catalog.get("slots", []))):
        try:
            catalog["screen_note"] = read_visible_names(channel, stop, catalog["hand"])
        except InterruptedError:
            raise
        except Exception as error:
            # Keep the successful SDK scan if the optional local image reader is unavailable.
            catalog["screen_note"] = "画面读取失败 · " + str(error)
    return state,catalog," ".join(issues)


def run_button(channel, stop, shown, op, *, shown_catalog=None, source="owned_activity"):
    if op not in ROLES:raise ValueError("未知手牌实验")
    feed=HostFeed(journal.DEFAULT_LOGS,int(channel.name.split("-")[0]))
    def competing():
        return any(e["event"]=="request" for e in feed.poll())
    if (channel/"auto-pending.json").exists() or (channel/"bridge-placement-pending.json").exists():
        raise ValueError("该宿主还有一笔训练器动作待核对")
    before,catalog=live_read(channel,stop,source=source)
    if not same_hand(before,shown):raise ValueError("手牌或选中状态已变化，请重新读取后核对")
    buttons=catalog["buttons"][op]
    if len(buttons)!=1:raise ValueError("当前目录没有唯一可用的"+ROLES[op]+"按钮")
    button=buttons[0]
    if shown_catalog and (catalog["frame"]!=shown_catalog["frame"] or buttons!=shown_catalog["buttons"][op]):
        raise ValueError("手牌页控件已变化，请重新读取")
    if op!="settle" and len(before["selected"])!=1:raise ValueError("请在游戏中选中一张牌，然后重新读取")
    if op=="discard" and before["discards"]<1:raise ValueError("本关换牌次数已用完")
    if op=="settle" and before["plays"]<1:raise ValueError("本关结算次数已用完")
    if competing() or stop.is_set():raise ValueError("实验已停止或其他策略正在操作")
    ticket=uuid4().hex
    folder=channel/"hand-inspect"
    revision_key=sha256(json.dumps([before["session"],before["revision"]]).encode()).hexdigest()
    marker=folder/(revision_key+".input")
    row=dict(source=source,host=channel.name,ticket=ticket,button=button,op=op,
             frame=catalog["frame"],before=before,after=None,receipt=None,
             effect=None,reason="已登记，等待控件回执")
    evidence=folder/(ticket+".trial.json")
    try:
        with marker.open("x",encoding="ascii") as claim:claim.write(ticket)
    except FileExistsError:
        raise ValueError("本修订已登记过一次按钮请求，请先核对结果") from None
    try:
        write_json(evidence,row)
        row["receipt"]=host_request(channel,stop,op,(catalog["frame"],button["key"]),ticket)
        receipt=row["receipt"]
        if receipt.get("status")!="ui_click_completed" or receipt.get("invocations")!=1:
            row["reason"]="宿主未确认一次按钮调用 · "+str(receipt.get("status"))
            if receipt.get("invocations")==0 and receipt.get("status") in (
                    "catalog_changed","incomplete_catalog","no_matching_control","ambiguous_control",
                    "click_refused","ui_click_refused"):
                marker.unlink(missing_ok=True)
            return row
        expected_target=button["window"]+"/"+button["name"]+" "+button["text"]
        if receipt.get("target")!=expected_target:
            row["reason"]="回执中的实际控件与所选控件不符"
            return row
        end=time.monotonic()+5
        other=competing()
        while not stop.is_set() and time.monotonic()<end:
            after=snapshot(channel,stop,source=source)
            other=competing() or other
            row["after"]=after
            if other:
                row["reason"]="同时观测到 CityPaver 的请求，无法归因于该按钮"
                return row
            if after["session"]!=before["session"] or after["revision"]!=before["revision"]:
                row.update(compare(before,after))
                return row
            stop.wait(.13)
        row["reason"]="收到一次按钮调用，尚未观测到后续修订"
        return row
    except (OSError,ValueError,RuntimeError) as error:
        row["reason"]=str(error)
        return row
    finally:
        write_json(evidence,row)


def last_logged_hand(channel, log):
    pid,start=map(int,channel.name.split("-"))
    created=(start-116444736000000000)/10000000
    session=None
    events=[]
    with Path(log).open("rb") as f:
        for line in f:
            try:r=json.loads(line)
            except ValueError:continue
            if not isinstance(r,dict) or r.get("pid")!=pid or r.get("plugin_id")!=journal.PLUGIN:continue
            e=journal.parse(line)
            if not e or e["source"]!="citypaver_diagnostic":continue
            try:timestamp=datetime.fromisoformat(e["timestamp"]).timestamp()
            except (TypeError,ValueError,OverflowError,OSError):continue
            if timestamp<created:continue
            if session!=e["session"]:
                events.clear();session=e["session"]
            events.append(e)
    complete=[r for r in samples(events) if r["observation"]["hand_membership_complete"]
              and r["observation"]["phase"]==2 and r["observation"]["hand_count"]>0]
    if not complete:raise ValueError("本次宿主日志里没有完整的非空手牌记录")
    r=max(complete,key=lambda r:r["sequence"])
    return dict(timestamp=r["timestamp"],session=r["session"],revision=r["observation"]["revision"],
                hand=[dict(id=c["id"],card=c["card"]) for c in r["observation"]["reported_hand"]])
