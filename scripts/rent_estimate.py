#!/usr/bin/env python3
"""Rough market rent of one home from rental listings, with locally measured factors.

Listings rarely match the target one-to-one, but they show what raises or
lowers rent. For every feature where a comparable listing differs from the
target (building age, furnishing, elevator, parking, floor type), the script
measures that feature's price difference from nearby listings that differ
in that feature and are alike in the others:

  e.g. target has an elevator, a comparable does not -> find listings in the
  same mahalle that are alike except for the elevator, compare their rent per
  size, get e.g. +7%, and add it to the comparable.

Where it looks for those pairs, in order:
  1. the target's mahalle, matching on all other features;
  2. the mahalle plus the neighbouring mahalleler (--neighbors);
  3. all listings given;
  then the same three with a looser match (only building age group).
  A few pairs are noisy, so the measured difference is blended with a default
  in proportion to the number of pairs (n pairs vs 4 for the default): with 2
  pairs the local figure counts one third, with 12 pairs three quarters.
  Defaults (2+1 listings in five areas, size and area effects separated):
  age 0-5 +11% / 16+ -25% (vs 6-15), furnished +25%, kot -18%, bahçe -10%,
  giriş -9%, çatı -5%, parking/site +10%, elevator +5%. With no pairs at all
  the default is used and flagged.
Where listings carry coordinates (lat, lon), comparables are the nearest
listings of the same room count (10), and feature differences are measured
among the nearest 30 / 100 / all, instead of mahalle boundaries.
The same method prices a home from sale listings (val="price"; size
exponent 0.77, its own defaults) — see segment_ratio.py.
Unknown fields of a comparable (e.g. a list page that does not show the
elevator) take the most common known value in its mahalle.
Size is always adjusted with rent ∝ (net m²)^0.5.

Which comparables: same mahalle and room count if there are at least 5;
otherwise neighbours are added, scaled by the mahalle-to-mahalle ratio of
median rent per m² (needs >= 3 listings in each). Each comparable is moved to
the target; the median is taken; comps more than 30% from it are dropped.
A sale listing sold furnished is priced unfurnished (furniture is separate).

Input  --comps FILE   JSON list: rent, mahalle, rooms, net (or gross), age,
                      furnished, elevator, parking (or site), floor, url.
                      Listing-site text ("6-10", "Eşyalı", "Kot 1", "Var") is
                      fine. Leave a field out when unknown: unknown is not "no".
       --target JSON  the home (same fields, no rent); or @file.
       --neighbors    comma-separated neighbouring mahalleler, nearest first.
"""
import argparse
import json
import math
import re
import statistics as st

FEATURES = ["age", "furnished", "elevator", "parking", "floor"]
LABEL = {"age": "bina yaşı", "furnished": "eşya", "elevator": "asansör",
         "parking": "otopark/site", "floor": "kat"}
# Varsayılan farklar (yakında eşleşme yoksa ya da azsa kullanılır): 2+1 ilanlarda, büyüklük ve bölge
# etkisi ayrılarak ölçüldü — 324 kiralık / 335 satılık ilan, Kağıthane, Şişli, Ankara Çankaya,
# İzmir Karşıyaka, Kayseri Talas, Hepsiemlak, Aralık 2026. Asansör/otopark liste sayfasında
# görünmediği için ölçülemedi; onlarınki önceki tahmin.
DEFAULT = {"age": {"new": 1.11, "mid": 1.00, "old": 0.75},
           "furnished": {True: 1.25, False: 1.00},
           "elevator": {True: 1.05, False: 1.00},
           "parking": {True: 1.10, False: 1.00},
           "floor": {"ara": 1.00, "kot": 0.82, "bahce": 0.90, "giris": 0.91, "cati": 0.95}}
DEFAULT_PRICE = {"age": {"new": 1.17, "mid": 1.00, "old": 0.77},
                 "furnished": {True: 1.00, False: 1.00},
                 "elevator": {True: 1.05, False: 1.00},
                 "parking": {True: 1.10, False: 1.00},
                 "floor": {"ara": 1.00, "kot": 0.80, "bahce": 0.95, "giris": 0.85, "cati": 0.95}}
VAL_TR = {"new": "0–5 yaş", "mid": "6–15 yaş", "old": "16+ yaş", True: "var", False: "yok",
          "ara": "ara kat", "kot": "kot", "bahce": "bahçe katı", "giris": "giriş", "cati": "çatı"}
SIZE_EXP, MIN_SAME, MIN_LOC, OUTLIER, MIN_PAIRS, PRIOR_N = 0.5, 5, 3, 0.30, 2, 4
CAP = (0.70, 1.50)
NEAR = (30, 100)          # özellik farkı ölçülürken bakılan en yakın ilan sayıları (konum varsa)
# Aynı yöntem satış fiyatı için de kullanılır (segment_ratio.py). Kira ile fiyatı farklı oranda
# etkileyen özellikler (kat, bina yaşı) böylece kendi farklarıyla ölçülür.
VALUE = {"rent": {"min": 3000, "size_exp": SIZE_EXP, "default": DEFAULT},       # kira ∝ m²^0,50 (ölçülen 0,496)
         "price": {"min": 100000, "size_exp": 0.77, "default": DEFAULT_PRICE}}   # fiyat ∝ m²^0,77 (ölçülen)


# ---------- parsing ----------
def num(x):
    if x is None or isinstance(x, bool):
        return None
    if isinstance(x, (int, float)):
        return float(x)
    m = re.search(r"\d+(?:[.,]\d+)?", str(x))
    return float(m.group().replace(",", ".")) if m else None


def age_group(x):
    s = str(x if x is not None else "").lower()
    if not s:
        return None
    if "üzeri" in s or "+" in s:
        return "old"
    n = [float(v) for v in re.findall(r"\d+", s)]
    if not n:
        return None
    a = sum(n[:2]) / len(n[:2])
    return "new" if a <= 5 else "mid" if a <= 15 else "old"


def tri(x):
    """True / False / None (unknown)."""
    if isinstance(x, bool):
        return x
    s = str(x if x is not None else "").strip().lower()
    if not s or s in ("bilinmiyor", "belirtilmemiş", "null", "none"):
        return None
    return not s.startswith(("yok", "hayır", "hayir", "eşyasız", "esyasiz", "false", "0"))


def floor_type(x):
    if x is None or x == "":
        return None
    s = str(x).lower()
    if "kot" in s or "bodrum" in s or s.startswith("-"):
        return "kot"
    if "bahçe" in s or "bahce" in s:
        return "bahce"
    if "giriş" in s or "giris" in s or "zemin" in s:
        return "giris"
    if "çatı" in s or "cati" in s:
        return "cati"
    return "ara"


def norm(r, val="rent"):
    net = num(r.get("net")) or ((num(r.get("gross")) or 0) * 0.85) or None
    park = tri(r.get("parking"))
    site = tri(r.get("site"))
    if park is None and site:
        park = True
    return {"rent": num(r.get(val)), "mahalle": (r.get("mahalle") or "").strip(),
            "lat": num(r.get("lat")), "lon": num(r.get("lon")),
            "rooms": str(r.get("rooms") or "").replace(" ", ""), "net": net,
            "age": age_group(r.get("age")), "furnished": tri(r.get("furnished")),
            "elevator": tri(r.get("elevator")), "parking": park,
            "floor": floor_type(r.get("floor")), "url": r.get("url", ""), "id": r.get("id", "")}


def dedupe(rows, val="rent"):
    seen, out = set(), []
    for r in rows:
        k = (r["mahalle"], round(r["rent"] or 0), round(r["net"] or 0))
        if r["rent"] and r["net"] and r["rent"] > VALUE[val]["min"] and k not in seen:
            seen.add(k)
            out.append(r)
    return out


def dist_m(a, b):
    """İki ilan arası kuş uçuşu mesafe (metre); konum yoksa None."""
    if None in (a.get("lat"), a.get("lon"), b.get("lat"), b.get("lon")):
        return None
    k = math.pi / 180
    x = (b["lon"] - a["lon"]) * k * math.cos((a["lat"] + b["lat"]) / 2 * k)
    y = (b["lat"] - a["lat"]) * k
    return 6371000 * math.hypot(x, y)


def size_norm(r, exp=SIZE_EXP):
    return r["rent"] / r["net"] ** exp


# ---------- local feature premiums ----------
class Premiums:
    def __init__(self, rows, target, neighbors, default=DEFAULT, exp=SIZE_EXP):
        self.default, self.exp = default, exp
        m = target["mahalle"]
        near = sorted((d, i) for i, r in enumerate(rows) if (d := dist_m(target, r)) is not None)
        if near:
            self.levels = [("en yakın %d ilan" % len(near[:k]), [rows[i] for _, i in near[:k]]) for k in NEAR]
            self.levels.append(("tüm veri", rows))
        else:
            self.levels = [("aynı mahalle", [r for r in rows if r["mahalle"] == m]),
                           ("mahalle + yan mahalleler",
                            [r for r in rows if r["mahalle"] in [m] + neighbors]),
                           ("tüm veri", rows)]
        self.cache = {}

    def _ratio(self, pool, f, a, b, strict):
        others = [g for g in FEATURES if g != f] if strict else ["age"] if f != "age" else []
        groups = {}
        for r in pool:
            if r[f] not in (a, b) or any(r[g] is None for g in others):
                continue
            groups.setdefault(tuple(r[g] for g in others), {a: [], b: []})[r[f]].append(size_norm(r, self.exp))
        ratios, pairs = [], 0
        for g in groups.values():
            if g[a] and g[b]:
                w = min(len(g[a]), len(g[b]))
                ratios += [st.median(g[b]) / st.median(g[a])] * w
                pairs += w
        if pairs < MIN_PAIRS:
            return None
        return min(max(st.median(ratios), CAP[0]), CAP[1]), pairs

    def get(self, f, a, b):
        """Multiplier that moves a listing from value a to value b of feature f."""
        key = (f, a, b)
        if key not in self.cache:
            found = None
            for strict in (True, False):
                for name, pool in self.levels:
                    res = self._ratio(pool, f, a, b, strict)
                    if res:
                        found = (res[0], "%s, %d eşleşme%s" % (name, res[1],
                                                              "" if strict else ", gevşek"))
                        break
                if found:
                    break
            d = self.default[f][b] / self.default[f][a]
            if found:
                n = int(found[1].split(", ")[1].split()[0])
                k = math.exp((n * math.log(found[0]) + PRIOR_N * math.log(d)) / (n + PRIOR_N))
                found = (k, found[1] + "; yerel %+.0f%%, varsayılan %+.0f%%" % (
                    (found[0] - 1) * 100, (d - 1) * 100))
            else:
                found = (d, "varsayılan (yakında eşleşme yok)")
            self.cache[key] = found
        return self.cache[key]


def move(c, t, P):
    mult, steps = (t["net"] / c["net"]) ** P.exp, []
    for f in FEATURES:
        if c[f] is None or t[f] is None or c[f] == t[f]:
            continue
        k, src = P.get(f, c[f], t[f])
        mult *= k
        steps.append((f, c[f], t[f], k, src))
    return c["rent"] * mult, steps


def rent_per_m2(rows, mah):
    v = [r["rent"] / r["net"] for r in rows if r["mahalle"] == mah]
    return (st.median(v), len(v)) if v else (None, 0)


def fill_unknown(rows):
    """Unknown field -> the most common known value in the same mahalle."""
    filled = 0
    for f in FEATURES:
        by_m = {}
        for r in rows:
            if r[f] is not None:
                by_m.setdefault(r["mahalle"], []).append(r[f])
        for r in rows:
            if r[f] is None and by_m.get(r["mahalle"]):
                vals = by_m[r["mahalle"]]
                r[f] = max(set(vals), key=vals.count)
                filled += 1
    return filled


def estimate(rows, t, neighbors, val="rent"):
    rows = dedupe(rows, val)
    fill_unknown(rows)
    V = VALUE[val]
    P = Premiums(rows, t, neighbors, V["default"], V["size_exp"])
    near = sorted((dist_m(t, r), i) for i, r in enumerate(rows)
                  if r["rooms"] == t["rooms"] and dist_m(t, r) is not None)
    if near:
        # konum biliniyorsa mahalle sınırına değil mesafeye bakılır: en yakın 2×MIN_SAME ilan
        picked = near[:2 * MIN_SAME]
        used = []
        for d, i in picked:
            adj, steps = move(rows[i], t, P)
            used.append([rows[i], adj, steps, 1.0])
        med = st.median(u[1] for u in used)
        for u in used:
            u.append(abs(u[1] / med - 1) <= OUTLIER)
        kept = [u for u in used if u[4]]
        far = picked[-1][0]
        rule = "en yakın %d ilan (%s içinde)" % (len(picked), ("%.0f m" % far) if far < 1000 else ("%.1f km" % (far / 1000)))
        return st.median(u[1] for u in kept), rule, used, kept, [], P
    same = [r for r in rows if r["mahalle"] == t["mahalle"] and r["rooms"] == t["rooms"]]
    used = []
    for r in same:
        adj, steps = move(r, t, P)
        used.append([r, adj, steps, 1.0])
    notes = []
    if len(same) < MIN_SAME:
        loc_t, n_t = rent_per_m2(rows, t["mahalle"])
        for nb in neighbors:
            loc_n, n_n = rent_per_m2(rows, nb)
            if not n_n:
                continue
            lf = loc_t / loc_n if (n_t >= MIN_LOC and n_n >= MIN_LOC) else 1.0
            if lf == 1.0:
                notes.append("%s ile konum farkı ölçülemedi (az ilan), düzeltmesiz kullanıldı" % nb)
            for r in rows:
                if r["mahalle"] == nb and r["rooms"] == t["rooms"]:
                    adj, steps = move(r, t, P)
                    used.append([r, adj * lf, steps, lf])
            if len(used) >= 2 * MIN_SAME:
                break
        rule = "aynı mahallede %d ilan (<%d): yan mahalleler eklendi" % (len(same), MIN_SAME)
    else:
        rule = "aynı mahallede %d ilan" % len(same)
    if not used:
        raise SystemExit("HATA: hedef ya da yan mahallelerde aynı oda sayısında ilan yok.")
    med = st.median(u[1] for u in used)
    for u in used:
        u.append(abs(u[1] / med - 1) <= OUTLIER)
    kept = [u for u in used if u[4]]
    return st.median(u[1] for u in kept), rule, used, kept, notes, P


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
    notes0 = []
    if t["furnished"]:
        t["furnished"] = False
        notes0.append("hedef ev eşyalı satılıyor; kira eşyasız hesaplandı "
                      "(eşyalar ayrı bir değer, evin kira karşılığına dahil edilmez)")
    for f, d in (("age", "mid"), ("furnished", False), ("elevator", False),
                 ("parking", False), ("floor", "ara")):
        if t[f] is None:
            t[f] = d
            notes0.append("hedefin %s bilgisi yok, '%s' varsayıldı" % (LABEL[f], VAL_TR[d]))
    nbs = [n.strip() for n in a.neighbors.split(",") if n.strip()]
    est, rule, used, kept, notes, P = estimate(rows, t, nbs)
    notes = notes0 + notes
    fmt = lambda v: f"{v:,.0f}".replace(",", ".")
    factors = {"%s: %s → %s" % (LABEL[f], VAL_TR[x], VAL_TR[y]): (round(k - 1, 3), src)
               for (f, x, y), (k, src) in P.cache.items()}
    src = "Kira emsal yöntemi (scripts/rent_estimate.py): %s; %d emsal, farklar yakındaki " \
          "ilanlardan ölçüldü; medyan %s TL." % (rule, len(kept), fmt(round(est, -2)))
    if a.json:
        print(json.dumps({"estimate": round(est, -2), "rule": rule, "n_used": len(kept),
                          "n_dropped": len(used) - len(kept), "notes": notes,
                          "factors": factors, "source_text": src,
                          "comps": [{"url": u[0]["url"] or u[0]["id"], "rent": u[0]["rent"],
                                     "net": u[0]["net"], "adjusted": round(u[1], -2),
                                     "kept": u[4]} for u in used]},
                         ensure_ascii=False, indent=1))
        return
    print("KİRA TAHMİNİ: %s TL/ay   (%s; %d emsal, %d aykırı atıldı)" % (
        fmt(round(est, -2)), rule, len(kept), len(used) - len(kept)))
    for n in notes:
        print("  not: " + n)
    print("\nKULLANILAN FARKLAR (yakındaki benzer ilanlardan):")
    for k, (v, s) in factors.items():
        print("  %-34s %+4.0f%%   (%s)" % (k, v * 100, s))
    print("\n  %-9s %5s  %-9s  %-48s %s" % ("kira", "m²", "→ hedefe", "uygulanan farklar", "ilan"))
    for r, adj, steps, lf, ok in sorted(used, key=lambda u: u[1]):
        desc = ", ".join("%s %+.0f%%" % (LABEL[f], (k - 1) * 100) for f, _, _, k, _ in steps)
        if lf != 1.0:
            desc += (", " if desc else "") + "konum %+.0f%%" % ((lf - 1) * 100)
        print("  %-9s %5.0f  %-9s  %-48s %s%s" % (fmt(r["rent"]), r["net"], fmt(adj),
                                                desc[:48] or "-", r["url"] or r["id"],
                                                "" if ok else "  (aykırı, atıldı)"))
    print('\n--source "rent=%s"' % src)


if __name__ == "__main__":
    main()
