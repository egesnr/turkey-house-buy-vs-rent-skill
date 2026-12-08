# 🏠 Turkey House Buy vs. Rent — AI Skill (v3.0)

An AI agent skill plus a deterministic Python engine that compares **buying a specific home in Türkiye**
with **renting it and investing the difference** over ~10 years. It works with any agent that can read
`SKILL.md`, search the web and run Python 3 (standard library only): Claude, ChatGPT/Codex, Gemini and others.

The agent does the research (rent comparables, the district's normal price/rent ratio, mortgage rate,
inflation, real exchange rate). The script does **all math and all formatting**, so the report looks the
same whichever model runs it.

---

## 🎮 Interactive Playground

> 🚀 **Live demo:** [Open the playground](https://egesnr.github.io/turkey-house-buy-vs-rent-skill/ui/playground.html), no installation needed.

<p align="center">
  <a href="https://egesnr.github.io/turkey-house-buy-vs-rent-skill/ui/playground.html">
    <img src="docs/playground_preview.png" alt="Playground preview" width="760" style="max-width: 100%; border-radius: 8px;">
  </a>
</p>

The playground is a JavaScript port of the same engine, verified numerically against the Python script. It has a TR / EN language switch.

---

## 🚀 Example

```bash
python3 scripts/buy_vs_rent.py \
  --price 8000000 --rent 30000 \
  --mortgage-monthly 0.026 --infl-now 0.30 --infl-long 0.20 \
  --pr-normal 19 --fx-gap 0.07 --title "Örnek daire" \
  --source mortgage="örnek girdi" --source inflation="örnek girdi" \
  --source rent="örnek girdi" --source pr_normal="örnek girdi" --source fx="örnek girdi"
```

Visual report written by `--html` (example inputs):

<p align="center"><img src="docs/report_preview.png" alt="HTML report preview" width="760" style="max-width: 100%; border-radius: 8px;"></p>

Text output (example inputs, not a market view):

```text
════════════════════════════════════════════════════════════
EV AL mı, KİRADA KAL mı? — Örnek daire
════════════════════════════════════════════════════════════

SONUÇ: 4 senaryonun 4'ünde KİRALA.
Ana senaryoda (5. yıl) kiracının yakalaması için S&P'nin dolar bazında
yılda %0,2 reel getirmesi gerekiyor (tarihsel referans ~%7).

── EV VE KREDİ ─────────────────────────────────────────────
Fiyat            8.000.000 TL     Kira            30.000 TL/ay
Fiyat/kira       22,2 yıl         Normal oran     19,0 yıl → PAHALI
Başlangıç parası 4.480.000 TL     Aylık taksit    109.009 TL
                                                  (sabit, 120 ay, %2,60/ay)

── SONUÇ (bugünün parasıyla, 10 yıl) ───────────────────────
Faiz normale dönüş    2. yıl       5. yıl       8. yıl       hiç          
Alıcı serveti         6,9M         6,9M         6,9M         6,9M         
Kiracı serveti*       12,4M        13,0M        13,0M        12,8M        
KARAR                 KİRALA +%80  KİRALA +%88  KİRALA +%88  KİRALA +%85  
Refinansman           2. yıl       4. yıl       4. yıl       yok          
Eşik (S&P $ reel)     %0,8         %0,2         %0,2         %0,5         
  +%15 önde           %2,2         %1,7         %1,7         %1,9         
  +%35 önde           %3,9         %3,4         %3,4         %3,6         

* S&P dolar bazında %7 reel (tarihsel ortalama) varsayımıyla. Karar için eşik satırına bakın.
  Gelir girilmedi: iki tarafın gider farkı kiracının portföyüne yansır,
  bu yüzden alıcı serveti senaryolar arasında az değişir.

── BÖLGE NORMALİ YANLIŞSA SONUÇ DEĞİŞİR Mİ? ────────────────
Ana senaryo (5. yıl), normal fiyat/kira oranı ±2 yıl ile yeniden hesaplandı.
  Normal oran 17,0 yıl olsaydı → KİRALA · gereken S&P getirisi -%0,9
  Normal oran 19,0 yıl (kullanılan) → KİRALA · gereken S&P getirisi %0,2
  Normal oran 21,0 yıl olsaydı → KİRALA · gereken S&P getirisi %1,2
✓ Üç durumda da karar aynı: sonuç bu varsayıma duyarlı değil.

── VARSAYIMLAR VE KAYNAKLAR ────────────────────────────────
Kredi faizi      %2,60/ay (yıllık %36,1)                 [örnek girdi]
Enflasyon        %30 → %20                               [örnek girdi]
Reel kredi faizi %4,7 → %2,0                             [hesaplanan]
Kur sapması      TL %7 güçlü (yılda %0,7)                [örnek girdi]
Kira emsali      30.000 TL/ay                            [örnek girdi]
Normal oran      19,0 yıl, 7 yılda                       [örnek girdi]
Reel büyüme      kira/ev/maaş %1,0, yıpranma %0,5        [varsayım]
Maliyetler       alım %6, satış %4, sahiplik %1,0/yıl    [kaynak yok]

── UYARILAR ────────────────────────────────────────────────
• Yok.
════════════════════════════════════════════════════════════
Model v3.0. Senaryo analizi; tahmin veya kişisel yatırım tavsiyesi değildir.
```

`--html report.html` also writes the result as a visual dashboard (same design as the playground, with inputs, sources and a TR / EN switch). `--lang en` prints the report in English. `--json` prints machine-readable results instead of the report.

---

## 📐 How the model works

Everything is computed in **today's TL** (real terms). Each uncertain quantity reverts to a measured
"normal" instead of being forecast.

| Part | Treatment |
|---|---|
| **House price** | Price/rent ratio reverts to the segment's normal over 7 years, then grows with rent. Normal = area long-run ratio × (similar homes' ratio today ÷ area ratio today), computed by the script from `--pr-area-normal`, `--pr-area-now`, `--pr-segment-now`. Building ageing (default 0.5%/yr) applies to both price and rent. |
| **Rent, salary, long-run house price** | Same real growth (default +1%/yr), so no gap opens between them. |
| **Mortgage** | Fixed TL instalment from the bank's **monthly nominal** rate, deflated by inflation month by month. A fixed-rate loan gets lighter when inflation is high. |
| **Inflation & market real mortgage rate** | Start from the latest TÜİK CPI and today's real rate; revert to the long-run level (from bond-market breakeven) and a normal real rate (2%) in N years. The report shows N = 2 / 5 / 8 / never. |
| **Refinancing** | One best year per scenario. Cost: legal early-repayment fee (2% if >36 months remain, else 1%) + 0.5% allocation fee. |
| **Renter** | Invests the starting money (down payment + buying costs) and each year's cost difference. TL real return = (1 + S&P USD real) × (1 + real-exchange-rate correction). |
| **Hurdle rate** | The S&P **USD real** return the renter needs to tie, beat by 15% or beat by 35%. Solved, not forecast. Flagged if outside −30%…+40%. |
| **Tax** | Capital gains tax only if sold within 5 years (simplified single rate, indexed basis). |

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
