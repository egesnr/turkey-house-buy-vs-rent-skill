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
        "norm": "Bölge normali", "EXP": "PAHALI", "CHP": "UCUZ", "NRM": "NORMAL", "start": "Başlangıç parası",
        "pmt": "Aylık taksit", "fixed": lambda m, r: f"(sabit, {m} ay, {r}/ay)", "ratio": "Taksit / gelir",
        "budget": "Konut bütçesi", "budget_v": lambda p: f"gelirin {p}'i",
        "sec_res": lambda h: f"SONUÇ (bugünün parasıyla, {h} yıl)", "r_norm": "Faiz normale dönüş",
        "r_buy": "Alıcı serveti", "r_rent": "Kiracı serveti*", "r_ver": "KARAR", "r_refi": "Refinansman",
        "none": "yok", "r_h": "Eşik (S&P $ reel)", "r_15": "  +%15 önde", "r_35": "  +%35 önde", "out": "aralık dışı",
        "foot": lambda s: f"* S&P dolar bazında {s} reel varsayımıyla. Karar için eşik satırına bakın.",
        "foot2": ["  Gelir girilmedi: iki tarafın gider farkı kiracının portföyüne yansır,",
                  "  bu yüzden alıcı serveti senaryolar arasında az değişir."],
        "sec_read": "NASIL OKUNUR", "h": "Eşik", "read_lo": "kiracı rahat kazanır",
        "read_md": "tarihsel ortalamaya yakın, belirsiz", "read_hi": "almak mantıklı",
        "sec_sens": "DUYARLILIK (ana senaryo, normal fiyat/kira)", "sens": lambda p, v, h: f"{p} yıl → {v}, eşik {h}",
        "sec_ass": "VARSAYIMLAR VE KAYNAKLAR", "nosrc": "[kaynak yok]", "calc": "hesaplanan", "assume": "varsayım",
        "k": ["Kredi faizi", "Enflasyon", "Reel kredi faizi", "Kur sapması", "Kira emsali", "Normal oran", "Reel büyüme", "Maliyetler"],
        "mort": lambda m, y: f"{m}/ay (yıllık {y})", "fx_s": lambda g, y: f"TL {g} güçlü (yılda {y})",
        "fx_w": lambda g, y: f"TL {g} zayıf (yılda {y})", "fx_0": "sapma yok",
        "prn": lambda p, y: f"{p} yıl, {y} yılda", "growth": lambda g, d: f"kira/ev/maaş {g}, yıpranma {d}",
        "costs": lambda b, s, o: f"alım {b}, satış {s}, sahiplik {o}/yıl",
        "sec_warn": "UYARILAR", "w_flip": lambda f: f"Karar normalleşme hızına göre değişiyor ({f}).",
        "w_pr": "Karar normal fiyat/kira varsayımına duyarlı; bölge normali dikkatle doğrulanmalı.",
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
        "norm": "District norm", "EXP": "EXPENSIVE", "CHP": "CHEAP", "NRM": "FAIR", "start": "Starting money",
        "pmt": "Monthly payment", "fixed": lambda m, r: f"(fixed, {m} months, {r}/mo)", "ratio": "Payment/income",
        "budget": "Housing budget", "budget_v": lambda p: f"{p} of income",
        "sec_res": lambda h: f"RESULT (today's money, {h} years)", "r_norm": "Rates normalize",
        "r_buy": "Buyer wealth", "r_rent": "Renter wealth*", "r_ver": "VERDICT", "r_refi": "Refinance",
        "none": "none", "r_h": "Hurdle (S&P $ real)", "r_15": "  +15% ahead", "r_35": "  +35% ahead", "out": "out of range",
        "foot": lambda s: f"* Assuming {s} S&P USD real return. Read the verdict from the hurdle row.",
        "foot2": ["  No income given: the cost difference flows into the renter's portfolio,",
                  "  so buyer wealth barely changes across scenarios."],
        "sec_read": "HOW TO READ", "h": "Hurdle", "read_lo": "renter wins comfortably",
        "read_md": "near the historical average, uncertain", "read_hi": "buying makes sense",
        "sec_sens": "SENSITIVITY (main scenario, normal price/rent)", "sens": lambda p, v, h: f"{p} yrs → {v}, hurdle {h}",
        "sec_ass": "ASSUMPTIONS AND SOURCES", "nosrc": "[no source]", "calc": "calculated", "assume": "assumption",
        "k": ["Mortgage rate", "Inflation", "Real mortgage", "FX gap", "Rent comps", "Normal ratio", "Real growth", "Costs"],
        "mort": lambda m, y: f"{m}/mo (annual {y})", "fx_s": lambda g, y: f"TL {g} strong ({y}/yr)",
        "fx_w": lambda g, y: f"TL {g} weak ({y}/yr)", "fx_0": "no gap",
        "prn": lambda p, y: f"{p} yrs, over {y} yrs", "growth": lambda g, d: f"rent/home/pay {g}, ageing {d}",
        "costs": lambda b, s, o: f"buy {b}, sell {s}, own {o}/yr",
        "sec_warn": "WARNINGS", "w_flip": lambda f: f"The verdict changes with normalization speed ({f}).",
        "w_pr": "The verdict is sensitive to the normal price/rent ratio; verify the district norm carefully.",
        "w_bud": "In some years the budget does not cover costs; the shortfall was drawn from the portfolio.",
        "w_tax": "Sale within 5 years: capital gains tax applied (simplified, single rate).",
        "w_src": "No sources were given for any input; the result rests on unverified assumptions.", "w_none": "None.",
        "end": "Scenario analysis; not a forecast or personal investment advice.",
    },
}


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

    pr_now = a.price / (a.rent * 12)
    status = t["EXP"] if pr_now > a.pr_normal * 1.03 else (t["CHP"] if pr_now < a.pr_normal * 0.97 else t["NRM"])
    pmt = annuity(a.price * (1 - a.down_pct), a.mortgage_monthly, a.term * 12)
    upfront = a.price * (a.down_pct + a.buy_tx_cost)
    out.append(line(title=t["sec_home"]))
    out.append(f"{t['price']:<17}{tl(a.price):<17}{t['rent']:<16}{tl(a.rent)}{t['permo']}")
    out.append(f"{t['pr']:<17}{(num(pr_now) + ' ' + t['yr']):<17}{t['norm']:<16}{num(a.pr_normal)} {t['yr']} → {status}")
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
    for prn, r in sens:
        x, s_ = r["hurdles"][1.0]
        out.append(t["sens"](num(prn), V(r["verdict"]), t["out"] if s_ else pct(x)))
    out.append("")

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
        (k[5], t["prn"](num(a.pr_normal), a.pr_close_years), sources.get("pr_normal", "")),
        (k[6], t["growth"](pct(a.real_growth), pct(a.depreciation)), sources.get("growth", t["assume"])),
        (k[7], t["costs"](pct(a.buy_tx_cost, 0), pct(a.sell_tx_cost, 0), pct(a.own_cost)), sources.get("costs", "")),
    ]
    out.append(line(title=t["sec_ass"]))
    for kk, v, s_ in rows:
        out.append(f"{kk:<17}{v:<40}{('[' + s_ + ']') if s_ else t['nosrc']}")
    known = {"mortgage", "inflation", "real_normal", "fx", "rent", "pr_normal", "growth", "costs"}
    for kk in sources:
        if kk not in known:
            out.append(f"{kk:<17}{sources[kk]}")
    out.append("")

    warns = list(a.warning)
    if len({r["verdict"] for r in results}) > 1:
        warns.append(t["w_flip"](", ".join(f"{scen_label(r['n'])}: {V(r['verdict'])}" for r in results)))
    if len({r["verdict"] for _, r in sens}) > 1:
        warns.append(t["w_pr"])
    if any(r["res"]["budget_short"] for r in results):
        warns.append(t["w_bud"])
    if a.hold < 5:
        warns.append(t["w_tax"])
    if not sources:
        warns.append(t["w_src"])
    out.append(line(title=t["sec_warn"]))
    out.extend(f"• {w}" for w in warns) if warns else out.append(f"• {t['w_none']}")
    out.append("═" * W)
    out.append(f"Model v{VERSION}. {t['end']}")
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
    p.add_argument("--lang", choices=["tr", "en"], default="tr", help="Rapor dili / report language")
    p.add_argument("--json", action="store_true", help="Raporu değil makine okunur JSON çıktısını bas")
    a = p.parse_args()
    global LANG
    LANG = a.lang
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
