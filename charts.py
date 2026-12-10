from markupsafe import Markup, escape

COLORS = ["#ffb020", "#7c8cff", "#ff6b9a", "#3fd0a0", "#c084fc"]
W, H = 640, 280
L, R, T, B = 46, 16, 16, 34


def _frame(xmax, ymax=100, xlabel="segundos"):
    p = []
    for g in (0, 25, 50, 75, 100):
        y = T + (H - T - B) * (1 - g / ymax)
        p.append(f'<line x1="{L}" x2="{W - R}" y1="{y:.1f}" y2="{y:.1f}" class="grid"/>'
                 f'<text x="{L - 8}" y="{y + 4:.1f}" class="ax" text-anchor="end">{g}%</text>')
    step = max(5, int(xmax / 6 // 5 * 5) or 5)
    for x in range(0, int(xmax) + 1, step):
        px = L + (W - L - R) * x / xmax
        p.append(f'<text x="{px:.1f}" y="{H - 10}" class="ax" text-anchor="middle">{x}</text>')
    p.append(f'<text x="{W - R}" y="{H - 10}" class="ax" text-anchor="end">{xlabel}</text>')
    return p


def retention_chart(lines, xmax, markers=(), bands=()):
    """lines: [{label, points:[{t,pct}], dashed}]. Todo sale de datos reales."""
    pts_max = max([p["t"] for ln in lines for p in ln["points"]] or [0])
    xmax = max(xmax or 0, pts_max, 10)
    px = lambda t: L + (W - L - R) * t / xmax
    py = lambda v: T + (H - T - B) * (1 - v / 100)
    p = _frame(xmax)
    for b in bands:
        p.append(f'<rect x="{px(b["a"]):.1f}" y="{T}" width="{max(px(b["b"]) - px(b["a"]), 2):.1f}" height="{H - T - B}" class="band"/>'
                 f'<text x="{px(b["a"]) + 4:.1f}" y="{T + 12}" class="mk">{escape(b["label"])}</text>')
    for m in markers:
        p.append(f'<line x1="{px(m["t"]):.1f}" x2="{px(m["t"]):.1f}" y1="{T}" y2="{H - B}" class="marker"/>'
                 f'<text x="{px(m["t"]) - 4:.1f}" y="{T + 26}" class="mk" text-anchor="end">{escape(m["label"])}</text>')
    for i, ln in enumerate(lines):
        pts = sorted(ln["points"], key=lambda q: q["t"])
        if not pts:
            continue
        col = ln.get("color") or COLORS[i % len(COLORS)]
        d = " ".join(f'{px(q["t"]):.1f},{py(q["pct"]):.1f}' for q in pts)
        dash = ' stroke-dasharray="6 5"' if ln.get("dashed") else ""
        p.append(f'<polyline points="{d}" fill="none" stroke="{col}" stroke-width="3" stroke-linejoin="round" stroke-linecap="round"{dash}/>')
        if not ln.get("dashed"):
            for q in pts:
                p.append(f'<circle cx="{px(q["t"]):.1f}" cy="{py(q["pct"]):.1f}" r="4.5" fill="{col}"><title>{escape(ln["label"])}: {q["t"]} s · {q["pct"]:.0f}%</title></circle>')
    return Markup(f'<svg viewBox="0 0 {W} {H}" class="chart" role="img">{"".join(p)}</svg>')


def legend(lines):
    items = "".join(f'<span class="lg"><i style="background:{ln.get("color") or COLORS[i % len(COLORS)]}"></i>{escape(ln["label"])}</span>'
                    for i, ln in enumerate(lines))
    return Markup(f'<div class="legend">{items}</div>')


def bars(items, unit="%", nd=0):
    """items: [(label, value)] -> barras horizontales."""
    if not items:
        return Markup("")
    top = max(v for _, v in items) or 1
    rows = "".join(
        f'<div class="bar"><span class="bl">{escape(l)}</span><span class="bt"><b style="width:{max(v / top * 100, 2):.0f}%"></b></span>'
        f'<span class="bv">{v:.{nd}f}{unit}</span></div>' for l, v in items)
    return Markup(f'<div class="bars">{rows}</div>')


def scatter(points, xlabel, ylabel):
    """points: [(x, y, label)] con x en segundos e y en %."""
    if len(points) < 2:
        return Markup("")
    xmax = max(p[0] for p in points) * 1.1 or 10
    px = lambda t: L + (W - L - R) * t / xmax
    py = lambda v: T + (H - T - B) * (1 - v / 100)
    p = _frame(xmax, xlabel=xlabel)
    for i, (x, y, lab) in enumerate(points):
        p.append(f'<circle cx="{px(x):.1f}" cy="{py(y):.1f}" r="7" fill="{COLORS[i % len(COLORS)]}" opacity=".9">'
                 f'<title>{escape(lab)}: {x:.0f} s · {y:.0f}%</title></circle>')
    p.append(f'<text x="{L}" y="{T - 2}" class="ax">{escape(ylabel)}</text>')
    return Markup(f'<svg viewBox="0 0 {W} {H}" class="chart" role="img">{"".join(p)}</svg>')


def columns(items, unit=""):
    """items: [(etiqueta, valor)] en orden cronológico -> columnas SVG (vistas por vídeo)."""
    items = [(l, v) for l, v in items if v is not None]
    if len(items) < 2:
        return Markup("")
    top = max(v for _, v in items) or 1
    n, gap = len(items), 2
    bw = (W - L - R - gap * (n - 1)) / n
    p = []
    for g in (0, .5, 1):
        y = T + (H - T - B) * (1 - g)
        p.append(f'<line x1="{L}" x2="{W - R}" y1="{y:.1f}" y2="{y:.1f}" class="grid"/>'
                 f'<text x="{L - 6}" y="{y + 4:.1f}" class="ax" text-anchor="end">{_short(top * g)}</text>')
    for k, (lab, v) in enumerate(items):
        h = (H - T - B) * v / top
        x = L + k * (bw + gap)
        p.append(f'<rect x="{x:.1f}" y="{H - B - h:.1f}" width="{bw:.1f}" height="{max(h, 1):.1f}" rx="2" fill="#ffb020" opacity=".9">'
                 f'<title>{escape(lab)}: {v:,.0f}{unit}</title></rect>')
    p.append(f'<text x="{L}" y="{H - 10}" class="ax">{escape(items[0][0])}</text>'
             f'<text x="{W - R}" y="{H - 10}" class="ax" text-anchor="end">{escape(items[-1][0])}</text>')
    return Markup(f'<svg viewBox="0 0 {W} {H}" class="chart" role="img">{"".join(p)}</svg>')


def _short(v):
    return f"{v / 1e6:.1f}M" if v >= 1e6 else f"{v / 1e3:.0f}K" if v >= 1e3 else f"{v:.0f}"
