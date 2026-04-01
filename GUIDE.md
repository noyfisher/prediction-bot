# What Is This Thing?

This is a bot that tries to predict the future -- and make play-money bets on those predictions.

## The Simple Version

Imagine a website where people bet on questions like:

- "Will it rain in New York tomorrow?" (currently 60% chance)
- "Will humans land on Mars before 2030?" (currently 12% chance)
- "Will the next iPhone have a foldable screen?" (currently 25% chance)

These are called **prediction markets**. The prices move based on what people think will happen -- kind of like a stock market, but for events instead of companies.

This bot reads those questions, thinks about them, and asks: **"Is the crowd wrong?"**

If the market says 60% but the bot thinks the real answer is 80%, that's a gap. The bot bets on that gap, hoping to profit when the event resolves and proves it right.

## How Does It Think?

The bot doesn't just guess. It uses a team of three AI analysts that debate each question:

**The Superforecaster** does a thorough analysis:
> "Okay, historically 91% of US presidents finish their terms. Trump is 78 and has faced impeachment twice. Adjusting the base rate down... I estimate 72%."

**The Devil's Advocate** pushes back:
> "Hold on -- the market says 78%. Removal from office has literally never happened through the 25th Amendment. You're overweighting the age risk. I say 80%."

**The Base Rate Analyst** ignores the drama and looks at raw statistics:
> "42 out of 46 presidents completed their terms. That's 91%. Adjusting for age: 85%."

The bot then combines all three estimates into one final number using a mathematical formula (geometric mean of odds), and compares it to the market price. If there's a big enough gap, it bets.

## How Does It Decide How Much to Bet?

The bot uses the **Kelly Criterion**, a formula invented in the 1950s by a Bell Labs scientist. It answers: "Given how confident I am and how much money I have, what's the optimal bet size?"

The bot uses a conservative version (quarter-Kelly) that bets 25% of the mathematically optimal amount. This sacrifices some potential profit for much less risk -- like driving 60 in a 65 zone.

It also has safety limits:
- No more than M100 on any single bet
- No more than M500 in total bets per day
- No more than 5 bets in the same topic (so it doesn't put everything on politics)
- At least 5% perceived edge before it will bet at all

## Does It Actually Work?

Honestly? We don't know yet. That's the point of this project -- to find out.

What we do know from research:
- AI models are getting close to matching human expert forecasters (but aren't quite there yet)
- Using multiple AI models together is significantly better than using just one
- The biggest advantage these bots have is that they can analyze hundreds of markets that humans would never have time to look at

The bot tracks its own accuracy over time. Every time a market resolves (the question gets answered), the bot records whether it was right or wrong. Over weeks and months, this builds a picture of how well it actually predicts.

The honest answer is that most prediction market bots lose money. The ones that make money tend to have three things: good calibration (knowing how confident to be), good data (seeing things others don't), and good risk management (not betting the farm). This bot is designed with all three in mind, but only time and data will tell.

## What's a Prediction Market?

A prediction market is like a betting exchange for real-world events. But instead of horse races, people bet on things like elections, technology milestones, and world events.

Here's how it works:

1. Someone creates a question: "Will SpaceX land on Mars before 2030?"
2. People buy "YES" or "NO" shares. Each share pays out $1 if correct, $0 if wrong.
3. If YES shares cost $0.20, that implies the crowd thinks there's a 20% chance.
4. If you think the real chance is 40%, you buy YES at $0.20 -- and if you're right, you make $0.80 profit per share.

The market price reflects the crowd's collective estimate. When the crowd is wrong, there's an opportunity.

## What's "Play Money"?

This bot trades on **Manifold Markets**, which uses play money called "mana" (M). You start with M1,000 for free. You can't cash it out. It's like poker chips that don't convert to real dollars.

This makes it a perfect sandbox for learning. You get to practice forecasting, test strategies, and see real results -- without risking a single cent.

## How Does It Learn?

The bot has a built-in feedback loop:

1. It makes predictions and bets
2. Eventually the questions get answered (markets "resolve")
3. The bot checks: was I right? Was I overconfident? Underconfident?
4. It feeds that accuracy data back into its own instructions

For example, if the bot discovers it's been overconfident when it predicts 70-80% (things it says are 75% likely only happen 55% of the time), it literally tells itself: "Hey, you're overconfident in this range. Adjust."

Over time, this makes the bot more accurate -- assuming the patterns hold.

## What Does the Dashboard Show?

Open **http://localhost:8050** in your browser to see:

- **Balance** -- How much play money you have
- **Total Signals** -- How many trading opportunities the bot has found
- **Paper Trades** -- Bets the bot has logged (but not executed with real mana)
- **Win Rate** -- What percentage of resolved bets were correct (appears after markets start resolving)
- **Brier Score** -- A measure of prediction accuracy (lower is better, 0.25 is random chance)
- **Pending Signals** -- Opportunities waiting for you to review

The dashboard auto-refreshes every 60 seconds.

## Glossary

| Term | Meaning |
|------|---------|
| **Signal** | A trading opportunity the bot has identified |
| **Edge** | The gap between what the bot thinks and what the market says (e.g., bot says 80%, market says 65% = 15% edge) |
| **Paper trade** | A simulated bet -- logged for tracking but no mana is actually spent |
| **Mana (M)** | Manifold Markets play money |
| **Ensemble** | Using multiple AI agents together to get a better answer than any one alone |
| **Kelly Criterion** | A formula for optimal bet sizing based on your edge and bankroll |
| **Brier Score** | A scoring system for predictions. 0 = perfect, 0.25 = coin flip, 1 = always wrong |
| **Calibration** | How well your confidence matches reality. If you say 70%, it should happen 70% of the time |
| **Resolution** | When a market question gets answered and bets are settled |
| **Base rate** | The historical frequency of similar events (e.g., "how often do presidents finish their terms?") |
| **Geometric mean of odds** | The math used to combine multiple probability estimates into one |
