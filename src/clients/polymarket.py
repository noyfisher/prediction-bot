import time

import requests

from src.models import Market


class PolymarketClient:
    def __init__(self, base_url: str = "https://gamma-api.polymarket.com",
                 rate_limit: int = 30):
        self.base_url = base_url
        self.min_interval = 60.0 / rate_limit
        self._last_request = 0.0

    def _throttle(self):
        elapsed = time.time() - self._last_request
        if elapsed < self.min_interval:
            time.sleep(self.min_interval - elapsed)
        self._last_request = time.time()

    def _get(self, path: str, params: dict = None) -> list | dict:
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

    def get_market(self, market_id: str) -> Market | None:
        """Fetch a single market by ID. Returns None if not found."""
        try:
            item = self._get(f"/markets/{market_id}")
        except Exception:
            return None

        if not item or not isinstance(item, dict):
            return None

        import json as _json
        prices = item.get("outcomePrices", "[]")
        if isinstance(prices, str):
            try:
                prices = _json.loads(prices)
            except (_json.JSONDecodeError, TypeError):
                prices = []

        yes_prob = float(prices[0]) if len(prices) >= 2 else 0.5

        return Market(
            id=item.get("id", item.get("condition_id", market_id)),
            platform="polymarket",
            question=item.get("question", ""),
            probability=yes_prob,
            volume=float(item.get("volume", 0)),
            liquidity=float(item.get("liquidity", 0)),
            close_date=item.get("end_date_iso") or item.get("endDate"),
            slug=item.get("slug"),
            raw_json=item,
        )

    def get_active_markets(self, limit: int = 200, offset: int = 0) -> list[Market]:
        all_markets = []
        page_size = min(limit, 100)
        current_offset = offset

        while len(all_markets) < limit:
            params = {"active": "true", "closed": "false", "limit": page_size, "offset": current_offset}
            raw = self._get("/markets", params)
            if not raw:
                break
            batch = self._parse_markets(raw)
            all_markets.extend(batch)
            current_offset += len(raw)
            if len(raw) < page_size:
                break

        return all_markets[:limit]

    def _parse_markets(self, raw: list) -> list[Market]:
        markets = []
        for item in raw:
            if not isinstance(item, dict):
                continue
            # Parse outcome prices - Polymarket returns prices as strings
            prices = item.get("outcomePrices", "[]")
            if isinstance(prices, str):
                import json
                try:
                    prices = json.loads(prices)
                except (json.JSONDecodeError, TypeError):
                    continue

            if len(prices) < 2:
                continue

            try:
                yes_prob = float(prices[0])
            except (ValueError, TypeError):
                continue

            markets.append(Market(
                id=item.get("id", item.get("condition_id", "")),
                platform="polymarket",
                question=item.get("question", ""),
                probability=yes_prob,
                volume=float(item.get("volume", 0)),
                liquidity=float(item.get("liquidity", 0)),
                close_date=item.get("end_date_iso") or item.get("endDate"),
                slug=item.get("slug"),
                raw_json=item,
            ))
        return markets
