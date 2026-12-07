"""Search legal placements for one settlement using visible card descriptions."""
from dataclasses import dataclass, replace
from functools import lru_cache
from collections import Counter
from math import prod


# Dimensions are ordered along the calibrated X and Y axes.
BUILD = {
    "丸子小摊": (1,1,10,"餐饮"), "烘焙工坊": (2,1,40,"餐饮"),
    "一咖舍": (1,1,20,"餐饮"), "便利快餐": (2,1,30,"餐饮"),
    "共享骑车站": (1,1,0,"交通"), "地铁口": (2,1,0,"交通"), "通勤调度室":(2,1,0,"交通"),
    "扭蛋店": (1,1,30,"娱乐"), "电玩店": (1,1,15,"娱乐"), "桌游店": (2,1,30,"娱乐"),
    "噗卡主题公园": (2,2,120,"娱乐"), "雨水花市": (2,1,10,"自然"),
    "绿荫长廊": (2,1,10,"自然"), "城市花园": (1,1,5,"自然"), "小绿化带": (1,1,5,"自然"),
    "社区便利店": (1,1,10,"消费"), "大型商店": (2,1,30,"消费"),
    "街边小铺": (1,1,10,"消费"), "奢侈品长廊": (3,1,60,"消费"), "投资中心": (2,2,120,"消费")
}
FLOW = {"小批客流":40,"大批客流":80}
STRATEGIES = ("好事成双","会员通票","票房冠军","当红主演","全城联票","工程验收","美食城",
              "双拼套餐","品牌加盟","城市观察员","生态网络","依山傍水","并线经营","商业帝国",
              "招牌名店","精挑细选","破釜沉舟","全场结算","一锤定音","经营税","城市留白",
              "人多势众","早场热映")

# A1 is the top of the diamond. Columns increase down-right, rows down-left.
from terrain import MONUMENT, RIVER

CLOCKWISE = ((0,-1),(1,0),(0,1),(-1,0))


def screen_order(cell, directions=CLOCKWISE):
    x,y = cell
    (right_x,right_y),(down_x,down_y) = directions[:2]
    ne = x*right_x + y*right_y
    se = x*down_x + y*down_y
    return se-ne, se+ne


def distribute(amounts, caps, routes, minimum=min, positive=lambda n: max(0,n),
               any_excess=bool, trace=None):
    """Conserve raw customers. Only free capacity can receive a transfer.

    A row is either a single board or the same cell across a batch of boards.
    Callers supply sources in screen order for simultaneous overflows.
    """
    for source, neighbors in routes:
        excess = positive(amounts[source] - caps[source])
        if not any_excess(excess):
            continue
        for dest in neighbors:
            moved = minimum(excess, positive(caps[dest] - amounts[dest]))
            amounts[source] -= moved
            amounts[dest] += moved
            excess = excess - moved
            if trace is not None and moved:
                trace.append((source,dest,moved))
            if not any_excess(excess):
                break


@lru_cache(maxsize=16384)
def flow_routes(cells, directions):
    owner = {c:i for i,area in enumerate(cells) for c in area}
    order = lambda c: screen_order(c,directions)
    regions = [sorted(area,key=order) for area in cells]
    routes = []
    for i in sorted(range(len(regions)),key=lambda j: order(regions[j][0])):
        seen = {i}
        neighbors = []
        for dx,dy in directions:
            for x,y in regions[i]:
                j = owner.get((x+dx,y+dy))
                if j is not None and j not in seen:
                    seen.add(j)
                    neighbors.append(j)
        routes.append((i,tuple(neighbors)))
    return tuple(routes)


@dataclass(frozen=True)
class Piece:
    name: str
    x: int
    y: int
    turned: bool = False
    flow: int = 0       # Direct flow applied by cards; adjacency is recalculated.
    past: int = 0       # Previous park triggers or garden settlements in this level.
    capacity_bonus: int = 0
    conversion_bonus: float = 0
    digital: bool = False


@dataclass(frozen=True)
class Move:
    name: str
    x: int
    y: int
    turned: bool = False


@lru_cache(maxsize=4096)
def footprint(name,x,y,turned=False):
    w,h = BUILD[name][:2]
    if turned:
        w,h = h,w
    return frozenset((i,j) for i in range(x,x+w) for j in range(y,y+h))


def square(p):
    return footprint(p.name,p.x,p.y,p.turned)


@lru_cache(maxsize=8192)
def border(cells, diagonal=False):
    offsets = ((1,0),(0,1),(-1,0),(0,-1))
    if diagonal:
        offsets += ((1,1),(-1,1),(1,-1),(-1,-1))
    return frozenset((x+a,y+b) for x,y in cells for a,b in offsets) - cells


@lru_cache(maxsize=4096)
def metro_range(cells):
    return frozenset((x+dx*n,y+dy*n) for x,y in cells for dx,dy in CLOCKWISE for n in (1,2))-cells


def dispatch_ends(p):
    dx,dy=(0,1) if p.turned else (1,0)
    return ((p.x-dx,p.y-dy),(p.x+2*dx,p.y+2*dy))


def influence_area(p):
    cells=square(p)
    if p.name=="共享骑车站": return border(cells,True)
    if p.name=="地铁口": return metro_range(cells)
    if p.name=="通勤调度室": return frozenset(dispatch_ends(p))
    if p.name=="电玩店": return border(cells)
    return frozenset()


@dataclass(frozen=True)
class Rules:
    effects: frozenset = frozenset()
    premium: frozenset = frozenset()
    last: bool = False
    no_swaps: bool = False
    directions: tuple = CLOCKWISE
    buildable: frozenset | None = None
    affix_points: int = 0
    affix_multiplier: int = 0
    commercial_income: int = 0   # Gross qualifying building income in this level.
    traffic_multiplier: float = 1
    nature_adjacent_bonus: float = 0
    terrain: tuple = ()         # (cell, kind), for the non-buildable terrain.
    plot_memory: tuple = ()     # Last committed storage/score, by cell.
    held_strategy_count: int | None = None
    # Resolved (ability name, holder's own edition) in screen bottom-to-top order.
    multiplier_slots: tuple | None = None
    guide_rack: object = None
    guide_hand_build_total: int = 0   # Initially on board plus all held building instances
    guide_hand_flow: int = 0


def building_capacity(name,neighbors,effects):
    base=BUILD[name][2]
    if not base: return 0
    return max(0,base+40*("雨水花市" in neighbors)-10*("污染事件" in effects))


def evaluate(board, rules, details=False, trace=None, *, audit=None, route_order=None, plot_after=None,
             spent_flow=0, guide_scene=None):
    fx = rules.effects
    cells = tuple(square(p) for p in board)
    tags = [BUILD[p.name][3] for p in board]
    nearby = [[j for j,c in enumerate(cells) if c & border(own)] for own in cells]
    amounts, caps, counts, bases = [], [], [], []
    transit = [0]*len(board)
    sources = [set() for _ in board] if audit is not None else None
    for j, q in enumerate(board):
        if q.name not in ("共享骑车站","地铁口"): continue
        area=influence_area(q)
        for i,c in enumerate(cells):
            if area & c:
                transit[i] += (10 if q.name=="共享骑车站" else 15) * rules.traffic_multiplier
                if sources is not None and BUILD[board[i].name][2]:
                    sources[i].add(j)
    dispatch = [0]*len(board)
    for j, q in enumerate(board):
        if q.name!="通勤调度室":continue
        targets=[next((i for i,c in enumerate(cells) if end in c),None) for end in dispatch_ends(q)]
        if all(i is not None and BUILD[board[i].name][2]>0 and transit[i]>0 for i in targets):
            for i in targets:
                dispatch[i] += 1
                if sources is not None:
                    sources[i].add(j)
    flat = rules.affix_points + 250 * ("精挑细选" in fx)
    if "城市留白" in fx:
        if rules.buildable is None:
            raise ValueError("城市留白需要可建设地块坐标")
        flat += 10 * len(rules.buildable.difference(*cells))
    additions, factors = {}, {}
    for i,p in enumerate(board):
        names = {board[j].name for j in nearby[i]}
        land = len(cells[i] & rules.premium)
        flow = p.flow + 15*land + transit[i] + 50*dispatch[i]*rules.traffic_multiplier
        base_cap = BUILD[p.name][2]
        cap = building_capacity(p.name,names,fx)
        if p.name == "烘焙工坊":
            flow += min(40, 8*len(names))
        if base_cap:
            cap = max(0, cap + p.capacity_bonus)
        if p.name == "一咖舍" and any(board[j].name != p.name and
                                        (tags[j] == "餐饮" or board[j].digital) for j in nearby[i]):
            flow += 10
        caps.append(cap)
        amounts.append(flow if base_cap else 0)
    # Simulation convention: release before this settlement's generated flow.
    # Targeted flow already on the building occupies capacity at release time.
    memory=dict(rules.plot_memory)
    neighbors_by_plot={}
    released=[0]*len(board)
    for cell,kind in rules.terrain:
        x,y=cell
        neighboring=[]
        for dx,dy in rules.directions:
            for i,area in enumerate(cells):
                if (x+dx,y+dy) in area and i not in neighboring:
                    neighboring.append(i)
        neighbors_by_plot[cell]=neighboring
        if kind==RIVER:
            stored=memory.get(cell,0)
            for i in neighboring:
                sent=min(stored,max(0,caps[i]-board[i].flow-released[i]))
                released[i]+=sent
                amounts[i]+=sent
                stored-=sent
            memory[cell]=stored
        elif kind==MONUMENT:
            flat+=memory.get(cell,0)*.25
    if audit is not None:
        audit["before_flow"] = amounts.copy()
        audit["pieces"] = []
    if any(f>c for f,c in zip(amounts,caps)):
        routes = flow_routes(cells,rules.directions)
        if route_order is not None:
            # Comparison hypothesis only. Keep source order fixed while testing receiver order.
            rank = {idx:n for n,idx in enumerate(route_order)}
            routes = [(src,sorted(targets,key=rank.__getitem__)) for src,targets in routes]
        distribute(amounts,caps,routes,trace=trace)
    for cell,kind in rules.terrain:
        if kind==RIVER:
            for i in neighbors_by_plot[cell]:
                stored=min(80-memory[cell],max(0,amounts[i]-caps[i]))
                amounts[i]-=stored
                memory[cell]+=stored
    for i,p in enumerate(board):
        names = {board[j].name for j in nearby[i]}
        groups = [tags[j] for j in nearby[i]]
        land = len(cells[i] & rules.premium)
        cap = caps[i]
        flow = min(amounts[i],cap)
        triggers = 1
        base_rate = .5 if "限高令" in fx and len(cells[i])>=2 else 1
        rate = base_rate + p.conversion_bonus + .15*land + .6*("绿荫长廊" in names) + .5*dispatch[i]
        if rules.nature_adjacent_bonus:
            rate += rules.nature_adjacent_bonus * sum(tags[j] == "自然" or board[j].digital for j in nearby[i])
        if "依山傍水" in fx:
            rate += .3*groups.count("自然")
        points = flow*rate
        if p.name == "投资中心":
            extra_percent = 15*rules.commercial_income
            rate += extra_percent/100
            points += flow*extra_percent/100
        if p.name in ("扭蛋店","噗卡主题公园"):
            park = p.name == "噗卡主题公园"
            cost = (20 if park else 15) - 5*("会员通票" in fx)
            triggers = int(flow//cost) + 2*("好事成双" in fx) + sum(board[j].name=="电玩店" for j in nearby[i])
            if "全城联票" in fx:
                triggers += sum(q.name=="电玩店" for q in board)//2
            points = (triggers*(20+3*p.past) + 3*triggers*(triggers-1)/2) if park else 15*triggers
        if p.name == "城市花园" and p.past == 0:
            points += 20*len(names)
        if p.name == "便利快餐":
            points *= 1+.5*sum(board[j].name==p.name for j in nearby[i])
        if "双拼套餐" in fx and tags[i]=="餐饮" and any(tags[j]=="餐饮" and board[j].name!=p.name for j in nearby[i]):
            flat += 20
        if "生态网络" in fx and tags[i]!="自然" and cap and names & {"绿荫长廊","雨水花市"}:
            flat += 15
        if "污染事件" in fx and BUILD[p.name][2] and cap==0:
            triggers,points=0,0
        counts.append(triggers)
        bases.append(points)
        if audit is not None:
            audit["pieces"].append(dict(capacity=cap,flow=amounts[i],scoring_flow=flow,
                base_points=points,triggers=triggers,traffic_sources=tuple(sorted(sources[i])),
                rate=0 if p.name in ("扭蛋店","噗卡主题公园") or not BUILD[p.name][2] else rate))
    if plot_after is not None:
        for cell,kind in rules.terrain:
            if kind==MONUMENT:
                memory[cell]=sum(bases[i] for i in neighbors_by_plot[cell])
            plot_after[cell]=memory[cell]
    if "基建狂魔" in fx:
        flat += 10*sum(n for n,p in zip(counts,board) if BUILD[p.name][2]>0)
    best = max((counts[i] for i,t in enumerate(tags) if t=="娱乐"),default=0)
    if rules.multiplier_slots is not None and "低密度开发" in fx and len(board) <= 8:
        additions["低密度开发"] = 2
    if rules.multiplier_slots is not None and "开业大吉" in fx:
        additions["开业大吉"] = .5
    if "票房冠军" in fx:
        additions["票房冠军"] = .5*best
    if "人多势众" in fx:
        held = rules.held_strategy_count
        if held is None:
            held = len(set(fx) - {"经营税", "限高令", "污染事件", "行业欠款", "清运收费", "定额补给"})
        additions["人多势众"] = .3 * held
    if "早场热映" in fx:
        entertainment = sum(n for n, tag in zip(counts, tags) if tag == "娱乐")
        flat += 10 * min(entertainment, 12)
    if "当红主演" in fx and best>=6:
        factors["当红主演"] = 2
    if "工程验收" in fx:
        additions["工程验收"] = 1.5*(sum(counts)>=15)+1.5*(sum(counts)>=30)
    if "品牌加盟" in fx:
        additions["品牌加盟"] = .8*sum(k>=2 for k in Counter(p.name for p in board if BUILD[p.name][3]=="餐饮").values())
    if "城市观察员" in fx:
        flat += 10*len({p.name for p in board})
    if "美食城" in fx:
        flat += 15*tags.count("餐饮")
    if "商业帝国" in fx and len({p.name for p in board if BUILD[p.name][3]=="消费"})>=4:
        factors["商业帝国"] = 2
    if "招牌名店" in fx and any(t=="餐饮" and b>=100 for t,b in zip(tags,bases)):
        factors["招牌名店"] = 2
    if "并线经营" in fx and any(t=="交通" and any(tags[j]=="交通" for j in nearby[i]) for i,t in enumerate(tags)):
        additions["并线经营"] = 2.5
    if rules.no_swaps and "破釜沉舟" in fx:
        additions["破釜沉舟"] = 1.5
    if "一锤定音" in fx:
        factors["一锤定音"] = 4
    if "全场结算" in fx and (rules.last or "一锤定音" in fx):
        factors["全场结算"] = 2
    mult = .75 if "经营税" in fx else 1.0
    if rules.multiplier_slots is None:
        add = sum(additions.values(), 1.0 + rules.affix_multiplier)
        mult *= prod(factors.values())
    else:
        add = 1.0
        for name, edition in rules.multiplier_slots:
            add = (add + additions.get(name, 0)) * factors.get(name, 1)
            if edition == "全息":add += 1
            elif edition == "多彩":add *= 1.5
    chips=sum(bases)+flat
    if rules.guide_rack is not None:
        from guide_policy import Scene, fixed_score
        buildable=rules.buildable or frozenset()
        scene=Scene(chips,len(board),sum(len(c)==1 for c in cells),
                    sum(bool(border(c)-buildable) for c in cells),
                    len(buildable.difference(*cells)),
                    any(t=="交通" and any(tags[j]=="交通" for j in nearby[i]) for i,t in enumerate(tags)),
                    sum(v for t,v in zip(tags,counts) if t=="娱乐"),
                    sum(t=="餐饮" and any(tags[j]=="餐饮" and board[i].name!=board[j].name for j in nearby[i])
                        for i,t in enumerate(tags)),
                    rules.guide_hand_build_total-len(board),rules.guide_hand_flow-spent_flow,rules.last)
        if guide_scene is not None:guide_scene.append(scene)
        chips,add=fixed_score(rules.guide_rack,scene)
        flat=chips-sum(bases)
    total = chips*add*mult
    if audit is not None:
        audit.update(chips=chips,flat=flat,add_multiplier=add,
                     factor=mult,multiplier=add*mult,total=total)
    return (total,amounts,counts) if details else total


def apply(board, move):
    if move.name in FLOW:
        return tuple(replace(p,flow=p.flow+FLOW[move.name]) if (p.x,p.y)==(move.x,move.y) else p for p in board)
    return board+(Piece(move.name,move.x,move.y,move.turned),)


@dataclass
class Plan:
    score: float
    moves: tuple
    exact: bool
    evaluated: int


def solve(board, hand, usable, rules=Rules(), rotate=True, width=100, poll=None, *, place_before_rotate=False):
    if rules.terrain:
        blocked={c for c,_ in rules.terrain}
        if any(square(p)&blocked for p in board):raise ValueError("建筑占用了不可建设地块")
        usable=frozenset(usable)-blocked
        if rules.buildable is not None:rules=replace(rules,buildable=rules.buildable-blocked)
    if "城市留白" in rules.effects and rules.buildable is None:
        rules=replace(rules,buildable=frozenset(usable))
    unknown = set(hand) - (BUILD.keys() | FLOW.keys())
    if unknown:
        raise ValueError("未建模手牌 " + "、".join(sorted(unknown)))
    # Placements commute in this rule subset. Targeted flow comes after buildings.
    order = sorted(hand, key=lambda n: (n in FLOW,-(BUILD[n][0]*BUILD[n][1]) if n in BUILD else -FLOW[n],n))
    positions={}
    for name in set(order) & BUILD.keys():
        turns=(False,True) if rotate and BUILD[name][0]!=BUILD[name][1] else (False,)
        positions[name]=[]
        for turned in turns:
            for x,y in sorted(usable):
                area=footprint(name,x,y,turned)
                # A live menu rotation needs space for the initial drop as well.
                required=area | footprint(name,x,y) if turned and place_before_rotate else area
                if required<=usable:
                    positions[name].append((Move(name,x,y,turned),required))
    names=[p.name for p in board]+[n for n in hand if n in BUILD]
    capped={"丸子小摊","一咖舍","烘焙工坊","扭蛋店","共享骑车站"}
    ceiling=(sum(BUILD[n][2] for n in names) if rules.guide_rack is None and not rules.effects and not rules.premium and not rules.terrain and
             not rules.affix_points and not rules.affix_multiplier and
             all(n in capped for n in names) else float("inf"))
    if width is None:
        # Exhaust all leaves, including the choice to keep a card in hand. Memory
        # grows with search depth; repeated copies use a canonical placement order.
        result=solve(board,hand,usable,rules,rotate,100,poll,place_before_rotate=place_before_rotate)
        if result.exact:return result
        result.exact=True
        def visit(index,state,taken,path,previous):
            if result.score>=ceiling:return
            if index==len(order):
                result.evaluated+=1
                if poll and result.evaluated%512==0:poll()
                score=evaluate(state,rules,spent_flow=len(path)-(len(state)-len(board)) if rules.guide_rack else 0)
                if score>result.score or (score==result.score and len(path)<len(result.moves)):
                    result.score,result.moves=score,path
                return
            name=order[index]
            candidates=([(Move(name,p.x,p.y),frozenset()) for p in state if BUILD[p.name][2]>0] if name in FLOW
                        else positions[name])
            for m,area in candidates:
                coord=(m.x,m.y,m.turned)
                if previous and not place_before_rotate and (coord<previous or (name in BUILD and coord==previous)):continue
                if area&taken:continue
                same=index+1<len(order) and order[index+1]==name
                occupied=taken|square(m) if m.name in BUILD else taken
                visit(index+1,apply(state,m),occupied,path+(m,),coord if same else None)
            next_index=index+1
            while next_index<len(order) and order[next_index]==name:next_index+=1
            visit(next_index,state,taken,path,None)
        visit(0,board,frozenset().union(*(square(p) for p in board)),(),None)
        return result
    pool = [(board,(),evaluate(board,rules))]
    initial = pool[0][2]
    complete, evaluated = True, 1
    for name in order:
        placements = positions.get(name,())
        choices = {}
        for state, path, score in pool:
            if poll:poll()
            occupied = frozenset().union(*(square(p) for p in state))
            moves = ([Move(name,p.x,p.y) for p in state if BUILD[p.name][2]>0] if name in FLOW
                     else [m for m,area in placements if not area & occupied])
            for move in [None]+moves:
                nxt = apply(state,move) if move else state
                key = tuple(sorted(nxt,key=lambda p:(p.x,p.y)))
                route = path+(move,) if move else path
                spent=len(route)-(len(nxt)-len(board)) if rules.guide_rack else 0
                if rules.guide_rack:key=(key,spent)
                if key in choices:continue
                val = evaluate(nxt,rules,spent_flow=spent) if move else score
                evaluated += int(move is not None)
                choices[key] = (nxt,route,val)
        # Prefer fewer plays for equal terminal scores. On partial boards preserve
        # adjacency potential for cards still to come by retaining distinct layouts.
        pool = sorted(choices.values(),key=lambda item:(-item[2],len(item[1])))
        if len(pool)>width:
            complete = False
            pool = pool[:width]
    _, moves, score = pool[0]
    return Plan(score,moves if score>initial else (),complete or score>=ceiling,evaluated)

