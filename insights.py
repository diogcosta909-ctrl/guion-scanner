import statistics

import db

NUM_FEATURES = {
    "reveal_t": "momento del giro (s)",
    "lesson_s": "duración de la lección (s)",
    "gag_s": "duración de los gags (s)",
    "duration_s": "duración del vídeo (s)",
    "n_words": "nº de palabras",
}
CAT_FEATURES = {"hook_type": "tipo de gancho", "dilema_type": "tipo de dilema", "open_loop": "misterio abierto"}
OUTCOMES = {
    "ret14": "retención a los 14 s",
    "ret27": "retención a los 27 s",
    "full_watch_pct": "% que lo ve completo",
    "avg_watch_pct": "% medio visto",
    "comment_rate": "comentarios por 100 vistas",
    "save_rate": "guardados por 100 vistas",
}
CHECKPOINTS = [1, 5, 10, 14, 20, 27, 35, 43, 55]

ROWS_SQL = """
SELECT e.id, e.title, e.script, e.pred, (e.cover IS NOT NULL) AS has_cover, e.duration_s AS ep_duration, e.features, e.created_at, e.published_at,
       s.name AS series, s.id AS series_id,
       sn.views, sn.likes, sn.comments, sn.shares, sn.saves,
       COALESCE(sn.avg_watch_s, sr.avg_watch_s) AS avg_watch_s,
       COALESCE(sn.full_watch_pct, sr.full_watch_pct) AS full_watch_pct,
       COALESCE(sn.new_followers, sr.new_followers) AS new_followers,
       COALESCE(sn.fyp_pct, sr.fyp_pct) AS fyp_pct,
       COALESCE(sr.retention, sn.retention) AS retention, sn.label AS snap_label, sn.taken_at
FROM episodes e
JOIN series s ON s.id = e.series_id
LEFT JOIN LATERAL (SELECT * FROM snapshots WHERE episode_id = e.id ORDER BY taken_at DESC LIMIT 1) sn ON true
LEFT JOIN LATERAL (SELECT avg_watch_s, full_watch_pct, new_followers, fyp_pct, retention FROM snapshots
                   WHERE episode_id = e.id AND (full_watch_pct IS NOT NULL OR avg_watch_s IS NOT NULL
                         OR jsonb_array_length(COALESCE(retention, '[]'::jsonb)) > 0)
                   ORDER BY taken_at DESC LIMIT 1) sr ON true
"""


def ret_at(points, t):
    pts = sorted((p["t"], p["pct"]) for p in points or [])
    for x, y in pts:
        if x == t:
            return y
    for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
        if x0 < t < x1:
            return y0 + (y1 - y0) * (t - x0) / (x1 - x0)
    return None


def metrics(row):
    m = {"views": row.get("views"), "ret14": ret_at(row.get("retention"), 14),
         "ret27": ret_at(row.get("retention"), 27), "full_watch_pct": row.get("full_watch_pct")}
    dur = row.get("ep_duration") or (row.get("features") or {}).get("duration_s")
    m["avg_watch_pct"] = row["avg_watch_s"] / dur * 100 if row.get("avg_watch_s") and dur else None
    v = row.get("views")
    for key, src in (("like_rate", "likes"), ("comment_rate", "comments"), ("save_rate", "saves"), ("share_rate", "shares")):
        m[key] = row[src] / v * 100 if v and row.get(src) is not None else None
    return m


def rows():
    out = db.query(ROWS_SQL + " ORDER BY e.created_at DESC")
    for r in out:
        r["m"] = metrics(r)
    return out


def feature_value(row, key):
    f = row.get("features") or {}
    if key in ("duration_s", "n_words"):
        return f.get(key)
    if key in ("reveal_t", "lesson_s", "gag_s"):
        return (f.get("timing") or {}).get(key)
    return (f.get("ai") or {}).get(key)


def pearson(xs, ys):
    n = len(xs)
    if n < 4 or len(set(xs)) < 2 or len(set(ys)) < 2:
        return None
    mx, my = statistics.fmean(xs), statistics.fmean(ys)
    sx = sum((x - mx) ** 2 for x in xs) ** 0.5
    sy = sum((y - my) ** 2 for y in ys) ** 0.5
    return sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / (sx * sy)


def confidence(n):
    return "firme" if n >= 20 else "probable" if n >= 10 else "hipótesis" if n >= 5 else "débil"


def generate_insights(data):
    out = []
    for fk, flabel in NUM_FEATURES.items():
        for ok, olabel in OUTCOMES.items():
            pairs = [(feature_value(r, fk), r["m"].get(ok)) for r in data]
            pairs = [(x, y) for x, y in pairs if x is not None and y is not None]
            r_ = pearson([p[0] for p in pairs], [p[1] for p in pairs]) if pairs else None
            if r_ is not None and abs(r_) >= 0.5:
                out.append({"text": f"{flabel}: a mayor valor, {olabel} {'sube' if r_ > 0 else 'baja'} "
                                    f"(r={r_:+.2f}, {len(pairs)} vídeos)", "n": len(pairs), "score": abs(r_)})
    for fk, flabel in CAT_FEATURES.items():
        for ok, olabel in OUTCOMES.items():
            groups = {}
            for r in data:
                v, y = feature_value(r, fk), r["m"].get(ok)
                if v is not None and y is not None:
                    groups.setdefault(str(v), []).append(y)
            groups = {g: ys for g, ys in groups.items() if len(ys) >= 2}
            total = sum(len(ys) for ys in groups.values())
            if len(groups) < 2 or total < 4:
                continue
            means = {g: statistics.fmean(ys) for g, ys in groups.items()}
            hi, lo = max(means.values()), min(means.values())
            if hi - lo >= max(5, 0.2 * abs(hi)):
                txt = ", ".join(f"{g} {m:.0f} (n={len(groups[g])})" for g, m in sorted(means.items(), key=lambda kv: -kv[1]))
                out.append({"text": f"{flabel} → {olabel}: {txt}", "n": total, "score": (hi - lo) / (abs(hi) or 1)})
    out.sort(key=lambda i: -i["score"])
    return out[:12]


def refresh_auto_rules():
    found = generate_insights(rows())
    db.query("DELETE FROM rules WHERE source = 'auto'")
    for i in found:
        db.query("INSERT INTO rules(text, source, evidence_n, confidence) VALUES (%s, 'auto', %s, %s)",
                 (i["text"], i["n"], confidence(i["n"])))
    return len(found)


def avg_curve(data):
    curve = []
    for t in CHECKPOINTS:
        vals = [v for v in (ret_at(r.get("retention"), t) for r in data) if v is not None]
        if vals:
            curve.append({"t": t, "pct": statistics.fmean(vals), "n": len(vals)})
    return curve


def best_worst(data):
    scored = [r for r in data if r["m"].get("full_watch_pct") is not None]
    scored.sort(key=lambda r: -r["m"]["full_watch_pct"])
    return scored
