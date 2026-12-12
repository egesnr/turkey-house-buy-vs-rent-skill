#!/usr/bin/env python3
"""Segment price/rent ratio: what similar homes sell for, in years of their own rent.

Works the same in every city: it only needs sale listings and rental listings
from the target's mahalle (and its neighbours).

  1. Sale comparables: same mahalle, room count and building-age group (0–5 /
     6–15 / 16+: new buildings sell at higher multiples of their rent), net m²
     within 0.7–1.4× of the target; fewer than 10 -> neighbouring mahalleler
     (--neighbors) are added, nearest first (the ratio varies less by location
     than the price); fewer than 3 even then -> all age groups, flagged.
     A neighbour counts only if it has rental listings too (>= 3): its sale
     prices are divided by its own rents, never by another mahalle's.
  2. Each sale comparable gets its own rent from the rental listings with
     rent_estimate.py (same method, same locally measured factors), so a kot
     flat is compared with kot rents and a new building with new-building rents.
  3. ratio = price / (12 × rent) per comparable; median; comparables more than
     30% from it are dropped; median again = segment ratio.
  4. The target's own ratio vs the segment ratio = how much more (or less) this
     listing asks than similar homes. buy_vs_rent.py takes the segment ratio as
     --pr-segment-now; the listing's excess is never "earned back" in the model.

Input  --sale FILE    JSON list of sale listings: price, mahalle, rooms, net
                      (or gross), age, furnished, elevator, parking, floor, url.
       --rent FILE    rental listings, as for rent_estimate.py.
       --target JSON  the home with its price (same fields); or @file.
       --neighbors    comma-separated neighbouring mahalleler, nearest first.
"""
import argparse
import copy
import json
import os
import statistics as st
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import rent_estimate as re_  # noqa: E402

TARGET_N, OUTLIER, SIZE_BAND = 10, 0.30, (0.7, 1.4)
MIN_SEG = re_.MIN_LOC   # en az bu kadar ilanla bir grubun oranı ölçülür (kira yöntemindeki konum ölçümüyle aynı eşik)   # oran konuma fiyattan az duyarlı: 10 eve kadar yan mahalle eklenir
DEFAULTS = (("age", "mid"), ("furnished", False), ("elevator", False), ("parking", False), ("floor", "ara"))


def as_target(r):
    t = dict(r)
    t["furnished"] = False          # a sale's furniture is not part of the home's rent
    for f, d in DEFAULTS:
        if t[f] is None:
            t[f] = d
    return t


def rent_of(rent_rows, t, neighbors):
    try:
        est = re_.estimate(copy.deepcopy(rent_rows), t, neighbors)
    except SystemExit:
        return None, 0
    return est[0], len(est[3])


def segment(sale, rent_rows, t, neighbors):
    """Sale comps like the target: same rooms, similar size and the same building-age group
    (new buildings sell at higher multiples of their rent than old ones); widened to
    neighbours, and to all ages only if fewer than MIN_SEG remain."""
    def pick(mahs, same_age):
        rows = [r for r in sale if r["mahalle"] in mahs and r["rooms"] == t["rooms"]
                and (not same_age or r["age"] == t["age"])]
        sized = [r for r in rows if SIZE_BAND[0] <= r["net"] / t["net"] <= SIZE_BAND[1]]
        return sized if len(sized) >= len(rows) / 2 else rows

    # a neighbour's sales are usable only where its rents are known too: price and rent must
    # come from the same place, or the ratio mixes one mahalle's prices with another's rents
    n_rent = {}
    for r in rent_rows:
        n_rent[r["mahalle"]] = n_rent.get(r["mahalle"], 0) + 1
    usable = [nb for nb in neighbors if n_rent.get(nb, 0) >= re_.MIN_LOC]
    skipped = [nb for nb in neighbors if nb not in usable]
    for same_age in (True, False):
        mahs = [t["mahalle"]]
        pool = pick(mahs, same_age)
        for nb in usable:
            if len(pool) >= TARGET_N:
                break
            mahs.append(nb)
            pool = pick(mahs, same_age)
        if len(pool) >= MIN_SEG:
            break
    n_same = len([r for r in pool if r["mahalle"] == t["mahalle"]])
    rule = "aynı mahallede %d satılık ilan" % n_same
    if len(mahs) > 1:
        rule += " (<%d): yan mahalleler eklendi (%s)" % (TARGET_N, ", ".join(mahs[1:]))
    rule += ", aynı bina yaşı grubu (%s)" % re_.VAL_TR[t["age"]] if same_age else \
        ", aynı yaş grubunda yeterli ilan yok: tüm yaşlar"
    if skipped:
        rule += "; kiralık ilanı olmayan yan mahalleler kullanılmadı (%s)" % ", ".join(skipped)
    used = []
    for r in pool:
        nbs = [m for m in [t["mahalle"]] + neighbors if m != r["mahalle"]]
        rent, n = rent_of(rent_rows, as_target(r), nbs)
        if rent:
            used.append({"r": r, "rent": rent, "n_rent": n, "ratio": r["price"] / (12 * rent)})
    if not used:
        raise SystemExit("HATA: segment oranı için satılık ilan bulunamadı (aynı oda sayısı, mahalle/yan mahalleler).")
    med = st.median(u["ratio"] for u in used)
    for u in used:
        u["kept"] = abs(u["ratio"] / med - 1) <= OUTLIER
    kept = [u for u in used if u["kept"]]
    return st.median(u["ratio"] for u in kept), rule, used, kept


def load_sale(path):
    out, seen = [], set()
    for x in json.load(open(path, encoding="utf-8")):
        r = re_.norm(x)
        r["price"] = re_.num(x.get("price"))
        k = (r["mahalle"], round(r["price"] or 0), round(r["net"] or 0))
        if r["price"] and r["net"] and r["price"] > 100000 and k not in seen:
            seen.add(k)
            out.append(r)
    re_.fill_unknown(out)
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--sale", required=True)
    ap.add_argument("--rent", required=True)
    ap.add_argument("--target", required=True)
    ap.add_argument("--neighbors", default="")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    rent_rows = [re_.norm(r) for r in json.load(open(a.rent, encoding="utf-8"))]
    sale = load_sale(a.sale)
    tj = open(a.target[1:], encoding="utf-8").read() if a.target.startswith("@") else a.target
    raw = json.loads(tj)
    t = re_.norm(raw)
    t["price"] = re_.num(raw.get("price"))
    if not t["price"]:
        raise SystemExit("HATA: hedefin fiyatı (price) gerekli.")
    nbs = [n.strip() for n in a.neighbors.split(",") if n.strip()]
    # the listing itself is not its own comparable
    sale = [r for r in sale if not ((t["url"] and r["url"] == t["url"]) or
                                    (r["mahalle"] == t["mahalle"] and r["price"] == t["price"]
                                     and abs(r["net"] - t["net"]) <= 2))]
    tt = as_target(t)
    t_rent, t_n = rent_of(rent_rows, tt, nbs)
    if not t_rent:
        raise SystemExit("HATA: hedefin kirası hesaplanamadı (kiralık emsal yok).")
    seg, rule, used, kept = segment(sale, rent_rows, tt, nbs)
    t_ratio = t["price"] / (12 * t_rent)
    prem = t_ratio / seg - 1
    fmt = lambda v: f"{v:,.0f}".replace(",", ".")
    src = ("Segment oranı (scripts/segment_ratio.py): %s; %d benzer satılık ev, her birinin kirası "
           "kiralık emsallerden; medyan %.1f yıl." % (rule, len(kept), seg))
    if a.json:
        print(json.dumps({"segment_ratio": round(seg, 2), "target_ratio": round(t_ratio, 2),
                          "target_rent": round(t_rent, -2), "listing_premium": round(prem, 3),
                          "rule": rule, "n_used": len(kept), "n_dropped": len(used) - len(kept),
                          "source_text": src,
                          "comps": [{"url": u["r"]["url"] or u["r"]["id"], "price": u["r"]["price"],
                                     "net": u["r"]["net"], "mahalle": u["r"]["mahalle"],
                                     "rent": round(u["rent"], -2), "ratio": round(u["ratio"], 2),
                                     "kept": u["kept"]} for u in used]}, ensure_ascii=False, indent=1))
        return
    word = "pahalı" if prem > 0.03 else "ucuz" if prem < -0.03 else "benzerleriyle aynı"
    print("SEGMENT ORANI: %.1f yıl   (%s; %d ev, %d aykırı atıldı)" % (seg, rule, len(kept), len(used) - len(kept)))
    print("BU İLAN: %s TL / (12 × %s TL kira) = %.1f yıl → %s" % (
        fmt(t["price"]), fmt(round(t_rent, -2)), t_ratio,
        word if abs(prem) <= 0.03 else "benzerlerinden %%%.0f %s" % (abs(prem) * 100, word)))
    print("\n  %-12s %5s  %-10s %-8s %6s  %s" % ("fiyat", "m²", "kirası", "mahalle", "oran", "ilan"))
    for u in sorted(used, key=lambda u: u["ratio"]):
        r = u["r"]
        print("  %-12s %5.0f  %-10s %-8s %6.1f  %s%s" % (fmt(r["price"]), r["net"], fmt(round(u["rent"], -2)),
                                                    r["mahalle"][:8], u["ratio"], r["url"] or r["id"],
                                                    "" if u["kept"] else "  (aykırı, atıldı)"))
    print('\n--pr-segment-now %.2f --source "pr_segment=%s"' % (seg, src))


if __name__ == "__main__":
    main()
