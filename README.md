# Ibrahim Crypto Intelligence
### Telegram crypto signal bot · Python · GitHub Actions

A **signal-only educational paper-trading project**. It never connects to your Binance account, requests trading permissions, or places orders. No VPS, local computer running overnight, paid TradingView subscription, or Python packages are required.

## Start here (Windows / mobile browser)

You need a Telegram account and a GitHub account. Do not give anyone your bot token, Binance password, API keys or seed phrase.

### Step 1 — Create a Telegram bot

1. Open the official [@BotFather](https://t.me/BotFather) inside Telegram. Send `/newbot`.
2. Name: `Ibrahim Crypto Intelligence`. Select a unique username ending in `bot`, e.g. `IbrahimCryptoIntelligenceBot` if available.
3. BotFather returns a token. Keep it private; save it in a password manager.
4. Open the new bot's chat and send `/start`.

### Step 2 — Find your Telegram chat ID

For a private chat, run this locally after installing [Python](https://www.python.org/downloads/). Open a terminal or Windows PowerShell in the extracted project directory:

    python get_chat_id.py

Enter your token at the hidden prompt. It displays numeric chat IDs of recent incoming messages and does not save the token. If no update appears, send your bot another message, then run it again. Do not use a third-party token lookup site. The token is needed only in the hidden prompt and GitHub Secrets. If the token was exposed, revoke/regenerate it with BotFather.

### Step 3 — Put the project on GitHub

1. Extract the ZIP. Open [GitHub](https://github.com/new).
2. Create a **public** repository named `ibrahim-crypto-intelligence`. Do not initialize with a README if using GitHub Desktop.
3. Upload the project files **including the hidden .github folder**. The repository root must contain `bot.py`, `config.json`, `tests/`, `README.md`, `.github/workflows/scan.yml` and `.github/workflows/backtest.yml`.
   - Recommended on Windows: [GitHub Desktop](https://desktop.github.com/). Clone your new repository, copy the extracted project contents into the cloned folder, commit, and push.
   - Browser alternative: manually use Add file → Upload files. If .github is missing, use Add file → Create new file; enter `.github/workflows/scan.yml` and paste the corresponding file contents. Repeat for backtest.yml. Ensure tests/test_bot.py is present too.
   - Git CLI alternative (replace USERNAME with your GitHub login, run inside extracted project):

         git init
         git add .
         git commit -m "Initial crypto signal bot"
         git branch -M main
         git remote add origin https://github.com/USERNAME/ibrahim-crypto-intelligence.git
         git push -u origin main

**Privacy:** Public repository files, logs, paper signals, pending notification text and backtest results are potentially visible to others. The bot token and chat ID must NEVER be committed. They belong only in Actions secrets. Your public repository does not expose your exchange account, since none is used. If a private repository is essential, GitHub's free-minute quota may be exhausted with this schedule; do not enable paid overages if zero cost is required.

### Step 4 — Enter secrets

In the repository, go to Settings → Secrets and variables → Actions → New repository secret.

| Name (exact spelling) | Value |
|---|---|
| TELEGRAM_BOT_TOKEN | token from BotFather |
| TELEGRAM_CHAT_ID | numeric chat ID from step 2 |

Under Settings → Actions → General, make sure Actions are enabled. The scanner uses the repository's built-in GITHUB_TOKEN with contents: write to commit its paper state. If organization/repository policy or branch protection forbids pushes, allow the workflow to write its state, or stop scheduled scans until this is addressed. Do not add a personal access token to bypass protections.

### Step 5 — Test and start

1. In Actions, select **Ibrahim Crypto Intelligence**. Enable the workflow if prompted.
2. Click Run workflow → choose **test-telegram** → Run workflow. A test message should arrive.
3. Run again with **scan**. Inspect the log for the universe size, completed scans and generated signals. The first completed scan also sends a daily paper report. No BUY/SELL signal is expected when conditions are weak.
4. The schedule attempts a scan every five minutes (at :02, :07, :12, etc., UTC). The monitor runs when GitHub schedules it; phone and computer can now be off.
5. Keep an eye on Actions failures. Disable the scan workflow under Actions when you want to stop. Re-enable it when ready.

## How it works

The universe refreshes each scan: up to 50 active Binance SPOT USDT pairs ranked by latest 24h USDT quote volume, minimum 10 million USDT. Known stablecoins and fiat-like bases are excluded via config (not exhaustive). This is NOT the top 50 by market capitalization. Up to 250 kline calls plus ranking/tracking calls per scan. Each eligible pair uses up to 220 closed candles on 5m, 15m, 1h, 4h and 1d. Incomplete or gapped indicator histories are rejected; active positions are tracked rather than issuing competing signals.

Mandatory EMA20/50 directional agreement on 5m, 15m, 1h plus 5m MACD(12,26,9) histogram, RSI(14) in directional ranges, and volume >=1.3x prior 20 bars. This establishes 65 points. 4h trend 10, 1d trend 10, strengthening MACD 5, volume >=2x 5, and 20-bar breakouts 5. Minimum 85/100 by default. ATR(14) filters extremely low/high relative volatility and creates a 1.5 ATR stop distance. A current ticker snapshot becomes the reference entry only if within 0.5 ATR of analyzed price.

BUY is a long idea; SELL is a bearish/short idea from spot prices (not a real spot short or a futures execution signal). A spot trader can interpret SELL as caution/exit watch. Signal score is a rule agreement score, not a predictive probability, and has not been optimized or validated for profitability. No signals are generated when mandatory filters fail.

Free **market/fundamental-context** data added to alerts: Alternative.me Fear & Greed index (Bitcoin sentiment), CoinGecko global market cap change and BTC dominance, optional Google News RSS headline. These are informational, not verified asset-level fundamentals; not scored, not automated news sentiment, and not audited project financials/tokenomics. Unavailable sources are marked unavailable rather than fabricated. No paid data. News may be wrong, stale or irrelevant. Headlines are contextual only. Binance and data providers can change their public interfaces.

## Paper tracking

Each alert has a reference entry, stop, 1R/2R/3R targets, and indicator reasons. 1R is initial distance between entry and stop. TP1/TP2 are milestones, not realized scale-outs; paper outcomes use entire position at TP3, stop, or 48-hour expiry. Tracker starts at the next full 5m candle after the ticker snapshot, so the partial entry candle is excluded; this can miss early touches. If stop and target both occur within a candle, stop takes priority. A gap beyond stop uses the opening price. Missing tracking bars are reported and not silently skipped. If a market delists, unresolved paper trades may require manual review.

State is stored in `state/paper.json` and committed after scans. It includes open/closed positions, recent signal IDs by symbol/direction, and a notification outbox. No credentials or account balances. One open signal per symbol, six-hour directional cooldown, max 5 new alerts per scan, 20 open paper signals. Daily cumulative report shows count, positive outcomes, gross total/average R. Reports and signals are hypothetical, not actual trading results; no commission, slippage (except stop gaps), spread, leverage, funding, position sizing, liquidation or exchange execution model. A failed Git push or crash after Telegram accepts an alert can lead to duplicates or lost state; GitHub serializes scans, but exactly-once delivery is not guaranteed. State is retained in public git history. Do not change code/branch while a run is committing; check failed pushes.

## Backtesting

Actions → **Historical paper backtest** → Run workflow → symbol BTCUSDT (or another active Binance USDT spot pair), days 1–90. After success, download the backtest-results artifact from the run page within 3 days. Local alternative:

    python bot.py backtest --symbol BTCUSDT --days 30

This downloads historical candles with warmup, aligns five timeframes by closed-bar time, and enters at the next 5m open. Same scoring and exit rules; long and short simulated. The live ticker drift filter, next-full-bar tracking, portfolio limits and live informational context are not modeled. Gross R excludes costs. One symbol per run; no historical top-50 selection or delisting/survivorship adjustments; no win-rate guarantee, no optimized settings, no out-of-sample validation. The final unclosed trade is identified and excluded from realized stats. Test several coins and disjoint periods before considering real trading. Use paper observation only at first.

## Configuration

Edit config.json (validated defaults included). `top_n` is universe cap; `min_quote_volume` USDT daily volume floor; `min_score` minimum agreement; `atr_stop_multiplier` adjusts stop distance; `max_alerts_per_scan` / `max_open_signals` limit alerts and paper exposure; `expiry_hours` sets lifetime; `workers` controls parallel API usage (5 default); `news_context` controls Google News headline. Changes affect future signals, not existing stored levels. Do not assume lowering the score improves returns.

## Free hosting and API limitations

- GitHub standard hosted runners are free for public repositories under current published terms; avoid larger runners and paid services. Private repositories have quotas. Storage/other services may have separate limits. Keep billing disabled/no paid overages, review current pricing. No guarantee any provider will remain free.
- Scheduled Actions minimum interval is five minutes, jobs can be late or dropped, and inactivity may disable schedules after 60 days. There is no websocket, realtime exchange monitoring, uptime SLA or execution guarantee. Every scan may take minutes and an older signal may arrive late.
- Binance uses public data-only endpoint `https://data-api.binance.vision`. Network/geographic restrictions may prevent GitHub runner access. HTTP 403/418/429/451 stops further requests in that run; no proxy/bypass or API key is configured. Respect exchange access policies. If it fails, check logs and available authorized data sources. The code does not guarantee Binance access from GitHub.
- API throttling, provider outages, insufficient history (new listings), public runner outages, or unavailable news can degrade results. Partial failures are reported in workflow logs. The bot checks freshness; data retrieval and delivery are best effort.
- Telegram is free for this low-volume usage, subject to API policies and rate limits. Do not publish tokens.
- First deployment requires user-owned accounts, credentials and a successful hosted run. Offline tests do not prove Telegram or Binance live connectivity.

Official references: [GitHub scheduled workflows](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#schedule), [GitHub Actions billing](https://docs.github.com/en/billing/concepts/product-billing/github-actions), [Binance spot API](https://developers.binance.com/docs/binance-spot-api-docs/rest-api/market-data-endpoints), [Telegram Bot API](https://core.telegram.org/bots/api), [Alternative.me](https://alternative.me/crypto/fear-and-greed-index/), [CoinGecko API](https://docs.coingecko.com/).

## Local commands (optional)

    python -m unittest discover -s tests -v
    python bot.py test-telegram --dry-run
    python bot.py scan --dry-run

Dry-run still fetches live public data, prints instead of sending, and does not mutate persisted state. Actual scan requires TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID environment variables; use GitHub Secrets for hosting. Files require Python 3.11+ and stdlib only.

**Risk:** Crypto prices are volatile and leveraged derivatives are especially risky. This project is educational and never places a real order. Do not rely on unverified alerts for financial decisions.
