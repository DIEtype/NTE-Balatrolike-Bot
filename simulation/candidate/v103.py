"""Black Feather N10. Compare visible replacement prefixes before discarding."""
from known_draw_exchange import KnownDrawExchange
from v102 import Policy as Prior, TRAINER_PROFILE


class Policy(KnownDrawExchange, Prior):
    decisive_only = True
    protect_duplicates = False

