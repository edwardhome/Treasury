"""Registry is the only integration point for a new institution; no core changes."""
from .taishin import Taishin
from .fubon import TaipeiFubon
from .esun import ESUN
from .sinopac import SinoPac
from .hsbc import HSBC
from .dbs import DBS
from .linebank import LINEBank
from .reserved import CTBC,Post,Rakuten
PLUGINS=[Taishin(),TaipeiFubon(),ESUN(),SinoPac(),HSBC(),DBS(),LINEBank(),CTBC(),Post(),Rakuten()]
def detect(m):
    matches=[p for p in PLUGINS if p.detect(m)]
    return matches[0] if len(matches)==1 else None
