# TradFi Portfolio Dashboard

**Does dropping bonds from Browne's permanent portfolio help a Spanish investor, after tax?**

The model holds a third each in gold, cash and world stocks, rebalanced every 4 months, and this dashboard tests it against simpler options with real market data and Spanish tax. It's the same tool I use for my own investments, run here on a simple rule-based portfolio and a fictitious €100,000, so nothing personal is shown.

**[Open the live dashboard](https://nassaux.github.io/tradfi-portfolio-dashboard/)** · or run it on your computer: download the repo and double-click `start_dashboard.bat` (Windows) or `start_dashboard.command` (Mac).

![Dashboard overview](assets/overview.png)

## What it answers (2 Jan 2020 → 11 Dec 2026)

| Question | Answer |
|---|---|
| **Does it protect?** | Yes. Its worst fall was **−14.2%** in the March 2020 Covid crash and −8.2% at worst since, against −22.4% for a 60/40, −22.3% for euro government bonds and −33.6% for MSCI World; only cash and Browne's original (−12.8%) fell less. Volatility of **8.9%/yr** is below the 60/40's 10.0%. |
| **Is it worth it vs simpler options?** | **+90.3%** (9.7%/yr, 6.1%/yr after inflation): ahead of Browne's original (+52.6%), a 60/40 (+62.2%), cash (+10.5%) and euro government bonds (−9.7%), behind equities (+123% to +148%). Its return per unit of risk (Sharpe **0.92**) is the best of every option tested. |
| **How often should it be rebalanced?** | The calendar barely matters: every rule ends between +90% and +96%. Never rebalancing ended highest because gold ran, but its risk drifted up (volatility 10.3%). Rebalancing every month paid the most tax (€7,674). |
| **What does Spanish tax cost?** | €3,761 on the model's rebalances through 2026, and €15,395 more if everything were sold today. Buy-and-hold pays everything at the end. |
| **Would picking assets have helped?** | Holding the cash in Swiss francs added a little (+94.2%), a currency bet that paid. Swapping world stocks for China and US energy did worse (+73.8%), even with hindsight. |

## Conclusions

![Conclusions](assets/conclusions.png)

Charles Gave argues that a permanent portfolio which drops the asset with no chance should beat gold, bonds and cash, trail stocks, fall at most 10–12% and earn 4–5% a year after inflation (*Les cycles longs dans la gestion de portefeuille*, Institut des Libertés, 19 February 2024). Checked against the model:

| Claim | Result | |
|---|---|---|
| Better than bonds | +90.3% vs −9.7% for euro government bonds | ✓ Kept |
| Better than cash | +90.3% vs +10.5% for the money-market fund alone | ✓ Kept |
| Worse than stocks | +90.3% vs +123.4% for world stocks | ✓ Kept |
| 4–5% a year after inflation | 6.1% a year, above the range | ✓ Kept |
| Better than gold | +90.3% vs +154.5%: gold had an exceptional run | ✗ Missed |
| Worst fall 10–12% | −14.2% in the March 2020 Covid crash; −8.2% at worst since | ✗ Missed |

| | Model | Browne | 60/40 | World stocks |
|---|---|---|---|---|
| Total return | **+90.3%** | +52.6% | +62.2% | +123.4% |
| Per year after inflation | **+6.1%** | +2.8% | +3.7% | +8.6% |
| Volatility | **8.9%** | 7.9% | 10.0% | 16.3% |
| Worst fall | **−14.2%** | −12.8% | −22.4% | −33.6% |
| Worst fall since 2021 | **−8.2%** | −11.5% | −14.3% | −21.6% |
| Sharpe | **0.92** | 0.61 | 0.58 | 0.67 |
| 2022 | **−2.5%** | −10.3% | −13.2% | −13.5% |
| After tax, sold today | **€171,099** | €141,839 | €149,049 | €196,109 |

What 6.9 years of daily data say:

1. **Dropping bonds protected 2022.** The model lost 2.5% while Browne's original lost 10.3% through its long bonds, a 60/40 13.2% and world stocks 13.5%.
2. **It lags in strong stock years.** In 2021 it made +11.8% while world stocks made +32.5%.
3. **Best return per unit of risk.** A Sharpe of 0.92, against 0.73 for the S&P 500, 0.67 for world stocks, 0.61 for Browne's original and 0.58 for a 60/40. Stocks alone still ended richer after tax.
4. **Gold made half the profit.** Of the €90k gain, gold made €45.5k, world stocks €39.7k and cash €5.1k. Gold's exceptional run is the main caveat on these results.
5. **How often you rebalance is noise; the tax isn't.** All six rules end between +90% and +96% with the same worst fall. Tax runs from €0 (never) to €7.7k (monthly) before the final sale.
6. **Picking assets didn't help.** Swiss-franc cash added 4 points because the franc rose 16.7% against the euro, a bet rather than a rule. China and US energy instead of world stocks, chosen knowing how they did, ended 16 points lower with more volatility.

One 7-year path, no fees, and gold had an exceptional run: this describes what happened, not what will. Not investment advice.

## The strategy

Harry Browne's permanent portfolio (late 1960s) holds 25% each in stocks, long-term government bonds, cash and gold, and goes back to 25% every year: whatever the economy does, one of the four should be doing well. The model drops the bonds, which lose in an inflationary period like the one from 2020, and splits the money equally across the other three. Each holding is the plain, cheap representative of its asset class, chosen before looking at any result.

## The portfolio

€100,000 invested on 2 January 2020 and rebalanced on the first trading day of January, May and September:

| Sleeve | Holding | Target | Role |
|---|---|---|---|
| Gold | Gold, priced from COMEX futures in EUR | 33.3% | Defensive |
| Cash | XEON · Xtrackers II EUR Overnight Rate Swap UCITS ETF (euro money market, accumulating) | 33.3% | Defensive |
| Stocks | IWDA · iShares Core MSCI World UCITS ETF (accumulating) | 33.3% | Offensive |

Both funds are accumulating, so the model receives no distributions. The order history is generated by [`scripts/generate_model_orders.py`](scripts/generate_model_orders.py) in the same ledger format as a real broker export, so the pipeline treats it exactly like my own data. Two variants swap one sleeve and run through the same engine ([`scripts/portfolios.py`](scripts/portfolios.py)): cash held as Swiss francs, and China large caps (FXI) plus US energy (QDVF) instead of world stocks.

![Allocation and returns over time](assets/allocation_over_time.png)

## Strategy and risk comparison

Six rebalancing rules, two variants and six benchmarks, each starting with the same €100,000 on the same day and measured daily on the same trading days. The benchmarks are accumulating UCITS funds a Spanish investor can buy: MSCI World (IWDA), S&P 500 (SXR8), euro government bonds (VGEA), cash in a money-market fund (XEON), a 60/40 mix, and Browne's permanent portfolio: 25% each in MSCI World, long euro government bonds (DBXF, 15–30 years), the money-market fund and gold, back to 25% every January and taxed on every rebalance like the model.

| | Return | Volatility | Max drawdown | Sharpe | After tax, sold today |
|---|---|---|---|---|---|
| **Model: every 4 months** | **+90.3%** | **8.9%** | **−14.2%** | **0.92** | **€171,099** |
| Every month | +90.7% | 8.9% | −14.5% | 0.93 | €171,846 |
| Every 6 months | +90.2% | 9.0% | −14.2% | 0.92 | €170,991 |
| Once a year | +91.8% | 9.1% | −14.2% | 0.92 | €172,142 |
| Drift band ±5 points | +94.2% | 9.1% | −14.2% | 0.95 | €174,062 |
| Never rebalanced | +96.1% | 10.3% | −14.2% | 0.85 | €175,140 |
| Cash in Swiss francs | +94.2% | 9.2% | −14.0% | 0.94 | €174,195 |
| China + US energy stocks (hindsight) | +73.8% | 11.1% | −15.8% | 0.62 | €158,448 |
| Permanent portfolio (Browne) | +52.6% | 7.9% | −12.8% | 0.61 | €141,839 |
| MSCI World | +123.4% | 16.3% | −33.6% | 0.67 | €196,109 |
| S&P 500 | +148.1% | 17.3% | −33.8% | 0.73 | €215,126 |
| 60/40 world stocks / bonds | +62.2% | 10.0% | −22.4% | 0.58 | €149,049 |
| Euro government bonds | −9.7% | 5.9% | −22.3% | −0.49 | €90,299 |
| Cash (money market) | +10.5% | 0.5% | −1.7% | 0.00 | €108,449 |

![Strategy comparison](assets/strategy_comparison.png)

## Spanish taxes

Every rebalance that sells something is a taxable event for a Spanish tax resident. ETFs can't use the tax-free fund switch (*traspaso*) that Spanish investment funds get, so [`scripts/spanish_tax.py`](scripts/spanish_tax.py) applies the IRPF rules year by year:

- **Capital gains and losses:** FIFO cost basis per holding in euros, with each trade converted at its own exchange rate. Selling Swiss francs for euros (in the variant) is a currency gain or loss in its own right.
- **Distributions:** none for the model, whose funds are accumulating. The China variant's FXI dividends are taxed as investment income; the US withholds 15% and Spain credits it, up to the Spanish tax on that income.
- **Savings rates of each year:** 19% up to €6,000, 21% to €50,000, 23% to €200,000, then 27% and 28–30% (30% above €300,000 from 2025).
- **Offsetting:** a net loss offsets up to 25% of that year's investment income, and the rest carries forward four years. The two-month rule on losses is checked, and it never applies because rebalances are four months apart.

Rebalancing pays tax early, in small yearly amounts taxed mostly at 19%. Buy-and-hold defers everything to one sale, which reaches the 21% and 23% bands.

![Taxes](assets/taxes.png)

*Assumes no other savings income and no fees. Not tax advice.*

## What the dashboard shows

| Section | What it answers |
|---|---|
| Conclusions | The claims for dropping bonds checked, the model against simpler options, six findings, calendar-year returns, profit by holding |
| Allocation & returns over time | € value or ROI each month: defensive vs offensive, by asset type, by holding |
| Strategy & risk comparison | Rebalancing rules vs benchmarks on return, volatility, drawdown, Sharpe and tax |
| Profit evolution | Cumulative ROI, nominal or inflation-adjusted, by sector and holding, with every buy and sell marked |
| Monthly returns heatmap | Each month's return, for the whole portfolio or one sector |
| Rebalancing | Current weight vs target, and the trade that restores the target |
| Portfolio vs benchmarks | The same money on the same dates into each benchmark |
| Taxes (Spain) | Realized gains by holding, tax per year, after-tax comparison |
| Holdings, trades | Every position and every order (a dividends section appears when holdings pay any) |

Run locally, it also has a price refresh button, PDF export, a "hide amounts" privacy mode and a form to add, edit or delete trades.

## How it works

```mermaid
flowchart LR
    A[Yahoo Finance<br/>Eurostat] -->|fetch_market_data.py| B[(data/raw<br/>price cache)]
    B --> C[generate_model_orders.py<br/>orders ledger]
    C --> D[run_portfolio_update.py]
    B --> D
    D --> E[prices in EUR/USD<br/>holdings evolution<br/>monthly margins]
    D --> F[spanish_tax.py<br/>IRPF by year]
    D --> K[strategy_comparison.py<br/>rules vs benchmarks]
    E --> H[dashboard/compute.py<br/>JSON payload]
    F --> H
    K --> H
    H --> I[server.py<br/>local dashboard]
    H --> J[export_static.py<br/>GitHub Pages]
    E --> G[build_visuals.py<br/>PNG reports]
```

- **Multi-currency:** every holding is valued in its own currency and converted to EUR daily.
- **Offline by default:** market data is cached in `data/raw/`, so the repo runs with no internet. `--live` re-downloads from Yahoo.
- **One source of truth:** the simulation, the tax engine and the dashboard share the same code, so every number matches across views.

## Run it

Double-click `start_dashboard.bat` (Windows) or `start_dashboard.command` (Mac / Linux). The first run installs the Python packages, then the dashboard opens in your browser. Python 3.10+ is required.

Or from a terminal:

```bash
pip install -r requirements.txt
python dashboard/server.py                  # open http://127.0.0.1:8765/

python scripts/generate_model_orders.py     # rebuild the portfolio's order ledger
python scripts/run_portfolio_update.py      # prices → holdings → taxes → comparison → PNG reports
python -m pytest -q                         # tests: rebalancing ledger, variants, Browne, tax rules
```

Optional: `python scripts/fetch_market_data.py` refreshes the market-data cache (needs internet), and `python scripts/export_static.py` rebuilds the static site in `docs/`.

## Project layout

```text
├── start_dashboard.bat / .command   # one-click launchers
├── scripts/
│   ├── settings.py                  # holdings, targets, variants, benchmarks, start date
│   ├── fetch_market_data.py         # one-off download of prices, distributions, inflation
│   ├── generate_model_orders.py     # rebalancing simulation → order ledger
│   ├── portfolios.py                # runs other holdings (variants, Browne) through the same engine
│   ├── strategy_comparison.py       # rebalancing rules, variants and benchmarks
│   ├── spanish_tax.py               # IRPF on sales and distributions
│   ├── run_portfolio_update.py      # runs the whole pipeline
│   ├── build_visuals.py             # matplotlib reports + shared calculations
│   └── export_static.py             # static copy for GitHub Pages
├── dashboard/                       # local web dashboard (stdlib HTTP server + Plotly)
├── data/raw/                        # cached market data
├── csv/                             # generated tables
├── output/                          # generated PNG reports
├── docs/                            # static dashboard (GitHub Pages)
└── tests/
```

## Data sources

Daily closes from Yahoo Finance: GC=F, XEON.DE, IWDA.AS and EURUSD=X for the portfolio; CHFEUR=X, FXI and QDVF.DE for the variants; SXR8.DE, VGEA.DE, EUNA.DE and DBXF.DE for the benchmarks. FXI dividends are also from Yahoo Finance, and the Spain HICP inflation index is from Eurostat.
