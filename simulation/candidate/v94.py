"""Black Feather N10. Price the next visible draw and reclaim spare discards at clear."""
from copy import copy

from campaign import RULES
from card_campaign import CardCampaign
from card_model import abilities, cfg, kind
from v90 import BRANCH, TRAINER_PROFILE, ai_rack, effects, identity, name, sim_place
from v91 import active_building, affordable_discards, estimate_payment
from v93 import Policy as PreviousPolicy

GOAL = 1_100_000_000


def hand_capacity(state):
    rack = state["board"]["rack"] if state.get("board") else [
        ai_rack(c, slot) for slot, c in enumerate(state["rack"])
    ]
    return max(1, 5 + (state.get("hand_bonus") or 0)
               + sum(RULES["coupons"][c]["ExtraHandSize"] for c in state.get("coupons") or [])
               + sum(cfg(source)["ExtraHandSize"] for _, source in abilities(rack)))


def known_pile(board):
    """Only annotate a declared draw by matching its public permanent instance."""
    refs = board.get("draw_sequence")
    if refs is None:
        return None
    deck = {identity(c): c for c in board["permanent"]}
    pile = []
    for ref in refs:
        c = deck.get(identity(ref))
        if c is None or name(c).casefold() != name(ref).casefold():
            return None
        pile.append(c)
    return pile


def trial_after(state, pile, action):
    board = dict(state["board"], draw=pile)
    env = CardCampaign(state=dict(state, board=board))
    # Forecast a representative public-rule branch. The actual run generator is inaccessible.
    env.rng = BRANCH
    env.step(action)
    return env


def points(board):
    return estimate_payment(board)[0]["score"]


def harvest(state, legal):
    b = state["board"]
    finish = ("finish",)
    if finish not in legal or b["CurrentBlindScore"] < b["BlindTargetScore"]:
        return None
    if ("settle",) in legal and b["CurrentBlindScore"] < GOAL:
        possible = b["CurrentBlindScore"] + b["PlaysLeft"] * points(b)
        if possible >= GOAL * .80:
            return None
    ids = {a[1] for a in legal if a[0] == "discard"}
    if not ids or not affordable_discards(b):
        return None
    hand = b["hand"]
    count = sum(name(c) == "StreetShop" and active_building(c) for c in b["buildings"])
    # If the pile is empty each swap consumes its fuel. A second shop can also
    # cost two coins at clear if it has debt, so price its marginal payout.
    pile_size = len(b.get("draw_sequence") or [])
    swaps = min(b["DiscardsLeft"], len(ids) + pile_size)
    hand_shops = {identity(c): c for c in hand if name(c) == "StreetShop"}
    placements = [a for a in legal if a[0] == "place" and a[1] in hand_shops]
    best_gain, best_action = 0, None
    for a in placements:
        shop = hand_shops[a[1]]
        fuel = len(ids) - (a[1] in ids)
        after = min(b["DiscardsLeft"], fuel + pile_size) if fuel else 0
        gain = (count + 1) * after - count * swaps - 2 * (19 in effects(shop))
        if gain > best_gain:
            best_gain, best_action = gain, a
    if best_action:
        return best_action
    if not count:
        return None

    fuel = sorted((c for c in hand if identity(c) in ids), key=lambda c: (
        7 in effects(c), kind(c) == "Building" and bool(effects(c)), name(c) == "StreetShop"
    ))
    first = fuel[0]
    first_swap = not b.get("DiscardActions")
    # First single-building discard can replace its permanent attachment.
    # Two at once preserves the steel edition when enough cards remain for later swaps.
    if first_swap and 7 in effects(first) and len(fuel) >= 2 and len(fuel) + pile_size > swaps:
        return ("discard", identity(first), identity(fuel[1]))
    if first_swap and 7 in effects(first):
        if len(fuel) >= 2 and count * min(swaps, len(fuel) - 1 + pile_size) > 0:
            return ("discard", identity(first), identity(fuel[1]))
        return finish
    return ("discard", identity(first))


def flow_exchange(state, legal, flow, pile):
    b = state["board"]
    swap = ("discard", flow[1])
    if swap not in legal or not pile or 7 not in effects(pile[0]) or b.get("boss") == "DisposalFee":
        return None
    if len(b["hand"]) > hand_capacity(state) and b.get("boss") != "FixedSupply":
        return None
    used = trial_after(state, pile, flow).s["board"]
    exchanged = trial_after(state, pile, swap).s["board"]
    if not any(identity(c) == identity(pile[0]) for c in exchanged["hand"]):
        return None
    old, new = points(used), points(exchanged)
    # Account for the score price of spending a discard and variation in previews.
    threshold = 1.18 if not affordable_discards(b) else 1.06
    return swap if new > old * threshold and new > 0 else None


def unclog(state, legal, pile):
    b = state["board"]
    if (not pile or b["PlaysLeft"] < 2 or len(b["hand"]) < hand_capacity(state)
            or not all(7 in effects(c) and kind(c) == "Building" for c in b["hand"])):
        return None
    need = b["BlindTargetScore"] - b["CurrentBlindScore"]
    if need <= 0 or points(b) >= need:
        return None
    hand = {identity(c): c for c in b["hand"]}
    options = [a for a in legal if a[0] == "place"]
    if not options:
        return None

    def two_hands(action=None):
        board = dict(b, draw=pile)
        env = CardCampaign(state=dict(state, board=board))
        env.rng = BRANCH
        if action:
            env.step(action)
        start = env.s["board"]["CurrentBlindScore"]
        env.step(("settle",))
        after = env.s["board"]
        booked = after["CurrentBlindScore"] - start
        second = points(after)
        for move in env.play_actions():
            if move[0] == "place" and move[1] not in hand:
                c = next(c for c in after["hand"] if identity(c) == move[1])
                second = max(second, points(sim_place(after, move, c)))
        return booked + second

    # Compare one location per card, then resolve the next refill before pricing
    # its second scoring hand. Keeping the full steel hand is the reference path.
    per_card = {}
    for a in options:
        score = points(sim_place(b, a, hand[a[1]]))
        if a[1] not in per_card or score > per_card[a[1]][0]:
            per_card[a[1]] = (score, a)
    best, chosen = two_hands() * 1.06, None
    for _, a in per_card.values():
        value = two_hands(a)
        if value > best:
            best, chosen = value, a
    return chosen


class Policy(PreviousPolicy):
    def market(self, state, groups, phase):
        section, key, op = ("pack", "candidates", "pack_take") if phase == "pack" else ("shop", "offers", "buy_card")
        cards = (state.get(section) or {}).get(key) or []
        by_id = {a[1]: a for a in groups[op] if len(a) == 2}
        for c in cards:
            if name(c) in ("Brainstorm", "Blueprint") and 10 in effects(c) and identity(c) in by_id:
                return by_id[identity(c)]
        deck = state.get("deck") or []
        steel = sum(7 in effects(c) and c.get("kind") == "Building" for c in deck)
        if steel and steel >= hand_capacity(state) - 1:
            excess = {identity(c) for c in cards if c.get("kind") == "Building" and 7 in effects(c)
                      and any(name(d) == name(c) and 7 in effects(d) for d in deck)}
            if excess:
                groups = groups.copy()
                groups[op] = [a for a in groups[op] if a[1] not in excess]
        return super().market(state, groups, phase)

    def choose(self, state, legal):
        if state.get("phase") != "play" or not legal:
            return super().choose(state, legal)
        economic = harvest(state, legal)
        if economic is not None:
            return economic
        stage = (state["act"] - 1) * 3 + state["blind"] + 1
        if stage < 24:
            return super().choose(state, legal)
        probe = copy(self)
        if getattr(self, "record", None):
            probe.record = self.record[0], list(self.record[1])
        proposed = super(Policy, probe).choose(state, legal)
        if proposed[0] in ("flow", "settle") and state["board"]["CurrentBlindScore"] < state["board"]["BlindTargetScore"]:
            pile = known_pile(state["board"])
            if proposed[0] == "flow":
                swap = flow_exchange(state, legal, proposed, pile)
                if swap:
                    return swap
            elif pile:
                placement = unclog(state, legal, pile)
                if placement:
                    return placement
        self.__dict__.update(probe.__dict__)
        return proposed

