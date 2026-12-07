"""Turn the public Anomaly event journal into native observation/action/outcome samples."""
from itertools import groupby
from game_knowledge import catalog, identity, reference
import argparse
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import time

try:
    import anomaly_journal as journal
except ModuleNotFoundError:
    sys.path.insert(0,str(Path(__file__).resolve().parent.parent))
    import anomaly_journal as journal

NUMBERS = {"phase":"phase","revision":"revision","hand":"hand_count","discards":"discards",
           "effects":"effects","draw":"draw","blindType":"blind_type","boss":"boss",
           "mode":"mode","difficulty":"difficulty"}
INPUTS = ("phase","hand_count","discards","effects","draw","blind_type","boss","mode",
          "difficulty","score","target")
BOUNDARIES = {"native ready","snapshot ready","activity unavailable","lifecycle","mode"}
def integer(x):
    return int(x) if isinstance(x,str) and re.fullmatch(r"-?\d{1,20}",x) else None

def pair(text):
    match=re.fullmatch(r"(\d{1,20})/(\d{1,20})",text or "")
    return tuple(map(int,match.groups())) if match else (None,None)

def state(event):
    f=event["fields"]
    s={name:integer(f.get(k)) for k,name in NUMBERS.items()}
    s["score"],s["target"]=pair(f.get("score"))
    return s

def make_row(req, details, following):
    pre=state(req)
    f=req["fields"]
    typ=integer(f.get("type"))
    grouped={}
    for e in details:
        grouped.setdefault(e["event"],[]).append(e)
    cards={}
    ambiguous=False
    for e in grouped.get("hand action",[]):
        field=e["fields"]; uid=field.get("id")
        if integer(field.get("type"))!=typ or not uid or not field.get("card"):
            ambiguous=True;continue
        card=dict(id=uid,card=field["card"],catalog=identity(field["card"]),base_capacity=integer(field.get("baseCapacity")))
        if uid in cards and cards[uid]!=card: ambiguous=True
        cards[uid]=card
    inventory=list(cards.values())
    pre["reported_hand"]=inventory
    pre["hand_membership_complete"]=not ambiguous and pre["hand_count"]==len(inventory)
    # A producer dumps these alongside its choice. Keep decision-time facts and the
    # chosen flags on different sides of the training interface.
    receipts=[{"sequence":e["sequence"],"type":integer(e["fields"].get("type")),
               "status":integer(e["fields"].get("status"))} for e in grouped.get("receipt",[])]
    receipts_match=bool(receipts) and all(r["type"]==typ and r["status"]==0 for r in receipts)
    next_state=state(following) if following else None
    later=next_state and next_state["revision"] is not None and pre["revision"] is not None and next_state["revision"]>pre["revision"]
    outcomes=grouped.get("settlement",[])
    reward=None
    after=None
    if typ==13 and len(outcomes)==1:
        e=outcomes[0]; fields=e["fields"];total,goal=pair(fields.get("total"))
        delta=integer(fields.get("score"))
        after=dict(sequence=e["sequence"],stage=fields.get("stage"),score=total,target=goal,
                   reported_score_delta=delta,passed=integer(fields.get("passed")))
        if (receipts_match
                and pre["phase"]==2 and delta is not None and delta>=0 and pre["score"] is not None
                and goal is not None and goal==pre["target"] and total==pre["score"]+delta):
            reward=delta
    shop=grouped.get("shop",[])
    quotes=[{"kind":e["event"],"sequence":e["sequence"],"fields":e["fields"]} for e in details
            if e["event"] in ("offer","building offer","pack offer","coupon offer")]
    for quote in quotes:
        fields=quote["fields"]
        code=fields.get("card") or re.split(r"\s+price=",next(e["message"] for e in details if e["sequence"]==quote["sequence"]).partition(":")[2].strip())[0]
        quote["catalog"]=reference(code,{"building offer":"building","offer":"joker","coupon offer":"coupon","pack offer":"pack"}[quote["kind"]])
    action=dict(origin="b1ank.city-paver",type=typ,policy_action=integer(f.get("policyAction")),
                diagnostics=[{"event":e["event"],"sequence":e["sequence"],"fields":e["fields"]} for e in details
                    if e["event"] in ("hand action","strategic placement","targeted empower","buy card","arrange strategy order")])
    rack=[]
    for e in grouped.get("owned",[]):
        raw=e["message"].partition(":")[2].strip().split(" ",1)[0]
        rack.append(dict(sequence=e["sequence"],catalog=identity(raw,"joker"),fields=e["fields"]))
    terrain=[dict(sequence=e["sequence"],buildable=integer(e["fields"].get("buildable")),
                 total=integer(e["fields"].get("terrainTotal"))) for e in grouped.get("placement plan",[])]
    return dict(schema="anomaly.native-sample.v1",source="anomaly_runtime_log",session=req["session"],
                generation=req["plugin_generation"],sequence=req["sequence"],timestamp=req["timestamp"],
                observation=pre,action=action,receipts=receipts,receipt_correlation="same_request_window_and_type" if receipts_match else None,
                shop_reports=[{"sequence":e["sequence"],"fields":e["fields"]} for e in shop],offer_reports=quotes,
                rack_reports=rack,terrain_reports=terrain,terrain_cells=None,
                settlement=after,score_reward=reward,next_request_observation=next_state if later else None,
                next_request_sequence=following["sequence"] if later else None,terminal=None,
                evidence_sequences=[req["sequence"],*[e["sequence"] for e in details]])

def samples(events):
    # A conflicting primary key is a break in the evidence chain. Never choose a copy.
    keys={}
    for e in events:
        if e.get("source")!="citypaver_diagnostic":continue
        key=(e["session"],e["plugin_generation"],e["sequence"])
        if key not in keys:keys[key]=e
        elif keys[key]!=e:keys[key]=None
    for _,batch in groupby(sorted(keys,key=lambda k:(k[0],str(k[1]),k[2])),lambda k:k[:2]):
        request=None; details=[]
        for key in batch:
            e=keys[key]
            if e is None or e["event"] in BOUNDARIES or e["event"]=="request":
                if request:
                    yield make_row(request,details,e if e and e["event"]=="request" else None)
                request=e if e and e["event"]=="request" else None
                details=[]
            elif request:details.append(e)
        if request:yield make_row(request,details,None)

def read_events(logs):
    found=False
    for p in sorted(logs.glob("anomaly-runtime*")):
        if not p.is_file() or not any(ext in p.name for ext in (".jsonl",".log")):continue
        found=True
        with p.open("rb") as f:
            for line in f:
                if not line.endswith(b"\n"):continue
                e=journal.parse(line)
                if e: yield e
    if not found:raise FileNotFoundError(f"未找到 Anomaly 宿主日志 {logs}")

def write_atomic(path, iterable):
    path.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.NamedTemporaryFile("w",encoding="utf-8",dir=path.parent,delete=False) as f:
        tmp=Path(f.name)
        try:
            for obj in iterable:
                f.write(json.dumps(obj,ensure_ascii=False,separators=(",",":"),allow_nan=False)+"\n")
        except BaseException:
            f.close();tmp.unlink(missing_ok=True);raise
    try:os.replace(tmp,path)
    finally:tmp.unlink(missing_ok=True)

def training_examples(rows):
    for r in rows:
        if r["score_reward"] is None:continue
        obs=r["observation"]
        yield dict(sample=[r["session"],r["generation"],r["sequence"]],task="predict_booked_settlement_delta",
                   # Missing values have an explicit mask. No post-action scores are features.
                   features={k:obs[k] for k in INPUTS},observed={k:obs[k] is not None for k in INPUTS},
                   card_ids=[c["catalog"] for c in obs["reported_hand"]],
                   complete_hand=obs["hand_membership_complete"],terrain_cells=r["terrain_cells"],
                   native_action=r["action"]["type"],target=r["score_reward"])

def convert(logs,output):
    rows=list(samples(read_events(logs)))
    examples=list(training_examples(rows))
    write_atomic(output/"native-requests.jsonl",rows)
    write_atomic(output/"settlement-training.jsonl",examples)
    write_atomic(output/"cards-608116.jsonl",
                 (dict(kind=c.kind,row_id=c.row_id,name=c.name,rules=c.raw) for c in catalog()))
    return dict(requests=len(rows),score_examples=len(examples),hand_lists=sum(r["observation"]["hand_membership_complete"]
        and bool(r["observation"]["hand_count"]) for r in rows),shop_windows=sum(bool(r["shop_reports"]) for r in rows),
        generations=len({(r["session"],r["generation"]) for r in rows}))

class HostFeed:
    """Follow only the current host's structured records; archives never drive a live action."""
    def __init__(self,logs,pid):
        self.path=logs/"anomaly-runtime.jsonl";self.pid=pid
        self.file_id=None;self.pos=0
        if self.path.exists():
            st=self.path.stat();self.file_id=st.st_ino;self.pos=st.st_size

    def poll(self):
        try:f=self.path.open("rb")
        except FileNotFoundError:return []
        events=[]
        with f:
            st=os.fstat(f.fileno())
            if self.file_id!=st.st_ino or st.st_size<self.pos:self.pos=0
            self.file_id=st.st_ino;f.seek(self.pos)
            for _ in range(4000):
                line=f.readline()
                if not line.endswith(b"\n"):break
                self.pos=f.tell()
                try:raw=json.loads(line)
                except ValueError:continue
                if not isinstance(raw,dict) or raw.get("pid")!=self.pid:continue
                event=journal.parse(line)
                if event and event["source"]=="citypaver_diagnostic":events.append(event)
        return events

class NativeWindow:
    """Incremental partial business observation from this host's native I/O."""
    def __init__(self):
        self.data=None;self.at=0;self.origin=None

    def accept(self,e):
        origin=(e["session"],e["plugin_generation"])
        if origin!=self.origin or e["event"] in BOUNDARIES:
            self.data=None;self.origin=origin
        f=e["fields"];kind=e["event"]
        if kind=="request":
            self.data=dict(**state(e),request_sequence=e["sequence"],native_type=integer(f.get("type")),
                           hand_by_id={},reported_rack=[],quotes=[],terrain_counts=None,wallet=None)
        elif self.data is None:return
        elif kind=="hand action" and integer(f.get("type"))==self.data["native_type"] and f.get("id") and f.get("card"):
            self.data["hand_by_id"][f["id"]]=identity(f["card"])
        elif kind=="owned":
            raw=e["message"].partition(":")[2].strip().split(" ",1)[0]
            self.data["reported_rack"].append(identity(raw,"joker"))
        elif kind in ("offer","building offer","pack offer","coupon offer"):
            raw=f.get("card") or e["message"].partition(":")[2].strip().split(" price=",1)[0]
            label={"offer":"joker","building offer":"building","pack offer":"pack","coupon offer":"coupon"}[kind]
            self.data["quotes"].append(dict(**reference(raw,label),price=integer(f.get("price"))))
        elif kind=="placement plan":
            self.data["terrain_counts"]={k:integer(f.get(k)) for k in ("occupied","buildable","terrainTotal")}
        elif kind=="shop":self.data["wallet"]=integer(f.get("money"))
        elif kind=="settlement":
            self.data["score"],self.data["target"]=pair(f.get("total"))
            self.data["stage"]=f.get("stage")
        else:return
        self.at=time.monotonic()

    def current(self):
        return self.data if self.data and 0<=time.monotonic()-self.at<3 else None

if __name__=="__main__":
    p=argparse.ArgumentParser();p.add_argument("--logs",type=Path,default=journal.DEFAULT_LOGS)
    p.add_argument("--out",type=Path,required=True);a=p.parse_args()
    print(json.dumps(convert(a.logs,a.out),ensure_ascii=False))
