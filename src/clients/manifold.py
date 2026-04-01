import time
from typing import Optional

import requests

from src.models import Market


class ManifoldClient:
    def __init__(self, api_key: str = "", base_url: str = "https://api.manifold.markets/v0",
                 rate_limit: int = 100):
        self.api_key = api_key
        self.base_url = base_url
        self.min_interval = 60.0 / rate_limit
        self._last_request = 0.0

    def _headers(self) -> dict:
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Key {self.api_key}"
        return headers

    def _throttle(self):
        elapsed = time.time() - self._last_request
        if elapsed < self.min_interval:
            time.sleep(self.min_interval - elapsed)
        self._last_request = time.time()

    def _get(self, path: str, params: dict = None) -> dict | list:
        self._throttle()
        url = f"{self.base_url}{path}"
        for attempt in range(3):
            resp = requests.get(url, headers=self._headers(), params=params, timeout=30)
            if resp.status_code == 429:
                wait = int(resp.headers.get("Retry-After", 2 ** (attempt + 1)))
                time.sleep(wait)
                continue
            resp.raise_for_status()
            return resp.json()
        raise Exception(f"Rate limited after 3 retries: {url}")

    def _post(self, path: str, data: dict) -> dict:
        self._throttle()
        url = f"{self.base_url}{path}"
        resp = requests.post(url, headers=self._headers(), json=data, timeout=30)
        resp.raise_for_status()
        return resp.json()

    def search_markets(self, term: str = "", sort: str = "liquidity",
                       limit: int = 100, filter_: str = "open") -> list[Market]:
        params = {"sort": sort, "limit": limit, "filter": filter_}
        if term:
            params["term"] = term
        raw = self._get("/search-markets", params)
        markets = []
        for item in raw:
            if item.get("outcomeType") != "BINARY":
                continue
            markets.append(Market(
                id=item["id"],
                platform="manifold",
                question=item.get("question", ""),
                probability=item.get("probability", 0),
                volume=item.get("volume", 0),
                liquidity=item.get("totalLiquidity", 0),
                close_date=item.get("closeTime"),
                slug=item.get("slug"),
                category=item.get("groupSlugs", [None])[0] if item.get("groupSlugs") else None,
                raw_json=item,
            ))
        return markets

    def get_market(self, market_id: str) -> Optional[Market]:
        try:
            item = self._get(f"/market/{market_id}")
        except requests.HTTPError:
            return None
        if item.get("outcomeType") != "BINARY":
            return None
        return Market(
            id=item["id"],
            platform="manifold",
            question=item.get("question", ""),
            probability=item.get("probability", 0),
            volume=item.get("volume", 0),
            liquidity=item.get("totalLiquidity", 0),
            close_date=item.get("closeTime"),
            slug=item.get("slug"),
            raw_json=item,
        )

    def get_balance(self) -> float:
        me = self._get("/me")
        return me.get("balance", 0)

    def place_bet(self, market_id: str, amount: float, outcome: str) -> dict:
        return self._post("/bet", {
            "contractId": market_id,
            "amount": int(amount),
            "outcome": outcome.upper(),
        })
