# 🏠 Turkey House Buy vs. Rent — AI Skill (v3.1)

**Should you buy this home in Türkiye, or rent it and invest the difference for 10 years?**
Send the listing to your AI assistant; you get a short verdict and an interactive report.
Works for any Turkish city, in Claude, ChatGPT, Gemini or any agent that can search the web and run Python 3.

---

## 🧭 How to use

1. **Add the skill** to your assistant (see [Install](#-install-as-a-skill)).
2. **Send a listing**: a link (Hepsiemlak, Emlakjet, sahibinden…) or its details, e.g.
   *"Bu evi almalı mıyım, yoksa kiralayıp yatırım mı yapmalıyım? https://…"*
   If something only you know is missing (e.g. your cash for the down payment), it asks once.
3. **Read the answer**: the assistant collects nearby rental and sale listings, estimates what the home
   rents for and what it is worth next to similar homes, runs the model and replies with exactly this
   (same format on every platform), plus the report:

```text
🏠 Örnek daire, 2+1
KARAR: KİRALA (4/4 faiz senaryosunda)

• 10 yıl sonra fark: Kiracı 1,2M TL önde (S&P %7, bugünün TL'siyle)
• Başa baş S&P getirisi: %5,8 (üstünde kiralamak, altında almak kazanır; tarihsel ~%7)
• Almak için makul fiyat: 7,4M TL'ye kadar (ilan fiyatının %7 altı)
• Bu evin kirası: ~40.000 TL/ay (10 emsal, 35.000–45.000)
• Benzer evlerden %8 pahalı
  Fark ölçemediğimiz bir kaliteden geliyorsa: KİRALA (kiracı 0,5M TL önde)

📊 Etkileşimli rapor (grafik, senaryolar, varsayımlar ve kaynaklar): report.html

Senaryo analizi; tahmin veya kişisel yatırım tavsiyesi değildir.
```

## 📊 The report

<p align="center"><img src="docs/report_preview.png" alt="Report: verdict and chart" width="760" style="max-width: 100%; border-radius: 8px;"></p>

- **Top:** the verdict and four numbers: the gap after 10 years, the S&P return at which renting and buying
  tie, the most you should pay, and the home's rent (with how many listings it comes from).
- **Chart:** buyer − renter after 10 years for every S&P return from 2% to 10%. Switch how fast rates
  normalize (2 / 5 / 8 years / never), tap S&P 3% / 7% / 9%, or drag across the chart to read any point.
  The shaded band is the rent range.
- **Details** (a sheet on phones): assumptions with sources, all rate scenarios, sensitivity, warnings.
- Mobile-first, TR / EN switch.

## 🎮 Playground

> 🚀 **[Open the playground](https://egesnr.github.io/turkey-house-buy-vs-rent-skill/ui/playground.html)**: no installation; move the sliders and watch the verdict and chart change.

<p align="center">
  <a href="https://egesnr.github.io/turkey-house-buy-vs-rent-skill/ui/playground.html">
    <img src="docs/playground_preview.png" alt="Playground" width="760" style="max-width: 100%; border-radius: 8px;">
  </a>
</p>

Same engine as the Python script (checked numerically) and the same design as the report. For a real
listing, use the skill: it measures rent and value from that area's listings.

---

## ⚙️ Run the scripts yourself

```bash
# 1) rent and value of the home from nearby listings (same method for both)
python3 scripts/segment_ratio.py --sale sale.json --rent rent.json \
  --target '{"price": 8000000, "rooms": "2+1", "net": 66, "age": 12, "floor": "3. Kat", "lat": 41.08, "lon": 29.00}'

# 2) the model (step 1 prints the flags to pass on; add market inputs)
python3 scripts/buy_vs_rent.py \
  --price 8000000 --rent 40000 --rent-range 35000,45000 --rent-n 10 --pr-segment-now 15.5 \
  --mortgage-monthly 0.0287 --infl-now 0.30 --infl-long 0.24 --down-pct 0.5 \
  --title "Örnek daire, 2+1" --source mortgage="örnek girdi" --html report.html
```

The script prints the chat reply shown above. `--full` prints a long text report (only for platforms that
cannot show HTML), `--lang en` English, `--json` machine-readable results.
`python3 scripts/build_playground.py` rebuilds the playground from `ui/playground_template.html`.

---

## 📐 How the model works

Everything is computed in **today's TL** (real terms). Each uncertain quantity reverts to a measured
"normal" instead of being forecast.

| Part | Treatment |
|---|---|
| **Rent and value** | Both estimated the same way from listings: the nearest 10 rental and 10 sale listings are moved to the target feature by feature (age, floor, elevator, parking, size), each difference measured from nearby listings that differ only in it, blended with defaults measured on 659 listings in five cities. Value ÷ yearly rent = the segment ratio. |
| **House price path** | The price/rent ratio moves to segment ratio × rate multiplier in the same years as rates normalize (1.33 if they do, from the 1988–2026 Istanbul series; 1 if never), then grows with rent. A listing's premium over its estimated value is not earned back; a second reading shows the result if that premium is quality the data cannot see. Building ageing (default 0.5%/yr) applies to both price and rent. |
| **Rent, salary, long-run house price** | Same real growth (default +1%/yr), so no gap opens between them. |
| **Mortgage** | Fixed TL instalment from the bank's **monthly nominal** rate, deflated by inflation month by month. A fixed-rate loan gets lighter when inflation is high. |
| **Inflation & market real mortgage rate** | Start from the latest TÜİK CPI and today's real rate; revert to the long-run level (from bond-market breakeven) and a normal real rate (2%) in N years. The report shows N = 2 / 5 / 8 / never. |
| **Refinancing** | One best year per scenario. Cost: legal early-repayment fee (2% if >36 months remain, else 1%) + 0.5% allocation fee. |
| **Renter** | Invests the starting money (down payment + buying costs) and each year's cost difference. TL real return = (1 + S&P USD real) × (1 + real-exchange-rate correction). |
| **Hurdle rate** | The S&P **USD real** return the renter needs to tie, beat by 15% or beat by 35%. Solved, not forecast. Flagged if outside −30%…+40%. |
| **Tax** | Capital gains tax only if sold within 5 years (simplified single rate, indexed basis). |

### What's new in v3.1
- **Value from listings, like rent:** the home's value is estimated from the nearest sale listings with the same comparables method as rent; floor and building age move prices more than rents, measured on 335 sale / 324 rental listings in Kağıthane, Şişli, Ankara Çankaya, İzmir Karşıyaka and Kayseri Talas.
- **Nearest listings by coordinates** instead of neighbourhood boundaries.
- **Price/rent target tied to the rate story:** no fixed "normal ratio"; rate multiplier from the 1988–2026 Istanbul series (`data/pr_cycle.json`).
- **Two readings** of a listing's premium (mispricing vs unmeasured quality).
- **Fair price and break-even rent** computed by the script.
- **Fixed chat reply** printed by the script and a **mobile-first interactive report**.
- Works for any city: everything local is measured from that city's listings.

### Why v3 (changes from v2.4)
- **Mortgage fix:** v2 built the instalment from a real rate, which silently turned a fixed TL loan into an inflation-indexed one. v3 uses the bank's nominal rate and a fixed TL instalment.
- **Refinancing** now follows inflation and real-rate paths, so a fall in inflation alone can make refinancing worthwhile; fees follow Turkish rules.
- **Capital gains tax unit bug** fixed (real sale value was compared with a nominal basis).
- **Normalization speed** shown as four columns instead of one hidden assumption.
- **Real exchange rate gap** added for the renter's USD assets.
- **Segment-adjusted normal price/rent ratio** (luxury/new/site homes are not wrongly called expensive), with a strict comparable-selection procedure; sensitivity at ±2.
- **Costs:** buying 6% (was 2%), ownership 1% excluding aidat (was 1.5%).
- **Visual HTML report** (`--html`) for real listings, in the playground's dashboard design.
- **Fixed-format report** (Turkish or English via `--lang`) printed by the script, so output is identical across AI models.
- **Playground** redesigned as a financial dashboard (result KPIs and scenario table) with a TR / EN switch.

---

## 📦 Install as a skill

- **Claude:** upload the folder (or the `.skill` package) as a skill.
- **ChatGPT / Codex:** `agents/openai.yaml` provides the interface metadata.
- **Other agents (e.g. Gemini):** point the agent at `SKILL.md`; it needs web search and Python 3.

---

## 📄 License
MIT License, see [LICENSE](LICENSE).

*Scenario analysis only; not a forecast or personalized financial, legal or tax advice.*
