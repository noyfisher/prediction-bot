import time

import requests

from src.models import Market


class PredictItClient:
    def __init__(self, base_url: str = "https://www.predictit.org/api",
                 rate_limit: int = 10):
        self.base_url = base_url
        self.min_interval = 60.0 / rate_limit
        self._last_request = 0.0

    def _throttle(self):
        elapsed = time.time() - self._last_request
        if elapsed < self.min_interval:
            time.sleep(self.min_interval - elapsed)
        self._last_request = time.time()

    def _get(self, path: str, params: dict = None) -> dict:
        self._throttle()
        url = f"{self.base_url}{path}"
        for attempt in range(3):
            resp = requests.get(url, params=params, timeout=30)
            if resp.status_code == 429:
                time.sleep(2 ** (attempt + 1))
                continue
            resp.raise_for_status()
            return resp.json()
        raise Exception(f"Rate limited after 3 retries: {url}")

    def get_active_markets(self, limit: int = 300) -> list[Market]:
        """Fetch all PredictIt markets. Returns binary markets as individual
        Market objects and multi-contract markets as separate Market objects
        per contract (each contract is effectively a binary YES/NO question).
        """
        raw = self._get("/marketdata/all/")
        raw_markets = raw.get("markets", [])
        markets = []

        for item in raw_markets:
            status = item.get("status", "")
            if status != "Open":
                continue

            contracts = item.get("contracts", [])
            market_name = item.get("name", "")
            market_id = str(item.get("id", ""))

            if len(contracts) == 1:
                # Binary market — single YES/NO question
                c = contracts[0]
                prob = c.get("lastTradePrice") or c.get("lastClosePrice")
                if prob is None:
                    continue

                # Compute liquidity from bid-ask spread
                buy_yes = c.get("bestBuyYesCost") or prob
                buy_no = c.get("bestBuyNoCost") or (1 - prob)

                markets.append(Market(
                    id=f"pi-{market_id}",
                    platform="predictit",
                    question=market_name,
                    probability=float(prob),
                    volume=0,  # PredictIt doesn't expose volume
                    liquidity=10000,  # Default estimate for PredictIt markets
                    close_date=c.get("dateEnd") if c.get("dateEnd") != "NA" else None,
                    slug=market_id,
                    raw_json=item,
                ))
            else:
                # Multi-contract market — each contract becomes a separate market
                for c in contracts:
                    c_status = c.get("status", "")
                    if c_status != "Open":
                        continue

                    prob = c.get("lastTradePrice") or c.get("lastClosePrice")
                    if prob is None or prob == 0:
                        continue

                    contract_id = str(c.get("id", ""))
                    contract_name = c.get("name", c.get("shortName", ""))

                    # Construct a question from market name + contract
                    question = f"{market_name}: {contract_name}"

                    markets.append(Market(
                        id=f"pi-{market_id}-{contract_id}",
                        platform="predictit",
                        question=question,
                        probability=float(prob),
                        volume=0,
                        liquidity=10000,
                        close_date=c.get("dateEnd") if c.get("dateEnd") != "NA" else None,
                        slug=f"{market_id}/{contract_id}",
                        raw_json={**item, "_contract": c},
                    ))

            if len(markets) >= limit:
                break

        return markets

    def get_market(self, market_id: str) -> Market | None:
        """Fetch a single market by its PredictIt ID.

        market_id format: 'pi-{market_id}' or 'pi-{market_id}-{contract_id}'
        """
        # Strip 'pi-' prefix
        parts = market_id.replace("pi-", "").split("-", 1)
        pi_market_id = parts[0]
        contract_id = parts[1] if len(parts) > 1 else None

        try:
            raw = self._get(f"/marketdata/markets/{pi_market_id}")
        except Exception:
            return None

        if not raw:
            return None

        contracts = raw.get("contracts", [])
        market_name = raw.get("name", "")

        if contract_id:
            # Find specific contract
            for c in contracts:
                if str(c.get("id", "")) == contract_id:
                    prob = c.get("lastTradePrice") or c.get("lastClosePrice") or 0
                    return Market(
                        id=market_id,
                        platform="predictit",
                        question=f"{market_name}: {c.get('name', '')}",
                        probability=float(prob),
                        volume=0,
                        liquidity=10000,
                        close_date=c.get("dateEnd") if c.get("dateEnd") != "NA" else None,
                        slug=f"{pi_market_id}/{contract_id}",
                        raw_json={**raw, "_contract": c},
                    )
            return None
        elif len(contracts) == 1:
            c = contracts[0]
            prob = c.get("lastTradePrice") or c.get("lastClosePrice") or 0
            return Market(
                id=market_id,
                platform="predictit",
                question=market_name,
                probability=float(prob),
                volume=0,
                liquidity=10000,
                close_date=c.get("dateEnd") if c.get("dateEnd") != "NA" else None,
                slug=pi_market_id,
                raw_json=raw,
            )

        return None
