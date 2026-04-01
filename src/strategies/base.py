from abc import ABC, abstractmethod

from src.models import Market, Signal


class Strategy(ABC):
    @abstractmethod
    def evaluate(self, market: Market, **kwargs) -> Signal | None:
        """Evaluate a market and return a Signal if there's an opportunity, else None."""
        ...
