"""Bind pack actions to the currently visible pack in the existing trainer."""
import json
from uuid import uuid4

import n10_run as host
import scene_view
from runtime_paths import visual_helper_ready
from strategy_contract import decision_input
from policy_bridge_state import Unavailable


def bind_phantom_page(view, artifact, catalog, tables):
    """Recognize the two candidate rows without assigning widget order to card IDs."""
    raw, pack = artifact["state"], view["pack"]
    if raw.get("bPendingPhantomPack") is not True:
        return
    rule = tables.rows("DT_CardPacks.json").get(pack["config"], {})
    targets = raw.get("SyncedPhantomPackBuildings")
    cards = decision_input(artifact, tables, use_pack_contents=True)["pack"]["candidates"]
    if (rule.get("AllowCategories") != ["EHTBalatroCardCategory::Phantom"]
            or not host._valid_pack_ids([pack]) or not isinstance(cards, list)
            or not host._valid_pack_ids(cards) or any(c.get("kind") != "幻象" for c in cards)
            or not isinstance(targets, list) or len(targets) != (raw.get("array_counts") or {}).get("SyncedPhantomPackBuildings")):
        return
    left, picks, count = pack.get("picks_left"), rule.get("CardCount"), rule.get("CandidateCount")
    if not all(type(n) is int for n in (left, picks, count)) or not 1 <= left <= picks or len(cards) != count - (picks-left):
        return
    buildings = [{"id": r.get("InstanceID"), "card": r.get("CardID")} for r in targets]
    deck = {r["id"]: r for r in view["board"].get("permanent_deck") or []}
    if buildings and (not host._valid_pack_ids(buildings) or any(not r["card"] or deck.get(r["id"], {}).get("card") != r["card"] for r in buildings)):
        return
    for target in buildings:
        target.update(name=tables.definition(target["card"])["name"], effect_names=deck[target["id"]].get("effect_names"))
    rows = [c for c in catalog["controls"] if c.get("owner") == "ShopChooseCard" and c.get("key")
            and c.get("window", "").startswith("BPUI_BalatroLikeShopMain_C_") and not c.get("land")]
    active = [c for c in rows if c.get("category") == 1 and not c.get("reasons")]
    items = [c for c in active if c["name"].startswith("BPUI_BalatroLikePhantomCandidateItem_Hover_C_")]
    buttons = [c for c in active if c["name"] == "Button_PhantomSkip"]
    confirm = [c for c in rows if c["name"] == "Button_Confirm"]
    if (len(items) != len(cards) + len(buildings) or len({c["key"] for c in items}) != len(items)
            or len(buttons) != 1 or len(confirm) != 1 or len({c["window"] for c in rows}) != 1
            or any(c["name"] == "Button_OpenPack" for c in active)):
        return
    candidate_names = {c["name"] for c in items}
    faces = [c["owner"] for c in catalog["controls"] if c.get("window") == buttons[0]["window"]
             and c.get("name") == "HandCardFace" and c.get("owner") in candidate_names]
    if len(candidate_names) != len(items) or len(faces) != len(set(faces)) or len(faces) != len(buildings):
        return
    pack.update(open=True, candidates=cards, phantom_buildings=buildings, selection_route="phantom_page",
                confirm_enabled=confirm[0] in active, skip_button=buttons[0]["key"])
    if not pack["confirm_enabled"] and all(c.get("selected") is False for c in cards) and "pack_skip" not in view["capabilities"]:
        view["capabilities"].append("pack_skip")


def bind_pack(view, artifact, catalog, tables):
    pack = view["pack"]
    if not pack.get("pending") or not pack.get("id"):
        return
    if catalog.get("source") != "anomaly.nte.ui-buttons" or not catalog.get("frame"):
        return
    if (artifact.get("state") or {}).get("bPendingPhantomPack") is True:
        bind_phantom_page(view, artifact, catalog, tables)
        return
    controls = host.pack_controls(catalog)
    items = controls["items"]
    closed = controls["opener"] and not controls["choices"]
    if not closed and (not items or controls["opener"] or len(items) != len(controls["choices"])
                       or len({b["key"] for b in items}) != len(items) or len({b["window"] for b in items}) != 1):
        return
    configs = tables.rows("DT_CardPacks.json")
    rule = configs.get(pack.get("config"), {})
    source = rule.get("Source", "").split("::")[-1]
    if source == "ThemeBox":
        raw = artifact.get("state") or {}
        choices = raw.get("PendingPackChoices")
        if (isinstance(choices, list) and len(choices) == rule.get("CandidateCount")
                and (closed or len(choices) == len(items))
                and (raw.get("array_counts") or {}).get("PendingPackChoices") == len(choices)
                and raw.get("PendingPackID") == pack["id"] and raw.get("PendingPackConfigID") == pack["config"]
                and host._valid_pack_ids([pack]) and all(isinstance(c, dict) for c in choices)
                and host._valid_pack_ids([{"id": c.get("ChoiceID")} for c in choices])
                and all(c.get("PackID") in rule.get("ThemePackIDs", ()) for c in choices)
                and len({c["PackID"] for c in choices}) == len(choices)):
            pack.update(open=not closed, candidates=[], theme_choices={c["PackID"]: c["ChoiceID"] for c in choices})
            view["capabilities"].append("select_theme")
            return
        bound = {}
        for item in items:
            label = (item.get("text") or "").strip()
            matches = []
            for child in rule.get("ThemePackIDs", []):
                display = tables._text(configs.get(child, {}).get("DisplayName"))
                if label and label in (child, display, display.rsplit("-", 1)[-1]):
                    matches.append(child)
            if len(matches) != 1 or matches[0] in bound:
                return
            bound[matches[0]] = item["key"]
        if len(bound) == rule.get("CandidateCount"):
            pack.update(open=True, theme_buttons=bound, candidates=[])
            view["capabilities"].append("select_theme")
        return
    if pack.get("open") is True or source not in ("InternalTheme", "RandomShop"):
        return
    if closed:
        pack.update(open=False, candidates=None)
        if "open_pack_ui" not in view["capabilities"]:
            view["capabilities"].append("open_pack_ui")
        return
    raw = artifact["state"]
    cards = decision_input(artifact, tables, use_pack_contents=True)["pack"]["candidates"]
    count, picks, left = rule.get("CandidateCount"), rule.get("CardCount"), pack.get("picks_left")
    if (raw.get("pack_confirm_by_id_version") != 2 or not isinstance(cards,list)
            or not all(type(n) is int for n in (count,picks,left)) or not 1 <= left <= picks
            or len(cards) != count - (picks-left) or len(items) != len(cards)
            or not host._valid_pack_ids(cards) or not all(c.get("selected") is False for c in cards)
            or any(c.get("kind") not in ("策略","建筑","特效卡") for c in cards)):
        return
    pack.update(open=True, candidates=cards, bridge_cards=True)
    view["capabilities"].extend(("pack_take","pack_skip"))


def check_current(channel, view, tables, stop):
    path = scene_view.newest_artifact(channel)
    if path is None or stop.is_set():
        raise Unavailable("缺少当前宿主快照或执行已停止")
    artifact = json.loads(path.read_bytes())
    current = host.policy_view(artifact, tables, False)
    if channel.name != current["identity"]["host"] or not host.same_observation(view["identity"], current["identity"]):
        raise host.ObservationChanged("决策后局面已变化")
    return artifact


def dispatch(channel, view, action, tables, stop, ticket, *, land_profile=None):
    raw = check_current(channel, view, tables, stop)
    ident = view["identity"]
    if (action.get("expected_revision"),action.get("expected_host"),action.get("observation_ticket")) != (
            ident.get("revision"),ident.get("host"),ident.get("ticket")):
        raise Unavailable("动作与当前快照不匹配")
    op = action["op"]
    if op == "pack_skip" and action.get("forfeit_phantom"):
        state = raw["state"]
        if (ident.get("phase") != 4 or state.get("bPendingPhantomPack") is not True
                or state.get("pack_confirm_by_id_version") != 2 or view["pack"].get("pending") is not True
                or not host._valid_pack_ids([view["pack"]])
                or action["forfeit_phantom"] != state.get("PendingPackID") or view["pack"]["id"] != action["forfeit_phantom"]):
            raise host.ObservationChanged("当前灵感包已变化")
        return host.collector_receipt(channel,view,ticket,"pack_confirm_by_id",[action["forfeit_phantom"]],stop)
    if op in ("pack_skip", "pack_take") and view["pack"].get("open") is not True:
        raise Unavailable("等待当前卡包的选牌页打开")
    if op == "pack_skip" and view["pack"].get("bridge_cards"):
        current = host.fresh_artifact(channel, stop)
        fresh = host.policy_view(current, tables, False)
        state = current["state"]
        if (action["arguments"] or state.get("pack_confirm_by_id_version") != 2
                or not host._valid_pack_ids([fresh["pack"]])
                or ident.get("revision") != fresh["identity"].get("revision")
                or not host.same_pending_pack(view, fresh, state.get("PendingPackCards"), None)):
            raise host.ObservationChanged("卡包或候选已变化，未提交跳过")
        pack_id = fresh["pack"]["id"]
        receipt = host.collector_receipt(channel, fresh, ticket, "pack_confirm_by_id", [pack_id], stop)
        return dict(receipt, route="pack_skip_by_id", expected_pack=pack_id)
    if op == "pack_skip" and view["pack"].get("selection_route") == "phantom_page":
        from hand_inspect import host_request
        latest = host.policy_view(raw, tables, False)
        catalog = host._controls(channel, stop)
        bind_pack(latest, raw, catalog, tables)
        if (latest["pack"].get("selection_route") != "phantom_page" or latest["pack"].get("confirm_enabled") is not False
                or not host.same_pending_pack(view, latest, raw["state"].get("PendingPackCards"), None)
                or latest["pack"].get("phantom_buildings") != view["pack"]["phantom_buildings"]):
            raise host.ObservationChanged("灵感包或候选状态已变化")
        check_current(channel, view, tables, stop)
        receipt = host_request(channel, stop, "pack_done", (catalog["frame"], latest["pack"]["skip_button"]), ticket)
        return dict(receipt, route="phantom_skip", expected_pack=view["pack"]["id"])
    if op == "buy_high_value_plot":
        from policy_bridge_land import submit
        return submit(channel, view, action, ticket, land_profile)
    if op=="target_effect":
        # Targeted empower cards are a first-class game request. Ask the engine
        # whether this card can target this building, then submit it directly;
        # CityPaver and screenshot gestures are fallbacks for older collectors.
        card, building = action["arguments"]
        try:
            probe = host.collector_receipt(channel, view, uuid4().hex, "can_use_empower",
                                           [card, building], stop)
        except (OSError, ValueError, TimeoutError) as error:
            probe = {"status": "empower_probe_failed", "reason": str(error)}
        status = probe.get("status")
        if status == "unsupported_op":
            return target_effect_fallback(channel, view, action, tables, stop, ticket)
        if status != "empower_allowed":
            return dict(probe, op=op, status="not_sent", reason_code=status or "empower_probe_failed",
                        reason="宿主未确认这张特效卡能指向该建筑 · " + str(status),
                        source_instance=card, target_instance=building, route="empower_preflight")
        try:
            receipt = host.collector_receipt(channel, view, ticket, "use_empower",
                                             [card, building], stop)
        except (OSError, ValueError, TimeoutError) as error:
            return dict(status="not_sent", op=op, reason_code="empower_submit_failed",
                        reason=str(error), source_instance=card, target_instance=building,
                        route="empower_request")
        if receipt.get("status") not in ("confirmed", "submitted", "sent"):
            return dict(receipt, op=op, status="not_sent", reason_code=receipt.get("status"),
                        reason="定向特效提交失败 · " + str(receipt.get("status")),
                        source_instance=card, target_instance=building, route="empower_request")
        return dict(receipt, op=op, source_instance=card, target_instance=building,
                    route="empower_request")
    if op == "select_theme" or op == "pack_take" and view["pack"].get("bridge_cards"):
        fresh = host.policy_view(raw,tables,False)
        cat = host._controls(channel,stop)
        bind_pack(fresh, raw, cat, tables)
        if op not in fresh["capabilities"]:
            raise host.ObservationChanged("当前卡包界面已变化")
        check_current(channel,view,tables,stop)
        if op == "select_theme":
            child, = action["arguments"]
            choices = fresh["pack"].get("theme_choices")
            if choices or view["pack"].get("theme_choices"):
                if (not choices or choices != view["pack"].get("theme_choices") or child not in choices
                        or fresh["pack"]["id"] != view["pack"]["id"] or fresh["pack"]["config"] != view["pack"]["config"]):
                    raise host.ObservationChanged("主题箱或候选实例已变化")
                return host.collector_receipt(channel, fresh, ticket, "select_theme",
                                              [fresh["pack"]["id"], choices[child]], stop)
            from hand_inspect import host_request
            buttons = fresh["pack"].get("theme_buttons",{})
            if child not in buttons or buttons != view["pack"]["theme_buttons"]:
                raise host.ObservationChanged("候选主题或按钮已变化")
            return host_request(channel,stop,"choose_card",(cat["frame"],buttons[child]),ticket)
        if (not fresh["pack"].get("bridge_cards") or fresh["pack"].get("open") is not True
                or fresh["pack"]["candidates"] != view["pack"]["candidates"]):
            raise host.ObservationChanged("卡包候选实例已变化")
        target = fresh["pack"]["candidates"][int(action["arguments"][0])]["id"]
        if not host.same_pending_pack(view,fresh,raw["state"].get("PendingPackCards"),target):
            raise host.ObservationChanged("卡包状态与选择不一致")
        if len(fresh["pack"]["candidates"]) == 2 and fresh["pack"]["picks_left"] == 1:
            cards = fresh["pack"]["candidates"]
            controls = host.pack_controls(cat)
            if not controls["confirm"] and all(c.get("kind") == "策略" for c in cards):
                keys = host._named_pack_items(controls["items"], cards)
                if keys:
                    location = dict(selection_route="widget_label", candidate_keys=keys)
                else:
                    try:
                        location = host._pack_location(channel, cards)
                    except (ImportError, OSError, ValueError):
                        location = {}
                if location:
                    fresh["pack"].update(location)
                    return host.dispatch(channel, fresh, action, use_skip_widget=True, stop=stop, ticket=ticket, tables=tables)
        return host.collector_receipt(channel,view,ticket,"pack_confirm_by_id",[view["pack"]["id"],target],stop)
    return host.dispatch(channel,view,action,use_skip_widget=True,stop=stop,ticket=ticket,tables=tables)


def target_effect_fallback(channel, view, action, tables, stop, ticket):
    """A collector before 1.0.12 has no use_empower; keep the old routes."""
    from policy_bridge_target import submit
    card, building = action["arguments"]
    if view.get("citypaver_traffic") is True and action["effect_type"].startswith("Traffic"):
        receipt = host.collector_receipt(channel,view,ticket,"citypaver_traffic",[card,building],stop)
        if receipt["status"] in ("traffic_unavailable","revision_mismatch","traffic_queue_rejected"):
            return dict(receipt,op="target_effect",status="not_sent",reason_code=receipt["status"],
                        reason="CityPaver未接收本帧的定向客流 · "+receipt["status"],
                        source_instance=card,target_instance=building,route="citypaver_target_traffic")
        if receipt["status"] != "traffic_provider_missing":
            return dict(receipt, op="target_effect", source_instance=card, target_instance=building,
                        route="citypaver_target_traffic")
        if not visual_helper_ready():
            return dict(receipt, op="target_effect", status="not_sent", reason_code="traffic_route_missing",
                        reason="CityPaver 未响应，且没有摆牌助手；已跳过这次定向客流",
                        source_instance=card, target_instance=building, route="traffic_unavailable")
        check_current(channel, view, tables, stop)
        eligible = [r["id"] for r in view["board"]["buildings"] if (r.get("base_capacity") or 0)>0]
        if eligible == [building]:
            played = host.collector_receipt(channel,view,uuid4().hex,"play",[card],stop)
            return dict(played, ticket=ticket, op="target_effect", source_instance=card,
                        target_instance=building, route="single_traffic_target")
    return submit(channel,view,action,ticket)


def outcome(before, after, action):
    if action["op"] == "buy_high_value_plot":
        from policy_bridge_land import purchase_outcome
        return purchase_outcome(before, after, action)
    if action["op"]=="target_effect":
        uid,target=action["arguments"]
        pre,post=before["board"],after["board"]
        result=dict(status="unverified",source_instance=uid,target_instance=target)
        old,new=[next((r for r in v.get("buildings") or [] if r["id"]==target),{})
                 for v in (pre,post)]
        typ=action["effect_type"]
        def upgraded(row):
            c=row.get("Building") or {}
            return [c.get(k,row.get(k)) for k in ("UpgradeLevel","BlindUpgradeLevel")]
        matched=False
        if typ.startswith("Traffic"):
            x,y=old.get("OwnFlow"),new.get("OwnFlow")
            matched=type(x) in (int,float) and type(y) in (int,float) and y>x
            result.update(before_flow=x,after_flow=y)
        elif typ=="Renovate":
            matched=any(type(x) is int and type(y) is int and y>x for x,y in zip(upgraded(old),upgraded(new)))
        else:
            matched=typ=="Demolish" and bool(old) and not new
        hand_before,hand_after=pre.get("hand"),post.get("hand")
        # A targeted card leaves the hand; it does not consume a play or a
        # discard, so those counters must not move.
        if (pre.get("observed",{}).get("hand") is True and post.get("observed",{}).get("hand") is True
                and isinstance(hand_before,list) and isinstance(hand_after,list)
                and pre.get("plays")==post.get("plays") and pre.get("discards")==post.get("discards")
                and {c["id"] for c in hand_before}-{c["id"] for c in hand_after}=={uid}):
            if matched and post.get("observed",{}).get("buildings") is True:
                result["status"]="observed"
        return result
    result = host.action_outcome(before,after,action)
    op = action["op"]
    old, new = before["identity"], after["identity"]
    p, q = before["pack"], after["pack"]
    forfeited = bool(action.get("forfeit_phantom") and action["forfeit_phantom"] == p.get("id"))
    if op == "pack_skip" and (p.get("selection_route") == "phantom_page" or forfeited):
        result["status"] = "unverified"
        def inventory(board):
            zones = ("permanent_deck", "jokers")
            if not all(board.get("observed", {}).get(z) is True and isinstance(board.get(z), list) for z in zones):
                return None
            return [sorted((c["id"], c["card"], tuple(c.get("effects") or ())) for c in board[z]) for z in zones]
        original = inventory(before["board"])
        if (old.get("host") and all(old.get(k) == new.get(k) for k in ("host", "run_id", "component_ref"))
                and old["phase"] == new["phase"] == 4 and new["revision"] > old["revision"]
                and all(before["level"].get(k) == after["level"].get(k) for k in ("act", "floor"))
                and p.get("pending") is True and ((q.get("pending") is False and q.get("picks_left") == 0)
                     or (action.get("forfeit_phantom") and q.get("pending") is True and q.get("id") and q["id"] != p["id"]))
                and before["board"]["money"] == after["board"]["money"]
                and original is not None and original == inventory(after["board"])):
            result.update(status="observed", expected_pack=p["id"])
        return result
    if action.get("expected_flow_target"):
        uid = action["expected_flow_target"]
        flow = [next((r.get("OwnFlow") for r in v["board"]["buildings"] or [] if r["id"]==uid),None)
                for v in (before,after)]
        if not all(type(n) is int for n in flow) or flow[1] <= flow[0]:
            result["status"] = "unverified"
        return result
    if op != "select_theme" and not (op in ("pack_take","pack_skip") and p.get("bridge_cards")):
        return result
    result["status"] = "unverified"
    if (not old.get("host") or any(old.get(k)!=new.get(k) for k in ("host","component_ref","run_id"))
            or old["phase"]!=4 or new["phase"]!=4 or new["revision"]<=old["revision"]
            or before["level"]["act"]!=after["level"]["act"] or before["level"]["floor"]!=after["level"]["floor"]
            or before["board"]["money"]!=after["board"]["money"]):
        return result
    if op == "select_theme":
        verified = q.get("pending") is True and q.get("config")==action["arguments"][0]
    else:
        closed = q.get("pending") is False and q.get("picks_left")==0
        zones = ("permanent_deck","jokers")
        if any(not isinstance(v["board"].get(z),list) or v["board"]["observed"].get(z) is not True
               for v in (before,after) for z in zones):
            return result
        prior, current = [{c["id"]:c["card"] for z in zones for c in v["board"][z]} for v in (before,after)]
        if op == "pack_skip":
            verified = closed and current==prior
        else:
            c = p["candidates"][int(action["arguments"][0])]
            continued = q.get("pending") is True and q.get("id")==p.get("id") and q.get("config")==p.get("config") and q.get("picks_left")==p["picks_left"]-1
            verified = ((continued or (closed and p["picks_left"]==1)) and c["id"] not in prior
                        and current.get(c["id"])==c["card"])
    if verified:
        result["status"] = "observed"
    return result
