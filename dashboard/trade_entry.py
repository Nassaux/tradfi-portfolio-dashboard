#!/usr/bin/env python3
"""
Hand-entered trades & dividends for the TradFi dashboard's "My trades" sleeve.

The dashboard rebuilds every number (holdings, PnL, allocation, the Trades list)
from the orders ledger `csv/orders_clean_adjusted_with_div.csv`. So to make a new
trade show up EVERYWHERE, we append it to that ledger as proper double-entry rows
— exactly the shape the pipeline already uses:

    Buy    asset leg   TICKER B qty ccy px   order_cost = +cost   (cash out)
           cash  leg   <ccy>  S cost ccy 1.0 order_cost = -cost
    Sell   asset leg   TICKER S qty ccy px   order_cost = -proceeds (cash in)
           cash  leg   <ccy>  B proceeds ccy 1.0 order_cost = +proceeds
    Deposit             <ccy> DEP amount ccy 1.0 order_cost = -amount  (cat cash deposit)
    Dividend            <ccy> DIV amount ccy 1.0 order_cost = +amount  (cat cash movement, platform dividend)

"ccy" is the trade's SETTLEMENT currency (EUR or USD) — matching the ledger's
`currency` column (JPY/GOLD settle in EUR even though quoted otherwise; US
stocks settle in USD).

V1 scope (user: "start easy"): Buy / Sell / Dividend, single currency, no auto
FX conversion yet. Funding a buy "from the cash account" is BLOCKED if that
currency's cash balance is insufficient; "fresh deposit" writes a DEP row first
so there is always enough. Auto USD->EUR conversion + buy-gold-in-USD land in V2.

After writing the ledger we also PATCH the enriched snapshot the dashboard reads
(`current_positions_snapshot_enriched.csv`) so the trade is reflected instantly
WITHOUT a network price pull — the next full "Refresh prices" reconciles it via
the normal pipeline. This mirrors the manual snapshot patch the dividends work
already established.

Every write makes a timestamped backup of the two files it touches first.
"""
from __future__ import annotations

import csv
import shutil
import time
from datetime import datetime, timezone
from pathlib import Path

DASHBOARD_DIR = Path(__file__).parent
PROJECT_DIR = DASHBOARD_DIR.parent
CSV_DIR = PROJECT_DIR / "csv"
BACKUP_DIR = CSV_DIR / "_trade_entry_backups"

ORDERS_PATH = CSV_DIR / "orders_clean_adjusted_with_div.csv"
SNAPSHOT_PATH = CSV_DIR / "current_positions_snapshot_enriched.csv"
PRICES_PATH = CSV_DIR / "daily_prices_from_orders.csv"

# The pipeline's original 12 columns. Everything reads the ledger by header NAME
# (pandas), never positionally, so we can safely add a 13th column that only this
# tool uses: `entry_id` groups the double-entry rows of ONE hand-entered transaction
# so it can be edited/deleted as a unit. Historical rows keep it blank (== read-only,
# not editable/deletable through the UI, protecting the original hand-entries).
BASE_HEADER = [
    "category", "platform", "order_date", "country", "sector", "asset_type",
    "ticker", "action", "quantity", "currency", "share_price", "order_cost",
]
ENTRY_ID_COL = "entry_id"
ORDERS_HEADER = BASE_HEADER + [ENTRY_ID_COL]

# The AUTHORITATIVE per-stock dividend list the Dividends analysis reads (KPI,
# by-month, by-stock, yield-on-cost). The form dual-writes here too so an added
# dividend shows up in that section, not only in the orders ledger. Rows are tagged
# with the same entry_id so edit/delete stay in sync; build_visuals reads this file
# by column NAME, so the added entry_id column is invisible to it.
DIVIDENDS_PATH = CSV_DIR / "dividends_by_ticker.csv"
DIV_BASE_HEADER = ["date", "ticker", "amount", "currency"]
DIV_HEADER = DIV_BASE_HEADER + [ENTRY_ID_COL]

CASH_CATEGORY_MOVE = "cash movement"
CASH_CATEGORY_DEP = "cash deposit"
NON_POSITION_CATEGORIES = {"cash movement", "cash deposit"}
CASH_CCYS = ("EUR", "USD")


# --------------------------------------------------------------------------- #
# small helpers
# --------------------------------------------------------------------------- #
def _num(x) -> float | None:
    """Parse a possibly-messy cell to float, or None if it isn't numeric."""
    if x is None:
        return None
    s = str(x).strip().replace(",", "").replace("$", "").replace("€", "")
    if s == "" or s.lower() in ("nan", "none", "#ref!"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _fmt(x: float) -> str:
    """Trim a float to a compact string (no trailing zeros, no sci notation)."""
    return f"{x:.10g}"


def _today() -> str:
    return time.strftime("%Y-%m-%d", time.gmtime())


def _read_orders() -> list[dict]:
    with open(ORDERS_PATH, encoding="utf-8-sig", newline="") as f:
        return [dict(r) for r in csv.DictReader(f)]


def _orders_header() -> list[str]:
    """The ledger's actual header (may or may not yet have the entry_id column)."""
    with open(ORDERS_PATH, encoding="utf-8-sig", newline="") as f:
        return next(csv.reader(f))


def _has_entry_id() -> bool:
    return ENTRY_ID_COL in _orders_header()


def _ensure_entry_id_column() -> None:
    """One-time, idempotent migration: add the `entry_id` column to the ledger if
    it isn't there yet (blank for every existing row). Called before any write so
    appended rows line up. Pipeline reads the ledger by column name, so the added
    column is invisible to it. Backs up first (the caller also backs up, but this
    guards a standalone/first call)."""
    if _has_entry_id():
        return
    with open(ORDERS_PATH, encoding="utf-8-sig", newline="") as f:
        rows = list(csv.reader(f))
    if not rows:
        return
    _backup([ORDERS_PATH])
    rows[0] = rows[0] + [ENTRY_ID_COL]
    for i in range(1, len(rows)):
        rows[i] = rows[i] + [""]           # blank id => historical / read-only
    with open(ORDERS_PATH, "w", encoding="utf-8", newline="") as f:
        csv.writer(f, lineterminator="\r\n").writerows(rows)


def _new_entry_id() -> str:
    """A unique id shared by all rows of one hand-entered transaction."""
    return "te_" + datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S%f")


# ---- dividends_by_ticker.csv (the Dividends-analysis source) dual-write ------
def _read_divs() -> tuple[list[str], list[dict]]:
    """(header, rows) of dividends_by_ticker.csv, or (DIV_BASE_HEADER, []) if absent."""
    if not DIVIDENDS_PATH.exists():
        return DIV_BASE_HEADER, []
    with open(DIVIDENDS_PATH, encoding="utf-8-sig", newline="") as f:
        rd = csv.DictReader(f)
        return (rd.fieldnames or DIV_BASE_HEADER), [dict(r) for r in rd]


def _div_has_entry_id() -> bool:
    hdr, _ = _read_divs()
    return ENTRY_ID_COL in hdr


def _ensure_div_entry_id_column() -> None:
    """Add the entry_id column to dividends_by_ticker.csv if missing (blank for the
    ~31 pre-existing rows). Idempotent; run before dual-writing."""
    if _div_has_entry_id():
        return
    if not DIVIDENDS_PATH.exists():
        # create fresh with the full header
        with open(DIVIDENDS_PATH, "w", encoding="utf-8", newline="") as f:
            csv.DictWriter(f, fieldnames=DIV_HEADER).writeheader()
        return
    hdr, rows = _read_divs()
    _backup([DIVIDENDS_PATH])
    with open(DIVIDENDS_PATH, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=DIV_HEADER)
        w.writeheader()
        for r in rows:
            w.writerow({**{k: r.get(k, "") for k in DIV_BASE_HEADER},
                        ENTRY_ID_COL: (r.get(ENTRY_ID_COL) or "")})


def _append_div(date: str, ticker: str, amount: float, ccy: str, eid: str) -> None:
    """Append one dividend to dividends_by_ticker.csv (tagged with entry_id)."""
    _ensure_div_entry_id_column()
    with open(DIVIDENDS_PATH, "a", encoding="utf-8", newline="") as f:
        csv.DictWriter(f, fieldnames=DIV_HEADER).writerow({
            "date": date, "ticker": ticker, "amount": f"{amount:.2f}",
            "currency": ccy, ENTRY_ID_COL: eid,
        })


def _delete_div_by_entry(eid: str) -> None:
    """Remove any dividends_by_ticker.csv rows tagged with entry_id `eid`."""
    if not DIVIDENDS_PATH.exists() or not _div_has_entry_id():
        return
    _, rows = _read_divs()
    kept = [r for r in rows if (r.get(ENTRY_ID_COL) or "").strip() != eid]
    with open(DIVIDENDS_PATH, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=DIV_HEADER)
        w.writeheader()
        for r in kept:
            w.writerow({**{k: r.get(k, "") for k in DIV_BASE_HEADER},
                        ENTRY_ID_COL: (r.get(ENTRY_ID_COL) or "")})


def _known_ticker_meta() -> dict[str, dict]:
    """ticker -> {category,platform,country,sector,asset_type,currency} learned
    from the most-recent real (non-cash) Buy/Sell of that ticker in the ledger.
    Lets a buy/sell of an already-held asset inherit its classification."""
    meta: dict[str, dict] = {}
    for r in _read_orders():
        cat = (r.get("category") or "").strip().lower()
        act = (r.get("action") or "").strip().upper()
        tk = (r.get("ticker") or "").strip().upper()
        if cat in NON_POSITION_CATEGORIES or act not in ("B", "S") or not tk:
            continue
        meta[tk] = {
            "category": (r.get("category") or "Offensive").strip(),
            "platform": (r.get("platform") or "").strip(),
            "country": (r.get("country") or "").strip(),
            "sector": (r.get("sector") or "").strip(),
            "asset_type": (r.get("asset_type") or "Stock").strip(),
            "currency": (r.get("currency") or "EUR").strip().upper(),
        }
    return meta


def cash_balances() -> dict[str, float]:
    """Current EUR & USD cash balance implied by the whole ledger.

    cash in  = DEP amount, DIV amount, cash-movement B (sale proceeds)
    cash out = cash-movement S (money spent on a buy)
    (all in that ledger row's own currency; the amount is `quantity`)."""
    bal = {c: 0.0 for c in CASH_CCYS}
    for r in _read_orders():
        tk = (r.get("ticker") or "").strip().upper()
        if tk not in bal:
            continue
        act = (r.get("action") or "").strip().upper()
        q = _num(r.get("quantity")) or 0.0
        if act in ("DEP", "DIV", "B"):
            bal[tk] += q
        elif act == "S":
            bal[tk] -= q
    return bal


def held_qty(ticker: str) -> float:
    """Signed quantity currently held of `ticker` (sum of B minus S on the real
    asset legs). Used to block overselling."""
    tk = ticker.strip().upper()
    q = 0.0
    for r in _read_orders():
        cat = (r.get("category") or "").strip().lower()
        if cat in NON_POSITION_CATEGORIES:
            continue
        if (r.get("ticker") or "").strip().upper() != tk:
            continue
        act = (r.get("action") or "").strip().upper()
        n = _num(r.get("quantity")) or 0.0
        if act == "B":
            q += n
        elif act == "S":
            q -= n
    return q


# --------------------------------------------------------------------------- #
# validation
# --------------------------------------------------------------------------- #
def _valid_date(date) -> str:
    if not date:
        return _today()
    d = str(date).strip()
    try:
        time.strptime(d, "%Y-%m-%d")
    except ValueError:
        raise ValueError("Date must be YYYY-MM-DD.")
    return d


def _valid_ccy(ccy) -> str:
    c = (ccy or "").strip().upper()
    if c not in CASH_CCYS:
        raise ValueError("Currency must be EUR or USD.")
    return c


def _pos_num(x, label) -> float:
    v = _num(x)
    if v is None:
        raise ValueError(f"{label} must be a number.")
    if v <= 0:
        raise ValueError(f"{label} must be greater than zero.")
    return v


# --------------------------------------------------------------------------- #
# ledger rows
# --------------------------------------------------------------------------- #
def _row(category, platform, date, country, sector, asset_type, ticker, action,
         quantity, currency, share_price, order_cost) -> dict:
    return {
        "category": category, "platform": platform, "order_date": date,
        "country": country, "sector": sector, "asset_type": asset_type,
        "ticker": ticker, "action": action, "quantity": _fmt(quantity),
        "currency": currency, "share_price": _fmt(share_price),
        "order_cost": _fmt(order_cost),
    }


def _cash_move_row(date, ccy, action, amount) -> dict:
    """A cash-movement leg: <ccy> B/ S amount ccy 1.0  (+/- amount)."""
    signed = amount if action == "B" else -amount
    return _row(CASH_CATEGORY_MOVE, CASH_CATEGORY_MOVE, date, CASH_CATEGORY_MOVE,
                CASH_CATEGORY_MOVE, CASH_CATEGORY_MOVE, ccy, action, amount, ccy,
                1.0, signed)


def _deposit_row(date, ccy, amount) -> dict:
    """A fresh-money deposit: <ccy> DEP amount ccy 1.0 -amount (cash deposit)."""
    return _row(CASH_CATEGORY_DEP, CASH_CATEGORY_DEP, date, CASH_CATEGORY_DEP,
                CASH_CATEGORY_DEP, CASH_CATEGORY_DEP, ccy, "DEP", amount, ccy,
                1.0, -amount)


def _dividend_row(date, ccy, amount) -> dict:
    """A dividend: <ccy> DIV amount ccy 1.0 +amount (cash movement / dividend)."""
    return _row(CASH_CATEGORY_MOVE, "dividend", date, CASH_CATEGORY_MOVE,
                CASH_CATEGORY_MOVE, CASH_CATEGORY_MOVE, ccy, "DIV", amount, ccy,
                1.0, amount)


# --------------------------------------------------------------------------- #
# file I/O (backup + append + snapshot patch)
# --------------------------------------------------------------------------- #
def _backup(paths: list[Path]) -> None:
    BACKUP_DIR.mkdir(exist_ok=True)
    # microseconds so two writes in the same second each keep their own backup
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S_%f")
    for p in paths:
        if p.exists():
            shutil.copy2(p, BACKUP_DIR / f"{p.stem}.{stamp}{p.suffix}")


def _append_orders(rows: list[dict], eid: str = "") -> None:
    """Append rows to the ledger (stamped with entry_id `eid`), preserving CRLF.
    Ensures the entry_id column exists first so the appended rows line up."""
    _ensure_entry_id_column()
    with open(ORDERS_PATH, "a", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=ORDERS_HEADER, lineterminator="\r\n")
        for r in rows:
            w.writerow({**{k: r.get(k, "") for k in BASE_HEADER}, ENTRY_ID_COL: eid})


def _patch_snapshot(ticker, ccy, delta_qty, share_price, meta, cash_deltas):
    """Reflect a trade in the enriched snapshot the dashboard reads, offline.

    * ticker/ccy/delta_qty/share_price: the traded asset (delta_qty signed:
      +buy, -sell). None for a pure dividend/deposit (no asset leg).
    * meta: classification for a brand-new asset row.
    * cash_deltas: {ccy: signed_amount} to add to the EUR/USD cash rows
      (in native ccy). Positive = more cash.

    A full "Refresh prices" reruns the real pipeline and overwrites this; the
    patch just keeps the on-screen numbers honest until then."""
    with open(SNAPSHOT_PATH, encoding="utf-8-sig", newline="") as f:
        rows = list(csv.reader(f))
    header = rows[0]

    def ci(name):
        for i, h in enumerate(header):
            if h.strip().lower() == name.lower():
                return i
        raise ValueError(f"snapshot missing column '{name}'")

    (c_tk, c_ccy, c_qty, c_pdate, c_px, c_vloc, c_veur, c_cat, c_at, c_ctry,
     c_sec, c_wt) = (ci("ticker"), ci("order_currency"), ci("position_qty"),
                     ci("price_date_used"), ci("latest_price"),
                     ci("holding_value_order_ccy"), ci("holding_value_eur"),
                     ci("category"), ci("asset_type"), ci("country"),
                     ci("sector"), ci("weight_pct"))

    usd_in_eur = _snapshot_usd_in_eur(rows, c_tk, c_px)
    today = _today()

    def find(sym):
        s = sym.strip().upper()
        for i in range(1, len(rows)):
            if len(rows[i]) > c_tk and rows[i][c_tk].strip().upper() == s:
                return i
        return None

    def to_eur(v, cur):
        return v * (usd_in_eur if cur.upper() == "USD" else 1.0)

    # ---- the traded asset (skip for pure dividend/deposit) ----
    if ticker and delta_qty:
        tk = ticker.strip().upper()
        ai = find(tk)
        if ai is None:
            # brand-new row: use the latest market price if we have history for
            # this ticker (e.g. re-buying a closed position), else the trade price.
            mark = _market_price(tk) or share_price
            new = [""] * len(header)
            new[c_tk] = tk
            new[c_ccy] = meta.get("currency", ccy)
            new[c_qty] = _fmt(max(delta_qty, 0.0))
            new[c_pdate] = today
            new[c_px] = _fmt(mark)
            vloc = max(delta_qty, 0.0) * mark
            new[c_vloc] = _fmt(vloc)
            new[c_veur] = _fmt(to_eur(vloc, meta.get("currency", ccy)))
            new[c_cat] = (meta.get("category") or "Offensive").upper()
            new[c_at] = (meta.get("asset_type") or "Stock").upper()
            new[c_ctry] = (meta.get("country") or "").upper()
            new[c_sec] = (meta.get("sector") or "").upper()
            new[c_wt] = "0"
            rows.append(new)
        else:
            # Keep the row's MARKET mark (set by the last Refresh) and only change
            # the quantity. Re-marking the whole position at this trade's price was
            # wrong for back-dated entries: an old buy price would re-value the whole
            # position away from the market and show a phantom gain.
            cur = _num(rows[ai][c_qty]) or 0.0
            newq = max(cur + delta_qty, 0.0)
            rows[ai][c_qty] = _fmt(newq)
            mark = _num(rows[ai][c_px])
            if not mark:
                mark = _market_price(tk) or share_price
                rows[ai][c_px] = _fmt(mark)
                rows[ai][c_pdate] = today
            acur = (rows[ai][c_ccy] or ccy).upper()
            vloc = newq * mark
            rows[ai][c_vloc] = _fmt(vloc)
            rows[ai][c_veur] = _fmt(to_eur(vloc, acur))

    # ---- cash rows ----
    for cur, delta in cash_deltas.items():
        if not delta:
            continue
        idx = find(cur)
        if idx is None:  # no cash row yet for this ccy — create one
            new = [""] * len(header)
            new[c_tk] = cur
            new[c_ccy] = cur
            new[c_qty] = _fmt(max(delta, 0.0))
            new[c_pdate] = today
            new[c_px] = "1.0"
            new[c_vloc] = _fmt(max(delta, 0.0))
            new[c_veur] = _fmt(to_eur(max(delta, 0.0), cur))
            new[c_cat], new[c_at] = "DEFENSIVE", "CASH"
            new[c_ctry] = "EUROPE" if cur == "EUR" else "USA"
            new[c_sec], new[c_wt] = "CASH", "0"
            rows.append(new)
        else:
            bal = (_num(rows[idx][c_qty]) or 0.0) + delta
            rows[idx][c_qty] = _fmt(bal)
            rows[idx][c_pdate] = today
            rows[idx][c_vloc] = _fmt(bal)
            rows[idx][c_veur] = _fmt(to_eur(bal, cur))

    # ---- rewrite weights so allocation % stays sane ----
    total_eur = sum((_num(r[c_veur]) or 0.0) for r in rows[1:] if len(r) > c_veur)
    if total_eur > 0:
        for r in rows[1:]:
            if len(r) > c_wt:
                r[c_wt] = _fmt((_num(r[c_veur]) or 0.0) / total_eur * 100.0)

    with open(SNAPSHOT_PATH, "w", encoding="utf-8", newline="") as f:
        csv.writer(f, lineterminator="\r\n").writerows(rows)


def _market_price(ticker: str) -> float | None:
    """Latest market price (order currency) for `ticker` from the pipeline's
    daily price file, or None if the ticker has no price history."""
    tk = ticker.strip().upper()
    best_date, best_px = "", None
    try:
        with open(PRICES_PATH, encoding="utf-8-sig", newline="") as f:
            for r in csv.DictReader(f):
                if (r.get("ticker") or "").strip().upper() != tk:
                    continue
                px = _num(r.get("price_order_currency"))
                d = r.get("date") or ""
                if px and d >= best_date:
                    best_date, best_px = d, px
    except OSError:
        return None
    return best_px


def _snapshot_usd_in_eur(rows, c_tk, c_px) -> float:
    """USD->EUR from the snapshot's USD cash row's veur/vloc; fall back to 0.87."""
    # cheapest reliable source: the USD ledger row has value_eur/value_loc = rate
    for r in rows[1:]:
        if len(r) > c_tk and r[c_tk].strip().upper() == "USD":
            pass
    # simplest: recompute from any USD row's eur/loc ratio
    header = rows[0]
    try:
        i_ccy = next(i for i, h in enumerate(header) if h.strip().lower() == "order_currency")
        i_loc = next(i for i, h in enumerate(header) if h.strip().lower() == "holding_value_order_ccy")
        i_eur = next(i for i, h in enumerate(header) if h.strip().lower() == "holding_value_eur")
    except StopIteration:
        return 0.8674
    for r in rows[1:]:
        if len(r) > i_eur and (r[i_ccy] or "").strip().upper() == "USD":
            loc, eur = _num(r[i_loc]), _num(r[i_eur])
            if loc and eur and loc > 0:
                return eur / loc
    return 0.8674


# --------------------------------------------------------------------------- #
# public API — the one function server.py calls
# --------------------------------------------------------------------------- #
def add_entry(kind, **k) -> dict:
    """Append one hand-entered TRADE or DIVIDEND to the ledger + patch snapshot.

    kind == "trade":
        side      'buy' | 'sell'                       (required)
        ticker    asset symbol as you hold it          (required)
        qty       share/unit quantity (> 0)            (required)
        price     price per unit, in `currency`        (required)
        currency  'EUR' | 'USD' settlement ccy         (required)
        funding   'deposit' | 'cash'  (buys only; deposit adds fresh money first,
                  cash spends existing balance and BLOCKS if short)
        date      YYYY-MM-DD, default today
        (classification for a new ticker: category/country/sector/asset_type/platform)

    kind == "dividend":
        ticker    the stock that paid it (recorded for your note; the ledger
                  keeps dividends on the cash ledger, per the project convention)
        amount    dividend amount (> 0)                (required)
        currency  'EUR' | 'USD'                        (required)
        date      YYYY-MM-DD, default today

    kind == "convert":  (manual cash FX — move money between the EUR & USD ledgers)
        from_ccy   'EUR' | 'USD'  the currency you spend        (required)
        to_ccy     'EUR' | 'USD'  the currency you receive       (required, != from)
        from_amount amount spent in from_ccy (> 0)               (required)
        to_amount   amount received in to_ccy (> 0)              (required)
        date        YYYY-MM-DD, default today
        (over-converting more than you hold is WARNED, not blocked.)

    Returns a dict describing what was written (for a confirmation line).
    Raises ValueError with a user-facing message on any bad input / blocked buy.
    """
    kind = (kind or "").strip().lower()
    if kind == "dividend":
        return _add_dividend(**k)
    if kind == "trade":
        return _add_trade(**k)
    if kind == "convert":
        return _add_convert(**k)
    raise ValueError("Choose Trade, Dividend or Convert.")


def _add_dividend(ticker="", amount=None, currency=None, date=None, **_):
    ccy = _valid_ccy(currency)
    amt = _pos_num(amount, "Dividend amount")
    d = _valid_date(date)
    tk = (ticker or "").strip().upper()
    # a real paying stock is required so the Dividends analysis (by-stock,
    # yield-on-cost) can attribute it — EUR/USD are cash, not stocks.
    if not tk:
        raise ValueError("Which stock paid this dividend? Enter its ticker.")
    if tk in CASH_CCYS:
        raise ValueError("Enter the paying STOCK's ticker (e.g. FXI), not a currency.")

    eid = _new_entry_id()
    _backup([ORDERS_PATH, SNAPSHOT_PATH, DIVIDENDS_PATH])
    # 1) orders ledger (keeps dividends on the cash ledger, ticker=currency, per the
    #    project convention — this is what flows into total holdings / deposits-ROI)
    _append_orders([_dividend_row(d, ccy, amt)], eid)
    _patch_snapshot(None, ccy, 0.0, 0.0, {}, {ccy: amt})
    # 2) dividends_by_ticker.csv (the Dividends-analysis source) with the REAL stock
    _append_div(d, tk, amt, ccy, eid)
    return {
        "kind": "dividend", "date": d, "ticker": tk, "currency": ccy,
        "amount": round(amt, 2), "entry_id": eid,
        "message": f"Dividend +{amt:,.2f} {ccy} ({tk}) on {d} recorded.",
    }


def _add_convert(from_ccy=None, to_ccy=None, from_amount=None, to_amount=None,
                 date=None, **_):
    """Manual cash FX: move money between the EUR and USD ledgers. Written as a
    plain double-entry on the two cash tickers — spend `from`, receive `to` — so
    it needs no rate input beyond the two amounts you actually got:

        <from> S from_amount from 1.0 -from_amount   (cash out)
        <to>   B to_amount   to   1.0 +to_amount     (cash in)

    Over-converting more than you hold is WARNED (in the return dict) but allowed,
    per the user's choice — the balance simply goes negative until reconciled."""
    fc = _valid_ccy(from_ccy)
    tc = _valid_ccy(to_ccy)
    if fc == tc:
        raise ValueError("Convert between two different currencies (EUR ↔ USD).")
    fa = _pos_num(from_amount, "Amount to convert")
    ta = _pos_num(to_amount, "Amount received")
    d = _valid_date(date)

    bal = cash_balances().get(fc, 0.0)
    warning = None
    if fa > bal + 1e-9:
        warning = (f"You only hold {bal:,.2f} {fc} — this converts {fa:,.2f} {fc}, "
                   f"so {fc} cash will go to {bal - fa:,.2f}. Recorded anyway.")

    eid = _new_entry_id()
    _backup([ORDERS_PATH, SNAPSHOT_PATH])
    _append_orders([
        _cash_move_row(d, fc, "S", fa),   # spend the from-currency
        _cash_move_row(d, tc, "B", ta),   # receive the to-currency
    ], eid)
    _patch_snapshot(None, None, 0.0, 0.0, {}, {fc: -fa, tc: ta})

    rate = ta / fa if fa else 0.0
    return {
        "kind": "convert", "date": d, "from_ccy": fc, "to_ccy": tc,
        "from_amount": round(fa, 2), "to_amount": round(ta, 2),
        "rate": round(rate, 6), "warning": warning, "entry_id": eid,
        "message": f"Converted {fa:,.2f} {fc} → {ta:,.2f} {tc}  "
                   f"(1 {fc} = {rate:.4f} {tc}) on {d}."
                   + (f"  ⚠ {warning}" if warning else ""),
    }


def _add_trade(side=None, ticker="", qty=None, price=None, cost=None,
               currency=None, funding="cash", date=None, category="", country="",
               sector="", asset_type="", platform="", **_):
    s = (side or "").strip().lower()
    if s in ("buy", "b"):
        s = "buy"
    elif s in ("sell", "s"):
        s = "sell"
    else:
        raise ValueError("Side must be Buy or Sell.")

    tk = (ticker or "").strip().upper()
    if not tk:
        raise ValueError("Asset ticker is required.")
    if tk in CASH_CCYS:
        raise ValueError("EUR/USD are cash — use Deposit/Dividend, not a trade.")

    q = _pos_num(qty, "Quantity")
    ccy = _valid_ccy(currency)
    d = _valid_date(date)

    # Two ways to price a trade (the user picks one in the form):
    #  * Total cash  -> we DERIVE the unit price = cost / qty. Fold fees into the
    #    cash amount and they land in your cost basis automatically.
    #  * Price/unit  -> cost = qty * price (the original behaviour).
    cost_in = _num(cost)
    if cost_in is not None and cost_in > 0:
        cost = round(cost_in, 2)
        px = cost_in / q            # full precision for the stored share_price
    else:
        px = _pos_num(price, "Price or total cash")
        cost = round(q * px, 2)

    meta_all = _known_ticker_meta()
    meta = meta_all.get(tk, {})
    # let explicit form fields override / fill classification for a new ticker
    meta = {
        "category": (category or meta.get("category") or "Offensive").strip(),
        "platform": (platform or meta.get("platform") or "Broker").strip(),
        "country": (country or meta.get("country") or "").strip(),
        "sector": (sector or meta.get("sector") or "").strip(),
        "asset_type": (asset_type or meta.get("asset_type") or "Stock").strip(),
        "currency": ccy,
    }
    is_new = tk not in meta_all

    ledger_rows: list[dict] = []
    cash_deltas: dict[str, float] = {}
    deposited = 0.0

    if s == "buy":
        fund = (funding or "cash").strip().lower()
        if fund == "deposit":
            # fresh money: add a DEP row so the cash is always sufficient
            ledger_rows.append(_deposit_row(d, ccy, cost))
            deposited = cost
        else:
            # spend existing balance — BLOCK if short (per user's V1 choice)
            bal = cash_balances().get(ccy, 0.0)
            if cost > bal + 1e-9:
                raise ValueError(
                    f"This buy costs {cost:,.2f} {ccy} but your {ccy} cash is "
                    f"only {bal:,.2f} {ccy}. Choose 'fresh deposit' to fund it, "
                    f"or add a deposit first.")
        # asset leg (cash out) + cash-movement leg (money leaves)
        ledger_rows.append(_row(meta["category"], meta["platform"], d,
                                meta["country"], meta["sector"],
                                meta["asset_type"], tk, "B", q, ccy, px, cost))
        ledger_rows.append(_cash_move_row(d, ccy, "S", cost))
        cash_deltas[ccy] = deposited - cost   # net cash change on the ccy row
        delta_qty = q
    else:  # sell
        have = held_qty(tk)
        if q > have + 1e-9:
            raise ValueError(
                f"Selling {q:g} {tk} but you only hold {have:g}.")
        # asset leg (proceeds, order_cost negative) + cash-movement leg (money in)
        ledger_rows.append(_row(meta["category"], meta["platform"], d,
                                meta["country"], meta["sector"],
                                meta["asset_type"], tk, "S", q, ccy, px, -cost))
        ledger_rows.append(_cash_move_row(d, ccy, "B", cost))
        cash_deltas[ccy] = cost
        delta_qty = -q

    eid = _new_entry_id()
    _backup([ORDERS_PATH, SNAPSHOT_PATH])
    _append_orders(ledger_rows, eid)
    _patch_snapshot(tk, ccy, delta_qty, px, meta, cash_deltas)

    verb = "Bought" if s == "buy" else "Sold"
    note = ""
    if s == "buy" and deposited:
        note = f" (funded by a fresh {deposited:,.2f} {ccy} deposit)"
    if is_new:
        note += "  · new position added"
    return {
        "kind": "trade", "side": s, "date": d, "ticker": tk, "qty": q,
        "price": px, "currency": ccy, "cost": cost, "funding": funding,
        "deposited": deposited, "new_position": is_new, "entry_id": eid,
        "message": f"{verb} {q:g} {tk} @ {px:g} {ccy}  (={cost:,.2f} {ccy}){note}"
                   f" on {d}.",
    }


# --------------------------------------------------------------------------- #
# list / delete / edit hand-entered transactions (only rows this tool wrote,
# identified by a non-blank entry_id — historical rows stay read-only)
# --------------------------------------------------------------------------- #
def list_entries() -> list[dict]:
    """All tool-created transactions (grouped by entry_id), newest first, each with
    a friendly one-line summary + the raw legs — so the UI can offer edit/delete.
    Historical rows (blank entry_id) are excluded (never editable via the UI)."""
    if not _has_entry_id():
        return []
    groups: dict[str, list[dict]] = {}
    for i, r in enumerate(_read_orders()):
        eid = (r.get(ENTRY_ID_COL) or "").strip()
        if not eid:
            continue
        groups.setdefault(eid, []).append({**r, "_rownum": i})

    # map entry_id -> paying stock ticker from the dividends-analysis file, so a
    # dividend entry can display (and edit back) its real stock, not the cash ccy.
    div_tk: dict[str, str] = {}
    if _div_has_entry_id():
        for r in _read_divs()[1]:
            e = (r.get(ENTRY_ID_COL) or "").strip()
            if e:
                div_tk[e] = (r.get("ticker") or "").strip().upper()

    out = []
    for eid, legs in groups.items():
        out.append({"entry_id": eid, **_summarize_entry(legs, div_tk.get(eid, ""))})
    # newest first: entry_id embeds a UTC timestamp, so lexical desc == time desc
    out.sort(key=lambda e: e["entry_id"], reverse=True)
    return out


def _summarize_entry(legs: list[dict], div_ticker: str = "") -> dict:
    """Turn the raw legs of one entry into {kind, date, label, ...} for display.
    `div_ticker` (from dividends_by_ticker.csv) names the paying stock so a dividend
    entry shows/edits the real ticker rather than the cash-ledger currency."""
    date = ""
    for l in legs:
        date = (l.get("order_date") or date)
    cats = {(l.get("category") or "").strip().lower() for l in legs}
    actions = {(l.get("action") or "").strip().upper() for l in legs}

    # dividend: a single DIV leg
    div = [l for l in legs if (l.get("action") or "").upper() == "DIV"]
    if div and len(legs) == 1:
        l = div[0]
        amt = _num(l.get("quantity")) or 0.0
        ccy = (l.get("currency") or "").upper()
        tklbl = f" ({div_ticker})" if div_ticker else ""
        return {"kind": "dividend", "date": date, "ticker": div_ticker,
                "label": f"Dividend +{amt:,.2f} {ccy}{tklbl}", "currency": ccy,
                "amount": round(amt, 2)}

    # the real-asset leg (non-cash B/S) identifies a trade
    asset_legs = [l for l in legs
                  if (l.get("category") or "").strip().lower() not in NON_POSITION_CATEGORIES
                  and (l.get("action") or "").upper() in ("B", "S")]
    if asset_legs:
        a = asset_legs[0]
        side = "Buy" if (a.get("action") or "").upper() == "B" else "Sell"
        tk = (a.get("ticker") or "").upper()
        q = _num(a.get("quantity")) or 0.0
        px = _num(a.get("share_price")) or 0.0
        ccy = (a.get("currency") or "").upper()
        funded = any((l.get("action") or "").upper() == "DEP" for l in legs)
        return {"kind": "trade", "date": date, "side": side.lower(),
                "ticker": tk, "qty": q, "price": px, "currency": ccy,
                "funding": "deposit" if funded else "cash",
                "label": f"{side} {q:g} {tk} @ {px:g} {ccy}"
                         + ("  (fresh deposit)" if funded else "")}

    # otherwise it's a cash conversion: an S leg (spend) + a B leg (receive)
    s_leg = next((l for l in legs if (l.get("action") or "").upper() == "S"), None)
    b_leg = next((l for l in legs if (l.get("action") or "").upper() == "B"), None)
    if s_leg and b_leg:
        fa = _num(s_leg.get("quantity")) or 0.0
        ta = _num(b_leg.get("quantity")) or 0.0
        fc = (s_leg.get("currency") or "").upper()
        tc = (b_leg.get("currency") or "").upper()
        return {"kind": "convert", "date": date, "from_ccy": fc, "to_ccy": tc,
                "from_amount": round(fa, 2), "to_amount": round(ta, 2),
                "label": f"Convert {fa:,.2f} {fc} → {ta:,.2f} {tc}"}

    return {"kind": "other", "date": date, "label": "(entry)"}


def _entry_legs(eid: str) -> list[dict]:
    return [r for r in _read_orders() if (r.get(ENTRY_ID_COL) or "").strip() == eid]


def _reverse_entry_snapshot(legs: list[dict]) -> None:
    """Undo an entry's effect on the enriched snapshot (mirror of the write): put
    the traded asset qty back and reverse the cash-row deltas. Then a Refresh
    reconciles market values as usual."""
    cash_deltas: dict[str, float] = {}
    asset_ticker = asset_ccy = None
    asset_delta = 0.0
    asset_px = 0.0
    for l in legs:
        cat = (l.get("category") or "").strip().lower()
        act = (l.get("action") or "").upper()
        tk = (l.get("ticker") or "").upper()
        q = _num(l.get("quantity")) or 0.0
        ccy = (l.get("currency") or "").upper()
        px = _num(l.get("share_price")) or 0.0
        if cat in NON_POSITION_CATEGORIES:
            # cash leg — reverse its cash effect
            if act == "DEP":          # a deposit added cash -> remove it
                cash_deltas[ccy] = cash_deltas.get(ccy, 0.0) - q
            elif act == "DIV":        # dividend added cash -> remove it
                cash_deltas[ccy] = cash_deltas.get(ccy, 0.0) - q
            elif act == "B":          # received cash -> remove it
                cash_deltas[ccy] = cash_deltas.get(ccy, 0.0) - q
            elif act == "S":          # spent cash -> put it back
                cash_deltas[ccy] = cash_deltas.get(ccy, 0.0) + q
        else:
            # real asset leg — reverse the qty change (buy added, sell removed)
            asset_ticker, asset_ccy, asset_px = tk, ccy, px
            asset_delta += (-q if act == "B" else q)
    _patch_snapshot(asset_ticker, asset_ccy, asset_delta, asset_px,
                    {"currency": asset_ccy or "EUR"}, cash_deltas)


def delete_entry(entry_id: str) -> dict:
    """Delete a tool-created transaction by entry_id: reverse its snapshot effect,
    then drop all its ledger rows. Refuses unknown / historical ids."""
    eid = (entry_id or "").strip()
    if not eid:
        raise ValueError("No transaction selected.")
    legs = _entry_legs(eid)
    if not legs:
        raise ValueError("That transaction no longer exists (reload the list).")
    summary = _summarize_entry(legs)

    _backup([ORDERS_PATH, SNAPSHOT_PATH, DIVIDENDS_PATH])
    _reverse_entry_snapshot(legs)
    # rewrite the ledger without this entry's rows
    all_rows = _read_orders()
    kept = [r for r in all_rows if (r.get(ENTRY_ID_COL) or "").strip() != eid]
    with open(ORDERS_PATH, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=ORDERS_HEADER, lineterminator="\r\n")
        w.writeheader()
        for r in kept:
            w.writerow({k: r.get(k, "") for k in ORDERS_HEADER})
    # keep the Dividends-analysis file in sync (no-op for non-dividend entries)
    _delete_div_by_entry(eid)
    return {"deleted": eid, "summary": summary,
            "message": f"Deleted: {summary.get('label','entry')}."}


def edit_entry(entry_id: str, kind: str, **fields) -> dict:
    """Edit a tool-created transaction: reverse & remove the old one, then write the
    new values fresh (all-or-nothing). If the new entry fails validation, the old
    one is restored so nothing is left half-changed. Returns the new entry's info."""
    eid = (entry_id or "").strip()
    legs = _entry_legs(eid)
    if not legs:
        raise ValueError("That transaction no longer exists (reload the list).")

    # snapshot the current files so we can roll back on failure (all three that a
    # write may touch: ledger, enriched snapshot, dividends-analysis list)
    ledger_before = ORDERS_PATH.read_bytes()
    snap_before = SNAPSHOT_PATH.read_bytes()
    divs_before = DIVIDENDS_PATH.read_bytes() if DIVIDENDS_PATH.exists() else None
    try:
        delete_entry(eid)                 # reverse + remove old rows
        written = add_entry(kind, **fields)  # write the new values (validates)
        written["replaced"] = eid
        written["message"] = "Updated — " + written.get("message", "")
        return written
    except Exception:
        # roll back to the pre-edit state so nothing is half-applied
        ORDERS_PATH.write_bytes(ledger_before)
        SNAPSHOT_PATH.write_bytes(snap_before)
        if divs_before is not None:
            DIVIDENDS_PATH.write_bytes(divs_before)
        raise


# --------------------------------------------------------------------------- #
# export a portable copy of the ledger (original 12-column format, no entry_id)
# --------------------------------------------------------------------------- #
def clean_csv_bytes() -> bytes:
    """The full orders ledger as CSV bytes in the ORIGINAL 12-column format —
    the internal `entry_id` column (only the dashboard uses it) is dropped — so
    the export drops straight into any tool that expects the original layout.
    Row order is preserved. Everything you added via the form is included."""
    import io
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=BASE_HEADER, lineterminator="\r\n")
    w.writeheader()
    for r in _read_orders():
        w.writerow({k: r.get(k, "") for k in BASE_HEADER})
    return buf.getvalue().encode("utf-8")


def export_clean_csv(dest: Path | str | None = None) -> Path:
    """Write the clean (no entry_id) ledger to `dest` and return its path.
    Defaults to csv/orders_export_<UTC-date>.csv in the project."""
    if dest is None:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d")
        dest = CSV_DIR / f"orders_export_{stamp}.csv"
    dest = Path(dest)
    dest.write_bytes(clean_csv_bytes())
    return dest


if __name__ == "__main__":
    # tiny smoke test (read-only): print current cash & a held qty
    print("cash balances:", cash_balances())
    print("GOLD held qty:", held_qty("GOLD"))
