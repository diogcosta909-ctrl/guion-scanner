import io
import numpy as np
from PIL import Image


def _runs(mask_row):
    idx = np.flatnonzero(mask_row)
    if idx.size == 0:
        return []
    splits = np.flatnonzero(np.diff(idx) > 1)
    starts = np.r_[idx[0], idx[splits + 1]]
    ends = np.r_[idx[splits], idx[-1]]
    return list(zip(starts, ends))


def curve_from_image(data, duration_s, anchors=()):
    """Lee la curva de retención de TikTok Studio píxel a píxel. Devuelve [{'t','pct'}] por segundo o None."""
    img = Image.open(io.BytesIO(data)).convert("RGB")
    a = np.asarray(img).astype(int)
    H, W, _ = a.shape
    r, g, b = a[..., 0], a[..., 1], a[..., 2]
    # 1) pista del deslizador: barra horizontal gruesa y larga (negra/gris), justo debajo del gráfico
    dark = (np.abs(r - g) < 14) & (np.abs(g - b) < 14) & (r < 215)
    track = []
    for y in range(H):
        merged = []
        for s_, e_ in _runs(dark[y]):
            if merged and s_ - merged[-1][1] <= 0.13 * W:
                merged[-1][1] = e_
                merged[-1][2] += e_ - s_ + 1
            else:
                merged.append([s_, e_, e_ - s_ + 1])
        for s_, e_, solid in merged:
            if e_ - s_ >= 0.55 * W and solid >= 0.6 * (e_ - s_):
                track.append((y, s_, e_))
    if not track:
        return None
    ys = sorted({t[0] for t in track})
    # agrupa filas contiguas: la barra del deslizador mide ~1% del ancho de grosor
    groups, cur = [], [ys[0]]
    for y in ys[1:]:
        if y - cur[-1] <= 3:
            cur.append(y)
        else:
            groups.append(cur); cur = [y]
    groups.append(cur)
    thick = [grp for grp in groups if 0.004 * W <= (grp[-1] - grp[0] + 1) <= 0.05 * W]
    if not thick:
        return None
    for grp in thick:
        try:
            res = _from_track(grp, track, dark, r, g, b, W, H, duration_s, anchors)
        except Exception:
            res = None
        if res:
            return res
    return None


def _from_track(grp, track, dark, r, g, b, W, H, duration_s, anchors):
    y_track = grp[0]
    rows_in = [t for t in track if t[0] in grp]
    row = rows_in[len(rows_in) // 2]
    x0, x1 = row[1], row[2]
    sub = _runs(dark[row[0]])
    gaps = [(sub[i + 1][0] - sub[i][1], (sub[i][1] + sub[i + 1][0]) / 2) for i in range(len(sub) - 1) if sub[i][0] >= x0 - 3 and sub[i + 1][1] <= x1 + 3]
    x_thumb = max(gaps)[1] if gaps else None
    # 2) zona del gráfico: encima de la pista, hasta ~0,6·ancho
    top = max(0, y_track - int(0.75 * W))
    reg = (slice(top, y_track), slice(0, W))
    rr, gg, bb = r[reg], g[reg], b[reg]
    line = (bb > 150) & (rr < 200) & (bb - rr > 34)
    if line.sum() < 30:
        return None
    # línea base (0 %): fila gris continua más baja por encima de la pista
    gray = (np.abs(rr - gg) < 12) & (np.abs(gg - bb) < 12) & (rr > 180) & (rr < 240)
    base = [y for y in range(gray.shape[0]) if gray[y, x0:x1].sum() >= 0.65 * (x1 - x0)]
    if not base:
        return None
    y0 = top + max(base)
    # 100 %: centro del círculo del origen (arriba a la izquierda de la curva)
    col0 = line[:, max(0, x0 - 5):x0 + 7]
    rows0 = np.flatnonzero(col0.any(axis=1))
    rows0 = rows0[rows0 < (y0 - top) - 0.1 * W]
    if rows0.size == 0:
        return None
    y100 = top + rows0.min() + 0.012 * W
    if y0 - y100 < 0.1 * W:
        return None
    # 3) curva: siguiendo la línea desde el origen, para cada columna el primer píxel azul que no sube de golpe
    ycurve, prev = {}, y100
    tol = 0.012 * W
    for x in range(x0, x1 + 1):
        ys_ = np.flatnonzero(line[:, x]) + top
        ys_ = ys_[ys_ >= prev - tol]
        if ys_.size:
            ycurve[x] = ys_.min()
            prev = ycurve[x]
    # el círculo y el cuadro blanco del puntero tapan la curva junto al botón del deslizador: se descarta ese tramo
    if x_thumb is not None:
        for x in [x for x in ycurve if x_thumb - 0.03 * W <= x <= x_thumb + 0.18 * W and x > x0 + 0.04 * W]:
            del ycurve[x]
        t_thumb = (x_thumb - x0) / (x1 - x0) * duration_s
        near = sorted((abs(t_a - t_thumb), t_a, pct_a) for t_a, pct_a in anchors if abs(t_a - t_thumb) <= max(3, 0.04 * duration_s))
        if near:
            _, t_a, pct_a = near[0]
            ycurve[int(round(x0 + (x1 - x0) * t_a / duration_s))] = y0 - pct_a / 100 * (y0 - y100)
    xs = np.array(sorted(ycurve)); yv = np.array([ycurve[x] for x in xs])
    out = []
    n = int(duration_s)
    for t in range(0, n + 1):
        x = x0 + (x1 - x0) * t / max(duration_s, 1)
        y = np.interp(x, xs, yv)
        pct = (y0 - y) / (y0 - y100) * 100
        out.append({"t": t, "pct": round(float(min(100, max(0, pct))), 1)})
    return out
