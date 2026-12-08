#!/usr/bin/env python3
"""
Türkiye Ev Al vs Kirada Kal Motoru (v3.0)
Python standart kütüphanesi dışında bağımlılık yoktur.

Model özeti (her şey bugünün TL'si ile, yani reel):
- Ev fiyatı: fiyat/kira oranı --pr-close-years yılda --pr-normal seviyesine döner,
  sonra kira ile birlikte --real-growth hızında büyür. Bina yıpranması
  (--depreciation) hem eve hem kiraya uygulanır.
- Kira, maaş/bütçe ve uzun vadeli ev fiyatı aynı reel büyümeye bağlıdır.
- Kredi: bankanın AYLIK NOMİNAL faiziyle sabit TL taksit. Her ayın taksidi o ana
  kadarki enflasyonla bugünün parasına çevrilir.
- Normalleşme: enflasyon ve piyasa reel kredi faizi N yılda normale döner
  (N = 2 / 5 / 8 / hiç sütunları). Piyasa nominal faizi = (1+reel)(1+enflasyon)-1.
- Refinansman: her senaryoda tek bir en iyi yıl seçilir (alıcının servet farkını
  en çok artıran yıl). Maliyet: kalan vade >36 ay ise %2, değilse %1 erken ödeme
  tazminatı + tahsis ücreti (--refi-alloc-fee).
- Kiracı: başlangıç parasını (peşinat + alım masrafları) ve her yıl bütçeden artanı
  S&P'ye yatırır. TL bazında reel getiri = (1 + S&P dolar reel) x (1 + kur düzeltmesi).
  Kur düzeltmesi: TL'nin bugünkü reel aşırı değerlenmesi (--fx-gap) süre boyunca kapanır.
- Eşik getiri: kiracının alıcıyı yakalaması (berabere / +%15 / +%35) için gereken
  S&P DOLAR bazında reel yıllık getiri. Tahmin değil, çözümdür.
- 5 yıldan önce satışta değer artış kazancı vergisi (endekslenmiş maliyetle, basitleştirilmiş).

Bu script girdiyi doğrular ve RAPORU KENDİSİ biçimlendirir. Raporu yeniden yazmayın.
Hatalı girdide script'i düzenlemeyin; argümanları düzeltip yeniden çalıştırın.
"""
import argparse
import json
import math
import sys

VERSION = "3.0"
SCENARIOS = [2, 5, 8, None]          # normalleşme yılı; None = hiç normalleşmez
MAIN_SCENARIO = 5
REALISTIC_MIN, REALISTIC_MAX = -0.30, 0.40


# ───────────────────────── biçimlendirme yardımcıları ─────────────────────────
def tl(x):
    s = f"{abs(x):,.0f}".replace(",", ".")
    return ("-" if x < 0 else "") + s + " TL"


def mn(x):
    return f"{x/1e6:,.1f}M".replace(".", ",")


def pct(x, d=1):
    s = f"{abs(x)*100:.{d}f}".replace(".", ",")
    return ("-%" if x < 0 else "%") + s


def num(x, d=1):
    return f"{x:.{d}f}".replace(".", ",")


def scen_label(n):
    return "hiç" if n is None else f"{n}. yıl"


# ───────────────────────────────── finans ─────────────────────────────────
def annuity(loan, monthly_rate, months):
    if months <= 0:
        return 0.0
    if monthly_rate == 0:
        return loan / months
    return loan * monthly_rate / (1 - (1 + monthly_rate) ** (-months))


def paths(a, n):
    """Yıl bazında enflasyon ve piyasa reel kredi faizi yolu."""
    r0 = (1 + a.annual_nominal) / (1 + a.infl_now) - 1
    infl, real = [], []
    for y in range(1, a.hold + 1):
        if n is None:
            f = 0.0
        elif n <= 1:
            f = 1.0
        else:
            f = min(1.0, (y - 1) / (n - 1))
        infl.append(a.infl_now + (a.infl_long - a.infl_now) * f)
        real.append(r0 + (a.real_normal - r0) * f)
    return infl, real


def simulate(a, infl, real, refi_year, s_usd, pr_normal):
    price = a.price
    months_left = a.term * 12
    bal = price * (1 - a.down_pct)
    rate = a.mortgage_monthly
    pmt = annuity(bal, rate, months_left)
    P = 1.0
    house = price
    pr_now = price / (a.rent * 12)
    g1 = a.real_growth - math.log(pr_now / pr_normal) / a.pr_close_years
    fx = (1 + a.fx_gap) ** (1 / a.hold) - 1
    s = (1 + s_usd) * (1 + fx) - 1
    renter_p = price * (a.down_pct + a.buy_tx_cost)
    buyer_p = 0.0
    refi_done = None
    first_year_cost = None
    budget_short = False
    for y in range(1, a.hold + 1):
        if refi_year == y and months_left > 0:
            nom = (1 + real[y - 1]) * (1 + infl[y - 1]) - 1
            new_rate = (1 + nom) ** (1 / 12) - 1
            if new_rate < rate:
                fee = (0.02 if months_left > 36 else 0.01) + a.refi_alloc_fee
                bal *= (1 + fee)
                rate = new_rate
                pmt = annuity(bal, rate, months_left)
                refi_done = (y, nom, real[y - 1])
        mp = (1 + infl[y - 1]) ** (1 / 12)
        mort_real = 0.0
        for _ in range(12):
            P *= mp
            if months_left > 0:
                bal = bal * (1 + rate) - pmt
                months_left -= 1
                mort_real += pmt / P
        own = a.own_cost * house
        g = (g1 if y <= a.pr_close_years else a.real_growth) - a.depreciation
        house *= (1 + g)
        rent_y = a.rent * 12 * (1 + a.real_growth - a.depreciation) ** (y - 1)
        buyer_cost = mort_real + own
        if y == 1:
            first_year_cost = buyer_cost
        if a.monthly_income:
            budget = a.budget_pct * a.monthly_income * 12 * (1 + a.real_growth) ** (y - 1)
            if budget < buyer_cost or budget < rent_y:
                budget_short = True
        else:
            budget = buyer_cost
        buyer_p = buyer_p * (1 + s) + (budget - buyer_cost)
        renter_p = renter_p * (1 + s) + (budget - rent_y)
    bal_real = max(bal, 0.0) / P
    sale = house * (1 - a.sell_tx_cost)
    tax = 0.0
    if a.hold < 5:
        tax = a.cgt_rate * max(0.0, sale - price * (1 + a.buy_tx_cost))
    buyer = sale - bal_real - tax + buyer_p
    return {"buyer": buyer, "renter": renter_p, "house": house, "loan_left": bal_real,
            "tax": tax, "buyer_portfolio": buyer_p, "refi": refi_done,
            "first_year_cost": first_year_cost, "budget_short": budget_short}


def best_refi(a, infl, real, pr_normal):
    """Alıcının servet farkını (alıcı - kiracı) en çok artıran refinansman yılı."""
    best_y = None
    base = simulate(a, infl, real, None, a.stock_usd_real, pr_normal)
    best_v = base["buyer"] - base["renter"]
    for y in range(2, min(a.term, a.hold) + 1):
        r = simulate(a, infl, real, y, a.stock_usd_real, pr_normal)
        if r["refi"] is None:
            continue
        v = r["buyer"] - r["renter"]
        if v > best_v + 1e-6:
            best_v, best_y = v, y
    return best_y


def hurdle(a, infl, real, refi_year, pr_normal, mult):
    def f(s):
        r = simulate(a, infl, real, refi_year, s, pr_normal)
        return r["renter"] - mult * r["buyer"]
    lo, hi = -0.5, 3.0
    if f(lo) >= 0:
        return lo, True
    if f(hi) <= 0:
        return hi, True
    for _ in range(60):
        mid = (lo + hi) / 2
        if f(mid) < 0:
            lo = mid
        else:
            hi = mid
    x = (lo + hi) / 2
    return x, (x <= REALISTIC_MIN or x >= REALISTIC_MAX)


def run_scenario(a, n, pr_normal):
    infl, real = paths(a, n)
    ry = best_refi(a, infl, real, pr_normal)
    res = simulate(a, infl, real, ry, a.stock_usd_real, pr_normal)
    hs = {m: hurdle(a, infl, real, ry, pr_normal, m) for m in (1.0, 1.15, 1.35)}
    diff = res["buyer"] - res["renter"]
    verdict = "AL" if diff >= 0 else "KİRALA"
    loser = min(res["buyer"], res["renter"])
    margin = abs(diff) / loser if loser > 0 else float("inf")
    return {"n": n, "infl": infl, "real": real, "refi_year": ry, "res": res,
            "hurdles": hs, "verdict": verdict, "margin": margin, "diff": diff}


# ───────────────────────────────── doğrulama ─────────────────────────────────
def validate(a):
    e = []
    if a.price <= 0: e.append("--price pozitif olmalı")
    if a.rent <= 0: e.append("--rent pozitif olmalı")
    if not (0 <= a.down_pct < 1): e.append("--down-pct [0, 1) aralığında olmalı")
    if a.term < 1: e.append("--term en az 1 olmalı")
    if a.hold < 1: e.append("--hold en az 1 olmalı")
    if not (0 < a.mortgage_monthly < 0.2): e.append("--mortgage-monthly ondalık aylık faiz olmalı (ör. 0.026 = %2,6/ay)")
    if not (-0.5 < a.infl_now < 3): e.append("--infl-now ondalık yıllık enflasyon olmalı (ör. 0.30)")
    if not (-0.5 < a.infl_long < 3): e.append("--infl-long ondalık yıllık enflasyon olmalı (ör. 0.20)")
    if a.pr_normal <= 0: e.append("--pr-normal pozitif olmalı (yıl cinsinden fiyat/yıllık kira)")
    if a.pr_close_years < 1: e.append("--pr-close-years en az 1 olmalı")
    if not (0 <= a.buy_tx_cost < 0.5): e.append("--buy-tx-cost [0, 0.5) aralığında olmalı")
    if not (0 <= a.sell_tx_cost < 0.5): e.append("--sell-tx-cost [0, 0.5) aralığında olmalı")
    if a.fx_gap <= -0.9: e.append("--fx-gap -0.9'dan büyük olmalı")
    if a.monthly_income is not None and a.monthly_income <= 0: e.append("--monthly-income pozitif olmalı")
    if not (0 < a.budget_pct <= 1): e.append("--budget-pct (0, 1] aralığında olmalı")
    for s in a.source:
        if "=" not in s: e.append(f"--source 'anahtar=metin' biçiminde olmalı: {s}")
    if e:
        for x in e:
            print(f"HATA: {x}")
        print("Girdi doğrulaması başarısız. Argümanları düzeltip yeniden çalıştırın; script'i değiştirmeyin.")
        sys.exit(1)


# ───────────────────────────────── rapor ─────────────────────────────────
W = 60


def line(ch="─", title=None):
    if title:
        t = f"── {title} "
        return t + ch * max(0, W - len(t))
    return ch * W


def report(a, results, sens, sources):
    main = next(r for r in results if r["n"] == MAIN_SCENARIO)
    out = []
    out.append("═" * W)
    out.append("EV AL mı, KİRADA KAL mı?" + (f" — {a.title}" if a.title else ""))
    out.append("═" * W)
    out.append("")

    # SONUÇ
    n_rent = sum(1 for r in results if r["verdict"] == "KİRALA")
    n_buy = len(results) - n_rent
    if n_rent == len(results):
        head = f"SONUÇ: {len(results)} senaryonun {len(results)}'ünde KİRALA."
    elif n_buy == len(results):
        head = f"SONUÇ: {len(results)} senaryonun {len(results)}'ünde AL."
    else:
        maj = "KİRALA" if n_rent >= n_buy else "AL"
        head = f"SONUÇ: {len(results)} senaryonun {max(n_rent, n_buy)}'ünde {maj}; karar normalleşme hızına bağlı."
    out.append(head)
    h, sat = main["hurdles"][1.0]
    bench = pct(a.benchmark, 0)
    if sat and h >= REALISTIC_MAX:
        out.append("Ana senaryoda (5. yıl) kiracının gerçekçi bir getiriyle alıcıyı yakalaması mümkün değil.")
    elif sat:
        out.append("Ana senaryoda (5. yıl) kiracı negatif getiriyle bile önde.")
    else:
        out.append(f"Ana senaryoda (5. yıl) kiracının yakalaması için S&P'nin dolar bazında")
        out.append(f"yılda {pct(h)} reel getirmesi gerekiyor (tarihsel referans ~{bench}).")
    out.append("")

    # EV VE KREDİ
    pr_now = a.price / (a.rent * 12)
    status = "PAHALI" if pr_now > a.pr_normal * 1.03 else ("UCUZ" if pr_now < a.pr_normal * 0.97 else "NORMAL")
    pmt = annuity(a.price * (1 - a.down_pct), a.mortgage_monthly, a.term * 12)
    upfront = a.price * (a.down_pct + a.buy_tx_cost)
    out.append(line(title="EV VE KREDİ"))
    out.append(f"{'Fiyat':<17}{tl(a.price):<17}{'Kira':<14}{tl(a.rent)}/ay")
    out.append(f"{'Fiyat/kira':<17}{(num(pr_now) + ' yıl'):<17}{'Bölge normali':<14}{num(a.pr_normal)} yıl → {status}")
    out.append(f"{'Başlangıç parası':<17}{tl(upfront):<17}{'Aylık taksit':<14}{tl(pmt)}")
    out.append(f"{'':<17}{'':<17}{'':<14}(sabit, {a.term*12} ay, %{num(a.mortgage_monthly*100, 2)}/ay)")
    if a.monthly_income:
        ratio = pmt / a.monthly_income
        out.append(f"{'Taksit / gelir':<17}{pct(ratio, 0):<17}{'Konut bütçesi':<14}gelirin {pct(a.budget_pct, 0)}'i")
    out.append("")

    # SONUÇ TABLOSU
    out.append(line(title=f"SONUÇ (bugünün parasıyla, {a.hold} yıl)"))
    c0 = 22
    cw = 13

    def row(label, cells):
        return f"{label:<{c0}}" + "".join(f"{c:<{cw}}" for c in cells)

    out.append(row("Faiz normale dönüş", [scen_label(r["n"]) for r in results]))
    out.append(row("Alıcı serveti", [mn(r["res"]["buyer"]) for r in results]))
    out.append(row("Kiracı serveti*", [mn(r["res"]["renter"]) for r in results]))
    out.append(row("KARAR", [("BERABERE" if r["margin"] < 0.01 else f"{r['verdict']} +{pct(r['margin'], 0)}") for r in results]))
    out.append(row("Refinansman", [(f"{r['refi_year']}. yıl" if r["refi_year"] else "yok") for r in results]))

    def hcell(hs):
        x, s = hs
        if s:
            return "aralık dışı"
        return pct(x)
    out.append(row("Eşik (S&P $ reel)", [hcell(r["hurdles"][1.0]) for r in results]))
    out.append(row("  +%15 önde", [hcell(r["hurdles"][1.15]) for r in results]))
    out.append(row("  +%35 önde", [hcell(r["hurdles"][1.35]) for r in results]))
    out.append("")
    out.append(f"* S&P dolar bazında {pct(a.stock_usd_real, 0)} reel varsayımıyla. Karar için eşik satırına bakın.")
    if not a.monthly_income:
        out.append("  Gelir girilmedi: iki tarafın gider farkı kiracının portföyüne yansır,")
        out.append("  bu yüzden alıcı serveti senaryolar arasında az değişir.")
    out.append("")

    # NASIL OKUNUR
    lo_b = a.benchmark - 0.02
    out.append(line(title="NASIL OKUNUR"))
    out.append(f"Eşik < {pct(lo_b, 0)}  → kiracı rahat kazanır")
    out.append(f"Eşik {pct(lo_b, 0)}–{pct(a.benchmark, 0)} → tarihsel ortalamaya yakın, belirsiz")
    out.append(f"Eşik > {pct(a.benchmark, 0)}  → almak mantıklı")
    out.append("")

    # DUYARLILIK
    out.append(line(title="DUYARLILIK (ana senaryo, normal fiyat/kira)"))
    cells = []
    for prn, r in sens:
        x, s = r["hurdles"][1.0]
        cells.append(f"{num(prn)} yıl → {r['verdict']}, eşik {('aralık dışı' if s else pct(x))}")
    for c in cells:
        out.append(c)
    out.append("")

    # VARSAYIMLAR
    r0 = (1 + a.annual_nominal) / (1 + a.infl_now) - 1
    fx_ann = (1 + a.fx_gap) ** (1 / a.hold) - 1
    if a.fx_gap > 0:
        fx_txt = f"TL {pct(a.fx_gap, 0)} güçlü (yılda {pct(fx_ann)})"
    elif a.fx_gap < 0:
        fx_txt = f"TL {pct(-a.fx_gap, 0)} zayıf (yılda {pct(fx_ann)})"
    else:
        fx_txt = "sapma yok"
    rows = [
        ("Kredi faizi", f"%{num(a.mortgage_monthly*100, 2)}/ay (yıllık {pct(a.annual_nominal)})", sources.get("mortgage", "")),
        ("Enflasyon", f"{pct(a.infl_now, 0)} → {pct(a.infl_long, 0)}", sources.get("inflation", "")),
        ("Reel kredi faizi", f"{pct(r0)} → {pct(a.real_normal)}", sources.get("real_normal", "hesaplanan")),
        ("Kur sapması", fx_txt, sources.get("fx", "")),
        ("Kira emsali", f"{tl(a.rent)}/ay", sources.get("rent", "")),
        ("Normal oran", f"{num(a.pr_normal)} yıl, {a.pr_close_years} yılda", sources.get("pr_normal", "")),
        ("Reel büyüme", f"kira/ev/maaş {pct(a.real_growth)}, yıpranma {pct(a.depreciation)}", sources.get("growth", "varsayım")),
        ("Maliyetler", f"alım {pct(a.buy_tx_cost, 0)}, satış {pct(a.sell_tx_cost, 0)}, sahiplik {pct(a.own_cost)}/yıl", sources.get("costs", "")),
    ]
    out.append(line(title="VARSAYIMLAR VE KAYNAKLAR"))
    for k, v, s in rows:
        out.append(f"{k:<17}{v:<40}{('[' + s + ']') if s else '[kaynak yok]'}")
    extra = [k for k in sources if k not in {"mortgage", "inflation", "real_normal", "fx", "rent", "pr_normal", "growth", "costs"}]
    for k in extra:
        out.append(f"{k:<17}{sources[k]}")
    out.append("")

    # UYARILAR
    warns = list(a.warning)
    if len({r["verdict"] for r in results}) > 1:
        flips = ", ".join(f"{scen_label(r['n'])}: {r['verdict']}" for r in results)
        warns.append(f"Karar normalleşme hızına göre değişiyor ({flips}).")
    if len({r['verdict'] for _, r in sens}) > 1:
        warns.append("Karar normal fiyat/kira varsayımına duyarlı; bölge normali dikkatle doğrulanmalı.")
    for r in results:
        if r["res"]["budget_short"]:
            warns.append("Bazı yıllarda bütçe giderleri karşılamıyor; aradaki fark portföyden karşılandı.")
            break
    if a.hold < 5:
        warns.append("5 yıldan önce satış: değer artış kazancı vergisi uygulandı (basitleştirilmiş, tek oran).")
    if not sources:
        warns.append("Hiçbir girdi için kaynak verilmedi; sonuç doğrulanmamış varsayımlara dayanıyor.")
    out.append(line(title="UYARILAR"))
    if warns:
        for w in warns:
            out.append(f"• {w}")
    else:
        out.append("• Yok.")
    out.append("═" * W)
    out.append(f"Model v{VERSION}. Senaryo analizi; tahmin veya kişisel yatırım tavsiyesi değildir.")
    return "\n".join(out)


def main():
    p = argparse.ArgumentParser(description=f"Türkiye Ev Al vs Kirada Kal (v{VERSION})")
    p.add_argument("--price", type=float, required=True, help="Ev fiyatı (TL)")
    p.add_argument("--rent", type=float, required=True, help="Emsal aylık kira (TL)")
    p.add_argument("--mortgage-monthly", type=float, required=True, help="Bankanın aylık nominal faizi, ondalık (0.026 = %%2,6)")
    p.add_argument("--infl-now", type=float, required=True, help="Son açıklanan yıllık TÜFE, ondalık")
    p.add_argument("--infl-long", type=float, required=True, help="Uzun vadeli enflasyon (tahvil piyasasından), ondalık")
    p.add_argument("--pr-normal", type=float, required=True, help="Segmentin normal fiyat/yıllık kira oranı (yıl)")
    p.add_argument("--down-pct", type=float, default=0.50)
    p.add_argument("--term", type=int, default=10, help="Kredi vadesi (yıl)")
    p.add_argument("--hold", type=int, default=10, help="Elde tutma süresi (yıl)")
    p.add_argument("--real-normal", type=float, default=0.02, help="Normal reel konut kredisi faizi")
    p.add_argument("--pr-close-years", type=int, default=7)
    p.add_argument("--real-growth", type=float, default=0.01, help="Kira, ev (uzun vade) ve maaşın reel büyümesi")
    p.add_argument("--depreciation", type=float, default=0.005, help="Bina yıpranması, yıllık reel (eve ve kiraya)")
    p.add_argument("--own-cost", type=float, default=0.01, help="Yıllık sahiplik maliyeti / ev değeri (aidat hariç)")
    p.add_argument("--buy-tx-cost", type=float, default=0.06)
    p.add_argument("--sell-tx-cost", type=float, default=0.04)
    p.add_argument("--refi-alloc-fee", type=float, default=0.005)
    p.add_argument("--cgt-rate", type=float, default=0.20)
    p.add_argument("--fx-gap", type=float, default=0.0, help="TL'nin reel aşırı değerlenmesi (0.07 = %%7 güçlü)")
    p.add_argument("--stock-usd-real", type=float, default=0.05)
    p.add_argument("--benchmark", type=float, default=0.07, help="S&P tarihsel dolar reel getiri referansı")
    p.add_argument("--monthly-income", type=float, default=None)
    p.add_argument("--budget-pct", type=float, default=0.5, help="Gelirin konut+yatırıma ayrılan payı")
    p.add_argument("--title", type=str, default="")
    p.add_argument("--source", action="append", default=[], help="anahtar=kaynak; anahtarlar: mortgage, inflation, real_normal, fx, rent, pr_normal, growth, costs")
    p.add_argument("--warning", action="append", default=[], help="Rapora eklenecek uyarı")
    p.add_argument("--json", action="store_true", help="Raporu değil makine okunur JSON çıktısını bas")
    a = p.parse_args()
    validate(a)
    a.annual_nominal = (1 + a.mortgage_monthly) ** 12 - 1
    sources = dict(s.split("=", 1) for s in a.source)

    results = [run_scenario(a, n, a.pr_normal) for n in SCENARIOS]
    sens = [(prn, run_scenario(a, MAIN_SCENARIO, prn)) for prn in (a.pr_normal - 2, a.pr_normal, a.pr_normal + 2)]

    if a.json:
        def pack(r):
            return {"normalization_year": r["n"], "verdict": r["verdict"], "margin": r["margin"],
                    "buyer_wealth": r["res"]["buyer"], "renter_wealth": r["res"]["renter"],
                    "refi_year": r["refi_year"],
                    "hurdles": {str(k): {"usd_real": v[0], "saturated": v[1]} for k, v in r["hurdles"].items()}}
        print(json.dumps({"version": VERSION, "scenarios": [pack(r) for r in results],
                          "sensitivity_pr_normal": [{"pr_normal": prn, **pack(r)} for prn, r in sens]},
                         ensure_ascii=False, indent=2))
        return
    print(report(a, results, sens, sources))


if __name__ == "__main__":
    main()
