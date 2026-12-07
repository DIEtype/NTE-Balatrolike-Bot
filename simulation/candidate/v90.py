"""Black Feather N10. Decisions use this frame and the current game's public history."""
from collections import Counter, defaultdict
from math import log, log1p
TRAINER_PROFILE = "black_feather_n10_draw_no_phantom_no_land_v1"
OPENING_GROWTH = 1.0
RESERVE = 15

def name(item):
    return item.get("card") or item.get("CardID", "")

def identity(item):
    return item.get("id") or item.get("InstanceID")

def effects(item):
    return item.get("effects") or item.get("AttachEffects") or []

def by_id(items):
    return {identity(i):i for i in items}

def has(item, *values):
    return any(v in effects(item) for v in values)

# Expected ordinary-board contribution of an available strategy.
CHIPS = dict(SpareRoom=80,MicroDistrict=65,CityObserver=62,RoadsideShops=72,ToolkitJoker=44,
            WorkingCapital=0,PickySelection=240,IceCream=80,EarlyShowing=30,PlayJoker=75,
            ClearanceSale=38,ComboMeal=18,GluttonJoker=25,GreenOasis=20,StreetPerformance=26,
            ArrivalTraffic=55,EcoNetwork=38,HighRiseJoker=22,EmptyLand=32,WarmupShow=20)
MULT = dict(ViralHit=1.7,LessIsMore=1.9,BookendEcho=1,CityLightShow=1.8,PopUpCraze=1.6,
            StationPartnership=.6,BoxOfficeChampion=1.4,GrandOpening=.5,
            StrengthInNumbers=1.4,Swashbuckler=1.2,FoodStreet=.5,CrowdFrenzy=.75,
            Biodiversity=.8,NightEconomy=.8,MysticSummit=.5,ShootTheMoon=.25,WrathfulJoker=.55,
            GreedyJoker=.65,LustyJoker=.65,CreditTerms=.65,TransitKing=.6,FullLoadLine=1,
            SynergyMaster=.5,HighRiseJoker=.5,GoldenHours=.4,GourmetFrenzy=.6)
XMULT = dict(Ramen=1.8,FirstCharge=1.45,LastStand=1.65,OnePunch=2.05,CommercialEmpire=1.05,
             CoreTeam=1.2,SmallThingsAddUp=1.35,RestaurantGroup=1.1,PuzzleGame=1.2,
             BigSpender=1.45,HeadlineStar=1.2,FlagshipStore=1.1)
ECON = dict(ImportantCustomer=1.0,CommercialBank=.55,Consumerism=.65,ComparisonShopper=.52,
            DelayedGratification=.53,GoldenJoker=.46,GreenCredit=.30,TenantSubsidy=.35,
            MailInRebate=.10,MerchSales=.10,BigIsGood=.12)
GROWTH = {"GreenJoker","HologramProjection","WelcomeBack","FinancialAdvisor","NewTransitRoute",
          "BrandExpansion","GreenArchive","TourBuzz"}
BUILD_PRICE=dict(CommuHouse=4.5,WishFountain=3.1,Metro=4.1,BikeStation=2.0,Arcade=1.0,Gacha=1.5,
                 OneCafe=1,Takoyaki=1.4,StreetShop=1.8,LittleGreen=1.0,DeskGame=3.3,
                 Bread=3.5,CityGarden=3.4,ThemePark=3.2,InvestCenter=2.2,GreenHall=1.9,
                 LoanCenter=2.5,BrandHotel=2.4,TrafficStation=2.6,Cinema=2.3)
TRAFFIC={"BikeStation","Metro","CommuHouse"}
FLOW_SINK={"Gacha","ThemePark","Bread","Cinema","BrandHotel","DeskGame","InvestCenter","LoanCenter"}
PLACE_BASE=dict(BikeStation=48,Metro=57,CommuHouse=62,StreetShop=43,LittleGreen=14,OneCafe=32,
                Gacha=40,Arcade=33,Takoyaki=26,ThemePark=53,DeskGame=47,Bread=46,CityGarden=42,
                LoanCenter=38,BrandHotel=45,InvestCenter=40,TrafficStation=28)
COUPONS=dict(CouponSlot=1.1,CouponSlotPlus=1.3,CouponDiscount=.96,CouponDiscountPlus=1.15,
             CouponInterest=1.05,CouponInterestPlus=1.4,CouponBonus=1.15,CouponBonusPlus=1.2,
             CouponReroll=.88,CouponRerollPlus=1.25,CouponHandSize=.65,CouponHandSizePlus=.6,
             CouponDiscard=.48,CouponDiscardPlus=1.32)

class Foundation:
    def __init__(self):
        self.last_score = 0
        self.score_rate = 1
        self.reorder_stage = None
        self.stage = 0
        self.last_phase = None

    def choose(self,state,legal):
        groups=defaultdict(list)
        for a in legal:
            groups[a[0]].append(a)
        phase=state.get("phase")
        self.stage=(state.get("act",1)-1)*3+state.get("blind",0)+1
        if phase=="route":
            tags=state.get("route_tags") or []
            blind=state.get("blind",0)
            tag=tags[blind] if 0<=blind<len(tags) else ""
            cash=state.get("cash",0)
            good=(tag=="tag_negative" or tag=="tag_economy" and cash>=13 or
                  tag=="tag_investment" and self.stage<=18 or
                  tag=="tag_handy" and state.get("hands",0)>18 or
                  tag=="tag_garbage" and state.get("unused",0)>18 or
                  tag=="tag_speed" and state.get("skips",0)>=4 or
                  tag in ("tag_polychrome","tag_holographic","tag_foil") and self.stage<=5)
            if groups["skip"] and self.stage>2 and self.stage<42 and good and (self.stage<3 or self.stage_score>=state.get("target",0)*2.0 or tag=="tag_economy" and cash>60) and (self.stage>2 or (self.stage==1 and tag in ("tag_polychrome","tag_foil","tag_holographic","tag_investment")) ) and not (self.stage==2 and not state.get("rack")):
                return groups["skip"][0]
            return groups["start"][0]
        if phase=="play":
            return self.play(state,groups)
        if phase=="shop" or phase=="pack":
            return self.market(state,groups,phase)
        return legal[0]

    def play(self,s,g):
        b=s.get("board") or {}
        placed=b.get("buildings") or []
        hand=by_id(b.get("hand") or [])
        targets=by_id(placed)
        rack_names={name(i) for i in s.get("rack") or []}
        score=b.get("CurrentBlindScore",0)
        if g["finish"] and score>=1_100_000_000:
            return g["finish"][0]
        if g["finish"] and self.stage<24 and score<30_000_000 and "NewTransitRoute" not in rack_names:
            return g["finish"][0]
        seq=b.get("draw_sequence")
        drawn=seq[0].get("card","") if seq else ""
        first_discard=not b.get("DiscardActions",0)
        # A single discarded building while StreetShop is on board receives a permanent effect.
        if first_discard and any(name(i)=="StreetShop" for i in placed) and g["discard"]:
            cand=[a for a in g["discard"] if a[1] in hand and name(hand[a[1]]) in PLACE_BASE and
                  not has(hand[a[1]],1,2,4,5,7,8,9,10,11,12,"Silver","Hologram","Galaxy","Steel")]
            if cand and (drawn or len(placed)>=4):
                return min(cand,key=lambda a:PLACE_BASE.get(name(hand[a[1]]),20))
        coords=[(x.get("X",0),x.get("Y",0)) for x in b.get("AvailableCells") or s.get("cells") or []]
        cx=sum(x for x,y in coords)/max(1,len(coords));cy=sum(y for x,y in coords)/max(1,len(coords))
        if g["place"]:
            def val(a):
                card=hand.get(a[1],{})
                n=name(card)
                val=PLACE_BASE.get(n,26)
                if has(card,"Silver","Hologram",7,8): val+=14
                if n=="StreetShop" and first_discard: val+=38
                if n in TRAFFIC: val-=10*sum(name(i) in TRAFFIC for i in placed)
                if has(card,"Steel",9): val-=8
                x,y=a[2:4]
                adj=[name(i) for i in placed if abs(i.get("GridX",0)-x)+abs(i.get("GridY",0)-y)==1]
                central=2-abs(cx-x)-abs(cy-y)
                loc=central*(3 if n in TRAFFIC else (-2 if n in ("Takoyaki","LittleGreen","StreetShop") else 1))
                loc+=sum(4 if ((m in TRAFFIC) != (n in TRAFFIC)) else 1 for m in adj)
                if n in ("Gacha","Arcade") and ("Arcade" if n=="Gacha" else "Gacha") in adj:loc+=8
                if n in ("OneCafe","Takoyaki") and ("Takoyaki" if n=="OneCafe" else "OneCafe") in adj:loc+=5
                return val+loc
            return max(g["place"],key=val)
        for key in ("upgrade","empower_upgrade","flow","effect","flow_random"):
            if g[key]:
                return max(g[key],key=lambda a: (20 if name(targets.get(a[-1],{})) in FLOW_SINK else 0)
                           - targets.get(a[-1],{}).get("OwnFlow",0) + (5 if name(targets.get(a[-1],{}))=="Arcade" else 0))
        if g["discard"] and seq and len(placed)<8:
            return min(g["discard"],key=lambda a:PLACE_BASE.get(name(hand.get(a[1],{})),0))
        return (g["settle"] or g["finish"])[0]

    def stats(self,item,s,owned):
        n=name(item); cash=s.get("cash",0)
        chips=CHIPS.get(n,0); mult=MULT.get(n,0); xm=XMULT.get(n,1); eco=ECON.get(n,0)
        stage=self.stage
        pc=float(item.get("PermanentChipsBonus",0) or 0)
        pm=float(item.get("PermanentMultBonus",0) or 0)
        px=float(item.get("PermanentXMultBonus",0) or 0)
        if n=="WorkingCapital":chips=max(1,cash//10)*25
        if n=="Tycoon":mult=max(1,cash//10)*.7
        if n=="StrengthInNumbers":mult=(len(s.get("rack") or [])+.5)*.3
        if n=="Swashbuckler":mult=sum(i.get("sell",1) or 1 for i in s.get("rack") or [])*.1
        if n=="CityLightShow":mult=min(5,1.2+stage*.10)
        if n=="RefinedLifestyle":xm=1+.2*sum(bool(effects(i)) for i in s.get("deck") or [] if i.get("kind")=="Building")
        if n=="WelcomeBack":mult=1.8;eco=.38
        if n=="FinancialAdvisor":mult=1.2;eco=.32
        if n=="NewTransitRoute":mult=.7;eco=.22
        if n=="GreenJoker":xm=1.45;eco=.68
        if n=="HologramProjection":xm=1.25;eco=.36
        if n=="GreenArchive":mult=.4;eco=.20
        if n=="TourBuzz" or n=="BrandExpansion":mult=.35;eco=.15
        if n in GROWTH and stage<=12 and not owned:eco*=OPENING_GROWTH
        if n=="OnePunch":eco-=.6
        if n=="OniWarrior":eco-=2
        if n=="ImportantCustomer":eco+=.2 if cash>=20 else 0
        if n=="ComparisonShopper" and "CouponRerollPlus" in (s.get("coupons") or []):eco*=.4
        if has(item,"Hologram",2):mult+=1
        if has(item,"Silver",11):chips+=50
        if has(item,"Galaxy",13):xm*=1.5
        if has(item,"GalaxyRetrigger",24):mult*=1.8;chips*=1.8;xm*=xm
        return max(0,chips+pc),max(0,mult+pm),max(.3,xm+px),eco

    def rack_value(self,items,s):
        # Put additive sources first. For planning, copying may take the strongest visible source.
        stats=[self.stats(i,s,True) for i in items if name(i) not in ("Blueprint","Brainstorm")]
        chips,mult,xm,eco=130,1.3,1,0
        for c,m,x,e in stats:chips+=c;mult+=m;xm*=x;eco+=e
        value=log(chips*mult*xm)+eco
        for i in items:
            if name(i) in ("Blueprint","Brainstorm"):
                value+=max([.21]+[log((chips+c)/chips*(mult+m)/mult*x)+e*.6 for c,m,x,e in stats])
        return value

    def market(self,s,g,phase):
        shop=s.get("shop") or {};pack=s.get("pack") or {}
        rack=s.get("rack") or [];deck=s.get("deck") or [];cash=s.get("cash",0)
        if phase=="pack" and ("Phantom" in str(pack.get("config","")) or "Spectral" in str(pack.get("config",""))):
            return g["pack_skip"][0]
        if g["select_theme"]:
            themes={identity(i):i for i in (pack.get("themes") or []) if isinstance(i,dict)}
            def theme_value(a):
                desc=str(themes.get(a[1],a[1]))
                ranks=("Consumption","Transport","Entertainment","Nature","Dining") if "Joker" in str(pack.get("config","")) else ("Transport","Entertainment","Nature","Dining","Consumption")
                return max([5-i for i,n in enumerate(ranks) if n in desc] or [0])
            return max(g["select_theme"],key=theme_value)
        initial=self.rack_value(rack,s)
        sales={a[1]:a for a in g["sell_joker"]}
        cardkey="pack_take" if phase=="pack" else "buy_card"
        available={a[1]:a for a in g[cardkey]}
        choices=pack.get("candidates",[]) if phase=="pack" else shop.get("offers",[])
        opts=[]
        base_slots=s.get("base_slots") or 6
        full=sum(not has(i,"NegativeFilm",10) for i in rack)>=base_slots
        for item in choices or []:
            n=name(item);price=item.get("price") or 0;kind=item.get("kind")
            act=available.get(identity(item))
            if kind=="Joker":
                r=rack+[item];score=self.rack_value(r,s)-initial
                if n in GROWTH and self.stage<=12:score+=(OPENING_GROWTH-1)*.65
                if (full and not has(item,"NegativeFilm",10)) or (not act and price<=cash and full):
                    swaps=[(self.rack_value(r[:j]+r[j+1:],s)-initial,sales[identity(old)]) for j,old in enumerate(rack) if identity(old) in sales and not has(old,"NegativeFilm",10)]
                    if not swaps:continue
                    score,act=max(swaps,key=lambda p:p[0]);score-=.09
                if has(item,"NegativeFilm",10):score+=.4
            elif kind=="Building":
                counts=Counter(name(i) for i in deck)
                score=(BUILD_PRICE.get(n,1)-1.35)*.27 - max(0,len(deck)-8)*.065 - counts[n]*.28
                if has(item,"Silver","Hologram","Galaxy",7,8,9):score+=.38
                if any(name(i)=="HologramProjection" for i in rack):score+=.16
            else:score=-.8
            reserve=min(115,14+self.stage*4.0)
            if cash>80:reserve=max(reserve,cash*.45)
            score-=price*(.012 if cash-price>reserve else .070)
            if cash-price<reserve and self.stage_score>2.2*s.get("target",100):score-=.26
            if price==0:score+=.35
            if kind=="Building":
                score-=.9
                if has(item,2,11,13):score+=.8
            if cash-price<reserve and len(rack)>=2 and self.stage_score>2.5*s.get("target",100):score-=.4
            if cash-price<16 and kind=="Building":score-=.35
            if cash-price<18 and len(rack)>=2:score-=.25
            if act and score>.045:opts.append((score,act))
        if phase=="pack":
            return max(opts,key=lambda p:p[0])[1] if opts else g["pack_skip"][0]
        for i in shop.get("coupons") or []:
            a=next((a for a in g["buy_coupon"] if a[1]==identity(i)),None)
            if a and (cash-(i.get("price") or 0)>=max(43,min(125,self.stage*5)) or
                      (name(i)=="CouponInterestPlus" and cash>=23)):
                score=COUPONS.get(name(i),0)-max(0,24-cash)*.035
                if self.stage<=4 and cash<25 and (len(rack)<2 or self.stage_score<2*s.get("target",100)):score-=1.65
                if score>.05:opts.append((score,a))
        for i in shop.get("packs") or []:
            a=next((a for a in g["buy_pack"] if a[1]==identity(i)),None)
            if not a:continue
            n=name(i);cost=i.get("price",4)
            if "Joker" in n:
                score=(.67 if len(rack)<3 else .10)+(.12 if "Super" in n or "Large" in n else 0)
            elif "Building" in n:score=.27-max(0,len(deck)-8)*.11
            else:continue
            score-=cost*.021+max(0,min(30,6+self.stage*2)-(cash-cost))*.060
            if len(rack)<2 and "Joker" in n:score+=.28
            if "Building" in n:score-=.9
            if "Joker" in n and self.stage_score<1.8*s.get("target",100) and len(rack)<5:score+=.43
            if score>.065:opts.append((score,a))
        if opts:return max(opts,key=lambda p:p[0])[1]
        quote=shop.get("quote",5)
        wealth=any(name(i) in ("WorkingCapital","Tycoon") for i in rack)
        threshold=min(135,13+self.stage*(5.5 if wealth else 3.8)) if self.stage<=24 else min(450,70+self.stage*(5 if wealth else 1))
        if self.stage_score<1.65*s.get("target",100) and not wealth:threshold=8
        if self.stage_score<1.2*s.get("target",100) and not wealth:threshold=4
        if self.stage<=3 and (not rack or self.stage_score<1.35*s.get("target",100)):threshold=7
        if g["reroll"] and (quote==0 or cash-quote>=threshold and quote<=max(7,cash*.13)):
            return g["reroll"][0]
        # Sort additive cards before multiplication and align copies with a strong multiplier.
        if g["move_joker"] and self.reorder_stage!=self.stage:
            def order(item):
                c,m,x,e=self.stats(item,s,True)
                return (x>1.05,x,m)
            base=sorted((i for i in rack if name(i) not in ("Blueprint","Brainstorm")),key=order)
            if base:
                best=max(base,key=lambda i:self.stats(i,s,True)[2]+.07*self.stats(i,s,True)[1])
                blue=[i for i in rack if name(i)=="Blueprint"]
                brain=[i for i in rack if name(i)=="Brainstorm"]
                if brain:
                    base.remove(best);base.insert(0,best)
                idx=base.index(best);orderlist=base[:idx]+blue+[best]+base[idx+1:]+brain
                for j,(old,new) in enumerate(zip(rack,orderlist)):
                    if identity(old)!=identity(new):
                        action=next((a for a in g["move_joker"] if a[1:]==(identity(new),j) or list(a[1:])==[identity(new),j]),None)
                        if action:return action
                self.reorder_stage=self.stage
        return g["skip_shop"][0]

# The rule function prices the visible board. Random effects use a fixed central branch.
# Neither the environment generator nor future shop and draw state is consulted.
try:
    from card_events import settlement as rule_settlement
except ImportError:
    rule_settlement = None

class CentralBranch:
    def random(self):return .5
    def choice(self, options):return options[len(options)//2]
    def uniform(self,left,right):return (left+right)/2
    def randint(self,left,right):return (left+right)//2
    def randrange(self,start,stop=None,step=1):
        seq=range(start) if stop is None else range(start,stop,step)
        return seq[len(seq)//2]
    def getrandbits(self,bits):return 1
    def choices(self, options, weights=None, k=1, **kwargs):return [self.choice(options)]*k
    def sample(self,options,k):return list(options)[:k]
    def shuffle(self,options):pass

BRANCH=CentralBranch()
def estimate(board):
    if rule_settlement is None:return None
    # The scorer applies temporary progress to the copy. Preserve all observed instances.
    sample=dict(board)
    for key in ("rack","buildings","hand","permanent"):
        sample[key]=[dict(i) for i in board.get(key) or []]
    sample["draw_sequence"]=[]
    try:
        result=rule_settlement(sample,BRANCH)
        return result
    except (ValueError,TypeError,IndexError,KeyError,AttributeError,ArithmeticError):
        return None

def chip_score(board):
    result=estimate(board)
    if result is None:return 0
    return max(0,result["score"])

def ai_rack(i,j):
    obj=dict(i,CardID=name(i),InstanceID=identity(i),AttachEffects=effects(i),SlotIndex=j)
    return obj

def sim_place(b,a,item):
    new=dict(item,GridX=a[2],GridY=a[3],OwnFlow=0,SettlementRoundsOnBoard=0,SettlementCountThisRound=0)
    if len(a)>4:new["bPlacementRotated"]=bool(a[4])
    return dict(b,buildings=[*(b.get("buildings") or []),new],hand=[i for i in b.get("hand") or [] if identity(i)!=a[1]])

def sim_flow(b,a):
    hand=by_id(b.get("hand") or [])
    amt=80 if name(hand.get(a[1],{}))=="FlowLarge" else 40
    return dict(b,buildings=[dict(i,OwnFlow=i.get("OwnFlow",0)+amt) if identity(i)==a[2] else i for i in b.get("buildings") or []],
                hand=[i for i in b.get("hand") or [] if identity(i)!=a[1]],EffectCardsUsedSinceSettlement=b.get("EffectCardsUsedSinceSettlement",0)+1)

class Policy(Foundation):
    def __init__(self):
        super().__init__()
        self.recent_board=None
        self.planned_moves=0
        self.at_stage=0
        self.max_round=0
        self.value_cache={}
        self.stage_score=0

    def play(self,s,g):
        b=s.get("board") or {}
        if self.stage<=8 and self.classic(b):
            plan=self.classic_action(s,b,g)
            if plan:return plan
        if self.at_stage!=self.stage:
            self.at_stage=self.stage;self.planned_moves=0;self.max_round=0
        placed=b.get("buildings") or []
        hand=by_id(b.get("hand") or [])
        score=b.get("CurrentBlindScore",0)
        target=b.get("BlindTargetScore",s.get("target",0))
        plays=b.get("PlaysLeft",1)
        rack=s.get("rack") or []
        if g["finish"] and score>=1_100_000_000:return g["finish"][0]
        seq=b.get("draw_sequence") or []
        sources={name(i) for i in placed}
        street="StreetShop" in sources
        def utility(i):
            n=name(i)
            return {"BikeStation":63,"FlowMid":48,"Gacha":46,"Arcade":33,"StreetShop":40,
                    "LittleGreen":12,"OneCafe":32,"Takoyaki":24,"FlowLarge":65}.get(n,PLACE_BASE.get(n,28))+(
                    55 if has(i,7) else 40 if has(i,11,2,13) else 0)
        # Exchange expendable buildings for specific visible improvements before they occupy land.
        if g["discard"] and not b.get("DiscardActions",0) and self.stage<=36:
            clean=[a for a in g["discard"] if name(hand.get(a[1],{})) in PLACE_BASE and
                   not has(hand.get(a[1],{}),2,7,11,13) and (seq or len(placed)>=3)]
            if clean:
                low=min(clean,key=lambda a:utility(hand.get(a[1],{})))
                if utility(hand[low[1]])<47 or (self.stage>3 and not any(name(i)=="GreenJoker" for i in rack)):return low
        if g["discard"] and seq and self.stage<42:
            low=min(g["discard"],key=lambda a:utility(hand.get(a[1],{})))
            current=hand.get(low[1],{})
            future=seq[0];v=utility(current);w=utility(future)
            if (w>v+10 and (street or "StreetShop" not in {name(i) for i in hand.values()})) or (
                street and not b.get("DiscardActions") and not has(current,2,11,13,4)
                and name(current) in PLACE_BASE and w>=v-3):
                return low
        current=chip_score(b) if placed else 0
        if g["settle"] and placed and current>0:
            if self.stage>=20 and score+current>=1_100_000_000:return g["settle"][0]
        if g["place"]:
            cells=b.get("AvailableCells") or s.get("cells") or []
            cx=sum(i["X"] for i in cells)/max(1,len(cells));cy=sum(i["Y"] for i in cells)/max(1,len(cells))
            pref={"BikeStation":(0,0),"Gacha":(-1,0),"Arcade":(-1,-1),"StreetShop":(0,1),"OneCafe":(1,0),"Takoyaki":(1,-1),"LittleGreen":(-1,1)}
            def spatial(a):
                i=hand.get(a[1],{});n=name(i);x,y=a[2:4]
                tx,ty=pref.get(n,(0,0))
                fit=2-abs(x-cx-tx)-abs(y-cy-ty)
                neighbors=[name(t) for t in placed if abs(t.get("GridX",0)-x)+abs(t.get("GridY",0)-y)==1]
                return fit*(9 if n in pref else 3)+sum(4 for k in neighbors if (k in TRAFFIC)!=(n in TRAFFIC))
            best_per={}
            for a in g["place"]:
                best_per.setdefault(a[1],[]).append(a)
            options=[]
            for uid,group in best_per.items():
                i=hand.get(uid,{})
                if has(i,7) and current>0:continue
                for a in sorted(group,key=spatial,reverse=True)[:2]:
                    pts=chip_score(sim_place(b,a,i))
                    boost=spatial(a)*.011+utility(i)*.007
                    if name(i)=="StreetShop" and not b.get("DiscardActions"):boost+=.36
                    options.append((log1p(pts/max(22,current*.6))+boost,pts,a))
            merit,pts,a=max(options,key=lambda x:x[0],default=(0,-1,None))
            # Avoid destroying a high scoring held-hand or overflowing a positive settlement.
            if a is not None and (pts>=current*.94 or current<20 or self.stage<4):return a
        if g["flow"]:
            acts=g["flow"];best=max(acts,key=lambda a:chip_score(sim_flow(b,a)))
            if chip_score(sim_flow(b,best))>=current:return best
        if g["discard"] and seq and len(placed)<7 and self.stage<42:
            low=min(g["discard"],key=lambda a:utility(hand.get(a[1],{})))
            if utility(hand.get(low[1],{}))<45:return low
        if g["move_building"] and placed and current and self.planned_moves<4 and (
                self.stage<=12 and score+current<target*1.45 or score+current<target and plays==1 or
                1.4e8<score+current<1.1e9):
            opts=[]
            for a in g["move_building"]:
                moved=[dict(i,GridX=a[2],GridY=a[3],bPlacementRotated=(a[4] if len(a)>4 else i.get("bPlacementRotated",False))) if identity(i)==a[1] else i for i in placed]
                gain=chip_score(dict(b,buildings=moved))
                if gain>current*1.06+2:opts.append((gain,a))
            if opts:self.planned_moves+=1;return max(opts,key=lambda k:k[0])[1]
        if g["settle"]:
            if placed and (self.recent_board is None or self.stage!=self.recent_stage or current>=self.max_round):
                self.recent_board=b;self.recent_stage=self.stage;self.max_round=max(current,self.max_round)
            self.stage_score=max(score+current,1)
            return g["settle"][0]
        return (g["finish"] or next(v for v in g.values() if v))[0]

    def stats(self,item,s,owned):
        c,m,x,e=super().stats(item,s,owned)
        n=name(item);cash=s.get("cash",0)
        if n in ("FinancialAdvisor","NewTransitRoute","WelcomeBack","GreenJoker","HologramProjection"):
            e+=.15
        if n=="RefinedLifestyle":e+=.12
        if n=="FirstCharge":e-=.35
        if n=="OnePunch":e-=1 if self.stage>20 else 0
        if n=="Tycoon":e+=1.65
        if n=="WorkingCapital":e+=1.48
        if n in ("ImportantCustomer","CommercialBank","Consumerism"):e+=.40
        if self.stage<=5 and len(s.get("rack") or [])<2:e*=.65
        return c,m,x,e

    def rack_value(self,items,s):
        base=super().rack_value(items,s)
        b=self.recent_board
        if b is None:return base
        key=tuple((identity(i),name(i),i.get("PermanentMultBonus",0),i.get("PermanentXMultBonus",0)) for i in items)
        if key in self.value_cache:return self.value_cache[key]
        normal=[i for i in items if name(i) not in ("Blueprint","Brainstorm")]
        normal.sort(key=lambda i:self.stats(i,s,True)[2])
        blue=[i for i in items if name(i)=="Blueprint"]
        brain=[i for i in items if name(i)=="Brainstorm"]
        if normal and (blue or brain):
            best=max(normal,key=lambda i:self.stats(i,s,True)[2]+self.stats(i,s,True)[1]*.1)
            if brain:normal.remove(best);normal.insert(0,best)
            j=normal.index(best);normal=normal[:j]+blue+[best]+normal[j+1:]+brain
        sample=dict(b,Money=s.get("cash",0),rack=[ai_rack(i,j) for j,i in enumerate(normal)],boss=None,CurrentBlindType=0)
        r=estimate(sample)
        if r is None:return base
        raw=max(1,r["chips"]*r["mult"])
        e=sum(self.stats(i,s,True)[3] for i in items)
        target=s.get("target",100)
        cushion=self.stage_score/max(1,target)
        econ_weight=.4 if cushion<2.2 and len(items)>=4 else .85
        power=log(raw)
        if raw*1.6 < target*1.5:power-=.75*log((target*1.5+1)/(1.6*raw+1))
        value=.18*(base-e)+.82*power+e*econ_weight
        self.value_cache[key]=value
        return value


    template_names=("BikeStation","Gacha","Arcade","OneCafe","Takoyaki","StreetShop","LittleGreen")
    layouts=(
        (4,1,0,3,6,5,7),(4,1,2,3,0,5,7),(4,1,0,7,6,3,5),
        (4,3,0,1,2,5,7),(4,3,6,1,0,5,7),(4,7,8,1,2,5,3),
        (4,1,2,5,8,0,3),(3,4,1,0,6,7,5),(4,3,6,0,1,7,5),
        (4,1,2,0,3,5,7),(4,0,1,3,6,5,7),(1,4,3,2,5,0,7))
    def classic(self,b):
        per=b.get("permanent") or []
        return len(per)==8 and {name(i) for i in per}==set(self.template_names)|{"FlowMid"} and len(b.get("AvailableCells") or [])==9 and not b.get("boss") and b.get("draw_sequence") is not None and rule_settlement is not None

    def classic_action(self,s,b,g):
        if self.at_stage!=self.stage:
            self.at_stage=self.stage;self.planned_moves=0;self.max_round=0;self.plan=None
        if not getattr(self,"plan",None) and not b.get("buildings") and not b.get("settlements"):
            self.plan=self.choose_layout(b)
        if not self.plan:return None
        spots,discard,first_flow,second_flow=self.plan
        placed=b.get("buildings") or []
        hand=by_id(b.get("hand") or [])
        active={name(i):identity(i) for i in placed}
        turn=b.get("settlements",0)
        if not turn and discard and not b.get("DiscardActions"):
            street=next((a for a in g["place"] if name(hand.get(a[1],{}))=="StreetShop" and "StreetShop" not in discard and tuple(a[2:4])==spots["StreetShop"]),None)
            if street:return street
            single=[a[1] for a in g["discard"] if name(hand.get(a[1],{})) in discard]
            if len(single)==len(discard):return ("discard",*single)
        for a in g["place"]:
            if not has(hand.get(a[1],{}),7) and tuple(a[2:4])==spots.get(name(hand.get(a[1],{}))):return a
        target=active.get(first_flow if not turn else second_flow)
        if g["flow"]:return next((a for a in g["flow"] if a[2]==target),g["flow"][0])
        current=chip_score(b);score=b.get("CurrentBlindScore",0)
        self.stage_score=max(score+current,1)
        if self.recent_board is None or self.recent_stage!=self.stage or current>=self.max_round:
            self.recent_board=b;self.recent_stage=self.stage;self.max_round=max(current,self.max_round)
        if g["move_building"] and b.get("PlaysLeft",1)==1 and 0<current and current+score<(b.get("BlindTargetScore") or 80):
            opts=[]
            for a in g["move_building"]:
                m=[dict(i,GridX=a[2],GridY=a[3]) if identity(i)==a[1] else i for i in placed]
                v=chip_score(dict(b,buildings=m))
                if v>current+1:opts.append((v,a))
            if opts:return max(opts,key=lambda t:t[0])[1]
        return (g["settle"] or g["finish"])[0]

    def choose_layout(self,b):
        from itertools import combinations
        cells=sorted((p["X"],p["Y"]) for p in b["AvailableCells"])
        cards={name(i):i for i in b["permanent"]}
        opening=[name(i) for i in b["hand"]]
        draws=[name(i) for i in b.get("draw_sequence") or []]
        if len(opening)+len(draws)!=8 or len(set(opening+draws))!=8:return None
        best=-1;plan=None
        for layout in self.layouts:
            spots={n:cells[p] for n,p in zip(self.template_names,layout)}
            blocks={n:dict(cards[n],GridX=spots[n][0],GridY=spots[n][1],OwnFlow=0,SettlementCountThisRound=0,SettlementRoundsOnBoard=0) for n in self.template_names}
            def earnings(names,turn):
                held=[cards[n] for n in self.template_names if n in names and has(cards[n],7)]
                buildings=[blocks[n] for n in self.template_names if n in names and not has(cards[n],7)]
                board=dict(b,buildings=buildings,hand=held,PlaysLeft=max(1,b.get("PlaysLeft",2)-turn),settlements=turn)
                if "FlowMid" not in names:return chip_score(board),None
                attempts=[]
                for i in buildings:
                    if name(i) not in ("Gacha","Arcade","OneCafe","Takoyaki","StreetShop"):continue
                    with_flow=[dict(t,OwnFlow=40) if t is i else t for t in buildings]
                    attempts.append((chip_score(dict(board,buildings=with_flow)),name(i)))
                return max(attempts,default=(0,""))
            for size in range(min(2,len(draws))+1):
                for removed in combinations(opening,size):
                    if "FlowMid" in removed or "BikeStation" in removed:continue
                    kept=[n for n in opening if n not in removed]+draws[:size]
                    later=[n for n in opening+draws if n not in removed and n!="FlowMid"]+["FlowMid"]*("FlowMid" not in kept)
                    one,t1=earnings(kept,0);two,t2=earnings(later,1)
                    profit=one+two
                    value=profit+min(one,b.get("BlindTargetScore",80))*.04
                    if len(removed)==1 and not has(cards[removed[0]],2,7,11,13) and profit>=(b.get("BlindTargetScore") or 80)*1.02:value+=min(55,profit*.22)
                    if any(has(cards[n],2,7,11,13) for n in removed):value-=min(38,profit*.13)
                    if value>best:best=value;plan=(spots,removed,t1,t2)
        return plan


    def ordered(self,items,s):
        normal=[i for i in items if name(i) not in ("Blueprint","Brainstorm")]
        normal.sort(key=lambda i:self.stats(i,s,True)[2])
        blue=[i for i in items if name(i)=="Blueprint"];brain=[i for i in items if name(i)=="Brainstorm"]
        if normal and (blue or brain):
            best=max(normal,key=lambda i:self.stats(i,s,True)[2]+self.stats(i,s,True)[1]*.13)
            if brain:normal.remove(best);normal.insert(0,best)
            j=normal.index(best);normal=normal[:j]+blue+[best]+normal[j+1:]+brain
        return normal or items

    def worth(self,items,s):
        key=tuple((identity(i),name(i)) for i in items)
        if key in self.value_cache:return self.value_cache[key]
        b=self.recent_board;cash=s.get("cash",0);stage=self.stage
        if b is None or rule_settlement is None:return super().rack_value(items,s)
        ordered=self.ordered(items,s)
        immediate=dict(b,Money=cash,CurrentBlindType=0,boss=None,rack=[ai_rack(i,j) for j,i in enumerate(ordered)])
        now=estimate(immediate)
        if now is None:return super().rack_value(items,s)
        projected=[]
        for j,i in enumerate(ordered):
            n=name(i);card=ai_rack(i,j)
            dm={"WelcomeBack":5.5,"FinancialAdvisor":3.2,"NewTransitRoute":.9,"GreenArchive":.6,"TourBuzz":.75,"BrandExpansion":.6}.get(n,0)
            dx={"GreenJoker":1.15,"HologramProjection":.35}.get(n,0)
            card["PermanentMultBonus"]=(card.get("PermanentMultBonus") or 0)+dm
            card["PermanentXMultBonus"]=(card.get("PermanentXMultBonus") or 0)+dx
            projected.append(card)
        fut=estimate(dict(immediate,Money=cash+min(240,70+stage*4),rack=projected))
        if fut is None:fut=now
        v=log(1+max(0,now["chips"]*now["mult"]))
        p=log(1+max(0,fut["chips"]*fut["mult"]))
        econ=sum(ECON.get(name(i),0) for i in items)
        free=6-sum(not has(i,10) for i in items)
        eweight=(.65 if free>=2 else .18)
        danger=self.stage_score<1.75*max(80,s.get("target") or 80)
        if danger:eweight*=.52
        score=v*(.67 if danger else .43)+p*(.33 if danger else .57)+eweight*econ
        for i in items:
            n=name(i)
            if n in GROWTH:
                score+=.16+(OPENING_GROWTH-1)*.65*(stage<=12)
            if n in ("WorkingCapital","Tycoon"):score+=.70
            if n in ("OnePunch","FirstCharge"):score-=.36 if stage<20 else .85
            if n=="OniWarrior":score-=1.5
            if n=="Blueprint" or n=="Brainstorm":score+=.31
            if n=="RefinedLifestyle":score+=.30
            if n=="IceCream":score-=.22
            if n=="PopUpCraze":score-=.21
        self.value_cache[key]=score
        return score

    def reorder(self,s,g):
        rack=s.get("rack") or []
        if not g["move_joker"] or not self.recent_board or not rack:return g["skip_shop"][0]
        base=self.recent_board
        def raw(order):
            r=estimate(dict(base,Money=s.get("cash",0),rack=[ai_rack(i,j) for j,i in enumerate(order)],boss=None,CurrentBlindType=0))
            return max(0,r["chips"]*r["mult"]) if r else 0
        current=raw(rack);best=current;action=None
        index={identity(i):j for j,i in enumerate(rack)}
        for a in g["move_joker"]:
            idx=index.get(a[1]);dest=a[2]
            if idx is None or idx==dest:continue
            alt=list(rack);alt.insert(dest,alt.pop(idx))
            v=raw(alt)
            if v>best*1.001+.01:best=v;action=a
        return action or g["skip_shop"][0]


    thresholds=(80,120,160,300,450,600,1200,1800,2400,2700,4050,5400,6000,9000,12000,15000,22500,30000,25000,37500,50000,40000,60000,80000)
    def target_at(self,stage):
        if stage<=24:return self.thresholds[max(0,stage-1)]
        return (40000,60000,80000)[(stage-1)%3]*2**((stage-1)//3-7)

    def choose(self,s,legal):
        a=super().choose(s,legal)
        if a[0]=="settle":
            b=s.get("board") or {}
            if not hasattr(self,"record") or self.record[0]!=self.stage:self.record=(self.stage,[])
            self.record[1].append(b)
        return a

    def budget_value(self,items,cash,s):
        key=(tuple(identity(i) for i in items),cash)
        if key in self.finance_cache:return self.finance_cache[key]
        n=self.stage
        observed=(getattr(self,"record",None) or (None,[]))[1]
        if not observed:observed=[self.recent_board] if self.recent_board else []
        if not observed:
            score=Foundation.rack_value(self,items,s)+.7*log(max(3,cash+12))
            return score,1
        ordered=self.ordered(items,s);current=[ai_rack(i,j) for j,i in enumerate(ordered)]
        long=[dict(i) for i in current]
        names=Counter(name(i) for i in items)
        for i in long:
            card=name(i)
            dm={"WelcomeBack":6.3,"FinancialAdvisor":4.1,"NewTransitRoute":1.2,"GreenArchive":.6,"TourBuzz":1.5,"BrandExpansion":1.1}.get(card,0)
            dx={"GreenJoker":1.35,"HologramProjection":.65}.get(card,0)
            i["PermanentMultBonus"]=i.get("PermanentMultBonus",0)+dm
            i["PermanentXMultBonus"]=i.get("PermanentXMultBonus",0)+dx
        income=names["ImportantCustomer"]*6+names["GoldenJoker"]*3+names["Consumerism"]*3.4+names["ComparisonShopper"]*3.2+names["CommercialBank"]*2+names["DelayedGratification"]*2.4
        longcash=max(8,cash+65+income*6)
        now=fut=0
        for j in (0,1):
            if j and names["OnePunch"]:break
            b=observed[0 if not j else -1]
            test=dict(b,CurrentBlindType=0,boss=None,CurrentBlindScore=0,settlements=j,PlaysLeft=2-j,
                      Money=int(cash),rack=current)
            r=estimate(test);f=estimate(dict(test,Money=int(longcash),rack=long))
            if not r or not f:continue
            now+=max(0,r["chips"]*r["mult"])
            fut+=max(0,f["chips"]*f["mult"])
        if "CouponDiscardPlus" in (s.get("coupons") or []) and not names["OnePunch"]:now*=1.45;fut*=1.45
        goal=self.target_at(n+1)
        margin=max(1,now)/goal
        present=log(max(1,now));future=log(max(1,fut))
        score=.36*present+.57*future+1.25*min(0,log(max(.001,margin/1.75)))
        score+=.65*min(0,log(max(.001,fut/(self.target_at(n+5)*1.5))))
        score+=.83*log(max(4,12+cash))+.49*log(max(4,15+longcash))
        for i in items:
            card=name(i)
            if card in ("Blueprint","Brainstorm"):score+=.64
            if card=="OnePunch":score-=.30 if n<21 else 1.2
            if card=="FirstCharge":score-=.40
            if card=="OniWarrior":score-=1.2
            if card=="RefinedLifestyle":score+=.30
            if card in GROWTH:score+=.23+(OPENING_GROWTH-1)*.7*(n<=12)
            if card in ("WorkingCapital","Tycoon"):score+=.52
            if card in ("ImportantCustomer","Consumerism","ComparisonShopper"):score+=.28
            if has(i,10):score+=.45
        if n<=16:
            vec=tree_features(items,cash,n,TREE_FEATURES)
            bonus=0
            for tree in EARLY_TREES:
                k=0
                while tree[k][2]>=0:
                    feature,cut,left,right,_=tree[k]
                    k=left if vec[feature]<=cut else right
                bonus+=tree[k][4]
            score+=4*min(1,(17-n)/4)*bonus
        self.finance_cache[key]=(score,margin)
        return score,margin

    def market(self,s,g,phase):
        self.value_cache={};self.finance_cache={}
        if phase=="pack" and (g["select_theme"] or "Phantom" in str((s.get("pack") or {}).get("config",""))):
            return Foundation.market(self,s,g,phase)
        shop=s.get("shop") or {};pack=s.get("pack") or {};rack=s.get("rack") or []
        cash=s.get("cash",0);stage=self.stage;names=Counter(name(i) for i in rack)
        base,margin=self.budget_value(rack,cash,s)
        full=sum(not has(i,10) for i in rack)>=(s.get("base_slots") or 6)
        sales={a[1]:a for a in g["sell_joker"]}
        key="pack_take" if phase=="pack" else "buy_card"
        available={a[1]:a for a in g[key]}
        choices=pack.get("candidates",[]) if phase=="pack" else shop.get("offers",[])
        opts=[]
        for i in choices:
            n=name(i);kind=i.get("kind");p=i.get("price") or 0;act=available.get(identity(i))
            if p>cash and not act:continue
            if kind=="Joker":
                if full and not has(i,10):
                    trials=[]
                    for j,old in enumerate(rack):
                        if identity(old) not in sales or has(old,10):continue
                        v,_=self.budget_value(rack[:j]+rack[j+1:]+[i],cash-p+(old.get("sell") or 1),s)
                        trials.append((v-base-.11,sales[identity(old)]))
                    if not trials:continue
                    gain,act=max(trials,key=lambda t:t[0])
                else:
                    v,_=self.budget_value(rack+[i],cash-p,s);gain=v-base
                if phase=="shop" and p==0:gain+=.36
            elif kind=="Building":
                deck=s.get("deck") or []
                gain={"CityGarden":.58,"Bread":.46,"Metro":.48,"LoanCenter":.72,"DeskGame":.40,"Arcade":.28,"TrafficStation":.15,"ThemePark":.35}.get(n,-.45)
                gain-=max(0,len(deck)-8)*.13+sum(name(t)==n for t in deck)*.3
                if has(i,2,11,13,7):gain+=.80
                if has(i,7):gain+=1.35
                if has(i,18,19):gain-=.3
                if names["HologramProjection"]:gain+=.8
                gain-=p*(.09 if cash<40 else .03)
            else:continue
            if act and gain>.065:opts.append((gain,act))
        if phase=="pack":return max(opts,key=lambda t:t[0])[1] if opts else g["pack_skip"][0]
        for i in shop.get("coupons") or []:
            n=name(i);a=next((a for a in g["buy_coupon"] if a[1]==identity(i)),None)
            if not a:continue
            p=i.get("price") or 10
            priority={"CouponSlot":.97,"CouponSlotPlus":2.2,"CouponReroll":.88,"CouponRerollPlus":1.65,
                      "CouponDiscount":1.05,"CouponDiscountPlus":1.4,"CouponInterest":.95,"CouponInterestPlus":1.45,
                      "CouponBonus":.90,"CouponBonusPlus":1.25,"CouponDiscard":.55,"CouponDiscardPlus":1.7,"CouponHandSize":.55,"CouponHandSizePlus":.48}.get(n,0)
            if cash-p>=18 and ((margin>1.8 and cash-p>23) or cash>60 or n=="CouponDiscardPlus"):
                loss=base-self.budget_value(rack,cash-p,s)[0]
                gain=priority-loss
                if gain>.15:opts.append((gain,a))
        for i in shop.get("packs") or []:
            n=name(i);a=next((a for a in g["buy_pack"] if a[1]==identity(i)),None)
            if not a:continue
            p=i.get("price") or 4
            if "Joker" in n:
                gain=.48+("Large" in n or "Super" in n)*.23+("ThemeBox" in n)*.52
                if len(rack)<3:gain+=.38
                if margin<1.4:gain+=.65
                if full:gain-=.20
                if margin>2.2:gain-=.30
            elif names["HologramProjection"] and cash>30:gain=.30
            else:continue
            gain-=base-self.budget_value(rack,cash-p,s)[0]
            if cash-p<18 and margin>1.2:gain-=.65
            if cash-p<max(26,min(stage*5,160)) and margin>2.3:gain-=.6
            if gain>.18:opts.append((gain,a))
        if opts:return max(opts,key=lambda t:t[0])[1]
        quote=shop.get("quote") or 0
        if g["reroll"]:
            reserve=(3 if margin<.95 else 8 if margin<1.4 else 23 if margin<2 else min(120,25+stage*3))
            if names["WorkingCapital"] or names["Tycoon"]:reserve+=min(215,stage*4)
            if quote==0 or cash-quote>=reserve and quote<=max(8,cash*.12):return g["reroll"][0]
        return self.reorder(s,g)


def tree_features(rack,cash,st,features):
    f=Counter(i["card"] for i in rack)
    f["stage"]=st;f["cash"]=cash;f["slots"]=len(rack)
    f["perm_mult"]=sum(i.get("PermanentMultBonus",0) for i in rack)
    f["perm_x"]=sum(i.get("PermanentXMultBonus",0) for i in rack)
    for label,opts in {"chips":"WorkingCapital MicroDistrict SpareRoom PlayJoker PickySelection RoadsideShops IceCream CityObserver ToolkitJoker EarlyShowing","plus":"Tycoon WelcomeBack FinancialAdvisor LessIsMore CityLightShow ViralHit StrengthInNumbers NewTransitRoute PopUpCraze Swashbuckler","times":"GreenJoker RefinedLifestyle Ramen OnePunch LastStand FirstCharge BigSpender CoreTeam SmallThingsAddUp HologramProjection","copy":"Brainstorm Blueprint","econ":"ImportantCustomer CommercialBank Consumerism ComparisonShopper GoldenJoker DelayedGratification GreenCredit"}.items():
        f[label]=sum(f[n] for n in opts.split())
    return [f[k] for k in features]

TREE_FEATURES=['stage', 'cash', 'slots', 'perm_mult', 'perm_x', 'chips', 'plus', 'times', 'copy', 'econ', 'ArrivalTraffic', 'BigIsGood', 'BigSpender', 'Biodiversity', 'Blueprint', 'BookendEcho', 'BoxOfficeChampion', 'Brainstorm', 'BrandExpansion', 'BrandFranchise', 'BusPriorityLane', 'BustlingAtmosphere', 'CentralHub', 'CityLightShow', 'CityObserver', 'CityPass', 'ClearanceSale', 'ComboMeal', 'CommercialBank', 'CommercialEmpire', 'ComparisonShopper', 'Consumerism', 'CoreTeam', 'CreditCard', 'CreditTerms', 'CrowdFrenzy', 'CrowdMagnet', 'DelayedGratification', 'DemolitionOffice', 'EarlyShowing', 'EcoNetwork', 'EmpowerDna', 'EmptyLand', 'EntertainmentSupremacy', 'Environmentalist', 'FinancialAdvisor', 'FirstCharge', 'FlagshipStore', 'FoodStreet', 'ForestRestaurant', 'FullLoadLine', 'GardenRenewal', 'GluttonJoker', 'GoldenHours', 'GoldenJoker', 'GourmetFrenzy', 'GrandOpening', 'GreedyJoker', 'GreenArchive', 'GreenAudit', 'GreenCredit', 'GreenJoker', 'GreenOasis', 'Greenway', 'HeadlineStar', 'HighRiseJoker', 'HologramProjection', 'IceCream', 'ImportantCustomer', 'InternalBidding', 'LandmarkProject', 'LastStand', 'LessIsMore', 'LevelUp', 'LivableCity', 'LustyJoker', 'MailInRebate', 'MembershipPass', 'MerchSales', 'MicroDistrict', 'MoreGuests', 'MrBones', 'MysticSummit', 'NailHouse', 'NewTransitRoute', 'NightEconomy', 'OnSiteDispatch', 'OneMoreRound', 'OnePunch', 'OniWarrior', 'ParallelTransit', 'PickySelection', 'PlayJoker', 'PopUpCraze', 'ProjectSupervisor', 'PuzzleGame', 'Ramen', 'RefinedLifestyle', 'RestaurantGroup', 'RoadsideShops', 'ShootTheMoon', 'SignboardStreet', 'SmallThingsAddUp', 'SpareRoom', 'StationPartnership', 'StreetPerformance', 'StrengthInNumbers', 'Swashbuckler', 'SynergyMaster', 'TenantSubsidy', 'ToolkitJoker', 'TourBuzz', 'TransitKing', 'TurnoverSpecialist', 'Tycoon', 'UrbanArtery', 'ViralHit', 'WarmupShow', 'WelcomeBack', 'WorkingCapital', 'WrathfulJoker']
EARLY_TREES=[[(88, 0.5, 1, 8, -0.0), (14, 0.5, 2, 5, -0.0013694), (97, 0.5, 3, 4, -0.0028093), (-2, -2.0, -1, -1, -0.003927), (-2, -2.0, -1, -1, 0.0110666), (7, 0.5, 6, 7, 0.0127378), (-2, -2.0, -1, -1, 0.0028643), (-2, -2.0, -1, -1, 0.022251), (66, 0.5, 9, 12, 0.0240616), (5, 2.5, 10, 11, 0.0285556), (-2, -2.0, -1, -1, 0.0334665), (-2, -2.0, -1, -1, -0.0047957), (-2, -2.0, -1, -1, -0.0103994)], [(88, 0.5, 1, 8, 0.0), (14, 0.5, 2, 5, -0.0013078), (97, 0.5, 3, 4, -0.0026829), (-2, -2.0, -1, -1, -0.0037503), (-2, -2.0, -1, -1, 0.0105686), (85, 0.5, 6, 7, 0.0121646), (-2, -2.0, -1, -1, 0.0092121), (-2, -2.0, -1, -1, 0.0424869), (66, 0.5, 9, 12, 0.0229788), (5, 2.5, 10, 11, 0.0272706), (-2, -2.0, -1, -1, 0.0319605), (-2, -2.0, -1, -1, -0.0045798), (-2, -2.0, -1, -1, -0.0099315)], [(88, 0.5, 1, 8, 0.0), (14, 0.5, 2, 5, -0.0012489), (97, 0.5, 3, 4, -0.0025621), (-2, -2.0, -1, -1, -0.0035815), (-2, -2.0, -1, -1, 0.010093), (7, 0.5, 6, 7, 0.0116172), (-2, -2.0, -1, -1, 0.0022406), (-2, -2.0, -1, -1, 0.0206516), (14, 0.5, 9, 12, 0.0219448), (5, 2.5, 10, 11, 0.0169448), (-2, -2.0, -1, -1, 0.0214599), (-2, -2.0, -1, -1, -0.0155334), (4, 0.1, 13, 14, 0.0495601), (-2, -2.0, -1, -1, 0.0371787), (-2, -2.0, -1, -1, 0.0700233)], [(88, 0.5, 1, 8, 0.0), (14, 0.5, 2, 5, -0.0011927), (1, 11.5, 3, 4, -0.0024468), (-2, -2.0, -1, -1, -0.0083866), (-2, -2.0, -1, -1, -0.0003797), (85, 0.5, 6, 7, 0.0110944), (-2, -2.0, -1, -1, 0.0082905), (-2, -2.0, -1, -1, 0.0398913), (66, 0.5, 9, 12, 0.0209572), (7, 2.5, 10, 11, 0.0250433), (-2, -2.0, -1, -1, 0.0219169), (-2, -2.0, -1, -1, 0.0651765), (-2, -2.0, -1, -1, -0.0103751)], [(88, 0.5, 1, 8, 0.0), (14, 0.5, 2, 5, -0.001139), (97, 0.5, 3, 4, -0.0023367), (-2, -2.0, -1, -1, -0.0033062), (-2, -2.0, -1, -1, 0.0096992), (71, 0.5, 6, 7, 0.0105951), (-2, -2.0, -1, -1, 0.0081323), (-2, -2.0, -1, -1, 0.0422537), (14, 0.5, 9, 12, 0.0200142), (5, 2.5, 10, 11, 0.0153105), (-2, -2.0, -1, -1, 0.0196282), (-2, -2.0, -1, -1, -0.0157474), (4, 0.1, 13, 14, 0.045993), (-2, -2.0, -1, -1, 0.0344044), (-2, -2.0, -1, -1, 0.0651459)], [(88, 0.5, 1, 8, 0.0), (1, 11.5, 2, 5, -0.0010878), (0, 2.5, 3, 4, -0.0073327), (-2, -2.0, -1, -1, -0.0013896), (-2, -2.0, -1, -1, -0.0109615), (14, 0.5, 6, 7, 0.0010371), (-2, -2.0, -1, -1, -0.0002656), (-2, -2.0, -1, -1, 0.0130493), (66, 0.5, 9, 12, 0.0191135), (5, 2.5, 10, 11, 0.0230041), (-2, -2.0, -1, -1, 0.0271063), (-2, -2.0, -1, -1, -0.0048553), (-2, -2.0, -1, -1, -0.0107197)], [(88, 0.5, 1, 8, 0.0), (97, 0.5, 2, 5, -0.0010388), (14, 0.5, 3, 4, -0.0020824), (-2, -2.0, -1, -1, -0.0030628), (-2, -2.0, -1, -1, 0.0084171), (68, 0.5, 6, 7, 0.0106676), (-2, -2.0, -1, -1, 0.0068652), (-2, -2.0, -1, -1, 0.039922), (14, 0.5, 9, 12, 0.0182534), (5, 2.5, 10, 11, 0.0138004), (-2, -2.0, -1, -1, 0.0177774), (-2, -2.0, -1, -1, -0.014807), (4, 0.1, 13, 14, 0.0428481), (-2, -2.0, -1, -1, 0.0317041), (-2, -2.0, -1, -1, 0.0612661)], [(88, 0.5, 1, 8, 0.0), (1, 11.5, 2, 5, -0.0009921), (0, 5.5, 3, 4, -0.0069219), (-2, -2.0, -1, -1, -0.0035849), (-2, -2.0, -1, -1, -0.0130432), (14, 0.5, 6, 7, 0.0010256), (-2, -2.0, -1, -1, -0.0001691), (-2, -2.0, -1, -1, 0.012042), (66, 0.5, 9, 12, 0.017432), (45, 0.5, 10, 11, 0.0211361), (-2, -2.0, -1, -1, 0.0163386), (-2, -2.0, -1, -1, 0.0430845), (-2, -2.0, -1, -1, -0.0109712)], [(88, 0.5, 1, 8, 0.0), (97, 0.5, 2, 5, -0.0009474), (1, 11.5, 3, 4, -0.001936), (-2, -2.0, -1, -1, -0.0068706), (-2, -2.0, -1, -1, -0.0001374), (68, 0.5, 6, 7, 0.0101421), (-2, -2.0, -1, -1, 0.0065201), (-2, -2.0, -1, -1, 0.0380076), (14, 0.5, 9, 12, 0.0166476), (3, 0.54, 10, 11, 0.0124088), (-2, -2.0, -1, -1, 0.0071576), (-2, -2.0, -1, -1, 0.0325024), (4, 0.1, 13, 14, 0.0400586), (-2, -2.0, -1, -1, 0.0293398), (-2, -2.0, -1, -1, 0.0577738)], [(88, 0.5, 1, 8, 0.0), (97, 0.5, 2, 5, -0.0009048), (14, 0.5, 3, 4, -0.0018489), (-2, -2.0, -1, -1, -0.0027506), (-2, -2.0, -1, -1, 0.0078085), (68, 0.5, 6, 7, 0.0096857), (-2, -2.0, -1, -1, 0.0062267), (-2, -2.0, -1, -1, 0.0362972), (66, 0.5, 9, 12, 0.0158984), (7, 2.5, 10, 11, 0.0194091), (-2, -2.0, -1, -1, 0.0165674), (-2, -2.0, -1, -1, 0.0558875), (-2, -2.0, -1, -1, -0.0110216)], [(1, 11.5, 1, 8, 0.0), (0, 7.5, 2, 5, -0.0063767), (85, 0.5, 3, 4, -0.0039507), (-2, -2.0, -1, -1, -0.0044419), (-2, -2.0, -1, -1, 0.0168721), (75, 0.5, 6, 7, -0.0144631), (-2, -2.0, -1, -1, -0.0173812), (-2, -2.0, -1, -1, 0.0001786), (88, 0.5, 9, 12, 0.0020639), (14, 0.5, 10, 11, 0.0009695), (-2, -2.0, -1, -1, -0.0001195), (-2, -2.0, -1, -1, 0.0110105), (61, 0.5, 13, 14, 0.0176611), (-2, -2.0, -1, -1, 0.0131145), (-2, -2.0, -1, -1, 0.0406986)], [(14, 0.5, 1, 8, 0.0), (1, 11.5, 2, 5, -0.0011311), (0, 2.5, 3, 4, -0.0065816), (-2, -2.0, -1, -1, -0.001001), (-2, -2.0, -1, -1, -0.010255), (88, 0.5, 6, 7, 0.0006849), (-2, -2.0, -1, -1, -0.0001141), (-2, -2.0, -1, -1, 0.0130133), (61, 0.5, 9, 12, 0.0106656), (71, 0.5, 10, 11, 0.0074921), (-2, -2.0, -1, -1, 0.0051436), (-2, -2.0, -1, -1, 0.0380855), (4, 0.55, 13, 14, 0.0499638), (-2, -2.0, -1, -1, 0.068292), (-2, -2.0, -1, -1, 0.0329647)], [(1, 16.5, 1, 8, 0.0), (0, 7.5, 2, 5, -0.0042805), (1, 6.5, 3, 4, -0.0020698), (-2, -2.0, -1, -1, -0.0063087), (-2, -2.0, -1, -1, -0.0005313), (75, 0.5, 6, 7, -0.0124285), (-2, -2.0, -1, -1, -0.0143377), (-2, -2.0, -1, -1, -0.0016716), (14, 0.5, 9, 12, 0.002607), (88, 0.5, 10, 11, 0.0011519), (-2, -2.0, -1, -1, 0.0002462), (-2, -2.0, -1, -1, 0.0130601), (61, 0.5, 13, 14, 0.0146398), (-2, -2.0, -1, -1, 0.0113564), (-2, -2.0, -1, -1, 0.0514548)], [(1, 11.5, 1, 8, 0.0), (0, 5.5, 2, 5, -0.0056159), (8, 0.5, 3, 4, -0.0025635), (-2, -2.0, -1, -1, -0.003503), (-2, -2.0, -1, -1, 0.0098403), (75, 0.5, 6, 7, -0.0110509), (-2, -2.0, -1, -1, -0.0128824), (-2, -2.0, -1, -1, -0.0013381), (88, 0.5, 9, 12, 0.0018176), (68, 0.5, 10, 11, 0.0008528), (-2, -2.0, -1, -1, 0.0001773), (-2, -2.0, -1, -1, 0.0150957), (45, 0.5, 13, 14, 0.015569), (-2, -2.0, -1, -1, 0.0108553), (-2, -2.0, -1, -1, 0.0373559)], [(14, 0.5, 1, 8, 0.0), (1, 11.5, 2, 5, -0.0010327), (0, 2.5, 3, 4, -0.0057951), (-2, -2.0, -1, -1, -0.0006809), (-2, -2.0, -1, -1, -0.0091614), (97, 0.5, 6, 7, 0.0005541), (-2, -2.0, -1, -1, -0.0002887), (-2, -2.0, -1, -1, 0.0095186), (61, 0.5, 9, 12, 0.0097379), (71, 0.5, 10, 11, 0.0068169), (-2, -2.0, -1, -1, 0.0045768), (-2, -2.0, -1, -1, 0.035999), (4, 0.55, 13, 14, 0.0459083), (-2, -2.0, -1, -1, 0.0631568), (-2, -2.0, -1, -1, 0.0299107)], [(14, 0.5, 1, 8, 0.0), (1, 11.5, 2, 5, -0.0009863), (0, 2.5, 3, 4, -0.0055343), (-2, -2.0, -1, -1, -0.0006502), (-2, -2.0, -1, -1, -0.0087492), (88, 0.5, 6, 7, 0.0005291), (-2, -2.0, -1, -1, -0.0001601), (-2, -2.0, -1, -1, 0.011163), (61, 0.5, 9, 12, 0.0092997), (71, 0.5, 10, 11, 0.0065102), (-2, -2.0, -1, -1, 0.0043708), (-2, -2.0, -1, -1, 0.034379), (4, 0.55, 13, 14, 0.0438424), (-2, -2.0, -1, -1, 0.0603147), (-2, -2.0, -1, -1, 0.0285647)], [(88, 0.5, 1, 8, 0.0), (97, 0.5, 2, 5, -0.0006912), (91, 0.5, 3, 4, -0.0015281), (-2, -2.0, -1, -1, -0.0022419), (-2, -2.0, -1, -1, 0.0072794), (68, 0.5, 6, 7, 0.0086977), (-2, -2.0, -1, -1, 0.0054834), (-2, -2.0, -1, -1, 0.0334269), (66, 0.5, 9, 12, 0.0121444), (5, 2.5, 10, 11, 0.0153546), (-2, -2.0, -1, -1, 0.0189769), (-2, -2.0, -1, -1, -0.009246), (-2, -2.0, -1, -1, -0.0124714)], [(14, 0.5, 1, 8, 0.0), (1, 11.5, 2, 5, -0.0009308), (0, 7.5, 3, 4, -0.005217), (-2, -2.0, -1, -1, -0.0032146), (-2, -2.0, -1, -1, -0.0124694), (103, 0.5, 6, 7, 0.0004973), (-2, -2.0, -1, -1, -0.000142), (-2, -2.0, -1, -1, 0.010626), (61, 0.5, 9, 12, 0.008777), (85, 0.5, 10, 11, 0.0061285), (-2, -2.0, -1, -1, 0.0038656), (-2, -2.0, -1, -1, 0.031021), (4, 0.55, 13, 14, 0.0415739), (-2, -2.0, -1, -1, 0.057282), (-2, -2.0, -1, -1, 0.0270049)], [(1, 16.5, 1, 8, 0.0), (0, 7.5, 2, 5, -0.0035152), (60, 0.5, 3, 4, -0.0015075), (-2, -2.0, -1, -1, -0.0019532), (-2, -2.0, -1, -1, 0.0121197), (75, 0.5, 6, 7, -0.0109153), (-2, -2.0, -1, -1, -0.0126568), (-2, -2.0, -1, -1, -0.0011029), (14, 0.5, 9, 12, 0.002141), (79, 0.5, 10, 11, 0.0009042), (-2, -2.0, -1, -1, 0.001924), (-2, -2.0, -1, -1, -0.0067721), (61, 0.5, 13, 14, 0.012368), (-2, -2.0, -1, -1, 0.0096868), (-2, -2.0, -1, -1, 0.0424314)], [(88, 0.5, 1, 8, 0.0), (97, 0.5, 2, 5, -0.0006437), (0, 8.5, 3, 4, -0.0014325), (-2, -2.0, -1, -1, 3.9e-05), (-2, -2.0, -1, -1, -0.0052093), (68, 0.5, 6, 7, 0.0082051), (-2, -2.0, -1, -1, 0.0051699), (-2, -2.0, -1, -1, 0.0315565), (66, 0.5, 9, 12, 0.0113109), (45, 0.5, 10, 11, 0.014312), (-2, -2.0, -1, -1, 0.0100204), (-2, -2.0, -1, -1, 0.033946), (-2, -2.0, -1, -1, -0.0117016)], [(14, 0.5, 1, 8, 0.0), (97, 0.5, 2, 5, -0.0008513), (75, 1.5, 3, 4, -0.0015071), (-2, -2.0, -1, -1, -0.0018419), (-2, -2.0, -1, -1, 0.0153826), (68, 0.5, 6, 7, 0.007469), (-2, -2.0, -1, -1, 0.0054598), (-2, -2.0, -1, -1, 0.0262686), (61, 0.5, 9, 12, 0.008027), (71, 0.5, 10, 11, 0.0055867), (-2, -2.0, -1, -1, 0.0035285), (-2, -2.0, -1, -1, 0.0323985), (4, 0.55, 13, 14, 0.0382457), (-2, -2.0, -1, -1, 0.0530823), (-2, -2.0, -1, -1, 0.0244851)], [(1, 16.5, 1, 8, 0.0), (0, 7.5, 2, 5, -0.0033115), (0, 2.5, 3, 4, -0.0014059), (-2, -2.0, -1, -1, 0.0012284), (-2, -2.0, -1, -1, -0.003599), (75, 0.5, 6, 7, -0.0103354), (-2, -2.0, -1, -1, -0.0119641), (-2, -2.0, -1, -1, -0.0011589), (14, 0.5, 9, 12, 0.0020169), (79, 0.5, 10, 11, 0.0008879), (-2, -2.0, -1, -1, 0.0018655), (-2, -2.0, -1, -1, -0.0064714), (17, 0.5, 13, 14, 0.0113532), (-2, -2.0, -1, -1, 0.0136705), (-2, -2.0, -1, -1, -0.0178318)], [(88, 0.5, 1, 8, 0.0), (97, 0.5, 2, 5, -0.0006061), (82, 0.5, 3, 4, -0.0013214), (-2, -2.0, -1, -1, -0.000969), (-2, -2.0, -1, -1, -0.0170866), (68, 0.5, 6, 7, 0.0074181), (-2, -2.0, -1, -1, 0.0046004), (-2, -2.0, -1, -1, 0.0290962), (66, 0.5, 9, 12, 0.0106498), (5, 2.5, 10, 11, 0.0134729), (-2, -2.0, -1, -1, 0.0168655), (-2, -2.0, -1, -1, -0.0095677), (-2, -2.0, -1, -1, -0.0109977)], [(1, 11.5, 1, 8, 0.0), (0, 3.5, 2, 5, -0.0042856), (8, 0.5, 3, 4, -0.0007703), (-2, -2.0, -1, -1, -0.0014074), (-2, -2.0, -1, -1, 0.0092513), (105, 0.5, 6, 7, -0.007606), (-2, -2.0, -1, -1, -0.008228), (-2, -2.0, -1, -1, 0.0151673), (61, 0.5, 9, 12, 0.0013871), (3, -0.51, 10, 11, 0.0005979), (-2, -2.0, -1, -1, -0.0077351), (-2, -2.0, -1, -1, 0.001331), (107, 0.5, 13, 14, 0.0117822), (-2, -2.0, -1, -1, 0.0080188), (-2, -2.0, -1, -1, 0.0311402)], [(88, 0.5, 1, 8, 0.0), (97, 0.5, 2, 5, -0.0005746), (91, 0.5, 3, 4, -0.0012566), (-2, -2.0, -1, -1, -0.0019136), (-2, -2.0, -1, -1, 0.0068505), (68, 0.5, 6, 7, 0.0070753), (-2, -2.0, -1, -1, 0.0043998), (-2, -2.0, -1, -1, 0.0276593), (45, 0.5, 9, 12, 0.010097), (7, 2.5, 10, 11, 0.0066228), (-2, -2.0, -1, -1, 0.0036464), (-2, -2.0, -1, -1, 0.0348641), (1, 32.0, 13, 14, 0.0260318), (-2, -2.0, -1, -1, 0.0154844), (-2, -2.0, -1, -1, 0.0344706)], [(14, 0.5, 1, 8, 0.0), (82, 0.5, 2, 5, -0.0007658), (1, 11.5, 3, 4, -0.0004286), (-2, -2.0, -1, -1, -0.0040031), (-2, -2.0, -1, -1, 0.0007522), (5, 1.5, 6, 7, -0.0149697), (-2, -2.0, -1, -1, -0.0167042), (-2, -2.0, -1, -1, -0.0053737), (61, 0.5, 9, 12, 0.007221), (71, 0.5, 10, 11, 0.0049612), (-2, -2.0, -1, -1, 0.0030011), (-2, -2.0, -1, -1, 0.0304943), (4, 0.55, 13, 14, 0.0352046), (-2, -2.0, -1, -1, 0.0493596), (-2, -2.0, -1, -1, 0.0220761)], [(88, 0.5, 1, 8, 0.0), (97, 0.5, 2, 5, -0.0005423), (0, 8.5, 3, 4, -0.00119), (-2, -2.0, -1, -1, 0.0002842), (-2, -2.0, -1, -1, -0.0049739), (68, 0.5, 6, 7, 0.0067245), (-2, -2.0, -1, -1, 0.0041719), (-2, -2.0, -1, -1, 0.0263633), (66, 0.5, 9, 12, 0.0095282), (45, 0.5, 10, 11, 0.0121987), (-2, -2.0, -1, -1, 0.0082585), (-2, -2.0, -1, -1, 0.0302256), (-2, -2.0, -1, -1, -0.0109495)], [(14, 0.5, 1, 8, 0.0), (82, 0.5, 2, 5, -0.000729), (97, 0.5, 3, 4, -0.0004066), (-2, -2.0, -1, -1, -0.0009533), (-2, -2.0, -1, -1, 0.0066498), (5, 1.5, 6, 7, -0.0143093), (-2, -2.0, -1, -1, -0.0159766), (-2, -2.0, -1, -1, -0.0050853), (61, 0.5, 9, 12, 0.0068739), (85, 0.5, 10, 11, 0.004719), (-2, -2.0, -1, -1, 0.00263), (-2, -2.0, -1, -1, 0.027699), (4, 0.55, 13, 14, 0.0335591), (-2, -2.0, -1, -1, 0.0470818), (-2, -2.0, -1, -1, 0.0210171)], [(1, 16.5, 1, 8, 0.0), (0, 7.5, 2, 5, -0.0028435), (60, 0.5, 3, 4, -0.0010498), (-2, -2.0, -1, -1, -0.0014777), (-2, -2.0, -1, -1, 0.0120349), (75, 0.5, 6, 7, -0.009455), (-2, -2.0, -1, -1, -0.0109975), (-2, -2.0, -1, -1, -0.0007644), (5, 1.5, 9, 12, 0.0017318), (82, 0.5, 10, 11, 0.0044607), (-2, -2.0, -1, -1, 0.0051107), (-2, -2.0, -1, -1, -0.0178953), (91, 0.5, 13, 14, -0.0012708), (-2, -2.0, -1, -1, -0.0028331), (-2, -2.0, -1, -1, 0.006775)], [(88, 0.5, 1, 8, 0.0), (68, 0.5, 2, 5, -0.000512), (5, 1.5, 3, 4, -0.000934), (-2, -2.0, -1, -1, 0.000676), (-2, -2.0, -1, -1, -0.0037247), (75, 0.5, 6, 7, 0.0093608), (-2, -2.0, -1, -1, 0.0040925), (-2, -2.0, -1, -1, 0.0390404), (1, 14.5, 9, 10, 0.0089972), (-2, -2.0, -1, -1, -0.0110368), (45, 0.5, 11, 12, 0.0114868), (-2, -2.0, -1, -1, 0.0075389), (-2, -2.0, -1, -1, 0.0296689)], [(14, 0.5, 1, 8, 0.0), (82, 0.5, 2, 5, -0.0006875), (60, 0.5, 3, 4, -0.0003885), (-2, -2.0, -1, -1, -0.0008086), (-2, -2.0, -1, -1, 0.0080077), (0, 6.5, 6, 7, -0.0132801), (-2, -2.0, -1, -1, -0.0108223), (-2, -2.0, -1, -1, -0.0188226), (7, 0.5, 9, 12, 0.0064826), (91, 0.5, 10, 11, -0.0015663), (-2, -2.0, -1, -1, -0.0050511), (-2, -2.0, -1, -1, 0.0140785), (3, 0.27, 13, 14, 0.0130273), (-2, -2.0, -1, -1, 0.0104736), (-2, -2.0, -1, -1, 0.0411597)], [(1, 16.5, 1, 8, 0.0), (0, 3.5, 2, 5, -0.0026738), (1, 6.5, 3, 4, 0.0007835), (-2, -2.0, -1, -1, -0.0027394), (-2, -2.0, -1, -1, 0.0020931), (91, 0.5, 6, 7, -0.0058977), (-2, -2.0, -1, -1, -0.0065859), (-2, -2.0, -1, -1, 0.0059553), (5, 1.5, 9, 12, 0.0016285), (103, 0.5, 10, 11, 0.0041468), (-2, -2.0, -1, -1, 0.0033314), (-2, -2.0, -1, -1, 0.0208183), (91, 0.5, 13, 14, -0.0011425), (-2, -2.0, -1, -1, -0.0026136), (-2, -2.0, -1, -1, 0.0064337)], [(88, 0.5, 1, 8, 0.0), (68, 0.5, 2, 5, -0.0004817), (0, 8.5, 3, 4, -0.0008855), (-2, -2.0, -1, -1, 0.0004579), (-2, -2.0, -1, -1, -0.0040531), (75, 0.5, 6, 7, 0.0089678), (-2, -2.0, -1, -1, 0.0040089), (-2, -2.0, -1, -1, 0.0369048), (66, 0.5, 9, 12, 0.0084638), (7, 2.5, 10, 11, 0.0109415), (-2, -2.0, -1, -1, 0.0086486), (-2, -2.0, -1, -1, 0.040376), (-2, -2.0, -1, -1, -0.0105359)], [(1, 11.5, 1, 8, 0.0), (0, 2.5, 2, 5, -0.0035286), (75, 0.5, 3, 4, 0.0004984), (-2, -2.0, -1, -1, -0.0002814), (-2, -2.0, -1, -1, 0.0073332), (105, 0.5, 6, 7, -0.0059413), (-2, -2.0, -1, -1, -0.0065115), (-2, -2.0, -1, -1, 0.0113), (61, 0.5, 9, 12, 0.0011421), (3, -0.51, 10, 11, 0.0004398), (-2, -2.0, -1, -1, -0.0073775), (-2, -2.0, -1, -1, 0.0011275), (107, 0.5, 13, 14, 0.010393), (-2, -2.0, -1, -1, 0.0067843), (-2, -2.0, -1, -1, 0.0289543)], [(14, 0.5, 1, 8, 0.0), (97, 0.5, 2, 5, -0.0006523), (75, 1.5, 3, 4, -0.001177), (-2, -2.0, -1, -1, -0.0014925), (-2, -2.0, -1, -1, 0.0147362), (84, 0.5, 6, 7, 0.0060052), (-2, -2.0, -1, -1, 0.0040445), (-2, -2.0, -1, -1, 0.0250287), (61, 0.5, 9, 12, 0.0061503), (42, 0.5, 10, 11, 0.0041765), (-2, -2.0, -1, -1, 0.0024065), (-2, -2.0, -1, -1, 0.0300816), (4, 0.55, 13, 14, 0.0305916), (-2, -2.0, -1, -1, 0.0434732), (-2, -2.0, -1, -1, 0.0186441)], [(8, 0.5, 1, 6, 0.0), (3, 2.63, 2, 5, -0.0008213), (0, 10.5, 3, 4, -0.00098), (-2, -2.0, -1, -1, -0.0001273), (-2, -2.0, -1, -1, -0.0064307), (-2, -2.0, -1, -1, 0.0214736), (7, 0.5, 7, 10, 0.0044913), (0, 6.5, 8, 9, -0.0018363), (-2, -2.0, -1, -1, 0.0055601), (-2, -2.0, -1, -1, -0.0077443), (3, 0.27, 11, 12, 0.0111292), (-2, -2.0, -1, -1, 0.0082685), (-2, -2.0, -1, -1, 0.0344664)], [(1, 16.5, 1, 8, 0.0), (0, 3.5, 2, 5, -0.0024486), (1, 6.5, 3, 4, 0.0007692), (-2, -2.0, -1, -1, -0.0025744), (-2, -2.0, -1, -1, 0.0020122), (91, 0.5, 6, 7, -0.005449), (-2, -2.0, -1, -1, -0.0061099), (-2, -2.0, -1, -1, 0.0059334), (5, 1.5, 9, 12, 0.0014913), (1, 34.5, 10, 11, 0.0038456), (-2, -2.0, -1, -1, 0.0018326), (-2, -2.0, -1, -1, 0.0103559), (91, 0.5, 13, 14, -0.0010992), (-2, -2.0, -1, -1, -0.002511), (-2, -2.0, -1, -1, 0.0061713)], [(60, 0.5, 1, 8, 0.0), (97, 0.5, 2, 5, -0.0004116), (75, 1.5, 3, 4, -0.0010095), (-2, -2.0, -1, -1, -0.0012882), (-2, -2.0, -1, -1, 0.0134422), (68, 0.5, 6, 7, 0.0061491), (-2, -2.0, -1, -1, 0.004077), (-2, -2.0, -1, -1, 0.0226273), (103, 0.5, 9, 12, 0.0086883), (7, 1.5, 10, 11, 0.0009562), (-2, -2.0, -1, -1, -0.0030579), (-2, -2.0, -1, -1, 0.0203885), (0, 7.5, 13, 14, 0.0346723), (-2, -2.0, -1, -1, 0.0442369), (-2, -2.0, -1, -1, 0.0240412)], [(82, 0.5, 1, 8, 0.0), (61, 0.5, 2, 5, 0.0002771), (0, 8.5, 3, 4, -0.0002491), (-2, -2.0, -1, -1, 0.0010948), (-2, -2.0, -1, -1, -0.0031449), (107, 0.5, 6, 7, 0.0073561), (-2, -2.0, -1, -1, 0.0040047), (-2, -2.0, -1, -1, 0.0255429), (5, 1.5, 9, 12, -0.0125796), (0, 6.5, 10, 11, -0.0143018), (-2, -2.0, -1, -1, -0.0117614), (-2, -2.0, -1, -1, -0.0217366), (-2, -2.0, -1, -1, -0.0034579)], [(88, 0.5, 1, 8, 0.0), (91, 0.5, 2, 5, -0.0004384), (5, 1.5, 3, 4, -0.0009712), (-2, -2.0, -1, -1, 0.0005937), (-2, -2.0, -1, -1, -0.0039227), (6, 2.5, 6, 7, 0.0059936), (-2, -2.0, -1, -1, 0.0090833), (-2, -2.0, -1, -1, -0.0146598), (5, 2.5, 9, 12, 0.0077029), (106, 0.5, 10, 11, 0.0101067), (-2, -2.0, -1, -1, 0.0147522), (-2, -2.0, -1, -1, -0.0027348), (-2, -2.0, -1, -1, -0.0101371)], [(1, 12.5, 1, 8, 0.0), (0, 5.5, 2, 5, -0.0029542), (8, 0.5, 3, 4, -0.000573), (-2, -2.0, -1, -1, -0.0013171), (-2, -2.0, -1, -1, 0.0091313), (75, 0.5, 6, 7, -0.0073408), (-2, -2.0, -1, -1, -0.0086895), (-2, -2.0, -1, -1, -0.0001458), (61, 0.5, 9, 12, 0.0011317), (3, -0.51, 10, 11, 0.0004958), (-2, -2.0, -1, -1, -0.0070188), (-2, -2.0, -1, -1, 0.0011817), (50, 0.5, 13, 14, 0.0094149), (-2, -2.0, -1, -1, 0.0122668), (-2, -2.0, -1, -1, -0.010668)], [(14, 0.5, 1, 8, 0.0), (82, 0.5, 2, 5, -0.0005846), (0, 8.5, 3, 4, -0.0003128), (-2, -2.0, -1, -1, 0.0008511), (-2, -2.0, -1, -1, -0.0028741), (5, 1.5, 6, 7, -0.0120355), (-2, -2.0, -1, -1, -0.0135089), (-2, -2.0, -1, -1, -0.0038841), (61, 0.5, 9, 12, 0.0055126), (71, 0.5, 10, 11, 0.0037302), (-2, -2.0, -1, -1, 0.0019287), (-2, -2.0, -1, -1, 0.0271975), (4, 0.55, 13, 14, 0.0275842), (-2, -2.0, -1, -1, 0.0395929), (-2, -2.0, -1, -1, 0.0164464)], [(97, 0.5, 1, 8, 0.0), (60, 0.5, 2, 5, -0.0005291), (75, 1.5, 3, 4, -0.000957), (-2, -2.0, -1, -1, -0.0012237), (-2, -2.0, -1, -1, 0.0128736), (103, 0.5, 6, 7, 0.0079806), (-2, -2.0, -1, -1, 0.0004754), (-2, -2.0, -1, -1, 0.0349102), (68, 0.5, 9, 12, 0.0060048), (84, 0.5, 10, 11, 0.0040777), (-2, -2.0, -1, -1, 0.0022388), (-2, -2.0, -1, -1, 0.023713), (1, 33.5, 13, 14, 0.0215967), (-2, -2.0, -1, -1, 0.0112138), (-2, -2.0, -1, -1, 0.0281494)], [(104, 0.5, 1, 8, 0.0), (7, 0.5, 2, 5, -0.000645), (0, 4.5, 3, 4, -0.0022372), (-2, -2.0, -1, -1, 0.0008204), (-2, -2.0, -1, -1, -0.0049829), (60, 0.5, 6, 7, 0.0016333), (-2, -2.0, -1, -1, 0.0007019), (-2, -2.0, -1, -1, 0.0175785), (112, 0.5, 9, 12, 0.0048786), (3, 0.05, 10, 11, 0.0031229), (-2, -2.0, -1, -1, 0.0012872), (-2, -2.0, -1, -1, 0.0155549), (1, 22.0, 13, 14, 0.0259638), (-2, -2.0, -1, -1, 0.0122182), (-2, -2.0, -1, -1, 0.0367157)], [(1, 6.5, 1, 6, 0.0), (3, 0.32, 2, 5, -0.0053184), (75, 0.5, 3, 4, -0.0044563), (-2, -2.0, -1, -1, -0.0054893), (-2, -2.0, -1, -1, 0.0018114), (-2, -2.0, -1, -1, -0.0180718), (68, 0.5, 7, 10, 0.0005831), (88, 0.5, 8, 9, 0.0001804), (-2, -2.0, -1, -1, -0.0003273), (-2, -2.0, -1, -1, 0.0084924), (75, 0.5, 11, 12, 0.0101166), (-2, -2.0, -1, -1, 0.0050106), (-2, -2.0, -1, -1, 0.0329533)], [(8, 0.5, 1, 8, 0.0), (0, 10.5, 2, 5, -0.0007344), (30, 0.5, 3, 4, -2.07e-05), (-2, -2.0, -1, -1, 0.0003964), (-2, -2.0, -1, -1, -0.0086138), (3, 2.63, 6, 7, -0.0051077), (-2, -2.0, -1, -1, -0.0060816), (-2, -2.0, -1, -1, 0.0167807), (7, 0.5, 9, 12, 0.004016), (3, 0.82, 10, 11, -0.0015784), (-2, -2.0, -1, -1, 0.0011174), (-2, -2.0, -1, -1, -0.0168244), (3, 0.27, 13, 14, 0.0098846), (-2, -2.0, -1, -1, 0.0071339), (-2, -2.0, -1, -1, 0.0323234)], [(1, 16.5, 1, 8, 0.0), (0, 7.5, 2, 5, -0.0021893), (104, 0.5, 3, 4, -0.0006907), (-2, -2.0, -1, -1, -0.0013119), (-2, -2.0, -1, -1, 0.0069341), (75, 0.5, 6, 7, -0.0077126), (-2, -2.0, -1, -1, -0.0090731), (-2, -2.0, -1, -1, -4.72e-05), (5, 1.5, 9, 12, 0.0013334), (1, 34.5, 10, 11, 0.0034129), (-2, -2.0, -1, -1, 0.00154), (-2, -2.0, -1, -1, 0.0094704), (91, 0.5, 13, 14, -0.0009549), (-2, -2.0, -1, -1, -0.002247), (-2, -2.0, -1, -1, 0.0056994)], [(82, 0.5, 1, 8, 0.0), (5, 1.5, 2, 5, 0.0002511), (1, 34.5, 3, 4, 0.0015896), (-2, -2.0, -1, -1, 0.0004424), (-2, -2.0, -1, -1, 0.0096279), (91, 0.5, 6, 7, -0.0018804), (-2, -2.0, -1, -1, -0.0030716), (-2, -2.0, -1, -1, 0.0054641), (5, 1.5, 9, 12, -0.0114024), (0, 6.5, 10, 11, -0.0129709), (-2, -2.0, -1, -1, -0.0105964), (-2, -2.0, -1, -1, -0.0199201), (-2, -2.0, -1, -1, -0.0030948)], [(28, 0.5, 1, 8, 0.0), (104, 0.5, 2, 5, 0.0001744), (97, 0.5, 3, 4, -0.0005086), (-2, -2.0, -1, -1, -0.001044), (-2, -2.0, -1, -1, 0.0054035), (112, 0.5, 6, 7, 0.005448), (-2, -2.0, -1, -1, 0.0037961), (-2, -2.0, -1, -1, 0.0246651), (119, 0.5, 9, 10, -0.0156788), (-2, -2.0, -1, -1, -0.0088861), (-2, -2.0, -1, -1, -0.0212054)], [(1, 6.5, 1, 6, 0.0), (3, 0.32, 2, 5, -0.0049461), (5, 0.5, 3, 4, -0.004127), (-2, -2.0, -1, -1, -0.0010586), (-2, -2.0, -1, -1, -0.0060828), (-2, -2.0, -1, -1, -0.0170637), (61, 0.5, 7, 10, 0.0005422), (0, 8.5, 8, 9, 1.56e-05), (-2, -2.0, -1, -1, 0.0014371), (-2, -2.0, -1, -1, -0.0028365), (107, 0.5, 11, 12, 0.0074425), (-2, -2.0, -1, -1, 0.0043098), (-2, -2.0, -1, -1, 0.0248443)], [(8, 0.5, 1, 8, 0.0), (75, 1.5, 2, 5, -0.0006944), (0, 10.5, 3, 4, -0.0009361), (-2, -2.0, -1, -1, -0.0002219), (-2, -2.0, -1, -1, -0.0053347), (7, 0.5, 6, 7, 0.0111993), (-2, -2.0, -1, -1, 0.0049355), (-2, -2.0, -1, -1, 0.0247418), (7, 0.5, 9, 12, 0.0037975), (3, 0.82, 10, 11, -0.0014951), (-2, -2.0, -1, -1, 0.0010785), (-2, -2.0, -1, -1, -0.0160497), (3, 0.27, 13, 14, 0.0093496), (-2, -2.0, -1, -1, 0.0067025), (-2, -2.0, -1, -1, 0.0309433)], [(82, 0.5, 1, 8, 0.0), (48, 0.5, 2, 5, 0.0002397), (61, 0.5, 3, 4, 0.0004603), (-2, -2.0, -1, -1, 9.3e-06), (-2, -2.0, -1, -1, 0.0065509), (1, 20.5, 6, 7, -0.0119059), (-2, -2.0, -1, -1, -0.0099718), (-2, -2.0, -1, -1, -0.0185025), (5, 1.5, 9, 12, -0.010881), (0, 6.5, 10, 11, -0.0123891), (-2, -2.0, -1, -1, -0.0101257), (-2, -2.0, -1, -1, -0.0190133), (-2, -2.0, -1, -1, -0.0028926)], [(1, 22.5, 1, 8, 0.0), (0, 7.5, 2, 5, -0.0015282), (91, 0.5, 3, 4, 3.3e-06), (-2, -2.0, -1, -1, -0.0002821), (-2, -2.0, -1, -1, 0.0185384), (75, 0.5, 6, 7, -0.006874), (-2, -2.0, -1, -1, -0.0082577), (-2, -2.0, -1, -1, 0.0017645), (28, 0.5, 9, 12, 0.0016521), (5, 1.5, 10, 11, 0.0019678), (-2, -2.0, -1, -1, 0.0045672), (-2, -2.0, -1, -1, -0.0003773), (-2, -2.0, -1, -1, -0.0160459)], [(104, 0.5, 1, 8, 0.0), (48, 0.5, 2, 5, -0.0005712), (60, 0.5, 3, 4, -0.0003421), (-2, -2.0, -1, -1, -0.0007091), (-2, -2.0, -1, -1, 0.0070862), (56, 0.5, 6, 7, -0.0130127), (-2, -2.0, -1, -1, -0.0154487), (-2, -2.0, -1, -1, -0.0045473), (112, 0.5, 9, 12, 0.0043201), (3, 0.05, 10, 11, 0.0027195), (-2, -2.0, -1, -1, 0.000964), (-2, -2.0, -1, -1, 0.0146083), (1, 22.0, 13, 14, 0.0235425), (-2, -2.0, -1, -1, 0.0104395), (-2, -2.0, -1, -1, 0.0337917)], [(97, 0.5, 1, 8, 0.0), (0, 10.5, 2, 5, -0.0004661), (91, 0.5, 3, 4, 0.0002689), (-2, -2.0, -1, -1, -0.000252), (-2, -2.0, -1, -1, 0.0101297), (1, 33.5, 6, 7, -0.004812), (-2, -2.0, -1, -1, -0.0088595), (-2, -2.0, -1, -1, -0.0018727), (7, 1.5, 9, 12, 0.00529), (118, 0.5, 10, 11, 0.0008348), (-2, -2.0, -1, -1, 0.0036386), (-2, -2.0, -1, -1, -0.0179276), (46, 0.5, 13, 14, 0.010856), (-2, -2.0, -1, -1, 0.0136479), (-2, -2.0, -1, -1, -0.0163901)], [(82, 0.5, 1, 6, 0.0), (11, 0.5, 2, 5, 0.0002297), (1, 6.5, 3, 4, 0.000345), (-2, -2.0, -1, -1, -0.0043621), (-2, -2.0, -1, -1, 0.0008561), (-2, -2.0, -1, -1, -0.0210313), (5, 1.5, 7, 10, -0.0104298), (7, 0.5, 8, 9, -0.0118628), (-2, -2.0, -1, -1, -0.014306), (-2, -2.0, -1, -1, -0.0057028), (-2, -2.0, -1, -1, -0.0028401)], [(3, -0.51, 1, 8, 0.0), (116, 0.5, 2, 5, -0.0054912), (0, 9.5, 3, 4, -0.0073751), (-2, -2.0, -1, -1, -0.0044737), (-2, -2.0, -1, -1, -0.0155031), (5, 1.5, 6, 7, 0.0082517), (-2, -2.0, -1, -1, 0.0206835), (-2, -2.0, -1, -1, -0.0047671), (1, 22.5, 9, 12, 0.0004278), (0, 8.5, 10, 11, -0.0011819), (-2, -2.0, -1, -1, -7.33e-05), (-2, -2.0, -1, -1, -0.0073529), (28, 0.5, 13, 14, 0.0022446), (-2, -2.0, -1, -1, 0.0025707), (-2, -2.0, -1, -1, -0.0147235)], [(8, 0.5, 1, 8, 0.0), (106, 1.5, 2, 5, -0.0006537), (75, 0.5, 3, 4, -0.0008747), (-2, -2.0, -1, -1, -0.0015583), (-2, -2.0, -1, -1, 0.0035642), (10, 0.5, 6, 7, 0.011554), (-2, -2.0, -1, -1, -0.0002712), (-2, -2.0, -1, -1, 0.0276586), (7, 0.5, 9, 12, 0.0035749), (0, 6.5, 10, 11, -0.0014002), (-2, -2.0, -1, -1, 0.0051738), (-2, -2.0, -1, -1, -0.0066512), (3, 0.27, 13, 14, 0.0087939), (-2, -2.0, -1, -1, 0.006258), (-2, -2.0, -1, -1, 0.0294809)], [(68, 0.5, 1, 8, 0.0), (88, 0.5, 2, 5, -0.000313), (0, 8.5, 3, 4, -0.0007036), (-2, -2.0, -1, -1, 0.0005042), (-2, -2.0, -1, -1, -0.0035517), (5, 2.5, 6, 7, 0.0065713), (-2, -2.0, -1, -1, 0.0088525), (-2, -2.0, -1, -1, -0.0095166), (75, 0.5, 9, 12, 0.0072959), (6, 0.5, 10, 11, 0.0029678), (-2, -2.0, -1, -1, 0.0158853), (-2, -2.0, -1, -1, -0.0011132), (-2, -2.0, -1, -1, 0.0296497)], [(104, 0.5, 1, 8, 0.0), (60, 0.5, 2, 5, -0.0005447), (2, 7.5, 3, 4, -0.0008958), (-2, -2.0, -1, -1, -0.0011071), (-2, -2.0, -1, -1, 0.0172533), (103, 0.5, 6, 7, 0.0066993), (-2, -2.0, -1, -1, -0.0009819), (-2, -2.0, -1, -1, 0.0292515), (112, 0.5, 9, 12, 0.0041199), (3, 0.05, 10, 11, 0.0025938), (-2, -2.0, -1, -1, 0.0009148), (-2, -2.0, -1, -1, 0.0139638), (1, 22.0, 13, 14, 0.0224483), (-2, -2.0, -1, -1, 0.0100124), (-2, -2.0, -1, -1, 0.0321756)], [(91, 0.5, 1, 8, 0.0), (5, 1.5, 2, 5, -0.0004188), (1, 34.5, 3, 4, 0.0008579), (-2, -2.0, -1, -1, -0.000173), (-2, -2.0, -1, -1, 0.0081221), (0, 6.5, 6, 7, -0.0027587), (-2, -2.0, -1, -1, 0.0016761), (-2, -2.0, -1, -1, -0.0045792), (6, 2.5, 9, 12, 0.0052575), (4, 0.21, 10, 11, 0.007998), (-2, -2.0, -1, -1, 0.0061853), (-2, -2.0, -1, -1, 0.0334847), (-2, -2.0, -1, -1, -0.0134678)], [(37, 0.5, 1, 8, 0.0), (8, 0.5, 2, 5, 0.0001153), (3, 2.63, 3, 4, -0.0005381), (-2, -2.0, -1, -1, -0.0006717), (-2, -2.0, -1, -1, 0.0181363), (7, 0.5, 6, 7, 0.0037102), (-2, -2.0, -1, -1, -0.0007706), (-2, -2.0, -1, -1, 0.0083092), (-2, -2.0, -1, -1, -0.0191132)], [(82, 0.5, 1, 8, 0.0), (0, 8.5, 2, 5, 0.0002175), (91, 0.5, 3, 4, 0.001268), (-2, -2.0, -1, -1, 0.0008812), (-2, -2.0, -1, -1, 0.0133755), (1, 33.5, 6, 7, -0.001877), (-2, -2.0, -1, -1, -0.0048584), (-2, -2.0, -1, -1, 0.0012887), (5, 1.5, 9, 12, -0.0098771), (7, 0.5, 10, 11, -0.0112301), (-2, -2.0, -1, -1, -0.0135887), (-2, -2.0, -1, -1, -0.0052832), (-2, -2.0, -1, -1, -0.0027112)], [(97, 0.5, 1, 8, 0.0), (0, 10.5, 2, 5, -0.0004313), (91, 0.5, 3, 4, 0.0002676), (-2, -2.0, -1, -1, -0.000203), (-2, -2.0, -1, -1, 0.0091775), (3, -0.61, 6, 7, -0.0045638), (-2, -2.0, -1, -1, -0.0153836), (-2, -2.0, -1, -1, -0.0036227), (84, 0.5, 9, 12, 0.0048944), (68, 0.5, 10, 11, 0.0034882), (-2, -2.0, -1, -1, 0.0015575), (-2, -2.0, -1, -1, 0.0177719), (-2, -2.0, -1, -1, 0.0219385)], [(11, 0.5, 1, 8, 0.0), (97, 0.5, 2, 5, 0.0001056), (0, 8.5, 3, 4, -0.0003226), (-2, -2.0, -1, -1, 0.000793), (-2, -2.0, -1, -1, -0.0028788), (84, 0.5, 6, 7, 0.0049764), (-2, -2.0, -1, -1, 0.0036477), (-2, -2.0, -1, -1, 0.0209513), (-2, -2.0, -1, -1, -0.0199003)], [(104, 0.5, 1, 8, 0.0), (48, 0.5, 2, 5, -0.0005193), (102, 0.5, 3, 4, -0.0003035), (-2, -2.0, -1, -1, -0.0006148), (-2, -2.0, -1, -1, 0.0075177), (56, 0.5, 6, 7, -0.0122352), (-2, -2.0, -1, -1, -0.0145502), (-2, -2.0, -1, -1, -0.00419), (112, 0.5, 9, 12, 0.0039273), (68, 0.5, 10, 11, 0.0024715), (-2, -2.0, -1, -1, 0.0009614), (-2, -2.0, -1, -1, 0.0142599), (1, 22.0, 13, 14, 0.0214115), (-2, -2.0, -1, -1, 0.0095088), (-2, -2.0, -1, -1, 0.0307217)], [(88, 0.5, 1, 8, 0.0), (68, 0.5, 2, 5, -0.0003396), (106, 1.5, 3, 4, -0.0006515), (-2, -2.0, -1, -1, -0.000846), (-2, -2.0, -1, -1, 0.0147125), (75, 0.5, 6, 7, 0.0069577), (-2, -2.0, -1, -1, 0.0034163), (-2, -2.0, -1, -1, 0.0269093), (76, 0.5, 9, 12, 0.0059676), (1, 14.5, 10, 11, 0.008273), (-2, -2.0, -1, -1, -0.0093849), (-2, -2.0, -1, -1, 0.0108333), (-2, -2.0, -1, -1, -0.0098626)], [(37, 0.5, 1, 8, 0.0), (8, 0.5, 2, 5, 0.0001102), (75, 1.5, 3, 4, -0.000511), (-2, -2.0, -1, -1, -0.0007351), (-2, -2.0, -1, -1, 0.0104603), (7, 0.5, 6, 7, 0.0035282), (-2, -2.0, -1, -1, -0.0006723), (-2, -2.0, -1, -1, 0.0078394), (-2, -2.0, -1, -1, -0.0182719)], [(61, 0.5, 1, 8, 0.0), (0, 6.5, 2, 5, -0.0003858), (8, 0.5, 3, 4, 0.0012088), (-2, -2.0, -1, -1, 0.0005974), (-2, -2.0, -1, -1, 0.0072274), (1, 28.5, 6, 7, -0.002098), (-2, -2.0, -1, -1, -0.0050912), (-2, -2.0, -1, -1, 0.0005842), (60, 0.5, 9, 12, 0.0051255), (14, 0.5, 10, 11, 0.0016733), (-2, -2.0, -1, -1, -0.000586), (-2, -2.0, -1, -1, 0.0210716), (107, 0.5, 13, 14, 0.0190504), (-2, -2.0, -1, -1, 0.0066684), (-2, -2.0, -1, -1, 0.0499959)], [(82, 0.5, 1, 8, 0.0), (15, 0.5, 2, 5, 0.0002069), (46, 0.5, 3, 4, 0.000476), (-2, -2.0, -1, -1, 0.0007481), (-2, -2.0, -1, -1, -0.0081182), (75, 0.5, 6, 7, -0.007327), (-2, -2.0, -1, -1, -0.0104772), (-2, -2.0, -1, -1, 0.0077066), (5, 1.5, 9, 12, -0.0093942), (0, 6.5, 10, 11, -0.0106759), (-2, -2.0, -1, -1, -0.0085339), (-2, -2.0, -1, -1, -0.0169444), (-2, -2.0, -1, -1, -0.0026056)], [(11, 0.5, 1, 8, 0.0), (28, 0.5, 2, 5, 0.0001005), (104, 0.5, 3, 4, 0.000247), (-2, -2.0, -1, -1, -0.0003102), (-2, -2.0, -1, -1, 0.0045233), (1, 31.5, 6, 7, -0.0129958), (-2, -2.0, -1, -1, -0.0075532), (-2, -2.0, -1, -1, -0.019322), (-2, -2.0, -1, -1, -0.0189528)], [(1, 6.5, 1, 6, 0.0), (3, 0.32, 2, 5, -0.0041496), (75, 0.5, 3, 4, -0.0033796), (-2, -2.0, -1, -1, -0.0043266), (-2, -2.0, -1, -1, 0.0023661), (-2, -2.0, -1, -1, -0.015541), (61, 0.5, 7, 10, 0.0004549), (46, 0.5, 8, 9, 1e-07), (-2, -2.0, -1, -1, 0.0003417), (-2, -2.0, -1, -1, -0.009591), (107, 0.5, 11, 12, 0.0064143), (-2, -2.0, -1, -1, 0.0036457), (-2, -2.0, -1, -1, 0.0217941)], [(3, -0.51, 1, 8, 0.0), (116, 0.5, 2, 5, -0.0049113), (0, 11.5, 3, 4, -0.0067332), (-2, -2.0, -1, -1, -0.0053419), (-2, -2.0, -1, -1, -0.0215412), (5, 1.5, 6, 7, 0.0083791), (-2, -2.0, -1, -1, 0.0199227), (-2, -2.0, -1, -1, -0.0037094), (1, 22.5, 9, 12, 0.0003826), (0, 3.5, 10, 11, -0.0010118), (-2, -2.0, -1, -1, 0.0016436), (-2, -2.0, -1, -1, -0.0032492), (119, 1.5, 13, 14, 0.0019565), (-2, -2.0, -1, -1, 0.0028101), (-2, -2.0, -1, -1, -0.0031472)], [(37, 0.5, 1, 8, 0.0), (0, 8.5, 2, 5, 0.0001055), (91, 0.5, 3, 4, 0.0010835), (-2, -2.0, -1, -1, 0.0007378), (-2, -2.0, -1, -1, 0.0118639), (1, 33.5, 6, 7, -0.0018717), (-2, -2.0, -1, -1, -0.0045811), (-2, -2.0, -1, -1, 0.001027), (-2, -2.0, -1, -1, -0.0174927)], [(7, 1.5, 1, 8, 0.0), (0, 8.5, 2, 5, -0.0004747), (91, 0.5, 3, 4, 0.000625), (-2, -2.0, -1, -1, 0.0002698), (-2, -2.0, -1, -1, 0.0114001), (1, 33.5, 6, 7, -0.0033185), (-2, -2.0, -1, -1, -0.0068266), (-2, -2.0, -1, -1, -7.4e-06), (3, 1.74, 9, 12, 0.0038915), (76, 0.5, 10, 11, 0.0028811), (-2, -2.0, -1, -1, 0.0040536), (-2, -2.0, -1, -1, -0.0125557), (-2, -2.0, -1, -1, 0.0274145)], [(48, 0.5, 1, 8, 0.0), (82, 0.5, 2, 5, 0.0001788), (18, 0.5, 3, 4, 0.0003847), (-2, -2.0, -1, -1, 0.000733), (-2, -2.0, -1, -1, -0.0054627), (7, 0.5, 6, 7, -0.0090052), (-2, -2.0, -1, -1, -0.0107445), (-2, -2.0, -1, -1, -0.0039071), (1, 20.5, 9, 12, -0.0100627), (56, 0.5, 10, 11, -0.0083151), (-2, -2.0, -1, -1, -0.0099517), (-2, -2.0, -1, -1, -0.003344), (-2, -2.0, -1, -1, -0.0160229)], [(35, 0.5, 1, 8, 0.0), (14, 0.5, 2, 5, 0.0001633), (106, 1.5, 3, 4, -0.0002842), (-2, -2.0, -1, -1, -0.0004779), (-2, -2.0, -1, -1, 0.0112527), (42, 0.5, 6, 7, 0.0044184), (-2, -2.0, -1, -1, 0.002792), (-2, -2.0, -1, -1, 0.0250476), (119, 1.5, 9, 12, -0.010611), (7, 0.5, 10, 11, -0.0080505), (-2, -2.0, -1, -1, -0.0059135), (-2, -2.0, -1, -1, -0.0115374), (-2, -2.0, -1, -1, -0.0215172)], [(33, 0.5, 1, 8, 0.0), (7, 1.5, 2, 5, 8.28e-05), (0, 8.5, 3, 4, -0.0003875), (-2, -2.0, -1, -1, 0.0007079), (-2, -2.0, -1, -1, -0.0032087), (3, 1.74, 6, 7, 0.003977), (-2, -2.0, -1, -1, 0.0030106), (-2, -2.0, -1, -1, 0.0261694), (-2, -2.0, -1, -1, -0.0207326)], [(37, 0.5, 1, 8, 0.0), (3, -0.51, 2, 5, 0.0001013), (116, 0.5, 3, 4, -0.0046167), (-2, -2.0, -1, -1, -0.0063677), (-2, -2.0, -1, -1, 0.0081574), (46, 0.5, 6, 7, 0.0004712), (-2, -2.0, -1, -1, 0.0007465), (-2, -2.0, -1, -1, -0.0071522), (-2, -2.0, -1, -1, -0.0167813)], [(11, 0.5, 1, 8, -0.0), (97, 0.5, 2, 5, 9.48e-05), (0, 10.5, 3, 4, -0.0002976), (-2, -2.0, -1, -1, 0.0003615), (-2, -2.0, -1, -1, -0.0041714), (84, 0.5, 6, 7, 0.004558), (-2, -2.0, -1, -1, 0.0032584), (-2, -2.0, -1, -1, 0.0201835), (-2, -2.0, -1, -1, -0.0178704)], [(75, 1.5, 1, 8, 0.0), (91, 0.5, 2, 5, -0.0001748), (60, 0.5, 3, 4, -0.0005895), (-2, -2.0, -1, -1, -0.0009325), (-2, -2.0, -1, -1, 0.0070679), (6, 2.5, 6, 7, 0.0049925), (-2, -2.0, -1, -1, 0.0075405), (-2, -2.0, -1, -1, -0.0121981), (7, 0.5, 9, 12, 0.0095706), (1, 28.5, 10, 11, 0.0029103), (-2, -2.0, -1, -1, 0.0074376), (-2, -2.0, -1, -1, -0.0095154), (-2, -2.0, -1, -1, 0.0232839)], [(1, 6.5, 1, 6, -0.0), (3, 0.32, 2, 5, -0.0038783), (75, 0.5, 3, 4, -0.0031503), (-2, -2.0, -1, -1, -0.004054), (-2, -2.0, -1, -1, 0.0023332), (-2, -2.0, -1, -1, -0.014648), (68, 0.5, 7, 10, 0.0004252), (88, 0.5, 8, 9, 0.0001055), (-2, -2.0, -1, -1, -0.0002884), (-2, -2.0, -1, -1, 0.0065548), (75, 0.5, 11, 12, 0.0079944), (-2, -2.0, -1, -1, 0.0042115), (-2, -2.0, -1, -1, 0.0249136)], [(28, 0.5, 1, 8, 0.0), (104, 0.5, 2, 5, 0.0001352), (102, 0.5, 3, 4, -0.0003983), (-2, -2.0, -1, -1, -0.0006922), (-2, -2.0, -1, -1, 0.0070624), (112, 0.5, 6, 7, 0.0042547), (-2, -2.0, -1, -1, 0.0028835), (-2, -2.0, -1, -1, 0.0202061), (1, 31.5, 9, 10, -0.0121591), (-2, -2.0, -1, -1, -0.0067404), (-2, -2.0, -1, -1, -0.0184575)], [(48, 0.5, 1, 8, 0.0), (61, 0.5, 2, 5, 0.0001695), (0, 11.5, 3, 4, -0.0001894), (-2, -2.0, -1, -1, 0.0002494), (-2, -2.0, -1, -1, -0.0057034), (60, 0.5, 6, 7, 0.0049548), (-2, -2.0, -1, -1, 0.0017762), (-2, -2.0, -1, -1, 0.0174464), (1, 20.5, 9, 12, -0.0095399), (56, 0.5, 10, 11, -0.0078832), (-2, -2.0, -1, -1, -0.0094691), (-2, -2.0, -1, -1, -0.0030661), (-2, -2.0, -1, -1, -0.0151902)], [(82, 0.5, 1, 8, 0.0), (5, 1.5, 2, 5, 0.0001889), (1, 34.5, 3, 4, 0.0012426), (-2, -2.0, -1, -1, 0.0003441), (-2, -2.0, -1, -1, 0.0075384), (91, 0.5, 6, 7, -0.0014891), (-2, -2.0, -1, -1, -0.0024207), (-2, -2.0, -1, -1, 0.0042551), (7, 0.5, 9, 12, -0.0085786), (10, 0.5, 10, 11, -0.0102351), (-2, -2.0, -1, -1, -0.0071644), (-2, -2.0, -1, -1, -0.0153841), (-2, -2.0, -1, -1, -0.003723)], [(35, 0.5, 1, 8, 0.0), (14, 0.5, 2, 5, 0.0001553), (106, 1.5, 3, 4, -0.0002654), (-2, -2.0, -1, -1, -0.00045), (-2, -2.0, -1, -1, 0.0107298), (42, 0.5, 6, 7, 0.0041559), (-2, -2.0, -1, -1, 0.0026027), (-2, -2.0, -1, -1, 0.0238557), (119, 1.5, 9, 12, -0.0100932), (7, 0.5, 10, 11, -0.0076905), (-2, -2.0, -1, -1, -0.0054893), (-2, -2.0, -1, -1, -0.0112822), (-2, -2.0, -1, -1, -0.0203272)], [(33, 0.5, 1, 8, 0.0), (18, 0.5, 2, 5, 7.86e-05), (88, 0.5, 3, 4, 0.0003814), (-2, -2.0, -1, -1, 3.3e-06), (-2, -2.0, -1, -1, 0.0069213), (93, 0.5, 6, 7, -0.0051842), (-2, -2.0, -1, -1, -0.0032969), (-2, -2.0, -1, -1, -0.0185587), (-2, -2.0, -1, -1, -0.0196931)], [(0, 6.5, 1, 8, 0.0), (8, 0.5, 2, 5, 0.0012472), (1, 11.5, 3, 4, 0.0007222), (-2, -2.0, -1, -1, -0.001441), (-2, -2.0, -1, -1, 0.0018752), (24, 0.5, 6, 7, 0.0066494), (-2, -2.0, -1, -1, 0.008189), (-2, -2.0, -1, -1, -0.0127874), (7, 0.5, 9, 12, -0.0012539), (1, 30.5, 10, 11, -0.0038984), (-2, -2.0, -1, -1, -0.0070641), (-2, -2.0, -1, -1, -0.0002041), (3, 0.26, 13, 14, 0.0006989), (-2, -2.0, -1, -1, -0.0011322), (-2, -2.0, -1, -1, 0.0095402)], [(107, 1.5, 1, 8, 0.0), (0, 10.5, 2, 5, -8.99e-05), (1, 25.5, 3, 4, 0.0004941), (-2, -2.0, -1, -1, -0.0006469), (-2, -2.0, -1, -1, 0.0028076), (97, 0.5, 6, 7, -0.0031057), (-2, -2.0, -1, -1, -0.0045476), (-2, -2.0, -1, -1, 0.003127), (-2, -2.0, -1, -1, 0.017211)], [(37, 0.5, 1, 8, -0.0), (0, 8.5, 2, 5, 9.63e-05), (91, 0.5, 3, 4, 0.0009884), (-2, -2.0, -1, -1, 0.0006888), (-2, -2.0, -1, -1, 0.0103304), (1, 33.5, 6, 7, -0.0017072), (-2, -2.0, -1, -1, -0.0041528), (-2, -2.0, -1, -1, 0.0009092), (-2, -2.0, -1, -1, -0.0159646)], [(75, 1.5, 1, 8, 0.0), (91, 0.5, 2, 5, -0.0001665), (0, 4.5, 3, 4, -0.000549), (-2, -2.0, -1, -1, 0.0015739), (-2, -2.0, -1, -1, -0.0017322), (6, 2.5, 6, 7, 0.0045997), (-2, -2.0, -1, -1, 0.0069919), (-2, -2.0, -1, -1, -0.0115394), (7, 0.5, 9, 12, 0.0091178), (1, 28.5, 10, 11, 0.0029048), (-2, -2.0, -1, -1, 0.0073499), (-2, -2.0, -1, -1, -0.0092953), (-2, -2.0, -1, -1, 0.02191)], [(11, 0.5, 1, 8, 0.0), (15, 0.5, 2, 5, 8.89e-05), (28, 0.5, 3, 4, 0.0003205), (-2, -2.0, -1, -1, 0.0004557), (-2, -2.0, -1, -1, -0.0131082), (75, 0.5, 6, 7, -0.0065063), (-2, -2.0, -1, -1, -0.0094521), (-2, -2.0, -1, -1, 0.0075521), (-2, -2.0, -1, -1, -0.016762)], [(82, 0.5, 1, 8, 0.0), (18, 0.5, 2, 5, 0.0001812), (88, 0.5, 3, 4, 0.0004811), (-2, -2.0, -1, -1, 0.0001191), (-2, -2.0, -1, -1, 0.0066207), (93, 0.5, 6, 7, -0.0049348), (-2, -2.0, -1, -1, -0.0031474), (-2, -2.0, -1, -1, -0.0176014), (7, 0.5, 9, 12, -0.0082268), (10, 0.5, 10, 11, -0.0098249), (-2, -2.0, -1, -1, -0.0069228), (-2, -2.0, -1, -1, -0.014691), (-2, -2.0, -1, -1, -0.0035428)], [(0, 11.5, 1, 8, 0.0), (91, 0.5, 2, 5, 0.0003554), (1, 25.5, 3, 4, -3.8e-06), (-2, -2.0, -1, -1, -0.0010602), (-2, -2.0, -1, -1, 0.0019906), (61, 0.5, 6, 7, 0.0056696), (-2, -2.0, -1, -1, 0.0039403), (-2, -2.0, -1, -1, 0.0279067), (61, 0.5, 9, 12, -0.0040703), (3, -0.62, 10, 11, -0.0055836), (-2, -2.0, -1, -1, -0.0211036), (-2, -2.0, -1, -1, -0.0041279), (6, 1.5, 13, 14, 0.004469), (-2, -2.0, -1, -1, -0.0021629), (-2, -2.0, -1, -1, 0.0112994)], [(35, 0.5, 1, 8, 0.0), (67, 0.5, 2, 5, 0.0001491), (68, 0.5, 3, 4, 0.0005973), (-2, -2.0, -1, -1, 0.0002884), (-2, -2.0, -1, -1, 0.008765), (96, 0.5, 6, 7, -0.0032076), (-2, -2.0, -1, -1, -0.0040581), (-2, -2.0, -1, -1, 0.0173968), (7, 0.5, 9, 12, -0.0096868), (6, 0.5, 10, 11, -0.005216), (-2, -2.0, -1, -1, -0.0018595), (-2, -2.0, -1, -1, -0.008019), (0, 5.5, 13, 14, -0.0149509), (-2, -2.0, -1, -1, -0.0089552), (-2, -2.0, -1, -1, -0.0203518)], [(48, 0.5, 1, 8, 0.0), (0, 6.5, 2, 5, 0.0001588), (37, 0.5, 3, 4, 0.0014043), (-2, -2.0, -1, -1, 0.0015599), (-2, -2.0, -1, -1, -0.0161621), (79, 0.5, 6, 7, -0.0010737), (-2, -2.0, -1, -1, -0.0002783), (-2, -2.0, -1, -1, -0.0066593), (1, 20.5, 9, 12, -0.0089389), (56, 0.5, 10, 11, -0.0073611), (-2, -2.0, -1, -1, -0.0088666), (-2, -2.0, -1, -1, -0.0027886), (-2, -2.0, -1, -1, -0.0143196)], [(104, 0.5, 1, 8, -0.0), (102, 0.5, 2, 5, -0.0004286), (23, 0.5, 3, 4, -0.0007124), (-2, -2.0, -1, -1, -0.0004838), (-2, -2.0, -1, -1, -0.0096187), (79, 0.5, 6, 7, 0.0068402), (-2, -2.0, -1, -1, 0.0139767), (-2, -2.0, -1, -1, -0.0083784), (112, 0.5, 9, 12, 0.0032414), (3, 0.05, 10, 11, 0.0019102), (-2, -2.0, -1, -1, 0.0003215), (-2, -2.0, -1, -1, 0.0126693), (1, 22.0, 13, 14, 0.019229), (-2, -2.0, -1, -1, 0.0080378), (-2, -2.0, -1, -1, 0.0279827)], [(75, 1.5, 1, 8, 0.0), (97, 0.5, 2, 5, -0.0001584), (0, 10.5, 3, 4, -0.0005359), (-2, -2.0, -1, -1, 7.83e-05), (-2, -2.0, -1, -1, -0.0041734), (84, 0.5, 6, 7, 0.0041039), (-2, -2.0, -1, -1, 0.0028553), (-2, -2.0, -1, -1, 0.0190175), (7, 0.5, 9, 12, 0.008674), (1, 28.5, 10, 11, 0.002803), (-2, -2.0, -1, -1, 0.0070901), (-2, -2.0, -1, -1, -0.0089634), (-2, -2.0, -1, -1, 0.0207621)], [(33, 0.5, 1, 8, 0.0), (1, 6.5, 2, 5, 7.39e-05), (3, 0.39, 3, 4, -0.0034893), (-2, -2.0, -1, -1, -0.0028132), (-2, -2.0, -1, -1, -0.014352), (61, 0.5, 6, 7, 0.0004644), (-2, -2.0, -1, -1, 7.11e-05), (-2, -2.0, -1, -1, 0.005596), (-2, -2.0, -1, -1, -0.0185147)], [(82, 0.5, 1, 8, 0.0), (67, 0.5, 2, 5, 0.0001727), (68, 0.5, 3, 4, 0.0006051), (-2, -2.0, -1, -1, 0.0003028), (-2, -2.0, -1, -1, 0.0087031), (96, 0.5, 6, 7, -0.0031455), (-2, -2.0, -1, -1, -0.0039844), (-2, -2.0, -1, -1, 0.0165926), (5, 1.5, 9, 12, -0.0078427), (0, 7.5, 10, 11, -0.0090031), (-2, -2.0, -1, -1, -0.007502), (-2, -2.0, -1, -1, -0.016508), (-2, -2.0, -1, -1, -0.0016965)]]


class Policy(Policy):
    """A one-settlement hand cannot cross 1.1 billion. Release its restriction once it nears the ceiling."""
    def choose(self,s,legal):
        phase=s.get("phase");stage=(s.get("act",1)-1)*3+s.get("blind",0)+1
        rack=s.get("rack") or []
        if phase=="shop" and stage>=30 and any(name(i)=="OnePunch" for i in rack) and self.recent_board:
            z=estimate(self.recent_board)
            if z and z["chips"]*z["mult"]>2.2e8:
                sell={a[1]:a for a in legal if a[0]=="sell_joker"}
                one=next((i for i in rack if name(i)=="OnePunch" and identity(i) in sell),None)
                if one:
                    self.multi_required=True
                    return sell[identity(one)]
        if getattr(self,"multi_required",False) and phase in ("pack","shop"):
            view=dict(s)
            for key,field in (("shop","offers"),("pack","candidates")):
                area=s.get(key)
                if isinstance(area,dict) and field in area:
                    view[key]=dict(area,**{field:[i for i in area[field] if name(i)!="OnePunch"]})
            s=view
        if phase=="play" and stage>=32:
            b=s.get("board") or {};left=b.get("PlaysLeft",1);have=b.get("CurrentBlindScore",0)
            settle=next((a for a in legal if a[0]=="settle"),None)
            if settle and left>=2 and have<1.1e9:
                z=estimate(b)
                if z:
                    score=z["score"];need=1_100_000_000-have
                    if 1.2e8<score<1.03e9 and score>=min(8.8e8,max(3.4e8,need/left*1.06)):
                        self.stage=stage;self.recent_board=b;self.recent_stage=stage;self.max_round=score;self.stage_score=have+score
                        if not hasattr(self,"record") or self.record[0]!=stage:self.record=(stage,[])
                        self.record[1].append(b)
                        return settle
        return super().choose(s,legal)

