#!/usr/bin/env python3
"""Estimate the market rent of one home from rental listings (hedonic comps).

Why: a plain average of "same neighbourhood" listings is biased whenever the
listings differ from the target home in age, furnishing, floor or size. Often
the only same-neighbourhood listings are old buildings while the target is
new. This script separates the two things:

  * WHERE   -> a neighbourhood level, learned only from that neighbourhood's
               listings (shrunk toward the district level when it has few);
  * WHAT    -> premiums for age band, furnishing, elevator, parking, floor type
               and size, learned from ALL listings in the district.

The idea: the premium of a 5-year-old over a 25-year-old building is roughly
the same in neighbouring mahalleler, even when one mahalle has no new
buildings for rent. So old same-mahalle listings still tell us the mahalle's
level, and the age premium comes from the district.

Model (log-linear, ridge-regularised, stdlib only):
    ln(rent) = district + mahalle_offset + b*ln(net m2)
               + age_band + furnished + elevator + parking + floor_type

Input  --comps FILE : JSON list (or JSON lines) of rental listings. Fields:
           rent (TL/month), mahalle, net (m2; or gross), age (number or band
           text such as "6-10", "31 ve üzeri", "0 (Oturuma Hazır)"),
           furnished (bool or "Eşyalı"/"Eşyasız"), elevator (bool or
           "Var"/"Yok"), parking (bool or "Kapalı Otopark"/"Yok"),
           floor (number or text such as "Kot 1", "Bahçe Katı",
           "Yüksek Giriş", "Çatı Katı", "3.Kat"), optional id/url/rooms.
       --target JSON : the home to price, same fields except rent.
Output: estimate, 80% range, the adjustment breakdown, and every
        same-mahalle comp re-priced to the target's attributes.
"""
import argparse
import json
import math
import re
import sys

AGE_BANDS = ["0-5", "6-10", "11-15", "16-20", "21-30", "31+"]
AGE_REF = "6-10"
FLOORS = ["ara", "giris", "kot", "bahce", "cati"]
FLOOR_REF = "ara"
FLOOR_TR = {"ara": "ara kat", "giris": "giriş/zemin", "kot": "kot/bodrum",
            "bahce": "bahçe katı", "cati": "çatı katı"}


# ---------- parsing (lenient: accepts listing-site text) ----------
def _num(x):
    if x is None:
        return None
    if isinstance(x, (int, float)):
        return float(x)
    m = re.search(r"\d+(?:[.,]\d+)?", str(x))
    return float(m.group().replace(",", ".")) if m else None


def age_band(x):
    if x is None or x == "":
        return None
    s = str(x).lower()
    if "üzeri" in s or "uzeri" in s or "+" in s:
        n = _num(s)
        return "31+" if n is None or n >= 31 else _band(n)
    nums = [float(v) for v in re.findall(r"\d+", s)]
    if not nums:
        return None
    n = sum(nums[:2]) / len(nums[:2])
    return _band(n)


def _band(n):
    if n <= 5:
        return "0-5"
    if n <= 10:
        return "6-10"
    if n <= 15:
        return "11-15"
    if n <= 20:
        return "16-20"
    if n <= 30:
        return "21-30"
    return "31+"


def yesno(x, yes=("var", "evet", "eşyalı", "esyali", "true", "1", "kapalı",
                  "kapali", "açık", "acik")):
    if x is None or x == "":
        return None
    if isinstance(x, bool):
        return x
    s = str(x).strip().lower()
    if s in ("yok", "hayır", "hayir", "false", "0", "eşyasız", "esyasiz",
             "bilinmiyor", "belirtilmemiş"):
        return False
    return any(s.startswith(y) for y in yes)


def floor_type(x):
    if x is None or x == "":
        return None
    if isinstance(x, (int, float)):
        return "kot" if x < 0 else ("giris" if x == 0 else "ara")
    s = str(x).lower()
    if "kot" in s or "bodrum" in s or "-1" in s:
        return "kot"
    if "bahçe" in s or "bahce" in s:
        return "bahce"
    if "giriş" in s or "giris" in s or "zemin" in s:
        return "giris"
    if "çatı" in s or "cati" in s:
        return "cati"
    return "ara"


def normalise(r):
    net = _num(r.get("net"))
    gross = _num(r.get("gross") or r.get("brut"))
    if not net and gross:
        net = gross * 0.85
    return {
        "id": r.get("id", ""), "url": r.get("url", ""),
        "rooms": r.get("rooms", ""),
        "mahalle": (r.get("mahalle") or "").strip(),
        "rent": _num(r.get("rent")), "net": net,
        "age": age_band(r.get("age")),
        "furnished": yesno(r.get("furnished")),
        "elevator": yesno(r.get("elevator")),
        "parking": yesno(r.get("parking")),
        "floor": floor_type(r.get("floor")),
    }


# ---------- tiny linear algebra ----------
def solve(A, b):
    n = len(A)
    M = [row[:] + [b[i]] for i, row in enumerate(A)]
    for c in range(n):
        p = max(range(c, n), key=lambda r: abs(M[r][c]))
        M[c], M[p] = M[p], M[c]
        piv = M[c][c]
        if abs(piv) < 1e-12:
            continue
        for j in range(c, n + 1):
            M[c][j] /= piv
        for r in range(n):
            if r != c and M[r][c]:
                f = M[r][c]
                for j in range(c, n + 1):
                    M[r][j] -= f * M[c][j]
    return [M[i][n] for i in range(n)]


# ---------- model ----------
class Hedonic:
    """Ridge log-linear model, fitted robustly.

    Listing data is noisy: duplicates, stale ads, bait prices, wrong m².
    Three guards, all generic (no user-specific anchors):
      1. exact duplicates (same mahalle, rent, m², age, floor) are dropped;
      2. Huber re-weighting: listings far from the fit lose weight, so a
         handful of odd ads cannot move the estimate;
      3. k-fold cross-validation reports how far the model is, on listings
         it has not seen; this is the honest error bar for the estimate.
    """

    def __init__(self, comps, lam_mahalle=3.0, lam_attr=0.5, huber=1.345, cv=True):
        seen, uniq = set(), []
        for c in comps:
            if not (c["rent"] and c["net"] and c["net"] > 15):
                continue
            key = (c["mahalle"], round(c["rent"]), round(c["net"]), c["age"], c["floor"])
            if key in seen:
                continue
            seen.add(key)
            uniq.append(c)
        self.n_dupes = len([c for c in comps if c["rent"] and c["net"]]) - len(uniq)
        self.comps = uniq
        if len(self.comps) < 20:
            sys.exit("HATA: en az 20 farklı kiralık ilan gerekli (gelen: %d)." % len(self.comps))
        self.mahs = sorted({c["mahalle"] for c in self.comps})
        self.lnm = sum(math.log(c["net"]) for c in self.comps) / len(self.comps)
        self.names = (["intercept", "ln_net"]
                      + ["mah:" + m for m in self.mahs]
                      + ["age:" + a for a in AGE_BANDS if a != AGE_REF]
                      + ["furnished", "elevator", "parking"]
                      + ["floor:" + f for f in FLOORS if f != FLOOR_REF])
        self.idx = {n: i for i, n in enumerate(self.names)}
        self.lam = [0.0, 0.05] + [lam_mahalle] * len(self.mahs) + \
            [lam_attr] * (len(self.names) - 2 - len(self.mahs))
        self.huber = huber
        X = [self.row(c) for c in self.comps]
        y = [math.log(c["rent"]) for c in self.comps]
        self.beta, self.w, self.sd = self._fit(X, y)
        self.n_down = sum(1 for wi in self.w if wi < 0.5)
        self.cv_mape = self._cv(X, y) if cv else None

    def _solve_w(self, X, y, w):
        p = len(self.names)
        A = [[sum(wi * x[i] * x[j] for x, wi in zip(X, w)) + (self.lam[i] if i == j else 0.0)
              for j in range(p)] for i in range(p)]
        b = [sum(wi * x[i] * yy for x, yy, wi in zip(X, y, w)) for i in range(p)]
        return solve(A, b)

    def _fit(self, X, y):
        w = [1.0] * len(y)
        beta = self._solve_w(X, y, w)
        for _ in range(8):
            res = [yy - sum(a * b for a, b in zip(x, beta)) for x, yy in zip(X, y)]
            med = sorted(abs(r) for r in res)[len(res) // 2]
            scale = max(med / 0.6745, 1e-6)
            k = self.huber * scale
            w = [1.0 if abs(r) <= k else k / abs(r) for r in res]
            beta = self._solve_w(X, y, w)
        res = [yy - sum(a * b for a, b in zip(x, beta)) for x, yy in zip(X, y)]
        med = sorted(abs(r) for r in res)[len(res) // 2]
        return beta, w, med / 0.6745

    def _cv(self, X, y, k=5):
        errs = []
        for f in range(k):
            tr = [i for i in range(len(y)) if i % k != f]
            te = [i for i in range(len(y)) if i % k == f]
            beta, _, _ = self._fit([X[i] for i in tr], [y[i] for i in tr])
            for i in te:
                errs.append(abs(math.exp(y[i] - sum(a * b for a, b in zip(X[i], beta))) - 1))
        errs.sort()
        return errs[len(errs) // 2]

    def row(self, c):
        x = [0.0] * len(self.names)
        x[0] = 1.0
        x[1] = math.log(c["net"]) - self.lnm
        k = "mah:" + c["mahalle"]
        if k in self.idx:
            x[self.idx[k]] = 1.0
        if c["age"] and c["age"] != AGE_REF:
            x[self.idx["age:" + c["age"]]] = 1.0
        for f in ("furnished", "elevator", "parking"):
            if c[f] is True:
                x[self.idx[f]] = 1.0
        if c["floor"] and c["floor"] != FLOOR_REF:
            x[self.idx["floor:" + c["floor"]]] = 1.0
        return x

    def dot(self, x):
        return sum(a * b for a, b in zip(x, self.beta))

    def coef(self, name):
        return self.beta[self.idx[name]] if name in self.idx else 0.0

    def predict(self, c):
        return math.exp(self.dot(self.row(c)))

    def reprice(self, comp, target):
        """Move one comp to the target's attributes (keep its location)."""
        t = dict(target)
        t["mahalle"] = comp["mahalle"]
        return comp["rent"] * self.predict(t) / self.predict(comp)


def pct(x):
    return "%+.0f%%" % ((math.exp(x) - 1) * 100)


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--comps", required=True)
    ap.add_argument("--target", required=True, help="JSON object or @file")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    raw = open(a.comps, encoding="utf-8").read().strip()
    rows = json.loads(raw) if raw.startswith("[") else \
        [json.loads(l) for l in raw.splitlines() if l.strip()]
    comps = [normalise(r) for r in rows]
    tj = open(a.target[1:], encoding="utf-8").read() if a.target.startswith("@") else a.target
    tgt = normalise(json.loads(tj))
    for k, v in (("age", AGE_REF), ("floor", FLOOR_REF)):
        if tgt[k] is None:
            tgt[k] = v
    for k in ("furnished", "elevator", "parking"):
        if tgt[k] is None:
            tgt[k] = False

    m = Hedonic(comps)
    est = m.predict(tgt)
    lo, hi = est * math.exp(-1.28 * m.sd), est * math.exp(1.28 * m.sd)
    same = [c for c in m.comps if c["mahalle"] == tgt["mahalle"]]
    rep = sorted(((m.reprice(c, tgt), c) for c in same), key=lambda t: t[0])
    med_rep = rep[len(rep) // 2][0] if rep else None
    if same:
        loc = "mahalle düzeyi (%d ilan, ilçe ortalamasına göre %s)" % (
            len(same), pct(m.coef("mah:" + tgt["mahalle"])))
    else:
        loc = "mahallede kiralık ilan yok: ilçe ortalaması kullanıldı"

    br = [("Konum", loc)]
    br.append(("Büyüklük", "%d m² net (her %%10 büyüklük ≈ %s kira)"
               % (tgt["net"], pct(m.coef("ln_net") * math.log(1.1)))))
    br.append(("Bina yaşı", "%s yaş bandı: 6–10 yaşa göre %s" % (
        tgt["age"], pct(m.coef("age:" + tgt["age"])) if tgt["age"] != AGE_REF else "±0%")))
    for f, tr in (("furnished", "Eşyalı"), ("elevator", "Asansör"), ("parking", "Otopark")):
        br.append((tr, "%s (olsaydı/olmasaydı farkı %s)" % ("var" if tgt[f] else "yok", pct(m.coef(f)))))
    br.append(("Kat", "%s: ara kata göre %s" % (
        FLOOR_TR[tgt["floor"]],
        pct(m.coef("floor:" + tgt["floor"])) if tgt["floor"] != FLOOR_REF else "±0%")))

    out = {
        "estimate": round(est, -2), "range80": [round(lo, -2), round(hi, -2)],
        "same_mahalle_repriced_median": round(med_rep, -2) if med_rep else None,
        "n_comps": len(m.comps), "n_same_mahalle": len(same),
        "dropped_duplicates": m.n_dupes, "downweighted_outliers": m.n_down,
        "cv_median_abs_error": round(m.cv_mape, 3),
        "premiums": {n: round(math.exp(m.coef(n)) - 1, 3) for n in m.names
                     if not n.startswith("mah:") and n not in ("intercept",)},
        "breakdown": br,
        "same_mahalle": [{"id": c["id"], "url": c["url"], "rent": c["rent"],
                          "net": c["net"], "age": c["age"], "furnished": c["furnished"],
                          "floor": c["floor"], "repriced": round(r, -2)} for r, c in rep],
    }
    src = ("Hedonik kira tahmini (scripts/rent_estimate.py): %d kiralık ilan; mahalle düzeyi "
           "%d ilandan, yaş/eşya/asansör/otopark/kat etkileri ilçe genelinden; görmediği "
           "ilanlarda medyan hata %%%d. Tahmin %s TL (80%% aralık %s–%s)." % (
               len(m.comps), len(same), round(m.cv_mape * 100),
               f"{out['estimate']:,.0f}".replace(",", "."),
               f"{out['range80'][0]:,.0f}".replace(",", "."),
               f"{out['range80'][1]:,.0f}".replace(",", ".")))
    out["source_text"] = src
    if a.json:
        print(json.dumps(out, ensure_ascii=False, indent=1))
        return
    f = lambda v: f"{v:,.0f}".replace(",", ".")
    print("KİRA TAHMİNİ: %s TL/ay   (80%% aralık %s – %s)" % (f(est), f(lo), f(hi)))
    print("  Veri: %d ilan (%d kopya atıldı, %d aykırı ilanın ağırlığı düşürüldü). "
          "Model görmediği ilanlarda medyan %%%d yanılıyor." % (
              len(m.comps), m.n_dupes, m.n_down, round(m.cv_mape * 100)))
    for k, v in br:
        print("  %-10s %s" % (k, v))
    print("\nİLÇE GENELİNDEN ÖĞRENİLEN FARKLAR (6–10 yaş, eşyasız, asansörsüz, otoparksız ara kata göre):")
    print("  yaş: " + ", ".join("%s %s" % (a, pct(m.coef("age:" + a)) if a != AGE_REF else "%s ±0%%" % a)
                                 for a in AGE_BANDS).replace("±0% ±0%", "±0%"))
    print("  eşyalı %s · asansör %s · otopark %s · kot %s · giriş %s · bahçe %s · çatı %s" % (
        pct(m.coef("furnished")), pct(m.coef("elevator")), pct(m.coef("parking")),
        pct(m.coef("floor:kot")), pct(m.coef("floor:giris")), pct(m.coef("floor:bahce")),
        pct(m.coef("floor:cati"))))
    if rep:
        print("\nAYNI MAHALLEDEKİ İLANLAR, hedef evin özelliklerine taşınmış:")
        for r, c in rep:
            print("  %8s TL  → %8s TL   %3d m², %s yaş, %s, %s  %s" % (
                f(c["rent"]), f(r), c["net"], c["age"] or "?",
                "eşyalı" if c["furnished"] else "eşyasız",
                FLOOR_TR.get(c["floor"] or "ara"), c["url"] or c["id"]))
        print("  Medyan: %s TL" % f(med_rep))
    print("\n--source \"rent=%s\"" % src)


if __name__ == "__main__":
    main()
