"""纯标准库几何布局与配色优化求解器：MaxRects-BSSF、多图最优网格、WCAG 二分亮度、全局字号阶梯、匈牙利版式匹配。"""
from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Sequence, Tuple

from template_common import EMU_PER_INCH, _hex_to_rgb, _hsl_to_rgb, _rgb_to_hex, _rgb_to_hsl, compute_contain_fit, wcag_contrast

Rect = Dict[str, int]


def rects_overlap(a: Rect, b: Rect) -> bool:
    """判断两矩形是否存在正面积重叠。"""
    return a["x"] < b["x"] + b["cx"] and a["x"] + a["cx"] > b["x"] and a["y"] < b["y"] + b["cy"] and a["y"] + a["cy"] > b["y"]


def _contains(outer: Rect, inner: Rect) -> bool:
    return (inner["x"] >= outer["x"] and inner["y"] >= outer["y"]
            and inner["x"] + inner["cx"] <= outer["x"] + outer["cx"]
            and inner["y"] + inner["cy"] <= outer["y"] + outer["cy"])


def _clip(r: Rect, b: Rect) -> Optional[Rect]:
    x0, y0 = max(r["x"], b["x"]), max(r["y"], b["y"])
    x1, y1 = min(r["x"] + r["cx"], b["x"] + b["cx"]), min(r["y"] + r["cy"], b["y"] + b["cy"])
    return {"x": x0, "y": y0, "cx": x1 - x0, "cy": y1 - y0} if x1 > x0 and y1 > y0 else None


def _area(r: Rect) -> int:
    return max(0, r["cx"]) * max(0, r["cy"])


# ---- 1. MaxRects-BSSF ----
class MaxRectsSolver:
    """MaxRects 自由矩形切分器，支持 BSSF 放置与最大无障碍矩形查询。"""

    def __init__(self, bounds: Rect) -> None:
        self.bounds = dict(bounds)
        self.free_rects: List[Rect] = [dict(bounds)] if _area(bounds) > 0 else []
        self.obstacles: List[Rect] = []

    def add_obstacle(self, obs: Rect, pad: int = 0) -> None:
        r = {"x": obs["x"] - pad, "y": obs["y"] - pad, "cx": obs["cx"] + 2 * pad, "cy": obs["cy"] + 2 * pad} if pad > 0 else dict(obs)
        c = _clip(r, self.bounds)
        if not c:
            return
        self.obstacles.append(c)
        nxt: List[Rect] = []
        for fr in self.free_rects:
            if not rects_overlap(fr, c):
                nxt.append(fr)
                continue
            if c["x"] > fr["x"]:
                nxt.append({"x": fr["x"], "y": fr["y"], "cx": c["x"] - fr["x"], "cy": fr["cy"]})
            if c["x"] + c["cx"] < fr["x"] + fr["cx"]:
                rx = c["x"] + c["cx"]
                nxt.append({"x": rx, "y": fr["y"], "cx": fr["x"] + fr["cx"] - rx, "cy": fr["cy"]})
            if c["y"] > fr["y"]:
                nxt.append({"x": fr["x"], "y": fr["y"], "cx": fr["cx"], "cy": c["y"] - fr["y"]})
            if c["y"] + c["cy"] < fr["y"] + fr["cy"]:
                by = c["y"] + c["cy"]
                nxt.append({"x": fr["x"], "y": by, "cx": fr["cx"], "cy": fr["y"] + fr["cy"] - by})
        valid = [q for q in nxt if q["cx"] > 0 and q["cy"] > 0]
        self.free_rects = [
            ri for i, ri in enumerate(valid)
            if not any(i != j and _contains(rj, ri) and (rj != ri or j < i) for j, rj in enumerate(valid))
        ]

    def find_best_rect_bssf(self, req_w: int, req_h: int, band: Optional[Rect] = None) -> Optional[Rect]:
        best, bkey = None, None
        for fr in self.free_rects:
            c = _clip(fr, band) if band else fr
            if not c or c["cx"] < req_w or c["cy"] < req_h:
                continue
            dw, dh = c["cx"] - req_w, c["cy"] - req_h
            key = (min(dw, dh), max(dw, dh), c["y"], c["x"])
            if bkey is None or key < bkey:
                bkey, best = key, {"x": c["x"], "y": c["y"], "cx": req_w, "cy": req_h}
        return best

    def place_bssf(self, req_w: int, req_h: int, pad: int = 0) -> Optional[Rect]:
        pos = self.find_best_rect_bssf(req_w, req_h)
        if pos:
            self.add_obstacle(pos, pad=pad)
        return pos

    def largest_free_rect(self, band: Optional[Rect] = None, min_w: int = 1, min_h: int = 1) -> Optional[Rect]:
        cands = [c for fr in self.free_rects if (c := (_clip(fr, band) if band else fr)) and c["cx"] >= min_w and c["cy"] >= min_h]
        return max(cands, key=lambda r: (_area(r), r["cx"], -r["y"])) if cands else None


def solve_safe_canvas(
    cx: int, cy: int, reserved_regions: Optional[Sequence[Dict[str, Any]]] = None,
    is_cover: bool = False, pad_emu: Optional[int] = None,
) -> Dict[str, Any]:
    """用 MaxRects-BSSF 在母版/版式固定障碍之外精确求解标题、正文与页脚安全版心。"""
    u = EMU_PER_INCH
    mx, mt, mb, fh = int(0.55 * u), int(0.38 * u), int(0.20 * u), int(0.35 * u)
    pad, gap = (int(0.10 * u) if pad_emu is None else pad_emu), int(0.18 * u)
    box: Rect = {"x": mx, "y": mt, "cx": max(1, cx - 2 * mx), "cy": max(1, cy - mt - mb)}
    obs = [{"x": int(b["x"]), "y": int(b["y"]), "cx": int(b["cx"]), "cy": int(b["cy"])}
           for reg in (reserved_regions or []) if (b := reg.get("bbox")) and int(b.get("cx", 0)) > 0 and int(b.get("cy", 0)) > 0]

    s = MaxRectsSolver(box)
    for o in obs:
        s.add_obstacle(o, pad=pad)
    fy_top = max(mt, cy - mb - fh - int(0.65 * u))
    f_strip = s.largest_free_rect({"x": box["x"], "y": fy_top, "cx": box["cx"], "cy": min(box["cy"], cy - mb - fy_top)}, int(3.0 * u), fh)
    fy, fx, fw = (f_strip["y"] + f_strip["cy"] - fh, f_strip["x"], f_strip["cx"]) if f_strip else (max(mt + int(2.5 * u), cy - mb - fh), box["x"], box["cx"])
    nw = min(int(1.2 * u), max(int(0.8 * u), fw // 5))
    ftr_box: Rect = {"x": fx, "y": fy, "cx": max(int(1.5 * u), fw - nw - gap), "cy": fh}
    num_box: Rect = {"x": fx + fw - nw, "y": fy, "cx": nw, "cy": fh}

    ws = MaxRectsSolver({"x": box["x"], "y": box["y"], "cx": box["cx"], "cy": max(1, fy - gap - box["y"])})
    for o in obs:
        ws.add_obstacle(o, pad=pad)
    wa = max(1, _area(ws.bounds))
    if is_cover:
        cr = ws.largest_free_rect(min_w=int(3.0 * u), min_h=int(2.0 * u)) or dict(ws.bounds)
        t_box = {"x": cr["x"], "y": cr["y"] + int(cr["cy"] * 0.24), "cx": cr["cx"], "cy": max(int(1.2 * u), int(cr["cy"] * 0.34))}
        by = t_box["y"] + t_box["cy"] + gap
        b_box = {"x": cr["x"], "y": by, "cx": cr["cx"], "cy": max(int(0.8 * u), cr["y"] + cr["cy"] - by)}
        util = _area(cr) / wa
    else:
        th, top_lim = int(0.82 * u), ws.bounds["y"] + int(ws.bounds["cy"] * 0.42)
        tc = [{"x": fr["x"], "y": fr["y"], "cx": fr["cx"], "cy": th} for fr in ws.free_rects if fr["cx"] >= int(3.0 * u) and fr["cy"] >= th and fr["y"] < top_lim]
        if tc:
            t_box = min(tc, key=lambda r: (r["y"], -r["cx"], r["x"]))
        else:
            fb = ws.largest_free_rect() or dict(ws.bounds)
            t_box = {"x": fb["x"], "y": fb["y"], "cx": fb["cx"], "cy": min(th, fb["cy"])}
        bt = t_box["y"] + t_box["cy"] + gap
        bb: Rect = {"x": ws.bounds["x"], "y": bt, "cx": ws.bounds["cx"], "cy": max(1, ws.bounds["y"] + ws.bounds["cy"] - bt)}
        b_box = ws.largest_free_rect(bb, int(2.5 * u), int(1.6 * u)) or bb
        util = (_area(t_box) + _area(b_box)) / wa

    return {"left": b_box["x"], "right": cx - (b_box["x"] + b_box["cx"]), "top": t_box["y"], "bottom": mb,
            "content_w": b_box["cx"], "footer_y": fy, "footer_h": fh, "title_box": t_box, "body_box": b_box,
            "footer_box": ftr_box, "num_box": num_box, "obstacles_count": len(obs), "free_area_ratio": round(min(1.0, util), 4)}


# ---- 2. 多图最优网格枚举（零畸变 contain 面积最大化）----
def _compositions(n: int) -> List[List[int]]:
    out: List[List[int]] = []
    def _dfs(rem: int, acc: List[int]) -> None:
        if rem == 0:
            out.append(list(acc))
            return
        for k in range(1, rem + 1):
            _dfs(rem - k, acc + [k])
    _dfs(n, [])
    return out


def _eval_grid(figs: Sequence[Dict[str, Any]], ratios: Sequence[float], part: List[int], area: Rect,
               gap: int, cap_h: int, min_edge: int, prop: bool, trans: bool, label: str) -> Optional[Dict[str, Any]]:
    groups, pos = [], 0
    for sz in part:
        groups.append(list(range(pos, pos + sz)))
        pos += sz
    m, cells = len(groups), []
    if not trans:
        rcaps = [cap_h if any(figs[i].get("caption") for i in g) else 0 for g in groups]
        ah = area["cy"] - gap * (m - 1) - sum(rcaps)
        if ah <= m * 10:
            return None
        ws = [1.0 / max(1e-6, sum(ratios[i] for i in g)) for g in groups] if prop else [1.0] * m
        y = area["y"]
        for g, wt, cr in zip(groups, ws, rcaps):
            aw, rh = area["cx"] - gap * (len(g) - 1), int(ah * wt / sum(ws))
            if aw <= len(g) * 10 or rh <= 10:
                return None
            cws = [ratios[i] for i in g] if prop else [1.0] * len(g)
            x = area["x"]
            for i, cw_wt in zip(g, cws):
                cw = int(aw * cw_wt / sum(cws))
                if cw <= 10:
                    return None
                cells.append((i, {"x": x, "y": y, "cx": cw, "cy": rh}, cr))
                x += cw + gap
            y += rh + cr + gap
    else:
        aw = area["cx"] - gap * (m - 1)
        if aw <= m * 10:
            return None
        ws = [1.0 / max(1e-6, sum(1.0 / max(1e-6, ratios[i]) for i in g)) for g in groups] if prop else [1.0] * m
        x = area["x"]
        for g, wt in zip(groups, ws):
            cw = int(aw * wt / sum(ws))
            ccaps = [cap_h if figs[i].get("caption") else 0 for i in g]
            ah = area["cy"] - gap * (len(g) - 1) - sum(ccaps)
            if cw <= 10 or ah <= len(g) * 10:
                return None
            rhs = [1.0 / max(1e-6, ratios[i]) for i in g] if prop else [1.0] * len(g)
            y = area["y"]
            for i, rh_wt, cr in zip(g, rhs, ccaps):
                rh = int(ah * rh_wt / sum(rhs))
                if rh <= 10:
                    return None
                cells.append((i, {"x": x, "y": y, "cx": cw, "cy": rh}, cr))
                y += rh + cr + gap
            x += cw + gap

    placed: List[Optional[Dict[str, Any]]] = [None] * len(figs)
    tot_a, max_d, min_d = 0, 0.0, 10**18
    for i, cell, cr in cells:
        fg = figs[i]
        fit = compute_contain_fit(fg["src_w"], fg["src_h"], cell["x"], cell["y"], cell["cx"], cell["cy"])
        tot_a += fit["cx"] * fit["cy"]
        max_d, min_d = max(max_d, fit["distortion_pct"]), min(min_d, fit["cx"], fit["cy"])
        cb = {"x": cell["x"], "y": fit["y"] + fit["cy"] + int(0.05 * EMU_PER_INCH), "cx": cell["cx"], "cy": cr} if fg.get("caption") and cr > 0 else None
        placed[i] = {"fit": fit, "caption_box": cb, "cell": cell}
    return {"placements": placed, "total_area_emu": tot_a, "fill_ratio": round(tot_a / max(1, _area(area)), 4),
            "max_distortion_pct": round(max_d, 4), "min_edge_emu": min_d, "feasible": min_d >= min_edge, "strategy": label}


def solve_optimal_image_grid(
    figures: Sequence[Dict[str, Any]], area: Rect,
    gap_emu: Optional[int] = None, caption_h_emu: Optional[int] = None, min_edge_emu: Optional[int] = None,
) -> Dict[str, Any]:
    """对 1..6 张混比图穷举行列划分（等分/比例/转置），在零畸变 contain 下最大化渲染面积。"""
    n = len(figures)
    empty = {"placements": [], "total_area_emu": 0, "fill_ratio": 0.0, "max_distortion_pct": 0.0, "strategy": "empty"}
    if n == 0:
        return empty
    gap = int(0.16 * EMU_PER_INCH) if gap_emu is None else gap_emu
    cap_h = int(0.42 * EMU_PER_INCH) if caption_h_emu is None else caption_h_emu
    min_e = int(0.85 * EMU_PER_INCH) if min_edge_emu is None else min_edge_emu
    ratios = [max(0.05, float(fg["src_w"]) / max(1e-6, float(fg["src_h"]))) for fg in figures]
    if n == 1:
        return _eval_grid(figures, ratios, [1], area, gap, cap_h, 1, False, False, "single_contain") or empty
    parts = _compositions(n) if n <= 6 else [[(n + 1) // 2, n - (n + 1) // 2]]
    best_ok = best_any = None
    for part in parts:
        for tr in (False, True):
            for pr in (False, True):
                tag = f"{'col' if tr else 'row'}_{'prop' if pr else 'eq'}_{'x'.join(map(str, part))}"
                c = _eval_grid(figures, ratios, part, area, gap, cap_h, min_e, pr, tr, tag)
                if not c:
                    continue
                if best_any is None or c["total_area_emu"] > best_any["total_area_emu"]:
                    best_any = c
                if c["feasible"] and (best_ok is None or c["total_area_emu"] > best_ok["total_area_emu"]):
                    best_ok = c
    return best_ok or best_any or empty


# ---- 3. CIELAB / HSL 感知对比度二分亮度优化 ----
def rgb_to_lab(r: int, g: int, b: int) -> Tuple[float, float, float]:
    """sRGB -> CIELAB (D65)。"""
    lin = lambda c: (c / 255.0) / 12.92 if c / 255.0 <= 0.04045 else ((c / 255.0 + 0.055) / 1.055) ** 2.4
    rl, gl, bl = lin(r), lin(g), lin(b)
    f = lambda t: t ** (1 / 3) if t > 0.008856 else 7.787 * t + 16 / 116
    fx = f((0.4124564 * rl + 0.3575761 * gl + 0.1804375 * bl) / 0.95047)
    fy = f(0.2126729 * rl + 0.7151522 * gl + 0.0721750 * bl)
    fz = f((0.0193339 * rl + 0.1191920 * gl + 0.9503041 * bl) / 1.08883)
    return 116.0 * fy - 16.0, 500.0 * (fx - fy), 200.0 * (fy - fz)


def delta_e_lab(hex1: str, hex2: str) -> float:
    """计算 CIELAB ΔE76 感知色差。"""
    a, b = rgb_to_lab(*_hex_to_rgb(hex1)), rgb_to_lab(*_hex_to_rgb(hex2))
    return math.sqrt(sum((x - y) ** 2 for x, y in zip(a, b)))


def optimize_contrast_color(fg_hex: str, bg_hex: str, target_ratio: float = 4.5) -> Dict[str, Any]:
    """保持原色相，在 HSL 亮度轴上二分搜索最小 ΔE76 且满足 WCAG 的合规色。"""
    orig_r = wcag_contrast(fg_hex, bg_hex)
    if orig_r >= target_ratio:
        return {"hex": fg_hex.upper(), "original_hex": fg_hex.upper(), "contrast": round(orig_r, 3),
                "original_contrast": round(orig_r, 3), "delta_e": 0.0, "adjusted": False, "branch": "none"}
    h, s, l0 = _rgb_to_hsl(*_hex_to_rgb(fg_hex))
    at = lambda lv: _rgb_to_hex(*_hsl_to_rgb(h, s, max(0.0, min(1.0, lv))))
    cands = []
    for branch, end_l, step_dir in (("darker", 0.0, -1), ("lighter", 1.0, 1)):
        if wcag_contrast(at(end_l), bg_hex) < target_ratio:
            continue
        lo, hi = (0.0, l0) if step_dir < 0 else (l0, 1.0)
        for _ in range(40):
            mid = 0.5 * (lo + hi)
            if wcag_contrast(at(mid), bg_hex) >= target_ratio:
                lo, hi = (mid, hi) if step_dir < 0 else (lo, mid)
            else:
                lo, hi = (lo, mid) if step_dir < 0 else (mid, hi)
        cur_l = lo if step_dir < 0 else hi
        hx = at(cur_l)
        for _ in range(256):
            if wcag_contrast(hx, bg_hex) >= target_ratio or not (0.0 < cur_l < 1.0):
                break
            cur_l = max(0.0, min(1.0, cur_l + step_dir * 0.004))
            hx = at(cur_l)
        cands.append((branch, hx, wcag_contrast(hx, bg_hex), delta_e_lab(fg_hex, hx)))
    if not cands:
        fb = "#FFFFFF" if wcag_contrast("#FFFFFF", bg_hex) >= wcag_contrast("#000000", bg_hex) else "#000000"
        cands.append(("fallback", fb, wcag_contrast(fb, bg_hex), delta_e_lab(fg_hex, fb)))
    br, bh, br_r, de = min(cands, key=lambda x: x[3])
    return {"hex": bh.upper(), "original_hex": fg_hex.upper(), "contrast": round(br_r, 3),
            "original_contrast": round(orig_r, 3), "delta_e": round(de, 2), "adjusted": True, "branch": br}


# ---- 4. 全局字号阶梯统一 + 匈牙利版式匹配 ----
def _std(vs: Sequence[float]) -> float:
    if len(vs) < 2:
        return 0.0
    mu = sum(vs) / len(vs)
    return math.sqrt(sum((v - mu) ** 2 for v in vs) / len(vs))


def _pctl(vs: Sequence[float], p: float) -> float:
    sv = sorted(vs)
    return sv[max(0, min(len(sv) - 1, int(math.floor(p * (len(sv) - 1)))))] if sv else 0.0


def solve_global_font_ladder(plans: List[Dict[str, Any]], min_body_pt: float = 11.0, max_body_pt: float = 15.0) -> Dict[str, Any]:
    """统一全册非封面页正文/标题字号（P25 与下界锁定 >=11pt，消除跨页跳变）。"""
    b_plans = [p for p in plans if p.get("role") != "cover" and p.get("body") and p["body"].get("bullets")]
    t_plans = [p for p in plans if p.get("role") != "cover" and p.get("title")]
    bb, bt = [float(p["body"]["font_pt"]) for p in b_plans], [float(p["title"]["font_pt"]) for p in t_plans]
    ub = ut = None
    if bb:
        ub = round(max(min_body_pt, min(max_body_pt, _pctl(bb, 0.25), min(bb))), 1)
        for p in b_plans:
            p["body"]["font_pt"] = ub
            p["caption_pt"] = max(9.5, min(10.5, round(ub - 1.5, 1)))
            p["footer"]["font_pt"] = p["slide_num_box"]["font_pt"] = min(9.5, p["caption_pt"])
    if bt:
        ut = round(max(18.0, min(_pctl(bt, 0.25), min(bt))), 1)
        floor_t = (ub + 4.0) if ub is not None else 18.0
        if ut < floor_t and min(bt) >= floor_t:
            ut = round(floor_t, 1)
        for p in t_plans:
            p["title"]["font_pt"] = ut
    return {
        "unified_body_pt": ub, "unified_title_pt": ut,
        "body_std_before": round(_std(bb), 3), "body_std_after": round(_std([float(p["body"]["font_pt"]) for p in b_plans]), 3),
        "title_std_before": round(_std(bt), 3), "title_std_after": round(_std([float(p["title"]["font_pt"]) for p in t_plans]), 3),
        "body_slide_count": len(b_plans),
    }


def hungarian_max_weight(weights: List[List[float]]) -> List[int]:
    """Kuhn-Munkres 最大权二分匹配（n_rows <= n_cols）。"""
    nr = len(weights)
    if nr == 0:
        return []
    nc, mx = len(weights[0]), max(max(r) for r in weights)
    if nr > nc:
        raise ValueError("hungarian_max_weight 要求 n_rows <= n_cols")
    u, v, p, way = [0.0] * (nr + 1), [0.0] * (nc + 1), [0] * (nc + 1), [0] * (nc + 1)
    for i in range(1, nr + 1):
        p[0], j0 = i, 0
        minv, used = [float("inf")] * (nc + 1), [False] * (nc + 1)
        while True:
            used[j0], i0, delta, j1 = True, p[j0], float("inf"), 0
            for j in range(1, nc + 1):
                if not used[j]:
                    cur = (mx - weights[i0 - 1][j - 1]) - u[i0] - v[j]
                    if cur < minv[j]:
                        minv[j], way[j] = cur, j0
                    if minv[j] < delta:
                        delta, j1 = minv[j], j
            for j in range(nc + 1):
                if used[j]:
                    u[p[j]] += delta
                    v[j] -= delta
                else:
                    minv[j] -= delta
            j0 = j1
            if p[j0] == 0:
                break
        while True:
            j1 = way[j0]
            p[j0], j0 = p[j1], j1
            if j0 == 0:
                break
    ans = [-1] * nr
    for j in range(1, nc + 1):
        if p[j] > 0:
            ans[p[j] - 1] = j - 1
    return ans


def infer_slide_archetype(slide_data: Dict[str, Any]) -> str:
    """归纳单页为 8 类标准学术版式角色之一。"""
    role = str(slide_data.get("role") or "content").lower()
    bullets, figs, tables = slide_data.get("bullets") or [], slide_data.get("figures") or [], slide_data.get("tables") or []
    if role in ("cover", "section", "conclusion"):
        return role
    if len(figs) >= 2 or role == "blank":
        return "multi_fig"
    if tables:
        return "table"
    if len(figs) == 1:
        return "two_col" if bullets else "single_fig"
    return "two_col" if role == "two_content" else "text"


def _score_role_layout(arch: str, lo: Dict[str, Any]) -> float:
    nm, lt, lr = (lo.get("name") or "").lower(), (lo.get("type") or "").lower(), (lo.get("role") or "").lower()
    tps = [p.get("ph_type", "") for p in lo.get("placeholders") or []]
    nb = sum(1 for t in tps if t in ("body", "obj", "pic", "chart", "tbl"))
    ht, hs, hp = ("title" in tps or "ctrTitle" in tps), ("subTitle" in tps), ("pic" in tps)
    is_vert = "vert" in lt or "vertical" in nm or "竖排" in nm
    is_cmp = "comparison" in nm or lt == "twotxtwocontent" or "对比" in nm
    is_cp = ("picture" in nm and "caption" in nm) or "pic" in lt
    is_cc = "content" in nm and "caption" in nm
    is_to = "title only" in nm or lt == "titleonly" or (ht and nb == 0 and not hs and lr not in ("cover", "section"))
    is_bl = lr == "blank" or lt == "blank" or "blank" in nm or "空白" in nm
    s = -15.0 if is_vert else 0.0
    if arch == "cover":
        s += (12 if lr == "cover" or "ctrTitle" in tps else 0) + (4 if hs else 0) + (4 if "title slide" in nm or "封面" in nm else 0) - (4 if nb >= 2 else 0)
    elif arch == "section":
        s += (12 if lr == "section" or "section" in nm or "章节" in nm else 0) + (3 if ht and hs and "ctrTitle" not in tps else 0) - (3 if nb >= 2 else 0)
    elif arch in ("text", "conclusion"):
        base = 11.0 if arch == "text" else 10.5
        s += (base if lr == "content" and nb == 1 and not is_cp and not is_cc else 0) + (3 if ht and ("body" in tps or "obj" in tps) else 0) + (1 if arch == "conclusion" and is_cc else 0) - (1.5 if arch == "text" and (is_cmp or nb >= 2) else 0)
    elif arch == "two_col":
        s += (12 if lr == "two_content" and not is_cmp else (9 if is_cmp else 0)) + (3 if nb >= 2 else 0) + (2 if hp else 0)
    elif arch == "single_fig":
        s += 13 if is_cp else (10 if hp else (9.5 if is_cc else (8 if is_to else (7 if lr == "content" and nb == 1 else (4 if is_bl else 0)))))
    elif arch == "table":
        s += 12 if is_to else (10 if lr == "content" and nb == 1 and not is_cp and not is_cc else (5 if is_bl else 0))
    elif arch == "multi_fig":
        s += 12 if is_to else (9 if is_bl else (8 if is_cmp else (7 if lr == "two_content" else (5 if lr == "content" else 0))))
    if arch != "cover" and ("ctrTitle" in tps or "title slide" in nm):
        s -= 6.0
    return s + (1.0 if ht else 0.0) - (3.0 if is_bl and arch not in ("multi_fig", "table", "single_fig") else 0.0)


def match_roles_to_layouts(archetypes: Sequence[str], layouts: Sequence[Dict[str, Any]]) -> Dict[str, Tuple[Dict[str, Any], bool, str]]:
    """对全册角色执行加权匈牙利最优匹配，若强行 1-to-1 导致大幅降分则安全复用最优版式。"""
    if not layouts:
        raise ValueError("目标模板不包含任何可用 slideLayout")
    roles = list(dict.fromkeys(archetypes))
    mat = [[_score_role_layout(r, lo) for lo in layouts] for r in roles]
    best = [max(range(len(layouts)), key=lambda j: mat[i][j]) for i in range(len(roles))]
    chosen = list(best)
    if 1 < len(roles) <= len(layouts):
        for i, j in enumerate(hungarian_max_weight(mat)):
            if mat[i][j] >= mat[i][best[i]] - 2.5:
                chosen[i] = j
    return {
        r: (layouts[chosen[i]], mat[i][chosen[i]] < 7.0,
            f"缺少理想 {r} 版式，匹配 {layouts[chosen[i]]['name']} (score={mat[i][chosen[i]]:.1f})" if mat[i][chosen[i]] < 7.0 else "")
        for i, r in enumerate(roles)
    }
