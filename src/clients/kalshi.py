import time

import requests

from src.models import Market


class KalshiClient:
    def __init__(self, base_url: str = "https://api.elections.kalshi.com/trade-api/v2",
                 rate_limit: int = 30):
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

    def get_market(self, ticker: str) -> Market | None:
        """Fetch a single market by ticker. Returns None if not found."""
        try:
            raw = self._get(f"/markets/{ticker}")
        except Exception:
            return None

        item = raw.get("market", raw) if isinstance(raw, dict) else None
        if not item:
            return None

        yes_bid = item.get("yes_bid_dollars") or item.get("yes_bid")
        yes_ask = item.get("yes_ask_dollars") or item.get("yes_ask")
        if yes_bid is not None and yes_ask is not None:
            prob = (float(yes_bid) + float(yes_ask)) / 2.0
        elif item.get("last_price_dollars") is not None:
            prob = float(item["last_price_dollars"])
        elif item.get("last_price") is not None:
            prob = float(item["last_price"])
        else:
            prob = 0.5

        if prob > 1:
            prob = prob / 100.0

        return Market(
            id=item.get("ticker", ticker),
            platform="kalshi",
            question=item.get("title", ""),
            probability=prob,
            volume=float(item.get("volume", 0)),
            liquidity=float(item.get("liquidity_dollars", 0) or item.get("open_interest", 0)),
            close_date=item.get("close_time") or item.get("expiration_time"),
            slug=item.get("ticker"),
            category=item.get("event_ticker"),
            raw_json=item,
        )

    def get_active_markets(self, limit: int = 200, cursor: str = None) -> list[Market]:
        all_markets = []
        page_size = min(limit, 200)
        current_cursor = cursor

        while len(all_markets) < limit:
            params = {"status": "open", "limit": page_size}
            if current_cursor:
                params["cursor"] = current_cursor
            raw = self._get("/markets", params)
            markets_data = raw.get("markets", [])
            if not markets_data:
                break
            all_markets.extend(self._parse_markets(markets_data))
            current_cursor = raw.get("cursor")
            if not current_cursor or len(markets_data) < page_size:
                break

        return all_markets[:limit]

    def _parse_markets(self, markets_data: list) -> list[Market]:
        markets = []
        for item in markets_data:
            # Kalshi uses yes_bid_dollars/yes_ask_dollars (0-1 range)
            yes_bid = item.get("yes_bid_dollars") or item.get("yes_bid")
            yes_ask = item.get("yes_ask_dollars") or item.get("yes_ask")
            if yes_bid is not None and yes_ask is not None:
                prob = (float(yes_bid) + float(yes_ask)) / 2.0
            elif item.get("last_price_dollars") is not None:
                prob = float(item["last_price_dollars"])
            elif item.get("last_price") is not None:
                prob = float(item["last_price"])
            else:
                continue

            # Convert cents to dollars if needed
            if prob > 1:
                prob = prob / 100.0

            markets.append(Market(
                id=item.get("ticker", ""),
                platform="kalshi",
                question=item.get("title", ""),
                probability=prob,
                volume=float(item.get("volume", 0)),
                liquidity=float(item.get("liquidity_dollars", 0) or item.get("open_interest", 0)),
                close_date=item.get("close_time") or item.get("expiration_time"),
                slug=item.get("ticker"),
                category=item.get("event_ticker"),
                raw_json=item,
            ))
        return markets
