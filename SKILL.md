---
name: turkey-buy-vs-rent
description: Decide whether buying a specific home in Türkiye beats renting it and investing the difference over 10 years. Use when the user shares a Turkish listing (link or details) or asks whether to buy or rent a home in any Turkish city. Estimates the home's rent and value from nearby listings, runs a bundled deterministic model and returns a fixed short verdict plus an interactive, mobile-friendly report. Not for property search or legal/tax advice.
---

# Türkiye: Ev Al vs Kirada Kal (v3.1)

This skill works in any agent that can read this file, search the web and run Python 3
(standard library only). Your job is **research and inputs**; the script does **all math and
all formatting**. Never compute the result yourself and never redesign the report.

## 0. Output contract (applies on every platform, every run; overrides your usual style)

The user must get the same output whether this runs in Claude, ChatGPT, Gemini or anywhere else.

1. **While researching:** send no interim reports. At most one short status line.
2. **If an input only the user can give is missing** (e.g. the listing link, their cash or income),
   ask in **one** message with at most three short questions and nothing else. Do not explain the model.
3. **Final reply = exactly two things, nothing more:**
   - the script's standard output (`buy_vs_rent.py ...` without `--json`/`--full`), copied
     **character for character**: no added headings, bullets, bold, tables, emojis, intro or outro
     sentences, translations or rounding;
   - the HTML report from `--html`, delivered as the platform allows (artifact/canvas/page if
     available, otherwise attached file). Do not describe it.
4. **Only if the HTML cannot be shown or attached at all**, add the output of the same command with
   `--full` after the message, inside a code block, unchanged.
5. No extra analysis, caveats, next steps or offers in that reply. If the user then asks something,
   answer briefly (at most five sentences) using only numbers from the report or `--json`.

## 1. How the model thinks (read once)

Everything is in today's TL (real terms). Each uncertain quantity reverts to a measured "normal"
instead of being forecast:

| Quantity | Treatment |
|---|---|
| House price | Price/rent ratio moves to a target in the same years as rates normalize, then grows with rent. Target = today's ratio of similar homes (segment) × rate multiplier (~1.33 if rates normalize, 1 if never). The listing's premium over its segment is never earned back |
| Rent, salary, long-run house price | Same real growth (default +1%), so no gap opens between them |
| Mortgage | Fixed TL payment from the bank's **monthly nominal** rate, deflated by inflation each month |
| Inflation and market real mortgage rate | Revert to normal in N years; report shows N = 2 / 5 / 8 / never |
| Refinancing | Model picks the best single year; legal early-repayment fee (2% if >36 months left, else 1%) + allocation fee |
| TL vs USD | PPP plus closing of today's real-exchange-rate gap over the holding period |
| Stock return | Not forecast: the report solves the S&P **USD real** return the renter needs (hurdle) |

## 2. Gather inputs (do not be lazy here: these decide the result)

Label every input as user-supplied, researched (with source and date) or default. Pass sources
to the script with `--source key="Source, date"`.

### 2.1 Property and rent comparables (`--price`, `--rent`, key `rent`)
- If a listing URL is given, read price, district/neighbourhood (mahalle), m², rooms, building age,
  floor, site/residence, furnishing and any stated rent before asking the user.
- Keep the target's asking price. Never replace it with an area average.
- **Estimate the rent with `scripts/rent_estimate.py`, not with a plain average.** Listings rarely
  match the target one-to-one, but they show what raises or lowers rent. For every feature where a
  comparable differs from the target (building age, furnishing, elevator, parking/site, floor type),
  the script measures that difference from nearby listings that differ only in that feature: first
  in the same mahalle, then with the neighbours, then in all data. A few pairs are noisy, so the
  local figure is blended with a default in proportion to the number of pairs; with none, the
  default is used and flagged. Size is adjusted with rent ∝ (net m²)^0.5. The median of the moved
  comparables is the estimate; comps more than 30% away are dropped.
- Record each field from the listing; leave it out when the page does not show it (unknown is not
  "no"). Unknowns take the mahalle's most common value. A list-page "eşyalı" appears in the title
  when true, so a title without it counts as unfurnished.
- Which listings: same mahalle and room count if there are at least 5; otherwise add neighbouring
  mahalleler (`--neighbors`, nearest first), scaled by the rent-per-m² ratio between the two
  mahalleler. Collect from more than one platform (e.g. Hepsiemlak + Emlakjet), same date.
- Run: `python3 scripts/rent_estimate.py --comps comps.json --neighbors "A,B" --target '{"mahalle":
  "...", "rooms": "2+1", "net": 66, "age": 13, "furnished": false, "elevator": false,
  "parking": true, "floor": "Kot 1"}'`. Pass the estimate to `--rent` and its source line to
  `--source rent=...`, and show the user the comps it used, with links.
- A sale listing marked eşyalı is priced as **unfurnished**: the furniture is a separate,
  fast-depreciating asset and is not part of the home's rent value. Ask whether it is included.
- When a feature of the target is ambiguous (e.g. kot at the entrance but 3rd-floor height at the
  back), run both readings and use the midpoint.
- Listing prices exceed transaction prices (bargaining). Mention this when relevant.

### 2.2 Segment price/rent ratio (`--pr-segment-now`, key `pr_segment`), REQUIRED
Where the house price goes depends on one story: whether and when rates normalize. The model ties
the price/rent ratio to it:

- **Segment ratio** = what similar homes sell for, in years of their own rent, measured **today from
  listings in the target's mahalle**. It keeps the structural premium of the location and the type
  (new building, site, size) and works the same in every city.
- **Rate multiplier** (`--pr-cycle`, default from `data/pr_cycle.json`): how much the ratio rises
  when real mortgage rates fall to normal. It is national (the rate cycle is national), measured from
  the 1988–2026 Istanbul series as the 2010–2019 average ÷ today, cross-checked with Türkiye data.
  Do not change it per listing; update the data file when a new year of data is out. For coastal or
  tourist areas with strong foreign/holiday demand (e.g. Antalya coast, Bodrum) add a `--warning`
  that the multiplier may not hold there.
- **The listing's own premium** (its ratio ÷ segment ratio − 1) is shown in the report and is never
  earned back in any scenario: an overpriced listing loses that premium.

How to measure the segment ratio (one script gives the rent, the value and the ratio):
1. Collect **rental and sale listings** of the target's room count around the target, with price,
   net/gross m², building age, floor, coordinates (lat, lon) and link. Same platforms, same date.
   Wait a few seconds between pages; never hammer a site, and if one blocks access, stop using it.
2. Run `python3 scripts/segment_ratio.py --sale sale.json --rent rent.json --target '{"price":
   7750000, "mahalle": "...", "rooms": "2+1", "net": 66, "age": 13, "floor": "Ara Kat",
   "parking": true, "lat": 41.0879, "lon": 29.0028, "url": "..."}'`.
   With coordinates it takes the **nearest** 10 rentals and the nearest 10 sales (not the mahalle
   boundary), moves each to the target feature by feature (age, floor, elevator, parking, size;
   each difference measured from nearby listings that differ only in it, blended with a measured
   default when pairs are few), and takes the medians: **value** and **rent**. Segment ratio =
   value ÷ yearly rent. Floor and age move prices more than rents; this is measured, not assumed.
   The listing itself is excluded. It prints the exact flags to pass on (`--rent --rent-range
   --rent-n --pr-segment-now --source pr_segment=...`).
3. If the target's floor or another feature is ambiguous (e.g. kot at the entrance, 3rd-floor height
   at the back), run both readings and pass the one the listing itself states; mention the other
   reading's value in a `--warning`.
4. The listing's premium (asking price ÷ value − 1) can be mispricing or quality the data does not
   show (renovation, view, building). The script reports both readings: the main result treats it
   as mispricing; the second line ("if the gap reflects quality we cannot measure") does not. If
   they disagree, a warning asks the user to check the listing's description and photos.

Where listings come from: any platform that shows price, m², rooms, age, floor and a link. On
Hepsiemlak the list page `/{ilçe}-{mahalle}-satilik/daire-2-1` (and `-kiralik`) carries these
fields in `window.__NUXT__` (price, sqm.netSqm, age, floor.name, district.name, detailUrl; title
contains "eşyalı" when furnished, mapLocation.lat/lon the coordinates), 24 per page with `?page=N`.

The report shows the main scenario with the multiplier at its low / default / high values
(`data/pr_cycle.json`); mention it if the verdict flips.

### 2.3 Building age (`--depreciation`)
- Default 0.005 (0.5%/year real ageing, applied to the house and its rent).
- Use 0.01 for buildings older than ~25 years.
- For pre-2000 buildings add `--warning` about earthquake risk and urban-transformation (kentsel
  dönüşüm) potential: price then depends on land value and comparables must share the age band.

### 2.4 Mortgage rate (`--mortgage-monthly`, key `mortgage`), REQUIRED
- Prefer the user's actual lender quote. Otherwise research current representative konut kredisi
  monthly rates for the given term and state which bank or range you used.
- Pass the **monthly nominal rate as a decimal** (2.60%/month → `0.026`). Do NOT convert to a real rate.

### 2.5 Inflation (`--infl-now`, `--infl-long`, key `inflation`), REQUIRED
- `--infl-now`: the **latest published annual CPI (TÜİK)**, not a forecast. Forecasts for Türkiye have
  repeatedly been revised upward.
- `--infl-long`: the long-run level implied by **money-backed market pricing**:
  1. 10-year TL benchmark government bond yield (nominal).
  2. Real yield on CPI-indexed government bonds (TÜFE'ye endeksli DİBS), closest maturity.
  3. Breakeven = (1 + nominal) / (1 + real) − 1; subtract ~4 points of risk premium → 10-year average.
  4. Convert the 10-year average A to the long-run level L used by the model:
     with N = 5 the model's 10-year average is about (5·(now + L)/2 + 5·L)/10, so
     L ≈ (10·A − 2.5·now) / 7.5. Round to the nearest whole percent.
- Cross-check with at least three other sources (market participants survey, real-sector and household
  expectations, OECD/IMF). Report the spread. If the bond data cannot be found, use the median of the
  others for the 10-year average and say so.

### 2.6 Real exchange rate gap (`--fx-gap`, key `fx`)
- Use the CBRT CPI-based real effective exchange rate index (reel efektif döviz kuru, TÜFE bazlı).
- Gap = current index ÷ its ~15-year average − 1, computed **within one consistent series/base year**.
  Positive means TL is stronger than normal (favours the renter's USD assets as it closes).
- If a consistent long series cannot be obtained, pass `0` and add a `--warning`.

### 2.7 Other inputs (defaults if the user says nothing; mention them as defaults)
| Flag | Default | Meaning |
|---|---|---|
| `--down-pct` | 0.50 | Down payment share |
| `--term` / `--hold` | 10 / 10 | Loan term / holding period (years) |
| `--real-normal` | 0.02 | Normal real mortgage rate (Türkiye's non-crisis average) |
| `--buy-tx-cost` | 0.06 | Title deed fee (~4% if the buyer pays both sides) + agent ~2% |
| `--sell-tx-cost` | 0.04 | Seller-side costs |
| `--own-cost` | 0.01 | Property tax, insurance (DASK), maintenance. **Excludes aidat**, usually paid by the tenant |
| `--stock-usd-real` | 0.07 | S&P historical USD real average; used only for the wealth rows. The verdict is read from the hurdle row |
| `--benchmark` | 0.07 | Historical S&P USD real return reference, not a forecast |
| `--monthly-income`, `--budget-pct` | none, 0.5 | Optional: both sides invest what is left of income × share |

Verify consequential cost and tax rules against current official sources before overriding defaults.
This is scenario analysis, not legal or tax advice.

## 3. Run

From this skill's folder:

```bash
python3 scripts/buy_vs_rent.py \
  --price 8000000 --rent 30000 \
  --mortgage-monthly 0.026 --infl-now 0.30 --infl-long 0.20 \
  --pr-segment-now 17.2 --fx-gap 0.07 --rent-range 27500,32500 --rent-n 12 \
  --title "Kadıköy, 3+1, 12 yaşında bina" \
  --source mortgage="Banka X, 07.12.2026" \
  --source inflation="TÜİK Kasım 2026; 10Y DİBS ve TÜFE'ye endeksli DİBS, 19.11.2026" \
  --source rent="12 ilan, aynı mahalle, medyan, 07.12.2026" \
  --source pr_segment="segment_ratio.py: 23 satılık ilan, aynı mahalle + 1 yan mahalle, 07.12.2026" \
  --source fx="TCMB REK Kasım 2026 / 15 yıllık ortalama" \
  --html report.html
```

Always pass `--html report.html`. The page is mobile-first: a verdict badge (AL / KİRALA, in how many
rate scenarios) with four numbers (gap after 10 years, break-even S&P return, sensible price to buy,
this home's rent) and a flag for how the listing compares with similar homes; then the interactive
chart (buyer − renter after 10 years against the S&P real USD return; rate-normalization switch
2 / 5 / 8 / never; S&P 3% / 7% / 9% presets; drag or hover to read any point; the shaded band is the
rent range). Assumptions, sources, the scenario table, sensitivity and warnings open in a details
dialog (a bottom sheet on phones). TR / EN switch built in. Pass the rent
estimate's range and comparable count with `--rent-range LOW,HIGH --rent-n N` (for an ambiguous
feature, the two readings' rents); without them the band and count are left out. Free text you pass
(`--title`, `--source`, `--warning`) is shown as written, so write it in the user's language. `--lang en` prints the report in English (default `tr`); use the language the user writes in.
`--warning "..."` adds a line to the report's warnings. By default the script prints the short chat
message (section 0); `--full` prints the long text report instead (fallback only); `--json` prints
machine-readable results. If the script prints `HATA:`, fix the arguments and rerun. Never edit the script.

## 4. Present (strict)

Follow section 0. In short: the reply is the script's printed message, verbatim, plus the HTML
report. The printed message is short by design (verdict, four numbers, how the listing compares
with similar homes, a pointer to the interactive report); everything else lives in the HTML.
If the user has no target property or wants to explore, offer `ui/playground.html` in one line.

## 5. Model limits

- Deterministic paths, no Monte Carlo. Refinancing year is chosen with perfect foresight of the path.
- Capital gains tax (sale within 5 years) uses one simplified rate on an indexed basis.
- If the house's price/rent gap closes through rents rising instead of prices falling, the renter's costs
  would be higher than modelled; Turkish renewal caps make this slower for sitting tenants.
- Sources and rules go stale: research them at every run.
