import os
from concurrent.futures import ThreadPoolExecutor

import analyzer
import db
import insights
import predictor

GEN_MODEL = os.environ.get("GEN_MODEL", "claude-sonnet-5-5")

GEN_SYSTEM = """Eres guionista de series de vídeos cortos verticales para TikTok que buscan ser virales.
Escribes en español, con voz natural, sin relleno: cada línea avanza la lección o la tensión.
Formato del guion: una línea por frase, «L01 Personaje: texto», siguiendo la numeración L01, L02…
Responde SOLO con un JSON válido:
{"variants":[{"title":"Día X · «título»","script":"L01 Narradora: …\\nL02 Mateo: …","closing":["etiqueta 1 del dilema","etiqueta 2 del dilema"],"why":"una frase con el ángulo de esta variante"}]}
El campo script solo lleva las líneas L; el dilema final va en closing (dos etiquetas cortas)."""


def _fmt_metrics(m):
    parts = []
    for key, label in (("views", "vistas"), ("ret14", "ret.14s"), ("ret27", "ret.27s"), ("full_watch_pct", "completo")):
        if m.get(key) is not None:
            parts.append(f"{label} {m[key]:.0f}" + ("%" if key != "views" else ""))
    return ", ".join(parts) or "sin analíticas"


def build_prompt(series_id, idea, n, st, dia=None):
    serie = db.query("SELECT name, bible FROM series WHERE id = %s", (series_id,), one=True)
    data = [r for r in insights.rows() if r["series_id"] == series_id]
    rules = db.query("""SELECT text, confidence, evidence_n FROM rules WHERE active
                        ORDER BY (source = 'manual') DESC, evidence_n DESC LIMIT 14""")
    ranked = insights.best_worst(data)
    lo, hi = st["duration_min"], st["duration_max"]
    parts = [
        f"SERIE: {serie['name']}",
        f"BIBLIA DE LA SERIE:\n{serie['bible'].strip() or '(sin definir: respeta el estilo de los episodios anteriores)'}",
        "CHECKLIST:\n" + "\n".join(f"- {l}" for l in str(st["checklist"]).splitlines() if l.strip()),
    ]
    if rules:
        parts.append("REGLAS APRENDIDAS (con su confianza; las débiles son solo hipótesis):\n" +
                     "\n".join(f"- {r['text']} [{r['confidence']}, {r['evidence_n']} vídeos]" for r in rules))
    summ = db.get_settings().get("study_summary") or {}
    if summ.get("funciona") or summ.get("no_funciona"):
        parts.append("ESTUDIO DE LA IA SOBRE LA CUENTA (lo aprendido vídeo a vídeo):\n" +
                     "\n".join(f"+ FUNCIONA: {x['punto']} ({x['evidencia']})" for x in summ.get("funciona", [])) + "\n" +
                     "\n".join(f"- NO FUNCIONA: {x['punto']} ({x['evidencia']})" for x in summ.get("no_funciona", [])))
    acc = db.get_settings().get("study_account") or {}
    if acc.get("resumen"):
        parts.append("ESTUDIO DE LA CUENTA (visión global):\n" + acc["resumen"] + "\n" +
                     "\n".join(f"+ {x['punto']}" for x in acc.get("fortalezas", [])[:4]) + "\n" +
                     "\n".join(f"- {x['punto']}" for x in acc.get("debilidades", [])[:4]) +
                     (f"\nRetención: {acc['retencion']}" if acc.get("retencion") else ""))
    parts.append(f"OBJETIVO: entre {lo} y {hi} s de vídeo (unas {int(lo * 2.3)}-{int(hi * 2.5)} palabras sumando todas las "
                 f"líneas L), giro emocional antes del segundo {st['reveal_max_s']}, lección de {st['lesson_max_s']} s como máximo, "
                 "cierre con dilema sin respuesta correcta.")
    if data:
        parts.append("EPISODIOS ANTERIORES (no repitas ideas, escenas ni frases):\n" +
                     "\n".join(f"- {r['title']}" for r in data[:12]))
    for tag, r in [("MEJOR EPISODIO (imita su estructura, no su contenido)", ranked[0] if ranked else None),
                   ("SEGUNDO MEJOR", ranked[1] if len(ranked) > 1 else None),
                   ("PEOR EPISODIO (evita sus fallos)", ranked[-1] if len(ranked) > 2 else None)]:
        if r:
            lessons = "\n".join(f"  · {x}" for x in ((r.get("study") or {}).get("aprendizaje") or []))
            parts.append(f"{tag}: {r['title']} — {_fmt_metrics(r['m'])}\n{r['script']}" + (f"\nLO QUE APRENDIMOS DE ÉL:\n{lessons}" if lessons else ""))
    sample = next((r for r in data if r["script"].strip()), None)
    if not ranked and sample:
        parts.append("EJEMPLO DE FORMATO:\n" + sample["script"])
    if dia:
        recent = sorted((r for r in data if r["script"].strip() and r.get("published_at")), key=lambda r: r["published_at"])[-2:]
        parts.append(f"ESTE ES EL EPISODIO Nº {dia} de la serie (Día/Parte {dia}): continúa la historia desde donde acabó el anterior, con los mismos personajes y tono, "
                     "sin repetir escenas, y deja claro el avance respecto al episodio anterior.")
        if recent:
            parts.append("ÚLTIMOS EPISODIOS PUBLICADOS (para dar continuidad; el final del último es tu punto de partida):\n" +
                         "\n\n".join(f"{r['title']}\n{r['script']}" for r in recent))
    parts.append(f"IDEA PARA ESTE EPISODIO: {idea.strip() or 'propón tú una idea nueva y original'}")
    parts.append(f"Escribe {n} variantes MUY distintas entre sí (otro ángulo del giro y otro dilema).")
    return "\n\n".join(parts)


def score_variant(script, st):
    lines = analyzer.parse_script(script)
    ai, note = None, None
    if lines:
        try:
            ai = analyzer.classify_script(lines)
        except Exception as exc:
            note = f"Sin clasificar: {exc}"
    feats = analyzer.build_features(lines, None, ai)
    t, a = feats.get("timing") or {}, feats.get("ai") or {}
    checks = [{"label": f"Duración estimada {st['duration_min']}-{st['duration_max']} s",
               "ok": st["duration_min"] - 3 <= feats["duration_s"] <= st["duration_max"] + 3,
               "value": f"{feats['duration_s']:.0f} s"}]
    if ai:
        checks += [
            {"label": f"Giro antes del s {st['reveal_max_s']}", "ok": t.get("reveal_t") is not None and t["reveal_t"] <= st["reveal_max_s"],
             "value": "—" if t.get("reveal_t") is None else f"{t['reveal_t']:.0f} s"},
            {"label": "Gancho: frase que duele o pregunta", "ok": a.get("hook_type") in ("frase_que_duele", "pregunta"),
             "value": a.get("hook_type") or "—"},
            {"label": "Abre un misterio que el final resuelve", "ok": bool(a.get("open_loop")), "value": ""},
            {"label": "Cierra con dilema", "ok": a.get("dilema_line") is not None and a.get("dilema_type") not in (None, "ninguno"),
             "value": a.get("dilema_type") or "—"},
            {"label": f"Lección de {st['lesson_max_s']} s como máximo",
             "ok": t.get("lesson_s") is None or t["lesson_s"] <= st["lesson_max_s"],
             "value": "—" if t.get("lesson_s") is None else f"{t['lesson_s']:.0f} s"},
        ]
    score = round(100 * sum(c["ok"] for c in checks) / len(checks))
    return {"features": feats, "checks": checks, "score": score, "note": note}


def generate(series_id, idea, n, st, dia=None):
    raw = analyzer._ask(GEN_SYSTEM, build_prompt(series_id, idea, n, st, dia), max_tokens=7000, model=GEN_MODEL)
    variants = [v for v in raw.get("variants") or [] if isinstance(v, dict) and str(v.get("script", "")).strip()]
    if not variants:
        raise ValueError("Claude no devolvió ninguna variante")
    with ThreadPoolExecutor(max_workers=4) as pool:
        scored = list(pool.map(lambda v: score_variant(v["script"], st), variants))
    models = {t: predictor.train(t) for t in predictor.TARGETS}
    out = []
    for v, sc in zip(variants, scored):
        sc["pred"] = {t: predictor.predict(m, sc["features"]) for t, m in models.items()}
        closing = [str(c) for c in (v.get("closing") or [])][:2]
        out.append({"title": str(v.get("title") or "Sin título"), "script": str(v["script"]).strip(),
                    "closing": closing, "why": str(v.get("why") or ""), **sc})
    out.sort(key=lambda v: -v["score"])
    return out


def assemble(v):
    text = v["script"]
    if v.get("closing"):
        text += "\n\nCIERRE\n" + "\n".join(f"Etiqueta {i}: {c}" for i, c in enumerate(v["closing"], 1)) + "\nSubtítulo: Vota y comenta"
    return text


RULES_SYSTEM = """Resumes qué funciona en los guiones de un creador a partir de sus propias métricas.
Responde SOLO con un JSON: {"rules":[{"text":"regla accionable y corta","confidence":"débil|hipótesis|probable"}]}
Máximo 6 reglas. Sé honesto con el tamaño de la muestra: con menos de 5 vídeos todo es "débil"; nunca presentes
una correlación como causa. Si no hay datos suficientes, devuelve {"rules":[]}."""


def write_rules():
    data = [r for r in insights.rows() if r["views"] is not None]
    if len(data) < 2:
        raise ValueError("Hacen falta al menos 2 episodios con analíticas")
    table = []
    for r in data[:70]:
        f = r["features"] or {}
        table.append({"titulo": r["title"], "serie": r["series"], "hora": insights.franja(r["published_at"]), "duracion_s": f.get("duration_s"), "timing": f.get("timing"),
                      "ai": {k: (f.get("ai") or {}).get(k) for k in ("hook_type", "dilema_type", "open_loop")},
                      "metricas": {k: (round(v, 1) if isinstance(v, float) else v) for k, v in r["m"].items() if v is not None}})
    auto = [i["text"] for i in insights.generate_insights(data)]
    import json
    raw = analyzer._ask(RULES_SYSTEM, json.dumps({"episodios": table, "correlaciones": auto}, ensure_ascii=False),
                        max_tokens=1500, model=GEN_MODEL)
    rules = [r for r in raw.get("rules") or [] if isinstance(r, dict) and str(r.get("text", "")).strip()]
    db.query("DELETE FROM rules WHERE source = 'claude'")
    for r in rules[:6]:
        conf = r.get("confidence") if r.get("confidence") in ("débil", "hipótesis", "probable") else "débil"
        db.query("INSERT INTO rules(text, source, evidence_n, confidence) VALUES (%s, 'claude', %s, %s)",
                 (str(r["text"]).strip(), len(data), conf))
    return len(rules[:6])
