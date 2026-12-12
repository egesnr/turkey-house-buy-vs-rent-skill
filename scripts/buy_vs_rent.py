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

Bu script girdiyi doğrular ve ÇIKTIYI KENDİSİ biçimlendirir: varsayılan çıktı sohbete aynen
yazılacak kısa mesajdır; --html etkileşimli raporu, --full uzun metin raporunu verir. Yeniden yazmayın.
Hatalı girdide script'i düzenlemeyin; argümanları düzeltip yeniden çalıştırın.
"""
import argparse
import copy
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


SP_GRID = [round(0.02 + 0.005 * i, 3) for i in range(17)]      # grafik: S&P dolar reel %2–%10
SP_TILES = (0.03, 0.07, 0.09)                                    # senaryo kutucukları


def main_diff(a, n=MAIN_SCENARIO):
    """Bir faiz senaryosunda S&P getirisine göre 10 yıl sonra alıcı − kiracı fonksiyonu."""
    infl, real = paths(a, n)
    prp = target(a, n, a.pr_cycle)
    ry = best_refi(a, infl, real, prp)

    def f(sp):
        r = simulate(a, infl, real, ry, sp, prp)
        return r["buyer"] - r["renter"]
    return f


def break_even(a, field):
    """Ana senaryoda, S&P tarihsel getiride berabere kalınan fiyat ya da kira (yoksa None)."""
    base = getattr(a, field)

    def g(v):
        b = copy.copy(a)
        setattr(b, field, v)
        return main_diff(b)(a.stock_usd_real)
    lo, hi = base * 0.2, base * 3
    glo, ghi = g(lo), g(hi)
    if glo * ghi > 0:
        return None
    for _ in range(40):
        mid = (lo + hi) / 2
        gm = g(mid)
        if (gm > 0) == (glo > 0):
            lo, glo = mid, gm
        else:
            hi = mid
    return (lo + hi) / 2


def insights(a):
    """Raporun üst kısmı: her faiz senaryosu için grafik eğrileri (tahmini kira ve kira aralığının
    iki ucu), makul fiyat ve başa baş kira (ana senaryo)."""
    sc = {}
    for n in SCENARIOS:
        f = main_diff(a, n)
        c = {"mid": [f(x) for x in SP_GRID], "lo": None, "hi": None}
        if a.rent_range:
            for k, r in zip(("lo", "hi"), a.rent_range):
                b = copy.copy(a)
                b.rent = r
                fb = main_diff(b, n)
                c[k] = [fb(x) for x in SP_GRID]
        sc["never" if n is None else str(n)] = c
    m = sc[str(MAIN_SCENARIO)]
    return {"xs": SP_GRID, "sc": sc, "mid": m["mid"], "lo": m["lo"], "hi": m["hi"],
            "be_price": break_even(a, "price"), "be_rent": break_even(a, "rent")}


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
    if a.rent_range and not (len(a.rent_range) == 2 and 0 < a.rent_range[0] <= a.rent <= a.rent_range[1]):
        e.append("--rent-range 'alt,üst' biçiminde olmalı ve --rent bu aralıkta olmalı (ör. 35600,42100)")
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
        "fair": "Makul fiyat", "be_rent": "Başa baş kira", "upto": lambda x: f"{x} TL'ye kadar",
        "vs_list": lambda p, below: f"ilan fiyatının {p} {'altı' if below else 'üstü'}",
        "na": "aralık dışında",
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
        "w_alt": lambda v: f"Karar, ilanın benzerlerinden neden farklı fiyatlandığına bağlı: fark ilan verisinde görünmeyen bir kaliteden (tadilat, manzara, bina) geliyorsa sonuç {v}. İlan açıklamasına ve fotoğraflarına bakın.",
        "alt": lambda v, g: f"Fark ölçemediğimiz bir kaliteden geliyorsa: {v} ({g})",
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
        "fair": "Fair price", "be_rent": "Break-even rent", "upto": lambda x: f"up to {x} TL",
        "vs_list": lambda p, below: f"{p} {'below' if below else 'above'} the asking price",
        "na": "out of range",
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
        "w_alt": lambda v: f"The verdict depends on why the listing is priced differently from similar homes: if the gap reflects quality the listing data does not show (renovation, view, building), the result is {v}. Check the description and photos.",
        "alt": lambda v, g: f"If the gap reflects quality we cannot measure: {v} ({g})",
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
    main = next(r for r in results if r["n"] == MAIN_SCENARIO)
    if getattr(a, "alt", None) and a.alt["verdict"] != main["verdict"]:
        warns.append(t["w_alt"](_V(a.alt["verdict"])))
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


def _lc1(x):
    return x[:1].lower() + x[1:]


def chat_message(a, results, ins):
    """Sohbete yazılacak mesajın TAMAMI. Ajan bunu olduğu gibi kopyalar; başka metin eklemez.
    Markdown kullanmaz, böylece her platformda aynı görünür."""
    t, h = TXT[LANG], HTXT[LANG]
    main = next(r for r in results if r["n"] == MAIN_SCENARIO)
    n = len(results)
    n_rent = sum(1 for r in results if r["verdict"] == "KİRALA")
    k = max(n_rent, n - n_rent)
    if main["margin"] < 0.01:
        v = t["TIE"]
    else:
        v = t["RENT"] if n_rent > n - n_rent else t["BUY"] if n_rent < n - n_rent else _V(main["verdict"])
    d = main["res"]["buyer"] - main["res"]["renter"]
    hz, sat = main["hurdles"][1.0]
    bp, br = ins["be_price"], ins["be_rent"]
    _, prem, status = premium(a, t)
    rlo, rhi = a.rent_range or (None, None)
    k_ = lambda x: tl(round(x, -2)).replace(" TL", "")
    tr = LANG == "tr"
    gap = h["even"] if main["margin"] < 0.01 else (h["ro_b"] if d >= 0 else h["ro_r"]).format(d=mn(abs(d)) + " TL")
    rent_x = ", ".join(x for x in ((f"{a.rent_n} emsal" if tr else f"{a.rent_n} comparables") if a.rent_n else "",
                                   f"{k_(rlo)}–{k_(rhi)}" if rlo else "") if x)
    lines = [
        f"🏠 {a.title}" if a.title else f"🏠 {h['h']}",
        f"{'KARAR' if tr else 'VERDICT'}: {v} ({h['tie_sub'] if main['margin'] < 0.01 else h['vsub'](k, n)})",
        "",
        f"• {h['s_gap']}: {gap} (S&P {pct(a.stock_usd_real, 0)}, {h['today']})",
        f"• {h['s_be']}: " + (t["out"] if sat else pct(hz)) +
        (f" ({'üstünde kiralamak, altında almak kazanır' if tr else 'renting wins above it, buying below'}; "
         f"{h['hist']} ~{pct(a.benchmark, 0)})"),
        f"• {h['s_fair']}: " + (h["fair_v"](mn(bp)) + f" ({t['vs_list'](pct(abs(1 - bp / a.price), 0), bp < a.price)})"
                                if bp else t["na"]),
        f"• {h['s_rent']}: {h['rent_v'](tl(round(a.rent, -2)))}" + (f" ({rent_x})" if rent_x else ""),
        f"• {h['flag'](pct(abs(prem), 0), status)}",
    ]
    if getattr(a, "alt", None):
        ad = a.alt["res"]["buyer"] - a.alt["res"]["renter"]
        lines.append("  " + t["alt"](t["TIE"] if a.alt["margin"] < 0.01 else _V(a.alt["verdict"]),
                                     _lc1((h["ro_b"] if ad >= 0 else h["ro_r"]).format(d=mn(abs(ad)) + " TL"))))
    if a.html:
        lines += ["", ("📊 Etkileşimli rapor (grafik, senaryolar, varsayımlar ve kaynaklar): "
                       if tr else "📊 Interactive report (chart, scenarios, assumptions and sources): ") + os.path.basename(a.html)]
    lines += ["", t["end"]]
    return "\n".join(lines)


def report(a, results, sens, sources, ins):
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
    bp, br = ins["be_price"], ins["be_rent"]
    out.append(f"{t['fair']:<17}{(t['upto'](mn(bp)) if bp else t['na']):<17}{t['be_rent']:<16}"
               f"{(tl(round(br, -2)) + t['permo']) if br else t['na']}")
    if bp:
        out.append(f"{'':<17}({t['vs_list'](pct(abs(1 - bp / a.price), 0), bp < a.price)}, S&P {pct(a.stock_usd_real, 0)})")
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
:root{--ink:#101828;--muted:#667085;--line:#eaecf0;--blue:#175cd3;--g:#067647;--gbg:#ecfdf3;--r:#b42318;--rbg:#fef3f2}
*{box-sizing:border-box}
body{font-family:system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;background:#f2f4f7;margin:0;padding:16px;color:var(--ink);-webkit-text-size-adjust:100%}
.card{max-width:960px;margin:auto}
.top{display:flex;justify-content:space-between;align-items:flex-start;gap:12px;margin:4px 2px 14px}
h1{margin:0;font-size:20px;line-height:1.3}.sub{color:var(--muted);margin:2px 0 0;font-size:13px}
.lang{display:inline-flex;border:1px solid #d0d5dd;border-radius:9px;overflow:hidden;flex-shrink:0;background:#fff}
.lang button{border:0;background:#fff;padding:7px 11px;font-weight:700;font-size:13px;cursor:pointer;color:var(--muted)}
.lang button.on{background:var(--ink);color:#fff}
.box{background:#fff;border:1px solid #e4e7ec;border-radius:16px;box-shadow:0 1px 3px #1018280f;margin-bottom:14px}
.hero{display:grid;grid-template-columns:auto 1fr;gap:18px;padding:18px;align-items:center}
.badge{border-radius:14px;padding:14px 20px;text-align:center;min-width:150px}
.badge b{display:block;font-size:30px;letter-spacing:.02em}.badge small{display:block;font-size:12px;font-weight:600;margin-top:2px;opacity:.85}
.badge.rent{background:var(--rbg);color:var(--r)}.badge.buy{background:var(--gbg);color:var(--g)}.badge.mix{background:#f2f4f7;color:#344054}
.stats{display:grid;grid-template-columns:repeat(4,1fr);gap:10px}
.stat small{display:block;font-size:11.5px;font-weight:700;color:var(--muted);text-transform:uppercase;letter-spacing:.04em}
.stat b{display:block;font-size:19px;margin-top:4px;font-variant-numeric:tabular-nums}
.stat i{display:block;font-style:normal;font-size:12px;color:#475467;margin-top:2px;line-height:1.35}
.stat b.pos{color:var(--g)}.stat b.neg{color:var(--r)}
.flag{display:inline-block;margin-top:6px;padding:3px 9px;border-radius:999px;font-size:12px;font-weight:700}
.alt{display:inline-block;margin:6px 0 0 8px;font-size:12px;color:#475467}
.flag.bad{background:var(--rbg);color:var(--r)}.flag.good{background:var(--gbg);color:var(--g)}.flag.ok{background:#f2f4f7;color:#344054}
.ch{padding:16px 16px 10px}
.chh{display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap}
.chh h2{margin:0;font-size:16px}
.seg{display:inline-flex;align-items:center;gap:6px;font-size:12px;color:var(--muted);font-weight:600;flex-wrap:wrap}
.seg div{display:inline-flex;background:#f2f4f7;border-radius:9px;padding:3px}
.seg button{border:0;background:transparent;padding:6px 10px;border-radius:7px;font-size:12.5px;font-weight:700;color:#475467;cursor:pointer}
.seg button.on{background:#fff;color:var(--ink);box-shadow:0 1px 2px #1018281f}
.ro{margin:12px 0 4px;display:flex;align-items:baseline;gap:10px;flex-wrap:wrap}
.ro .sp{font-size:14px;font-weight:600;color:#475467}.ro .res{font-size:22px;font-weight:800;font-variant-numeric:tabular-nums}
.ro2{font-size:12.5px;color:var(--muted);min-height:17px}
.cw{position:relative;height:280px;margin-top:6px}.cw canvas{width:100%;height:100%;display:block;touch-action:pan-y;cursor:crosshair}
.leg{display:flex;gap:14px;flex-wrap:wrap;font-size:12px;color:#475467;margin:6px 0 2px}
.leg span{display:inline-flex;align-items:center;gap:6px}
.leg .l1{width:18px;height:3px;background:var(--blue);border-radius:2px}.leg .l2{width:18px;height:10px;background:rgba(23,92,211,.15);border-radius:2px}
.leg .l3{width:10px;height:10px;border:2px solid var(--ink);border-radius:50%;background:#fff}
.pre{display:grid;grid-template-columns:repeat(3,1fr);gap:8px;padding:0 16px 16px}
.pre button{text-align:left;border:1px solid #e4e7ec;background:#fff;border-radius:12px;padding:10px 12px;cursor:pointer;font:inherit;color:inherit}
.pre button.on{border-color:var(--blue);box-shadow:0 0 0 2px #175cd333}
.pre small{display:block;font-size:12px;color:var(--muted);font-weight:600}
.pre b{display:block;font-size:15px;margin-top:3px}.pre b.pos{color:var(--g)}.pre b.neg{color:var(--r)}
.more{display:block;width:100%;padding:14px;border-radius:14px;border:1px solid #d0d5dd;background:#fff;font:inherit;font-weight:700;font-size:14px;cursor:pointer;color:#344054}
.foot{font-size:11.5px;color:var(--muted);line-height:1.5;margin:14px 4px}
dialog{border:0;border-radius:16px;padding:0;width:min(760px,94vw);max-height:88vh;color:var(--ink);box-shadow:0 20px 50px #10182840}
dialog::backdrop{background:#10182866}
.dh{display:flex;justify-content:space-between;align-items:center;padding:14px 16px;border-bottom:1px solid var(--line);position:sticky;top:0;background:#fff;z-index:1}
.dh b{font-size:16px}.dh button{border:0;background:#f2f4f7;border-radius:8px;padding:7px 11px;font-weight:700;cursor:pointer}
.tabs{display:flex;gap:4px;padding:8px 12px 0;border-bottom:1px solid var(--line);overflow-x:auto;position:sticky;top:53px;background:#fff;z-index:1}
.tabs button{border:0;background:none;padding:9px 10px;font-weight:700;font-size:13px;color:var(--muted);border-bottom:2px solid transparent;cursor:pointer;white-space:nowrap}
.tabs button.on{color:var(--blue);border-color:var(--blue)}
.pane{display:none;padding:6px 0 10px}.pane.on{display:block}
.kv{padding:4px 16px}.kv div{padding:9px 0;border-bottom:1px solid #f2f4f7}.kv div:last-child{border-bottom:0}
.kv small{display:block;font-size:12px;color:var(--muted);font-weight:600}
.kv b{display:block;font-size:14px;margin-top:2px;font-variant-numeric:tabular-nums}
.kv i{display:block;font-style:normal;font-size:11.5px;color:#475467;margin-top:2px;overflow-wrap:anywhere}.kv i.no{color:var(--r)}
.scroll{overflow-x:auto}
table.ft{width:100%;border-collapse:collapse;font-variant-numeric:tabular-nums}
table.ft th{font-size:11px;font-weight:700;color:var(--muted);text-transform:uppercase;text-align:right;padding:9px 10px;background:#f9fafb;border-bottom:1px solid var(--line);white-space:nowrap}
table.ft td{padding:10px;border-bottom:1px solid #f2f4f7;text-align:right;font-size:13.5px;font-weight:600;white-space:nowrap}
table.ft th:first-child,table.ft td:first-child{text-align:left;padding-left:16px}table.ft td:first-child{color:#475467;font-weight:500}
table.ft .m{background:#f5f8ff}table.ft tr.sub td{font-size:12.5px;color:var(--muted);font-weight:500}
.chip{display:inline-flex;align-items:center;gap:5px;padding:3px 8px;border-radius:999px;font-size:12px;font-weight:700}
.chip i{width:7px;height:7px;border-radius:50%}.chip.rent{background:var(--rbg);color:var(--r)}.chip.rent i{background:#f04438}
.chip.buy{background:var(--gbg);color:var(--g)}.chip.buy i{background:#17b26a}.chip.mix{background:#f2f4f7;color:#344054}.chip.mix i{background:#667085}
.pos{color:var(--g)}.neg{color:var(--r)}
.list{margin:0;padding:8px 16px 8px 32px;font-size:13px;color:#344054;line-height:1.55}.list li.u{font-weight:700}
.sx{margin:8px 16px 0;font-size:12.5px;color:var(--muted)}.sv{margin:4px 16px 10px;font-size:13px;font-weight:700}
@media(max-width:720px){
 body{padding:10px}.hero{grid-template-columns:1fr;padding:14px;gap:12px}.badge{min-width:0}
 .stats{grid-template-columns:1fr 1fr;gap:12px}.cw{height:240px}.pre{grid-template-columns:1fr 1fr 1fr;gap:6px;padding:0 12px 12px}
 .pre button{padding:8px}.pre b{font-size:13px}.ch{padding:14px 12px 8px}.ro .res{font-size:19px}
 dialog{width:100vw;max-width:100vw;max-height:90vh;margin:auto auto 0;border-radius:16px 16px 0 0}
}
"""

HTXT = {
    "tr": {"page": "Ev Al vs Kirada Kal — Rapor", "h": "Ev almak mı, kirada kalıp yatırım mı?",
           "sub": "10 yıl · tüm tutarlar bugünün TL'siyle", "today": "bugünün TL'siyle",
           "vsub": lambda k, n: f"{k}/{n} faiz senaryosunda", "tie_sub": "ana senaryoda fark %1'in altında", "even": "Neredeyse eşit",
           "s_gap": "10 yıl sonra fark", "s_gap_i": lambda x: f"S&P yılda {x} (tarihsel) · faiz 5 yılda normalleşir",
           "s_be": "Başa baş S&P getirisi", "s_be_i": "S&P bunun üstünde getirirse kiralamak, altında almak kazanır",
           "s_fair": "Almak için makul fiyat", "s_rent": "Bu evin kirası",
           "fair_v": lambda x: f"{x} TL'ye kadar", "rent_v": lambda x: f"~{x}/ay",
           "rent_i": lambda n, lo, hi: " · ".join(x for x in (f"{n} emsal" if n else "", f"{lo}–{hi}" if lo else "") if x) or "emsal ilanlardan",
           "flag": lambda p, s: f"Benzer evlerden {p} {'ucuz' if s == 'UCUZ' else 'pahalı'}" if s != "NORMAL" else "Benzer evlerle aynı fiyatta",
           "chart": "Sonuç neye bağlı?", "seg": "Faiz normale döner:", "segl": {"2": "2 yıl", "5": "5 yıl", "8": "8 yıl", "never": "Hiç"},
           "x": "S&P 500 yıllık reel getiri (dolar)", "z_buy": "Almak önde", "z_rent": "Kiralamak önde",
           "dot": "başa baş", "hist": "tarihsel",
           "ro_b": "Alıcı {d} önde", "ro_r": "Kiracı {d} önde", "ro_sp": "S&P yılda {x} →",
           "ro2": "Kira {lo} olursa {a}, {hi} olursa {b}", "ro_b2": "alıcı {d} önde", "ro_r2": "kiracı {d} önde",
           "leg1": "Tahmini kira ({r})", "leg2": "Kira {lo}–{hi} arasında olursa", "leg3": "Başa baş noktası",
           "pre": {0.03: "S&P %3 · kötü", 0.07: "S&P %7 · tarihsel", 0.09: "S&P %9 · iyi"},
           "more": "Varsayımlar, kaynaklar ve tüm senaryolar", "dtitle": "Detaylar", "close": "Kapat",
           "tabs": ["Ev ve varsayımlar", "Faiz senaryoları", "Hassasiyet", "Uyarılar"],
           "col": "Normale dönüş", "hz": "Başa baş S&P"},
    "en": {"page": "Buy vs Rent in Türkiye — Report", "h": "Buy a home or rent and invest?",
           "sub": "10 years · all amounts in today's TL", "today": "in today's TL",
           "vsub": lambda k, n: f"in {k} of {n} rate scenarios", "tie_sub": "gap under 1% in the main scenario", "even": "Practically even",
           "s_gap": "Gap after 10 years", "s_gap_i": lambda x: f"S&P {x} a year (historical) · rates normalize in 5 years",
           "s_be": "Break-even S&P return", "s_be_i": "Above it renting wins, below it buying wins",
           "s_fair": "Sensible price to buy", "s_rent": "This home's rent",
           "fair_v": lambda x: f"up to {x} TL", "rent_v": lambda x: f"~{x}/mo",
           "rent_i": lambda n, lo, hi: " · ".join(x for x in (f"{n} comparables" if n else "", f"{lo}–{hi}" if lo else "") if x) or "from comparable listings",
           "flag": lambda p, s: f"{p} {'cheaper' if s == 'CHEAP' else 'more expensive'} than similar homes" if s != "FAIR" else "Priced like similar homes",
           "chart": "What does the result depend on?", "seg": "Rates normalize:", "segl": {"2": "2 yrs", "5": "5 yrs", "8": "8 yrs", "never": "Never"},
           "x": "S&P 500 annual real return (USD)", "z_buy": "Buying ahead", "z_rent": "Renting ahead",
           "dot": "break-even", "hist": "historical",
           "ro_b": "Buyer ahead by {d}", "ro_r": "Renter ahead by {d}", "ro_sp": "S&P {x} a year →",
           "ro2": "If the rent is {lo}: {a}; if {hi}: {b}", "ro_b2": "buyer ahead by {d}", "ro_r2": "renter ahead by {d}",
           "leg1": "Estimated rent ({r})", "leg2": "If the rent is {lo}–{hi}", "leg3": "Break-even point",
           "pre": {0.03: "S&P 3% · poor", 0.07: "S&P 7% · historical", 0.09: "S&P 9% · good"},
           "more": "Assumptions, sources and all scenarios", "dtitle": "Details", "close": "Close",
           "tabs": ["Home and assumptions", "Rate scenarios", "Sensitivity", "Warnings"],
           "col": "Normalizes", "hz": "Break-even S&P"},
}


def _html_card(a, results, sens, sources, ins):
    from html import escape as E
    t, h = TXT[LANG], HTXT[LANG]
    main = next(r for r in results if r["n"] == MAIN_SCENARIO)
    n = len(results)
    n_rent = sum(1 for r in results if r["verdict"] == "KİRALA")
    k = max(n_rent, n - n_rent)
    if main["margin"] < 0.01:
        vcls, vtxt = "mix", t["TIE"]
    else:
        vcls = "rent" if n_rent > n - n_rent else "buy" if n_rent < n - n_rent else "mix"
        vtxt = t["RENT"] if vcls == "rent" else t["BUY"] if vcls == "buy" else _V(main["verdict"])
    d = main["res"]["buyer"] - main["res"]["renter"]
    hz, sat = main["hurdles"][1.0]
    bp, br = ins["be_price"], ins["be_rent"]
    pr_now, prem, status = premium(a, t)
    flag_cls = "ok" if status in (t["NRM"],) else ("bad" if prem > 0 else "good")
    rlo, rhi = a.rent_range or (None, None)
    k_ = lambda v: tl(round(v, -2)).replace(" TL", "") if v else None

    stats = [
        (h["s_gap"], h["even"] if main["margin"] < 0.01 else (h["ro_b"] if d >= 0 else h["ro_r"]).format(d=mn(abs(d))),
         "" if main["margin"] < 0.01 else "pos" if d >= 0 else "neg",
         h["s_gap_i"](pct(a.stock_usd_real, 0))),
        (h["s_be"], (t["out"] if sat else pct(hz)), "", h["s_be_i"] + f" ({h['hist']} ~{pct(a.benchmark, 0)})"),
        (h["s_fair"], h["fair_v"](mn(bp)) if bp else t["na"], "",
         t["vs_list"](pct(abs(1 - bp / a.price), 0), bp < a.price) if bp else ""),
        (h["s_rent"], h["rent_v"](tl(round(a.rent, -2))), "", h["rent_i"](a.rent_n, k_(rlo), k_(rhi))
         + (f" · {t['be_rent'].lower() if LANG == 'tr' else t['be_rent'].lower()} {tl(round(br, -2))}" if br else "")),
    ]
    stats_html = "".join(f"<div class='stat'><small>{E(a_)}</small><b class='{c}'>{E(b_)}</b><i>{E(i_)}</i></div>"
                         for a_, b_, c, i_ in stats)

    data = {"xs": ins["xs"], "sc": ins["sc"], "main": str(MAIN_SCENARIO), "hist": a.benchmark,
            "lang": LANG, "rent": a.rent, "lo": rlo, "hi": rhi, "pre": list(SP_TILES),
            "t": {kk: h[kk] for kk in ("x", "z_buy", "z_rent", "dot", "hist", "ro_b", "ro_r", "ro_sp", "ro2", "ro_b2", "ro_r2")}}
    seg = "".join(f"<button data-n='{kk}' class='{'on' if kk == str(MAIN_SCENARIO) else ''}'>{E(v)}</button>"
                  for kk, v in h["segl"].items())
    pre = "".join(f"<button data-x='{x}' class='{'on' if abs(x - a.benchmark) < 1e-9 else ''}'><small>{E(h['pre'][x])}</small><b></b></button>"
                  for x in SP_TILES)
    leg = (f"<span><i class='l1'></i>{E(h['leg1'].format(r=tl(round(a.rent, -2))))}</span>"
           + (f"<span><i class='l2'></i>{E(h['leg2'].format(lo=tl(round(rlo, -2)), hi=tl(round(rhi, -2))))}</span>" if rlo else "")
           + f"<span><i class='l3'></i>{E(h['leg3'])}</span>")

    # --- details (dialog) ---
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
    head = "".join(f"<th class='{'m' if r['n'] == MAIN_SCENARIO else ''}'>{E(scen_label(r['n']))}</th>" for r in results)
    table = (f"<thead><tr><th>{E(h['col'])}</th>{head}</tr></thead><tbody>"
             + trow(t["r_ver"].title() if LANG == "en" else "Karar", vchip)
             + trow(t["r_buy"], lambda r: mn(r["res"]["buyer"]), lambda r: "pos" if r["res"]["buyer"] >= r["res"]["renter"] else "")
             + trow(t["r_rent"].rstrip("*"), lambda r: mn(r["res"]["renter"]), lambda r: "pos" if r["res"]["renter"] > r["res"]["buyer"] else "")
             + trow(h["hz"], lambda r: hc(r["hurdles"][1.0]))
             + trow(t["r_15"].strip(), lambda r: hc(r["hurdles"][1.15]), "", "sub")
             + trow(t["r_35"].strip(), lambda r: hc(r["hurdles"][1.35]), "", "sub")
             + trow(t["r_refi"], lambda r: E(scen_label(r["refi_year"])) if r["refi_year"] else t["none"], "", "sub")
             + "</tbody>")
    pmt = annuity(a.price * (1 - a.down_pct), a.mortgage_monthly, a.term * 12)
    home = [(t["price"], tl(a.price), ""), (t["rent"], tl(a.rent) + t["permo"], ""),
            (t["pr"], f"{num(pr_now)} {t['yr']}", f"{t['norm']} {num(a.pr_segment_now)} {t['yr']} → {t['prem'](pct(abs(prem), 0), status)}"),
            (t["start"], tl(a.price * (a.down_pct + a.buy_tx_cost)), ""),
            (t["pmt"], tl(pmt), t["fixed"](a.term * 12, pct(a.mortgage_monthly, 2)))]
    if a.monthly_income:
        home.append((t["ratio"], pct(pmt / a.monthly_income, 0), t["budget_v"](pct(a.budget_pct, 0))))
    kv = "".join(f"<div><small>{E(x)}</small><b>{E(v)}</b>{f'<i>{E(z)}</i>' if z else ''}</div>" for x, v, z in home)
    kv += "".join(f"<div><small>{E(x)}</small><b>{E(v)}</b><i class='{'' if s_ else 'no'}'>{E(s_) if s_ else E(t['nosrc'].strip('[]'))}</i></div>"
                  for x, v, s_ in assumption_rows(a, sources))
    sens_rows = "".join(
        f"<li{' class=u' if abs(c - a.pr_cycle) < 1e-9 else ''}>{E(t['sens'](num(c, 2), num(r['pr_target']), _V(r['verdict']), t['out'] if r['hurdles'][1.0][1] else pct(r['hurdles'][1.0][0]), abs(c - a.pr_cycle) < 1e-9))}</li>"
        for c, r in sens)
    same = len({r["verdict"] for _, r in sens}) == 1
    warns = warnings_list(a, results, sens, sources)
    panes = [f"<div class='kv'>{kv}</div>",
             f"<p class='sx'>{E(t['foot'](pct(a.stock_usd_real, 0)).lstrip('* '))}</p><div class='scroll'><table class='ft'>{table}</table></div>",
             f"<p class='sx'>{E(t['sens_sub'])}</p><ul class='list'>{sens_rows}</ul><p class='sv {'pos' if same else 'neg'}'>{E(t['sens_ok'] if same else t['sens_flip'])}</p>",
             "<ul class='list'>" + ("".join(f"<li>{E(w)}</li>" for w in warns) if warns else f"<li>{E(t['w_none'])}</li>") + "</ul>"]
    tabs = "".join(f"<button data-p='{i}' class='{'on' if i == 0 else ''}'>{E(x)}</button>" for i, x in enumerate(h["tabs"]))
    panes_html = "".join(f"<div class='pane{' on' if i == 0 else ''}' data-p='{i}'>{x}</div>" for i, x in enumerate(panes))
    title = E(a.title) if a.title else ""
    alt_html = ""
    if getattr(a, "alt", None):
        ad = a.alt["res"]["buyer"] - a.alt["res"]["renter"]
        alt_html = "<span class='alt'>" + E(t["alt"](t["TIE"] if a.alt["margin"] < 0.01 else _V(a.alt["verdict"]),
                                                     _lc1((h["ro_b"] if ad >= 0 else h["ro_r"]).format(d=mn(abs(ad)))))) + "</span>"

    return f"""<div class="card lv" data-lang="{LANG}" data-title="{E(h['page'])}">
<div class="top"><div><h1>{title or E(h['h'])}</h1><p class="sub">{E(h['h']) + ' · ' if title else ''}{E(h['sub'])}</p></div>
<div class="lang"><button data-set="tr">TR</button><button data-set="en">EN</button></div></div>
<div class="box hero"><div class="badge {vcls}"><b>{E(vtxt)}</b><small>{E(h['tie_sub'] if main['margin'] < 0.01 else h['vsub'](k, n))}</small></div>
 <div><div class="stats">{stats_html}</div><span class="flag {flag_cls}">{E(h['flag'](pct(abs(prem), 0), status))}</span>{alt_html}</div></div>
<div class="box"><div class="ch">
 <div class="chh"><h2>{E(h['chart'])}</h2><div class="seg">{E(h['seg'])}<div>{seg}</div></div></div>
 <div class="ro"><span class="sp"></span><span class="res"></span></div><div class="ro2"></div>
 <div class="cw"><canvas class="bvchart" data-c='{E(json.dumps(data, ensure_ascii=False))}'></canvas></div>
 <div class="leg">{leg}</div></div>
 <div class="pre">{pre}</div></div>
<button class="more">{E(h['more'])} →</button>
<dialog><div class="dh"><b>{E(h['dtitle'])}</b><button class="x">{E(h['close'])}</button></div>
<div class="tabs">{tabs}</div>{panes_html}</dialog>
<div class="foot">Model v{VERSION}. {E(t['end'])}</div>
</div>
"""


CHART_JS = r"""<script>
function bvInit(card){
 var cv=card.querySelector('canvas.bvchart');if(!cv||cv._init)return;cv._init=1;
 var D,T,tr,xs,n,S;
 function load(){D=JSON.parse(cv.getAttribute('data-c'));T=D.t;tr=D.lang==='tr';xs=D.xs;n=xs.length;if(!S)S={n:D.main,x:D.hist,hover:null}}
 load();
 function nf(x,d){return x.toLocaleString(tr?'tr-TR':'en-US',{minimumFractionDigits:d,maximumFractionDigits:d})}
 function pc(x,d){d=d===undefined?1:d;return tr?'%'+nf(x*100,d):nf(x*100,d)+'%'}
 function mm(x){return nf(Math.abs(x)/1e6,1)+'M'}
 function tlr(x){return nf(Math.round(x/100)*100,0)+' TL'}
 function at(arr,x){var t=(x-xs[0])/(xs[1]-xs[0]),i=Math.max(0,Math.min(n-2,Math.floor(t))),f=t-i;return arr[i]+(arr[i+1]-arr[i])*f}
 function be(arr){for(var i=0;i<n-1;i++){if((arr[i]>=0)!==(arr[i+1]>=0)){return xs[i]+(xs[i+1]-xs[i])*arr[i]/(arr[i]-arr[i+1])}}return null}
 function res(v,s){return(v>=0?(s?T.ro_b2:T.ro_b):(s?T.ro_r2:T.ro_r)).replace('{d}',mm(v))}
 var g=cv.getContext('2d'),W,H,L=52,Rm=12,Tp=10,B=46,pw,ph,y0,y1;
 function X(x){return L+(x-xs[0])/(xs[n-1]-xs[0])*pw}function Y(y){return Tp+(y1-y)/(y1-y0)*ph}
 function draw(){
  var C=D.sc[S.n],dpr=window.devicePixelRatio||1;W=cv.clientWidth;H=cv.clientHeight;if(!W)return;
  cv.width=W*dpr;cv.height=H*dpr;g.setTransform(dpr,0,0,dpr,0,0);pw=W-L-Rm;ph=H-Tp-B;
  var all=[0];for(var k in D.sc){var c=D.sc[k];all=all.concat(c.mid,c.lo||[],c.hi||[])}
  y0=Math.min.apply(null,all);y1=Math.max.apply(null,all);var pad=(y1-y0)*.06||1e6;y0-=pad;y1+=pad;
  g.clearRect(0,0,W,H);var z=Y(0);
  g.fillStyle='#ecfdf3';g.fillRect(L,Tp,pw,Math.max(0,Math.min(ph,z-Tp)));
  g.fillStyle='#fef3f2';g.fillRect(L,Math.max(Tp,z),pw,Math.max(0,Tp+ph-Math.max(Tp,z)));
  var raw=(y1-y0)/5,mg=Math.pow(10,Math.floor(Math.log10(raw))),st=[1,2,2.5,5,10].map(function(k){return k*mg}).filter(function(k){return k>=raw})[0],dd=Math.abs(st/1e6-Math.round(st/1e6))>1e-9?1:0;
  g.font='11px system-ui,sans-serif';g.textAlign='right';g.textBaseline='middle';
  for(var v=Math.ceil(y0/st)*st;v<=y1;v+=st){if(Math.abs(v)<st/1e6)v=0;g.fillStyle='#667085';g.fillText(v===0?'0':(v<0?'-':'')+nf(Math.abs(v)/1e6,dd)+'M',L-6,Y(v));
   g.strokeStyle=v===0?'#98a2b3':'rgba(16,24,40,.06)';g.lineWidth=1;g.beginPath();g.moveTo(L,Y(v));g.lineTo(L+pw,Y(v));g.stroke()}
  g.font='600 11.5px system-ui,sans-serif';g.textAlign='left';
  if(z>Tp+18){g.fillStyle='#067647';g.textBaseline='top';g.fillText(T.z_buy,L+8,Tp+6)}
  if(z<Tp+ph-18){g.fillStyle='#b42318';g.textBaseline='bottom';g.fillText(T.z_rent,L+8,Tp+ph-6)}
  g.fillStyle='#667085';g.font='11px system-ui,sans-serif';g.textAlign='center';g.textBaseline='top';
  var step=W<480?4:2;for(var k2=0;k2<n;k2+=step)g.fillText(pc(xs[k2],0),X(xs[k2]),Tp+ph+6);
  g.fillStyle='#98a2b3';g.fillText('▲ '+T.hist,X(D.hist),Tp+ph+19);
  g.fillStyle='#667085';g.fillText(T.x,L+pw/2,Tp+ph+32);
  if(C.lo&&C.hi){g.fillStyle='rgba(23,92,211,.15)';g.beginPath();
   for(var i=0;i<n;i++){i?g.lineTo(X(xs[i]),Y(C.lo[i])):g.moveTo(X(xs[i]),Y(C.lo[i]))}
   for(var i2=n-1;i2>=0;i2--)g.lineTo(X(xs[i2]),Y(C.hi[i2]));g.closePath();g.fill()}
  g.strokeStyle='#175cd3';g.lineWidth=2.5;g.beginPath();
  for(var j=0;j<n;j++){j?g.lineTo(X(xs[j]),Y(C.mid[j])):g.moveTo(X(xs[j]),Y(C.mid[j]))}g.stroke();
  var b=be(C.mid);if(b!==null){var bx=X(b),by=Y(0);g.fillStyle='#fff';g.strokeStyle='#101828';g.lineWidth=2;g.beginPath();g.arc(bx,by,6,0,7);g.fill();g.stroke();
   var right=bx>L+pw-100;g.fillStyle='#101828';g.font='700 12px system-ui,sans-serif';g.textAlign=right?'right':'left';g.textBaseline='bottom';
   g.fillText(pc(b)+' · '+T.dot,bx+(right?-10:10),by-8)}
  var x=S.hover!==null?S.hover:S.x;g.strokeStyle='#344054';g.setLineDash([4,4]);g.lineWidth=1;g.beginPath();g.moveTo(X(x),Tp);g.lineTo(X(x),Tp+ph);g.stroke();g.setLineDash([]);
  g.fillStyle='#175cd3';g.strokeStyle='#fff';g.lineWidth=2;g.beginPath();g.arc(X(x),Y(at(C.mid,x)),5,0,7);g.fill();g.stroke();
  read(x)}
 function read(x){var C=D.sc[S.n],v=at(C.mid,x);
  card.querySelector('.ro .sp').textContent=T.ro_sp.replace('{x}',pc(x));
  var r=card.querySelector('.ro .res');r.textContent=res(v);r.style.color=v>=0?'#067647':'#b42318';
  card.querySelector('.ro2').textContent=(C.lo&&C.hi)?T.ro2.replace('{lo}',tlr(D.lo)).replace('{hi}',tlr(D.hi)).replace('{a}',res(at(C.lo,x),1)).replace('{b}',res(at(C.hi,x),1)):'';
  card.querySelectorAll('.pre button').forEach(function(bt){var px=+bt.getAttribute('data-x'),pv=at(C.mid,px),e=bt.querySelector('b');
   e.textContent=res(pv);e.className=pv>=0?'pos':'neg';bt.classList.toggle('on',S.hover===null&&Math.abs(px-S.x)<1e-9)})}
 function xAt(e){var r=cv.getBoundingClientRect();return Math.max(xs[0],Math.min(xs[n-1],xs[0]+(e.clientX-r.left-L)/pw*(xs[n-1]-xs[0])))}
 var down=false;
 cv.addEventListener('pointerdown',function(e){down=true;S.x=Math.round(xAt(e)*1000)/1000;S.hover=null;draw()});
 window.addEventListener('pointerup',function(){down=false});
 cv.addEventListener('pointermove',function(e){if(down){S.x=Math.round(xAt(e)*1000)/1000;S.hover=null}else if(e.pointerType==='mouse'){S.hover=xAt(e)}else return;draw()});
 cv.addEventListener('pointerleave',function(){if(S.hover!==null){S.hover=null;draw()}});
 card.querySelectorAll('.seg button').forEach(function(bt){bt.onclick=function(){S.n=bt.getAttribute('data-n');
  card.querySelectorAll('.seg button').forEach(function(o){o.classList.toggle('on',o===bt)});draw()}});
 card.querySelectorAll('.pre button').forEach(function(bt){bt.onclick=function(){S.x=+bt.getAttribute('data-x');S.hover=null;draw()}});
 var dlg=card.querySelector('dialog');if(dlg){card.querySelector('.more').onclick=function(){dlg.showModal()};
 dlg.querySelector('.x').onclick=function(){dlg.close()};
 dlg.addEventListener('click',function(e){if(e.target===dlg)dlg.close()});
 dlg.querySelectorAll('.tabs button').forEach(function(bt){bt.onclick=function(){var p=bt.getAttribute('data-p');
  dlg.querySelectorAll('.tabs button').forEach(function(o){o.classList.toggle('on',o===bt)});
  dlg.querySelectorAll('.pane').forEach(function(o){o.classList.toggle('on',o.getAttribute('data-p')===p)})}})}
 cv._draw=draw;cv._update=function(){load();draw()};draw()}
function drawAll(){document.querySelectorAll('.lv').forEach(function(c){if(c.offsetParent!==null){bvInit(c);var cv=c.querySelector('canvas.bvchart');if(cv&&cv._draw)cv._draw()}})}
</script>"""


def html_report(a, results, sens, sources, ins):
    global LANG
    first = LANG
    cards = []
    for lg in (first, "en" if first == "tr" else "tr"):
        LANG = lg
        cards.append(_html_card(a, results, sens, sources, ins))
    LANG = first
    js = CHART_JS + """<script>
(function(){var d=document.documentElement.getAttribute('data-default'),l=d;
try{var s=localStorage.getItem('bvr_lang');if(s==='tr'||s==='en')l=s}catch(e){}
function show(x){document.querySelectorAll('.lv').forEach(function(c){var on=c.getAttribute('data-lang')===x;c.style.display=on?'':'none';
 if(on)document.title=c.getAttribute('data-title');c.querySelectorAll('.lang button').forEach(function(b){b.className=b.getAttribute('data-set')===x?'on':''})});
 document.documentElement.lang=x;try{localStorage.setItem('bvr_lang',x)}catch(e){}}
document.querySelectorAll('.lang button').forEach(function(b){b.onclick=function(){show(b.getAttribute('data-set'));drawAll()}});show(l);drawAll();
window.addEventListener('resize',drawAll)})();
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
    p.add_argument("--rent-range", type=str, default=None, help="Kira tahmininin aralığı 'alt,üst' (ör. iki okumanın kirası); grafikte bant olarak çizilir")
    p.add_argument("--rent-n", type=int, default=None, help="Kira tahminindeki emsal sayısı (raporda gösterilir)")
    p.add_argument("--title", type=str, default="")
    p.add_argument("--source", action="append", default=[], help="anahtar=kaynak; anahtarlar: mortgage, inflation, real_normal, fx, rent, pr_segment, pr_cycle, growth, costs")
    p.add_argument("--warning", action="append", default=[], help="Rapora eklenecek uyarı")
    p.add_argument("--lang", choices=["tr", "en"], default="tr", help="Rapor dili / report language")
    p.add_argument("--html", type=str, default=None, help="Ayrıca bu yola görsel HTML rapor yaz / also write a visual HTML report")
    p.add_argument("--json", action="store_true", help="Raporu değil makine okunur JSON çıktısını bas")
    p.add_argument("--full", action="store_true", help="Kısa sohbet mesajı yerine uzun metin raporunu bas (yalnızca HTML gösterilemiyorsa)")
    a = p.parse_args()
    global LANG
    LANG = a.lang
    try:
        a.rent_range = [float(x) for x in a.rent_range.split(",")] if a.rent_range else None
    except ValueError:
        a.rent_range = [-1]
    validate(a)
    a.cycle_src = "İGD İstanbul kira çarpanı 1988–2026: 2010–2019 ort. / 2026 (data/pr_cycle.json)"
    a.annual_nominal = (1 + a.mortgage_monthly) ** 12 - 1
    sources = dict(s.split("=", 1) for s in a.source)

    results = [run_scenario(a, n, a.pr_cycle) for n in SCENARIOS]
    cycles = sorted({CYCLE["low"], a.pr_cycle, CYCLE["high"]})
    sens = [(c, run_scenario(a, MAIN_SCENARIO, c)) for c in cycles]
    ins = insights(a)
    # İkinci okuma: ilanın benzerlerinden farkı ölçülemeyen bir kaliteden geliyorsa (ceza yok)
    pr_now, prem_, _ = premium(a, TXT[LANG])
    a.alt = None
    if abs(prem_) > 0.03:
        b = copy.copy(a)
        b.pr_segment_now = pr_now
        a.alt = run_scenario(b, MAIN_SCENARIO, a.pr_cycle)

    if a.json:
        def pack(r):
            return {"normalization_year": r["n"], "verdict": r["verdict"], "margin": r["margin"],
                    "buyer_wealth": r["res"]["buyer"], "renter_wealth": r["res"]["renter"],
                    "refi_year": r["refi_year"], "pr_target": r["pr_target"],
                    "hurdles": {str(k): {"usd_real": v[0], "saturated": v[1]} for k, v in r["hurdles"].items()}}
        pr_now, prem, _ = premium(a, TXT[LANG])
        print(json.dumps({"version": VERSION, "pr_now": pr_now, "pr_segment_now": a.pr_segment_now,
                          "listing_premium": prem, "pr_cycle": a.pr_cycle,
                          "break_even_price": ins["be_price"], "break_even_rent": ins["be_rent"],
                          "curve": {"sp_usd_real": ins["xs"], "buyer_minus_renter": ins["mid"],
                                    "low_rent": ins["lo"], "high_rent": ins["hi"]},
                          "scenarios": [pack(r) for r in results],
                          "sensitivity_pr_cycle": [{"pr_cycle": c, **pack(r)} for c, r in sens]},
                         ensure_ascii=False, indent=2))
        return
    print(report(a, results, sens, sources, ins) if a.full else chat_message(a, results, ins))
    if a.html:
        with open(a.html, "w", encoding="utf-8") as fh:
            fh.write(html_report(a, results, sens, sources, ins))
        print(f"HTML: {a.html}", file=sys.stderr)


if __name__ == "__main__":
    main()
