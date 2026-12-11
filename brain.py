"""Inteligencia del scanner que sale de cruzar guiones y métricas reales:
autopsia de la curva línea a línea, banco de piezas ganadoras, fatiga de fórmulas,
experimentos A/B, lectura del fotograma 0 y kit de publicación."""
import json
from datetime import datetime, timezone
import re
from collections import Counter
from statistics import median

import analyzer
import db
import insights

# ---------- autopsia de la curva ----------


def _ret(points, t):
    """Retención en el segundo t, con (0 s, 100 %) como origen y sin salirse de la curva."""
    pts = sorted({float(p["t"]): float(p["pct"]) for p in points or []}.items())
    if not pts:
        return None
    if pts[0][0] > 0:
        pts = [(0.0, 100.0)] + pts
    if t <= pts[0][0]:
        return pts[0][1]
    if t >= pts[-1][0]:
        return pts[-1][1] if t - pts[-1][0] <= 3 else None
    for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
        if x0 <= t <= x1:
            return y0 + (y1 - y0) * (t - x0) / ((x1 - x0) or 1)
    return None


def line_spans(script, dur):
    lines = analyzer.parse_script(script or "")
    total = sum(len(l["text"].split()) for l in lines)
    if not lines or not total or not dur:
        return []
    out, acc = [], 0
    for l in lines:
        w = len(l["text"].split())
        out.append({"n": l["n"], "who": l.get("speaker") or l.get("who") or "", "text": l["text"],
                    "a": acc / total * dur, "b": (acc + w) / total * dur})
        acc += w
    return out


def spans_of(row):
    """Tiempo de cada línea: el real si el vídeo está desglosado (audio transcrito), y si no el reparto por palabras."""
    real = row.get("real_lines") or []
    if len(real) >= 3:
        return [{"n": l["n"], "who": l.get("who") or "", "text": l["text"], "a": float(l["a"]), "b": float(l["b"]), "real": True} for l in real]
    return line_spans(row.get("script"), row.get("ep_duration") or (row.get("features") or {}).get("duration_s"))


def autopsy(row):
    """Cuánta gente se va en cada línea del guion. None si falta curva, guion o duración."""
    pts = row.get("retention") or []
    spans = spans_of(row)
    if len(pts) < 4 or not spans:
        return None
    lines = []
    for s in spans:
        ra, rb = _ret(pts, s["a"]), _ret(pts, s["b"])
        if ra is None or rb is None:
            continue
        drop = max(0.0, ra - rb)
        lines.append({**s, "ra": ra, "rb": rb, "drop": drop, "rate": drop / max(s["b"] - s["a"], 0.5)})
    if len(lines) < 4:
        return None
    body = [l for l in lines if l["a"] >= 5] or lines
    base = median(l["rate"] for l in body) or 0.1
    for l in lines:
        l["kind"] = ("fuga" if l["rate"] >= 1.8 * base and l["drop"] >= 2 and l["a"] >= 5 else
                     "retiene" if l["rate"] <= 0.4 * base and l["a"] >= 5 else "")
    r5 = _ret(pts, 5)
    return {"lines": lines, "base": base, "hook_loss": None if r5 is None else 100 - r5,
            "fugas": sorted((l for l in lines if l["kind"] == "fuga"), key=lambda l: -l["rate"])[:3],
            "retiene": sorted((l for l in lines if l["kind"] == "retiene"), key=lambda l: l["rate"])[:3]}


def autopsy_parts(limit=10):
    """Para el generador: las líneas reales donde se fue (o se quedó) la gente en los últimos vídeos con curva."""
    fugas, holds, hooks = [], [], []
    for r in insights.sin_duplicados([x for x in insights.rows() if insights.curve_state(x) == "verificada"])[:60]:
        a = autopsy(r)
        if not a:
            continue
        if a["hook_loss"] is not None:
            hooks.append((a["hook_loss"], r["title"], a["lines"][0]["text"]))
        fugas += [(l["rate"], l["drop"], l["who"], l["text"], round(l["a"])) for l in a["fugas"]]
        holds += [(l["rate"], l["who"], l["text"], round(l["a"])) for l in a["retiene"]]
        limit -= 1
        if limit <= 0:
            break
    if not fugas and not holds and not hooks:
        return []
    out = "AUTOPSIA DE TUS CURVAS REALES (guion cruzado con la retención, línea a línea):"
    if hooks:
        out += "\nPérdida en los primeros 5 s según cómo abría el vídeo (menos es mejor):\n" + "\n".join(
            f"- pierde {h:.0f} %: «{t[:110]}»" for h, _, t in sorted(hooks, key=lambda x: x[0])[:8])
    if fugas:
        out += "\nLÍNEAS DONDE SE FUE LA GENTE (no escribas líneas de este tipo):\n" + "\n".join(
            f"- s {t}, −{d:.0f} pts: {w}: «{x[:120]}»" for _, d, w, x, t in sorted(fugas, key=lambda x: -x[0])[:8])
    if holds:
        out += "\nLÍNEAS QUE RETUVIERON (este tipo de línea funciona):\n" + "\n".join(
            f"- s {t}: {w}: «{x[:120]}»" for _, w, x, t in sorted(holds, key=lambda x: x[0])[:6])
    return [out]


# ---------- banco de piezas ganadoras ----------


def _script_lines(script):
    return [l.strip() for l in (script or "").splitlines() if l.strip()]


def piece_bank():
    """Dilemas (por comentarios), trucos (por guardados) y cierres (por vídeo visto entero) de los vídeos publicados."""
    dil, tru, cie = [], [], []
    obj = db.get_settings()
    for r in insights.sin_duplicados(insights.rows()):
        ls, m = [f"L{l['n']:02d} {l.get('speaker') or ''}: {l['text']}" for l in analyzer.parse_script(r.get("script") or "")], r["m"]
        if not ls:
            continue
        dur = r.get("ep_duration") or (r.get("features") or {}).get("duration_s") or 0
        if m.get("comment_rate") is not None:
            dil.append((m["comment_rate"], ls[-1]))
        ll = ((r.get("features") or {}).get("ai") or {}).get("lesson_lines")
        if m.get("save_rate") is not None and isinstance(ll, list) and len(ll) == 2:
            parsed = analyzer.parse_script(r["script"])
            txt = " / ".join(l["text"] for l in parsed if ll[0] <= l["n"] <= ll[1])
            if txt:
                tru.append((m["save_rate"], txt))
        if m.get("full_watch_pct") is not None and len(ls) >= 4 and obj["duration_min"] - 12 <= dur <= obj["duration_max"] + 12:      # el % completo solo se compara entre duraciones parecidas
            cie.append((m["full_watch_pct"], " / ".join(ls[-3:])))
    blocks = []
    for name, unit, items, hint in (("DILEMAS", "% de comentarios", dil, "copia cómo plantean la elección"),
                                    ("TRUCOS O LECCIONES", "% de guardados", tru, "copia cómo se enseña"),
                                    ("CIERRES", "% que ve el vídeo entero", cie, "copia cómo llegan al final")):
        if len(items) < 3:
            continue
        items = sorted(items, key=lambda x: -x[0])
        b = f"{name} ordenados por {unit} ({hint}):\n" + "\n".join(f"- [{v:.2f}] {t[:230]}" for v, t in items[:4])
        if len(items) >= 7:
            b += "\n  Los peores:\n" + "\n".join(f"- [{v:.2f}] {t[:160]}" for v, t in items[-2:])
        blocks.append(b)
    return ["BANCO DE PIEZAS GANADORAS (de tus vídeos reales; imita la estructura, nunca el contenido):\n" + "\n".join(blocks)] if blocks else []


# ---------- fatiga de fórmulas ----------
FATIGUE_KEYS = {"hook_type": "tipo de gancho", "dilema_type": "tipo de dilema"}


def fatigue(data=None, series_id=None):
    """Fórmulas que se repiten mientras las vistas bajan, por serie."""
    data = insights.rows() if data is None else data
    alerts = []
    by = {}
    for r in data:
        if r.get("views") is not None and (series_id is None or r["series_id"] == series_id):
            by.setdefault((r["series_id"], r["series"]), []).append(r)
    now = datetime.now(timezone.utc)
    edad = lambda r: (now - (r.get("published_at") or r["created_at"])).total_seconds() / 86400
    for (sid, name), rows in by.items():
        rows.sort(key=lambda r: r.get("published_at") or r["created_at"])
        if not rows or edad(rows[-1]) > 21:
            continue        # serie parada: avisar de su «fatiga» solo mete ruido
        rows = [r for r in rows if edad(r) >= 3]      # un vídeo de menos de 3 días aún está sumando vistas: no se compara
        if len(rows) < 6:
            continue
        last, prev = [r["views"] for r in rows[-3:]], [r["views"] for r in rows[-6:-3]]
        falling = median(last) < 0.75 * median(prev)
        for key, label in FATIGUE_KEYS.items():
            vals = [((r.get("features") or {}).get("ai") or {}).get(key) for r in rows[-5:]]
            vals = [v for v in vals if v not in (None, "", "ninguno")]
            if len(vals) < 4:
                continue
            top, n = Counter(vals).most_common(1)[0]
            if n >= 4 and falling:
                alerts.append({"series_id": sid, "series": name, "key": key,
                               "text": f"{name}: {n} de los últimos 5 vídeos usan el mismo {label} («{top}») y las vistas han bajado "
                                       f"(mediana {median(last):,.0f} frente a {median(prev):,.0f}). Cambia de fórmula.".replace(",", ".")})
        if falling and not any(a["series_id"] == sid for a in alerts):
            alerts.append({"series_id": sid, "series": name, "key": "tendencia",
                           "text": f"{name}: los 3 últimos vídeos bajan (mediana {median(last):,.0f} frente a {median(prev):,.0f}), "
                                   "sin una fórmula repetida clara.".replace(",", ".")})
    return alerts


def fatigue_parts(series_id):
    al = [a for a in fatigue(series_id=series_id) if a["key"] != "tendencia"]
    return ["AVISO DE FATIGA (fórmula gastada: en este guion usa OTRA):\n" + "\n".join("- " + a["text"] for a in al)] if al else []


# ---------- experimentos A/B ----------
EXP_METRICS = {"ret5": "retención a los 5 s (%)", "ret14": "retención a los 14 s (%)", "full_watch_pct": "% que lo ve entero",
               "views": "vistas", "comment_rate": "% de comentarios", "save_rate": "% de guardados"}


def active_experiment():
    return db.query("SELECT * FROM experiments WHERE active ORDER BY id DESC LIMIT 1", one=True)


def next_arm(exp):
    rows = db.query("SELECT exp ->> 'arm' AS arm, count(*) AS n FROM episodes WHERE (exp ->> 'id')::int = %s GROUP BY 1", (exp["id"],))
    n = {r["arm"]: r["n"] for r in rows}
    return "a" if n.get("a", 0) <= n.get("b", 0) else "b"


def experiment_part(exp, arm):
    return (f"EXPERIMENTO «{exp['name']}» (obligatorio; es la única variable que se prueba hoy): en este guion aplica exactamente esto → "
            f"{exp[arm]}. No apliques la otra opción ({exp['b' if arm == 'a' else 'a']}).")


def experiment_results(exp):
    data = [r for r in insights.rows() if (r.get("exp") or {}).get("id") == exp["id"]]
    key, out = exp["metric"], {}
    for arm in ("a", "b"):
        vals = [r["m"].get(key) if key != "views" else r.get("views") for r in data if (r.get("exp") or {}).get("arm") == arm]
        got = [v for v in vals if v is not None]
        out[arm] = {"n": len(vals), "n_data": len(got), "median": median(got) if got else None}
    a, b = out["a"], out["b"]
    if min(a["n_data"], b["n_data"]) < 3:
        out["verdict"] = f"Faltan datos: hacen falta 3 vídeos con métricas por opción (A: {a['n_data']}, B: {b['n_data']})."
    else:
        win = "A" if a["median"] >= b["median"] else "B"
        diff = abs(a["median"] - b["median"]) / (max(abs(a["median"]), abs(b["median"])) or 1) * 100
        out["verdict"] = (f"Va ganando {win} por un {diff:.0f} %. " +
                          ("Diferencia pequeña: puede ser azar." if diff < 15 else "Con menos de 6 vídeos por opción sigue siendo una pista, no una prueba."
                           if min(a["n_data"], b["n_data"]) < 6 else "Diferencia clara con datos suficientes."))
    return out


# ---------- fotograma 0 ----------
FRAME_SYSTEM = """Eres experto en ganchos visuales de TikTok. Recibes el PRIMER fotograma de un vídeo corto vertical (lo que se ve en el segundo 0).
Júzgalo como lo vería alguien que no conoce la cuenta y va pasando vídeos con el dedo. Responde SOLO con un JSON:
{"se_ve":"qué se ve, en una frase","texto":"texto legible en pantalla o ''","hay_cara":true/false,"se_entiende_solo":true/false,
"intriga":true/false,"nota":1-10,"mejora":"el cambio concreto que más subiría la retención del segundo 0, en una frase"}"""


def analyze_frame(image_bytes):
    content = [{"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": b64}}
               for b64 in analyzer._prepare_image(image_bytes)[:1]]
    content.append({"type": "text", "text": "Analiza este primer fotograma."})
    raw = analyzer._ask(FRAME_SYSTEM, content, max_tokens=700)
    nota = analyzer.to_num(raw.get("nota"))
    return {"se_ve": str(raw.get("se_ve") or "")[:300], "texto": str(raw.get("texto") or "")[:200], "hay_cara": bool(raw.get("hay_cara")),
            "se_entiende_solo": bool(raw.get("se_entiende_solo")), "intriga": bool(raw.get("intriga")),
            "nota": None if nota is None else max(1, min(10, round(nota))), "mejora": str(raw.get("mejora") or "")[:300]}


def frame_parts():
    items = []
    for r in insights.rows():
        f0 = r.get("frame0") or {}
        if not f0.get("se_ve"):
            continue
        r5 = _ret(r.get("retention"), 5)
        items.append((r5, r.get("views") or 0, f0))
    if len(items) < 2:
        return []
    items.sort(key=lambda x: (-(x[0] if x[0] is not None else -1), -x[1]))
    return ["FOTOGRAMA 0 DE TUS VÍDEOS (qué se veía en el segundo 0 y cuánto retuvo a los 5 s; úsalo para proponer el fotograma 0):\n" + "\n".join(
        f"- [{'5 s ' + format(r5, '.0f') + ' %' if r5 is not None else format(v, '.0f') + ' vistas'}] {f['se_ve']}"
        + (f" · texto: «{f['texto']}»" if f.get("texto") else "") for r5, v, f in items[:8])]


# ---------- kit de publicación ----------
KIT_SYSTEM = """Preparas la publicación en TikTok de un vídeo corto a partir de su guion. Escribe en español. Responde SOLO con un JSON:
{"titulo":"gancho en 1.ª persona de la madre o narrador, que duela o intrigue, con UN emoji al final; sin número de día",
"linea_didactica":"«¿Cómo …?» + la respuesta en pocas palabras, con un emoji al final (lo que enseña el vídeo)",
"hashtags":["5 hashtags exactos, sin #"],
"pregunta":"pregunta de la encuesta o para comentarios: máximo 100 caracteres, se entiende sin ver el vídeo e invita a comentar",
"opciones":["emoji + opción 1","emoji + opción 2"],
"comentario_fijo":"comentario para fijar: una pregunta cálida que invite a contar su caso, 1-2 frases",
"fotograma_0":"qué debe verse exactamente en el segundo 0 (objeto, texto en pantalla, encuadre) para que se entienda sin contexto"}
Reglas: nunca «sígueme», ni pedir compartir, ni nombrar libros; cada opción, 25 caracteres como máximo contando el emoji.
Si recibes «drama», es una serie de drama por partes: el título es un gancho concreto de lo que pasa en esta parte (nunca «no sé qué pasó»), linea_didactica va vacía ("") salvo que el vídeo enseñe algo de verdad, y la pregunta invita a adivinar qué pasará en la parte siguiente.
Si recibes «como_lo_deja_el_creador», escribe ya con ese estilo (son sus retoques a publicaciones anteriores).
Si recibes «opciones_fijas», las opciones son esas mismas palabras con un emoji delante. Si recibes «sin_encuesta», deja opciones en []."""


def make_kit(v, dia=None, sin_encuesta=False, examples=None, label="Día", series_id=None):
    payload = {"guion": v["script"], "cierre": v.get("closing") or None}
    if v.get("closing") and len(v["closing"]) == 2:
        payload["opciones_fijas"] = v["closing"]
    if sin_encuesta or not v.get("closing"):
        payload["sin_encuesta"] = True
    if label != "Día":
        payload["drama"] = True
    try:
        eds = db.query("""SELECT final, lessons FROM script_edits WHERE kind = 'pub' AND jsonb_array_length(changes) > 0
                          ORDER BY (series_id = %s) DESC, created_at DESC LIMIT 4""", (series_id,))
        if eds:
            payload["como_lo_deja_el_creador"] = {"lecciones": [l for e in eds for l in (e["lessons"] or [])][:8],
                                                  "ultimas_publicaciones_retocadas_por_el": [e["final"][:700] for e in eds[:2]]}
    except Exception:
        pass
    if examples:
        payload["titulos_que_funcionaron"] = examples
    raw = analyzer._ask(KIT_SYSTEM, json.dumps(payload, ensure_ascii=False), max_tokens=900)
    tags = [re.sub(r"[^\wáéíóúñü]", "", str(h), flags=re.I) for h in (raw.get("hashtags") or [])]
    kit = {"titulo": str(raw.get("titulo") or "").strip(), "linea": str(raw.get("linea_didactica") or "").strip().strip("«»\""),
           "hashtags": [h for h in tags if h][:5], "pregunta": str(raw.get("pregunta") or "").strip()[:100],
           "opciones": [] if payload.get("sin_encuesta") else [str(o).strip() for o in (raw.get("opciones") or [])][:2],
           "comentario": str(raw.get("comentario_fijo") or "").strip(), "fotograma_0": str(raw.get("fotograma_0") or "").strip()}
    if dia and kit["titulo"]:
        kit["titulo"] = re.sub(r"\s*\((?:D[ií]a|Parte|Episodio|Cap[ií]tulo)\s*\d+\)\s*$", "", kit["titulo"]) + f" ({label} {dia})"
    kit["avisos"] = [f"La opción «{o}» pasa de 25 caracteres" for o in kit["opciones"] if len(o) > 25]
    kit["bloque"] = "\n\n".join(x for x in (kit["titulo"], kit["linea"], " ".join("#" + h for h in kit["hashtags"]),
                                           "\n".join([kit["pregunta"]] + kit["opciones"]).strip()) if x)
    return kit


def title_examples():
    rows = [r for r in insights.rows() if r.get("views")]
    return [r["title"][:140] for r in sorted(rows, key=lambda r: -r["views"])[:4]]


# ---------- receta: lo mejor de cada vídeo, tramo a tramo ----------
SEGMENTS = [("gancho", "GANCHO (0-5 s)"), ("arranque", "ARRANQUE (5-20 s)"),
            ("medio", "TRAMO MEDIO (del s 20 hasta 20 s antes del final)"), ("final", "FINAL (últimos 20 s)")]


def _bounds(key, dur):
    """Tramos comparables entre vídeos de distinta duración: el medio y el final se miden respecto al final real."""
    if key == "gancho":
        return 0, 5
    if key == "arranque":
        return (5, 20) if dur >= 30 else None
    if key == "medio":
        return (20, dur - 20) if dur >= 50 else None
    return (dur - 20, dur - 1) if dur >= 45 else None


def _medido(points, t, tol=2):
    """¿Hay un punto real de la curva cerca del segundo t? (sin él, el valor sería interpolado desde el 100 % inicial)"""
    return t == 0 or any(abs(float(p["t"]) - t) <= tol and float(p["t"]) > 0 for p in points or [])


def _inicio_medido(points):
    """El gancho solo se compara si la curva tiene al menos un punto real en los 3 primeros segundos."""
    return any(0 < float(p["t"]) <= 3 for p in points or [])


def _seg_text(row, a, b):
    out = []
    for s in spans_of(row):
        if s["b"] > a and (b is None or s["a"] < b):
            out.append(f"L{s['n']:02d} {s['who']}: {s['text']}")
    return out


def recipe(series_id=None):
    """Para cada tramo del vídeo, qué vídeo real retuvo mejor (y cuál peor) y con qué líneas. Sale solo de los datos."""
    todos = []
    for r in insights.rows():
        pts, dur = r.get("retention") or [], r.get("ep_duration") or (r.get("features") or {}).get("duration_s")
        if len(pts) >= 4 and dur and (r.get("script") or "").strip() and insights.curve_state(r) == "verificada":
            todos.append(r)      # solo curvas verificadas; la fórmula se busca en TODOS los vídeos, de cualquier serie
    todos = insights.sin_duplicados(todos)
    if len(todos) < 2:
        return {"n": len(todos), "segments": []}
    names = {x["id"]: x["name"] for x in db.query("SELECT id, name FROM series")}
    segs = []
    for key, label in SEGMENTS:
        scored = []
        for r in todos:
            dur = r.get("ep_duration") or (r.get("features") or {}).get("duration_s")
            ab = _bounds(key, dur)
            if not ab:
                continue
            a, b = ab
            ra, rb = (100.0 if a == 0 else _ret(r["retention"], a)), _ret(r["retention"], b)
            if not ra or rb is None or not _medido(r["retention"], a) or not _medido(r["retention"], b):
                continue        # sin puntos reales en los bordes del tramo, no se compara
            if a == 0 and not _inicio_medido(r["retention"]):
                continue
            keep = rb / ra * 100
            if key == "medio":      # tramo de longitud distinta en cada vídeo: se compara lo que conserva por cada 10 s
                keep = (rb / ra) ** (10.0 / (b - a)) * 100
            lines = _seg_text(r, a, b)
            if lines:
                scored.append({"keep": keep, "title": r["title"], "id": r["id"], "views": r.get("views"), "lines": lines,
                               "own": series_id is not None and r["series_id"] == series_id, "serie": names.get(r["series_id"], "")})
        if len(scored) < 2:
            continue
        unit = "% cada 10 s" if key == "medio" else "%"
        avg = sum(x["keep"] for x in scored) / len(scored)
        peor = min(scored, key=lambda x: x["keep"])
        vs = sorted(x["views"] for x in scored if x["views"])
        pool = scored
        if len(vs) >= 4:      # el modelo sale de los vídeos que TikTok sí empujó (mitad alta de vistas): retener a poca gente no cuenta
            pool = [x for x in scored if (x["views"] or 0) >= vs[len(vs) // 2]]
        pool = sorted(pool, key=lambda x: -x["keep"])
        segs.append({"key": key, "label": label, "best": pool[0], "second": pool[1] if len(pool) > 2 else None,
                     "worst": peor, "n": len(scored), "avg": avg, "unit": unit})
    return {"n": len(todos), "segments": segs}


def recipe_parts(series_id=None):
    rc = recipe(series_id)
    if not rc["segments"]:
        return []
    out = (f"RECETA SACADA DE TUS {rc['n']} VÍDEOS CON CURVA (esto manda sobre cualquier regla general): para cada tramo, las líneas reales del vídeo que "
           "MEJOR conservó al público. Construye el guion nuevo juntando lo que funcionó en cada uno: imita de cada tramo ganador quién habla, "
           "cuánto dura cada línea, qué tipo de momento es y a qué ritmo cambia; el contenido es nuevo.")
    for s in rc["segments"]:
        b, w = s["best"], s["worst"]
        if not b.get("own") and series_id is not None:
            out += f"\n\n(El tramo siguiente sale de otra serie, «{b.get('serie', '')}»: copia SOLO la forma —quién abre, tipo y longitud de frase—; ni sus personajes ni su historia.)"
        out += (f"\n\n{s['label']} · mejor: «{b['title'][:70]}» (conserva el {b['keep']:.0f} {s.get('unit', '%')}; media {s['avg']:.0f} %{'; ' + format(int(b['views']), ',').replace(',', '.') + ' vistas' if b.get('views') else ''})\n" + "\n".join(b["lines"][:9]))
        if s.get("second"):
            out += f"\n  También funcionó: «{s['second']['title'][:60]}» ({s['second']['keep']:.0f} %): " + " / ".join(s["second"]["lines"][:3])[:420]
        out += f"\n  El que más perdió aquí: «{w['title'][:60]}» ({w['keep']:.0f} %): " + " / ".join(w["lines"][:4])[:480]
    return [out]
