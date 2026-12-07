"""Play two excerpts from independent v103 arena runs using the live reaction rules."""
import json
from pathlib import Path

from pet_reactions import Reactions, REST

EXAMPLES = (("种子42 · 达标后换牌", "pet_replay_42.json", "reach"),
            ("种子4321289 · 换牌追钢", "pet_replay.json", "steel"))
PHASE = {"route": 1, "play": 2, "reward": 3, "shop": 4, "pack": 4, "failed": 7}
OPS = {"start":"开局", "place":"落牌", "discard":"换牌", "flow":"给客流", "settle":"结算",
       "finish":"结束本关", "move_building":"移动建筑", "open_shop":"进入商店", "reroll":"刷新货架"}


def replay_clip(example, name):
    _, filename, focus = EXAMPLES[example]
    run = json.loads(Path(__file__).with_name(filename).read_bytes())
    brain = Reactions(name)
    if isinstance(focus,int):
        return recorded_clip(run[focus],brain)
    pivot = next(s["step"] for s in run["steps"] if (s["thought"] or {}).get("kind") == focus)
    clip = []
    for s in run["steps"]:
        step, stage, action = s["step"], s["stage"], s["policy_action"]
        op, ticket = action[0], str(step)
        identity = dict(host="arena", run_id=run["seed"], act=s["act"], floor=stage)
        ready = dict(identity, status="ready", observation=ticket, revision=step, blind=s["blind"],
                     phase=PHASE[s["phase"]], blind_score=s["blind_score"], policy_action=action,
                     thought=s["thought"], item={"name":name(s["card"]) if s["card"] else ""})
        first = brain.read(ready)
        brain.read(dict(status="dispatch_started", ticket=ticket, action={"observation_ticket":ticket}))
        phase = PHASE.get(s["phase_after"])
        last = brain.read(dict(identity, status="outcome", ticket=ticket, phase=phase,
                               passed=phase==3, blind_score=s["bank_after"],
                               result=dict(status="observed", booked_score_delta=s["delta"])))
        if step < pivot-1:
            continue
        move = OPS.get(op, op)
        card = ready["item"]["name"]
        if op == "discard":
            move += f"{len(action)-1}张"
        elif op == "place":
            move += f" · {card} ({action[2]}, {action[3]})"
        meta = f"种子{run['seed']} · 第{stage}关 · 第{step}步"
        f = s["thought"] or {}
        detail = ""
        if f.get("kind") == "reach":
            detail = "已知牌序　" + "、".join(name(n) for n in f["known"])
        elif f.get("kind") == "steel":
            detail = f"预计手持钢牌　{f['held']} → {f['projected_held']} 张"
        elif f.get("kind") == "settle":
            detail = f"本手预计　{f['estimate']:,} 分"
        elif f.get("kind") == "place":
            detail = f"比较 {f['compared']} 个摆法　该摆法预计 {f['estimate']:,} 分"
        clip.append((first or REST, meta, move, detail, f.get("rule") or "v103.choose"))
        if op == "settle" or last is not None:
            receipt = (f"本手结算　{s['delta']:,} 分　／　本关累计　{s['bank_after']:,} 分"
                       if op == "settle" else "已进入商店" if phase == 4 else "")
            clip.append((last or REST, meta, "模拟实测", receipt, "arena · action trace"))
        if op == "open_shop" and step > pivot:
            break
    return clip


def recorded_clip(episode, brain):
    clip=[]
    for shot in episode["shots"]:
        row,post=shot["ready"],shot["outcome"]
        cue=brain.read(row)
        op=(row.get("policy_action") or [row["action"]["op"]])[0]
        move={"buy_card":"购买","buy_pack":"选购卡包","open_pack_ui":"打开卡包","sell_joker":"卖牌",
              "pack_take":"包内选牌","move_joker":"调整策略栏"}.get(op,OPS.get(op,op))
        item=(row.get("item") or {}).get("name")
        meta=f"第{(row['act']-1)*3+row['blind']+1}关 · 修订{row['revision']}"
        f=row.get("thought") or {}
        ref=f"{episode['session']} · L{shot['line']}"
        detail=f.get("rule") or ""
        if f.get("kind")=="payout":
            detail=f"剩余{row['plays']}次结算　预计收益 {f['before']:g} → {f['after']:g} 金"
        if op=="reroll":
            detail=f"当前持有欢迎您再来 · {'是' if 'WelcomeBack' in (row.get('rack_cards') or []) else '否'}"
        clip.append((cue or REST,meta,move+(" · "+item if item else ""),detail,ref))
        brain.read(dict(status="dispatch_started",ticket=post["ticket"],action={"observation_ticket":row["observation"]}))
        result=brain.read(post)
        if result or op=="move_joker":
            clip.append((result or REST,meta,"实机后态核实","槽序已核对" if op=="move_joker" else "",ref))
    return clip
