#!/usr/bin/env python3
"""
Türkiye Ev Al vs Kirada Kal Motoru (v3.1)
Python standart kütüphanesi dışında bağımlılık yoktur.

Model özeti (her şey bugünün TL'si ile, yani reel):
- Ev fiyatı: fiyat/kira oranı, faizle aynı sürede hedefine gider, sonra kira ile
  birlikte --real-growth hızında büyür. Hedef = segment oranı (--pr-segment-now,
  benzer evlerin bugünkü oranı) × faiz katsayısı (--pr-cycle, data/pr_cycle.json):
  faiz normalleşirse ~1,33 (2010'lardaki İstanbul oranı / bugün), normalleşmezse 1.
  İlanın segmente göre fazlası (pahalılığı) hiçbir senaryoda geri gelmez. Bina yıpranması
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
import os
import sys

VERSION = "3.1"
SCENARIOS = [2, 5, 8, None]          # normalleşme yılı; None = hiç normalleşmez
MAIN_SCENARIO = 5
REALISTIC_MIN, REALISTIC_MAX = -0.30, 0.40
NEVER_CLOSE = 5                       # faiz hiç normalleşmezse ilanın segment farkı bu sürede kapanır
CYCLE = json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "data", "pr_cycle.json"),
                       encoding="utf-8"))


# ───────────────────────── biçimlendirme yardımcıları ─────────────────────────
LANG = "tr"


def _n(x, d):
    s = f"{x:,.{d}f}"
    if LANG == "tr":
        s = s.replace(",", "§").replace(".", ",").replace("§", ".")
    return s


def tl(x):
    return ("-" if x < 0 else "") + _n(abs(x), 0) + " TL"


def mn(x):
    return _n(x / 1e6, 1) + "M"


def pct(x, d=1):
    v = _n(abs(x) * 100, d)
    v = ("%" + v) if LANG == "tr" else (v + "%")
    return ("-" if x < 0 else "") + v


def num(x, d=1):
    return _n(x, d)


def scen_label(n):
    if LANG == "tr":
        return "hiç" if n is None else f"{n}. yıl"
    return "never" if n is None else f"year {n}"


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


def simulate(a, infl, real, refi_year, s_usd, prp):
    price = a.price
    months_left = a.term * 12
    bal = price * (1 - a.down_pct)
    rate = a.mortgage_monthly
    pmt = annuity(bal, rate, months_left)
    P = 1.0
    house = price
    pr_now = price / (a.rent * 12)
    pr_target, close = prp
    g1 = a.real_growth - math.log(pr_now / pr_target) / close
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
        g = (g1 if y <= close else a.real_growth) - a.depreciation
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


def best_refi(a, infl, real, prp):
    """Alıcının servet farkını (alıcı - kiracı) en çok artıran refinansman yılı."""
    best_y = None
    base = simulate(a, infl, real, None, a.stock_usd_real, prp)
    best_v = base["buyer"] - base["renter"]
    for y in range(2, min(a.term, a.hold) + 1):
        r = simulate(a, infl, real, y, a.stock_usd_real, prp)
        if r["refi"] is None:
            continue
        v = r["buyer"] - r["renter"]
        if v > best_v + 1e-6:
            best_v, best_y = v, y
    return best_y


def hurdle(a, infl, real, refi_year, prp, mult):
    def f(s):
        r = simulate(a, infl, real, refi_year, s, prp)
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


def target(a, n, cycle):
    """Oranın hedefi ve kapanış süresi: faiz normalleşirse segment × katsayı, normalleşmezse segment."""
    if n is None:
        return a.pr_segment_now, NEVER_CLOSE
    return a.pr_segment_now * cycle, max(1, n)


def run_scenario(a, n, cycle):
    prp = target(a, n, cycle)
    infl, real = paths(a, n)
    ry = best_refi(a, infl, real, prp)
    res = simulate(a, infl, real, ry, a.stock_usd_real, prp)
    hs = {m: hurdle(a, infl, real, ry, prp, m) for m in (1.0, 1.15, 1.35)}
    diff = res["buyer"] - res["renter"]
    verdict = "AL" if diff >= 0 else "KİRALA"
    loser = min(res["buyer"], res["renter"])
    margin = abs(diff) / loser if loser > 0 else float("inf")
    return {"n": n, "infl": infl, "real": real, "refi_year": ry, "res": res, "pr_target": prp[0],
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
    if not (3 <= a.pr_segment_now <= 60):
        e.append("--pr-segment-now yıl cinsinden olmalı (benzer evlerin fiyatı / yıllık kirası, ör. 17.0); scripts/segment_ratio.py ile hesaplayın")
    if not (0.5 <= a.pr_cycle <= 3):
        e.append("--pr-cycle 0.5–3 aralığında olmalı (varsayılanı kullanın: data/pr_cycle.json)")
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


TXT = {
    "tr": {
        "title": "EV AL mı, KİRADA KAL mı?", "RENT": "KİRALA", "BUY": "AL", "TIE": "BERABERE",
        "all": lambda n, v: f"SONUÇ: {n} senaryonun {n}'ünde {v}.",
        "mix": lambda n, k, v: f"SONUÇ: {n} senaryonun {k}'ünde {v}; karar normalleşme hızına bağlı.",
        "sat_hi": "Ana senaryoda (5. yıl) kiracının gerçekçi bir getiriyle alıcıyı yakalaması mümkün değil.",
        "sat_lo": "Ana senaryoda (5. yıl) kiracı negatif getiriyle bile önde.",
        "hur1": "Ana senaryoda (5. yıl) kiracının yakalaması için S&P'nin dolar bazında",
        "hur2": lambda h, b: f"yılda {h} reel getirmesi gerekiyor (tarihsel referans ~{b}).",
        "sec_home": "EV VE KREDİ", "price": "Fiyat", "rent": "Kira", "permo": "/ay", "pr": "Fiyat/kira", "yr": "yıl",
        "norm": "Segment oranı", "EXP": "PAHALI", "CHP": "UCUZ", "NRM": "NORMAL", "start": "Başlangıç parası",
        "prem": lambda p, s: f"benzerlerinden {p} {'ucuz' if s == 'UCUZ' else 'pahalı'}" if s != "NORMAL" else "benzerleriyle aynı",
        "pmt": "Aylık taksit", "fixed": lambda m, r: f"(sabit, {m} ay, {r}/ay)", "ratio": "Taksit / gelir",
        "budget": "Konut bütçesi", "budget_v": lambda p: f"gelirin {p}'i",
        "sec_res": lambda h: f"SONUÇ (bugünün parasıyla, {h} yıl)", "r_norm": "Faiz normale dönüş",
        "r_buy": "Alıcı serveti", "r_rent": "Kiracı serveti*", "r_ver": "KARAR", "r_refi": "Refinansman",
        "none": "yok", "r_h": "Eşik (S&P $ reel)", "r_15": "  +%15 önde", "r_35": "  +%35 önde", "out": "aralık dışı",
        "foot": lambda s: f"* S&P dolar bazında {s} reel (tarihsel ortalama) varsayımıyla. Karar için eşik satırına bakın.",
        "foot2": ["  Gelir girilmedi: iki tarafın gider farkı kiracının portföyüne yansır,",
                  "  bu yüzden alıcı serveti senaryolar arasında az değişir."],
        "sec_read": "NASIL OKUNUR", "h": "Eşik", "read_lo": "kiracı rahat kazanır",
        "read_md": "tarihsel ortalamaya yakın, belirsiz", "read_hi": "almak mantıklı",
        "sec_sens": "FAİZ DÜŞÜNCE EV NE KADAR DEĞERLENİR?",
        "sens_sub": "Ana senaryo (5. yıl): faiz normalleşince fiyat/kira oranının kaç katına çıkacağı değiştirildi.",
        "sens": lambda c, p, v, h, used: f"Oran ×{c} ({p} yıl){' (kullanılan)' if used else ''} → {v} · gereken S&P getirisi {h}",
        "sens_ok": "✓ Üç durumda da karar aynı: sonuç bu varsayıma duyarlı değil.",
        "sens_flip": "⚠ Karar bu varsayıma bağlı: faiz düşünce evin ne kadar değerleneceği belirsiz.",
        "sec_ass": "VARSAYIMLAR VE KAYNAKLAR", "nosrc": "[kaynak yok]", "calc": "hesaplanan", "assume": "varsayım",
        "k": ["Kredi faizi", "Enflasyon", "Reel kredi faizi", "Kur sapması", "Kira emsali", "Segment oranı", "Faiz katsayısı", "Reel büyüme", "Maliyetler"],
        "mort": lambda m, y: f"{m}/ay (yıllık {y})", "fx_s": lambda g, y: f"TL {g} güçlü (yılda {y})",
        "fx_w": lambda g, y: f"TL {g} zayıf (yılda {y})", "fx_0": "sapma yok",
        "prn": lambda p: f"{p} yıl (benzer evler: fiyat / yıllık kira)",
        "cyc": lambda c, p: f"×{c}: faiz normalleşirse oran {p} yıla çıkar, normalleşmezse yerinde kalır", "growth": lambda g, d: f"kira/ev/maaş {g}, yıpranma {d}",
        "costs": lambda b, s, o: f"alım {b}, satış {s}, sahiplik {o}/yıl",
        "sec_warn": "UYARILAR", "w_flip": lambda f: f"Karar normalleşme hızına göre değişiyor ({f}).",
        "w_pr": "Karar, faiz düşünce evin ne kadar değerleneceği varsayımına duyarlı (oran ×{lo}–×{hi}).",
        "w_bud": "Bazı yıllarda bütçe giderleri karşılamıyor; aradaki fark portföyden karşılandı.",
        "w_tax": "5 yıldan önce satış: değer artış kazancı vergisi uygulandı (basitleştirilmiş, tek oran).",
        "w_src": "Hiçbir girdi için kaynak verilmedi; sonuç doğrulanmamış varsayımlara dayanıyor.", "w_none": "Yok.",
        "end": "Senaryo analizi; tahmin veya kişisel yatırım tavsiyesi değildir.",
    },
    "en": {
        "title": "BUY or RENT?", "RENT": "RENT", "BUY": "BUY", "TIE": "TIE",
        "all": lambda n, v: f"RESULT: {v} in {n} of {n} scenarios.",
        "mix": lambda n, k, v: f"RESULT: {v} in {k} of {n} scenarios; depends on how fast rates normalize.",
        "sat_hi": "Main scenario (year 5): no realistic return lets the renter catch up with the buyer.",
        "sat_lo": "Main scenario (year 5): the renter is ahead even with negative returns.",
        "hur1": "Main scenario (year 5): to catch up, the renter needs the S&P to return",
        "hur2": lambda h, b: f"{h} real per year in USD (historical reference ~{b}).",
        "sec_home": "HOME AND MORTGAGE", "price": "Price", "rent": "Rent", "permo": "/mo", "pr": "Price/rent", "yr": "yrs",
        "norm": "Segment ratio", "EXP": "EXPENSIVE", "CHP": "CHEAP", "NRM": "FAIR", "start": "Starting money",
        "prem": lambda p, s: f"{p} {'cheaper' if s == 'CHEAP' else 'more expensive'} than similar homes" if s != "FAIR" else "in line with similar homes",
        "pmt": "Monthly payment", "fixed": lambda m, r: f"(fixed, {m} months, {r}/mo)", "ratio": "Payment/income",
        "budget": "Housing budget", "budget_v": lambda p: f"{p} of income",
        "sec_res": lambda h: f"RESULT (today's money, {h} years)", "r_norm": "Rates normalize",
        "r_buy": "Buyer wealth", "r_rent": "Renter wealth*", "r_ver": "VERDICT", "r_refi": "Refinance",
        "none": "none", "r_h": "Hurdle (S&P $ real)", "r_15": "  +15% ahead", "r_35": "  +35% ahead", "out": "out of range",
        "foot": lambda s: f"* Assuming {s} S&P USD real return (historical average). Read the verdict from the hurdle row.",
        "foot2": ["  No income given: the cost difference flows into the renter's portfolio,",
                  "  so buyer wealth barely changes across scenarios."],
        "sec_read": "HOW TO READ", "h": "Hurdle", "read_lo": "renter wins comfortably",
        "read_md": "near the historical average, uncertain", "read_hi": "buying makes sense",
        "sec_sens": "HOW MUCH DO HOMES GAIN WHEN RATES FALL?",
        "sens_sub": "Main scenario (year 5): how much the price/rent ratio rises once rates normalize was varied.",
        "sens": lambda c, p, v, h, used: f"Ratio ×{c} ({p} yrs){' (used)' if used else ''} → {v} · required S&P return {h}",
        "sens_ok": "✓ Same verdict in all three cases: the result is not sensitive to this assumption.",
        "sens_flip": "⚠ The verdict depends on this assumption: how much homes gain when rates fall is uncertain.",
        "sec_ass": "ASSUMPTIONS AND SOURCES", "nosrc": "[no source]", "calc": "calculated", "assume": "assumption",
        "k": ["Mortgage rate", "Inflation", "Real mortgage", "FX gap", "Rent comps", "Segment ratio", "Rate multiplier", "Real growth", "Costs"],
        "mort": lambda m, y: f"{m}/mo (annual {y})", "fx_s": lambda g, y: f"TL {g} strong ({y}/yr)",
        "fx_w": lambda g, y: f"TL {g} weak ({y}/yr)", "fx_0": "no gap",
        "prn": lambda p: f"{p} yrs (similar homes: price / annual rent)",
        "cyc": lambda c, p: f"×{c}: if rates normalize the ratio rises to {p} yrs, otherwise it stays", "growth": lambda g, d: f"rent/home/pay {g}, ageing {d}",
        "costs": lambda b, s, o: f"buy {b}, sell {s}, own {o}/yr",
        "sec_warn": "WARNINGS", "w_flip": lambda f: f"The verdict changes with normalization speed ({f}).",
        "w_pr": "The verdict depends on how much homes gain when rates fall (ratio ×{lo}–×{hi}).",
        "w_bud": "In some years the budget does not cover costs; the shortfall was drawn from the portfolio.",
        "w_tax": "Sale within 5 years: capital gains tax applied (simplified, single rate).",
        "w_src": "No sources were given for any input; the result rests on unverified assumptions.", "w_none": "None.",
        "end": "Scenario analysis; not a forecast or personal investment advice.",
    },
}


def _V(v):
    t = TXT[LANG]
    return t["RENT"] if v == "KİRALA" else t["BUY"]


def warnings_list(a, results, sens, sources):
    t = TXT[LANG]
    warns = list(a.warning)
    if len({r["verdict"] for r in results}) > 1:
        warns.append(t["w_flip"](", ".join(f"{scen_label(r['n'])}: {_V(r['verdict'])}" for r in results)))
    if len({r["verdict"] for _, r in sens}) > 1:
        warns.append(t["w_pr"].format(lo=num(CYCLE["low"], 2), hi=num(CYCLE["high"], 2)))
    if any(r["res"]["budget_short"] for r in results):
        warns.append(t["w_bud"])
    if a.hold < 5:
        warns.append(t["w_tax"])
    if not sources:
        warns.append(t["w_src"])
    return warns


def premium(a, t):
    """İlanın fiyat/kira oranı, segmente göre farkı ve etiketi."""
    pr_now = a.price / (a.rent * 12)
    prem = pr_now / a.pr_segment_now - 1
    status = t["EXP"] if prem > 0.03 else (t["CHP"] if prem < -0.03 else t["NRM"])
    return pr_now, prem, status


def assumption_rows(a, sources):
    t = TXT[LANG]
    r0 = (1 + a.annual_nominal) / (1 + a.infl_now) - 1
    fx_ann = (1 + a.fx_gap) ** (1 / a.hold) - 1
    if a.fx_gap > 0:
        fx_txt = t["fx_s"](pct(a.fx_gap, 0), pct(fx_ann))
    elif a.fx_gap < 0:
        fx_txt = t["fx_w"](pct(-a.fx_gap, 0), pct(fx_ann))
    else:
        fx_txt = t["fx_0"]
    k = t["k"]
    rows = [
        (k[0], t["mort"](pct(a.mortgage_monthly, 2), pct(a.annual_nominal)), sources.get("mortgage", "")),
        (k[1], f"{pct(a.infl_now, 0)} → {pct(a.infl_long, 0)}", sources.get("inflation", "")),
        (k[2], f"{pct(r0)} → {pct(a.real_normal)}", sources.get("real_normal", t["calc"])),
        (k[3], fx_txt, sources.get("fx", "")),
        (k[4], f"{tl(a.rent)}{t['permo']}", sources.get("rent", "")),
        (k[5], t["prn"](num(a.pr_segment_now)), sources.get("pr_segment", "")),
        (k[6], t["cyc"](num(a.pr_cycle, 2), num(a.pr_segment_now * a.pr_cycle)), sources.get("pr_cycle", a.cycle_src)),
        (k[7], t["growth"](pct(a.real_growth), pct(a.depreciation)), sources.get("growth", t["assume"])),
        (k[8], t["costs"](pct(a.buy_tx_cost, 0), pct(a.sell_tx_cost, 0), pct(a.own_cost)), sources.get("costs", "")),
    ]
    known = {"mortgage", "inflation", "real_normal", "fx", "rent", "pr_segment", "pr_cycle", "growth", "costs"}
    for kk in sources:
        if kk not in known:
            rows.append((kk, sources[kk], ""))
    return rows


def report(a, results, sens, sources):
    t = TXT[LANG]
    V = lambda v: t["RENT"] if v == "KİRALA" else t["BUY"]
    main = next(r for r in results if r["n"] == MAIN_SCENARIO)
    out = ["═" * W, t["title"] + (f" — {a.title}" if a.title else ""), "═" * W, ""]

    n = len(results)
    n_rent = sum(1 for r in results if r["verdict"] == "KİRALA")
    n_buy = n - n_rent
    if n_rent == n or n_buy == n:
        out.append(t["all"](n, V(results[0]["verdict"])))
    else:
        out.append(t["mix"](n, max(n_rent, n_buy), t["RENT"] if n_rent >= n_buy else t["BUY"]))
    h, sat = main["hurdles"][1.0]
    if sat and h >= REALISTIC_MAX:
        out.append(t["sat_hi"])
    elif sat:
        out.append(t["sat_lo"])
    else:
        out.append(t["hur1"])
        out.append(t["hur2"](pct(h), pct(a.benchmark, 0)))
    out.append("")

    pr_now, prem, status = premium(a, t)
    pmt = annuity(a.price * (1 - a.down_pct), a.mortgage_monthly, a.term * 12)
    upfront = a.price * (a.down_pct + a.buy_tx_cost)
    out.append(line(title=t["sec_home"]))
    out.append(f"{t['price']:<17}{tl(a.price):<17}{t['rent']:<16}{tl(a.rent)}{t['permo']}")
    out.append(f"{t['pr']:<17}{(num(pr_now) + ' ' + t['yr']):<17}{t['norm']:<16}{num(a.pr_segment_now)} {t['yr']} → {t['prem'](pct(abs(prem), 0), status)}")
    out.append(f"{t['start']:<17}{tl(upfront):<17}{t['pmt']:<16}{tl(pmt)}")
    out.append(f"{'':<50}{t['fixed'](a.term * 12, pct(a.mortgage_monthly, 2))}")
    if a.monthly_income:
        out.append(f"{t['ratio']:<17}{pct(pmt / a.monthly_income, 0):<17}{t['budget']:<16}{t['budget_v'](pct(a.budget_pct, 0))}")
    out.append("")

    out.append(line(title=t["sec_res"](a.hold)))
    c0, cw = 22, 13

    def row(label, cells):
        return f"{label:<{c0}}" + "".join(f"{c:<{cw}}" for c in cells)

    def hcell(hs):
        return t["out"] if hs[1] else pct(hs[0])

    out.append(row(t["r_norm"], [scen_label(r["n"]) for r in results]))
    out.append(row(t["r_buy"], [mn(r["res"]["buyer"]) for r in results]))
    out.append(row(t["r_rent"], [mn(r["res"]["renter"]) for r in results]))
    out.append(row(t["r_ver"], [(t["TIE"] if r["margin"] < 0.01 else f"{V(r['verdict'])} +{pct(r['margin'], 0)}") for r in results]))
    out.append(row(t["r_refi"], [(scen_label(r["refi_year"]) if r["refi_year"] else t["none"]) for r in results]))
    out.append(row(t["r_h"], [hcell(r["hurdles"][1.0]) for r in results]))
    out.append(row(t["r_15"], [hcell(r["hurdles"][1.15]) for r in results]))
    out.append(row(t["r_35"], [hcell(r["hurdles"][1.35]) for r in results]))
    out.append("")
    out.append(t["foot"](pct(a.stock_usd_real, 0)))
    if not a.monthly_income:
        out.extend(t["foot2"])
    out.append("")

    out.append(line(title=t["sec_sens"]))
    out.append(t["sens_sub"])
    for c, r in sens:
        x, s_ = r["hurdles"][1.0]
        out.append("  " + t["sens"](num(c, 2), num(r["pr_target"]), V(r["verdict"]), t["out"] if s_ else pct(x), abs(c - a.pr_cycle) < 1e-9))
    out.append(t["sens_ok"] if len({r["verdict"] for _, r in sens}) == 1 else t["sens_flip"])
    out.append("")

    rows = assumption_rows(a, sources)
    out.append(line(title=t["sec_ass"]))
    for kk, v, s_ in rows:
        out.append(f"{kk:<17}{v:<{max(40, len(v) + 2)}}{('[' + s_ + ']') if s_ else t['nosrc']}")
    out.append("")

    warns = warnings_list(a, results, sens, sources)
    out.append(line(title=t["sec_warn"]))
    out.extend(f"• {w}" for w in warns) if warns else out.append(f"• {t['w_none']}")
    out.append("═" * W)
    out.append(f"Model v{VERSION}. {t['end']}")
    return "\n".join(out)


HTML_CSS = """
:root{--ink:#101828;--muted:#667085;--line:#eaecf0;--blue:#175cd3}
*{box-sizing:border-box}
body{font-family:system-ui,-apple-system,"Segoe UI",sans-serif;background:linear-gradient(180deg,#eef4ff 0,#f5f7fa 260px);margin:0;padding:20px;color:var(--ink)}
.card{max-width:1080px;margin:auto;background:#fff;padding:26px;border-radius:18px;box-shadow:0 8px 30px #1018281a}
h2{margin:0 0 4px;font-size:24px}.sub{color:var(--muted);margin:0;font-size:14px}
.top{display:flex;justify-content:space-between;align-items:flex-start;gap:12px;margin-bottom:18px}
.lang{display:inline-flex;border:1px solid #d0d5dd;border-radius:9px;overflow:hidden;flex-shrink:0}
.lang button{border:0;background:#fff;padding:8px 12px;font-weight:700;font-size:13px;cursor:pointer;color:var(--muted)}
.lang button.on{background:var(--ink);color:#fff}
.grid{display:grid;grid-template-columns:330px 1fr;gap:24px}.grid>div{min-width:0}
.panel{border:1px solid #e4e7ec;border-radius:12px;background:#fff;box-shadow:0 1px 2px #1018280d;margin-bottom:14px}
.ph{display:flex;justify-content:space-between;gap:8px;align-items:center;padding:12px 16px;border-bottom:1px solid #eaecf0}
.ph span{font-size:12px;font-weight:700;color:var(--muted);text-transform:uppercase;letter-spacing:.05em}
.ph em{font-style:normal;font-size:12px;color:var(--muted);text-align:right}
.sum{padding:16px}.sumtop{display:flex;align-items:center;gap:12px;flex-wrap:wrap}
.sumtop h3{margin:0;font-size:26px}
.chip{display:inline-flex;align-items:center;gap:6px;padding:4px 10px;border-radius:999px;font-size:13px;font-weight:700;white-space:nowrap}
.chip i{width:7px;height:7px;border-radius:50%;display:inline-block}
.chip.rent{background:#ecfdf3;color:#067647}.chip.rent i{background:#17b26a}
.chip.buy{background:#fff4ed;color:#b93815}.chip.buy i{background:#ef6820}
.chip.mix{background:#f2f4f7;color:#344054}.chip.mix i{background:#667085}
.sumsub{margin:6px 0 0;color:#475467;font-size:14px;line-height:1.5}
.kpis{display:grid;grid-template-columns:repeat(4,1fr);border-top:1px solid #eaecf0}
.kpi{padding:14px 16px;border-right:1px solid #eaecf0}.kpi:last-child{border-right:0}
.kpi small{display:block;font-size:12px;color:var(--muted);font-weight:600}
.kpi b{display:block;font-size:22px;font-weight:700;margin-top:6px;font-variant-numeric:tabular-nums}
.kpi .d{font-size:12px;font-weight:600;margin-top:2px;color:var(--muted)}
.pos{color:#067647!important}.neg{color:#b93815!important}
table.ft{width:100%;border-collapse:collapse;font-variant-numeric:tabular-nums}
table.ft th{font-size:11px;font-weight:700;color:var(--muted);text-transform:uppercase;letter-spacing:.04em;text-align:right;padding:10px;background:#f9fafb;border-bottom:1px solid #eaecf0;white-space:nowrap}
table.ft td{padding:11px 10px;border-bottom:1px solid #f2f4f7;text-align:right;font-size:14px;font-weight:600;white-space:nowrap}
table.ft th:first-child,table.ft td:first-child{text-align:left;padding-left:16px}
table.ft td:first-child{color:#475467;font-weight:500}
table.ft tr:last-child td{border-bottom:0}
table.ft .m{background:#f5f8ff}table.ft th.m{color:var(--blue)}
table.ft th .tagm{display:inline-block;margin-left:6px;padding:1px 6px;border-radius:4px;background:#eff4ff;color:var(--blue);font-size:10px}
table.ft .chip{padding:3px 8px;font-size:12px;gap:5px}
table.ft tr.sub td{font-size:13px;color:#667085;font-weight:500}
.scroll{overflow-x:auto}
.kv{padding:6px 16px 12px}.kv div{padding:9px 0;border-bottom:1px solid #f2f4f7}.kv div:last-child{border-bottom:0}
.kv small{display:block;font-size:12px;color:var(--muted);font-weight:600}
.kv b{display:block;font-size:14px;margin-top:2px;font-variant-numeric:tabular-nums}
.kv i{display:block;font-style:normal;font-size:11.5px;color:#475467;margin-top:2px}
.kv i.no{color:#b93815}
.list{margin:0;padding:12px 16px 12px 32px;font-size:13px;color:#344054;line-height:1.55}
.list.ok{color:var(--muted)}
.list li.u{font-weight:700}
.sx{margin:12px 16px 0;font-size:12.5px;color:var(--muted)}
.sv{margin:0 16px 12px;font-size:13px;font-weight:700}
.foot{font-size:12px;color:var(--muted);line-height:1.55;border-top:1px solid #eee;padding-top:12px;margin-top:4px}
@media(max-width:760px){.grid{grid-template-columns:1fr}.kpis{grid-template-columns:1fr 1fr}.kpi:nth-child(2){border-right:0}.kpi:nth-child(-n+2){border-bottom:1px solid #eaecf0}}
"""

HTXT = {
    "tr": {"page": "Ev Al vs Kirada Kal — Rapor", "h": "🏠 Ev Almak mı, Kirada Kalıp Yatırım mı?",
           "sub": "Tüm tutarlar bugünün TL'siyle (enflasyondan arındırılmış).", "sum": "Sonuç",
           "sumr": "Ana senaryo · faiz 5. yılda normale döner", "gap": "Servet farkı", "today": "bugünün TL'siyle",
           "ahead_b": lambda d: f"Alıcı {d} önde", "ahead_r": lambda d: f"Kiracı {d} önde",
           "fixed": lambda m: f"sabit, {m} ay", "tbl": "Senaryolar", "tblr": "Faizin normale dönüş hızına göre",
           "col": "Normale dönüş", "main": "ANA", "hz": "Eşik getiri", "inp": "Ev ve kredi",
           "ass": "Varsayımlar ve kaynaklar", "sens": "Faiz düşünce ev ne kadar değerlenir?", "sensr": "Oran katsayısı · ana senaryo",
           "warn": "Uyarılar"},
    "en": {"page": "Buy vs Rent in Türkiye — Report", "h": "🏠 Buy a Home or Rent and Invest?",
           "sub": "All amounts in today's TL (inflation-adjusted).", "sum": "Result",
           "sumr": "Main scenario · rates normalize in year 5", "gap": "Wealth gap", "today": "in today's TL",
           "ahead_b": lambda d: f"Buyer ahead by {d}", "ahead_r": lambda d: f"Renter ahead by {d}",
           "fixed": lambda m: f"fixed, {m} months", "tbl": "Scenarios", "tblr": "By how fast rates normalize",
           "col": "Normalizes", "main": "MAIN", "hz": "Hurdle return", "inp": "Home and mortgage",
           "ass": "Assumptions and sources", "sens": "How much do homes gain when rates fall?", "sensr": "Ratio multiplier · main scenario",
           "warn": "Warnings"},
}


def _html_card(a, results, sens, sources):
    from html import escape as E
    t, h = TXT[LANG], HTXT[LANG]
    main = next(r for r in results if r["n"] == MAIN_SCENARIO)
    n = len(results)
    n_rent = sum(1 for r in results if r["verdict"] == "KİRALA")
    n_buy = n - n_rent
    if n_rent == n or n_buy == n:
        chip_cls = "rent" if n_rent == n else "buy"
        chip_txt = t["all"](n, _V(results[0]["verdict"])).split(": ", 1)[1].rstrip(".")
    else:
        chip_cls = "mix"
        chip_txt = t["mix"](n, max(n_rent, n_buy), t["RENT"] if n_rent >= n_buy else t["BUY"]).split(": ", 1)[1].rstrip(".")
    hz, sat = main["hurdles"][1.0]
    if sat and hz >= REALISTIC_MAX:
        sent = t["sat_hi"]
    elif sat:
        sent = t["sat_lo"]
    else:
        sent = t["hur1"] + " " + t["hur2"](pct(hz), pct(a.benchmark, 0))
    d = main["res"]["buyer"] - main["res"]["renter"]
    big = t["TIE"] if main["margin"] < 0.01 else _V(main["verdict"])
    ahead = h["ahead_b"](pct(main["margin"], 0)) if d >= 0 else h["ahead_r"](pct(main["margin"], 0))
    pmt = annuity(a.price * (1 - a.down_pct), a.mortgage_monthly, a.term * 12)

    def vchip(r):
        if r["margin"] < 0.01:
            return f"<span class='chip mix'><i></i>{t['TIE']}</span>"
        c = "buy" if r["verdict"] == "AL" else "rent"
        return f"<span class='chip {c}'><i></i>{_V(r['verdict'])} +{pct(r['margin'], 0)}</span>"

    def hc(x):
        return t["out"] if x[1] else pct(x[0])

    def trow(label, f, cls="", rc=""):
        cells = "".join(f"<td class='{(cls(r) if callable(cls) else cls)}{' m' if r['n'] == MAIN_SCENARIO else ''}'>{f(r)}</td>" for r in results)
        return f"<tr class='{rc}'><td>{E(label)}</td>{cells}</tr>"

    head = "".join(f"<th class='{'m' if r['n'] == MAIN_SCENARIO else ''}'>{E(scen_label(r['n']))}"
                   + (f"<span class='tagm'>{h['main']}</span>" if r['n'] == MAIN_SCENARIO else "") + "</th>" for r in results)
    table = (f"<thead><tr><th>{h['col']}</th>{head}</tr></thead><tbody>"
             + trow(t["r_ver"].title() if LANG == "en" else "Karar", vchip)
             + trow(t["r_buy"], lambda r: mn(r["res"]["buyer"]), lambda r: "pos" if r["res"]["buyer"] >= r["res"]["renter"] else "")
             + trow(t["r_rent"].rstrip("*"), lambda r: mn(r["res"]["renter"]), lambda r: "pos" if r["res"]["renter"] > r["res"]["buyer"] else "")
             + trow(h["hz"], lambda r: hc(r["hurdles"][1.0]))
             + trow(t["r_15"].strip(), lambda r: hc(r["hurdles"][1.15]), "", "sub")
             + trow(t["r_35"].strip(), lambda r: hc(r["hurdles"][1.35]), "", "sub")
             + trow(t["r_refi"], lambda r: E(scen_label(r["refi_year"])) if r["refi_year"] else t["none"], "", "sub")
             + "</tbody>")

    pr_now, prem, status = premium(a, t)
    home = [(t["price"], tl(a.price), ""), (t["rent"], tl(a.rent) + t["permo"], ""),
            (t["pr"], f"{num(pr_now)} {t['yr']}", f"{t['norm']} {num(a.pr_segment_now)} {t['yr']} → {t['prem'](pct(abs(prem), 0), status)}"),
            (t["start"], tl(a.price * (a.down_pct + a.buy_tx_cost)), "")]
    kv_home = "".join(f"<div><small>{E(k)}</small><b>{E(v)}</b>{f'<i>{E(x)}</i>' if x else ''}</div>" for k, v, x in home)
    kv_ass = "".join(f"<div><small>{E(k)}</small><b>{E(v)}</b><i class='{'' if s_ else 'no'}'>{E(s_) if s_ else E(t['nosrc'].strip('[]'))}</i></div>"
                     for k, v, s_ in assumption_rows(a, sources))
    sens_rows = "".join(
        f"<li{' class=\'u\'' if abs(c - a.pr_cycle) < 1e-9 else ''}>{E(t['sens'](num(c, 2), num(r['pr_target']), _V(r['verdict']), t['out'] if r['hurdles'][1.0][1] else pct(r['hurdles'][1.0][0]), abs(c - a.pr_cycle) < 1e-9))}</li>"
        for c, r in sens)
    same = len({r["verdict"] for _, r in sens}) == 1
    sens_html = (f"<p class='sx'>{E(t['sens_sub'])}</p><ul class='list'>{sens_rows}</ul>"
                 f"<p class='sv {'pos' if same else 'neg'}'>{E(t['sens_ok'] if same else t['sens_flip'])}</p>")
    warns = warnings_list(a, results, sens, sources)
    warn_html = (f"<ul class='list'>" + "".join(f"<li>{E(w)}</li>" for w in warns) + "</ul>") if warns else f"<ul class='list ok'><li>{t['w_none']}</li></ul>"
    title = E(a.title) if a.title else ""
    stock_note = E(t["foot"](pct(a.stock_usd_real, 0)).lstrip("* "))

    return f"""<div class="card lv" data-lang="{LANG}" data-title="{E(h['page'])}">
<div class="top"><div><h2>{h['h']}</h2><p class="sub">{(title + ' · ') if title else ''}{h['sub']}</p></div>
<div class="lang"><button data-set="tr">TR</button><button data-set="en">EN</button></div></div>
<div class="grid">
<div>
 <div class="panel"><div class="ph"><span>{h['inp']}</span></div><div class="kv">{kv_home}</div></div>
 <div class="panel"><div class="ph"><span>{h['ass']}</span></div><div class="kv">{kv_ass}</div></div>
</div>
<div>
 <div class="panel"><div class="ph"><span>{h['sum']}</span><em>{h['sumr']}</em></div>
  <div class="sum"><div class="sumtop"><h3>{big}</h3><span class="chip {chip_cls}"><i></i>{E(chip_txt)}</span></div><p class="sumsub">{E(sent)}</p></div>
  <div class="kpis">
   <div class="kpi"><small>{h['gap']}</small><b>{mn(abs(d))}</b><div class="d {'neg' if d >= 0 else 'pos'}">{E(ahead)}</div></div>
   <div class="kpi"><small>{t['r_buy']}</small><b>{mn(main['res']['buyer'])}</b><div class="d">{h['today']}</div></div>
   <div class="kpi"><small>{t['r_rent'].rstrip('*')}</small><b>{mn(main['res']['renter'])}</b><div class="d">{h['today']}</div></div>
   <div class="kpi"><small>{t['pmt']}</small><b>{tl(pmt)}</b><div class="d">{h['fixed'](a.term * 12)}</div></div>
  </div></div>
 <div class="panel"><div class="ph"><span>{h['tbl']}</span><em>{h['today']} · {h['tblr']}</em></div><div class="scroll"><table class="ft">{table}</table></div></div>
 <div class="panel"><div class="ph"><span>{h['sens']}</span><em>{h['sensr']}</em></div>{sens_html}</div>
 <div class="panel"><div class="ph"><span>{h['warn']}</span></div>{warn_html}</div>
</div>
</div>
<div class="foot">{stock_note} Model v{VERSION}. {E(t['end'])}</div>
</div>
"""


def html_report(a, results, sens, sources):
    global LANG
    first = LANG
    cards = []
    for lg in (first, "en" if first == "tr" else "tr"):
        LANG = lg
        cards.append(_html_card(a, results, sens, sources))
    LANG = first
    js = """<script>
(function(){var d=document.documentElement.getAttribute('data-default'),l=d;
try{var s=localStorage.getItem('bvr_lang');if(s==='tr'||s==='en')l=s}catch(e){}
function show(x){document.querySelectorAll('.lv').forEach(function(c){var on=c.getAttribute('data-lang')===x;c.style.display=on?'':'none';
 if(on)document.title=c.getAttribute('data-title');c.querySelectorAll('.lang button').forEach(function(b){b.className=b.getAttribute('data-set')===x?'on':''})});
 document.documentElement.lang=x;try{localStorage.setItem('bvr_lang',x)}catch(e){}}
document.querySelectorAll('.lang button').forEach(function(b){b.onclick=function(){show(b.getAttribute('data-set'))}});show(l)})();
</script>"""
    return (f'<!doctype html>\n<html lang="{first}" data-default="{first}"><head><meta charset="utf-8">'
            f'<meta name="viewport" content="width=device-width,initial-scale=1"><title>{HTXT[first]["page"]}</title>'
            f'<style>{HTML_CSS}</style></head>\n<body>\n' + "\n".join(cards) + js + "\n</body></html>\n")


def main():
    p = argparse.ArgumentParser(description=f"Türkiye Ev Al vs Kirada Kal (v{VERSION})")
    p.add_argument("--price", type=float, required=True, help="Ev fiyatı (TL)")
    p.add_argument("--rent", type=float, required=True, help="Emsal aylık kira (TL)")
    p.add_argument("--mortgage-monthly", type=float, required=True, help="Bankanın aylık nominal faizi, ondalık (0.026 = %%2,6)")
    p.add_argument("--infl-now", type=float, required=True, help="Son açıklanan yıllık TÜFE, ondalık")
    p.add_argument("--infl-long", type=float, required=True, help="Uzun vadeli enflasyon (tahvil piyasasından), ondalık")
    p.add_argument("--pr-segment-now", type=float, required=True, help="Benzer evlerin bugünkü fiyat / yıllık kira oranı (yıl); scripts/segment_ratio.py verir")
    p.add_argument("--pr-cycle", type=float, default=CYCLE["default"], help="Faiz normalleşirse oranın kaç katına çıkacağı (varsayılan data/pr_cycle.json)")
    p.add_argument("--down-pct", type=float, default=0.50)
    p.add_argument("--term", type=int, default=10, help="Kredi vadesi (yıl)")
    p.add_argument("--hold", type=int, default=10, help="Elde tutma süresi (yıl)")
    p.add_argument("--real-normal", type=float, default=0.02, help="Normal reel konut kredisi faizi")
    p.add_argument("--real-growth", type=float, default=0.01, help="Kira, ev (uzun vade) ve maaşın reel büyümesi")
    p.add_argument("--depreciation", type=float, default=0.005, help="Bina yıpranması, yıllık reel (eve ve kiraya)")
    p.add_argument("--own-cost", type=float, default=0.01, help="Yıllık sahiplik maliyeti / ev değeri (aidat hariç)")
    p.add_argument("--buy-tx-cost", type=float, default=0.06)
    p.add_argument("--sell-tx-cost", type=float, default=0.04)
    p.add_argument("--refi-alloc-fee", type=float, default=0.005)
    p.add_argument("--cgt-rate", type=float, default=0.20)
    p.add_argument("--fx-gap", type=float, default=0.0, help="TL'nin reel aşırı değerlenmesi (0.07 = %%7 güçlü)")
    p.add_argument("--stock-usd-real", type=float, default=0.07, help="Servet satırları için S&P dolar reel getirisi (varsayılan: tarihsel ortalama ~%%7)")
    p.add_argument("--benchmark", type=float, default=0.07, help="S&P tarihsel dolar reel getiri referansı")
    p.add_argument("--monthly-income", type=float, default=None)
    p.add_argument("--budget-pct", type=float, default=0.5, help="Gelirin konut+yatırıma ayrılan payı")
    p.add_argument("--title", type=str, default="")
    p.add_argument("--source", action="append", default=[], help="anahtar=kaynak; anahtarlar: mortgage, inflation, real_normal, fx, rent, pr_segment, pr_cycle, growth, costs")
    p.add_argument("--warning", action="append", default=[], help="Rapora eklenecek uyarı")
    p.add_argument("--lang", choices=["tr", "en"], default="tr", help="Rapor dili / report language")
    p.add_argument("--html", type=str, default=None, help="Ayrıca bu yola görsel HTML rapor yaz / also write a visual HTML report")
    p.add_argument("--json", action="store_true", help="Raporu değil makine okunur JSON çıktısını bas")
    a = p.parse_args()
    global LANG
    LANG = a.lang
    validate(a)
    a.cycle_src = "İGD İstanbul kira çarpanı 1988–2026: 2010–2019 ort. / 2026 (data/pr_cycle.json)"
    a.annual_nominal = (1 + a.mortgage_monthly) ** 12 - 1
    sources = dict(s.split("=", 1) for s in a.source)

    results = [run_scenario(a, n, a.pr_cycle) for n in SCENARIOS]
    cycles = sorted({CYCLE["low"], a.pr_cycle, CYCLE["high"]})
    sens = [(c, run_scenario(a, MAIN_SCENARIO, c)) for c in cycles]

    if a.json:
        def pack(r):
            return {"normalization_year": r["n"], "verdict": r["verdict"], "margin": r["margin"],
                    "buyer_wealth": r["res"]["buyer"], "renter_wealth": r["res"]["renter"],
                    "refi_year": r["refi_year"], "pr_target": r["pr_target"],
                    "hurdles": {str(k): {"usd_real": v[0], "saturated": v[1]} for k, v in r["hurdles"].items()}}
        pr_now, prem, _ = premium(a, TXT[LANG])
        print(json.dumps({"version": VERSION, "pr_now": pr_now, "pr_segment_now": a.pr_segment_now,
                          "listing_premium": prem, "pr_cycle": a.pr_cycle,
                          "scenarios": [pack(r) for r in results],
                          "sensitivity_pr_cycle": [{"pr_cycle": c, **pack(r)} for c, r in sens]},
                         ensure_ascii=False, indent=2))
        return
    print(report(a, results, sens, sources))
    if a.html:
        with open(a.html, "w", encoding="utf-8") as fh:
            fh.write(html_report(a, results, sens, sources))
        print(f"\nHTML: {a.html}")


if __name__ == "__main__":
    main()
