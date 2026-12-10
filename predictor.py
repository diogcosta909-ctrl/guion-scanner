"""Predictor pequeño (regresión ridge con validación leave-one-out). Solo se activa con datos suficientes
y solo se fía de él si mejora a predecir siempre la media."""
import numpy as np

import insights

MIN_N = 10
TARGETS = {"ret5": "retención a los 5 s (%)", "ret14": "retención a los 14 s (%)", "full_watch_pct": "% que lo ve completo"}
COLS = ["reveal_t", "lesson_s", "gag_s", "duration_s", "n_words", "hook_fuerte", "open_loop", "dilema"]


def vector(f):
    f = f or {}
    t, a = f.get("timing") or {}, f.get("ai") or {}
    return [t.get("reveal_t"), t.get("lesson_s"), t.get("gag_s"), f.get("duration_s"), f.get("n_words"),
            1.0 if a.get("hook_type") in ("frase_que_duele", "pregunta") else 0.0,
            1.0 if a.get("open_loop") else 0.0,
            1.0 if a.get("dilema_line") is not None and a.get("dilema_type") not in (None, "ninguno") else 0.0]


def _prep(X, mu=None, sd=None):
    X = np.array([[np.nan if v is None else float(v) for v in r] for r in X])
    if mu is None:
        mu = np.nanmean(np.where(np.isnan(X), np.nan, X), axis=0)
        mu = np.where(np.isnan(mu), 0.0, mu)
    X = np.where(np.isnan(X), mu, X)
    if sd is None:
        sd = X.std(axis=0)
        sd = np.where(sd < 1e-9, 1.0, sd)
    return (X - mu) / sd, mu, sd


def train(target="ret14", data=None, alpha=3.0):
    data = insights.rows() if data is None else data
    rows = [(vector(r["features"]), r["m"].get(target)) for r in data if r["m"].get(target) is not None and r["features"]]
    n = len(rows)
    out = {"target": target, "n": n, "min_n": MIN_N, "active": False, "reason": None}
    if n < MIN_N:
        out["reason"] = f"Hacen falta {MIN_N} episodios con analíticas; hay {n}."
        return out
    X, mu, sd = _prep([r[0] for r in rows])
    y = np.array([r[1] for r in rows], dtype=float)
    ym = y.mean()
    A = X.T @ X + alpha * np.eye(X.shape[1])
    beta = np.linalg.solve(A, X.T @ (y - ym))
    H = X @ np.linalg.solve(A, X.T)  # matriz sombrero: residuos leave-one-out sin reentrenar
    resid = (y - ym) - X @ beta
    loo = resid / (1 - np.clip(np.diag(H), 0, 0.95))
    mae = float(np.mean(np.abs(loo)))
    base = float(np.mean(np.abs(y - (y.sum() - y) / (n - 1))))
    out.update(mae=mae, baseline_mae=base, mu=mu, sd=sd, beta=beta, ym=float(ym),
               coefs=sorted(zip(COLS, beta.tolist()), key=lambda c: -abs(c[1])))
    if mae < base * 0.9:
        out["active"] = True
    else:
        out["reason"] = f"Con {n} episodios todavía no acierta más que la media (error {mae:.1f} vs {base:.1f}); no me fío de él."
    return out


def predict(model, features):
    if not model or not model.get("active"):
        return None
    X, _, _ = _prep([vector(features)], model["mu"], model["sd"])
    return {"value": float(model["ym"] + X[0] @ model["beta"]), "err": model["mae"], "n": model["n"]}
