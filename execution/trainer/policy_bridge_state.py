"""Project one live observation into the seed simulator's public player format."""
from copy import deepcopy
from scene_view import plot_buildable


class Unavailable(ValueError):
    """The observed state cannot bind this decision."""


def rows(value, label):
    if not isinstance(value, list):
        raise Unavailable(f"缺少{label}")
    return value


def unique(items, key, label):
    ids = [r.get(key) for r in items]
    if any(not x for x in ids) or len(set(ids)) != len(ids):
        raise Unavailable(f"{label}实例缺失或重复")
    return items


def restore_legacy_plot_context(artifact, view):
    """Reproduce the action space the policy saw in a pre-fix decision log."""
    excluded = []
    for plot in artifact["state"].get("Plots") or ():
        flags = [plot.get(k) for k in ("bIsLocked", "bBossBlocked", "bPermanentlyBlocked")]
        kind = plot.get("PlotType")
        if any(flags) or kind not in (0, 2):
            excluded.append(dict(X=plot["GridX"], Y=plot["GridY"]))
        if not (type(kind) is int and kind not in (0, 2) or any(f is True for f in flags)):
            if type(kind) is not int or any(f is not False for f in flags):
                view["board"]["geometry_known"] = False
                view["board"]["free_cells"] = None
    view["legacy_blocked_cells"] = excluded


def player_state(artifact, view):
    from campaign import RULES, canonical
    from build_corpus import project
    raw = artifact["state"]
    board, level, shop, pack = (view[k] for k in ("board", "level", "shop", "pack"))
    phase_code = view["identity"]["phase"]
    phase = {1:"route", 5:"route", 2:"play", 3:"reward", 4:"shop"}.get(phase_code)
    if phase is None:
        if phase_code is None:
            raise Unavailable("未读到局面阶段。请进入黑羽难度10牌局后重试。")
        raise Unavailable(f"当前阶段不需要策略决策（阶段 {phase_code}）")
    if phase == "shop" and pack.get("pending"):
        phase = "pack"

    def card(row):
        name = canonical(row["card"])
        if name not in RULES["cards"]:
            raise Unavailable(f"本版模拟器不识别卡牌 {name}")
        c = dict(card=name, id=row["id"], kind=RULES["cards"][name]["kind"],
                 effects=rows(row.get("effects"), name+"附效"), price=row.get("price"))
        for data in (row.get("Card") or {}, row):
            c.update({k:v for k,v in data.items() if k.startswith(("Permanent","Pending","BlindXMult"))
                      or k in ("UpgradeLevel","ReferenceBuyPrice")})
        if type(row.get("upgrade")) is int:
            c["UpgradeLevel"] = row["upgrade"]
        if type(c.get("ReferenceBuyPrice")) is int:
            c["reference"] = c["ReferenceBuyPrice"]
        if row.get("can_sell") is True:
            c["sell"] = row.get("sell_price")
        return c

    def cards(section, key):
        items = unique(rows(section.get(key),key),"id",key)
        if key=="permanent_deck":
            details = {d.get("InstanceID"):d for d in rows(raw.get("PermanentDeckDetail"),"永久牌详情")}
            items = [{**details.get(r["id"],{}),**r} for r in items if details.get(r["id"],{}).get("CardID")==r["card"]]
            if len(items)!=len(section[key]):
                raise Unavailable("永久牌详情与实例列表不一致")
        return [card(c) for c in items]

    def goods(key):
        return [dict(card=r["content"], id=r["offer"], price=r["price"])
                for r in unique(rows(shop.get(key),key),"offer",key)]

    counts = raw.get("array_counts") or {}
    for field, items in (("PermanentDeck",board.get("permanent_deck")),("Jokers",board.get("jokers"))):
        if field in counts and (not isinstance(items,list) or len(items)!=counts[field]):
            raise Unavailable(f"{field}观测被截断")
    history = level.get("skip_history") or {}
    cells = [dict(X=x,Y=y) for x,y in rows(board.get("cells"),"棋盘地格")]
    plots = rows(raw.get("Plots"),"地形")
    blocked = [dict(X=p["GridX"],Y=p["GridY"]) for p in plots if not plot_buildable(p, raw)]
    if "legacy_blocked_cells" in view:
        blocked = view["legacy_blocked_cells"]
    skip = raw.get("SkipTags") or {}
    active_tags = [t if isinstance(t,str) else t["TagID"] for t in rows(skip.get("Tags"),"跳关标签")
                   if isinstance(t,str) or isinstance(t,dict) and t.get("TagID") and not t.get("bConsumed")]
    state = dict(phase=phase, act=level.get("act"), blind=level.get("blind_type"), cash=board.get("money"),
                 boss=(level.get("boss") or {}).get("id"), cells=cells, plots=plots, locked_cells=blocked,
                 deck=cards(board,"permanent_deck"), rack=cards(board,"jokers"),
                 coupons=[c["id"] for c in rows(shop.get("owned"),"持有券")],
                 base_slots=board.get("joker_limit"), target=level.get("target"), total_score=raw.get("TotalScore"),
                 route_tags=[(level.get(k) or {}).get("id") for k in ("small_skip_tag","big_skip_tag")],
                 tags=active_tags, double=skip.get("DoubleCharges"), hand_bonus=skip.get("BlindHandSize",0),
                 skips=history.get("skipped_blinds"), hands=history.get("hands_played"),
                 unused=history.get("unused_discards"), discards=board.get("discards"),
                 used_discards=board.get("discard_actions"), board=None, shop=None, pack=None)
    if any(type(state[k]) is not int for k in ("act","blind","cash","base_slots")):
        raise Unavailable("章节、关型、钱包或策略槽上限不可读")
    if phase in ("shop","pack"):
        shelf = state["shop"] = dict(offers=cards(shop,"offers"), packs=goods("packs"), coupons=goods("coupons"),
                                    spent=shop.get("reroll_spent"), quote=shop.get("reroll_cost"),
                                    land_discount=abs(skip.get("ShopPlotPriceDelta",0)))
        if view.get("can_buy_high_value_plot", True):
            from policy_bridge_land import premium_price
            shelf["high_value_quote"] = premium_price(shop)
        if any(type(shelf[k]) is not int for k in ("spent","quote")):
            raise Unavailable("刷新报价不可读")
        start = skip.get("ShopRerollStartCost",-1)
        regular = start if start>=0 else (0 if "CouponRerollPlus" in state["coupons"] else 3 if "CouponReroll" in state["coupons"] else 5)
        if shelf["quote"]>0:
            regular = max(0,shelf["quote"]-shelf["spent"])
        shelf.update(regular=regular,free=int(shelf["quote"]==0 and regular+shelf["spent"]>0))
        # Preserve the actual purchase price. A discount-changing lookahead can only
        # recompute a price when the undiscounted reference can also be verified.
        if raw.get("SyncedShopDiscount")==0:
            for c in shelf["offers"]+shelf["packs"]:
                c["base_price"]=c["price"]
    if phase == "pack":
        state["pack"] = dict(config=pack["config"], left=pack.get("picks_left"),
                             candidates=cards(pack,"candidates") if pack.get("candidates") is not None else [])
        if pack.get("selection_route") == "phantom_page":
            # The synchronized list restricts building targets. The simulator also uses
            # this filter for rack effects, which have a separate pool.
            state["phantom_candidate_ids"] = [c["id"] for c in pack["phantom_buildings"] + state["rack"]]
        themes = pack.get("theme_choices") or pack.get("theme_buttons")
        if themes:
            state["pack"]["themes"] = list(themes)
    if phase == "reward":
        state["board"] = project(dict(raw,DrawPileDetail=[]))
        state["board"].pop("draw",None)
    if phase == "play":
        # Exclude hidden draw contents even from the projection. Only its length is public.
        b = project(dict(raw, DrawPileDetail=[]))
        for group in ("hand","rack","buildings"):
            unique(rows(b[group],group),"InstanceID",group)
            for c in b[group]:
                c["CardID"] = canonical(c["CardID"])
                if c["CardID"] not in RULES["cards"] or not isinstance(c.get("AttachEffects"),list):
                    raise Unavailable(f"{group}牌详情不完整")
        for group, normalized in (("hand","hand"),("rack","jokers"),("buildings","buildings")):
            if {c["InstanceID"] for c in b[group]} != {c["id"] for c in rows(board.get(normalized),normalized)}:
                raise Unavailable(f"{group}详情与实例列表不一致")
        pile = raw.get("DrawPileDetail")
        count = counts.get("DrawPile",len(pile) if isinstance(pile,list) and len(pile)!=24 else None)
        if type(count) is not int or count<0:
            raise Unavailable("剩余牌数未知")
        counters = dict(raw.get("BlindActions") or {})
        # This build names the per-blind effect counter differently from the
        # historical exports, so alias it instead of reporting it missing.
        if counters.get("EffectCardsUsedThisBlind") is None:
            counters["EffectCardsUsedThisBlind"] = counters.get("EffectCardsUsedSinceSettlement")
        # Historical exports omit two counters used internally by policy lookahead.
        # The values are immaterial without a card that reads them.
        income = counters.get("CommercialMoneyEarned")
        uses = counters.get("EffectCardsUsedThisBlind")
        from card_model import cfg, abilities
        copy_active = any(cfg(src).get("bCopyFirstEffectCard") for _,src in abilities(b["rack"]))
        # These two counters live in BlindActions and are not always exported.
        # Missing means unknown, but treating it as a fatal error stops the whole
        # run, so record the gap and let the caller fall back to its unknown-safe
        # path (commercial_income is already defaulted to 0 below).
        if income is None and b["settlements"] and any(c["card"]=="InvestCenter" for c in state["deck"]):
            b["commercial_income_unexported"] = True
        if uses is None and copy_active and b["settlements"]:
            b["effect_uses_unexported"] = True
        b.update(draw=[],draw_count=count,BossBlockedCells=blocked,commercial_income=income or 0,
                 used_empower=bool(uses if uses is not None else b.get("EffectCardsUsedSinceSettlement")))
        state["board"] = b
    return deepcopy(state)


def translate(view, action, legal):
    """Translate only a legal simulator tuple referring to this observation's IDs."""
    from strategy_contract import action_request
    a = tuple(action)
    if not a:
        raise Unavailable("策略没有返回动作")
    op, *args = a
    board, shop, pack = (view[k] for k in ("board","shop","pack"))
    if a not in legal:
        if not (op=="discard" and args and len(set(args))==len(args)
                and all(("discard",uid) in legal for uid in args)):
            raise Unavailable(f"本帧无此合法动作 {a}")
    def one(items, key, uid):
        matches = [c for c in items or [] if c.get(key)==uid]
        if len(matches)!=1:
            raise Unavailable(f"无法唯一绑定实例 {uid}")
        return matches[0]
    def command(name, *values):
        if name not in view["capabilities"]:
            raise Unavailable(f"当前宿主没有可用的 {name} 操作")
        return action_request(view,name,*values)
    if op == "buy_high_value_plot":
        return command(op, *args)
    if op in ("start","skip","settle","finish","open_shop","skip_shop","pack_skip","discard"):
        return command(op,*args)
    if op == "place":
        c = one(board["hand"],"id",args[0])
        angle = args[3] if len(args)==4 else c.get("rotated")
        if angle is None and c.get("width")==c.get("height"):
            angle = False
        return command(op,*args[:3],angle)
    if op == "move_building":
        c = one(board["buildings"],"id",args[0])
        if len(args)==4 and args[3]!=c.get("rotated"):
            if (c.get("GridX"),c.get("GridY")) != tuple(args[1:3]):
                raise Unavailable("同时移动并旋转需要两个不同局面")
            return command("rotate_building",args[0])
        return command(op,*args[:3])
    if op == "move_joker":
        order = [c["id"] for c in unique(board["jokers"],"id","策略栏")]
        src,slot = args
        if not 0<=slot<len(order) or src not in order or order[slot]==src:
            raise Unavailable("源槽位或目标槽位无效")
        return command(op,src,order[slot],int(order.index(src)<slot),*order)
    if op == "buy_card":
        if len(args)!=1:
            raise Unavailable("此购买需要指定幻影目标")
        c = one(shop["offers"],"id",args[0])
        return command(op,c["id"],c["name_id"],c["number"],c["price"])
    if op in ("buy_pack","buy_coupon"):
        key = "packs" if op=="buy_pack" else "coupons"
        c = one(shop[key],"offer",args[0])
        return command(op,shop[key].index(c))
    if op == "reroll":
        return command(op,shop["generation"],shop["reroll_cost"])
    if op == "sell_joker":
        c = one(board["jokers"],"id",args[0])
        if not c.get("can_sell"):
            raise Unavailable("宿主未确认可售")
        return command(op,c["id"],c["sell_price"])
    if op == "pack_take":
        if len(args)!=1:
            raise Unavailable("当前宿主无法绑定幻影目标")
        c = one(pack["candidates"],"id",args[0])
        return command(op,c["index"])
    if op == "select_theme" and args[0] in (pack.get("theme_choices") or pack.get("theme_buttons") or {}):
        return command("select_theme",args[0])
    if op in ("flow","use"):
        c=one(board["hand"],"id",args[0])
        if len(args)==1 and c.get("card")=="FlowRandom":
            return command("play",args[0])
        if op=="flow" and len(args)==2:
            eligible=[r["id"] for r in board["buildings"] if (r.get("base_capacity") or 0)>0]
            if eligible==[args[1]] and not view.get("citypaver_traffic"):
                return dict(command("play",args[0]),expected_flow_target=args[1])
        if len(args)==2:
            target=one(board["buildings"],"id",args[1])
            typ=c.get("empower_type") or ""
            if op=="flow" and typ.startswith("Traffic") and (target.get("base_capacity") or 0)>0 or op=="use" and typ in ("Renovate","Demolish"):
                return dict(command("target_effect",*args),effect_type=typ)
        raise Unavailable("宿主的自动出牌无法保证指定建筑")
    raise Unavailable(f"实机执行器未提供等价动作 {op}")
