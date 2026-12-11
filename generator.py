import json
import os
import difflib
import re
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor

import analyzer
import brain
import db
import guia
import insights
import predictor

GEN_MODEL = os.environ.get("GEN_MODEL", "claude-sonnet-5-5")

GEN_SYSTEM = """Eres guionista de series de vídeos cortos verticales para TikTok que buscan ser virales.
Escribes en español, con voz natural, sin relleno: cada línea avanza la lección o la tensión.
Formato del guion: una línea por frase, «L01 Personaje: texto», siguiendo la numeración L01, L02…
Responde SOLO con un JSON válido:
{"variants":[{"title":"Día X · «título»","script":"L01 Narradora: …\\nL02 Mateo: …","closing":["etiqueta 1 del dilema","etiqueta 2 del dilema"],"conflicto":"el conflicto central de esta variante en una frase","why":"una frase con el ángulo de esta variante"}]}
El campo script solo lleva las líneas L; el dilema final va en closing (dos etiquetas cortas)."""


def _fmt_metrics(m):
    parts = []
    for key, label in (("views", "vistas"), ("ret14", "ret.14s"), ("ret27", "ret.27s"), ("full_watch_pct", "completo")):
        if m.get(key) is not None:
            parts.append(f"{label} {m[key]:.0f}" + ("%" if key != "views" else ""))
    return ", ".join(parts) or "sin analíticas"


HOOK_RULE = ("GANCHO (lo más importante del vídeo): el segundo 0 arranca DENTRO de una situación física con urgencia (algo se cae, se moja, se acaba, "
             "alguien frena, alguien está a punto de ver algo), en una frase corta de 12 palabras como máximo, y L02 dice qué está en juego. "
             "Puede abrir Mateo o la narradora: copia cómo abren los ganchos reales que mejor retuvieron (abajo), no su contenido. Nunca abras describiendo el lugar. "
             "Después del gancho, diálogo rápido en ping-pong entre los personajes: la narradora no pasa del 40 % de las líneas ni encadena dos líneas largas.")


def hook_bank():
    """Primeras líneas de los vídeos publicados, ordenadas por la retención real a los 5 s (o por vistas si no hay curva)."""
    items = []
    for r_ in insights.rows():
        lines = [l.strip() for l in (r_.get("script") or "").splitlines() if l.strip()][:2]
        if not lines:
            continue
        r3, r5 = insights.ret_at(r_.get("retention"), 3), insights.ret_at(r_.get("retention"), 5)
        items.append({"hook": " / ".join(lines), "r3": r3, "r5": r5, "views": r_["m"].get("views"), "title": r_["title"]})
    with_ret = [i for i in items if i["r5"] is not None]
    if len(with_ret) >= 3:
        ranked, by = sorted(with_ret, key=lambda i: -i["r5"]), "retención a los 5 s"
    else:
        ranked, by = sorted([i for i in items if i["views"]], key=lambda i: -i["views"]), "vistas"
    if len(ranked) < 2:
        return []
    def fmt(i):
        m = ", ".join(x for x in (f"3 s {i['r3']:.0f} %" if i["r3"] is not None else "", f"5 s {i['r5']:.0f} %" if i["r5"] is not None else "",
                                  f"{i['views']:.0f} vistas" if i["views"] else "") if x)
        return f"- [{m}] {i['hook']}"
    top, low = ranked[:5], ranked[-3:] if len(ranked) >= 6 else []
    out = f"GANCHOS REALES DE TUS VÍDEOS, ordenados por {by}.\nLOS MEJORES (imita su estructura: quién habla primero, tipo de frase, longitud):\n" + "\n".join(fmt(i) for i in top)
    if low:
        out += "\nLOS PEORES (no abras así):\n" + "\n".join(fmt(i) for i in low)
    return [out]


def knowledge_parts():
    """Lo que el scanner ha aprendido (reglas, estudio de los vídeos y de la cuenta), como bloques de texto."""
    parts = []
    rules = db.query("""SELECT text, confidence, evidence_n FROM rules WHERE active
                        ORDER BY (source = 'manual') DESC, evidence_n DESC LIMIT 14""")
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
    return parts


def build_prompt(series_id, idea, n, st, dia=None):
    serie = db.query("SELECT name, bible FROM series WHERE id = %s", (series_id,), one=True)
    data = [r for r in insights.rows() if r["series_id"] == series_id]
    ranked = insights.best_worst(data)
    scope = "de la serie"
    if len([r for r in ranked if (r.get("script") or "").strip()]) < 2:
        pool = [r for r in insights.rows() if (r.get("script") or "").strip()]
        if len(pool) > len(ranked):
            ranked, scope = insights.best_worst(pool), "de la cuenta"
    guide_mode = False
    lo, hi = st["duration_min"], st["duration_max"]
    gtxt = (serie_g := db.query("SELECT guide FROM series WHERE id = %s", (series_id,), one=True)["guide"]).strip()
    gp = guia.parts(series_id) if gtxt else {"reglas": "", "prohibido": "", "historia": ""}
    grules = gp["reglas"]
    if grules:
        m = re.search(r"dura[^\n]*?(\d{2})\s*(?:a|–|-)\s*(\d{2})\s*s\b", grules)
        if m and max(lo, int(m.group(1))) <= min(hi, int(m.group(2))):
            lo, hi = max(lo, int(m.group(1))), min(hi, int(m.group(2)))
    cierre = st.get("cierre") or "dilema"
    CIERRES = {"dilema": "cierre con dilema sin respuesta correcta.",
               "pregunta": "CIERRE SIN VOTACIÓN: la última línea es una pregunta abierta que invite a comentar (que se entienda sola); el campo closing va vacío: [].",
               "seco": "CORTE EN SECO (obligatorio): el vídeo se corta en el punto de máxima tensión, a mitad de una acción o de una frase, sin resolver nada; "
                       "la última línea es corta y queda abierta (puede acabar en «…»). Sin pregunta, sin despedida, sin «continuará» y sin resumen. El campo closing va vacío: [].",
               "nada": "CIERRE SIN PREGUNTA NI VOTACIÓN: el vídeo termina con un remate redondo (emoción o giro final); el campo closing va vacío: []."}
    head = ([f"SERIE: {serie['name']}",
             f"BIBLIA DE LA SERIE:\n{serie['bible'].strip() or '(sin definir: respeta el estilo de los episodios anteriores)'}"]
            if not st.get("suelto") else
            ["VÍDEO SUELTO: no pertenece a ninguna serie. Es una historia completa y cerrada que se entiende sola, sin «Día N» ni continuará. "
             "Personajes, lugar y tema LIBRES: inventa los que mejor sirvan a la idea (no uses a Mateo ni a personajes de las series salvo que la idea lo pida). "
             "Título sin número de día."])
    parts = [
        *head,
        "CHECKLIST:\n" + "\n".join(f"- {l}" for l in str(st["checklist"]).splitlines() if l.strip()),
    ]
    parts.extend(knowledge_parts())
    parts.extend(edit_parts(series_id))
    parts.append(HOOK_RULE)
    parts.extend(hook_bank())
    for fn in (brain.autopsy_parts, brain.piece_bank, brain.frame_parts, lambda: brain.fatigue_parts(series_id)):
        try:
            parts.extend(fn())
        except Exception:
            pass
    if st.get("exp"):
        parts.append(brain.experiment_part(st["exp"], st["exp_arm"]))
    wps = analyzer.WPS_DEFAULT
    parts.append(f"OBJETIVO: el vídeo debe durar MÍNIMO {lo} s y MÁXIMO {hi} s, sin excepciones (se calcula a {wps} palabras por segundo: "
                 f"suma de TODAS las líneas L entre {int(lo * wps + .999)} y {int(hi * wps)} palabras; cuéntalas antes de responder), giro emocional antes del segundo {st['reveal_max_s']}, lección de {st['lesson_max_s']} s como máximo, "
                 + CIERRES.get(cierre, CIERRES["dilema"]))
    if data:
        parts.append("EPISODIOS ANTERIORES (no repitas ideas, escenas ni frases):\n" +
                     "\n".join(f"- {r['title']}" for r in data[:12]))
    for tag, r in [(f"MEJOR EPISODIO {scope.upper()} (imita su estructura, no su contenido)", ranked[0] if ranked else None),
                   (f"SEGUNDO MEJOR {scope.upper()}", ranked[1] if len(ranked) > 1 else None),
                   (f"PEOR EPISODIO {scope.upper()} (evita sus fallos)", ranked[-1] if len(ranked) > 2 else None)]:
        if r:
            lessons = "\n".join(f"  · {x}" for x in ((r.get("study") or {}).get("aprendizaje") or []))
            parts.append(f"{tag}: {r['title']} — {_fmt_metrics(r['m'])}\n{r['script']}" + (f"\nLO QUE APRENDIMOS DE ÉL:\n{lessons}" if lessons else ""))
    sample = next((r for r in data if r["script"].strip()), None)
    if not ranked and sample:
        parts.append("EJEMPLO DE FORMATO:\n" + sample["script"])
    if grules:
        parts.append("REGLAS FIJAS DE LA GUÍA DE ESTA SERIE (mandan sobre el checklist general si chocan; el esqueleto de líneas, quién habla en cada una y el ritmo son obligatorios):\n" + grules)
    if gp["historia"]:
        parts.append("LA HISTORIA DE LA SERIE (de qué va, su arco y su ritmo; cada episodio tiene que encajar en el punto del arco que le toca):\n" + gp["historia"])
    if gp["prohibido"]:
        parts.append("PROHIBIDO (ni una sola vez, ni insinuado, ni dicho de otra manera):\n" + gp["prohibido"])
    if dia and gtxt:
        ctxg = guia.day_context(gtxt, dia)
        if ctxg:
            guide_mode = True
            if "corte en seco" in _norm(ctxg.split("Dilema:")[1][:80] if "Dilema:" in ctxg else ""):
                parts.append(creator_patron())
            parts.append(f"En el campo title usa «{ctxg.split()[0]} {dia} · título», sin «de N».")
            parts.append(f"GUÍA DE LA SERIE (ya corregida). El día {dia} está YA DECIDIDO y es LEY: misma historia, mismo lugar, mismo truco, mismas palabras escritas, "
                         "mismos personajes y exactamente el mismo dilema (las dos opciones del cierre = las de la guía). Solo eliges CÓMO se cuenta: gancho, orden, gags y frases. "
                         "PROHIBIDO: inventar hechos importantes que no estén en la guía (secretos, motivos, promesas, emociones nuevas), revelar o adelantar lo de los días siguientes "
                         f"(el destinatario o el contenido de la carta, si papá vendrá…) y contradecir lo ya publicado:\n{ctxg}")
    if dia and _winners(series_id, dia):
        parts.append(_winners(series_id, dia))
    if dia:
        recent = sorted((r for r in data if r["script"].strip() and r.get("published_at")), key=lambda r: r["published_at"])[-2:]
        parts.append(f"ESTE ES EL EPISODIO Nº {dia} de la serie (Día/Parte {dia}): continúa la historia desde donde acabó el anterior, con los mismos personajes y tono, "
                     "sin repetir escenas, y deja claro el avance respecto al episodio anterior.")
        if recent:
            parts.append("ÚLTIMOS EPISODIOS PUBLICADOS (para dar continuidad; el final del último es tu punto de partida):\n" +
                         "\n\n".join(f"{r['title']}\n{r['script']}" for r in recent))
    parts.append(f"IDEA PARA ESTE EPISODIO: {idea.strip() or 'propón tú una idea nueva y original'}")
    if guide_mode:
        parts.append(f"Escribe {n} variantes del MISMO día de la guía: misma historia y mismo dilema; solo cambia la ejecución (primera línea, orden, gags, frases). "
                     "En «conflicto» escribe el ángulo de ejecución de cada una. Antes de responder comprueba: ¿la palabra para compartir suena en los primeros 5 s?, "
                     "¿el fotograma 0 enseña lo que dice la guía?, ¿el problema se dice antes del segundo 2?, ¿no he revelado nada de días siguientes?, ¿el cierre son las dos opciones de la guía?")
    else:
        parts.append(f"Escribe {n} variantes con un CONFLICTO CENTRAL DISTINTO cada una: otra situación, otro giro y otro dilema, no la misma historia contada de otra manera. "
                     "Rellena el campo «conflicto» de cada variante y comprueba que no haya dos iguales.")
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
               "ok": st["duration_min"] <= feats["duration_s"] <= st["duration_max"],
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
    if lines:
        raw = [l.strip() for l in str(script).splitlines() if l.strip()]
        m1 = re.match(r"^L\d+\s+([^:]{1,40}):\s*(.*)$", raw[0]) if raw else None
        has_narr = any(re.match(r"^L\d+\s+Narrador", l) for l in raw)
        if m1:
            nw = len(m1.group(2).split())
            checks.insert(1, {"label": "Gancho en L01: frase corta (14 palabras máx.)", "ok": nw <= 14,
                              "value": f"{m1.group(1).strip()}, {nw} palabras"})
            if has_narr:
                share = sum(1 for l in raw if re.match(r"^L\d+\s+Narrador", l)) / len(raw)
                checks.insert(2, {"label": "Diálogo: la narradora no pasa del 45 % de las líneas", "ok": share <= 0.45, "value": f"{share * 100:.0f} %"})
    cierre = st.get("cierre") or "dilema"
    if cierre != "dilema":
        checks = [c for c in checks if c["label"] != "Cierra con dilema"]
        last = re.sub(r"^L\d+\s+[^:]{1,40}:\s*", "", str(script).strip().splitlines()[-1]) if lines else ""
        if cierre == "pregunta" and lines:
            checks.append({"label": "Cierra con pregunta para comentarios", "ok": "?" in last, "value": ""})
        if cierre == "seco" and lines:
            raw_ = [l.strip() for l in str(script).splitlines() if l.strip()]
            run = best = 0
            for l in raw_:
                run = run + 1 if re.match(r"^L\d+\s+Narrador", l) else 0
                best = max(best, run)
            checks.append({"label": "Diálogo: la narradora no encadena más de 2 líneas", "ok": best <= 2, "value": f"máx. {best} seguidas"})
            for c_ in checks:
                if c_["label"].startswith("Abre un misterio"):
                    c_["label"] = "Abre un misterio (queda abierto para la parte siguiente)"
            nw = len(last.split())
            checks.append({"label": "Corte en seco: última línea corta, abierta y sin pregunta", "ok": "?" not in last and nw <= 12 and "continuar" not in last.lower(),
                           "value": f"{nw} palabras"})
    score = round(100 * sum(c["ok"] for c in checks) / len(checks))
    return {"features": feats, "checks": checks, "score": score, "note": note}


REPAIR_ROUNDS = int(os.environ.get("GEN_REPAIR_ROUNDS", "3"))
BUDGET_S = int(os.environ.get("GEN_BUDGET_S", "300"))

REVIEW_SYSTEM = """Eres el editor de guiones de una serie de vídeos cortos virales de TikTok. Recibes un guion, los puntos del checklist que NO cumple (con su valor actual y el objetivo) y los conflictos de las otras variantes. Reescribe el guion para que cumpla TODO el checklist y quede sólido, cambiando lo mínimo: mismos personajes, voz y conflicto central.
Reglas de edición: 0) la duración es OBLIGATORIA: mínimo y máximo exactos indicados en «objetivo»; cuenta las palabras de todas las líneas y ajusta hasta quedar dentro (si falta, añade tensión útil, no relleno; si sobra, recorta); 1) giro emocional antes del segundo indicado: quita o junta las líneas previas, nada de preámbulo; 2) lección corta, sin repetir la misma idea en varias líneas; 3) cero relleno: cada línea avanza la lección o la tensión; 4) el dilema final no debe estar resuelto por la lección: las dos etiquetas son opciones defendibles, sin respuesta correcta; 5) GANCHO: L01 arranca dentro de una situación física con urgencia, en 12 palabras como máximo (puede decirla Mateo o la narradora), y L02 dice qué está en juego; nunca abras describiendo el lugar; después, diálogo rápido en ping-pong y la narradora por debajo del 40 % de las líneas; 6) el conflicto central debe ser distinto al de las otras variantes. Mantén el formato «L01 Personaje: texto» con numeración continua.
Responde SOLO con un JSON: {"title":"...","script":"L01 ...","closing":["etiqueta 1","etiqueta 2"],"cambios":["qué cambiaste y por qué, breve"],"problemas_restantes":["lo que aún no puedes resolver sin cambiar la historia, o []"]}"""


GUIDE_REVIEW = """
MODO GUÍA (manda sobre la regla 6): el día está decidido por la guía que recibes en «guia». NO cambies la historia ni el dilema ni inventes hechos nuevos, y NO obedezcas «giro antes del segundo» ni «lección máxima» del checklist general si chocan con las reglas fijas de la guía (el grito de revelación va donde ellas dicen): arregla solo las violaciones y el checklist, con los mismos personajes. Las etiquetas de cierre deben ser exactamente las opciones del dilema de la guía. No reveles nada de los días siguientes."""

_AUD_END = ' IMPORTANTE: todo lo que dice la ficha del día (incluidos sus campos Chispa, Qué pasa y Engancha) y todo lo que ya pasó en los días anteriores está PERMITIDO y nunca es violación, aunque se parezca a algo de la lista. Los gestos pequeños de actuación (abrazar la hoja, mirar, sonreír, un gag) y las frases que solo dan color tampoco son violación. Señala solo fallos GRANDES y seguros: como máximo los 3 más graves. Devuelve SOLO un JSON {"violaciones":["..."]}: lista vacía si todo está bien; cada violación, una frase concreta con la línea (L..). No juzgues estilo ni duración y no inventes violaciones: si dudas, no la pongas.'
AUDITS = {
    "Episodio": "Eres el auditor del EPISODIO. Recibes el guion de un día y la ficha de ese día en la guía. Comprueba SOLO que el guion cuenta ESA historia: mismo lugar, mismo truco, lo que escribe Mateo, los mismos personajes y la misma situación, y que no resuelve lo que la ficha deja abierto." + _AUD_END,
    "Regla": "Eres el auditor de REGLAS. Recibes el guion y las reglas fijas de la serie. Comprueba SOLO que el guion cumple cada regla aplicable (esqueleto y quién habla en cada línea, fotograma 0, problema dicho antes del segundo 2, grito de revelación entre el 55 y el 62 % del vídeo, edad y papel de cada personaje, quién narra)." + _AUD_END,
    "Prohibido": "Eres el auditor de PROHIBIDO. Recibes el guion, la lista de lo prohibido y los días siguientes. Comprueba SOLO que el guion no hace, dice ni insinúa nada de la lista, y que no REVELA ni adelanta nada de los días siguientes." + _AUD_END,
    "Ritmo": "Eres el auditor de RITMO de una novela por partes. Recibes el guion y el patrón que debe cumplir. Comprueba SOLO: (1) L01 es una acción o un golpe concreto, no una descripción; (2) en L01-L02 queda dicho qué está en juego con algo concreto (cifra, plazo, prohibición o amenaza); (3) pasa algo nuevo (otro lugar, otro hecho) al menos cada 12 s y no hay ninguna escena de preparación; (4) hay un premio emocional hacia la mitad; (5) en el último cuarto se planta un segundo misterio antes del corte. Aquí la ficha NO es excusa: si el guion incumple el patrón porque la ficha es antigua, señálalo igual y añade «(rehaz la ficha en Guía)». No exijas segundos exactos (margen de ±8 s) ni que cada punto sea perfecto: si el guion cumple razonablemente los cinco puntos, devuelve la lista vacía. Señala solo incumplimientos claros, como máximo 2. Devuelve SOLO un JSON {\"violaciones\":[\"...\"]} (lista vacía si cumple).",
    "Historia": "Eres el auditor de HISTORIA. Recibes el guion, de qué va la serie y su arco, los días anteriores y los siguientes. Comprueba SOLO que el guion encaja en el punto del arco que le toca, que es coherente con los días anteriores y que no INVENTA hechos importantes (secretos, motivos, promesas, emociones nuevas grandes) que no estén en la guía." + _AUD_END,
}


def creator_patron():
    import creator
    return creator.PATRON


def _norm(s):
    return "".join(c for c in unicodedata.normalize("NFD", str(s).lower()) if unicodedata.category(c) != "Mn")


def _guide_ctx(series_id, dia):
    """Día de la guía que se está escribiendo (campos, reglas, días vecinos) o None si no hay guía/día."""
    if not dia:
        return None
    g = (db.query("SELECT guide FROM series WHERE id = %s", (series_id,), one=True) or {}).get("guide", "").strip()
    if not g:
        return None
    pre, days = guia.split_days(g)
    gp = guia.parts(series_id)
    cur = next((d for d in days if d["dia"] == dia), None)
    if not cur:
        return None
    parsed = next((p for p in guia.parse(g)[1] if p["dia"] == dia), {"campos": []})
    return {"dia": dia, "texto": cur["texto"], "campos": {k.strip().lower(): v for k, v in parsed["campos"]}, "reglas": gp["reglas"],
            "prohibido": gp["prohibido"], "historia": gp["historia"], "votos": _winners(series_id, dia),
            "drama": "corte en seco" in _norm(next((v for k, v in parsed["campos"] if k.strip().lower() == "dilema"), "")),
            "previos": [d["texto"][:1200] for d in days if dia - 2 <= d["dia"] < dia],
            "siguientes": [d["texto"][:700] for d in days if dia < d["dia"] <= dia + 3]}


def _code_issues(v, gc):
    camp, issues = gc["campos"], []
    closing = [str(c).strip() for c in (v.get("closing") or []) if str(c).strip()]
    dil = camp.get("dilema", "")
    if _norm(dil).startswith("sin votacion"):
        if closing:
            issues.append("Este día es sin votación: el cierre no lleva dilema")
    else:
        opts = [o.strip() for o in re.split(r"\s*/\s*", re.sub(r"\s*\((?:[^()]*)\)\s*$", "", dil)) if o.strip()]
        if len(opts) == 2 and [_norm(c) for c in closing] != [_norm(o) for o in opts]:
            issues.append(f"El cierre debe ser exactamente las dos opciones de la guía: «{opts[0]}» / «{opts[1]}»")
    for c in closing:
        if len(c) > 25:
            issues.append(f"La opción «{c}» pasa de 25 caracteres")
    body = " ".join(re.sub(r"^L\d+\s+[^:]{1,40}:\s*", "", l.strip()) for l in v["script"].splitlines() if l.strip())
    m = re.search(r"«([^»]+)»", camp.get("palabra para compartir", ""))
    if m:
        head = " ".join(re.sub(r"^L\d+\s+[^:]{1,40}:\s*", "", l.strip()) for l in [x for x in v["script"].splitlines() if x.strip()][:2])
        if _norm(m.group(1).strip("¡!¿?")) not in _norm(head):
            issues.append(f"La palabra para compartir «{m.group(1)}» debe sonar en L01 o L02, justo después del gancho")
    esc = re.sub(r"\(.*?\)", "", camp.get("escribe", "")).strip(" .…")
    if len(esc) >= 3 and _norm(esc) not in _norm(body):
        issues.append(f"Tiene que aparecer lo que escribe Mateo: «{esc}»")
    for w in ("mañana", "repetir", "sígueme", "sigueme"):
        if re.search(rf"\b{w}\b", _norm(body)) or re.search(rf"\b{w}\b", body.lower()):
            issues.append(f"Palabra prohibida: «{w}»")
            break
    return issues


def _audit_one(kind, v, gc):
    base = {"guion": v["script"], "cierre": v.get("closing")}
    ctx = {"Episodio": {"ficha_del_dia": gc["texto"]},
           "Regla": {"reglas_fijas": gc["reglas"][:7000], "ficha_del_dia_PERMITIDO": gc["texto"]},
           "Prohibido": {"lo_prohibido": gc["prohibido"], "dias_siguientes": gc["siguientes"],
                         "ficha_del_dia_PERMITIDO": gc["texto"], "dias_anteriores_YA_PUBLICO": gc["previos"]},
           "Ritmo": {"patron": creator_patron(), "ficha_del_dia": gc["texto"]},
           "Historia": {"de_que_va_la_serie": gc["historia"], "votaciones_ya_decididas": gc.get("votos") or "(sin datos)", "dias_anteriores": gc["previos"], "dias_siguientes": gc["siguientes"],
                        "ficha_del_dia": gc["texto"]}}[kind]
    res = analyzer._ask(AUDITS[kind], json.dumps({**base, **ctx}, ensure_ascii=False), max_tokens=1200, model=GEN_MODEL, extra=guia.NO_THINK)
    return [f"{kind}: {str(x)[:220]}" for x in (res.get("violaciones") or []) if str(x).strip()][:3]


def _audit(v, gc):
    """Consulta cada parte de la serie por separado (una llamada corta por parte, en paralelo)."""
    kinds = [k for k in AUDITS if k == "Episodio" or (k == "Ritmo" and gc.get("drama")) or (k == "Regla" and gc["reglas"]) or (k == "Prohibido" and gc["prohibido"]) or (k == "Historia" and gc["historia"])]
    out, errs = [], []
    with ThreadPoolExecutor(max_workers=len(kinds)) as pool:
        futs = {k: pool.submit(_audit_one, k, v, gc) for k in kinds}
    for k, f in futs.items():
        try:
            out += f.result()
        except Exception as exc:
            errs.append(f"{k}: {str(exc)[:60]}")
    return out, errs


def _score(v, st, gc):
    """Nota del checklist general + comprobaciones contra la guía del día (por código y por un auditor aparte)."""
    sc = score_variant(v["script"], st)
    if gc:
        sc["checks"] = [c for c in sc["checks"] if not c["label"].startswith(("Giro antes", "Lección de"))]
        if _norm(gc["campos"].get("dilema", "")).startswith("sin votacion"):
            sc["checks"] = [c for c in sc["checks"] if not c["label"].startswith("Cierra con dilema")]
        issues = _code_issues(v, gc)
        found, errs = _audit(v, gc)
        issues += found
        if errs:
            sc["note"] = "No se pudo auditar: " + "; ".join(errs)[:160]
        sc["checks"] += [{"label": "🗺 " + i, "ok": False, "value": "incumple"} for i in issues] or [{"label": "🗺 Cumple la guía del día", "ok": True, "value": ""}]
        sc["score"] = round(100 * sum(c["ok"] for c in sc["checks"]) / len(sc["checks"]))
    return sc


def _winners(series_id, dia):
    """Votaciones ya decididas: texto para el prompt (la del día anterior manda en el arranque)."""
    w = (db.query("SELECT guide_winners FROM series WHERE id = %s", (series_id,), one=True) or {}).get("guide_winners") or {}
    past = sorted(((int(k), v) for k, v in w.items() if str(k).isdigit() and int(k) < dia and str(v).strip()), key=lambda x: x[0])
    if not past:
        return ""
    out = "VOTACIONES YA DECIDIDAS POR EL PÚBLICO (son hechos de la historia):\n" + "\n".join(f"- Día {d}: ganó «{v}»" for d, v in past)
    last = dict(past).get(dia - 1)
    if last:
        out += (f"\nEN EL DÍA {dia - 1} GANÓ «{last}»: este episodio arranca por ESA rama del campo «Engancha con el día siguiente» del día anterior; "
                "la otra rama no ocurrió y no se menciona.")
    return out


EDIT_SYSTEM = """Un creador de vídeos cortos ha retocado a mano un guion que le escribió la IA. Recibes las líneas que cambió (antes → después).
Saca de 1 a 4 lecciones sobre SU GUSTO que sirvan para escribir mejor los próximos guiones (qué quita, qué añade, cómo prefiere las frases, el dilema, el ritmo).
Cada lección: UNA frase corta (máximo 25 palabras), accionable y general, no una descripción del cambio concreto. Si los cambios son triviales, devuelve lista vacía.
Responde SOLO con un JSON {"lecciones":["..."]}"""


def _lines(script):
    return [re.sub(r"\s+", " ", l).strip() for l in str(script).splitlines() if l.strip()]


def diff_changes(original, final):
    """Líneas que el creador cambió: [{antes, despues}] (antes vacío = añadida; después vacío = quitada)."""
    a, b = _lines(original), _lines(final)
    out = []
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if tag != "equal":
            out.append({"antes": "\n".join(a[i1:i2]), "despues": "\n".join(b[j1:j2])})
    return out[:30]


def save_edit(series_id, generation_id, dia, original, final, kind="guion"):
    changes = diff_changes(original, final)
    lessons = []
    if changes:
        try:
            res = analyzer._ask(EDIT_SYSTEM, json.dumps({"que_es": "el guion" if kind == "guion" else "el texto de publicación (título, hashtags, encuesta y comentario fijo)",
                                                            "cambios": changes}, ensure_ascii=False), max_tokens=900, model=GEN_MODEL, extra=guia.NO_THINK)
            lessons = [str(x)[:420] for x in (res.get("lecciones") or []) if str(x).strip()][:4]
        except Exception:
            lessons = []
    db.query("INSERT INTO script_edits(series_id, generation_id, dia, original, final, changes, lessons, kind) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
             (series_id, generation_id, dia, original, final, db.json_(changes), db.json_(lessons), kind))
    return changes, lessons


def edit_parts(series_id):
    """Lo aprendido de los guiones que el creador retocó (lecciones + últimos cambios literales)."""
    rows = db.query("""SELECT dia, changes, lessons FROM script_edits WHERE kind = 'guion' AND jsonb_array_length(changes) > 0
                       ORDER BY (series_id = %s) DESC, created_at DESC LIMIT 8""", (series_id,))
    if not rows:
        return []
    lessons = []
    for r_ in rows:
        for l in r_["lessons"] or []:
            if l not in lessons:
                lessons.append(l)
    out = "CÓMO RETOCA EL CREADOR LOS GUIONES QUE LE DAS (escribe ya así para que no tenga que cambiarlos):\n"
    out += "\n".join(f"- {l}" for l in lessons[:12])
    ex = [c for r_ in rows[:3] for c in (r_["changes"] or [])][:8]
    if ex:
        out += "\nÚLTIMOS CAMBIOS LITERALES (antes → después):\n" + "\n".join(
            f"· {c['antes'] or '(nada)'}\n  → {c['despues'] or '(la quitó)'}" for c in ex)
    return [out]


def _words(script):
    return {w for w in re.findall(r"\w+", script.lower()) if len(w) > 3}


def _similar(a, b):
    wa, wb = _words(a), _words(b)
    return len(wa & wb) / max(1, len(wa | wb))


def _failing(sc):
    return [f"{c['label']} (ahora: {c['value'] or 'no cumple'})" for c in sc["checks"] if not c["ok"]]


def _review(v, sc, others, st, repeated, gc=None):
    f, ai = sc["features"], (sc["features"].get("ai") or {})
    t = f.get("timing") or {}
    payload = {"titulo": v["title"], "guion": v["script"], "cierre": v.get("closing"),
               "checklist_que_falla": _failing(sc) or "ninguno (haz solo la revisión de relleno, dilema y gancho)",
               "objetivo": {"duracion_s": [st["duration_min"], st["duration_max"]], "palabras_totales_objetivo": [int(st["duration_min"] * analyzer.WPS_DEFAULT + .999), int(st["duration_max"] * analyzer.WPS_DEFAULT)],
                            "palabras_actuales": f.get("n_words"), "giro_antes_del_s": st["reveal_max_s"], "leccion_max_s": st["lesson_max_s"]},
               "situacion_actual": {"duracion_s": f.get("duration_s"), "giro_en_s": t.get("reveal_t"), "linea_del_giro": ai.get("reveal_line"),
                                    "leccion_s": t.get("lesson_s"), "lineas_leccion": ai.get("lesson_lines"), "linea_dilema": ai.get("dilema_line")},
               "conflictos_de_otras_variantes": others,
               "OBLIGATORIO": "esta variante repite la historia de otra: cambia su conflicto central" if repeated else None}
    if (st.get("cierre") or "dilema") != "dilema":
        payload["CIERRE"] = {"pregunta": "sin votación: la última línea es una pregunta abierta para comentarios; closing = []",
                             "seco": "CORTE EN SECO: la última línea se corta en plena tensión, a mitad de acción o de frase, 12 palabras máx., sin pregunta ni «continuará»; el misterio NO se resuelve en esta parte (es correcto, no lo señales como problema); closing = []",
                             "nada": "sin pregunta ni votación: remate redondo; closing = []"}[st["cierre"]] + " (ignora la regla 4 del dilema)"
    if st.get("exp"):
        payload["EXPERIMENTO_OBLIGATORIO"] = st["exp"][st["exp_arm"]]
    if st.get("suelto"):
        payload["VIDEO_SUELTO"] = "historia completa y cerrada, sin serie ni «Día N»"
    if gc:
        payload["guia"] = {"votaciones": gc.get("votos") or None, "dia": gc["texto"], "reglas_fijas": gc["reglas"][:6000], "dias_siguientes_NO_adelantar": gc["siguientes"]}
    return analyzer._ask(REVIEW_SYSTEM + (GUIDE_REVIEW if gc else ""), json.dumps(payload, ensure_ascii=False, default=str), max_tokens=4000, model=GEN_MODEL, extra=guia.NO_THINK)


def _refine(v, others, st, deadline, repeated=False, gc=None):
    """Pasada de editor + reescrituras hasta cumplir el checklist (o agotar rondas/tiempo). Nunca empeora la nota."""
    cur = {**v, **_score(v, st, gc)}
    notes, rounds, open_issues = [], 0, []
    for rnd in range(max(1, REPAIR_ROUNDS)):
        if rnd > 0 and not _failing(cur):
            break
        if time.time() > deadline:
            open_issues.append("se acabó el tiempo antes de terminar de revisar")
            break
        try:
            res = _review(cur, cur, others, st, repeated and rnd == 0, gc)
        except Exception as exc:
            open_issues.append(f"no se pudo revisar: {str(exc)[:80]}")
            break
        rounds += 1
        script = str(res.get("script") or "").strip()
        if not analyzer.parse_script(script):
            continue
        cand = {**cur, "script": script, "title": str(res.get("title") or cur["title"]),
                "closing": [] if (st.get("cierre") or "dilema") != "dilema" else [str(c) for c in (res.get("closing") or cur.get("closing") or [])][:2]}
        cand.update(_score(cand, st, gc))
        notes += [str(x) for x in res.get("cambios") or []][:4]
        open_issues = [str(x) for x in res.get("problemas_restantes") or [] if str(x).strip()]
        if cand["score"] >= cur["score"]:
            cur = cand
        else:
            notes.append("una reescritura empeoraba el checklist y se descartó")
    left = _failing(cur)
    cur.update(revisiones=rounds, cambios=notes[:8], pendiente=(left + open_issues)[:5])
    return cur


def generate(series_id, idea, n, st, dia=None):
    started = time.time()
    gc = _guide_ctx(series_id, dia)
    if gc:
        n = min(n, 2)
        if _norm(gc["campos"].get("dilema", "")).startswith("sin votacion"):
            st = {**st, "cierre": "seco" if "corte en seco" in _norm(gc["campos"]["dilema"]) else "nada"}
        m = re.search(r"dura[^\n]*?(\d{2})\s*(?:a|–|-)\s*(\d{2})\s*s\b", gc["reglas"])
        if m and max(st["duration_min"], int(m.group(1))) <= min(st["duration_max"], int(m.group(2))):
            st = {**st, "duration_min": max(st["duration_min"], int(m.group(1))), "duration_max": min(st["duration_max"], int(m.group(2)))}
    raw = analyzer._ask(GEN_SYSTEM, build_prompt(series_id, idea, n, st, dia), max_tokens=7000, model=GEN_MODEL, extra=guia.NO_THINK)
    variants = [v for v in raw.get("variants") or [] if isinstance(v, dict) and str(v.get("script", "")).strip()]
    if not variants:
        raise ValueError("Claude no devolvió ninguna variante")
    variants = variants[:max(1, n)]
    for v in variants:
        v["script"] = str(v["script"]).strip()
        v["closing"] = [] if (st.get("cierre") or "dilema") != "dilema" else [str(c) for c in (v.get("closing") or [])][:2]
    repeated = [False] * len(variants) if gc else [any(_similar(v["script"], variants[j]["script"]) > 0.5 for j in range(i)) for i, v in enumerate(variants)]
    conflicts = [] if gc else [str(v.get("conflicto") or v.get("why") or "")[:160] for v in variants]
    deadline = started + BUDGET_S
    with ThreadPoolExecutor(max_workers=max(1, len(variants))) as pool:
        refined = list(pool.map(lambda a: _refine(a[1], [c for k, c in enumerate(conflicts) if k != a[0]], st, deadline, repeated[a[0]], gc), enumerate(variants)))
    examples = brain.title_examples()

    def kit(v):
        try:
            return brain.make_kit(v, dia, series_id=series_id, label=(gc["texto"].split()[0] if gc and gc["texto"].split()[0] in ("Parte", "Episodio", "Capítulo") else "Día"), sin_encuesta=(st.get("cierre") or "dilema") != "dilema" or not v.get("closing"), examples=examples)
        except Exception as exc:
            return {"error": str(exc)[:120]}
    with ThreadPoolExecutor(max_workers=max(1, len(refined))) as pool:
        for v, k in zip(refined, pool.map(kit, refined)):
            v["kit"] = k
    models = {t: predictor.train(t) for t in predictor.TARGETS}
    out = []
    for v in refined:
        v["pred"] = {t: predictor.predict(m, v["features"]) for t, m in models.items()}
        out.append({**v, "title": str(v.get("title") or "Sin título"), "why": str(v.get("why") or ""), "conflicto": str(v.get("conflicto") or "")})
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
