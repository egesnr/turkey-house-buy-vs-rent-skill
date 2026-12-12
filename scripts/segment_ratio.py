#!/usr/bin/env python3
"""What the home is worth next to similar homes, and its rent — both from listings, same method.

The rent comes from rental listings with rent_estimate.py. The value comes from sale listings
with the very same method: the nearest similar sale listings (same room count) are moved to
the target feature by feature (building age, floor, elevator, parking, size), each difference
measured from nearby listings that differ only in that feature, blended with a measured
default when the pairs are few. Floor and building age move prices more than rents, and this
is measured, not assumed.

  segment ratio   = estimated value / (12 × estimated rent)   -> buy_vs_rent.py --pr-segment-now
  listing premium = asking price / estimated value − 1        (reported; the model prices the
                    future home from the segment ratio, so the premium is not earned back)

Where listings carry coordinates, the nearest listings are used whatever the mahalle; without
them, the mahalle and its neighbours (--neighbors) as in rent_estimate.py.
The listing itself is never its own comparable.

Input  --sale FILE    sale listings: price, mahalle, rooms, net (or gross), age, floor, lat, lon,
                      elevator, parking, url (unknown fields left out).
       --rent FILE    rental listings, as for rent_estimate.py.
       --target JSON  the home with its price (same fields); or @file.
       --neighbors    neighbouring mahalleler, nearest first (used only without coordinates).
"""
import argparse
import copy
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import rent_estimate as re_  # noqa: E402

DEFAULTS = (("age", "mid"), ("furnished", False), ("elevator", False), ("parking", False), ("floor", "ara"))


def as_target(r):
    t = dict(r)
    t["furnished"] = False          # furniture sold with a home is not part of its value or rent
    notes = []
    for f, d in DEFAULTS:
        if t[f] is None:
            t[f] = d
            if f != "furnished":
                notes.append("hedefin %s bilgisi yok, '%s' varsayıldı" % (re_.LABEL[f], re_.VAL_TR[d]))
    return t, notes


def load(path, val):
    rows = []
    for x in json.load(open(path, encoding="utf-8")):
        r = re_.norm(x, val)
        if val == "price":
            r["furnished"] = False
        rows.append(r)
    return rows


def is_self(r, t):
    if t["url"] and r["url"] == t["url"]:
        return True
    d = re_.dist_m(r, t)
    return r["rent"] == t["price"] and abs((r["net"] or 0) - t["net"]) <= 2 and (d is None or d < 150)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--sale", required=True)
    ap.add_argument("--rent", required=True)
    ap.add_argument("--target", required=True)
    ap.add_argument("--neighbors", default="")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    tj = open(a.target[1:], encoding="utf-8").read() if a.target.startswith("@") else a.target
    raw = json.loads(tj)
    t = re_.norm(raw)
    t["price"] = re_.num(raw.get("price"))
    if not t["price"]:
        raise SystemExit("HATA: hedefin fiyatı (price) gerekli.")
    t, notes = as_target(t)
    nbs = [n.strip() for n in a.neighbors.split(",") if n.strip()]
    sale = [r for r in load(a.sale, "price") if not is_self(r, t)]
    rent = load(a.rent, "rent")
    r_est, r_rule, r_used, r_kept, _, r_P = re_.estimate(copy.deepcopy(rent), t, nbs, "rent")
    p_est, p_rule, p_used, p_kept, _, p_P = re_.estimate(copy.deepcopy(sale), t, nbs, "price")
    seg = p_est / (12 * r_est)
    prem = t["price"] / p_est - 1
    lo, hi = min(u[1] for u in r_kept), max(u[1] for u in r_kept)
    fmt = lambda v: f"{v:,.0f}".replace(",", ".")
    src = ("segment_ratio.py: değer %s TL (%s, %d satılık emsal), kira %s TL/ay (%s, %d kiralık emsal); "
           "oran %.1f yıl." % (fmt(round(p_est, -4)), p_rule, len(p_kept), fmt(round(r_est, -2)), r_rule, len(r_kept), seg))
    if a.json:
        def comps(used):
            return [{"url": u[0]["url"], "value": u[0]["rent"], "net": u[0]["net"], "mahalle": u[0]["mahalle"],
                     "adjusted": round(u[1], -2), "kept": u[4]} for u in used]
        print(json.dumps({"segment_ratio": round(seg, 2), "value": round(p_est, -4), "rent": round(r_est, -2),
                          "rent_range": [round(lo, -2), round(hi, -2)], "rent_n": len(r_kept), "value_n": len(p_kept),
                          "listing_premium": round(prem, 3), "notes": notes, "source_text": src,
                          "sale_comps": comps(p_used), "rent_comps": comps(r_used)}, ensure_ascii=False, indent=1))
        return
    word = "pahalı" if prem > 0 else "ucuz"
    print("DEĞER:  ~%s TL   (%s; %d emsal, %d aykırı atıldı)" % (fmt(round(p_est, -4)), p_rule, len(p_kept), len(p_used) - len(p_kept)))
    print("KİRA:   ~%s TL/ay (%s; %d emsal, aralık %s–%s)" % (fmt(round(r_est, -2)), r_rule, len(r_kept), fmt(round(lo, -2)), fmt(round(hi, -2))))
    print("İLAN:   %s TL → benzerlerine göre %s" % (fmt(t["price"]), "aynı" if abs(prem) <= 0.03 else "%%%.0f %s" % (abs(prem) * 100, word)))
    print("ORAN:   %.1f yıl (değer / yıllık kira)" % seg)
    for n in notes:
        print("  not: " + n)
    for title, used, P in (("SATILIK EMSALLER", p_used, p_P), ("KİRALIK EMSALLER", r_used, r_P)):
        print("\n%s (hedefe taşınmış hali):" % title)
        for k, (v, s) in P.cache.items():
            print("  fark %-30s %+4.0f%%  (%s)" % ("%s: %s → %s" % (re_.LABEL[k[0]], re_.VAL_TR[k[1]], re_.VAL_TR[k[2]]), (v - 1) * 100, s))
        for u in sorted(used, key=lambda u: u[1]):
            r = u[0]
            d = re_.dist_m(r, t)
            print("  %-11s %4.0f m²  → %-11s %-9s %s%s" % (fmt(r["rent"]), r["net"], fmt(round(u[1], -2)),
                                                       ("%.0f m" % d) if d is not None else r["mahalle"][:9],
                                                       r["url"], "" if u[4] else "  (aykırı, atıldı)"))
    print('\n--rent %d --rent-range %d,%d --rent-n %d --pr-segment-now %.2f --source "pr_segment=%s"'
          % (round(r_est, -2), round(lo, -2), round(hi, -2), len(r_kept), seg, src))


if __name__ == "__main__":
    main()
