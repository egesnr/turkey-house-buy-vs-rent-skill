---
name: turkey-buy-vs-rent
description: Compare buying a specific home in Türkiye with renting it and investing the difference over ~10 years, using a bundled deterministic model that prints a fixed-format Turkish report. Use for a Turkish listing or scenario with a price, rent and mortgage; not for property search, valuation or personalized legal/tax advice.
---

# Türkiye: Ev Al vs Kirada Kal (v3.0)

This skill works in any agent that can read this file, search the web and run Python 3
(standard library only). Your job is **research and inputs**; the script does **all math and
all formatting**. Never compute the result yourself and never redesign the report.

## 1. How the model thinks (read once)

Everything is in today's TL (real terms). Each uncertain quantity reverts to a measured "normal"
instead of being forecast:

| Quantity | Treatment |
|---|---|
| House price | Price/rent ratio reverts to the segment's normal over 7 years, then grows with rent |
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
- **Estimate the rent with `scripts/rent_estimate.py`, never with a plain average of listings.**
  A plain average is biased whenever the only same-mahalle listings differ from the target (often:
  old buildings for rent, new building for sale; furnished mixed with unfurnished). The script
  learns the mahalle's level only from that mahalle's listings, and learns the premiums for
  building age, furnishing, elevator, parking, floor type (kot, giriş, bahçe, çatı) and size from
  all listings in the district. The age premium between, say, 5- and 25-year-old buildings is
  about the same in neighbouring mahalleler, so old same-mahalle listings still fix the location
  level while the age premium comes from the district.
- Collect rental listings for the target's **district and its neighbours** (aim for 150+; at least
  4 in the target mahalle). For each record: rent, mahalle, net m² (or gross), building age,
  furnished (eşyalı/eşyasız), elevator, parking, floor text, URL. Text values from listing sites
  are accepted as-is. Same platform and date for all.
- Do not tune the estimate to a single rent the user mentions; that does not generalise. The script
  guards against bad listings itself (drops duplicates, down-weights outliers) and prints its
  cross-validated error on listings it has not seen; report that error with the estimate.
- Run: `python3 scripts/rent_estimate.py --comps comps.json --target '{"mahalle": "...", "net": 66,
  "age": "11-15", "furnished": false, "elevator": false, "parking": true, "floor": "Kot 1"}'`.
  Pass the printed estimate to `--rent`, its source line to `--source rent=...`, and show the user
  the same-mahalle listings re-priced to the target (with links) so they can check the logic.
- When a field of the target is unclear (e.g. a kot flat that is at 3rd-floor height on the facade),
  run both readings and report the range; use the midpoint.
- Report the 80% range. If the buy/rent verdict flips inside it, say the result depends on rent and
  give the break-even rent.
- Listing prices exceed transaction prices (bargaining). Mention this when relevant.

### 2.2 Normal price/rent ratio (key `pr_normal`), REQUIRED
This is the most important assumption. Ratios differ structurally by district (roughly 10 years in some
Istanbul districts and 20–26 in others) and by type of home (luxury, new, site/residence and large homes
trade at higher ratios). Long histories exist only at district or city level; the home's segment can only be
measured today. So combine them and **let the script do the arithmetic** with three measured inputs:

| Flag | What to measure |
|---|---|
| `--pr-area-normal` | District long-run average ratio (at least 8–10 years, a full cycle). If no district history, use the city's. |
| `--pr-area-now` | The same area's ratio **today**, from the same source and method as the segment figure below. |
| `--pr-segment-now` | Today's ratio for homes like the target in that area: same age band, similar size and rooms, same site/residence status and quality. Median sale price per m² ÷ (12 × median rent per m²), sale and rent listings from the same platform and date. |

The script computes normal = area normal × (segment now ÷ area now) and prints this formula in the report.
The premium of the segment over its area is treated as structural; only the cycle of the area reverts.

Rules:
- Never mix sources inside a ratio pair: listing-based and appraisal-based ratios differ by several years.
  `--pr-area-now` and `--pr-segment-now` must come from the same platform; `--pr-area-normal` and the
  historical series it comes from must share one method.
- Report sample sizes, dates and platforms in `--source pr_normal="..."`.
- Use `--pr-normal` directly only when the user supplies a normal ratio or the segment cannot be measured;
  then add a `--warning` saying the home is compared with the area average.
- The report shows sensitivity at normal ±2; mention it if the verdict flips.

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
  --pr-area-normal 19 --pr-area-now 22 --pr-segment-now 26.4 --fx-gap 0.07 \
  --title "Kadıköy, 3+1, 12 yaşında bina" \
  --source mortgage="Banka X, 07.12.2026" \
  --source inflation="TÜİK Kasım 2026; 10Y DİBS ve TÜFE'ye endeksli DİBS, 19.11.2026" \
  --source rent="12 ilan, aynı mahalle, medyan, 07.12.2026" \
  --source pr_normal="Endeksa ilçe 10 yıl ort.; ilçe ve segment bugün: 48 satış / 35 kira ilanı, aynı platform, 07.12.2026" \
  --source fx="TCMB REK Kasım 2026 / 15 yıllık ortalama" \
  --html report.html
```

Always pass `--html report.html`: it writes the same result as a visual dashboard (summary, scenario
table, inputs with sources, sensitivity, warnings) with a built-in TR / EN switch. Free text you pass
(`--title`, `--source`, `--warning`) is shown as written, so write it in the user's language. `--lang en` prints the report in English (default `tr`); use the language the user writes in.
`--warning "..."` adds a line to the report's warnings. `--json` prints machine-readable results instead
of the report. If the script prints `HATA:`, fix the arguments and rerun. Never edit the script.

## 4. Present (strict)

1. **Visual report first.** Give the user `report.html` in the best way the platform allows: publish or
   render it as a page/artifact if you can (e.g. a Claude artifact or ChatGPT canvas), otherwise attach the
   file. Do not rebuild or restyle it.
2. **Text report as well**, exactly as printed, inside a code block (it is the fallback when the HTML cannot
   be shown and keeps the numbers visible in the chat). Do not reformat, translate, reorder, round or
   summarise it into a different table.
3. Below it, write **at most three sentences** in the report's language: the main driver of the result and
   the single assumption most worth double-checking. No numbers that are not in the report.
4. If the user has no target property or wants to explore, offer `ui/playground.html`.
5. Never present the verdict as certain; the report already states it is scenario analysis.

## 5. Model limits

- Deterministic paths, no Monte Carlo. Refinancing year is chosen with perfect foresight of the path.
- Capital gains tax (sale within 5 years) uses one simplified rate on an indexed basis.
- If the house's price/rent gap closes through rents rising instead of prices falling, the renter's costs
  would be higher than modelled; Turkish renewal caps make this slower for sitting tenants.
- Sources and rules go stale: research them at every run.
