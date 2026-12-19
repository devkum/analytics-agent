"""
core/stats.py: the statistics behind the "statistical lens" (Day 7). No AI, no extra libraries.

Every function here takes plain numbers and returns plain numbers. The tools (tools/stats_tools.py)
fetch the numbers with SQL and call these. Each one answers a question an analyst asks:

  describe(values)            what does the spread look like? percentiles, skew, the shape in words
  outlier_fences(values)      which values are unusual? (IQR fences and robust z, the two standard ways)
  welch_test(a, b)            are two averages really different, or is it noise? (Welch's t-test)
  proportion_test(...)        are two rates (late %, conversion %) really different? (two-proportion z-test)
  count_test(a, b, ...)       did a count really change, given normal random variation? (Poisson test)
  verdict(p)                  the p-value in words: "clear", "probably real", "could be noise"
  expected_range(history)     what range is normal for this metric, judged from its own past?
  pearson / spearman          do two things move together? (with "not a cause" always attached)

Analogy: the same checks a careful analyst does in Excel with T.TEST and PERCENTILE, written once
and tested, so the agent can't get the maths wrong.

A p-value, in plain words: if nothing had really changed, how often would random day-to-day noise
alone produce a difference at least this big? p = 0.01 means 1 time in 100: so it is very likely real.
"""

import math
from statistics import mean, median, pstdev, stdev

# ---------------------------------------------------------------------------
# Distributions (the bell curve and its cousins), written out so no library is needed
# ---------------------------------------------------------------------------


def normal_cdf(z: float) -> float:
    """Share of a standard bell curve below z."""
    return 0.5 * (1 + math.erf(z / math.sqrt(2)))


def _beta_cf(a: float, b: float, x: float) -> float:
    """Continued fraction for the incomplete beta function (Numerical Recipes, 'betacf')."""
    tiny, qab, qap, qam = 1e-300, a + b, a + 1, a - 1
    c, d = 1.0, 1 - qab * x / qap
    d = 1 / (d if abs(d) > tiny else tiny)
    h = d
    for m in range(1, 300):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1 + aa * d
        d = 1 / (d if abs(d) > tiny else tiny)
        c = 1 + aa / c if abs(1 + aa / c) > tiny else tiny
        h *= d * c
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1 + aa * d
        d = 1 / (d if abs(d) > tiny else tiny)
        c = 1 + aa / c if abs(1 + aa / c) > tiny else tiny
        step = d * c
        h *= step
        if abs(step - 1) < 3e-14:
            break
    return h


def incomplete_beta(a: float, b: float, x: float) -> float:
    """The regularised incomplete beta function I_x(a, b)."""
    if x <= 0:
        return 0.0
    if x >= 1:
        return 1.0
    front = math.exp(math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b) + a * math.log(x) + b * math.log(1 - x))
    if x < (a + 1) / (a + b + 2):
        return front * _beta_cf(a, b, x) / a
    return 1 - front * _beta_cf(b, a, 1 - x) / b


def t_two_sided_p(t: float, df: float) -> float:
    """Two-sided p-value for a t statistic (Student's t distribution)."""
    if df <= 0 or math.isnan(t):
        return 1.0
    return incomplete_beta(df / 2, 0.5, df / (df + t * t))


def t_critical(df: float, level: float = 0.95) -> float:
    """The t value that leaves (1 - level) in the two tails, found by halving the search range."""
    lo, hi = 0.0, 100.0
    for _ in range(80):
        mid = (lo + hi) / 2
        if t_two_sided_p(mid, df) > 1 - level:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


# ---------------------------------------------------------------------------
# Describing a set of numbers
# ---------------------------------------------------------------------------


def percentile(sorted_values: list[float], p: float) -> float:
    """Linear-interpolation percentile (the same method as Excel's PERCENTILE.INC and DuckDB's QUANTILE_CONT)."""
    if not sorted_values:
        return float("nan")
    k = (len(sorted_values) - 1) * p
    f, c = math.floor(k), math.ceil(k)
    return sorted_values[f] + (sorted_values[c] - sorted_values[f]) * (k - f)


def skewness(values: list[float]) -> float:
    """How lopsided the spread is: 0 = symmetric, > 1 = a long tail of high values, < -1 = of low values."""
    if len(values) < 3:
        return 0.0
    m, s = mean(values), pstdev(values)
    return 0.0 if s == 0 else sum(((v - m) / s) ** 3 for v in values) / len(values)


def shape_words(skew: float, mean_value: float, median_value: float) -> str:
    """The shape in words a manager understands, and which average to quote."""
    if abs(skew) < 0.5:
        return "roughly symmetric: the average and the median tell the same story"
    side = "high" if skew > 0 else "low"
    strength = "strongly" if abs(skew) >= 1 else "somewhat"
    return (f"{strength} lopsided, with a long tail of {side} values: the average is pulled "
            f"{'above' if mean_value > median_value else 'below'} the median, so the median is the fairer 'typical' value")


def outlier_fences(values: list[float]) -> dict:
    """
    Two standard ways to call a value unusual:
      IQR fences    below Q1 - 3 x IQR or above Q3 + 3 x IQR ("far out" in Tukey's terms).
                    IQR is the middle half's width (Q3 - Q1). 3 x IQR is strict: only clear outliers.
      robust z      how many 'typical deviations' a value is from the median, using the MAD
                    (median absolute deviation), which outliers can't inflate. Above 3.5 = outlier.
    A value counts as an outlier when both agree, so one method's blind spot doesn't flag normal values.
    """
    s = sorted(v for v in values if v is not None)
    if len(s) < 8:
        return {"n": len(s), "low_fence": None, "high_fence": None, "outliers": 0}
    q1, q3, med = percentile(s, 0.25), percentile(s, 0.75), percentile(s, 0.5)
    iqr = q3 - q1
    mad = median([abs(v - med) for v in s])
    # "Both agree": a value is past the IQR fence AND past robust z 3.5, so each fence is the wider of the two.
    # When one method can't work (IQR or MAD of 0, e.g. mostly identical values), the other decides alone.
    rz = 3.5 * mad / 0.6745
    if iqr > 0 and mad > 0:
        low, high = min(q1 - 3 * iqr, med - rz), max(q3 + 3 * iqr, med + rz)
    elif iqr > 0:
        low, high = q1 - 3 * iqr, q3 + 3 * iqr
    elif mad > 0:
        low, high = med - rz, med + rz
    else:
        return {"n": len(s), "median": med, "low_fence": None, "high_fence": None, "outliers": 0}
    flagged = [v for v in s if v < low or v > high]
    return {"n": len(s), "q1": q1, "q3": q3, "median": med, "iqr": iqr, "mad": mad,
            "low_fence": low, "high_fence": high, "outliers": len(flagged),
            "outlier_share_pct": round(100 * len(flagged) / len(s), 2),
            "outlier_values_sum": sum(flagged)}


def outlier_fences_from(q1, q3, med, mad) -> tuple[float, float] | None:
    """The same 'both rules agree' fences as outlier_fences, from summary numbers a database can compute."""
    if None in (q1, q3, med, mad):
        return None
    iqr, rz = q3 - q1, 3.5 * mad / 0.6745
    if iqr > 0 and mad > 0:
        return min(q1 - 3 * iqr, med - rz), max(q3 + 3 * iqr, med + rz)
    if iqr > 0:
        return q1 - 3 * iqr, q3 + 3 * iqr
    if mad > 0:
        return med - rz, med + rz
    return None


def robust_z(value: float, values: list[float]) -> float | None:
    """How unusual one value is against the others: (value - median) / (MAD / 0.6745)."""
    s = [v for v in values if v is not None]
    if len(s) < 4:
        return None
    med = median(s)
    mad = median([abs(v - med) for v in s])
    if mad == 0:
        sd = pstdev(s)
        return None if sd == 0 else (value - mean(s)) / sd
    return 0.6745 * (value - med) / mad


def describe(values: list[float]) -> dict:
    """Percentiles, spread, skew and shape in one go."""
    s = sorted(v for v in values if v is not None)
    if not s:
        return {"n": 0}
    m, med = mean(s), percentile(s, 0.5)
    skew = skewness(s)
    out = {"n": len(s), "mean": m, "median": med, "min": s[0], "max": s[-1],
           "p01": percentile(s, 0.01), "p05": percentile(s, 0.05), "p25": percentile(s, 0.25),
           "p75": percentile(s, 0.75), "p95": percentile(s, 0.95), "p99": percentile(s, 0.99),
           "std": stdev(s) if len(s) > 1 else 0.0, "skew": round(skew, 3), "shape": shape_words(skew, m, med)}
    top = sorted(s, reverse=True)[: max(1, len(s) // 100)]
    total = sum(s)
    out["top_1pct_share_of_total_pct"] = round(100 * sum(top) / total, 2) if total > 0 and s[0] >= 0 else None
    return out


# ---------------------------------------------------------------------------
# "Is it real?" tests
# ---------------------------------------------------------------------------


def verdict(p: float | None, what: str = "a difference this size") -> str:
    """The p-value in words. These are the words the report uses, so they stay the same everywhere."""
    if p is None:
        return "not tested"
    if p < 0.01:
        return "clear: very unlikely to be random noise"
    if p < 0.05:
        return "probably real: unlikely to be random noise"
    return f"could be noise: {what} happens by chance"


def welch_test(a: list[float], b: list[float]) -> dict:
    """
    Are the averages of two groups really different? Welch's t-test (does not assume equal spread).
    Returns the difference (b - a), its 95% confidence interval, and the p-value.
    """
    a, b = [x for x in a if x is not None], [x for x in b if x is not None]
    if len(a) < 2 or len(b) < 2:
        return {"method": "Welch t-test", "n_a": len(a), "n_b": len(b), "p_value": None,
                "verdict": "not enough data to test"}
    return welch_from_summary(mean(a), stdev(a) ** 2, len(a), mean(b), stdev(b) ** 2, len(b))


def welch_from_summary(ma: float, va: float, na: int, mb: float, vb: float, nb: int) -> dict:
    """Welch's t-test from each group's average, variance and size (what SQL's AVG, VAR_SAMP and COUNT give)."""
    if na < 2 or nb < 2 or None in (ma, mb, va, vb):
        return {"method": "Welch t-test", "n_a": na, "n_b": nb, "p_value": None, "verdict": "not enough data to test"}
    se2 = va / na + vb / nb
    diff = mb - ma
    if se2 == 0:
        p = 1.0 if diff == 0 else 0.0
        return {"method": "Welch t-test", "n_a": na, "n_b": nb, "mean_a": ma, "mean_b": mb,
                "difference": diff, "ci_low": diff, "ci_high": diff, "p_value": p, "verdict": verdict(p)}
    se = math.sqrt(se2)
    df = se2 ** 2 / ((va / na) ** 2 / (na - 1) + (vb / nb) ** 2 / (nb - 1))
    t = diff / se
    p = t_two_sided_p(t, df)
    half = t_critical(df) * se
    return {"method": "Welch t-test", "n_a": na, "n_b": nb, "mean_a": ma, "mean_b": mb,
            "difference": diff, "ci_low": diff - half, "ci_high": diff + half, "t": t, "df": df,
            "p_value": p, "verdict": verdict(p)}


def use_log_scale(n: int, negative: int, p10: float, p50: float, p90: float) -> bool:
    """
    Should outlier fences be set on the log scale? Yes for lopsided, (almost) never-negative numbers such as
    money, seats or usage, where many values are small and a few are big but normal. Lopsidedness comes from
    percentiles ((p90 + p10 - 2 x median) / (p90 - p10)), so the outliers being hunted can't fake it.
    """
    skew = (p90 + p10 - 2 * p50) / (p90 - p10) if p90 > p10 else 0
    return negative <= 0.01 * n and skew > 0.2


def proportion_test(hits_a: int, n_a: int, hits_b: int, n_b: int) -> dict:
    """Are two rates really different? Two-proportion z-test, with a 95% interval for the difference."""
    if min(n_a, n_b) == 0:
        return {"method": "two-proportion z-test", "p_value": None, "verdict": "not enough data to test"}
    pa, pb = hits_a / n_a, hits_b / n_b
    pooled = (hits_a + hits_b) / (n_a + n_b)
    se0 = math.sqrt(pooled * (1 - pooled) * (1 / n_a + 1 / n_b))
    diff = pb - pa
    p = 1.0 if se0 == 0 else 2 * (1 - normal_cdf(abs(diff) / se0))
    se = math.sqrt(pa * (1 - pa) / n_a + pb * (1 - pb) / n_b)
    return {"method": "two-proportion z-test", "n_a": n_a, "n_b": n_b, "rate_a": pa, "rate_b": pb,
            "difference": diff, "ci_low": diff - 1.96 * se, "ci_high": diff + 1.96 * se,
            "p_value": p, "verdict": verdict(p)}


def count_test(count_a: float, count_b: float, exposure_a: float = 1, exposure_b: float = 1) -> dict:
    """
    Did a count really change? Treats counts as Poisson (random arrivals, like orders or tickets), and
    compares the rate per unit of exposure (per day, so 31-day and 30-day months compare fairly).
    """
    if count_a + count_b == 0 or exposure_a <= 0 or exposure_b <= 0:
        return {"method": "Poisson rate test", "p_value": None, "verdict": "not enough data to test"}
    ra, rb = count_a / exposure_a, count_b / exposure_b
    se = math.sqrt(count_a / exposure_a ** 2 + count_b / exposure_b ** 2)
    z = 0 if se == 0 else (rb - ra) / se
    p = 2 * (1 - normal_cdf(abs(z)))
    return {"method": "Poisson rate test", "count_a": count_a, "count_b": count_b, "rate_a": ra, "rate_b": rb,
            "difference": rb - ra, "ci_low": rb - ra - 1.96 * se, "ci_high": rb - ra + 1.96 * se,
            "p_value": p, "verdict": verdict(p)}


# ---------------------------------------------------------------------------
# Baselines and relationships
# ---------------------------------------------------------------------------


def expected_range(history: list[float], value: float, width: float = 3.0) -> dict:
    """
    What is normal for this metric, judged from its own recent past? The typical value is the median of
    the history; the normal range is median +- 3 (width) robust deviations (MAD-based), which a single odd period
    can't stretch. Says whether the new value sits outside it, and how far.
    """
    h = [v for v in history if v is not None]
    if len(h) < 4:
        return {"periods": len(h), "verdict": "not enough history (need at least 4 earlier periods)"}
    med = median(h)
    mad = median([abs(v - med) for v in h])
    spread = mad / 0.6745 if mad > 0 else (pstdev(h) or abs(med) * 0.01 or 1)
    low, high = med - width * spread, med + width * spread
    z = (value - med) / spread
    inside = low <= value <= high
    return {"periods": len(h), "typical": med, "low": low, "high": high, "value": value, "robust_z": round(z, 2),
            "outside": not inside,
            "verdict": ("within the normal range" if inside else
                        f"outside the normal range ({'above' if value > high else 'below'} it)")}


def pearson(x: list[float], y: list[float]) -> dict:
    """Do two things move together in a straight line? r from -1 to 1, with a p-value."""
    pairs = [(a, b) for a, b in zip(x, y) if a is not None and b is not None]
    n = len(pairs)
    if n < 4:
        return {"n": n, "r": None, "p_value": None, "verdict": "not enough data to test"}
    xs, ys = [a for a, _ in pairs], [b for _, b in pairs]
    mx, my = mean(xs), mean(ys)
    sxy = sum((a - mx) * (b - my) for a, b in pairs)
    sxx, syy = sum((a - mx) ** 2 for a in xs), sum((b - my) ** 2 for b in ys)
    if sxx == 0 or syy == 0:
        return {"n": n, "r": None, "p_value": None, "verdict": "one of the two does not vary"}
    r = max(-1.0, min(1.0, sxy / math.sqrt(sxx * syy)))
    t = r * math.sqrt((n - 2) / max(1e-12, 1 - r * r))
    p = t_two_sided_p(t, n - 2)
    return {"n": n, "r": r, "p_value": p, "verdict": verdict(p, "a link this strong"), "strength": strength_words(r)}


def ranks(values: list[float]) -> list[float]:
    """Rank positions, ties sharing the average rank."""
    order = sorted(range(len(values)), key=lambda i: values[i])
    out = [0.0] * len(values)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and values[order[j + 1]] == values[order[i]]:
            j += 1
        for k in range(i, j + 1):
            out[order[k]] = (i + j) / 2 + 1
        i = j + 1
    return out


def spearman(x: list[float], y: list[float]) -> dict:
    """Do two things rise and fall together, in any shape? Pearson on the ranks; ignores outliers' size."""
    pairs = [(a, b) for a, b in zip(x, y) if a is not None and b is not None]
    out = pearson(ranks([a for a, _ in pairs]), ranks([b for _, b in pairs]))
    out["method"] = "Spearman rank correlation"
    return out


def strength_words(r: float) -> str:
    a = abs(r)
    word = "very weak" if a < 0.2 else "weak" if a < 0.4 else "moderate" if a < 0.6 else "strong" if a < 0.8 else "very strong"
    return f"{word} {'positive' if r > 0 else 'negative'} (when one is higher, the other tends to be {'higher' if r > 0 else 'lower'})"
