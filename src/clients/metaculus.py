import time

import requests

from src.models import Market


class MetaculusClient:
    def __init__(self, api_token: str = "",
                 base_url: str = "https://www.metaculus.com/api2",
                 rate_limit: int = 20):
        self.base_url = base_url
        self.api_token = api_token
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
        headers = {}
        if self.api_token:
            headers["Authorization"] = f"Token {self.api_token}"
        for attempt in range(3):
            resp = requests.get(url, params=params, headers=headers, timeout=30)
            if resp.status_code == 429:
                time.sleep(2 ** (attempt + 1))
                continue
            if resp.status_code == 403:
                raise Exception("Metaculus API requires authentication. "
                                "Set METACULUS_API_TOKEN env var (get token at metaculus.com/aib)")
            resp.raise_for_status()
            return resp.json()
        raise Exception(f"Rate limited after 3 retries: {url}")

    def get_active_markets(self, limit: int = 200) -> list[Market]:
        """Fetch open binary questions from Metaculus."""
        if not self.api_token:
            return []  # Skip silently if no token configured

        params = {
            "status": "open",
            "forecast_type": "binary",
            "order_by": "-activity",
            "limit": min(limit, 100),
            "has_group": "false",
        }

        all_markets = []
        offset = 0

        while len(all_markets) < limit:
            params["offset"] = offset
            data = self._get("/questions/", params)
            results = data.get("results", [])
            if not results:
                break

            for q in results:
                # Extract community prediction
                pred = q.get("community_prediction", {})
                if not pred or not isinstance(pred, dict):
                    continue

                # Get median probability (q2 = 50th percentile)
                full = pred.get("full", {})
                if not full or not isinstance(full, dict):
                    continue
                prob = full.get("q2")
                if prob is None:
                    continue

                # Get forecaster count as a proxy for liquidity
                forecasters = q.get("number_of_forecasters", 0) or 0

                all_markets.append(Market(
                    id=str(q.get("id", "")),
                    platform="metaculus",
                    question=q.get("title", ""),
                    probability=float(prob),
                    volume=float(forecasters),  # Use forecaster count as volume proxy
                    liquidity=float(forecasters * 100),  # Scale for liquidity weighting
                    close_date=q.get("resolve_time") or q.get("close_time"),
                    slug=str(q.get("id", "")),
                    raw_json=q,
                ))

            offset += len(results)
            if not data.get("next"):
                break

        return all_markets[:limit]

    def get_market(self, question_id: str) -> Market | None:
        """Fetch a single question by ID."""
        if not self.api_token:
            return None

        try:
            q = self._get(f"/questions/{question_id}/")
        except Exception:
            return None

        if not q:
            return None

        pred = q.get("community_prediction", {})
        if isinstance(pred, dict):
            full = pred.get("full", {})
            prob = full.get("q2", 0.5) if isinstance(full, dict) else 0.5
        else:
            prob = 0.5

        forecasters = q.get("number_of_forecasters", 0) or 0

        return Market(
            id=str(q.get("id", question_id)),
            platform="metaculus",
            question=q.get("title", ""),
            probability=float(prob),
            volume=float(forecasters),
            liquidity=float(forecasters * 100),
            close_date=q.get("resolve_time") or q.get("close_time"),
            slug=str(q.get("id", question_id)),
            raw_json=q,
        )
