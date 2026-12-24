"""纯 Python 3 标准库统计与检验数学库 v3（零强制第三方依赖）。

新增 v3 能力：
- t 分布分位数 t_crit（基于正则化不完全 Beta 二分求逆）与系数/配对差值 95% CI
- Shapiro-Wilk 正态性检验（优先调用环境 scipy.stats.shapiro；缺失时用纯标准库正态分数相关 W 近似；
  n > 5000 自动切换偏度/峰度判据）
- Breusch-Pagan 异方差检验（LM = n * R^2_aux，卡方 p 值）
- 分类自变量 one-hot 编码辅助与 OLS 残差表输出
- 配对 t 检验（Cohen's dz + 95% CI）与 Wilcoxon 符号秩检验（tie 修正 + rank-biserial 效应量）
"""
from __future__ import annotations

import importlib.util
import math
from typing import Any, Sequence

HAS_SCIPY = importlib.util.find_spec("scipy") is not None


def is_finite_number(x: Any) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(float(x))


def safe_float(x: float | None, ndigits: int | None = None) -> float | None:
    if x is None or not math.isfinite(x):
        return None
    val = float(x)
    if val == 0.0:
        val = 0.0
    return round(val, ndigits) if ndigits is not None else val


def _betacf(a: float, b: float, x: float) -> float:
    max_iter = 200
    eps = 3.0e-12
    fpmin = 1.0e-300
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
        del_val = d * c
        h *= del_val
        if abs(del_val - 1.0) < eps:
            break
    return h


def betainc(a: float, b: float, x: float) -> float:
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    if a <= 0.0 or b <= 0.0:
        return float("nan")
    bt = math.exp(
        math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b)
        + a * math.log(x) + b * math.log(1.0 - x)
    )
    if x < (a + 1.0) / (a + b + 2.0):
        return max(0.0, min(1.0, bt * _betacf(a, b, x) / a))
    return max(0.0, min(1.0, 1.0 - bt * _betacf(b, a, 1.0 - x) / b))


def gammaincc(a: float, x: float) -> float:
    if x <= 0.0:
        return 1.0
    if a <= 0.0:
        return float("nan")
    gln = math.lgamma(a)
    if x < a + 1.0:
        ap = a
        summ = 1.0 / a
        delt = summ
        for _ in range(300):
            ap += 1.0
            delt *= x / ap
            summ += delt
            if abs(delt) < abs(summ) * 1.0e-12:
                break
        p_lower = summ * math.exp(-x + a * math.log(x) - gln)
        return max(0.0, min(1.0, 1.0 - p_lower))
    fpmin = 1.0e-300
    b = x + 1.0 - a
    c = 1.0 / fpmin
    d = 1.0 / b if abs(b) >= fpmin else 1.0 / fpmin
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
        if abs(delt - 1.0) < 1.0e-12:
            break
    return max(0.0, min(1.0, math.exp(-x + a * math.log(x) - gln) * h))


def norm_cdf(z: float) -> float:
    return 0.5 * (1.0 + math.erf(z / math.sqrt(2.0)))


def norm_ppf(p: float) -> float:
    """Peter Acklam 分段有理逼近求标准正态逆 CDF（精度 ~1.15e-9）。"""
    if p <= 0.0:
        return -math.inf
    if p >= 1.0:
        return math.inf
    a = (-3.969683028665376e+01, 2.209460984245205e+02, -2.759285104469687e+02,
         1.383577518672690e+02, -3.066479806614716e+01, 2.506628277459239e+00)
    b = (-5.447609879822406e+01, 1.615858368580409e+02, -1.556989798598866e+02,
         6.680131188771972e+01, -1.328068155288572e+01)
    c = (-7.784894002430293e-03, -3.223964580411365e-01, -2.400758277161838e+00,
         -2.549732539343734e+00, 4.374664141464968e+00, 2.938163982698783e+00)
    d = (7.784695709041462e-03, 3.224671290700398e-01, 2.445134137142996e+00,
         3.754408661907416e+00)
    plow, phigh = 0.02425, 1.0 - 0.02425
    if p < plow:
        q = math.sqrt(-2.0 * math.log(p))
        return (((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]) / \
               ((((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1.0)
    if p > phigh:
        q = math.sqrt(-2.0 * math.log(1.0 - p))
        return -(((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]) / \
                ((((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1.0)
    q = p - 0.5
    r = q * q
    return (((((a[0] * r + a[1]) * r + a[2]) * r + a[3]) * r + a[4]) * r + a[5]) * q / \
           (((((b[0] * r + b[1]) * r + b[2]) * r + b[3]) * r + b[4]) * r + 1.0)


def norm_two_sided_p(z: float) -> float:
    return max(0.0, min(1.0, math.erfc(abs(z) / math.sqrt(2.0))))


def t_two_sided_p(t_stat: float, df: float) -> float | None:
    if not math.isfinite(t_stat) or not math.isfinite(df) or df <= 0.0:
        return None
    x = df / (df + t_stat * t_stat)
    return max(0.0, min(1.0, betainc(df / 2.0, 0.5, x)))


def t_crit_two_sided(df: float, confidence: float = 0.95) -> float:
    """二分法求解双侧 t 临界值（如 95% CI 对应 t_{0.975, df}），纯标准库高精度。"""
    if df <= 0.0:
        return 1.959963984540054
    target_p = 1.0 - confidence
    if df > 1e5:
        return norm_ppf(1.0 - target_p / 2.0)
    lo, hi = 0.0, 100.0
    while (t_two_sided_p(hi, df) or 0.0) > target_p and hi < 1e6:
        hi *= 2.0
    for _ in range(80):
        mid = 0.5 * (lo + hi)
        pm = t_two_sided_p(mid, df)
        if pm is None:
            break
        if pm > target_p:
            lo = mid
        else:
            hi = mid
        if hi - lo < 1e-9:
            break
    return 0.5 * (lo + hi)


def f_upper_p(f_stat: float, df1: float, df2: float) -> float | None:
    if not math.isfinite(f_stat) or df1 <= 0.0 or df2 <= 0.0:
        return None
    if f_stat <= 0.0:
        return 1.0
    x = df2 / (df2 + df1 * f_stat)
    return max(0.0, min(1.0, betainc(df2 / 2.0, df1 / 2.0, x)))


def chi2_upper_p(chi2_stat: float, df: float) -> float | None:
    if not math.isfinite(chi2_stat) or df <= 0.0:
        return None
    if chi2_stat <= 0.0:
        return 1.0
    return max(0.0, min(1.0, gammaincc(df / 2.0, chi2_stat / 2.0)))


def quantile_linear(sorted_vals: Sequence[float], q: float) -> float | None:
    n = len(sorted_vals)
    if n == 0:
        return None
    if n == 1:
        return float(sorted_vals[0])
    pos = max(0.0, min(1.0, q)) * (n - 1)
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    if lo == hi:
        return float(sorted_vals[lo])
    frac = pos - lo
    return float(sorted_vals[lo]) * (1.0 - frac) + float(sorted_vals[hi]) * frac


def average_ranks(values: Sequence[float]) -> tuple[list[float], list[int]]:
    n = len(values)
    indexed = sorted(enumerate(values), key=lambda kv: kv[1])
    ranks = [0.0] * n
    tie_counts: list[int] = []
    i = 0
    while i < n:
        j = i
        while j + 1 < n and indexed[j + 1][1] == indexed[i][1]:
            j += 1
        avg_rank = (i + j) / 2.0 + 1.0
        for k in range(i, j + 1):
            ranks[indexed[k][0]] = avg_rank
        count = j - i + 1
        if count > 1:
            tie_counts.append(count)
        i = j + 1
    return ranks, tie_counts


def describe(values: Sequence[float]) -> dict[str, Any]:
    clean = sorted(float(v) for v in values if is_finite_number(v))
    n = len(clean)
    if n == 0:
        return {
            "n": 0, "mean": None, "sd": None, "se": None,
            "median": None, "q1": None, "q3": None, "iqr": None,
            "min": None, "max": None, "mad": None,
            "skewness": None, "excess_kurtosis": None, "cv": None,
            "iqr_lower": None, "iqr_upper": None,
            "iqr_outlier_count": 0, "mad_outlier_count": 0,
            "warnings": ["empty_numeric_series"],
        }
    mean = sum(clean) / n
    if n >= 2:
        var = sum((x - mean) ** 2 for x in clean) / (n - 1)
        sd = math.sqrt(max(0.0, var))
        se = sd / math.sqrt(n)
    else:
        sd = None
        se = None
    q1 = quantile_linear(clean, 0.25)
    median = quantile_linear(clean, 0.5)
    q3 = quantile_linear(clean, 0.75)
    iqr = (q3 - q1) if (q1 is not None and q3 is not None) else None
    abs_devs = sorted(abs(x - median) for x in clean) if median is not None else []
    mad = quantile_linear(abs_devs, 0.5) if abs_devs else None

    warnings: list[str] = []
    if n == 1:
        warnings.append("single_observation_sd_undefined")
    if sd == 0.0:
        warnings.append("zero_variance")

    skew = None
    ex_kurt = None
    if n >= 3 and sd is not None and sd > 0.0:
        skew = sum(((x - mean) / sd) ** 3 for x in clean) / n
        ex_kurt = sum(((x - mean) / sd) ** 4 for x in clean) / n - 3.0

    cv = (sd / abs(mean)) if (sd is not None and mean != 0.0) else None
    iqr_lo = (q1 - 1.5 * iqr) if (q1 is not None and iqr is not None) else None
    iqr_hi = (q3 + 1.5 * iqr) if (q3 is not None and iqr is not None) else None
    iqr_out = sum(1 for x in clean if iqr_lo is not None and iqr_hi is not None and (x < iqr_lo or x > iqr_hi))
    mad_out = 0
    if mad is not None and mad > 0.0 and median is not None:
        mad_out = sum(1 for x in clean if abs(0.6745 * (x - median) / mad) > 3.5)

    return {
        "n": n, "mean": safe_float(mean), "sd": safe_float(sd), "se": safe_float(se),
        "median": safe_float(median), "q1": safe_float(q1), "q3": safe_float(q3), "iqr": safe_float(iqr),
        "min": safe_float(clean[0]), "max": safe_float(clean[-1]), "mad": safe_float(mad),
        "skewness": safe_float(skew), "excess_kurtosis": safe_float(ex_kurt), "cv": safe_float(cv),
        "iqr_lower": safe_float(iqr_lo), "iqr_upper": safe_float(iqr_hi),
        "iqr_outlier_count": iqr_out, "mad_outlier_count": mad_out,
        "warnings": warnings,
    }


def normality_diagnostic(values: Sequence[float], alpha: float = 0.05) -> dict[str, Any]:
    """正态性诊断：n<=5000 优先 Shapiro-Wilk（scipy 精确版或纯标准库 Shapiro-Francia 近似）；n>5000 切偏度/峰度判据。"""
    clean = [float(v) for v in values if is_finite_number(v)]
    n = len(clean)
    if n < 3:
        return {
            "method": "insufficient_n", "n": n, "statistic": None, "p_value": None,
            "normal_plausible": None, "note": "sample_size_lt_3",
        }
    mean = sum(clean) / n
    m2 = sum((x - mean) ** 2 for x in clean) / n
    if m2 <= 0.0:
        return {
            "method": "zero_variance", "n": n, "statistic": None, "p_value": None,
            "normal_plausible": False, "note": "zero_variance",
        }
    skew = sum((x - mean) ** 3 for x in clean) / n / (m2 ** 1.5)
    ex_kurt = sum((x - mean) ** 4 for x in clean) / n / (m2 ** 2) - 3.0

    # 大样本 n > 5000：自动切偏度/峰度判据（避免 Shapiro/JB 对微小偏离过度敏感）
    if n > 5000:
        plausible = (abs(skew) < 2.0) and (abs(ex_kurt) < 7.0)
        return {
            "method": "skew_kurtosis_large_n",
            "n": n,
            "skewness": safe_float(skew),
            "excess_kurtosis": safe_float(ex_kurt),
            "statistic": None,
            "p_value": None,
            "alpha": alpha,
            "normal_plausible": bool(plausible),
            "note": "n_gt_5000_switched_to_skew_kurt_rule",
        }

    # 优先精确 scipy.stats.shapiro
    if HAS_SCIPY:
        try:
            from scipy import stats as sp_stats
            res = sp_stats.shapiro(clean)
            stat_v = float(res.statistic)
            p_v = float(res.pvalue)
            return {
                "method": "shapiro_wilk",
                "n": n,
                "skewness": safe_float(skew),
                "excess_kurtosis": safe_float(ex_kurt),
                "statistic": safe_float(stat_v),
                "p_value": safe_float(p_v),
                "alpha": alpha,
                "normal_plausible": bool(p_v >= alpha),
                "note": "scipy_exact_shapiro",
            }
        except Exception:
            pass

    # 纯标准库回退：Shapiro-Francia W' + Royston (1993) 正态近似
    xs = sorted(clean)
    mtilde = [norm_ppf((i + 1 - 0.375) / (n + 0.25)) for i in range(n)]
    m_norm_sq = sum(m * m for m in mtilde)
    num = sum(m * (x - mean) for m, x in zip(mtilde, xs))
    den = m_norm_sq * (n * m2)
    w_prime = max(0.0, min(1.0, (num * num) / den)) if den > 0 else 1.0
    if n >= 5:
        u = math.log(n)
        v = math.log(u)
        mu = -1.2725 + 1.0521 * (v - u)
        sig = 1.0308 - 0.26758 * (v + 2.0 / u)
        if sig > 0 and w_prime < 1.0:
            z = (math.log(1.0 - w_prime) - mu) / sig
            p_val = max(0.0, min(1.0, 1.0 - norm_cdf(z)))
        else:
            p_val = 1.0
        return {
            "method": "shapiro_francia_approx",
            "n": n,
            "skewness": safe_float(skew),
            "excess_kurtosis": safe_float(ex_kurt),
            "statistic": safe_float(w_prime),
            "p_value": safe_float(p_val),
            "alpha": alpha,
            "normal_plausible": bool(p_val >= alpha),
            "note": "stdlib_shapiro_francia_fallback",
        }

    # n in [3, 4]：用偏度/峰度粗判
    return {
        "method": "skew_kurtosis_small_n",
        "n": n,
        "skewness": safe_float(skew),
        "excess_kurtosis": safe_float(ex_kurt),
        "statistic": safe_float(w_prime),
        "p_value": None,
        "alpha": alpha,
        "normal_plausible": bool(abs(skew) < 1.5),
        "note": "low_power_small_n",
    }


def levene_brown_forsythe(groups: Sequence[Sequence[float]], alpha: float = 0.05) -> dict[str, Any]:
    clean_groups = [[float(v) for v in g if is_finite_number(v)] for g in groups]
    clean_groups = [g for g in clean_groups if len(g) >= 2]
    k = len(clean_groups)
    total_n = sum(len(g) for g in clean_groups)
    if k < 2 or total_n <= k:
        return {
            "method": "brown_forsythe_levene", "statistic": None,
            "df1": None, "df2": None, "p_value": None,
            "equal_variance_plausible": None, "note": "insufficient_groups_or_samples",
        }
    z_groups: list[list[float]] = []
    for g in clean_groups:
        med = quantile_linear(sorted(g), 0.5)
        assert med is not None
        z_groups.append([abs(x - med) for x in g])
    all_z = [v for g in z_groups for v in g]
    grand_mean = sum(all_z) / total_n
    ss_between = sum(len(g) * ((sum(g) / len(g)) - grand_mean) ** 2 for g in z_groups)
    ss_within = sum(sum((v - sum(g) / len(g)) ** 2 for v in g) for g in z_groups)
    df1 = k - 1
    df2 = total_n - k
    if ss_within <= 0.0:
        return {
            "method": "brown_forsythe_levene", "statistic": None if ss_between > 0 else 0.0,
            "df1": df1, "df2": df2, "p_value": 0.0 if ss_between > 0 else 1.0,
            "equal_variance_plausible": ss_between == 0, "note": "zero_within_deviation",
        }
    f_stat = (ss_between / df1) / (ss_within / df2)
    p = f_upper_p(f_stat, df1, df2)
    return {
        "method": "brown_forsythe_levene", "statistic": safe_float(f_stat),
        "df1": df1, "df2": df2, "p_value": safe_float(p), "alpha": alpha,
        "equal_variance_plausible": bool(p is not None and p >= alpha), "note": "ok",
    }


def two_sample_tests(g1: Sequence[float], g2: Sequence[float]) -> dict[str, Any]:
    a = [float(v) for v in g1 if is_finite_number(v)]
    b = [float(v) for v in g2 if is_finite_number(v)]
    n1, n2 = len(a), len(b)
    if n1 < 2 or n2 < 2:
        return {"error": "insufficient_sample_size", "n1": n1, "n2": n2}
    m1, m2 = sum(a) / n1, sum(b) / n2
    v1 = sum((x - m1) ** 2 for x in a) / (n1 - 1)
    v2 = sum((x - m2) ** 2 for x in b) / (n2 - 1)
    diff = m1 - m2

    se_w = math.sqrt(v1 / n1 + v2 / n2)
    if se_w > 0.0:
        t_w = diff / se_w
        denom = ((v1 / n1) ** 2) / (n1 - 1) + ((v2 / n2) ** 2) / (n2 - 1)
        df_w = ((v1 / n1 + v2 / n2) ** 2) / denom if denom > 0.0 else float(n1 + n2 - 2)
        p_w = t_two_sided_p(t_w, df_w)
        tc_w = t_crit_two_sided(df_w, 0.95)
        ci_w = [safe_float(diff - tc_w * se_w), safe_float(diff + tc_w * se_w)]
    else:
        t_w, df_w, p_w = (0.0 if diff == 0.0 else math.copysign(math.inf, diff)), float(n1 + n2 - 2), (1.0 if diff == 0.0 else 0.0)
        ci_w = [safe_float(diff), safe_float(diff)]

    df_s = n1 + n2 - 2
    sp2 = ((n1 - 1) * v1 + (n2 - 1) * v2) / df_s
    se_s = math.sqrt(sp2 * (1.0 / n1 + 1.0 / n2))
    if se_s > 0.0:
        t_s = diff / se_s
        p_s = t_two_sided_p(t_s, float(df_s))
    else:
        t_s, p_s = (0.0 if diff == 0.0 else math.copysign(math.inf, diff)), (1.0 if diff == 0.0 else 0.0)

    sp = math.sqrt(max(0.0, sp2))
    cohens_d = (diff / sp) if sp > 0.0 else None
    j_corr = 1.0 - 3.0 / (4.0 * df_s - 1.0) if df_s > 1 else 1.0
    hedges_g = (cohens_d * j_corr) if cohens_d is not None else None

    combined = a + b
    ranks, ties = average_ranks(combined)
    r1 = sum(ranks[:n1])
    u1 = r1 - n1 * (n1 + 1) / 2.0
    u2 = n1 * n2 - u1
    u_min = min(u1, u2)
    mu_u = n1 * n2 / 2.0
    n_tot = n1 + n2
    tie_term = sum(t ** 3 - t for t in ties)
    denom_tie = n_tot * (n_tot - 1)
    sigma_u_sq = (n1 * n2 / 12.0) * ((n_tot + 1) - (tie_term / denom_tie if denom_tie > 0 else 0.0))
    if sigma_u_sq > 0.0:
        sigma_u = math.sqrt(sigma_u_sq)
        z_abs = max(0.0, abs(u1 - mu_u) - 0.5)
        z_u = math.copysign(z_abs / sigma_u, u1 - mu_u) if z_abs > 0 else 0.0
        p_u = norm_two_sided_p(z_u)
    else:
        z_u, p_u = 0.0, 1.0
    cliffs_delta = (2.0 * u1 / (n1 * n2)) - 1.0

    return {
        "n1": n1, "n2": n2,
        "mean_diff": safe_float(diff),
        "ci95_welch": ci_w,
        "welch_t": {"statistic": safe_float(t_w), "df": safe_float(df_w), "p_value": safe_float(p_w)},
        "student_t": {"statistic": safe_float(t_s), "df": float(df_s), "p_value": safe_float(p_s)},
        "mann_whitney_u": {"u1": safe_float(u1), "u_min": safe_float(u_min), "z": safe_float(z_u), "p_value": safe_float(p_u)},
        "effect_sizes": {"cohens_d": safe_float(cohens_d), "hedges_g": safe_float(hedges_g), "cliffs_delta": safe_float(cliffs_delta)},
    }


def paired_tests(xs: Sequence[float], ys: Sequence[float], alpha: float = 0.05) -> dict[str, Any]:
    """配对样本检验：配对 t（含 95% CI 与 Cohen's dz）+ Wilcoxon 符号秩检验（含 rank-biserial 相关）。"""
    pairs = [(float(x), float(y)) for x, y in zip(xs, ys) if is_finite_number(x) and is_finite_number(y)]
    n = len(pairs)
    if n < 2:
        return {"error": "insufficient_pairs", "n": n}
    diffs = [x - y for x, y in pairs]
    mean_d = sum(diffs) / n
    var_d = sum((d - mean_d) ** 2 for d in diffs) / (n - 1)
    sd_d = math.sqrt(max(0.0, var_d))
    se_d = sd_d / math.sqrt(n)
    df = n - 1
    if se_d > 0.0:
        t_stat = mean_d / se_d
        p_t = t_two_sided_p(t_stat, float(df))
        tc = t_crit_two_sided(float(df), 0.95)
        ci_lo, ci_hi = mean_d - tc * se_d, mean_d + tc * se_d
        cohens_dz = mean_d / sd_d
    else:
        t_stat = 0.0 if mean_d == 0.0 else math.copysign(math.inf, mean_d)
        p_t = 1.0 if mean_d == 0.0 else 0.0
        ci_lo, ci_hi = mean_d, mean_d
        cohens_dz = None

    # Wilcoxon signed-rank（忽略零差值，带 tie 修正与连续性修正）
    nz = [d for d in diffs if d != 0.0]
    n_nz = len(nz)
    if n_nz == 0:
        w_res = {"n_nonzero": 0, "w_plus": 0.0, "w_minus": 0.0, "w_stat": 0.0, "z": 0.0, "p_value": 1.0, "rank_biserial": 0.0}
    else:
        abs_nz = [abs(d) for d in nz]
        ranks, ties = average_ranks(abs_nz)
        w_plus = sum(r for d, r in zip(nz, ranks) if d > 0.0)
        w_minus = sum(r for d, r in zip(nz, ranks) if d < 0.0)
        w_tot = w_plus + w_minus
        rank_biserial = (w_plus - w_minus) / w_tot if w_tot > 0.0 else 0.0
        mu_w = n_nz * (n_nz + 1) / 4.0
        tie_term = sum(t ** 3 - t for t in ties) / 48.0
        var_w = n_nz * (n_nz + 1) * (2 * n_nz + 1) / 24.0 - tie_term
        if var_w > 0.0:
            z_abs = max(0.0, abs(w_plus - mu_w) - 0.5)
            z_w = math.copysign(z_abs / math.sqrt(var_w), w_plus - mu_w) if z_abs > 0 else 0.0
            p_w = norm_two_sided_p(z_w)
        else:
            z_w, p_w = 0.0, 1.0
        w_res = {
            "n_nonzero": n_nz,
            "w_plus": safe_float(w_plus),
            "w_minus": safe_float(w_minus),
            "w_stat": safe_float(min(w_plus, w_minus)),
            "z": safe_float(z_w),
            "p_value": safe_float(p_w),
            "rank_biserial": safe_float(rank_biserial),
        }

    norm_d = normality_diagnostic(diffs, alpha=alpha)
    rec = "paired_t" if norm_d.get("normal_plausible") is True else "wilcoxon_signed_rank"
    rec_p = p_t if rec == "paired_t" else w_res["p_value"]
    return {
        "n_pairs": n,
        "mean_diff": safe_float(mean_d),
        "sd_diff": safe_float(sd_d),
        "ci95_low": safe_float(ci_lo),
        "ci95_high": safe_float(ci_hi),
        "paired_t": {"statistic": safe_float(t_stat), "df": df, "p_value": safe_float(p_t), "cohens_dz": safe_float(cohens_dz)},
        "wilcoxon_signed_rank": w_res,
        "diff_normality": norm_d,
        "recommended_test": rec,
        "recommended_p_value": safe_float(rec_p),
    }


def multi_group_tests(groups: Sequence[Sequence[float]]) -> dict[str, Any]:
    clean = [[float(v) for v in g if is_finite_number(v)] for g in groups]
    clean = [g for g in clean if len(g) >= 2]
    k = len(clean)
    ns = [len(g) for g in clean]
    n_tot = sum(ns)
    if k < 2 or n_tot <= k:
        return {"error": "insufficient_groups_or_samples", "k": k, "total_n": n_tot}
    means = [sum(g) / len(g) for g in clean]
    vars_ = [sum((x - m) ** 2 for x in g) / (len(g) - 1) for g, m in zip(clean, means)]
    grand_mean = sum(x for g in clean for x in g) / n_tot
    ss_between = sum(n * (m - grand_mean) ** 2 for n, m in zip(ns, means))
    ss_within = sum((n - 1) * v for n, v in zip(ns, vars_))
    ss_total = ss_between + ss_within
    df1 = k - 1
    df2 = n_tot - k
    ms_within = ss_within / df2
    ms_between = ss_between / df1
    if ms_within > 0.0:
        f_anova = ms_between / ms_within
        p_anova = f_upper_p(f_anova, df1, df2)
    else:
        f_anova = 0.0 if ss_between == 0.0 else math.inf
        p_anova = 1.0 if ss_between == 0.0 else 0.0

    eta2 = (ss_between / ss_total) if ss_total > 0.0 else None
    omega2 = max(0.0, (ss_between - df1 * ms_within) / (ss_total + ms_within)) if (ss_total + ms_within) > 0.0 else None

    welch_res: dict[str, Any] = {"statistic": None, "df1": df1, "df2": None, "p_value": None, "note": "ok"}
    if all(v > 0.0 for v in vars_):
        ws = [n / v for n, v in zip(ns, vars_)]
        w_sum = sum(ws)
        mean_w = sum(w * m for w, m in zip(ws, means)) / w_sum
        a_term = sum(w * (m - mean_w) ** 2 for w, m in zip(ws, means)) / (k - 1)
        lambda_term = sum(((1.0 - w / w_sum) ** 2) / (n - 1) for w, n in zip(ws, ns))
        denom_w = 1.0 + (2.0 * (k - 2) / (k * k - 1)) * lambda_term
        f_w = a_term / denom_w
        df2_w = (k * k - 1) / (3.0 * lambda_term) if lambda_term > 0.0 else float(df2)
        p_w = f_upper_p(f_w, df1, df2_w)
        welch_res = {"statistic": safe_float(f_w), "df1": df1, "df2": safe_float(df2_w), "p_value": safe_float(p_w), "note": "ok"}
    else:
        welch_res["note"] = "zero_variance_in_at_least_one_group"

    all_vals = [x for g in clean for x in g]
    ranks, ties = average_ranks(all_vals)
    idx = 0
    r_sums: list[float] = []
    for n in ns:
        r_sums.append(sum(ranks[idx:idx + n]))
        idx += n
    h_raw = (12.0 / (n_tot * (n_tot + 1))) * sum((r * r) / n for r, n in zip(r_sums, ns)) - 3.0 * (n_tot + 1)
    tie_denom = n_tot ** 3 - n_tot
    tie_factor = 1.0 - (sum(t ** 3 - t for t in ties) / tie_denom) if tie_denom > 0 else 1.0
    if tie_factor > 0.0:
        h_corr = max(0.0, h_raw / tie_factor)
        p_kw = chi2_upper_p(h_corr, float(df1))
    else:
        h_corr, p_kw = 0.0, 1.0
    eps2_kw = max(0.0, (h_corr - k + 1) / (n_tot - k)) if n_tot > k else None

    return {
        "k": k, "total_n": n_tot,
        "anova": {"statistic": safe_float(f_anova), "df1": df1, "df2": df2, "p_value": safe_float(p_anova)},
        "welch_anova": welch_res,
        "kruskal_wallis": {"statistic": safe_float(h_corr), "df": df1, "p_value": safe_float(p_kw)},
        "effect_sizes": {"eta_squared": safe_float(eta2), "omega_squared": safe_float(omega2), "epsilon_squared_kw": safe_float(eps2_kw)},
    }


def correlation_pair(xs: Sequence[float], ys: Sequence[float]) -> dict[str, Any]:
    pairs = [(float(x), float(y)) for x, y in zip(xs, ys) if is_finite_number(x) and is_finite_number(y)]
    n = len(pairs)
    if n < 3:
        return {"n": n, "pearson_r": None, "pearson_p": None, "spearman_rho": None, "spearman_p": None, "note": "n_lt_3"}
    x_vals = [p[0] for p in pairs]
    y_vals = [p[1] for p in pairs]

    def _pearson(a: Sequence[float], b: Sequence[float]) -> tuple[float | None, float | None]:
        ma = sum(a) / len(a)
        mb = sum(b) / len(b)
        saa = sum((u - ma) ** 2 for u in a)
        sbb = sum((v - mb) ** 2 for v in b)
        if saa <= 0.0 or sbb <= 0.0:
            return None, None
        sab = sum((u - ma) * (v - mb) for u, v in zip(a, b))
        r = max(-1.0, min(1.0, sab / math.sqrt(saa * sbb)))
        if abs(r) >= 1.0 - 1e-15:
            return r, 0.0
        t_stat = r * math.sqrt((len(a) - 2) / (1.0 - r * r))
        return r, t_two_sided_p(t_stat, float(len(a) - 2))

    pr, pp = _pearson(x_vals, y_vals)
    rx, _ = average_ranks(x_vals)
    ry, _ = average_ranks(y_vals)
    sr, sp = _pearson(rx, ry)
    return {
        "n": n, "pearson_r": safe_float(pr), "pearson_p": safe_float(pp),
        "spearman_rho": safe_float(sr), "spearman_p": safe_float(sp),
        "note": "zero_variance_pair" if (pr is None and sr is None) else "ok",
    }


def adjust_pvalues(p_values: Sequence[float | None], method: str = "bh") -> list[float | None]:
    valid = [(i, float(p)) for i, p in enumerate(p_values) if p is not None and math.isfinite(p)]
    out: list[float | None] = [None] * len(p_values)
    m = len(valid)
    if m == 0:
        return out
    valid_sorted = sorted(valid, key=lambda kv: kv[1])
    if method == "holm":
        running_max = 0.0
        for rank, (orig_idx, p) in enumerate(valid_sorted):
            adj = min(1.0, (m - rank) * p)
            running_max = max(running_max, adj)
            out[orig_idx] = safe_float(running_max)
    else:
        adj_rev = [0.0] * m
        running_min = 1.0
        for rank in range(m - 1, -1, -1):
            p = valid_sorted[rank][1]
            adj = min(1.0, p * m / (rank + 1))
            running_min = min(running_min, adj)
            adj_rev[rank] = running_min
        for rank, (orig_idx, _) in enumerate(valid_sorted):
            out[orig_idx] = safe_float(adj_rev[rank])
    return out


def _invert_matrix(mat: list[list[float]]) -> list[list[float]] | None:
    n = len(mat)
    aug = [list(row) + [1.0 if i == j else 0.0 for j in range(n)] for i, row in enumerate(mat)]
    for col in range(n):
        pivot = max(range(col, n), key=lambda r: abs(aug[r][col]))
        if abs(aug[pivot][col]) < 1.0e-12:
            return None
        if pivot != col:
            aug[col], aug[pivot] = aug[pivot], aug[col]
        div = aug[col][col]
        aug[col] = [v / div for v in aug[col]]
        for r in range(n):
            if r == col:
                continue
            factor = aug[r][col]
            aug[r] = [aug[r][c] - factor * aug[col][c] for c in range(2 * n)]
    return [row[n:] for row in aug]


def ols_regression_r2_only(y: Sequence[float], x_cols: list[tuple[str, Sequence[float]]]) -> float | None:
    nv = len(y)
    p = len(x_cols)
    if p == 0 or nv <= p + 1:
        return None
    k = p + 1
    X = [[1.0] + [float(col[1][i]) for col in x_cols] for i in range(nv)]
    xtx = [[sum(X[i][a] * X[i][b] for i in range(nv)) for b in range(k)] for a in range(k)]
    xty = [sum(X[i][a] * y[i] for i in range(nv)) for a in range(k)]
    inv = _invert_matrix(xtx)
    if inv is None:
        return 1.0
    beta = [sum(inv[a][b] * xty[b] for b in range(k)) for a in range(k)]
    sse = sum((y[i] - sum(X[i][a] * beta[a] for a in range(k))) ** 2 for i in range(nv))
    ym = sum(y) / nv
    sst = sum((v - ym) ** 2 for v in y)
    if sst <= 0.0:
        return 0.0
    return max(0.0, min(1.0, 1.0 - sse / sst))


def breusch_pagan_test(resids: Sequence[float], x_cols: list[tuple[str, Sequence[float]]], alpha: float = 0.05) -> dict[str, Any]:
    """Breusch-Pagan 异方差检验：e^2 对 X 辅助回归，LM = n * R^2_aux ~ chi2(p)。"""
    n = len(resids)
    p = len(x_cols)
    if p == 0 or n <= p + 1:
        return {"method": "breusch_pagan", "lm_stat": None, "df": p, "p_value": None, "homoscedastic_plausible": None, "note": "insufficient_df"}
    e2 = [r * r for r in resids]
    r2_aux = ols_regression_r2_only(e2, x_cols)
    if r2_aux is None:
        return {"method": "breusch_pagan", "lm_stat": None, "df": p, "p_value": None, "homoscedastic_plausible": None, "note": "aux_ols_failed"}
    lm_stat = n * r2_aux
    p_val = chi2_upper_p(lm_stat, float(p))
    return {
        "method": "breusch_pagan",
        "lm_stat": safe_float(lm_stat),
        "df": p,
        "aux_r_squared": safe_float(r2_aux),
        "p_value": safe_float(p_val),
        "alpha": alpha,
        "homoscedastic_plausible": bool(p_val is not None and p_val >= alpha),
        "note": "ok",
    }


def ols_regression(
    y: Sequence[float],
    x_cols: list[tuple[str, Sequence[float]]],
    alpha: float = 0.05,
    return_residuals: bool = False,
    row_indices: Sequence[int] | None = None,
) -> dict[str, Any]:
    """多元/简单 OLS 回归 v3：含 95% CI、残差正态性（Shapiro / 大样本偏峰）、Breusch-Pagan 异方差检验与 VIF。"""
    n = len(y)
    p = len(x_cols)
    if p == 0 or n <= p + 1:
        return {"error": "insufficient_df_for_ols", "n": n, "predictors": p}
    valid_idx = [
        i for i in range(n)
        if is_finite_number(y[i]) and all(is_finite_number(col[1][i]) for col in x_cols)
    ]
    yv = [float(y[i]) for i in valid_idx]
    nv = len(yv)
    if nv <= p + 1:
        return {"error": "insufficient_complete_cases", "n": nv, "predictors": p}

    names = ["(intercept)"] + [name for name, _ in x_cols]
    X = [[1.0] + [float(col[1][i]) for col in x_cols] for i in valid_idx]
    k = p + 1
    xtx = [[sum(X[i][a] * X[i][b] for i in range(nv)) for b in range(k)] for a in range(k)]
    xty = [sum(X[i][a] * yv[i] for i in range(nv)) for a in range(k)]
    xtx_inv = _invert_matrix(xtx)
    if xtx_inv is None:
        return {"error": "singular_design_matrix_collinearity", "n": nv, "predictors": p}
    beta = [sum(xtx_inv[a][b] * xty[b] for b in range(k)) for a in range(k)]
    preds = [sum(X[i][a] * beta[a] for a in range(k)) for i in range(nv)]
    resids = [yv[i] - preds[i] for i in range(nv)]
    sse = sum(r * r for r in resids)
    y_mean = sum(yv) / nv
    sst = sum((v - y_mean) ** 2 for v in yv)
    df_resid = nv - k
    mse = sse / df_resid
    r2 = (1.0 - sse / sst) if sst > 0.0 else None
    adj_r2 = (1.0 - (1.0 - r2) * (nv - 1) / df_resid) if (r2 is not None and df_resid > 0) else None
    rmse = math.sqrt(sse / nv)
    mae = sum(abs(r) for r in resids) / nv
    tc = t_crit_two_sided(float(df_resid), 0.95)

    coef_rows: list[dict[str, Any]] = []
    for a, name in enumerate(names):
        se = math.sqrt(max(0.0, mse * xtx_inv[a][a]))
        if se > 0.0:
            t_val = beta[a] / se
            p_val = t_two_sided_p(t_val, float(df_resid))
            ci_lo = beta[a] - tc * se
            ci_hi = beta[a] + tc * se
        else:
            t_val, p_val, ci_lo, ci_hi = None, None, beta[a], beta[a]
        coef_rows.append({
            "term": name,
            "coef": safe_float(beta[a]),
            "se": safe_float(se),
            "ci95_low": safe_float(ci_lo),
            "ci95_high": safe_float(ci_hi),
            "t_stat": safe_float(t_val),
            "p_value": safe_float(p_val),
        })

    # VIF 共线性检查
    vifs: dict[str, float | None] = {}
    x_valid_cols = [(name, [float(vals[i]) for i in valid_idx]) for name, vals in x_cols]
    if p >= 2:
        for j in range(p):
            target = x_valid_cols[j][1]
            others = [x_valid_cols[m] for m in range(p) if m != j]
            sub = ols_regression_r2_only(target, others)
            vifs[x_valid_cols[j][0]] = safe_float(1.0 / (1.0 - sub)) if (sub is not None and sub < 1.0 - 1e-12) else None
    elif p == 1:
        vifs[x_valid_cols[0][0]] = 1.0

    # 残差诊断：正态性 + Breusch-Pagan 异方差
    resid_norm = normality_diagnostic(resids, alpha=alpha)
    bp_test = breusch_pagan_test(resids, x_valid_cols, alpha=alpha)

    warnings: list[str] = []
    if any(v is not None and v >= 10.0 for v in vifs.values()):
        warnings.append("high_multicollinearity_vif_ge_10")
    if resid_norm.get("normal_plausible") is False:
        warnings.append("residuals_non_normal")
    if bp_test.get("homoscedastic_plausible") is False:
        warnings.append("heteroscedasticity_detected_breusch_pagan")

    out: dict[str, Any] = {
        "n": nv,
        "predictors": p,
        "df_resid": df_resid,
        "r_squared": safe_float(r2),
        "adj_r_squared": safe_float(adj_r2),
        "rmse": safe_float(rmse),
        "mae": safe_float(mae),
        "coefficients": coef_rows,
        "vif": vifs,
        "residual_normality": resid_norm,
        "breusch_pagan": bp_test,
        "warnings": warnings,
    }
    if return_residuals:
        r_sd = math.sqrt(max(0.0, mse)) if mse > 0 else 0.0
        out["_residuals"] = [
            {
                "row_index_1based": (row_indices[valid_idx[i]] if row_indices else valid_idx[i] + 1),
                "observed": yv[i],
                "fitted": preds[i],
                "residual": resids[i],
                "std_residual": (resids[i] / r_sd) if r_sd > 0 else 0.0,
            }
            for i in range(nv)
        ]
    return out


def _log_comb(n: int, k: int) -> float:
    return math.lgamma(n + 1) - math.lgamma(k + 1) - math.lgamma(n - k + 1)


def fisher_exact_2x2(a: int, b: int, c: int, d: int) -> float | None:
    n = a + b + c + d
    if n <= 0:
        return None
    r1, r2, c1 = a + b, c + d, a + c
    lo, hi = max(0, c1 - r2), min(r1, c1)
    log_denom = _log_comb(n, c1)
    p_obs = math.exp(_log_comb(r1, a) + _log_comb(r2, c1 - a) - log_denom)
    p_total = 0.0
    for x in range(lo, hi + 1):
        px = math.exp(_log_comb(r1, x) + _log_comb(r2, c1 - x) - log_denom)
        if px <= p_obs * (1.0 + 1e-12):
            p_total += px
    return max(0.0, min(1.0, p_total))


def contingency_test(matrix: list[list[int]]) -> dict[str, Any]:
    nrows = len(matrix)
    ncols = len(matrix[0]) if nrows else 0
    if nrows < 2 or ncols < 2:
        return {"error": "contingency_table_too_small"}
    row_sums = [sum(r) for r in matrix]
    col_sums = [sum(matrix[i][j] for i in range(nrows)) for j in range(ncols)]
    total = sum(row_sums)
    if total == 0:
        return {"error": "empty_contingency_table"}
    chi2 = 0.0
    lt5 = 0
    for i in range(nrows):
        for j in range(ncols):
            exp = row_sums[i] * col_sums[j] / total
            if exp < 5.0:
                lt5 += 1
            if exp > 0.0:
                chi2 += ((matrix[i][j] - exp) ** 2) / exp
    df = (nrows - 1) * (ncols - 1)
    p_chi2 = chi2_upper_p(chi2, float(df))
    min_dim = min(nrows - 1, ncols - 1)
    cramers_v = math.sqrt(chi2 / (total * min_dim)) if (total * min_dim) > 0 else None
    low_expected_ratio = lt5 / (nrows * ncols)
    fisher_p = fisher_exact_2x2(matrix[0][0], matrix[0][1], matrix[1][0], matrix[1][1]) if (nrows == 2 and ncols == 2 and total <= 5000) else None
    return {
        "n": total, "shape": [nrows, ncols], "chi2": safe_float(chi2), "df": df,
        "p_value": safe_float(p_chi2), "cramers_v": safe_float(cramers_v),
        "expected_lt5_ratio": safe_float(low_expected_ratio), "fisher_exact_p": safe_float(fisher_p),
        "recommended_test": "fisher_exact" if (fisher_p is not None and low_expected_ratio > 0.2) else "chi2",
    }
