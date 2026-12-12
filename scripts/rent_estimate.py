#!/usr/bin/env python3
"""Rough market rent of one home from rental listings: simple, explainable comps.

Even when no listing matches the target one-to-one, the listings show what
raises or lowers rent. Each comparable listing is moved to the target's
features with fixed, rounded factors, then the median is taken. The factors
were measured on 205 Kağıthane rental listings (Emlakjet + Hepsiemlak,
Dec 2026; robust regression with a fixed effect per mahalle, so a factor
compares homes within the same mahalle) and rounded on purpose.

  Building age (vs 6-15 years):  0-5 +5% | 16+ -15%
  Furnished (eşyalı):            +20%
  Parking or site/residence:     +10%
  Elevator:                      +5%
  Floor (vs a normal mid floor): kot/bodrum -15% | bahçe -10% | giriş -5% | çatı -5%
  Size:                          rent grows with (net m²)^0.5,
                                 i.e. 10% bigger -> about 5% more rent

Which listings are used (decided automatically):
  1. Same mahalle, same room count: if 5 or more remain, use only these.
  2. Fewer than 5: add the neighbouring mahalleler (--neighbors), each
     scaled by a location factor = target mahalle ÷ neighbour, from the
     median rent per m² of all their listings (needs >= 3 listings in each).
  3. Target mahalle has fewer than 3 listings of any kind: no location factor
     can be measured; neighbours are used as they are and this is flagged.
  Listings whose adjusted rent is more than 30% from the median are dropped
  as outliers, then the median is recomputed.

Input  --comps FILE   JSON list of listings: rent, mahalle, rooms, net (or gross),
                      age, furnished, elevator, parking, site, floor, url.
                      Listing-site text ("6-10", "Eşyalı", "Kot 1", "Var") is fine.
       --target JSON  the home (same fields, no rent); or @file.
       --neighbors    comma-separated neighbouring mahalleler, nearest first.
"""
import argparse
import json
import re
import statistics as st

AGE_F = {"0-5": 1.05, "6-10": 1.00, "11-15": 1.00, "16-20": 0.85, "21+": 0.85}
FLOOR_F = {"ara": 1.00, "kot": 0.85, "giris": 0.95, "bahce": 0.90, "cati": 0.95}
F_FURN, F_ELEV, F_PARK, SIZE_EXP = 1.20, 1.05, 1.10, 0.5
MIN_SAME, MIN_LOC, OUTLIER = 5, 3, 0.30


def num(x):
    if x is None or isinstance(x, bool):
        return None
    if isinstance(x, (int, float)):
        return float(x)
    m = re.search(r"\d+(?:[.,]\d+)?", str(x))
    return float(m.group().replace(",", ".")) if m else None


def age_band(x):
    s = str(x if x is not None else "").lower()
    if not s:
        return None
    if "üzeri" in s or "+" in s:
        return "21+"
    nums = [float(v) for v in re.findall(r"\d+", s)]
    if not nums:
        return None
    n = sum(nums[:2]) / len(nums[:2])
    return "0-5" if n <= 5 else "6-10" if n <= 10 else "11-15" if n <= 15 else \
        "16-20" if n <= 20 else "21+"


def yes(x):
    if isinstance(x, bool):
        return x
    s = str(x if x is not None else "").strip().lower()
    return bool(s) and not s.startswith(("yok", "hayır", "hayir", "eşyasız", "esyasiz",
                                         "false", "0", "bilinmiyor"))


def floor_type(x):
    s = str(x if x is not None else "").lower()
    if "kot" in s or "bodrum" in s or s.startswith("-"):
        return "kot"
    if "bahçe" in s or "bahce" in s:
        return "bahce"
    if "giriş" in s or "giris" in s or "zemin" in s:
        return "giris"
    if "çatı" in s or "cati" in s:
        return "cati"
    return "ara"


def norm(r):
    net = num(r.get("net")) or ((num(r.get("gross")) or 0) * 0.85) or None
    return {"rent": num(r.get("rent")), "mahalle": (r.get("mahalle") or "").strip(),
            "rooms": str(r.get("rooms") or "").replace(" ", ""), "net": net,
            "age": age_band(r.get("age")) or "6-10", "furnished": yes(r.get("furnished")),
            "elevator": yes(r.get("elevator")),
            "parking": yes(r.get("parking")) or yes(r.get("site")),
            "floor": floor_type(r.get("floor")), "url": r.get("url", ""), "id": r.get("id", "")}


def factor(h):
    return (AGE_F[h["age"]] * FLOOR_F[h["floor"]] * (F_FURN if h["furnished"] else 1)
            * (F_ELEV if h["elevator"] else 1) * (F_PARK if h["parking"] else 1)
            * h["net"] ** SIZE_EXP)


def dedupe(rows):
    seen, out = set(), []
    for r in rows:
        k = (r["mahalle"], round(r["rent"] or 0), round(r["net"] or 0))
        if r["rent"] and r["net"] and k not in seen:
            seen.add(k)
            out.append(r)
    return out


def rent_per_m2(rows, mah):
    v = [r["rent"] / r["net"] for r in rows if r["mahalle"] == mah]
    return (st.median(v), len(v)) if v else (None, 0)


def estimate(rows, t, neighbors):
    rows = dedupe(rows)
    ft = factor(t)
    same = [r for r in rows if r["mahalle"] == t["mahalle"] and r["rooms"] == t["rooms"]]
    used = [(r, r["rent"] * ft / factor(r), 1.0, "aynı mahalle") for r in same]
    notes = []
    if len(same) < MIN_SAME:
        loc_t, n_t = rent_per_m2(rows, t["mahalle"])
        for nb in neighbors:
            loc_n, n_n = rent_per_m2(rows, nb)
            if not n_n:
                continue
            if n_t >= MIN_LOC and n_n >= MIN_LOC:
                lf = loc_t / loc_n
            else:
                lf = 1.0
                notes.append("%s ile konum farkı ölçülemedi (az ilan), düzeltmesiz kullanıldı" % nb)
            used += [(r, r["rent"] * ft / factor(r) * lf, lf, nb)
                     for r in rows if r["mahalle"] == nb and r["rooms"] == t["rooms"]]
            if len(used) >= 2 * MIN_SAME:
                break
        rule = "aynı mahallede %d ilan (<%d): yan mahalleler eklendi" % (len(same), MIN_SAME)
    else:
        rule = "aynı mahallede %d ilan: sadece bunlar kullanıldı" % len(same)
    if not used:
        raise SystemExit("HATA: hedef ya da yan mahallelerde aynı oda sayısında ilan yok.")
    med = st.median(u[1] for u in used)
    kept = [u for u in used if abs(u[1] / med - 1) <= OUTLIER]
    return st.median(u[1] for u in kept), rule, used, kept, notes


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--comps", required=True)
    ap.add_argument("--target", required=True)
    ap.add_argument("--neighbors", default="")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    rows = [norm(r) for r in json.load(open(a.comps, encoding="utf-8"))]
    tj = open(a.target[1:], encoding="utf-8").read() if a.target.startswith("@") else a.target
    t = norm(json.loads(tj))
    if t["furnished"]:
        # A sale listing sold with furniture is still valued as a home: the
        # furniture is a separate, fast-depreciating asset, and most buyers
        # move in with their own. Price the rent unfurnished.
        t["furnished"] = False
        print("not: hedef ev eşyalı satılıyor; kira eşyasız olarak hesaplandı "
              "(eşyalar ayrı bir değer, evin kira karşılığına dahil edilmez).")
    nbs = [n.strip() for n in a.neighbors.split(",") if n.strip()]
    est, rule, used, kept, notes = estimate(rows, t, nbs)
    f = lambda v: f"{v:,.0f}".replace(",", ".")
    src = "Kira emsal yöntemi (scripts/rent_estimate.py): %s; %d emsal, medyan %s TL." % (
        rule, len(kept), f(round(est, -2)))
    if a.json:
        print(json.dumps({"estimate": round(est, -2), "rule": rule, "n_used": len(kept),
                          "n_dropped": len(used) - len(kept), "notes": notes,
                          "source_text": src,
                          "comps": [{"url": u[0]["url"] or u[0]["id"], "mahalle": u[0]["mahalle"],
                                     "rent": u[0]["rent"], "net": u[0]["net"],
                                     "age": u[0]["age"], "adjusted": round(u[1], -2),
                                     "kept": u in kept} for u in used]},
                         ensure_ascii=False, indent=1))
        return
    print("KİRA TAHMİNİ: %s TL/ay   (%s; %d emsal, %d aykırı atıldı)" % (
        f(round(est, -2)), rule, len(kept), len(used) - len(kept)))
    for n in notes:
        print("  not: " + n)
    print("\n  %-9s %-14s %5s %6s  %-9s  %s" % ("kira", "mahalle", "m²", "yaş", "→ hedefe", "ilan"))
    for u in sorted(used, key=lambda u: u[1]):
        r, adj = u[0], u[1]
        print("  %-9s %-14s %5.0f %6s  %-9s  %s%s" % (
            f(r["rent"]), r["mahalle"][:14], r["net"], r["age"], f(adj), r["url"] or r["id"],
            "" if u in kept else "  (aykırı, atıldı)"))
    print('\n--source "rent=%s"' % src)


if __name__ == "__main__":
    main()
