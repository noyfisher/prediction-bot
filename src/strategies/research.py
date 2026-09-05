import json
import re
from datetime import datetime
from typing import Optional

import anthropic

from src.models import Market, Signal
from src.strategies.base import Strategy

SYSTEM_PROMPT_BASE = """You are a superforecaster competing in a prediction market. You will be scored on calibration: your probability estimates must match real-world frequencies. A 30% prediction should come true ~30% of the time.

Analyze this market using the following 5-step framework. Be specific and quantitative at every step.

STEP 1 — REFERENCE CLASS & BASE RATE
What category does this question belong to? What is the historical base rate for similar events? Name the reference class explicitly (e.g., "US presidential impeachments: 0/46", "AI capability milestones predicted 3+ years out: ~40% hit rate"). If you cannot find a precise base rate, state your best estimate and flag it as uncertain.

STEP 2 — EVIDENCE FOR (YES)
List the 2-4 strongest pieces of evidence that this event WILL happen. Be concrete: cite specific facts, trends, statements, or precedents. Do not use vague language like "it's possible" — quantify where you can.

STEP 3 — EVIDENCE AGAINST (NO)
List the 2-4 strongest pieces of evidence that this event will NOT happen. Apply the same standard of specificity. Actively seek disconfirming evidence — do not just list weak objections.

STEP 4 — BAYESIAN UPDATE
Start from your base rate in Step 1. For each piece of evidence in Steps 2 and 3, state the direction and rough magnitude of the update. Arrive at a final probability. Show your work: "Base rate 15% -> +10% for X -> -3% for Y -> final 22%."

STEP 5 — BIAS CHECK
Answer these three questions honestly:
(a) Is my estimate between 35-65%? If yes, do I have a genuine reason, or am I hedging? LLMs systematically cluster near 50%. Push toward the tails if the evidence warrants it.
(b) Am I anchoring to the market price of {{market_prob}}? My estimate should reflect MY analysis. Disagreeing with the market is fine — that is how we find edge.
(c) Would I bet real money at this probability? If not, adjust.
{calibration_feedback}
The current market probability is {{market_prob}}. You should be AWARE of it but not anchored to it. If your analysis agrees with the market, that is fine. If it disagrees, have the courage to diverge.

Respond with EXACTLY this JSON and nothing else:
{{{{
    "probability": <integer 1-99>,
    "confidence": "<low|medium|high>",
    "reasoning": "<your 5-step analysis, 3-5 paragraphs>"
}}}}"""

USER_PROMPT_TEMPLATE = """Estimate the probability that this prediction market question resolves YES.

Question: {question}
{description_section}
Current market probability: {market_prob:.1%}
Market volume: {volume:,.0f}
{context_section}

Remember: Form your OWN probability estimate independently. Respond with the JSON format specified."""


def build_system_prompt(calibration_data: dict = None, market_prob: float = 0.5,
                        market_category: str = None) -> str:
    """Build the system prompt, injecting calibration feedback and market prob."""
    feedback = ""

    if calibration_data and calibration_data.get("total", 0) >= 5:
        cal = calibration_data
        feedback_lines = [
            "",
            "IMPORTANT — Your past forecasting performance:",
            f"- You have made {cal['total']} predictions so far.",
            f"- Your overall win rate is {cal['win_rate']:.0%} and Brier score is {cal['brier']:.4f}.",
        ]

        buckets = cal.get("buckets", {})
        miscalibrated = []
        for label, data in sorted(buckets.items()):
            if data["count"] >= 3:
                low = int(label.split("-")[0])
                expected = (low + 5) / 100.0
                actual = data["actual_rate"]
                diff = actual - expected
                if abs(diff) > 0.10:
                    direction = "overconfident" if diff < 0 else "underconfident"
                    miscalibrated.append(
                        f"  - When you predict {label}, the actual YES rate is "
                        f"{actual:.0%} — you are {direction} in this range."
                    )

        if miscalibrated:
            feedback_lines.append("- Calibration issues detected:")
            feedback_lines.extend(miscalibrated)
            feedback_lines.append("- Adjust your estimates to correct for these biases.")

        by_edge = cal.get("by_edge", {})
        for bucket, data in by_edge.items():
            if data["total"] >= 3 and data["win_rate"] < 0.45:
                labels = {"low": "small (<7%)", "medium": "medium (7-12%)", "high": "large (>12%)"}
                feedback_lines.append(
                    f"- Your {labels.get(bucket, bucket)} edge predictions have a "
                    f"{data['win_rate']:.0%} win rate. Be more conservative here."
                )

        # Domain-specific bias correction (Le 2026: explains 14.6% of calibration variance)
        if market_category:
            cat_data = calibration_data.get("by_category", {}).get(market_category)
            if cat_data and cat_data["total"] >= 5:
                bias = cat_data.get("mean_signed_error", 0)
                if abs(bias) > 0.05:
                    direction = "underconfident" if bias > 0 else "overconfident"
                    feedback_lines.append(
                        f"- DOMAIN-SPECIFIC: In '{market_category}' markets, you are "
                        f"{direction} by {abs(bias):.0%} on average "
                        f"(Brier {cat_data['avg_brier']:.3f}, n={cat_data['total']}). "
                        f"Adjust accordingly."
                    )

        feedback = "\n".join(feedback_lines) + "\n"

    market_prob_str = f"{market_prob:.1%}"
    return SYSTEM_PROMPT_BASE.format(calibration_feedback=feedback).replace(
        "{market_prob}", market_prob_str
    )


def parse_response(text: str) -> Optional[dict]:
    """Extract JSON from Claude's response. Module-level for reuse by ensemble."""
    # Try direct JSON parse
    try:
        data = json.loads(text)
        if "probability" in data:
            return data
    except json.JSONDecodeError:
        pass

    # Try to extract JSON from markdown code block
    json_match = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL)
    if json_match:
        try:
            return json.loads(json_match.group(1))
        except json.JSONDecodeError:
            pass

    # Try to find JSON object in text
    json_match = re.search(r"\{[^{}]*\"probability\"[^{}]*\}", text, re.DOTALL)
    if json_match:
        try:
            return json.loads(json_match.group(0))
        except json.JSONDecodeError:
            pass

    return None


def get_market_context(market: Market) -> str:
    """Build rich market context string from available data."""
    parts = []
    raw = market.raw_json or {}

    # Market age
    created_time = raw.get("createdTime")
    if created_time:
        try:
            if isinstance(created_time, (int, float)):
                created_dt = datetime.utcfromtimestamp(created_time / 1000)
            else:
                created_dt = datetime.fromisoformat(str(created_time).replace("Z", "+00:00"))
            age_days = (datetime.utcnow() - created_dt).days
            parts.append(f"Market age: {age_days} days")
        except (ValueError, TypeError):
            pass

    # Trader count
    trader_count = raw.get("uniqueBettorCount") or raw.get("uniqueBettors")
    if trader_count:
        parts.append(f"Unique traders: {trader_count}")

    # Close date in human terms
    close_date = market.close_date
    if close_date:
        try:
            if isinstance(close_date, (int, float)):
                close_dt = datetime.utcfromtimestamp(close_date / 1000)
            else:
                close_dt = datetime.fromisoformat(str(close_date).replace("Z", "+00:00"))
            days_left = (close_dt - datetime.utcnow()).days
            parts.append(f"Closes in {days_left} days ({close_dt.strftime('%b %d, %Y')})")
        except (ValueError, TypeError):
            parts.append(f"Closes: {close_date}")

    return "\n".join(parts) if parts else ""


class ResearchStrategy(Strategy):
    def __init__(self, api_key: str, model: str = "claude-sonnet-4-20250514",
                 min_edge: float = 0.05, temperature: float = 0.0,
                 calibration_data: dict = None,
                 num_calls: int = 1, trim_count: int = 0,
                 temperature_range: tuple = (0.0, 0.5)):
        self.client = anthropic.Anthropic(api_key=api_key, timeout=90.0)
        self.model = model
        self.min_edge = min_edge
        self.temperature = temperature
        self.calibration_data = calibration_data
        self.num_calls = num_calls
        self.trim_count = trim_count
        self.temperature_range = temperature_range

    def _build_prompt_and_system(self, market: Market) -> tuple[str, str]:
        """Build the user prompt and system prompt for a market."""
        description = ""
        if market.raw_json:
            description = market.raw_json.get("textDescription", "")
            if not description:
                description = market.raw_json.get("description", "")
            if isinstance(description, str) and len(description) > 1000:
                description = description[:1000] + "..."

        description_section = f"Description: {description}" if description else ""
        context_section = get_market_context(market)

        prompt = USER_PROMPT_TEMPLATE.format(
            question=market.question,
            description_section=description_section,
            market_prob=market.probability,
            volume=market.volume,
            context_section=context_section,
        )

        system_prompt = build_system_prompt(self.calibration_data, market.probability,
                                           market_category=market.category)
        return prompt, system_prompt

    def _single_call(self, system_prompt: str, prompt: str,
                     temperature: float) -> Optional[dict]:
        """Make a single LLM call and return parsed result."""
        try:
            response = self.client.messages.create(
                model=self.model,
                max_tokens=1500,
                temperature=temperature,
                system=system_prompt,
                messages=[{"role": "user", "content": prompt}],
            )
            text = response.content[0].text
        except Exception as e:
            return None

        parsed = parse_response(text)
        if parsed is None:
            return None

        raw_prob = max(1, min(99, int(parsed["probability"])))
        return {
            "probability": raw_prob / 100.0,
            "confidence": parsed.get("confidence", "medium"),
            "reasoning": parsed.get("reasoning", text),
            "temperature": temperature,
        }

    def evaluate(self, market: Market, **kwargs) -> Optional[Signal]:
        """Research a market using Claude and return a Signal if there's edge."""
        if self.num_calls > 1:
            return self._multi_call_evaluate(market)
        return self._single_call_evaluate(market)

    def _single_call_evaluate(self, market: Market) -> Optional[Signal]:
        """Original single-call evaluation path."""
        prompt, system_prompt = self._build_prompt_and_system(market)
        result = self._single_call(system_prompt, prompt, self.temperature)

        if result is None:
            print(f"  Failed to get response for '{market.question[:50]}'")
            return None

        estimated_prob = result["probability"]
        edge = abs(estimated_prob - market.probability)
        if edge < self.min_edge:
            return None

        side = "YES" if estimated_prob > market.probability else "NO"

        return Signal(
            strategy="research",
            market=market,
            estimated_prob=estimated_prob,
            edge=edge,
            recommended_side=side,
            recommended_amount=0,
            confidence=result["confidence"],
            reasoning=result["reasoning"],
        )

    def _multi_call_evaluate(self, market: Market) -> Optional[Signal]:
        """Make N calls with varied temperatures, apply trimmed mean.

        Inspired by Metaculus Q4 2024 winner: 8 calls, drop 2 extremes, average 6.
        """
        prompt, system_prompt = self._build_prompt_and_system(market)

        # Spread temperatures linearly across the range
        t_low, t_high = self.temperature_range
        if self.num_calls == 1:
            temperatures = [t_low]
        else:
            temperatures = [
                t_low + (t_high - t_low) * i / (self.num_calls - 1)
                for i in range(self.num_calls)
            ]

        results = []
        for temp in temperatures:
            result = self._single_call(system_prompt, prompt, temp)
            if result:
                results.append(result)

        if not results:
            print(f"  All {self.num_calls} calls failed for '{market.question[:50]}'")
            return None

        # Sort by probability and apply trimmed mean
        results.sort(key=lambda r: r["probability"])
        trim = min(self.trim_count, (len(results) - 1) // 2)  # don't trim everything
        trimmed = results[trim:len(results) - trim] if trim > 0 else results

        # Trimmed mean probability
        estimated_prob = sum(r["probability"] for r in trimmed) / len(trimmed)

        # Use reasoning from the call closest to the trimmed mean
        closest = min(trimmed, key=lambda r: abs(r["probability"] - estimated_prob))

        edge = abs(estimated_prob - market.probability)
        if edge < self.min_edge:
            return None

        side = "YES" if estimated_prob > market.probability else "NO"

        # Build multi-call summary
        all_probs = [r["probability"] for r in results]
        trimmed_probs = [r["probability"] for r in trimmed]
        spread = max(all_probs) - min(all_probs) if len(all_probs) > 1 else 0

        reasoning = (
            f"[multi-call] {len(results)}/{self.num_calls} successful calls, "
            f"trimmed {trim} from each tail. "
            f"Raw range: {min(all_probs):.0%}-{max(all_probs):.0%}, "
            f"spread={spread:.0%}. "
            f"Trimmed mean: {estimated_prob:.0%}\n\n"
            f"[closest reasoning] {closest['reasoning']}"
        )

        return Signal(
            strategy="research",
            market=market,
            estimated_prob=estimated_prob,
            edge=edge,
            recommended_side=side,
            recommended_amount=0,
            confidence=closest["confidence"],
            reasoning=reasoning,
            raw_estimated_prob=closest["probability"],
            aggregation_method="trimmed_mean",
            agent_count=len(results),
        )

