"""Multi-agent ensemble evaluator with geometric mean of odds aggregation."""

import math
from dataclasses import dataclass
from typing import Optional

import anthropic

from src.models import Market, Signal
from src.strategies.base import Strategy
from src.strategies.research import (
    build_system_prompt, parse_response, get_market_context,
    USER_PROMPT_TEMPLATE,
)


@dataclass
class AgentResult:
    agent_name: str
    probability: float  # 0.0 to 1.0
    confidence: str
    reasoning: str
    model: str
    temperature: float


DEVILS_ADVOCATE_SYSTEM = """You are a devil's advocate analyst. Your ONLY job is to argue that the prediction market's current price is CORRECT and the primary analyst is WRONG.

Given a market question and its current probability, you must:
1. Give 2-3 strong reasons the market price is correct
2. Identify what the primary analyst is likely MISSING or OVERWEIGHTING
3. State your own independent probability estimate

Be contrarian. If the primary analyst thinks YES is underpriced, argue it is fairly priced or overpriced. Your job is to stress-test, not to agree.

Respond with EXACTLY this JSON:
{{
    "probability": <integer 1-99>,
    "market_defense": "<2-3 sentences: why the market is right>",
    "analyst_critique": "<2-3 sentences: what the primary analyst likely got wrong>"
}}"""

DEVILS_ADVOCATE_USER = """Market question: {question}
Current market probability: {market_prob:.0%}
Primary analyst's estimate: {analyst_prob:.0%} (they think {direction})

Argue that the market is correct. What is the primary analyst missing?"""

BASE_RATE_SYSTEM = """You are a statistical analyst specializing in base rates and reference classes. You use ONLY historical frequencies and actuarial data to estimate probabilities. No narrative reasoning, no current events analysis, no vibes.

Your method:
1. Identify 1-3 reference classes this question belongs to (narrow to broad)
2. State the historical frequency for each reference class with a source or basis
3. Weight the reference classes by relevance and compute a blended base rate
4. Apply a simple inside-view adjustment only if there is a CLEAR, QUANTIFIABLE factor that distinguishes this case from the reference class

Do NOT consider: news articles, expert opinions, market sentiment, recent tweets, or any qualitative evidence. Only historical data and statistical patterns.

Respond with EXACTLY this JSON:
{{
    "probability": <integer 1-99>,
    "reference_classes": "<list the reference classes and their frequencies>",
    "blended_base_rate": <integer 1-99>,
    "adjustment": "<none OR brief description of the distinguishing factor>"
}}"""

BASE_RATE_USER = """Estimate the base rate probability for this prediction market question:

Question: {question}
Resolution date: {close_date}
Category: {category}

Use ONLY reference class data and historical frequencies. No narrative analysis."""


def geometric_mean_of_odds(probs: list[float]) -> float:
    """Aggregate probabilities via geometric mean of odds.

    Academically recommended for agents sharing the same knowledge base.
    Satisfies 'external Bayesianity' property.
    """
    # Clamp to [0.01, 0.99] to avoid log(0) / log(inf)
    clamped = [max(0.01, min(0.99, p)) for p in probs]
    log_odds = [math.log(p / (1 - p)) for p in clamped]
    mean_log_odds = sum(log_odds) / len(log_odds)
    return 1.0 / (1.0 + math.exp(-mean_log_odds))


class EnsembleEvaluator(Strategy):
    def __init__(self, api_key: str, config: dict, calibration_data: dict = None):
        self.client = anthropic.Anthropic(api_key=api_key, timeout=90.0)
        self.model = config.get("model", "claude-sonnet-4-20250514")
        self.min_edge = config.get("min_edge", 0.05)
        self.calibration_data = calibration_data

    def _call_agent(self, system: str, user: str, model: str,
                    temperature: float, agent_name: str) -> Optional[AgentResult]:
        """Run a single agent. Returns None on failure."""
        try:
            response = self.client.messages.create(
                model=model,
                max_tokens=1500,
                temperature=temperature,
                system=system,
                messages=[{"role": "user", "content": user}],
            )
            text = response.content[0].text
        except Exception as e:
            print(f"    [{agent_name}] API error: {e}")
            return None

        parsed = parse_response(text)
        if parsed is None:
            print(f"    [{agent_name}] Failed to parse response")
            return None

        raw_prob = parsed.get("probability", 50)
        raw_prob = max(1, min(99, int(raw_prob)))

        return AgentResult(
            agent_name=agent_name,
            probability=raw_prob / 100.0,
            confidence=parsed.get("confidence", "medium"),
            reasoning=(parsed.get("reasoning") or parsed.get("market_defense")
                        or parsed.get("reference_classes") or str(parsed)),
            model=model,
            temperature=temperature,
        )

    def evaluate(self, market: Market, **kwargs) -> Optional[Signal]:
        """Run 3-agent ensemble and return aggregated Signal."""
        results: list[AgentResult] = []

        # Agent 1: Superforecaster (primary, temperature 0.0)
        description = ""
        if market.raw_json:
            description = market.raw_json.get("textDescription", "")
            if not description:
                description = market.raw_json.get("description", "")
            if isinstance(description, str) and len(description) > 1000:
                description = description[:1000] + "..."

        system_prompt = build_system_prompt(self.calibration_data, market.probability,
                                           market_category=market.category)
        user_prompt = USER_PROMPT_TEMPLATE.format(
            question=market.question,
            description_section=f"Description: {description}" if description else "",
            market_prob=market.probability,
            volume=market.volume,
            context_section=get_market_context(market),
        )

        result = self._call_agent(system_prompt, user_prompt, self.model, 0.0,
                                  "superforecaster")
        if result:
            results.append(result)
            primary_prob = result.probability
        else:
            primary_prob = None

        # Agent 2: Devil's Advocate (temperature 0.3)
        if primary_prob is not None:
            direction = "YES is underpriced" if primary_prob > market.probability else "YES is overpriced"
            da_user = DEVILS_ADVOCATE_USER.format(
                question=market.question,
                market_prob=market.probability,
                analyst_prob=primary_prob,
                direction=direction,
            )
            result = self._call_agent(DEVILS_ADVOCATE_SYSTEM, da_user, self.model,
                                      0.3, "devils_advocate")
            if result:
                results.append(result)

        # Agent 3: Base Rate Analyst (temperature 0.0, does NOT see market price)
        category = market.category or "General"
        close_date = "Unknown"
        if market.close_date:
            from datetime import datetime as dt
            try:
                if isinstance(market.close_date, (int, float)):
                    close_date = dt.utcfromtimestamp(market.close_date / 1000).strftime("%b %d, %Y")
                else:
                    close_date = str(market.close_date)[:10]
            except (ValueError, TypeError):
                close_date = str(market.close_date)

        br_user = BASE_RATE_USER.format(
            question=market.question,
            close_date=close_date,
            category=category,
        )
        result = self._call_agent(BASE_RATE_SYSTEM, br_user, self.model, 0.0,
                                  "base_rate")
        if result:
            results.append(result)

        # Need at least 1 agent to proceed
        if not results:
            return None

        # Aggregate
        probs = [r.probability for r in results]
        if len(probs) == 1:
            estimated_prob = probs[0]
        else:
            estimated_prob = geometric_mean_of_odds(probs)

        edge = abs(estimated_prob - market.probability)
        if edge < self.min_edge:
            return None

        side = "YES" if estimated_prob > market.probability else "NO"

        # Build combined reasoning
        reasoning_parts = []
        for r in results:
            reasoning_parts.append(f"[{r.agent_name}] estimate={r.probability:.0%}: "
                                    f"{str(r.reasoning)[:300]}")
        spread = max(probs) - min(probs) if len(probs) > 1 else 0
        reasoning_parts.append(
            f"\n[ensemble] {len(results)} agents, "
            f"spread={spread:.0%}, "
            f"geometric mean of odds={estimated_prob:.0%}"
        )

        return Signal(
            strategy="ensemble",
            market=market,
            estimated_prob=estimated_prob,
            edge=edge,
            recommended_side=side,
            recommended_amount=0,
            confidence=self._ensemble_confidence(results, spread),
            reasoning="\n\n".join(reasoning_parts),
        )

    def _ensemble_confidence(self, results: list[AgentResult], spread: float) -> str:
        """Determine confidence based on agent agreement."""
        if spread < 0.10:
            return "high"
        elif spread < 0.20:
            return "medium"
        else:
            return "low"
