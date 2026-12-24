#!/usr/bin/env python3
"""纯 Python 3 标准库统计计算核心引擎（零第三方依赖）。

提供高精度连续分布函数（正态、t、卡方、F、不完全 Beta/Gamma）、
正态性检验（Shapiro-Wilk AS R94、D'Agostino-Pearson K²、Jarque-Bera）、
方差齐性检验（Brown-Forsythe、Levene）、参数与非参数假设检验、
效应量、置信区间（含确定性 Bootstrap）、多重比较校正、相关分析、
简单与多元 OLS 线性回归、列联表分析（卡方/Yates/Fisher 精确检验）
以及透明规则驱动的检验方法自动选择器。
"""

from __future__ import annotations

import math
import random
from collections import Counter
from typing import Any, Dict, List, Optional, Sequence, Tuple

__version__ = "1.0.0"

_SQRT2 = math.sqrt(2.0)
_LOG_SQRT_2PI = 0.5 * math.log(2.0 * math.pi)
_EPS = 1e-12


# ---------------------------------------------------------------------------
# 基础数学与概率分布函数
# ---------------------------------------------------------------------------

def _polyval_asc(coeffs: Sequence[float], x: float) -> float:
    """按升幂系数 c[0] + c[1]*x + c[2]*x^2 + ... 求值。"""
    acc = 0.0
    for c in reversed(coeffs):
        acc = acc * x + c
    return acc


def norm_cdf(z: float) -> float:
    return 0.5 * math.erfc(-z / _SQRT2)


def norm_sf(z: float) -> float:
    return 0.5 * math.erfc(z / _SQRT2)


def norm_ppf(p: float) -> float:
    """标准正态分布分位函数（Acklam 有理逼近 + 一步牛顿修正）。"""
    if p <= 0.0:
        return -math.inf
    if p >= 1.0:
        return math.inf
    if p == 0.5:
        return 0.0

    a = (
        -3.969683028665376e01,
        2.209460984245205e02,
        -2.759285104469687e02,
        1.383577518672690e02,
        -3.066479806614716e01,
        2.506628277459239e00,
    )
    b = (
        -5.447609879822406e01,
        1.615858368580409e02,
        -1.556989798598866e02,
        6.680131188771972e01,
        -1.328068155288572e01,
    )
    c = (
        -7.784894002430293e-03,
        -3.223964580411365e-01,
        -2.400758277161838e00,
        -2.549732539343734e00,
        4.374664141464968e00,
        2.938163982698783e00,
    )
    d = (
        7.784695709041462e-03,
        3.224671290700398e-01,
        2.445134137142996e00,
        3.754408661907416e00,
    )

    p_low = 0.02425
    p_high = 1.0 - p_low
    if p < p_low:
        q = math.sqrt(-2.0 * math.log(p))
        x = (((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]) / (
            (((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1.0
        )
    elif p <= p_high:
        q = p - 0.5
        r = q * q
        x = (((((a[0] * r + a[1]) * r + a[2]) * r + a[3]) * r + a[4]) * r + a[5]) * q / (
            ((((b[0] * r + b[1]) * r + b[2]) * r + b[3]) * r + b[4]) * r + 1.0
        )
    else:
        q = math.sqrt(-2.0 * math.log(1.0 - p))
        x = -(((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]) / (
            (((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1.0
        )

    # 一步牛顿修正至接近双精度极限
    err = norm_cdf(x) - p
    pdf = math.exp(-0.5 * x * x - _LOG_SQRT_2PI)
    if pdf > 0.0:
        x -= err / pdf
    return x


def _gammainc_series(a: float, x: float) -> float:
    gln = math.lgamma(a)
    ap = a
    summ = 1.0 / a
    delt = summ
    for _ in range(300):
        ap += 1.0
        delt *= x / ap
        summ += delt
        if abs(delt) < abs(summ) * 1e-14:
            break
    val = summ * math.exp(-x + a * math.log(x) - gln)
    return min(1.0, max(0.0, val))


def _gammainc_cf(a: float, x: float) -> float:
    gln = math.lgamma(a)
    fpmin = 1e-300
    b = x + 1.0 - a
    c = 1.0 / fpmin
    d = 1.0 / b if abs(b) > fpmin else 1.0 / fpmin
    h = d
    for i in range(1, 300):
        an = -i * (i - a)
        b += 2.0
        d = an * d + b
        if abs(d) < fpmin:
            d = fpmin
        c = b + an / c
        if abs(c) < fpmin:
            c = fpmin
        d = 1.0 / d
        delt = d * c
        h *= delt
        if abs(delt - 1.0) < 1e-14:
            break
    val = math.exp(-x + a * math.log(x) - gln) * h
    return min(1.0, max(0.0, val))


def gammainc_p(a: float, x: float) -> float:
    """正则化下不完全 Gamma 函数 P(a, x)。"""
    if a <= 0.0:
        raise ValueError("a must be > 0")
    if x <= 0.0:
        return 0.0
    if x < a + 1.0:
        return _gammainc_series(a, x)
    return 1.0 - _gammainc_cf(a, x)


def gammainc_q(a: float, x: float) -> float:
    """正则化上不完全 Gamma 函数 Q(a, x) = 1 - P(a, x)。"""
    if a <= 0.0:
        raise ValueError("a must be > 0")
    if x <= 0.0:
        return 1.0
    if x < a + 1.0:
        return 1.0 - _gammainc_series(a, x)
    return _gammainc_cf(a, x)


def chi2_cdf(x: float, df: float) -> float:
    if df <= 0.0:
        return math.nan
    return gammainc_p(df / 2.0, max(0.0, x) / 2.0)


def chi2_sf(x: float, df: float) -> float:
    if df <= 0.0:
        return math.nan
    return gammainc_q(df / 2.0, max(0.0, x) / 2.0)


def chi2_ppf(p: float, df: float) -> float:
    if p <= 0.0:
        return 0.0
    if p >= 1.0:
        return math.inf
    z = norm_ppf(p)
    # Wilson-Hilferty 初值
    h = 2.0 / (9.0 * df)
    x = df * max(1e-6, (1.0 - h + z * math.sqrt(h))) ** 3
    lo = 0.0
    hi = max(x * 2.0, df + 10.0 * math.sqrt(2.0 * df) + 20.0)
    while chi2_cdf(hi, df) < p:
        hi *= 2.0
    for _ in range(120):
        mid = 0.5 * (lo + hi)
        if chi2_cdf(mid, df) < p:
            lo = mid
        else:
            hi = mid
        if hi - lo <= 1e-12 * max(1.0, mid):
            break
    return 0.5 * (lo + hi)


def _betacf(x: float, a: float, b: float) -> float:
    fpmin = 1e-300
    qab = a + b
    qap = a + 1.0
    qam = a - 1.0
    c = 1.0
    d = 1.0 - qab * x / qap
    if abs(d) < fpmin:
        d = fpmin
    d = 1.0 / d
    h = d
    for m in range(1, 300):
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
        delt = d * c
        h *= delt
        if abs(delt - 1.0) < 1e-14:
            break
    return h


def betainc_reg(x: float, a: float, b: float) -> float:
    """正则化不完全 Beta 函数 I_x(a, b)。"""
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    log_bt = (
        math.lgamma(a + b)
        - math.lgamma(a)
        - math.lgamma(b)
        + a * math.log(x)
        + b * math.log(1.0 - x)
    )
    if log_bt < -740.0:
        bt = 0.0
    else:
        bt = math.exp(log_bt)
    if x < (a + 1.0) / (a + b + 2.0):
        val = bt * _betacf(x, a, b) / a
    else:
        val = 1.0 - bt * _betacf(1.0 - x, b, a) / b
    return min(1.0, max(0.0, val))


def t_cdf(t: float, df: float) -> float:
    if math.isnan(t) or math.isnan(df) or df <= 0.0:
        return math.nan
    if math.isinf(t):
        return 1.0 if t > 0 else 0.0
    x = df / (df + t * t)
    ib = betainc_reg(x, 0.5 * df, 0.5)
    if t >= 0.0:
        return 1.0 - 0.5 * ib
    return 0.5 * ib


def t_sf_two_sided(abs_t: float, df: float) -> float:
    if math.isnan(abs_t) or math.isnan(df) or df <= 0.0:
        return math.nan
    if math.isinf(abs_t):
        return 0.0
    x = df / (df + abs_t * abs_t)
    return betainc_reg(x, 0.5 * df, 0.5)


def t_ppf(p: float, df: float) -> float:
    """Student's t 分位函数（支持任意正实数自由度）。"""
    if p <= 0.0:
        return -math.inf
    if p >= 1.0:
        return math.inf
    if abs(p - 0.5) < 1e-15:
        return 0.0
    if df > 1e6:
        return norm_ppf(p)
    sign = 1.0 if p > 0.5 else -1.0
    target = 2.0 * (1.0 - p) if p > 0.5 else 2.0 * p  # 双侧尾概率
    lo = 0.0
    hi = max(4.0, abs(norm_ppf(1.0 - target / 2.0)) * 2.0)
    while t_sf_two_sided(hi, df) > target:
        hi *= 2.0
        if hi > 1e12:
            break
    for _ in range(120):
        mid = 0.5 * (lo + hi)
        if t_sf_two_sided(mid, df) > target:
            lo = mid
        else:
            hi = mid
        if hi - lo <= 1e-12 * max(1.0, mid):
            break
    return sign * 0.5 * (lo + hi)


def f_cdf(x: float, d1: float, d2: float) -> float:
    if d1 <= 0.0 or d2 <= 0.0 or math.isnan(x):
        return math.nan
    if x <= 0.0:
        return 0.0
    u = (d1 * x) / (d1 * x + d2)
    return betainc_reg(u, 0.5 * d1, 0.5 * d2)


def f_sf(x: float, d1: float, d2: float) -> float:
    if d1 <= 0.0 or d2 <= 0.0 or math.isnan(x):
        return math.nan
    if x <= 0.0:
        return 1.0
    u = d2 / (d1 * x + d2)
    return betainc_reg(u, 0.5 * d2, 0.5 * d1)


def f_ppf(p: float, d1: float, d2: float) -> float:
    if p <= 0.0:
        return 0.0
    if p >= 1.0:
        return math.inf
    lo = 0.0
    hi = 4.0
    while f_cdf(hi, d1, d2) < p:
        hi *= 2.0
        if hi > 1e12:
            break
    for _ in range(120):
        mid = 0.5 * (lo + hi)
        if f_cdf(mid, d1, d2) < p:
            lo = mid
        else:
            hi = mid
        if hi - lo <= 1e-11 * max(1.0, mid):
            break
    return 0.5 * (lo + hi)


# ---------------------------------------------------------------------------
# 辅助统计工具
# ---------------------------------------------------------------------------

def _clean_floats(values: Sequence[float]) -> List[float]:
    return [float(v) for v in values if v is not None and not math.isnan(float(v)) and math.isfinite(float(v))]


def quantile(sorted_vals: Sequence[float], q: float) -> float:
    """线性插值分位数（R type 7 / NumPy / pandas 默认口径）。"""
    n = len(sorted_vals)
    if n == 0:
        return math.nan
    if n == 1:
        return float(sorted_vals[0])
    pos = q * (n - 1)
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    if lo == hi:
        return float(sorted_vals[lo])
    frac = pos - lo
    return float(sorted_vals[lo] * (1.0 - frac) + sorted_vals[hi] * frac)


def mean_val(xs: Sequence[float]) -> float:
    return math.fsum(xs) / len(xs) if xs else math.nan


def var_sample(xs: Sequence[float], ddof: int = 1) -> float:
    n = len(xs)
    if n <= ddof:
        return math.nan
    mu = mean_val(xs)
    return math.fsum((x - mu) ** 2 for x in xs) / (n - ddof)


def sd_sample(xs: Sequence[float], ddof: int = 1) -> float:
    v = var_sample(xs, ddof=ddof)
    return math.sqrt(v) if not math.isnan(v) and v >= 0.0 else math.nan


def average_ranks(xs: Sequence[float]) -> Tuple[List[float], List[int]]:
    """返回 1-based 平均秩以及结（ties）频次列表。"""
    n = len(xs)
    idx = sorted(range(n), key=lambda i: xs[i])
    ranks = [0.0] * n
    tie_counts: List[int] = []
    i = 0
    while i < n:
        j = i
        vi = xs[idx[i]]
        while j + 1 < n and xs[idx[j + 1]] == vi:
            j += 1
        avg_r = 0.5 * (i + j) + 1.0
        count = j - i + 1
        for k in range(i, j + 1):
            ranks[idx[k]] = avg_r
        if count > 1:
            tie_counts.append(count)
        i = j + 1
    return ranks, tie_counts


def skewness_kurtosis(xs: Sequence[float]) -> Tuple[Optional[float], Optional[float]]:
    """调整后的 Fisher-Pearson 偏度 G1 与超额峰度 G2。"""
    n = len(xs)
    if n < 3:
        return None, None
    mu = mean_val(xs)
    m2 = math.fsum((x - mu) ** 2 for x in xs) / n
    if m2 <= 0.0:
        return 0.0, 0.0
    m3 = math.fsum((x - mu) ** 3 for x in xs) / n
    g1_raw = m3 / (m2 ** 1.5)
    g1 = math.sqrt(n * (n - 1)) / (n - 2) * g1_raw
    if n < 4:
        return g1, None
    m4 = math.fsum((x - mu) ** 4 for x in xs) / n
    g2_raw = m4 / (m2 * m2) - 3.0
    g2 = ((n - 1) / ((n - 2) * (n - 3))) * ((n + 1) * g2_raw + 6.0)
    return g1, g2


def bootstrap_ci(
    data: Sequence[float],
    stat_fn,
    ci_level: float = 0.95,
    n_boot: int = 2000,
    seed: int = 42,
) -> Tuple[Optional[float], Optional[float]]:
    """确定性种子百分位 Bootstrap 置信区间。"""
    xs = list(data)
    n = len(xs)
    if n < 2 or n_boot < 100:
        return None, None
    rng = random.Random(seed)
    boots: List[float] = []
    for _ in range(n_boot):
        sample = [xs[rng.randrange(n)] for _ in range(n)]
        val = stat_fn(sample)
        if val is not None and math.isfinite(val):
            boots.append(float(val))
    if len(boots) < max(50, int(0.5 * n_boot)):
        return None, None
    boots.sort()
    alpha = 1.0 - ci_level
    return quantile(boots, alpha / 2.0), quantile(boots, 1.0 - alpha / 2.0)


def bootstrap_two_group_ci(
    g1: Sequence[float],
    g2: Sequence[float],
    stat_fn,
    ci_level: float = 0.95,
    n_boot: int = 2000,
    seed: int = 42,
) -> Tuple[Optional[float], Optional[float]]:
    x1 = list(g1)
    x2 = list(g2)
    n1, n2 = len(x1), len(x2)
    if n1 < 2 or n2 < 2 or n_boot < 100:
        return None, None
    rng = random.Random(seed)
    boots: List[float] = []
    for _ in range(n_boot):
        s1 = [x1[rng.randrange(n1)] for _ in range(n1)]
        s2 = [x2[rng.randrange(n2)] for _ in range(n2)]
        val = stat_fn(s1, s2)
        if val is not None and math.isfinite(val):
            boots.append(float(val))
    if len(boots) < max(50, int(0.5 * n_boot)):
        return None, None
    boots.sort()
    alpha = 1.0 - ci_level
    return quantile(boots, alpha / 2.0), quantile(boots, 1.0 - alpha / 2.0)


# ---------------------------------------------------------------------------
# 描述统计与异常值检测
# ---------------------------------------------------------------------------

def descriptive_stats(
    values: Sequence[float],
    ci_level: float = 0.95,
    seed: int = 42,
    n_boot: int = 2000,
) -> Dict[str, Any]:
    xs = _clean_floats(values)
    n = len(xs)
    if n == 0:
        return {"n": 0, "status": "empty"}
    s = sorted(xs)
    mu = mean_val(xs)
    med = quantile(s, 0.5)
    q1 = quantile(s, 0.25)
    q3 = quantile(s, 0.75)
    iqr = q3 - q1
    sd = sd_sample(xs, ddof=1) if n >= 2 else 0.0
    var = var_sample(xs, ddof=1) if n >= 2 else 0.0
    sd_pop = sd_sample(xs, ddof=0)
    sem = sd / math.sqrt(n) if n >= 2 else None
    cv_pct = (sd / abs(mu) * 100.0) if (n >= 2 and abs(mu) > _EPS) else None
    skew, kurt = skewness_kurtosis(xs)

    trim_k = int(math.floor(n * 0.1))
    trimmed = mean_val(s[trim_k : n - trim_k]) if (n - 2 * trim_k) >= 1 else mu

    if n >= 2 and sd > 0.0:
        t_crit = t_ppf(0.5 + ci_level / 2.0, n - 1)
        mean_ci = [mu - t_crit * sem, mu + t_crit * sem]
    elif n >= 2 and sd == 0.0:
        mean_ci = [mu, mu]
    else:
        mean_ci = None

    med_ci = None
    if n >= 4:
        lo, hi = bootstrap_ci(
            xs,
            lambda b: quantile(sorted(b), 0.5),
            ci_level=ci_level,
            n_boot=min(n_boot, 2000),
            seed=seed,
        )
        if lo is not None and hi is not None:
            med_ci = [lo, hi]

    return {
        "n": n,
        "status": "ok" if n >= 2 else "single_observation",
        "mean": mu,
        "trimmed_mean_10pct": trimmed,
        "median": med,
        "sd_sample": sd if n >= 2 else None,
        "sd_population": sd_pop,
        "variance_sample": var if n >= 2 else None,
        "sem": sem,
        "cv_percent": cv_pct,
        "min": s[0],
        "p05": quantile(s, 0.05),
        "p10": quantile(s, 0.10),
        "q1": q1,
        "q3": q3,
        "p90": quantile(s, 0.90),
        "p95": quantile(s, 0.95),
        "max": s[-1],
        "range": s[-1] - s[0],
        "iqr": iqr,
        "skewness_g1": skew,
        "excess_kurtosis_g2": kurt,
        "ci_level": ci_level,
        "mean_ci": mean_ci,
        "median_ci_bootstrap": med_ci,
        "ci_note": "均值的置信区间估计总体均值的不确定性，不代表单个观测值的取值范围。",
    }


def detect_outliers(
    values: Sequence[float],
    method: str = "iqr",
    iqr_k: float = 1.5,
    z_threshold: float = 3.5,
) -> Dict[str, Any]:
    """返回异常值索引与阈值（不删除原值）。"""
    xs = list(values)
    valid = [(i, float(v)) for i, v in enumerate(xs) if v is not None and math.isfinite(float(v))]
    n = len(valid)
    if n < 4:
        return {"method": method, "n_checked": n, "status": "insufficient_n", "outlier_indices": [], "extreme_indices": []}

    vals = [v for _, v in valid]
    s = sorted(vals)
    q1, q3 = quantile(s, 0.25), quantile(s, 0.75)
    iqr = q3 - q1
    med = quantile(s, 0.5)
    mad = quantile(sorted(abs(v - med) for v in vals), 0.5)
    mu = mean_val(vals)
    sd = sd_sample(vals, ddof=1)

    mild_idx: List[int] = []
    extreme_idx: List[int] = []
    bounds: Dict[str, Optional[float]] = {}
    note = ""

    if method == "iqr":
        lo = q1 - iqr_k * iqr
        hi = q3 + iqr_k * iqr
        ext_lo = q1 - 3.0 * iqr
        ext_hi = q3 + 3.0 * iqr
        bounds = {"lower": lo, "upper": hi, "extreme_lower": ext_lo, "extreme_upper": ext_hi, "q1": q1, "q3": q3, "iqr": iqr}
        if iqr == 0.0:
            note = "IQR 为 0（超过半数观测取值相同），Tukey 围栏可能过于敏感，已标记供人工复核。"
        for idx, v in valid:
            if v < ext_lo or v > ext_hi:
                extreme_idx.append(idx)
                mild_idx.append(idx)
            elif v < lo or v > hi:
                mild_idx.append(idx)
    elif method == "modified_z":
        bounds = {"median": med, "mad": mad, "threshold": z_threshold}
        if mad == 0.0:
            note = "MAD 为 0，修正 Z 分数无法定义；改用 IQR 围栏兜底核查。"
            return detect_outliers(values, method="iqr", iqr_k=iqr_k, z_threshold=z_threshold)
        for idx, v in valid:
            mz = 0.67448975 * (v - med) / mad
            if abs(mz) > z_threshold:
                mild_idx.append(idx)
            if abs(mz) > z_threshold * 1.5:
                extreme_idx.append(idx)
    else:  # standard z
        bounds = {"mean": mu, "sd": sd, "threshold": z_threshold}
        if not sd or sd == 0.0:
            note = "标准差为 0，无离散度。"
        else:
            for idx, v in valid:
                z = (v - mu) / sd
                if abs(z) > z_threshold:
                    mild_idx.append(idx)
                if abs(z) > z_threshold + 1.0:
                    extreme_idx.append(idx)

    return {
        "method": method,
        "n_checked": n,
        "status": "ok",
        "bounds": bounds,
        "n_outliers": len(mild_idx),
        "n_extreme": len(extreme_idx),
        "outlier_indices": mild_idx,
        "extreme_indices": extreme_idx,
        "note": note,
    }


# ---------------------------------------------------------------------------
# 正态性与方差齐性假设检验
# ---------------------------------------------------------------------------

def shapiro_wilk(values: Sequence[float]) -> Dict[str, Any]:
    """Shapiro-Wilk 正态性检验（Royston AS R94 近似算法，支持 3 <= n <= 5000）。"""
    xs = _clean_floats(values)
    n = len(xs)
    if n < 3:
        return {"test": "Shapiro-Wilk", "n": n, "status": "insufficient_n", "W": None, "p_value": None}
    if n > 5000:
        return {
            "test": "Shapiro-Wilk",
            "n": n,
            "status": "n_exceeds_5000",
            "W": None,
            "p_value": None,
            "note": "n > 5000 超出 Shapiro-Wilk AS R94 适用范围，请结合 D'Agostino-Pearson、偏度/峰度与 Q-Q 图判断。",
        }
    s = sorted(xs)
    rng_val = s[-1] - s[0]
    if rng_val == 0.0:
        return {"test": "Shapiro-Wilk", "n": n, "status": "zero_variance", "W": None, "p_value": None}

    # 标准化防止数值溢出
    mu = mean_val(s)
    sd = math.sqrt(math.fsum((v - mu) ** 2 for v in s) / n)
    if sd == 0.0:
        return {"test": "Shapiro-Wilk", "n": n, "status": "zero_variance", "W": None, "p_value": None}
    z = [(v - mu) / sd for v in s]

    m = [norm_ppf((i + 1 - 0.375) / (n + 0.25)) for i in range(n)]
    m_ss = math.fsum(mi * mi for mi in m)
    m_norm = math.sqrt(m_ss)

    a = [0.0] * n
    if n == 3:
        a[0] = -math.sqrt(0.5)
        a[1] = 0.0
        a[2] = math.sqrt(0.5)
        s_val = sum(a[i] * z[i] for i in range(n))
        z_ss = sum(zi * zi for zi in z)
        w = (s_val * s_val) / z_ss
        w = min(1.0, max(0.75, w))
        p_val = (6.0 / math.pi) * (math.asin(math.sqrt(w)) - math.asin(math.sqrt(0.75)))
        p_val = min(1.0, max(0.0, p_val))
        return {"test": "Shapiro-Wilk", "n": n, "status": "ok", "W": w, "p_value": p_val}

    u = 1.0 / math.sqrt(n)
    c1 = (0.0, 0.221157, -0.147981, -2.071190, 4.434685, -2.706056)
    c2 = (0.0, 0.042981, -0.293762, -1.752461, 5.682633, -3.582633)
    a[-1] = m[-1] / m_norm + _polyval_asc(c1, u)
    a[0] = -a[-1]

    if n <= 5:
        phi = (m_ss - 2.0 * m[-1] ** 2) / (1.0 - 2.0 * a[-1] ** 2)
        for i in range(1, n - 1):
            a[i] = m[i] / math.sqrt(phi)
    else:
        a[-2] = m[-2] / m_norm + _polyval_asc(c2, u)
        a[1] = -a[-2]
        phi = (m_ss - 2.0 * m[-1] ** 2 - 2.0 * m[-2] ** 2) / (1.0 - 2.0 * a[-1] ** 2 - 2.0 * a[-2] ** 2)
        for i in range(2, n - 2):
            a[i] = m[i] / math.sqrt(phi)

    w_num = math.fsum(a[i] * z[i] for i in range(n)) ** 2
    w_den = math.fsum(zi * zi for zi in z)
    w = min(1.0, max(0.0, w_num / w_den))

    one_minus_w = max(1e-16, 1.0 - w)
    if n <= 11:
        gamma = -2.273 + 0.459 * n
        y = -math.log(max(1e-16, gamma - math.log(one_minus_w))) if math.log(one_minus_w) < gamma else 1e6
        c3 = (0.5440, -0.39978, 0.025054, -0.0006714)
        c4 = (1.3822, -0.77857, 0.062767, -0.0020322)
        mu_y = _polyval_asc(c3, float(n))
        sd_y = math.exp(_polyval_asc(c4, float(n)))
    else:
        ln_n = math.log(n)
        y = math.log(one_minus_w)
        c5 = (-1.5861, -0.31082, -0.083751, 0.0038915)
        c6 = (-0.4803, -0.082676, 0.0030302)
        mu_y = _polyval_asc(c5, ln_n)
        sd_y = math.exp(_polyval_asc(c6, ln_n))

    z_stat = (y - mu_y) / sd_y
    p_val = norm_sf(z_stat)
    note = ""
    if n >= 300:
        note = "大样本（n>=300）下正态性检验对微小偏离高度敏感，请同时核查偏度/峰度与直方图/Q-Q 图。"
    return {
        "test": "Shapiro-Wilk (AS R94)",
        "n": n,
        "status": "ok",
        "W": w,
        "z_stat": z_stat,
        "p_value": p_val,
        "note": note,
    }


def dagostino_pearson_test(values: Sequence[float]) -> Dict[str, Any]:
    """D'Agostino-Pearson K² 综合偏度与峰度正态性检验（n >= 8）。"""
    xs = _clean_floats(values)
    n = len(xs)
    if n < 8:
        return {"test": "D'Agostino-Pearson K2", "n": n, "status": "insufficient_n", "K2": None, "p_value": None}
    mu = mean_val(xs)
    m2 = math.fsum((x - mu) ** 2 for x in xs) / n
    if m2 <= 0.0:
        return {"test": "D'Agostino-Pearson K2", "n": n, "status": "zero_variance", "K2": None, "p_value": None}
    m3 = math.fsum((x - mu) ** 3 for x in xs) / n
    m4 = math.fsum((x - mu) ** 4 for x in xs) / n
    b1 = m3 / (m2 ** 1.5)
    b2 = m4 / (m2 * m2)

    # Skewness z1 (D'Agostino 1970)
    y = b1 * math.sqrt(((n + 1) * (n + 3)) / (6.0 * (n - 2)))
    beta2_g1 = (3.0 * (n * n + 27 * n - 70) * (n + 1) * (n + 3)) / (
        (n - 2) * (n + 5) * (n + 7) * (n + 9)
    )
    w2 = -1.0 + math.sqrt(2.0 * (beta2_g1 - 1.0))
    delta = 1.0 / math.sqrt(0.5 * math.log(w2))
    alpha_s = math.sqrt(2.0 / (w2 - 1.0))
    z1 = delta * math.asinh(y / alpha_s)

    # Kurtosis z2 (Anscombe & Glynn 1983, requires n>=20 for best accuracy)
    if n >= 20:
        eb2 = 3.0 * (n - 1) / (n + 1)
        vb2 = (24.0 * n * (n - 2) * (n - 3)) / ((n + 1) ** 2 * (n + 3) * (n + 5))
        x_k = (b2 - eb2) / math.sqrt(vb2)
        sqrt_b1_k = (
            (6.0 * (n * n - 5 * n + 2))
            / ((n + 7) * (n + 9))
            * math.sqrt((6.0 * (n + 3) * (n + 5)) / (n * (n - 2) * (n - 3)))
        )
        a_k = 6.0 + (8.0 / sqrt_b1_k) * (2.0 / sqrt_b1_k + math.sqrt(1.0 + 4.0 / (sqrt_b1_k ** 2)))
        term = (1.0 - 2.0 / (9.0 * a_k)) / (1.0 + x_k * math.sqrt(2.0 / (a_k - 4.0)))
        if term > 0.0:
            z2 = ((1.0 - 2.0 / (9.0 * a_k)) - term ** (1.0 / 3.0)) / math.sqrt(2.0 / (9.0 * a_k))
        else:
            z2 = 0.0
        k2 = z1 * z1 + z2 * z2
        return {
            "test": "D'Agostino-Pearson K2",
            "n": n,
            "status": "ok",
            "K2": k2,
            "df": 2,
            "z_skew": z1,
            "z_kurt": z2,
            "p_value": chi2_sf(k2, 2.0),
        }
    return {
        "test": "D'Agostino skewness (n<20)",
        "n": n,
        "status": "skew_only_n_lt_20",
        "K2": z1 * z1,
        "df": 1,
        "z_skew": z1,
        "p_value": chi2_sf(z1 * z1, 1.0),
    }


def levene_test(groups: Sequence[Sequence[float]], center: str = "median") -> Dict[str, Any]:
    """Levene 方差齐性检验；center='median' 为稳健的 Brown-Forsythe 检验。"""
    clean_groups = [_clean_floats(g) for g in groups]
    clean_groups = [g for g in clean_groups if len(g) >= 2]
    k = len(clean_groups)
    if k < 2:
        return {
            "test": "Brown-Forsythe" if center == "median" else "Levene",
            "status": "insufficient_groups",
            "statistic": None,
            "p_value": None,
        }
    ns = [len(g) for g in clean_groups]
    n_total = sum(ns)
    vars_g = [var_sample(g, ddof=1) for g in clean_groups]
    if all(v == 0.0 for v in vars_g):
        return {
            "test": "Brown-Forsythe" if center == "median" else "Levene",
            "status": "zero_variance_all_groups",
            "statistic": None,
            "p_value": None,
            "variance_ratio": None,
        }
    z_groups: List[List[float]] = []
    for g in clean_groups:
        c = quantile(sorted(g), 0.5) if center == "median" else mean_val(g)
        z_groups.append([abs(x - c) for x in g])
    z_means = [mean_val(zg) for zg in z_groups]
    z_grand = math.fsum(sum(zg) for zg in z_groups) / n_total

    ss_between = math.fsum(ns[i] * (z_means[i] - z_grand) ** 2 for i in range(k))
    ss_within = math.fsum(
        math.fsum((x - z_means[i]) ** 2 for x in z_groups[i]) for i in range(k)
    )
    df1 = k - 1
    df2 = n_total - k
    if ss_within == 0.0:
        f_stat = math.inf if ss_between > 0.0 else 0.0
        p_val = 0.0 if ss_between > 0.0 else 1.0
    else:
        f_stat = (ss_between / df1) / (ss_within / df2)
        p_val = f_sf(f_stat, float(df1), float(df2))

    min_v = min(vars_g)
    max_v = max(vars_g)
    var_ratio = (max_v / min_v) if min_v > 0.0 else None
    return {
        "test": "Brown-Forsythe (Levene median)" if center == "median" else "Levene (mean)",
        "center": center,
        "status": "ok",
        "statistic": f_stat,
        "df1": df1,
        "df2": df2,
        "p_value": p_val,
        "group_variances": vars_g,
        "variance_ratio_max_min": var_ratio,
    }


# ---------------------------------------------------------------------------
# 效应量解读标签
# ---------------------------------------------------------------------------

def interpret_cohens_d(d: Optional[float]) -> str:
    if d is None or not math.isfinite(d):
        return "不可评估"
    ad = abs(d)
    if ad < 0.2:
        return "极小（negligible, |d|<0.2）"
    if ad < 0.5:
        return "小（small, 0.2<=|d|<0.5）"
    if ad < 0.8:
        return "中（medium, 0.5<=|d|<0.8）"
    return "大（large, |d|>=0.8）"


def interpret_eta2(eta2: Optional[float]) -> str:
    if eta2 is None or not math.isfinite(eta2):
        return "不可评估"
    if eta2 < 0.01:
        return "极小（negligible, <0.01）"
    if eta2 < 0.06:
        return "小（small, 0.01–0.06）"
    if eta2 < 0.14:
        return "中（medium, 0.06–0.14）"
    return "大（large, >=0.14）"


def interpret_r(r: Optional[float]) -> str:
    if r is None or not math.isfinite(r):
        return "不可评估"
    ar = abs(r)
    if ar < 0.1:
        return "极弱/可忽略（|r|<0.1）"
    if ar < 0.3:
        return "弱相关（0.1<=|r|<0.3）"
    if ar < 0.5:
        return "中等相关（0.3<=|r|<0.5）"
    if ar < 0.7:
        return "强相关（0.5<=|r|<0.7）"
    return "很强相关（|r|>=0.7）"


def interpret_cramers_v(v: Optional[float], df_star: int) -> str:
    if v is None or not math.isfinite(v) or df_star < 1:
        return "不可评估"
    scale = math.sqrt(min(df_star, 5))
    adj = v * scale
    if adj < 0.1:
        return "极小关联"
    if adj < 0.3:
        return "小关联"
    if adj < 0.5:
        return "中等关联"
    return "大关联"


# ---------------------------------------------------------------------------
# 多重比较校正
# ---------------------------------------------------------------------------

def adjust_pvalues(pvals: Sequence[Optional[float]], method: str = "holm") -> List[Optional[float]]:
    """支持 bonferroni / holm / bh (Benjamini-Hochberg FDR)。"""
    indexed = [(i, float(p)) for i, p in enumerate(pvals) if p is not None and math.isfinite(float(p))]
    m = len(indexed)
    out: List[Optional[float]] = [None] * len(pvals)
    if m == 0:
        return out
    method_l = method.lower()
    if method_l == "bonferroni":
        for i, p in indexed:
            out[i] = min(1.0, p * m)
    elif method_l == "holm":
        indexed.sort(key=lambda t: t[1])
        running = 0.0
        for rank0, (orig_i, p) in enumerate(indexed):
            val = min(1.0, p * (m - rank0))
            running = max(running, val)
            out[orig_i] = running
    elif method_l in ("bh", "fdr", "fdr_bh"):
        indexed.sort(key=lambda t: t[1], reverse=True)
        running = 1.0
        for rev_idx, (orig_i, p) in enumerate(indexed):
            rank = m - rev_idx
            val = min(1.0, p * m / rank)
            running = min(running, val)
            out[orig_i] = running
    else:
        raise ValueError(f"Unsupported multiple comparison method: {method}")
    return out


# ---------------------------------------------------------------------------
# 推断统计检验 + 效应量 + 置信区间
# ---------------------------------------------------------------------------

def one_sample_t_test(values: Sequence[float], mu0: float = 0.0, ci_level: float = 0.95) -> Dict[str, Any]:
    xs = _clean_floats(values)
    n = len(xs)
    if n < 2:
        return {"test": "One-sample t-test", "status": "insufficient_n", "n": n}
    mu = mean_val(xs)
    sd = sd_sample(xs, ddof=1)
    diff = mu - mu0
    if sd == 0.0:
        return {
            "test": "One-sample t-test",
            "status": "zero_variance",
            "n": n,
            "mean": mu,
            "mu0": mu0,
            "mean_diff": diff,
            "p_value": 0.0 if diff != 0.0 else 1.0,
        }
    se = sd / math.sqrt(n)
    t_stat = diff / se
    df = n - 1
    p_val = t_sf_two_sided(abs(t_stat), float(df))
    t_crit = t_ppf(0.5 + ci_level / 2.0, float(df))
    ci = [diff - t_crit * se, diff + t_crit * se]
    d = diff / sd
    j = 1.0 - 3.0 / (4.0 * df - 1.0) if df >= 2 else 1.0
    g = d * j
    se_g = math.sqrt((1.0 / n) + (g * g) / (2.0 * n)) * j
    z_crit = norm_ppf(0.5 + ci_level / 2.0)
    return {
        "test": "One-sample t-test",
        "status": "ok",
        "n": n,
        "mu0": mu0,
        "mean": mu,
        "sd": sd,
        "mean_diff": diff,
        "statistic": t_stat,
        "df": df,
        "p_value": p_val,
        "ci_level": ci_level,
        "diff_ci": ci,
        "effect_size": {
            "name": "Hedges' g (one-sample)",
            "value": g,
            "cohens_d": d,
            "ci_approx": [g - z_crit * se_g, g + z_crit * se_g],
            "magnitude": interpret_cohens_d(g),
            "direction": "greater_than_mu0" if diff > 0 else ("less_than_mu0" if diff < 0 else "no_difference"),
        },
    }


def two_sample_t_test(
    g1: Sequence[float],
    g2: Sequence[float],
    equal_var: bool = False,
    ci_level: float = 0.95,
    labels: Tuple[str, str] = ("Group1", "Group2"),
) -> Dict[str, Any]:
    x1, x2 = _clean_floats(g1), _clean_floats(g2)
    n1, n2 = len(x1), len(x2)
    if n1 < 2 or n2 < 2:
        return {"test": "Welch's t-test" if not equal_var else "Student's t-test", "status": "insufficient_n", "n1": n1, "n2": n2}
    m1, m2 = mean_val(x1), mean_val(x2)
    v1, v2 = var_sample(x1, ddof=1), var_sample(x2, ddof=1)
    diff = m1 - m2

    if v1 == 0.0 and v2 == 0.0:
        return {
            "test": "Welch's t-test" if not equal_var else "Student's t-test",
            "status": "zero_variance_both_groups",
            "n1": n1,
            "n2": n2,
            "mean1": m1,
            "mean2": m2,
            "mean_diff": diff,
            "p_value": 0.0 if diff != 0.0 else 1.0,
        }

    if equal_var:
        df = float(n1 + n2 - 2)
        sp2 = ((n1 - 1) * v1 + (n2 - 1) * v2) / df
        sp = math.sqrt(sp2)
        se = sp * math.sqrt(1.0 / n1 + 1.0 / n2)
        test_name = "Student's independent t-test (equal var)"
    else:
        se1 = v1 / n1
        se2 = v2 / n2
        se = math.sqrt(se1 + se2)
        denom = ((se1 * se1) / (n1 - 1)) + ((se2 * se2) / (n2 - 1))
        df = ((se1 + se2) ** 2) / denom if denom > 0.0 else float(min(n1, n2) - 1)
        sp2 = ((n1 - 1) * v1 + (n2 - 1) * v2) / (n1 + n2 - 2)
        sp = math.sqrt(sp2)
        test_name = "Welch's t-test (unequal var)"

    t_stat = diff / se
    p_val = t_sf_two_sided(abs(t_stat), df)
    t_crit = t_ppf(0.5 + ci_level / 2.0, df)
    diff_ci = [diff - t_crit * se, diff + t_crit * se]

    d = diff / sp if sp > 0.0 else math.nan
    df_pool = n1 + n2 - 2
    j = 1.0 - 3.0 / (4.0 * df_pool - 1.0) if df_pool >= 2 else 1.0
    g = d * j if math.isfinite(d) else math.nan
    se_g = (
        math.sqrt((n1 + n2) / (n1 * n2) + (g * g) / (2.0 * (n1 + n2))) * j
        if math.isfinite(g)
        else math.nan
    )
    z_crit = norm_ppf(0.5 + ci_level / 2.0)
    glass_delta = diff / math.sqrt(v2) if v2 > 0.0 else None

    return {
        "test": test_name,
        "status": "ok",
        "comparison": f"{labels[0]} - {labels[1]}",
        "n1": n1,
        "n2": n2,
        "mean1": m1,
        "mean2": m2,
        "sd1": math.sqrt(v1),
        "sd2": math.sqrt(v2),
        "mean_diff": diff,
        "se_diff": se,
        "statistic": t_stat,
        "df": df,
        "p_value": p_val,
        "ci_level": ci_level,
        "diff_ci": diff_ci,
        "effect_size": {
            "name": "Hedges' g",
            "value": g,
            "cohens_d": d,
            "glass_delta_ref_g2": glass_delta,
            "ci_approx": [g - z_crit * se_g, g + z_crit * se_g] if math.isfinite(se_g) else None,
            "ci_method": "Hedges-Olkin large-sample approximation",
            "magnitude": interpret_cohens_d(g),
            "direction": f"{labels[0]} > {labels[1]}" if diff > 0 else (f"{labels[0]} < {labels[1]}" if diff < 0 else "equal"),
        },
    }


def paired_t_test(
    x: Sequence[float],
    y: Sequence[float],
    ci_level: float = 0.95,
    labels: Tuple[str, str] = ("Post/A", "Pre/B"),
) -> Dict[str, Any]:
    pairs = [
        (float(a), float(b))
        for a, b in zip(x, y)
        if a is not None and b is not None and math.isfinite(float(a)) and math.isfinite(float(b))
    ]
    n = len(pairs)
    if n < 2:
        return {"test": "Paired t-test", "status": "insufficient_pairs", "n_pairs": n}
    diffs = [a - b for a, b in pairs]
    res = one_sample_t_test(diffs, mu0=0.0, ci_level=ci_level)
    res["test"] = "Paired t-test"
    res["n_pairs"] = n
    res["comparison"] = f"{labels[0]} - {labels[1]}"
    res["normality_of_diffs"] = shapiro_wilk(diffs)
    if "effect_size" in res:
        res["effect_size"]["name"] = "Hedges' g_z (paired)"
    return res


def _mwu_exact_two_sided_p(n1: int, n2: int, u_obs: float) -> Optional[float]:
    """无结小样本 Mann-Whitney U 精确双侧 p 值（DP 计数）。"""
    if n1 < 1 or n2 < 1 or n1 * n2 > 400:
        return None
    u_int = int(round(u_obs))
    if abs(u_obs - u_int) > 1e-9:
        return None
    max_u = n1 * n2
    if math.comb(n1 + n2, n1) > 200000:
        return None
    # dp[k][s] = 从前 i 个位置选出 k 个属于组 1，且 U1 恰好为 s 的方案数
    dp = [[0] * (max_u + 1) for _ in range(n1 + 1)]
    dp[0][0] = 1
    for i in range(n1 + n2):
        # 倒序更新避免覆盖
        k_hi = min(i + 1, n1)
        for k in range(k_hi, 0, -1):
            # 第 i+1 个位置(0-based i)若归入组1，贡献的逆序数为 (i + 1 - k)
            add = i + 1 - k
            if add < 0 or add > max_u:
                continue
            prev_row = dp[k - 1]
            cur_row = dp[k]
            for s in range(add, max_u + 1):
                if prev_row[s - add]:
                    cur_row[s] += prev_row[s - add]
    total = sum(dp[n1])
    if total <= 0:
        return None
    u_lo = min(u_int, max_u - u_int)
    tail = sum(dp[n1][: u_lo + 1])
    # 对称分布，双侧 p = 2 * P(U <= min(u, max_u - u))，上限为 1.0
    return min(1.0, (2.0 * tail) / total)


def _wilcoxon_exact_two_sided_p(n: int, w_min: float) -> Optional[float]:
    """无结小样本 Wilcoxon 符号秩精确双侧 p 值（DP 计数，n <= 25）。"""
    if n < 1 or n > 25:
        return None
    w_int = int(round(w_min))
    if abs(w_min - w_int) > 1e-9:
        return None
    max_w = n * (n + 1) // 2
    dp = [0] * (max_w + 1)
    dp[0] = 1
    for r in range(1, n + 1):
        for s in range(max_w, r - 1, -1):
            dp[s] += dp[s - r]
    total = 1 << n
    tail = sum(dp[: min(w_int, max_w - w_int) + 1])
    return min(1.0, (2.0 * tail) / total)


def mann_whitney_u(
    g1: Sequence[float],
    g2: Sequence[float],
    ci_level: float = 0.95,
    labels: Tuple[str, str] = ("Group1", "Group2"),
    seed: int = 42,
    n_boot: int = 2000,
) -> Dict[str, Any]:
    x1, x2 = _clean_floats(g1), _clean_floats(g2)
    n1, n2 = len(x1), len(x2)
    if n1 < 1 or n2 < 1:
        return {"test": "Mann-Whitney U", "status": "insufficient_n", "n1": n1, "n2": n2}
    combined = x1 + x2
    ranks, ties = average_ranks(combined)
    r1 = math.fsum(ranks[:n1])
    u1 = r1 - n1 * (n1 + 1) / 2.0
    u2 = n1 * n2 - u1
    n_tot = n1 + n2
    tie_term = math.fsum(t ** 3 - t for t in ties) / (n_tot * (n_tot - 1)) if n_tot > 1 else 0.0
    mu_u = 0.5 * n1 * n2
    var_u = (n1 * n2 / 12.0) * ((n_tot + 1) - tie_term)
    if var_u <= 0.0:
        return {"test": "Mann-Whitney U", "status": "zero_variance_all_tied", "n1": n1, "n2": n2, "U1": u1, "p_value": 1.0}
    sd_u = math.sqrt(var_u)
    diff_u = u1 - mu_u
    # 连续性校正
    z_stat = (abs(diff_u) - 0.5) / sd_u if abs(diff_u) > 0.5 else 0.0
    z_signed = math.copysign(z_stat, diff_u)
    p_asymp = min(1.0, 2.0 * norm_sf(abs(z_stat)))

    exact_p = None
    p_method = "asymptotic_tie_continuity_corrected"
    if len(ties) == 0 and n1 * n2 <= 400:
        exact_p = _mwu_exact_two_sided_p(n1, n2, u1)
    p_val = exact_p if exact_p is not None else p_asymp
    if exact_p is not None:
        p_method = "exact_dp_no_ties"

    # 效应量：秩二列相关 r_rb 与 Cliff's delta（二者满足 r_rb = 2*U1/(n1*n2) - 1 = Cliff's delta）
    r_rb = (2.0 * u1) / (n1 * n2) - 1.0
    med1 = quantile(sorted(x1), 0.5)
    med2 = quantile(sorted(x2), 0.5)
    med_diff = med1 - med2
    med_diff_ci = None
    if n1 >= 4 and n2 >= 4:
        lo, hi = bootstrap_two_group_ci(
            x1,
            x2,
            lambda a, b: quantile(sorted(a), 0.5) - quantile(sorted(b), 0.5),
            ci_level=ci_level,
            n_boot=min(n_boot, 2000),
            seed=seed,
        )
        if lo is not None and hi is not None:
            med_diff_ci = [lo, hi]

    hl_shift = None
    if n1 * n2 <= 2500:
        pw = sorted(a - b for a in x1 for b in x2)
        hl_shift = quantile(pw, 0.5)

    if exact_p is not None:
        note = "无结小样本，已使用精确分布（DP）计算双侧 p 值（与 SciPy method='exact' 一致）。"
    else:
        note = "采用含结校正与连续性校正的正态近似 p 值。"
        if min(n1, n2) < 10:
            note += " 样本较小且存在结值，建议人工复核精确置换 p 值。"
    return {
        "test": "Mann-Whitney U (Wilcoxon rank-sum)",
        "status": "ok",
        "comparison": f"{labels[0]} vs {labels[1]}",
        "n1": n1,
        "n2": n2,
        "median1": med1,
        "median2": med2,
        "median_diff": med_diff,
        "hodges_lehmann_shift": hl_shift,
        "median_diff_ci_bootstrap": med_diff_ci,
        "U1": u1,
        "U2": u2,
        "z_statistic": z_signed,
        "p_value": p_val,
        "p_value_asymptotic": p_asymp,
        "p_method": p_method,
        "tie_groups": len(ties),
        "ci_level": ci_level,
        "effect_size": {
            "name": "Rank-biserial correlation (Cliff's delta)",
            "value": r_rb,
            "r_approx_z_sqrt_n": abs(z_signed) / math.sqrt(n_tot),
            "magnitude": interpret_r(r_rb),
            "direction": f"{labels[0]} > {labels[1]}" if r_rb > 0 else (f"{labels[0]} < {labels[1]}" if r_rb < 0 else "equal"),
        },
        "note": note,
    }


def wilcoxon_signed_rank(
    x: Sequence[float],
    y: Optional[Sequence[float]] = None,
    mu0: float = 0.0,
    ci_level: float = 0.95,
    labels: Tuple[str, str] = ("Post/A", "Pre/B"),
) -> Dict[str, Any]:
    if y is None:
        raw_diffs = [float(a) - mu0 for a in _clean_floats(x)]
    else:
        raw_diffs = [
            float(a) - float(b)
            for a, b in zip(x, y)
            if a is not None and b is not None and math.isfinite(float(a)) and math.isfinite(float(b))
        ]
    n_total_pairs = len(raw_diffs)
    nz = [d for d in raw_diffs if d != 0.0]
    n_zero_dropped = n_total_pairs - len(nz)
    n = len(nz)
    if n < 2:
        return {
            "test": "Wilcoxon signed-rank",
            "status": "insufficient_nonzero_pairs",
            "n_total_pairs": n_total_pairs,
            "n_zero_dropped": n_zero_dropped,
            "n_effective": n,
        }
    abs_d = [abs(d) for d in nz]
    ranks, ties = average_ranks(abs_d)
    w_pos = math.fsum(r for d, r in zip(nz, ranks) if d > 0.0)
    w_neg = math.fsum(r for d, r in zip(nz, ranks) if d < 0.0)
    w_sum = n * (n + 1) / 2.0
    mu_w = w_sum / 2.0
    tie_corr = math.fsum(t ** 3 - t for t in ties) / 48.0
    var_w = n * (n + 1) * (2 * n + 1) / 24.0 - tie_corr
    if var_w <= 0.0:
        return {"test": "Wilcoxon signed-rank", "status": "zero_variance", "p_value": 1.0}
    sd_w = math.sqrt(var_w)
    diff_w = w_pos - mu_w
    z_abs = (abs(diff_w) - 0.5) / sd_w if abs(diff_w) > 0.5 else 0.0
    z_signed = math.copysign(z_abs, diff_w)
    p_asymp = min(1.0, 2.0 * norm_sf(z_abs))
    w_min = min(w_pos, w_neg)
    exact_p = _wilcoxon_exact_two_sided_p(n, w_min) if (len(ties) == 0 and n <= 25) else None
    p_val = exact_p if exact_p is not None else p_asymp
    p_method = "exact_dp_no_ties" if exact_p is not None else "asymptotic_tie_continuity_corrected"
    r_rb = (w_pos - w_neg) / w_sum
    med_diff = quantile(sorted(raw_diffs), 0.5)
    note = (
        "无结小样本，已采用精确分布（DP）计算双侧 p 值；已显式报告差值为 0 被剔除的对数。"
        if exact_p is not None
        else "含结校正与连续性校正的正态近似；已显式报告差值为 0 被剔除的对数。"
    )
    return {
        "test": "Wilcoxon signed-rank",
        "status": "ok",
        "comparison": f"{labels[0]} - {labels[1]}" if y is not None else f"value - {mu0}",
        "n_total_pairs": n_total_pairs,
        "n_zero_dropped": n_zero_dropped,
        "n_effective": n,
        "W_pos": w_pos,
        "W_neg": w_neg,
        "W_min": w_min,
        "z_statistic": z_signed,
        "p_value": p_val,
        "p_value_asymptotic": p_asymp,
        "p_method": p_method,
        "median_diff": med_diff,
        "effect_size": {
            "name": "Matched-pairs rank-biserial correlation",
            "value": r_rb,
            "magnitude": interpret_r(r_rb),
        },
        "note": note,
    }


def one_way_anova(groups: Sequence[Sequence[float]], welch: bool = False) -> Dict[str, Any]:
    clean_groups = [_clean_floats(g) for g in groups]
    clean_groups = [g for g in clean_groups if len(g) >= 2]
    k = len(clean_groups)
    if k < 2:
        return {"test": "One-way ANOVA", "status": "insufficient_groups"}
    ns = [len(g) for g in clean_groups]
    n_tot = sum(ns)
    means = [mean_val(g) for g in clean_groups]
    vars_g = [var_sample(g, ddof=1) for g in clean_groups]
    grand = math.fsum(sum(g) for g in clean_groups) / n_tot

    ss_between = math.fsum(ns[i] * (means[i] - grand) ** 2 for i in range(k))
    ss_within = math.fsum(math.fsum((x - means[i]) ** 2 for x in clean_groups[i]) for i in range(k))
    ss_total = ss_between + ss_within
    df_b = k - 1
    df_w = n_tot - k
    ms_b = ss_between / df_b
    ms_w = ss_within / df_w if df_w > 0 else 0.0

    eta2 = ss_between / ss_total if ss_total > 0.0 else 0.0
    omega2 = max(0.0, (ss_between - df_b * ms_w) / (ss_total + ms_w)) if (ss_total + ms_w) > 0.0 else 0.0

    if not welch:
        if ms_w == 0.0:
            f_stat = math.inf if ss_between > 0.0 else 0.0
            p_val = 0.0 if ss_between > 0.0 else 1.0
        else:
            f_stat = ms_b / ms_w
            p_val = f_sf(f_stat, float(df_b), float(df_w))
        return {
            "test": "One-way ANOVA (Fisher's F)",
            "status": "ok",
            "k_groups": k,
            "n_total": n_tot,
            "ss_between": ss_between,
            "ss_within": ss_within,
            "ss_total": ss_total,
            "ms_between": ms_b,
            "ms_within": ms_w,
            "statistic": f_stat,
            "df1": df_b,
            "df2": df_w,
            "p_value": p_val,
            "effect_size": {
                "name": "eta_squared / omega_squared",
                "eta_squared": eta2,
                "omega_squared": omega2,
                "magnitude": interpret_eta2(omega2),
            },
        }

    # Welch's ANOVA (unequal variance)
    if any(v == 0.0 for v in vars_g):
        return {
            "test": "Welch's one-way ANOVA",
            "status": "zero_variance_in_group",
            "fallback_note": "存在组内方差为 0，Welch 加权权重发散，建议检查数据或使用 Kruskal-Wallis 检验。",
        }
    weights = [ns[i] / vars_g[i] for i in range(k)]
    w_sum = sum(weights)
    w_mean = math.fsum(weights[i] * means[i] for i in range(k)) / w_sum
    a_term = math.fsum(weights[i] * (means[i] - w_mean) ** 2 for i in range(k)) / (k - 1)
    lam_term = math.fsum(((1.0 - weights[i] / w_sum) ** 2) / (ns[i] - 1) for i in range(k))
    b_factor = 3.0 * lam_term / (k * k - 1.0)
    f_w = a_term / (1.0 + 2.0 * (k - 2) / (k * k - 1.0) * lam_term)
    df1 = float(k - 1)
    df2 = 1.0 / b_factor if b_factor > 0.0 else float(df_w)
    p_w = f_sf(f_w, df1, df2)
    return {
        "test": "Welch's one-way ANOVA",
        "status": "ok",
        "k_groups": k,
        "n_total": n_tot,
        "statistic": f_w,
        "df1": df1,
        "df2": df2,
        "p_value": p_w,
        "effect_size": {
            "name": "eta_squared / omega_squared (variance decomposition)",
            "eta_squared": eta2,
            "omega_squared": omega2,
            "magnitude": interpret_eta2(omega2),
        },
    }


def kruskal_wallis(groups: Sequence[Sequence[float]]) -> Dict[str, Any]:
    clean_groups = [_clean_floats(g) for g in groups]
    clean_groups = [g for g in clean_groups if len(g) >= 1]
    k = len(clean_groups)
    if k < 2:
        return {"test": "Kruskal-Wallis H", "status": "insufficient_groups"}
    ns = [len(g) for g in clean_groups]
    n_tot = sum(ns)
    combined: List[float] = []
    for g in clean_groups:
        combined.extend(g)
    ranks, ties = average_ranks(combined)
    pos = 0
    r_sums: List[float] = []
    for n_i in ns:
        r_sums.append(math.fsum(ranks[pos : pos + n_i]))
        pos += n_i
    h_raw = (12.0 / (n_tot * (n_tot + 1))) * math.fsum((r_sums[i] ** 2) / ns[i] for i in range(k)) - 3.0 * (n_tot + 1)
    tie_denom = n_tot ** 3 - n_tot
    c_tie = 1.0 - (math.fsum(t ** 3 - t for t in ties) / tie_denom) if tie_denom > 0 else 1.0
    if c_tie <= 0.0:
        return {"test": "Kruskal-Wallis H", "status": "zero_variance_all_tied", "p_value": 1.0}
    h_corr = h_raw / c_tie
    df = k - 1
    p_val = chi2_sf(h_corr, float(df))
    eps2 = min(1.0, max(0.0, h_corr / ((n_tot * n_tot - 1.0) / (n_tot + 1.0)))) if n_tot > 1 else 0.0
    eta2_h = min(1.0, max(0.0, (h_corr - k + 1.0) / (n_tot - k))) if n_tot > k else 0.0
    return {
        "test": "Kruskal-Wallis H (tie-corrected)",
        "status": "ok",
        "k_groups": k,
        "n_total": n_tot,
        "statistic": h_corr,
        "df": df,
        "tie_correction_factor": c_tie,
        "p_value": p_val,
        "effect_size": {
            "name": "epsilon_squared (and eta_squared_H)",
            "value": eps2,
            "eta_squared_H": eta2_h,
            "magnitude": interpret_eta2(eps2),
        },
    }


def correlation_pearson(x: Sequence[float], y: Sequence[float], ci_level: float = 0.95) -> Dict[str, Any]:
    pairs = [
        (float(a), float(b))
        for a, b in zip(x, y)
        if a is not None and b is not None and math.isfinite(float(a)) and math.isfinite(float(b))
    ]
    n = len(pairs)
    if n < 3:
        return {"test": "Pearson r", "status": "insufficient_pairs", "n": n}
    xs = [a for a, _ in pairs]
    ys = [b for _, b in pairs]
    mx, my = mean_val(xs), mean_val(ys)
    sxx = math.fsum((a - mx) ** 2 for a in xs)
    syy = math.fsum((b - my) ** 2 for b in ys)
    if sxx == 0.0 or syy == 0.0:
        return {"test": "Pearson r", "status": "zero_variance", "n": n, "r": None, "p_value": None}
    sxy = math.fsum((a - mx) * (b - my) for a, b in pairs)
    r = max(-1.0, min(1.0, sxy / math.sqrt(sxx * syy)))
    df = n - 2
    if abs(r) >= 1.0:
        t_stat = math.copysign(math.inf, r)
        p_val = 0.0
        ci = [r, r]
    else:
        t_stat = r * math.sqrt(df / (1.0 - r * r))
        p_val = t_sf_two_sided(abs(t_stat), float(df))
        if n >= 4:
            fz = math.atanh(r)
            se_z = 1.0 / math.sqrt(n - 3)
            z_crit = norm_ppf(0.5 + ci_level / 2.0)
            ci = [math.tanh(fz - z_crit * se_z), math.tanh(fz + z_crit * se_z)]
        else:
            ci = None
    return {
        "test": "Pearson correlation",
        "status": "ok",
        "n": n,
        "r": r,
        "r_squared": r * r,
        "statistic_t": t_stat,
        "df": df,
        "p_value": p_val,
        "ci_level": ci_level,
        "r_ci_fisher_z": ci,
        "magnitude": interpret_r(r),
    }


def correlation_spearman(x: Sequence[float], y: Sequence[float], ci_level: float = 0.95) -> Dict[str, Any]:
    pairs = [
        (float(a), float(b))
        for a, b in zip(x, y)
        if a is not None and b is not None and math.isfinite(float(a)) and math.isfinite(float(b))
    ]
    n = len(pairs)
    if n < 3:
        return {"test": "Spearman rho", "status": "insufficient_pairs", "n": n}
    rx, _ = average_ranks([a for a, _ in pairs])
    ry, _ = average_ranks([b for _, b in pairs])
    res = correlation_pearson(rx, ry, ci_level=ci_level)
    res["test"] = "Spearman rank correlation"
    res["rho"] = res.pop("r", None)
    res["rho_ci_fisher_z_approx"] = res.pop("r_ci_fisher_z", None)
    res["note"] = "采用平均秩处理结值；p 值与 Fisher-z 区间为近似值（n>=10 时更可靠）。"
    return res


def _solve_linear_system(a_mat: List[List[float]], b_vec: List[float]) -> Optional[List[float]]:
    """带部分主元的 Gauss-Jordan 消元法求线性方程组 Ax=b。"""
    n = len(b_vec)
    mat = [row[:] + [b_vec[i]] for i, row in enumerate(a_mat)]
    for col in range(n):
        piv = max(range(col, n), key=lambda r: abs(mat[r][col]))
        if abs(mat[piv][col]) < 1e-12:
            return None
        mat[col], mat[piv] = mat[piv], mat[col]
        pv = mat[col][col]
        mat[col] = [v / pv for v in mat[col]]
        for r in range(n):
            if r != col:
                fac = mat[r][col]
                if fac != 0.0:
                    mat[r] = [mat[r][c] - fac * mat[col][c] for c in range(n + 1)]
    return [mat[i][n] for i in range(n)]


def _invert_matrix(a_mat: List[List[float]]) -> Optional[List[List[float]]]:
    n = len(a_mat)
    mat = [row[:] + [1.0 if i == j else 0.0 for j in range(n)] for i, row in enumerate(a_mat)]
    for col in range(n):
        piv = max(range(col, n), key=lambda r: abs(mat[r][col]))
        if abs(mat[piv][col]) < 1e-12:
            return None
        mat[col], mat[piv] = mat[piv], mat[col]
        pv = mat[col][col]
        mat[col] = [v / pv for v in mat[col]]
        for r in range(n):
            if r != col:
                fac = mat[r][col]
                if fac != 0.0:
                    mat[r] = [mat[r][c] - fac * mat[col][c] for c in range(2 * n)]
    return [row[n:] for row in mat]


def ols_regression(
    X_rows: Sequence[Sequence[float]],
    y_vals: Sequence[float],
    feature_names: Sequence[str],
    ci_level: float = 0.95,
) -> Dict[str, Any]:
    """纯标准库多元/简单 OLS 线性回归（自动含截距项）。"""
    clean_x: List[List[float]] = []
    clean_y: List[float] = []
    p_feat = len(feature_names)
    for row, y in zip(X_rows, y_vals):
        if y is None or not math.isfinite(float(y)):
            continue
        if len(row) != p_feat:
            continue
        if all(v is not None and math.isfinite(float(v)) for v in row):
            clean_x.append([1.0] + [float(v) for v in row])
            clean_y.append(float(y))
    n = len(clean_y)
    k = p_feat + 1
    if n <= k + 1:
        return {"test": "OLS linear regression", "status": "insufficient_n", "n": n, "k_params": k}

    # X^T X and X^T y
    xtx = [[0.0] * k for _ in range(k)]
    xty = [0.0] * k
    for i in range(n):
        xi = clean_x[i]
        yi = clean_y[i]
        for r in range(k):
            xty[r] += xi[r] * yi
            for c in range(r, k):
                xtx[r][c] += xi[r] * xi[c]
    for r in range(k):
        for c in range(r):
            xtx[r][c] = xtx[c][r]

    inv = _invert_matrix(xtx)
    if inv is None:
        return {
            "test": "OLS linear regression",
            "status": "singular_design_matrix",
            "n": n,
            "note": "设计矩阵存在完全多重共线性或常数列，无法求逆。",
        }
    beta = [math.fsum(inv[r][c] * xty[c] for c in range(k)) for r in range(k)]
    preds = [math.fsum(clean_x[i][c] * beta[c] for c in range(k)) for i in range(n)]
    resids = [clean_y[i] - preds[i] for i in range(n)]
    y_mean = mean_val(clean_y)
    sse = math.fsum(e * e for e in resids)
    sst = math.fsum((yi - y_mean) ** 2 for yi in clean_y)
    ssr = max(0.0, sst - sse)
    df_model = p_feat
    df_resid = n - k
    mse = sse / df_resid
    rmse = math.sqrt(sse / n)
    mae = math.fsum(abs(e) for e in resids) / n
    r2 = 1.0 - sse / sst if sst > 0.0 else 0.0
    adj_r2 = 1.0 - (1.0 - r2) * (n - 1) / df_resid if df_resid > 0 else r2
    f_stat = (ssr / df_model) / mse if (mse > 0.0 and df_model > 0) else (math.inf if ssr > 0 else 0.0)
    f_p = f_sf(f_stat, float(df_model), float(df_resid))
    t_crit = t_ppf(0.5 + ci_level / 2.0, float(df_resid))

    names = ["(Intercept)"] + list(feature_names)
    coefs: List[Dict[str, Any]] = []
    for idx, name in enumerate(names):
        se_j = math.sqrt(max(0.0, mse * inv[idx][idx]))
        t_j = beta[idx] / se_j if se_j > 0.0 else math.inf
        p_j = t_sf_two_sided(abs(t_j), float(df_resid))
        coefs.append({
            "term": name,
            "estimate": beta[idx],
            "std_error": se_j,
            "t_statistic": t_j,
            "p_value": p_j,
            "ci_lower": beta[idx] - t_crit * se_j,
            "ci_upper": beta[idx] + t_crit * se_j,
        })

    resid_normality = shapiro_wilk(resids) if n <= 5000 else dagostino_pearson_test(resids)
    # 简易 Breusch-Pagan 异方差检验（残差平方对拟合值回归）
    resid_sq = [e * e for e in resids]
    bp_corr = correlation_pearson(preds, resid_sq)

    # 方差膨胀因子（VIF）多重共线性诊断（>=2 个自变量）
    vif_map: Dict[str, Any] = {}
    if p_feat >= 2:
        feat_cols = [[clean_x[i][j + 1] for i in range(n)] for j in range(p_feat)]
        for j, fname in enumerate(feature_names):
            other_idx = [m for m in range(p_feat) if m != j]
            other_x = [[feat_cols[m][i] for m in other_idx] for i in range(n)]
            y_j = feat_cols[j]
            # 内层回归（不递归计算 VIF）
            oj_n = len(y_j)
            oj_k = len(other_idx) + 1
            ox = [[1.0] + r for r in other_x]
            oxtx = [[0.0] * oj_k for _ in range(oj_k)]
            oxty = [0.0] * oj_k
            for i in range(oj_n):
                xi = ox[i]
                yi = y_j[i]
                for rr in range(oj_k):
                    oxty[rr] += xi[rr] * yi
                    for cc in range(rr, oj_k):
                        oxtx[rr][cc] += xi[rr] * xi[cc]
            for rr in range(oj_k):
                for cc in range(rr):
                    oxtx[rr][cc] = oxtx[cc][rr]
            oinv = _invert_matrix(oxtx)
            if oinv is None:
                vif_map[fname] = {"vif": math.inf, "status": "collinear_singular"}
                continue
            obeta = [math.fsum(oinv[rr][cc] * oxty[cc] for cc in range(oj_k)) for rr in range(oj_k)]
            ym = mean_val(y_j)
            sst_j = math.fsum((yi - ym) ** 2 for yi in y_j)
            sse_j = math.fsum((y_j[i] - math.fsum(ox[i][cc] * obeta[cc] for cc in range(oj_k))) ** 2 for i in range(oj_n))
            r2_j = (1.0 - sse_j / sst_j) if sst_j > 0.0 else 1.0
            if r2_j >= 1.0 - 1e-12:
                vif_map[fname] = {"vif": math.inf, "r2_other": r2_j, "status": "severe_collinearity"}
            else:
                vif_val = 1.0 / (1.0 - r2_j)
                status = "high_collinearity" if vif_val >= 10.0 else ("moderate_collinearity" if vif_val >= 5.0 else "ok")
                vif_map[fname] = {"vif": vif_val, "r2_other": r2_j, "status": status}

    return {
        "test": "OLS linear regression",
        "status": "ok",
        "n": n,
        "df_model": df_model,
        "df_resid": df_resid,
        "r_squared": r2,
        "adj_r_squared": adj_r2,
        "rmse": rmse,
        "mae": mae,
        "f_statistic": f_stat,
        "f_p_value": f_p,
        "ci_level": ci_level,
        "coefficients": coefs,
        "vif": vif_map,
        "fitted": preds,
        "residuals": resids,
        "diagnostics": {
            "residual_normality": resid_normality,
            "heteroscedasticity_proxy_corr_pred_resid2": bp_corr,
        },
    }


def correlation_matrix(
    columns_map: Dict[str, Sequence[Optional[float]]],
    ci_level: float = 0.95,
) -> Dict[str, Any]:
    """计算成对 Pearson r 与 Spearman ρ 相关矩阵。"""
    names = list(columns_map.keys())
    k = len(names)
    pearson_mat: List[List[Optional[float]]] = [[None] * k for _ in range(k)]
    spearman_mat: List[List[Optional[float]]] = [[None] * k for _ in range(k)]
    p_mat: List[List[Optional[float]]] = [[None] * k for _ in range(k)]
    n_mat: List[List[int]] = [[0] * k for _ in range(k)]
    for i in range(k):
        for j in range(i, k):
            if i == j:
                xs = _clean_floats([v for v in columns_map[names[i]] if v is not None])
                pearson_mat[i][i] = 1.0 if xs else None
                spearman_mat[i][i] = 1.0 if xs else None
                p_mat[i][i] = 0.0 if xs else None
                n_mat[i][i] = len(xs)
                continue
            pe = correlation_pearson(columns_map[names[i]], columns_map[names[j]], ci_level=ci_level)
            sp = correlation_spearman(columns_map[names[i]], columns_map[names[j]], ci_level=ci_level)
            r_val = pe.get("r")
            rho_val = sp.get("rho")
            pv = pe.get("p_value")
            nn = int(pe.get("n", 0))
            pearson_mat[i][j] = pearson_mat[j][i] = r_val
            spearman_mat[i][j] = spearman_mat[j][i] = rho_val
            p_mat[i][j] = p_mat[j][i] = pv
            n_mat[i][j] = n_mat[j][i] = nn
    return {
        "labels": names,
        "pearson_r": pearson_mat,
        "spearman_rho": spearman_mat,
        "pearson_p": p_mat,
        "pearson_p_bh": _bh_matrix(p_mat, k),
        "pearson_ci_fisher_z": _ci_matrix(columns_map, names, ci_level),
        "spearman_p": _sp_p_matrix(columns_map, names, ci_level),
        "spearman_p_bh": _bh_matrix(_sp_p_matrix(columns_map, names, ci_level), k),
        "pairwise_n": n_mat,
    }


def _sp_p_matrix(columns_map: Dict[str, Sequence[Optional[float]]], names: List[str], ci_level: float) -> List[List[Optional[float]]]:
    k = len(names)
    mat: List[List[Optional[float]]] = [[None] * k for _ in range(k)]
    for i in range(k):
        mat[i][i] = 0.0 if _clean_floats([v for v in columns_map[names[i]] if v is not None]) else None
        for j in range(i + 1, k):
            sp = correlation_spearman(columns_map[names[i]], columns_map[names[j]], ci_level=ci_level)
            mat[i][j] = mat[j][i] = sp.get("p_value")
    return mat


def _ci_matrix(columns_map: Dict[str, Sequence[Optional[float]]], names: List[str], ci_level: float) -> List[List[Optional[List[float]]]]:
    k = len(names)
    mat: List[List[Optional[List[float]]]] = [[None] * k for _ in range(k)]
    for i in range(k):
        mat[i][i] = [1.0, 1.0]
        for j in range(i + 1, k):
            pe = correlation_pearson(columns_map[names[i]], columns_map[names[j]], ci_level=ci_level)
            ci = pe.get("r_ci_fisher_z")
            mat[i][j] = mat[j][i] = ci
    return mat


def _bh_matrix(p_mat: List[List[Optional[float]]], k: int) -> List[List[Optional[float]]]:
    coords: List[Tuple[int, int]] = []
    raw_ps: List[Optional[float]] = []
    for i in range(k):
        for j in range(i + 1, k):
            coords.append((i, j))
            raw_ps.append(p_mat[i][j])
    adj = adjust_pvalues(raw_ps, method="bh")
    out: List[List[Optional[float]]] = [[None] * k for _ in range(k)]
    for i in range(k):
        out[i][i] = 0.0 if p_mat[i][i] == 0.0 else None
    for (i, j), pa in zip(coords, adj):
        out[i][j] = out[j][i] = pa
    return out


# ---------------------------------------------------------------------------
# Studentized Range q 分布与事后多重比较（Tukey-Kramer / Games-Howell / Dunn）
# ---------------------------------------------------------------------------

def _range_cdf_fixed_s(q_s: float, k: int, n_z: int = 48) -> float:
    a, b = -6.5, 6.5
    h = (b - a) / n_z
    inv_sqrt_2pi = 1.0 / math.sqrt(2.0 * math.pi)
    acc = 0.0
    for i in range(n_z):
        z = a + (i + 0.5) * h
        diff = norm_cdf(z + q_s) - norm_cdf(z)
        if diff > 0.0:
            acc += math.exp(-0.5 * z * z) * inv_sqrt_2pi * (diff ** (k - 1))
    return min(1.0, max(0.0, k * acc * h))


def studentized_range_sf(q: float, k: int, df: float) -> float:
    """Studentized Range Q(k, df) 上尾概率 P(Q >= q)。"""
    if math.isnan(q) or math.isnan(df) or k < 2 or df <= 0.0:
        return math.nan
    if q <= 0.0:
        return 1.0
    if math.isinf(q):
        return 0.0
    if k == 2:
        return t_sf_two_sided(q / _SQRT2, df)
    if df > 5000.0:
        return min(1.0, max(0.0, 1.0 - _range_cdf_fixed_s(q, k, n_z=72)))
    s_lo = max(1e-4, math.sqrt(chi2_ppf(1e-6, df) / df))
    s_hi = math.sqrt(chi2_ppf(1.0 - 1e-6, df) / df)
    n_s = 36
    hs = (s_hi - s_lo) / n_s
    half_df = 0.5 * df
    log_c = math.log(2.0) + half_df * math.log(half_df) - math.lgamma(half_df)
    total = 0.0
    w_sum = 0.0
    for i in range(n_s):
        s = s_lo + (i + 0.5) * hs
        log_pdf = log_c + (df - 1.0) * math.log(s) - half_df * s * s
        if log_pdf < -60.0:
            continue
        w = math.exp(log_pdf) * hs
        total += w * _range_cdf_fixed_s(q * s, k, n_z=48)
        w_sum += w
    cdf = min(1.0, max(0.0, total / w_sum if w_sum > 0.0 else 0.0))
    return min(1.0, max(0.0, 1.0 - cdf))


def studentized_range_ppf(p: float, k: int, df: float) -> float:
    if p <= 0.0:
        return 0.0
    if p >= 1.0:
        return math.inf
    target_sf = 1.0 - p
    lo, hi = 0.0, 8.0
    while studentized_range_sf(hi, k, df) > target_sf and hi < 64.0:
        hi *= 2.0
    for _ in range(42):
        mid = 0.5 * (lo + hi)
        if studentized_range_sf(mid, k, df) > target_sf:
            lo = mid
        else:
            hi = mid
        if hi - lo <= 1e-5 * max(1.0, mid):
            break
    return 0.5 * (lo + hi)


def tukey_kramer_posthoc(groups_dict: Dict[str, Sequence[float]], alpha: float = 0.05, ci_level: float = 0.95) -> List[Dict[str, Any]]:
    """Tukey-Kramer HSD 事后两两比较（正态 + 方差齐性，支持非等样本量）。"""
    names = list(groups_dict.keys())
    groups = [_clean_floats(groups_dict[nm]) for nm in names]
    k = len(names)
    ns = [len(g) for g in groups]
    n_tot = sum(ns)
    df_w = n_tot - k
    if k < 2 or df_w <= 0:
        return []
    means = [mean_val(g) for g in groups]
    ss_w = math.fsum(math.fsum((x - means[i]) ** 2 for x in groups[i]) for i in range(k))
    ms_w = ss_w / df_w
    q_crit = studentized_range_ppf(ci_level, k, float(df_w))
    out: List[Dict[str, Any]] = []
    for i in range(k):
        for j in range(i + 1, k):
            diff = means[i] - means[j]
            se_tk = math.sqrt(0.5 * ms_w * (1.0 / ns[i] + 1.0 / ns[j]))
            if se_tk == 0.0:
                q_stat = math.inf if diff != 0.0 else 0.0
                p_adj = 0.0 if diff != 0.0 else 1.0
                ci = [diff, diff]
            else:
                q_stat = abs(diff) / se_tk
                p_adj = studentized_range_sf(q_stat, k, float(df_w))
                half_w = q_crit * se_tk
                ci = [diff - half_w, diff + half_w]
            # 效应量：pooled Hedges' g
            es = two_sample_t_test(groups[i], groups[j], equal_var=True, ci_level=ci_level, labels=(names[i], names[j])).get("effect_size")
            out.append({
                "pair": f"{names[i]} vs {names[j]}",
                "method": "Tukey-Kramer HSD",
                "statistic": q_stat,
                "statistic_name": "q",
                "df": float(df_w),
                "diff": diff,
                "diff_ci": ci,
                "p_raw": p_adj,
                "p_adjusted": p_adj,
                "mc_method": "tukey_kramer_hsd",
                "significant_after_adjustment": (p_adj is not None and p_adj < alpha),
                "effect_size": es,
            })
    return out


def games_howell_posthoc(groups_dict: Dict[str, Sequence[float]], alpha: float = 0.05, ci_level: float = 0.95) -> List[Dict[str, Any]]:
    """Games-Howell 事后两两比较（正态 + 方差不齐，Welch-Satterthwaite 自由度）。"""
    names = list(groups_dict.keys())
    groups = [_clean_floats(groups_dict[nm]) for nm in names]
    k = len(names)
    if k < 2:
        return []
    ns = [len(g) for g in groups]
    means = [mean_val(g) for g in groups]
    vars_g = [var_sample(g, ddof=1) for g in groups]
    out: List[Dict[str, Any]] = []
    for i in range(k):
        for j in range(i + 1, k):
            diff = means[i] - means[j]
            vi = vars_g[i] / ns[i]
            vj = vars_g[j] / ns[j]
            se_gh = math.sqrt(0.5 * (vi + vj))
            denom = (vi * vi) / (ns[i] - 1) + (vj * vj) / (ns[j] - 1)
            df_ij = ((vi + vj) ** 2) / denom if denom > 0.0 else float(min(ns[i], ns[j]) - 1)
            if se_gh == 0.0:
                q_stat = math.inf if diff != 0.0 else 0.0
                p_adj = 0.0 if diff != 0.0 else 1.0
                ci = [diff, diff]
            else:
                q_stat = abs(diff) / se_gh
                p_adj = studentized_range_sf(q_stat, k, df_ij)
                q_crit = studentized_range_ppf(ci_level, k, df_ij)
                half_w = q_crit * se_gh
                ci = [diff - half_w, diff + half_w]
            es = two_sample_t_test(groups[i], groups[j], equal_var=False, ci_level=ci_level, labels=(names[i], names[j])).get("effect_size")
            out.append({
                "pair": f"{names[i]} vs {names[j]}",
                "method": "Games-Howell",
                "statistic": q_stat,
                "statistic_name": "q",
                "df": df_ij,
                "diff": diff,
                "diff_ci": ci,
                "p_raw": p_adj,
                "p_adjusted": p_adj,
                "mc_method": "games_howell",
                "significant_after_adjustment": (p_adj is not None and p_adj < alpha),
                "effect_size": es,
            })
    return out


def dunn_posthoc(groups_dict: Dict[str, Sequence[float]], mc_method: str = "holm", alpha: float = 0.05) -> List[Dict[str, Any]]:
    """Dunn's 事后两两比较（Kruskal-Wallis 配套，含结校正合并秩方差 + Holm/BH 校正）。"""
    names = list(groups_dict.keys())
    groups = [_clean_floats(groups_dict[nm]) for nm in names]
    k = len(names)
    if k < 2:
        return []
    ns = [len(g) for g in groups]
    n_tot = sum(ns)
    combined: List[float] = []
    for g in groups:
        combined.extend(g)
    ranks, ties = average_ranks(combined)
    tie_corr = math.fsum(t ** 3 - t for t in ties) / (12.0 * (n_tot - 1)) if n_tot > 1 else 0.0
    base_var = (n_tot * (n_tot + 1)) / 12.0 - tie_corr
    pos = 0
    mean_ranks: List[float] = []
    for ni in ns:
        mean_ranks.append(math.fsum(ranks[pos : pos + ni]) / ni)
        pos += ni

    raw_ps: List[Optional[float]] = []
    out: List[Dict[str, Any]] = []
    for i in range(k):
        for j in range(i + 1, k):
            r_diff = mean_ranks[i] - mean_ranks[j]
            se = math.sqrt(max(0.0, base_var * (1.0 / ns[i] + 1.0 / ns[j])))
            if se == 0.0:
                z_stat = 0.0
                p_raw = 1.0
            else:
                z_stat = r_diff / se
                p_raw = min(1.0, 2.0 * norm_sf(abs(z_stat)))
            raw_ps.append(p_raw)
            med_diff = quantile(sorted(groups[i]), 0.5) - quantile(sorted(groups[j]), 0.5)
            # Cliff's delta / rank-biserial
            mwu_es = mann_whitney_u(groups[i], groups[j], labels=(names[i], names[j]), n_boot=0).get("effect_size")
            out.append({
                "pair": f"{names[i]} vs {names[j]}",
                "method": f"Dunn's test ({mc_method.upper()})",
                "statistic": z_stat,
                "statistic_name": "z",
                "diff": med_diff,
                "diff_ci": None,
                "p_raw": p_raw,
                "effect_size": mwu_es,
            })
    adj_ps = adjust_pvalues(raw_ps, method=mc_method)
    for item, pa in zip(out, adj_ps):
        item["mc_method"] = mc_method
        item["p_adjusted"] = pa
        item["significant_after_adjustment"] = (pa is not None and pa < alpha)
    return out


def _log_hypergeom(a: int, b: int, c: int, d: int) -> float:
    n = a + b + c + d
    return (
        math.lgamma(a + b + 1)
        + math.lgamma(c + d + 1)
        + math.lgamma(a + c + 1)
        + math.lgamma(b + d + 1)
        - math.lgamma(n + 1)
        - math.lgamma(a + 1)
        - math.lgamma(b + 1)
        - math.lgamma(c + 1)
        - math.lgamma(d + 1)
    )


def fisher_exact_2x2(a: int, b: int, c: int, d: int) -> Dict[str, Any]:
    r1, r2 = a + b, c + d
    c1, c2 = a + c, b + d
    log_p_obs = _log_hypergeom(a, b, c, d)
    p_obs = math.exp(log_p_obs)
    lo = max(0, r1 - c2)
    hi = min(r1, c1)
    p_two = 0.0
    for k in range(lo, hi + 1):
        pk = math.exp(_log_hypergeom(k, r1 - k, c1 - k, r2 - (c1 - k)))
        if pk <= p_obs * (1.0 + 1e-12):
            p_two += pk
    return {"test": "Fisher's exact test (2x2)", "p_value": min(1.0, p_two), "observed_prob": p_obs}


def contingency_chi2(table: Sequence[Sequence[int]], row_labels: Sequence[str], col_labels: Sequence[str], ci_level: float = 0.95) -> Dict[str, Any]:
    rows = len(table)
    cols = len(table[0]) if rows > 0 else 0
    if rows < 2 or cols < 2:
        return {"test": "Chi-square independence", "status": "insufficient_dimensions"}
    row_sums = [sum(r) for r in table]
    col_sums = [sum(table[i][j] for i in range(rows)) for j in range(cols)]
    n_tot = sum(row_sums)
    if n_tot == 0:
        return {"test": "Chi-square independence", "status": "empty_table"}

    expected = [[row_sums[i] * col_sums[j] / n_tot for j in range(cols)] for i in range(rows)]
    min_exp = min(expected[i][j] for i in range(rows) for j in range(cols))
    cells_lt_5 = sum(1 for i in range(rows) for j in range(cols) if expected[i][j] < 5.0)
    pct_lt_5 = cells_lt_5 / (rows * cols) * 100.0
    chi2 = math.fsum(
        ((table[i][j] - expected[i][j]) ** 2) / expected[i][j]
        for i in range(rows)
        for j in range(cols)
        if expected[i][j] > 0
    )
    df = (rows - 1) * (cols - 1)
    p_chi2 = chi2_sf(chi2, float(df))
    cramers_v = math.sqrt(chi2 / (n_tot * min(rows - 1, cols - 1))) if n_tot > 0 else 0.0

    result: Dict[str, Any] = {
        "test": "Pearson Chi-square test of independence",
        "status": "ok",
        "n_total": n_tot,
        "shape": [rows, cols],
        "row_labels": list(row_labels),
        "col_labels": list(col_labels),
        "observed": [list(r) for r in table],
        "expected": expected,
        "min_expected": min_exp,
        "cells_expected_lt_5": cells_lt_5,
        "pct_expected_lt_5": pct_lt_5,
        "statistic": chi2,
        "df": df,
        "p_value": p_chi2,
        "effect_size": {
            "name": "Cramer's V",
            "value": cramers_v,
            "magnitude": interpret_cramers_v(cramers_v, min(rows - 1, cols - 1)),
        },
        "assumption_warning": (
            f"存在 {cells_lt_5} 个单元格（{pct_lt_5:.1f}%）期望频数 < 5（最小 {min_exp:.2f}），标准卡方近似可靠性下降。"
            if cells_lt_5 > 0
            else ""
        ),
    }

    if rows == 2 and cols == 2:
        a, b = table[0][0], table[0][1]
        c, d = table[1][0], table[1][1]
        yates = n_tot * (max(0.0, abs(a * d - b * c) - n_tot / 2.0) ** 2) / max(1.0, row_sums[0] * row_sums[1] * col_sums[0] * col_sums[1])
        result["yates_chi2"] = {"statistic": yates, "df": 1, "p_value": chi2_sf(yates, 1.0)}
        result["fisher_exact"] = fisher_exact_2x2(a, b, c, d)
        # Haldane-Anscombe 修正处理 0 单元格
        corr = 0.5 if 0 in (a, b, c, d) else 0.0
        a2, b2, c2, d2 = a + corr, b + corr, c + corr, d + corr
        odds_ratio = (a2 * d2) / (b2 * c2)
        se_log_or = math.sqrt(1.0 / a2 + 1.0 / b2 + 1.0 / c2 + 1.0 / d2)
        z_crit = norm_ppf(0.5 + ci_level / 2.0)
        result["odds_ratio"] = {
            "value": odds_ratio,
            "ci_lower": math.exp(math.log(odds_ratio) - z_crit * se_log_or),
            "ci_upper": math.exp(math.log(odds_ratio) + z_crit * se_log_or),
            "ci_level": ci_level,
            "haldane_anscombe_0_5_applied": corr > 0.0,
        }
        if min_exp < 5.0:
            result["recommended_primary"] = "Fisher's exact test (2x2)"
        else:
            result["recommended_primary"] = "Pearson Chi-square (2x2)"
    else:
        result["recommended_primary"] = "Pearson Chi-square"
    return result


# ---------------------------------------------------------------------------
# 自动假设驱动的组间比较流水线
# ---------------------------------------------------------------------------

def auto_compare_groups(
    groups_dict: Dict[str, Sequence[float]],
    alpha: float = 0.05,
    ci_level: float = 0.95,
    mc_method: str = "holm",
    seed: int = 42,
    n_boot: int = 2000,
) -> Dict[str, Any]:
    """根据正态性、方差齐性、样本量与组数自动选择主检验，同时保留敏感性备选检验。"""
    names = list(groups_dict.keys())
    groups = [_clean_floats(groups_dict[k]) for k in names]
    k = len(names)
    desc_by_group = {
        names[i]: descriptive_stats(groups[i], ci_level=ci_level, seed=seed + i, n_boot=n_boot)
        for i in range(k)
    }
    norm_by_group: Dict[str, Any] = {}
    all_normal = True
    any_small = False
    for i, nm in enumerate(names):
        g = groups[i]
        if len(g) < 3:
            norm_by_group[nm] = {"status": "insufficient_n", "n": len(g)}
            all_normal = False
            any_small = True
            continue
        if len(g) < 15:
            any_small = True
        sw = shapiro_wilk(g) if len(g) <= 5000 else dagostino_pearson_test(g)
        norm_by_group[nm] = sw
        p_norm = sw.get("p_value")
        # 大样本下仅当偏度/峰度明显非正态且 p<alpha 才判定为实质非正态
        if sw.get("status") != "ok" or p_norm is None:
            all_normal = False
        elif len(g) <= 300 and p_norm < alpha:
            all_normal = False
        elif len(g) > 300:
            sk = desc_by_group[nm].get("skewness_g1")
            ku = desc_by_group[nm].get("excess_kurtosis_g2")
            if (sk is not None and abs(sk) > 1.0) or (ku is not None and abs(ku) > 2.0):
                all_normal = False

    bf = levene_test(groups, center="median")
    equal_var = (bf.get("status") == "ok" and bf.get("p_value") is not None and bf["p_value"] >= alpha)
    rationale: List[str] = []

    if k < 2 or any(len(g) < 2 for g in groups):
        return {
            "status": "insufficient_groups_or_n",
            "k_groups": k,
            "descriptives": desc_by_group,
            "assumptions": {"normality": norm_by_group, "homoscedasticity": bf},
        }

    # 两独立组比较
    if k == 2:
        t_welch = two_sample_t_test(groups[0], groups[1], equal_var=False, ci_level=ci_level, labels=(names[0], names[1]))
        t_stud = two_sample_t_test(groups[0], groups[1], equal_var=True, ci_level=ci_level, labels=(names[0], names[1]))
        mwu = mann_whitney_u(groups[0], groups[1], ci_level=ci_level, labels=(names[0], names[1]), seed=seed, n_boot=n_boot)
        if all_normal:
            if equal_var:
                primary = t_welch
                rationale.append("两组均未显著偏离正态且 Brown-Forsythe 方差齐性检验通过；默认采用对轻微异方差更稳健的 Welch's t-test（同时给出 Student's t 与 Mann-Whitney U 敏感性对照）。")
            else:
                primary = t_welch
                rationale.append("两组未显著偏离正态但方差不齐（Brown-Forsythe p < alpha），选用 Welch's t-test。")
        else:
            primary = mwu
            if any_small:
                rationale.append("存在小样本或正态性假设不成立/无法验证，选用非参数 Mann-Whitney U 检验（同时保留 Welch's t-test 作为敏感性参考）。")
            else:
                rationale.append("存在非正态分布信号，选用非参数 Mann-Whitney U 检验（同时保留 Welch's t-test 作为敏感性参考）。")
        return {
            "status": "ok",
            "design": "two_independent_groups",
            "k_groups": 2,
            "groups": names,
            "alpha": alpha,
            "descriptives": desc_by_group,
            "assumptions": {
                "normality": norm_by_group,
                "homoscedasticity": bf,
                "all_normal_practical": all_normal,
                "equal_variance": equal_var,
            },
            "selection_rationale": " ".join(rationale),
            "primary_test": primary,
            "sensitivity_tests": {
                "welch_t": t_welch,
                "student_t": t_stud,
                "mann_whitney_u": mwu,
            },
            "pairwise_posthoc": [],
        }

    # 多组 (>=3) 独立比较：精准三路分流 + 对应标准事后检验
    anova_f = one_way_anova(groups, welch=False)
    anova_w = one_way_anova(groups, welch=True)
    kw = kruskal_wallis(groups)
    grp_clean_dict = {names[i]: groups[i] for i in range(k)}

    if all_normal:
        if equal_var:
            primary = anova_f
            pairwise = tukey_kramer_posthoc(grp_clean_dict, alpha=alpha, ci_level=ci_level)
            posthoc_note = f"事后两两比较采用与经典 ANOVA 匹配的 Tukey-Kramer HSD（{len(pairwise)} 对），同步控制家族误差率（FWER）。"
            rationale.append(f"{k} 组均未显著偏离正态且 Brown-Forsythe 方差齐性通过，主检验选用 One-way ANOVA（Fisher's F）+ Tukey-Kramer HSD。")
        else:
            if anova_w.get("status") == "ok":
                primary = anova_w
                pairwise = games_howell_posthoc(grp_clean_dict, alpha=alpha, ci_level=ci_level)
                posthoc_note = f"事后两两比较采用与 Welch ANOVA 匹配的 Games-Howell（Welch-Satterthwaite 自由度，{len(pairwise)} 对）。"
                rationale.append(f"{k} 组近似正态但方差不齐（Brown-Forsythe p < alpha），主检验选用 Welch's ANOVA + Games-Howell。")
            else:
                primary = kw
                pairwise = dunn_posthoc(grp_clean_dict, mc_method=mc_method, alpha=alpha)
                posthoc_note = f"因存在组内方差为 0，降级为 Kruskal-Wallis H + Dunn's test（{mc_method.upper()} 校正，{len(pairwise)} 对）。"
                rationale.append("存在组内方差为 0 导致 Welch ANOVA 不适用，降级为非参数 Kruskal-Wallis H + Dunn's test。")
    else:
        primary = kw
        pairwise = dunn_posthoc(grp_clean_dict, mc_method=mc_method, alpha=alpha)
        posthoc_note = f"事后两两比较采用与 Kruskal-Wallis 匹配的 Dunn's test（含结校正合并秩方差 + {mc_method.upper()} 校正，{len(pairwise)} 对）。"
        rationale.append(f"{k} 组存在非正态分布或小样本风险，主检验选用 Kruskal-Wallis H + Dunn's test（{mc_method.upper()}），避免误套两样本 t 检验或经典 ANOVA。")

    return {
        "status": "ok",
        "design": "multi_independent_groups",
        "k_groups": k,
        "groups": names,
        "alpha": alpha,
        "mc_method": pairwise[0]["mc_method"] if pairwise else mc_method,
        "descriptives": desc_by_group,
        "assumptions": {
            "normality": norm_by_group,
            "homoscedasticity": bf,
            "all_normal_practical": all_normal,
            "equal_variance": equal_var,
        },
        "selection_rationale": " ".join(rationale),
        "primary_test": primary,
        "sensitivity_tests": {
            "one_way_anova": anova_f,
            "welch_anova": anova_w,
            "kruskal_wallis": kw,
        },
        "pairwise_posthoc": pairwise,
        "posthoc_note": posthoc_note,
    }
