# TradFi Portfolio Dashboard

**Is a defensive portfolio (⅓ cash, ⅓ gold, ⅓ stocks, rebalanced every 4 months) worth it for a Spanish investor, after tax, compared with simpler options?**

This dashboard answers that question with real market data. It's the tool I use for my own investments, published here with the same strategy and a fictitious €100,000, so nothing personal is shown.

**[Open the live dashboard](https://nassaux.github.io/tradfi-portfolio-dashboard/)** · or run it on your computer: download the repo and double-click `start_dashboard.bat` (Windows) or `start_dashboard.command` (Mac).

![Dashboard overview](assets/overview.png)

## What it answers (2 Jan 2020 → 11 Dec 2026)

| Question | Answer |
|---|---|
| **Does the defensive mix protect?** | Yes for drawdowns: its worst fall was **−16.1%** (March 2020), against −22.4% for a 60/40, −22.3% for euro government bonds and −33.6% for MSCI World. Only cash fell less. Not for day-to-day swings: volatility of **12.5%/yr** is above the 60/40's 10.2%, because gold and the yen move a lot. |
| **Is it worth it vs simpler options?** | **+78.1%** (8.7%/yr, 5.1%/yr after inflation): ahead of Browne's original permanent portfolio (+52.6%), a 60/40 (+62.2%), cash (+10.5%) and euro government bonds (−9.7%), but behind equities (+123% to +148%). That gap is the price of falling half as far. |
| **How often should it be rebalanced?** | The calendar barely matters. A **±5-point drift band** did best: +90.1% and **€171,523 after tax**, with only 9 rebalances. Rebalancing every month paid the most tax (€9,625). |
| **What does Spanish tax cost?** | €6,395 for the model through 2026, and €9,649 more if everything were sold today. Buy-and-hold pays almost everything at the end. |
| **Was switching from Chinese bonds to yen in April 2024 right?** | Not so far. Since the switch the bond fund gained 17.0% in euros while the yen lost 2.7%. Keeping the bonds would be **€8,399 higher after tax**. |

## Conclusions

The model follows Charles Gave's version of Harry Browne's permanent portfolio (see [the strategy](#the-strategy)). In a February 2024 article Gave says what that version should deliver, so the first test is whether it did.

![Conclusions](assets/conclusions.png)

| Gave's promise | Result | |
|---|---|---|
| Better than bonds | +78.1% vs −9.7% for euro government bonds | ✓ Kept |
| Better than cash | +78.1% vs +10.5% for a money-market fund | ✓ Kept |
| Worse than stocks | +78.1% vs +123.4% for world stocks | ✓ Kept |
| 4–5% a year after inflation | 5.1% a year | ✓ Kept |
| Better than gold | +78.1% vs +154.5%: gold had an exceptional run | ✗ Missed |
| Worst fall 10–12% | −16.1% in the March 2020 Covid crash; −10.4% at worst since | ✗ Missed |

| Against Browne's original | Model | Browne (25% each) |
|---|---|---|
| Total return | **+78.1%** | +52.6% |
| Per year after inflation | **+5.1%** | +2.8% |
| Volatility | 12.5% | **8.0%** |
| Worst fall | −16.1% | **−12.8%** |
| Sharpe | 0.58 | 0.60 |
| 2022 | **+10.8%** | −10.2% |
| After tax, sold today | **€162,019** | €141,870 |

What 6.9 years of daily data say:

1. **Dropping bonds saved 2022.** The model made +10.8% while Browne's original lost 10.2% through its long bonds and a 60/40 lost 13.4%. That year is Gave's improvement working.
2. **It lags in strong stock years.** In 2023 it was flat (−0.8%) while world stocks made +19.9%.
3. **More return than Browne for more risk.** +78.1% against +52.6%, €20k more after tax, but with about 55% more volatility. Per unit of risk the two are level (Sharpe 0.58 vs 0.60), as is a 60/40 (0.57); world stocks did better (0.66).
4. **Two holdings made 93% of the profit.** Gold and US energy contributed €72.8k. Chinese bonds added €6.8k, while China stocks (−€0.5k after dividends) and the yen (−€1.0k) lost a little.
5. **How often you rebalance is noise; the tax isn't.** All six rules end between +77% and +90%, with volatility within 0.4 points. Tax runs from €1.6k (never) to €9.6k (monthly), so fewer trades is the cheaper default.
6. **The switch to yen is behind so far:** €8.4k after tax compared with keeping the Chinese bonds. It pays off only if the yen recovers.

One 7-year path, no fees, and gold had an exceptional run: this describes what happened, not what will. Not investment advice.

## The strategy

Harry Browne's permanent portfolio (late 1960s) holds 25% each in stocks, long-term government bonds, cash and gold, and goes back to 25% every year. Charles Gave's improvement, set out in *Les cycles longs dans la gestion de portefeuille* (Institut des Libertés, 19 February 2024): in each of four economic scenarios one of those assets has no chance, so drop it and split the money equally across the other three. In the inflationary boom he saw from 2020, that meant no bonds and a third each in cash, gold and stocks, choosing the most undervalued of each (Chinese government bonds as cash, then yen; China and US energy as stocks).

The goal, as he puts it, is not to get rich but to stay rich.

## The portfolio

€100,000 invested on 2 January 2020 and rebalanced on the first trading day of January, May and September:

| Sleeve | Holding | Target | Role |
|---|---|---|---|
| Cash | **Jan 2020 – Apr 2024:** iShares China CNY Bond UCITS ETF (Chinese government bonds) <br> **from 29 Apr 2024:** Japanese yen (held as currency) | 33.3% | Defensive |
| Gold | Gold, priced from COMEX futures in EUR | 33.3% | Defensive |
| Stocks | FXI · iShares China Large-Cap ETF (USD, pays dividends) | 16.7% | Offensive |
| Stocks | QDVF · iShares S&P 500 Energy Sector UCITS ETF (EUR, accumulating) | 16.7% | Offensive |

The cash sleeve follows Charles Gave's IDL portfolio, which sold its Chinese government bonds for yen cash on 28 April 2024 ("Portefeuille IDL : premier changement en un peu plus de quatre ans", Institut des Libertés). The model does the same swap on the next trading day (29 April) and goes back to its usual calendar on 2 May. Up to the switch the bond fund returned +19.8% in euros, distributions included. Distributions (FXI dividends, the bond fund's income) are reinvested at the next rebalance. The order history is generated by [`scripts/generate_model_orders.py`](scripts/generate_model_orders.py) in the same ledger format as a real broker export, so the pipeline treats it exactly like my own data.

![Allocation and returns over time](assets/allocation_over_time.png)

## Strategy and risk comparison

Seven rebalancing rules and six benchmarks, each starting with the same €100,000 on the same day and measured daily on the same trading days. The benchmarks are accumulating UCITS funds a Spanish investor can buy: MSCI World (IWDA), S&P 500 (SXR8), euro government bonds (VGEA), cash in a money-market fund (XEON), a 60/40 mix, and Browne's permanent portfolio: 25% each in MSCI World, long euro government bonds (DBXF, 15–30 years), the money-market fund and gold, back to 25% every January and taxed on every rebalance like the model.

| | Return | Volatility | Max drawdown | Sharpe | After tax, sold today |
|---|---|---|---|---|---|
| **Model: every 4 months** | **+78.1%** | **12.5%** | **−16.1%** | **0.58** | **€162,019** |
| Every month | +80.4% | 12.6% | −17.8% | 0.59 | €164,134 |
| Every 6 months | +77.5% | 12.4% | −16.1% | 0.58 | €161,471 |
| Once a year | +84.1% | 12.5% | −16.1% | 0.62 | €166,593 |
| Drift band ±5 points | +90.1% | 12.7% | −16.1% | 0.65 | €171,523 |
| Never rebalanced | +80.5% | 12.8% | −16.1% | 0.58 | €163,471 |
| Kept Chinese bonds (no switch) | +89.0% | 12.7% | −16.1% | 0.64 | €170,418 |
| MSCI World | +123.4% | 16.5% | −33.6% | 0.66 | €196,109 |
| S&P 500 | +148.1% | 17.5% | −33.8% | 0.72 | €215,126 |
| Permanent portfolio (Browne) | +52.6% | 8.0% | −12.8% | 0.60 | €141,870 |
| 60/40 world stocks / bonds | +62.2% | 10.2% | −22.4% | 0.57 | €149,026 |
| Euro government bonds | −9.7% | 6.0% | −22.3% | −0.48 | €90,299 |
| Cash (money market) | +10.5% | 0.5% | −1.7% | 0.00 | €108,449 |

![Strategy comparison](assets/strategy_comparison.png)

## Spanish taxes

Every rebalance that sells something is a taxable event for a Spanish tax resident. ETFs can't use the tax-free fund switch (*traspaso*) that Spanish investment funds get, so [`scripts/spanish_tax.py`](scripts/spanish_tax.py) applies the IRPF rules year by year:

- **Capital gains and losses:** FIFO cost basis per holding in euros, with each trade converted at its own EUR/USD rate. Selling yen for euros is a currency gain or loss in its own right, and the April 2024 switch sells the whole bond position (a €2,568 gain).
- **Distributions:** FXI dividends and the bond fund's income. The US withholds 15% on FXI and Spain credits it, up to the Spanish tax on that income. The bond fund is Irish, and Ireland withholds nothing.
- **Savings rates of each year:** 19% up to €6,000, 21% to €50,000, 23% to €200,000, then 27% and 28–30% (30% above €300,000 from 2025).
- **Offsetting:** a net loss offsets up to 25% of that year's distributions, and the rest carries forward four years. The two-month rule on losses is checked, and it never applies because rebalances are four months apart.

Rebalancing pays tax early, in small yearly amounts taxed mostly at 19%. Buy-and-hold defers almost everything to one sale, which reaches the 21% and 23% bands.

![Taxes](assets/taxes.png)

*Assumes no other savings income and no fees. Not tax advice.*

## What the dashboard shows

| Section | What it answers |
|---|---|
| Conclusions | Six findings, return in each calendar year, and profit by holding |
| Allocation & returns over time | € value or ROI each month: defensive vs offensive, by asset type, by holding |
| Strategy & risk comparison | Rebalancing rules vs benchmarks on return, volatility, drawdown, Sharpe and tax |
| Profit evolution | Cumulative ROI, nominal or inflation-adjusted, by sector and holding, with every buy and sell marked |
| Monthly returns heatmap | Each month's return, for the whole portfolio or one sector |
| Rebalancing | Current weight vs target, and the trade that restores the target |
| Portfolio vs benchmarks | The same money on the same dates into each benchmark |
| Taxes (Spain) | Realized gains by holding, tax per year, after-tax comparison |
| Dividends, holdings, trades | Distributions, every position, every order |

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
python -m pytest -q                         # tests: rebalancing ledger, bonds → yen switch, tax rules
```

Optional: `python scripts/fetch_market_data.py` refreshes the market-data cache (needs internet), and `python scripts/export_static.py` rebuilds the static site in `docs/`.

## Project layout

```text
├── start_dashboard.bat / .command   # one-click launchers
├── scripts/
│   ├── settings.py                  # holdings, target schedule, benchmarks, start date
│   ├── fetch_market_data.py         # one-off download of prices, distributions, inflation
│   ├── generate_model_orders.py     # rebalancing simulation → order ledger
│   ├── strategy_comparison.py       # rebalancing rules vs benchmarks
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

Daily closes from Yahoo Finance: CNYB.AS, JPYEUR=X, GC=F, FXI, QDVF.DE and EURUSD=X for the portfolio; IWDA.AS, SXR8.DE, VGEA.DE, XEON.DE, EUNA.DE and DBXF.DE for the benchmarks. FXI and CNYB distributions are also from Yahoo Finance, and the Spain HICP inflation index is from Eurostat.
