"""Black Feather N10. Frozen shop and nature rules selected on training seeds."""
from observed_nature import NatureMarket
from opening_reserve import OpeningReserve
from v101 import Policy as Prior, TRAINER_PROFILE


class Policy(NatureMarket, OpeningReserve, Prior):
    pass
