"""纯 Python 3 标准库统计与检验数学库（零第三方依赖）。

提供常用描述统计、特殊函数（不完全 Beta / 不完全 Gamma）、参数与非参数检验、
前提诊断（Jarque-Bera 正态性、Brown-Forsythe Levene 方差齐性）、
效应量、多重比较校正（BH-FDR、Holm）、简单/多元 OLS 回归（含 VIF 共线性诊断）
以及列联表独立性检验（Chi-square、Cramér's V、2x2 Fisher 精确检验）。
"""
from __future__ import annotations

import math
from typing import Any, Sequence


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
    """Lentz 连分式计算正则化不完全 Beta 函数。"""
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
    """正则化不完全 Beta 函数 I_x(a, b)。"""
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
    """上尾正则化不完全 Gamma 函数 Q(a, x)。"""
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


def norm_two_sided_p(z: float) -> float:
    return max(0.0, min(1.0, math.erfc(abs(z) / math.sqrt(2.0))))


def t_two_sided_p(t_stat: float, df: float) -> float | None:
    if not math.isfinite(t_stat) or not math.isfinite(df) or df <= 0.0:
        return None
    x = df / (df + t_stat * t_stat)
    return max(0.0, min(1.0, betainc(df / 2.0, 0.5, x)))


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
    """线性插值分位数（与 NumPy/pandas 默认 method='linear' 一致）。"""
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
    """计算平均秩（处理并列值）并返回各并列组频数。"""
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
    """计算单列数值的描述统计量与异常值边界（IQR/MAD）。"""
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
        m3 = sum(((x - mean) / sd) ** 3 for x in clean) / n
        skew = m3
        m4 = sum(((x - mean) / sd) ** 4 for x in clean) / n
        ex_kurt = m4 - 3.0

    cv = (sd / abs(mean)) if (sd is not None and mean != 0.0) else None
    iqr_lo = (q1 - 1.5 * iqr) if (q1 is not None and iqr is not None) else None
    iqr_hi = (q3 + 1.5 * iqr) if (q3 is not None and iqr is not None) else None
    iqr_out = sum(1 for x in clean if iqr_lo is not None and iqr_hi is not None and (x < iqr_lo or x > iqr_hi))
    mad_out = 0
    if mad is not None and mad > 0.0 and median is not None:
        mad_out = sum(1 for x in clean if abs(0.6745 * (x - median) / mad) > 3.5)

    return {
        "n": n,
        "mean": safe_float(mean),
        "sd": safe_float(sd),
        "se": safe_float(se),
        "median": safe_float(median),
        "q1": safe_float(q1),
        "q3": safe_float(q3),
        "iqr": safe_float(iqr),
        "min": safe_float(clean[0]),
        "max": safe_float(clean[-1]),
        "mad": safe_float(mad),
        "skewness": safe_float(skew),
        "excess_kurtosis": safe_float(ex_kurt),
        "cv": safe_float(cv),
        "iqr_lower": safe_float(iqr_lo),
        "iqr_upper": safe_float(iqr_hi),
        "iqr_outlier_count": iqr_out,
        "mad_outlier_count": mad_out,
        "warnings": warnings,
    }


def normality_diagnostic(values: Sequence[float], alpha: float = 0.05) -> dict[str, Any]:
    """Jarque-Bera 正态性诊断（搭配样本量与偏度/峰度门限提示）。"""
    clean = [float(v) for v in values if is_finite_number(v)]
    n = len(clean)
    if n < 8:
        return {
            "method": "jarque_bera", "n": n, "statistic": None, "p_value": None,
            "normal_plausible": None, "note": "sample_size_too_small_for_jb",
        }
    mean = sum(clean) / n
    m2 = sum((x - mean) ** 2 for x in clean) / n
    if m2 <= 0.0:
        return {
            "method": "jarque_bera", "n": n, "statistic": None, "p_value": None,
            "normal_plausible": False, "note": "zero_variance",
        }
    s = sum((x - mean) ** 3 for x in clean) / n / (m2 ** 1.5)
    k = sum((x - mean) ** 4 for x in clean) / n / (m2 ** 2) - 3.0
    jb = (n / 6.0) * (s * s + (k * k) / 4.0)
    p = chi2_upper_p(jb, 2.0)
    note = "ok"
    if n < 20:
        note = "low_power_small_n"
    return {
        "method": "jarque_bera",
        "n": n,
        "skewness": safe_float(s),
        "excess_kurtosis": safe_float(k),
        "statistic": safe_float(jb),
        "p_value": safe_float(p),
        "alpha": alpha,
        "normal_plausible": bool(p is not None and p >= alpha),
        "note": note,
    }


def levene_brown_forsythe(groups: Sequence[Sequence[float]], alpha: float = 0.05) -> dict[str, Any]:
    """Brown-Forsythe (中位数版 Levene) 方差齐性检验。"""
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
    z_means = [sum(g) / len(g) for g in z_groups]
    ss_between = sum(len(g) * (zm - grand_mean) ** 2 for g, zm in zip(z_groups, z_means))
    ss_within = sum(sum((v - zm) ** 2 for v in g) for g, zm in zip(z_groups, z_means))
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
        "method": "brown_forsythe_levene",
        "statistic": safe_float(f_stat),
        "df1": df1,
        "df2": df2,
        "p_value": safe_float(p),
        "alpha": alpha,
        "equal_variance_plausible": bool(p is not None and p >= alpha),
        "note": "ok",
    }


def two_sample_tests(g1: Sequence[float], g2: Sequence[float]) -> dict[str, Any]:
    """两组比较：同时计算 Welch t、Student t、Mann-Whitney U 与效应量。"""
    a = [float(v) for v in g1 if is_finite_number(v)]
    b = [float(v) for v in g2 if is_finite_number(v)]
    n1, n2 = len(a), len(b)
    if n1 < 2 or n2 < 2:
        return {"error": "insufficient_sample_size", "n1": n1, "n2": n2}
    m1, m2 = sum(a) / n1, sum(b) / n2
    v1 = sum((x - m1) ** 2 for x in a) / (n1 - 1)
    v2 = sum((x - m2) ** 2 for x in b) / (n2 - 1)
    diff = m1 - m2

    # Welch t-test
    se_w = math.sqrt(v1 / n1 + v2 / n2)
    if se_w > 0.0:
        t_w = diff / se_w
        denom = ((v1 / n1) ** 2) / (n1 - 1) + ((v2 / n2) ** 2) / (n2 - 1)
        df_w = ((v1 / n1 + v2 / n2) ** 2) / denom if denom > 0.0 else float(n1 + n2 - 2)
        p_w = t_two_sided_p(t_w, df_w)
    else:
        t_w, df_w, p_w = (0.0 if diff == 0.0 else math.copysign(math.inf, diff)), float(n1 + n2 - 2), (1.0 if diff == 0.0 else 0.0)

    # Student t-test (pooled)
    df_s = n1 + n2 - 2
    sp2 = ((n1 - 1) * v1 + (n2 - 1) * v2) / df_s
    se_s = math.sqrt(sp2 * (1.0 / n1 + 1.0 / n2))
    if se_s > 0.0:
        t_s = diff / se_s
        p_s = t_two_sided_p(t_s, float(df_s))
    else:
        t_s, p_s = (0.0 if diff == 0.0 else math.copysign(math.inf, diff)), (1.0 if diff == 0.0 else 0.0)

    # Cohen's d & Hedges' g
    sp = math.sqrt(max(0.0, sp2))
    cohens_d = (diff / sp) if sp > 0.0 else None
    j_corr = 1.0 - 3.0 / (4.0 * df_s - 1.0) if df_s > 1 else 1.0
    hedges_g = (cohens_d * j_corr) if cohens_d is not None else None

    # Mann-Whitney U (with tie correction and continuity correction)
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
        "welch_t": {"statistic": safe_float(t_w), "df": safe_float(df_w), "p_value": safe_float(p_w)},
        "student_t": {"statistic": safe_float(t_s), "df": float(df_s), "p_value": safe_float(p_s)},
        "mann_whitney_u": {
            "u1": safe_float(u1), "u_min": safe_float(u_min),
            "z": safe_float(z_u), "p_value": safe_float(p_u),
        },
        "effect_sizes": {
            "cohens_d": safe_float(cohens_d),
            "hedges_g": safe_float(hedges_g),
            "cliffs_delta": safe_float(cliffs_delta),
        },
    }


def multi_group_tests(groups: Sequence[Sequence[float]]) -> dict[str, Any]:
    """多组比较（>=2 组）：经典 ANOVA、Welch ANOVA、Kruskal-Wallis H 与效应量。"""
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
    omega2 = None
    if ss_total + ms_within > 0.0:
        omega2 = max(0.0, (ss_between - df1 * ms_within) / (ss_total + ms_within))

    # Welch's ANOVA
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
        welch_res = {
            "statistic": safe_float(f_w), "df1": df1, "df2": safe_float(df2_w),
            "p_value": safe_float(p_w), "note": "ok",
        }
    else:
        welch_res["note"] = "zero_variance_in_at_least_one_group"

    # Kruskal-Wallis H (tie corrected)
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
        "k": k,
        "total_n": n_tot,
        "anova": {"statistic": safe_float(f_anova), "df1": df1, "df2": df2, "p_value": safe_float(p_anova)},
        "welch_anova": welch_res,
        "kruskal_wallis": {"statistic": safe_float(h_corr), "df": df1, "p_value": safe_float(p_kw)},
        "effect_sizes": {
            "eta_squared": safe_float(eta2),
            "omega_squared": safe_float(omega2),
            "epsilon_squared_kw": safe_float(eps2_kw),
        },
    }


def correlation_pair(xs: Sequence[float], ys: Sequence[float]) -> dict[str, Any]:
    """成对计算 Pearson r 与 Spearman rho（含双侧 p 值）。"""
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
        "n": n,
        "pearson_r": safe_float(pr),
        "pearson_p": safe_float(pp),
        "spearman_rho": safe_float(sr),
        "spearman_p": safe_float(sp),
        "note": "zero_variance_pair" if (pr is None and sr is None) else "ok",
    }


def adjust_pvalues(p_values: Sequence[float | None], method: str = "bh") -> list[float | None]:
    """多重比较校正：支持 Benjamini-Hochberg ('bh') 与 Holm-Bonferroni ('holm')。"""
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
    """带主元选取的 Gauss-Jordan 矩阵求逆，用于小型正规方程求解。"""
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


def ols_regression(y: Sequence[float], x_cols: list[tuple[str, Sequence[float]]]) -> dict[str, Any]:
    """多元/简单 OLS 回归（含截距、标准误、t/p、R^2、调整 R^2、RMSE、MAE 与 VIF）。"""
    n = len(y)
    p = len(x_cols)
    if p == 0 or n <= p + 1:
        return {"error": "insufficient_df_for_ols", "n": n, "predictors": p}
    # 过滤任何含 NaN/非有限值的行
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
    # 正规方程 X^T X beta = X^T y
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

    coef_rows: list[dict[str, Any]] = []
    for a, name in enumerate(names):
        se = math.sqrt(max(0.0, mse * xtx_inv[a][a]))
        if se > 0.0:
            t_val = beta[a] / se
            p_val = t_two_sided_p(t_val, float(df_resid))
        else:
            t_val, p_val = None, None
        coef_rows.append({
            "term": name,
            "coef": safe_float(beta[a]),
            "se": safe_float(se),
            "t_stat": safe_float(t_val),
            "p_value": safe_float(p_val),
        })

    # 计算 VIF（若 p >= 2）
    vifs: dict[str, float | None] = {}
    if p >= 2:
        for j in range(p):
            target = [X[i][j + 1] for i in range(nv)]
            others = [(x_cols[m][0], [X[i][m + 1] for i in range(nv)]) for m in range(p) if m != j]
            sub = ols_regression_r2_only(target, others)
            if sub is not None and sub < 1.0 - 1e-12:
                vifs[x_cols[j][0]] = safe_float(1.0 / (1.0 - sub))
            else:
                vifs[x_cols[j][0]] = None
    elif p == 1:
        vifs[x_cols[0][0]] = 1.0

    warnings: list[str] = []
    if any(v is not None and v >= 10.0 for v in vifs.values()):
        warnings.append("high_multicollinearity_vif_ge_10")

    return {
        "n": nv,
        "predictors": p,
        "df_resid": df_resid,
        "r_squared": safe_float(r2),
        "adj_r_squared": safe_float(adj_r2),
        "rmse": safe_float(rmse),
        "mae": safe_float(mae),
        "coefficients": coef_rows,
        "vif": vifs,
        "warnings": warnings,
    }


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


def _log_comb(n: int, k: int) -> float:
    return math.lgamma(n + 1) - math.lgamma(k + 1) - math.lgamma(n - k + 1)


def fisher_exact_2x2(a: int, b: int, c: int, d: int) -> float | None:
    """2x2 列联表双侧 Fisher 精确检验 p 值。"""
    n = a + b + c + d
    if n <= 0:
        return None
    r1 = a + b
    r2 = c + d
    c1 = a + c
    lo = max(0, c1 - r2)
    hi = min(r1, c1)
    log_denom = _log_comb(n, c1)
    p_obs = math.exp(_log_comb(r1, a) + _log_comb(r2, c1 - a) - log_denom)
    p_total = 0.0
    for x in range(lo, hi + 1):
        px = math.exp(_log_comb(r1, x) + _log_comb(r2, c1 - x) - log_denom)
        if px <= p_obs * (1.0 + 1e-12):
            p_total += px
    return max(0.0, min(1.0, p_total))


def contingency_test(matrix: list[list[int]]) -> dict[str, Any]:
    """列联表卡方独立性检验、Cramér's V 与 2x2 Fisher 精确检验。"""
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
    fisher_p = None
    if nrows == 2 and ncols == 2 and total <= 5000:
        fisher_p = fisher_exact_2x2(matrix[0][0], matrix[0][1], matrix[1][0], matrix[1][1])
    return {
        "n": total,
        "shape": [nrows, ncols],
        "chi2": safe_float(chi2),
        "df": df,
        "p_value": safe_float(p_chi2),
        "cramers_v": safe_float(cramers_v),
        "expected_lt5_ratio": safe_float(low_expected_ratio),
        "fisher_exact_p": safe_float(fisher_p),
        "recommended_test": "fisher_exact" if (fisher_p is not None and low_expected_ratio > 0.2) else "chi2",
    }
