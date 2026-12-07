"""Discount temporary chips and mult in the long-term part of a shop comparison."""
from math import log

from v90 import TRAINER_PROFILE, ai_rack, identity, name
from v91 import estimate_payment
from v100 import Policy as PreviousPolicy


class Policy(PreviousPolicy):
    def market(self,state,groups,phase):
        self.expiry_cache={}
        return super().market(state,groups,phase)

    def budget_value(self,items,cash,state):
        value,margin=super().budget_value(items,cash,state)
        board=getattr(self,"recent_board",None)
        if not board or not any(name(c) in ("IceCream","PopUpCraze") for c in items):
            return value,margin
        key=(tuple(identity(c) for c in items),cash)
        if key not in self.expiry_cache:
            rack=[ai_rack(c,i) for i,c in enumerate(self.ordered(items,state))]
            future=[dict(c) for c in rack]
            # Five clears consume Pop-Up Craze. Use the observed normal hand
            # count for Ice Cream, with One Punch enforcing its one-hand limit.
            hands=1 if any(name(c)=="OnePunch" for c in items) else self.natural_hands
            for c in future:
                if name(c)=="PopUpCraze":
                    c["PermanentMultBonus"]=(c.get("PermanentMultBonus") or 0)-2.5
                elif name(c)=="IceCream":
                    c["PermanentChipsBonus"]=(c.get("PermanentChipsBonus") or 0)-50*hands
            test=dict(board,Money=cash,CurrentBlindScore=0,settlements=0,PlaysLeft=hands)
            before,after=[estimate_payment(test,order)[0] for order in (rack,future)]
            power=lambda r:max(1,r["chips"]*r["mult"])
            self.expiry_cache[key]=.57*log(min(1,power(after)/power(before)))
        return value+self.expiry_cache[key],margin
