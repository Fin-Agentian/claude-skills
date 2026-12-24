"""trial-ledger: log every backtest, then judge the chosen one against the real number of attempts."""
from .ledger import Ledger, LedgerError, verify
from .study import HoldoutError, Study, StudyError

__version__ = "0.1.0"
__all__ = ["HoldoutError", "Ledger", "LedgerError", "Study", "StudyError", "verify"]
