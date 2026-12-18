from datetime import date, timedelta
import math
import statistics


def _betacf(a: float, b: float, x: float) -> float:
    max_iter = 200
    eps = 3e-7
    fpmin = 1e-30
    qab = a + b
    qap = a + 1.0
    qam = a - 1.0
    c = 1.0
    d = 1.0 - qab * x / qap
    if abs(d) < fpmin:
        d = fpmin
    d = 1.0 / d
    h = d
    for m in range(1, max_iter + 1):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1.0 + aa * d
        if abs(d) < fpmin:
            d = fpmin
        c = 1.0 + aa / c
        if abs(c) < fpmin:
            c = fpmin
        d = 1.0 / d
        h *= d * c
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d
        if abs(d) < fpmin:
            d = fpmin
        c = 1.0 + aa / c
        if abs(c) < fpmin:
            c = fpmin
        d = 1.0 / d
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < eps:
            break
    return h


def _betainc(a: float, b: float, x: float) -> float:
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    bt = math.exp(
        math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b) + a * math.log(x) + b * math.log(1.0 - x)
    )
    if x < (a + 1.0) / (a + b + 2.0):
        return bt * _betacf(a, b, x) / a
    return 1.0 - bt * _betacf(b, a, 1.0 - x) / b


def _pearson_p(r: float, n: int) -> float | None:
    if n < 3:
        return None
    if abs(r) >= 1.0:
        return 0.0
    df = n - 2
    t_sq = df * (r * r) / (1.0 - r * r)
    x = df / (df + t_sq)
    return min(1.0, max(0.0, _betainc(0.5 * df, 0.5, x)))


def _ranks(values: list[float]) -> list[float]:
    indexed = sorted(enumerate(values), key=lambda kv: kv[1])
    out = [0.0] * len(values)
    i = 0
    while i < len(indexed):
        j = i + 1
        while j < len(indexed) and indexed[j][1] == indexed[i][1]:
            j += 1
        avg_rank = (i + j - 1) / 2.0 + 1.0
        for k in range(i, j):
            out[indexed[k][0]] = avg_rank
        i = j
    return out


def _pearson_r(xs: list[float], ys: list[float]) -> float | None:
    n = len(xs)
    if n < 2:
        return None
    mx = sum(xs) / n
    my = sum(ys) / n
    num = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    den_x = math.sqrt(sum((x - mx) ** 2 for x in xs))
    den_y = math.sqrt(sum((y - my) ** 2 for y in ys))
    if den_x == 0.0 or den_y == 0.0:
        return None
    return max(-1.0, min(1.0, num / (den_x * den_y)))


def align_series(
    series_a: list[tuple[str, float | None]],
    series_b: list[tuple[str, float | None]],
    lag_days: int = 0,
) -> list[dict]:
    map_b: dict[str, float] = {}
    for day_str, val in series_b:
        if day_str and val is not None:
            map_b[str(day_str)[:10]] = float(val)

    pairs: list[dict] = []
    seen_days: set[str] = set()
    for day_str, val_a in series_a:
        if not day_str or val_a is None:
            continue
        day_a = str(day_str)[:10]
        if day_a in seen_days:
            continue
        seen_days.add(day_a)
        try:
            target_day = (date.fromisoformat(day_a) + timedelta(days=lag_days)).isoformat()
        except ValueError:
            continue
        if target_day in map_b:
            pairs.append({
                "day": day_a,
                "target_day": target_day,
                "a": float(val_a),
                "b": map_b[target_day],
            })
    pairs.sort(key=lambda p: p["day"])
    return pairs


def compute_correlation(pairs: list[dict]) -> dict:
    n = len(pairs)
    if n == 0:
        return {
            "n": 0,
            "pearson_r": None,
            "pearson_p": None,
            "spearman_rho": None,
            "spearman_p": None,
            "mean_a": None,
            "mean_b": None,
            "std_a": None,
            "std_b": None,
            "slope": None,
            "intercept": None,
            "verdict": "no overlapping days",
        }

    xs = [p["a"] for p in pairs]
    ys = [p["b"] for p in pairs]
    mean_a = sum(xs) / n
    mean_b = sum(ys) / n
    std_a = statistics.stdev(xs) if n > 1 else 0.0
    std_b = statistics.stdev(ys) if n > 1 else 0.0

    r = _pearson_r(xs, ys)
    p_val = _pearson_p(r, n) if r is not None else None
    rho = _pearson_r(_ranks(xs), _ranks(ys))
    rho_p = _pearson_p(rho, n) if rho is not None else None

    slope = None
    intercept = None
    if n >= 2:
        var_x = sum((x - mean_a) ** 2 for x in xs)
        if var_x > 0:
            slope = sum((x - mean_a) * (y - mean_b) for x, y in zip(xs, ys)) / var_x
            intercept = mean_b - slope * mean_a

    if n < 8:
        verdict = f"insufficient sample size (n={n}); treat any pattern as noise"
    elif r is None or (p_val is not None and p_val >= 0.05 and (rho_p is None or rho_p >= 0.05)):
        verdict = "no reliable relationship"
    elif abs(r) < 0.25:
        verdict = "no meaningful relationship (negligible effect size)"
    elif abs(r) < 0.5:
        direction = "positive" if r > 0 else "negative"
        verdict = f"weak-to-moderate {direction} relationship"
    else:
        direction = "positive" if r > 0 else "negative"
        verdict = f"moderate-to-strong {direction} relationship"

    return {
        "n": n,
        "pearson_r": round(r, 4) if r is not None else None,
        "pearson_p": round(p_val, 4) if p_val is not None else None,
        "spearman_rho": round(rho, 4) if rho is not None else None,
        "spearman_p": round(rho_p, 4) if rho_p is not None else None,
        "mean_a": round(mean_a, 3),
        "mean_b": round(mean_b, 3),
        "std_a": round(std_a, 3),
        "std_b": round(std_b, 3),
        "slope": round(slope, 4) if slope is not None else None,
        "intercept": round(intercept, 4) if intercept is not None else None,
        "verdict": verdict,
    }
