"""Guía de una serie: se pega entera, la IA corrige cada día con lo aprendido y se guarda por serie."""
import hashlib
import re
import threading
import time

import analyzer
import db
import generator
import insights

STALE_S = 240
BATCH_CHARS = 5000
BATCH_DAYS = 4
NO_THINK = [{"thinking": {"type": "disabled"}}, {"output_config": {"effort": "low"}}]
SINGLE_MAX = 22000
HEAD_RE = re.compile(r"^[ \t>#*_\-–—•]*(?:d[ií]a|day|parte|episodio|cap[ií]tulo|cap|ep)\.?\s*(\d{1,3})\b", re.I | re.M)

SYSTEM = """Eres el editor jefe de una serie de vídeos cortos verticales para TikTok que buscan ser virales. Te paso la GUÍA de la serie (un bloque por día, con su historia y su dilema final) y todo lo que el scanner ha aprendido de los vídeos reales de la cuenta (qué funciona y qué no).
Tu trabajo: corregir cada día para que, al convertirlo en guion, salga SIEMPRE un vídeo bueno. Revisa cada día contra esto:
1) Gancho en el segundo 0 que duela o abra un misterio que el final resuelve.
2) Giro emocional antes del segundo 27: el día no puede necesitar preámbulo largo para llegar al giro.
3) Cabe en 62-68 segundos (unas 150-163 palabras habladas): si el día mete demasiadas escenas, personajes o ideas, recórtalo a una sola situación clara.
4) Una lección o truco concreto y corto, sin relleno.
5) El dilema final es real: dos opciones defendibles, sin respuesta correcta, que dividan al público y pidan comentar; opciones de máximo 25 caracteres cada una; el dilema no puede quedar resuelto por la propia lección.
6) Ningún dilema, escena, giro o frase repetido o muy parecido a otro día (compara con los demás días y con los episodios ya publicados).
7) Continuidad: cada día arranca de donde acabó el anterior y deja el siguiente enganchado; respeta la biblia, los personajes y el arco de la guía.
8) Aplica las reglas y estudios aprendidos: repite lo que funciona y elimina lo que falló en vídeos reales.
Cada cambio debe apoyarse en un dato real del scanner (un vídeo con su métrica, una regla o un estudio) y ese dato va en «evidencia»; si no tienes dato que lo respalde, no lo cambies. 9) Es UNA serie cerrada de N días que tiene que llegar hasta el último día: cada día añade un paso a la MISMA historia y el último la cierra. Si la guía tiene un elemento que se construye día a día (por ejemplo una carta que se escribe letra a letra y se va llenando), respeta exactamente qué existe en cada día: nunca adelantes una revelación que la guía reserva para más tarde, nunca contradigas lo anterior (si un objeto sigue en casa un día, no puede estar ya entregado al siguiente) y haz que las dos opciones de cada dilema converjan en el mismo día siguiente sin romper el arco. Ninguna opción de dilema ni ninguna línea puede violar las reglas fijas del preámbulo (por ejemplo «Santa existe siempre»).
Reglas de edición: cambia SOLO lo que falla; si un día ya está bien, devuélvelo igual (estado "bien"). No cambies el arco general ni los hechos que otros días necesitan. Mantén EXACTAMENTE el mismo formato, cabeceras, campos y orden del bloque original (si el original tiene «Día 6 — título», «Dilema: A / B», etc., el corregido también). No añadas comentarios dentro del texto del día: las notas van en su campo. Si un campo dice «FALTA» (por ejemplo «Engancha con el día siguiente»), rellénalo tú con lo que se deduce del día siguiente y de los dilemas: qué cambia en el día N+1 según la opción que gane, sin romper la historia ni destapar nada. Si el autor dejó NOTAS con fallos conocidos de la guía (dilemas repetidos, reglas que chocan, escenarios repetidos), arréglalos en los días que te toca corregir sin tocar los días ya publicados.
Responde directamente, sin deliberar largo: tu respuesta es solo el JSON. Responde SOLO con un JSON válido:
{"dias":[{"dia":6,"estado":"bien|mejorado|rehecho","nota":"una frase con el veredicto del día","cambios":["qué cambiaste y por qué, breve"],"evidencia":["dato del scanner que lo respalda: vídeo y métrica o regla, breve"],"texto":"el bloque completo del día ya corregido"}]}
Un elemento por cada día recibido, en el mismo orden y con el mismo número."""

SINGLE_SYSTEM = SYSTEM.split("Responde SOLO")[0] + """Aquí no pude separar los días: corrige la guía entera manteniendo su formato.
Responde SOLO con un JSON válido:
{"guia":"la guía entera ya corregida, mismo formato","cambios":[{"dia":6,"estado":"mejorado","nota":"veredicto del día","cambios":["qué cambiaste y por qué"]}]}"""

SUMMARY_SYSTEM = """Eres el editor jefe de una serie de vídeos virales de TikTok. Te paso la guía ya corregida (el arranque de cada día) y la lista de lo que se cambió. Responde SOLO con un JSON válido:
{"resumen":"2-3 frases con el estado de la guía y qué esperar de ella","flojos":[{"dia":6,"motivo":"por qué sigue siendo el día más arriesgado"}],"repetidos":[{"dias":[3,9],"motivo":"qué se parecen"}],"huecos":["lo que le falta al arco o al ritmo de la serie, si algo"]}
Máximo 5 días flojos. Sé concreto, sin relleno. Si no hay repetidos o huecos, listas vacías."""


# ---------- estado del trabajo ----------
def status():
    return db.get_settings().get("guia_job") or {}


def _set(**kw):
    cur = status()
    cur.update(kw, updated=time.time())
    db.save_settings({"guia_job": cur})
    return cur


def is_running():
    st = status()
    return bool(st.get("running")) and time.time() - st.get("updated", 0) < STALE_S


# ---------- partir la guía por días ----------
def split_days(text):
    """(preámbulo, [{'dia': n, 'texto': bloque}]). Los días van en orden creciente."""
    text = (text or "").replace("\r\n", "\n").strip()
    marks, last = [], 0
    for m in HEAD_RE.finditer(text):
        n = int(m.group(1))
        if n > last:
            marks.append((n, m.start()))
            last = n
    if len(marks) < 2:
        return text, []
    pre = text[:marks[0][1]].strip()
    text = _cut_notes(text)[0]
    days = []
    for i, (n, at) in enumerate(marks):
        end = marks[i + 1][1] if i + 1 < len(marks) else len(text)
        days.append({"dia": n, "texto": text[at:end].strip()})
    return pre, days


NOTES_RE = re.compile(r"^[ \t>#*_\-–—•]*(?:lo que sigue sin cuadrar|notas? del autor|pendiente de revisar)\b.*$", re.I | re.M)


def _cut_notes(text):
    m = NOTES_RE.search(text)
    return (text[:m.start()].rstrip(), text[m.start():].strip()) if m else (text, "")


FIELD_RE = re.compile(r"^\s*([A-Za-zÁÉÍÓÚÜÑáéíóúüñ¿][^:\n]{1,45}?)\s*:\s*(.*)$")
TITLE_RE = re.compile(r"^[ \t>#*_\-–—•]*(?:d[ií]a|day|parte|episodio|cap[ií]tulo|cap|ep)\.?\s*\d{1,3}\s*[—–:\-.]*\s*(.*)$", re.I)


def parse(guide):
    """Guía en trozos para mostrarla: reglas del preámbulo y, por día, título y campos «Etiqueta: valor»."""
    pre, days = split_days(guide)
    rules = [l.strip() for l in pre.splitlines() if l.strip()]
    out = []
    for d in days:
        lines = [l for l in d["texto"].splitlines() if l.strip()]
        m = TITLE_RE.match(lines[0]) if lines else None
        fields, free = [], []
        for l in lines[1:]:
            f = FIELD_RE.match(l)
            if f:
                fields.append([f.group(1).strip(), f.group(2).strip()])
            elif fields:
                fields[-1][1] += " " + l.strip()
            else:
                free.append(l.strip())
        out.append({"dia": d["dia"], "titulo": (m.group(1).strip() if m else ""), "campos": fields, "libre": free})
    return rules, out


def parts(series_id):
    """Las partes de la serie por separado: reglas, prohibido, historia (de qué va) y episodios (días de la guía)."""
    r = db.query("SELECT guide, guide_rules, guide_forbidden, guide_story FROM series WHERE id = %s", (series_id,), one=True) or {}
    pre, days = split_days(r.get("guide") or "")
    return {"reglas": (r.get("guide_rules") or "").strip() or pre.strip(), "prohibido": (r.get("guide_forbidden") or "").strip(),
            "historia": (r.get("guide_story") or "").strip(), "dias": days}


HEADS = {"reglas": re.compile(r"^\s*[=#\-\s]*REGLAS\b.*$", re.I), "prohibido": re.compile(r"^\s*[=#\-\s]*PROHIBIDO\b.*$", re.I),
         "historia": re.compile(r"^\s*[=#\-\s]*LA HISTORIA\b.*$", re.I)}


def split_parts(text):
    """Separa un texto con cabeceras «REGLAS», «PROHIBIDO» y «LA HISTORIA» en sus tres partes."""
    out, cur = {"reglas": [], "prohibido": [], "historia": []}, None
    for line in text.splitlines():
        k = next((k for k, rx in HEADS.items() if rx.match(line)), None)
        if k:
            cur = k
        elif cur:
            out[cur].append(line)
    return {k: "\n".join(v).strip() for k, v in out.items()}


def day_block(guide, dia):
    _, days = split_days(guide)
    return next((d["texto"] for d in days if d["dia"] == dia), None)


def day_context(guide, dia):
    """Texto de la guía para el generador: el día pedido, el anterior y el siguiente."""
    _, days = split_days(guide)
    if not days:
        return guide[:9000] if guide.strip() else ""
    cur = next((d for d in days if d["dia"] == dia), None)
    if not cur:
        return ""
    prev = max((d for d in days if d["dia"] < dia), key=lambda d: d["dia"], default=None)
    nxt = min((d for d in days if d["dia"] > dia), key=lambda d: d["dia"], default=None)
    out = [f"DÍA A ESCRIBIR (síguelo: su historia y su dilema salen de aquí):\n{cur['texto']}"]
    if prev:
        out.append(f"DÍA ANTERIOR (de aquí arranca; no lo repitas):\n{prev['texto'][:1800]}")
    if nxt:
        out.append(f"DÍA SIGUIENTE (déjalo enganchado, sin adelantarlo):\n{nxt['texto'][:900]}")
    return "\n\n".join(out)


# ---------- contexto de aprendizaje ----------
def _context(series_id):
    serie = db.query("SELECT name, bible FROM series WHERE id = %s", (series_id,), one=True)
    st = db.get_settings()
    eps = db.query("SELECT title FROM episodes WHERE series_id = %s ORDER BY published_at NULLS LAST, id DESC LIMIT 30", (series_id,))
    parts = [f"SERIE: {serie['name']}",
             "BIBLIA:\n" + (serie["bible"].strip() or "(sin definir)"),
             "CHECKLIST:\n" + "\n".join(f"- {l}" for l in str(st["checklist"]).splitlines() if l.strip())]
    parts += generator.knowledge_parts()
    if eps:
        parts.append("EPISODIOS YA PUBLICADOS DE LA SERIE (no repitas):\n" + "\n".join(f"- {e['title']}" for e in eps))
    parts += _data_parts(series_id)
    return "\n\n".join(parts)


def _lessons(r, n=3):
    st = r.get("study") or {}
    out = []
    if st.get("veredicto"):
        out.append(f"veredicto {st['veredicto']}")
    for key, lab in (("funciono", "funcionó"), ("fallo", "falló"), ("aprendizaje", "aprendizaje")):
        for x in (st.get(key) or [])[:n]:
            out.append(f"{lab}: {x['punto'] if isinstance(x, dict) else x}")
    return " | ".join(out)


def _data_parts(series_id):
    """Datos reales del scanner: la propia serie vídeo a vídeo y lo mejor y peor de toda la cuenta."""
    try:
        data = insights.rows()
    except Exception:
        return []
    mine = [r for r in data if r["series_id"] == series_id]
    parts = []
    if mine:
        lines = []
        for r in sorted(mine, key=lambda r: str(r.get("published_at") or r.get("created_at") or "")):
            lines.append(f"- {r['title']} — {generator._fmt_metrics(r['m'])}" + (f"\n    {_lessons(r)}" if _lessons(r) else ""))
        parts.append("DATOS REALES DE LOS VÍDEOS YA PUBLICADOS DE ESTA SERIE (métricas y lo que dijo el estudio de cada uno; apóyate en ellos):\n" + "\n".join(lines))
    ranked = insights.best_worst(data)
    if ranked:
        top, low = ranked[:4], ranked[-4:] if len(ranked) > 6 else []
        parts.append("LO MEJOR DE TODA LA CUENTA (imita su estructura):\n" + "\n".join(
            f"- {r['title']} — {generator._fmt_metrics(r['m'])}" + (f"\n    {_lessons(r, 2)}" if _lessons(r, 2) else "") for r in top))
        if low:
            parts.append("LO PEOR DE TODA LA CUENTA (evita sus fallos):\n" + "\n".join(
                f"- {r['title']} — {generator._fmt_metrics(r['m'])}" + (f"\n    {_lessons(r, 2)}" if _lessons(r, 2) else "") for r in low))
    return parts


def _batches(days):
    out, cur, size = [], [], 0
    for d in days:
        if cur and (size + len(d["texto"]) > BATCH_CHARS or len(cur) >= BATCH_DAYS):
            out.append(cur)
            cur, size = [], 0
        cur.append(d)
        size += len(d["texto"])
    if cur:
        out.append(cur)
    return out


def _tokens(chars, ndays):
    return min(14000, max(8000, int(chars / 2.0) + 600 * ndays + 2000))


def _dilema(text):
    m = re.search(r"^\s*dilema\s*:\s*(.+)$", text, re.I | re.M)
    return [o.strip() for o in m.group(1).split(" / ")] if m else []


def lint(days, published=0):
    """Fallos que se comprueban por código en la guía corregida (días como {'dia','texto'})."""
    out, seen = [], {}
    for d in days:
        opts = _dilema(d["texto"])
        if any(o.lower().startswith("sin votaci") for o in opts):
            continue
        new = d["dia"] > published
        for o in opts if new else []:
            if len(o) > 25:
                out.append(f"Día {d['dia']}: la opción «{o}» tiene {len(o)} caracteres (máximo 25).")
            if "(" in o:
                out.append(f"Día {d['dia']}: la opción «{o}» lleva texto entre paréntesis; solo debe ir la opción.")
        if len(opts) == 2:
            key = frozenset(re.sub(r"\W+", " ", o.lower()).strip() for o in opts)
            if key in seen and new:
                out.append(f"Días {seen[key]} y {d['dia']}: tienen exactamente el mismo dilema.")
            seen.setdefault(key, d["dia"])
    return out


CONSIST_SYSTEM = """Eres el editor jefe de una serie cerrada de vídeos cortos de TikTok. Te paso la guía ya corregida día a día. Haz el REPASO FINAL DE COHERENCIA de la serie completa, como un guionista que lee todos los días seguidos de principio a fin.
Busca: (1) revelaciones adelantadas o repetidas respecto al arco; (2) contradicciones entre días (un objeto que sale de casa y luego sigue ahí, algo que ya pasó y se vuelve a descubrir, una opción de dilema cuya consecuencia choca con el día siguiente); (3) dilemas repetidos o casi iguales en distintos días; (4) opciones o líneas que violan las reglas fijas del preámbulo; (5) campos que describen otra cosa que la escena del día (por ejemplo un dilema que no tiene que ver con lo que pasa); (6) reglas técnicas de producción metidas dentro de la historia; (7) el último día no cierra la serie, o la serie no avanza de forma continua hasta el último día.
También recibes los fallos que ya detectó el código (longitud de opciones, dilemas iguales): arréglalos.
Solo puedes cambiar los días que NO están publicados. Cambia lo mínimo y mantén el formato exacto del bloque. Si todo está bien, devuelve la lista vacía.
Responde SOLO con un JSON válido: {"problemas":[{"dia":10,"motivo":"qué contradecía o fallaba","texto":"el bloque completo del día ya corregido"}]}"""


def _consistency(ctx, pre, days, published, notes_lint):
    info = "\n\n".join(d["texto"] for d in days)
    content = (f"{ctx}\n\nPREÁMBULO DE LA GUÍA:\n{pre or '(ninguno)'}\n\nDÍAS YA PUBLICADOS (no se tocan): {published}\n\n"
               + ("FALLOS DETECTADOS POR EL CÓDIGO:\n" + "\n".join(f"- {x}" for x in notes_lint) + "\n\n" if notes_lint else "")
               + f"GUÍA COMPLETA ({len(days)} días):\n{info}")
    r = analyzer._ask(CONSIST_SYSTEM, content, 14000, generator.GEN_MODEL, NO_THINK)
    out = {}
    for x in r.get("problemas") or []:
        if isinstance(x, dict) and str(x.get("dia", "")).isdigit() and int(x["dia"]) > published and str(x.get("texto") or "").strip():
            out[int(x["dia"])] = (str(x.get("motivo") or "")[:300], str(x["texto"]).strip())
    return out


def _head(text, n=170):
    return " ".join(text.split())[:n]


def _norm_day(item, orig):
    estado = str(item.get("estado") or "mejorado").lower()
    if estado not in ("bien", "mejorado", "rehecho"):
        estado = "mejorado"
    texto = str(item.get("texto") or "").strip() or orig["texto"]
    if len(texto) < 0.3 * len(orig["texto"]):
        texto, estado = orig["texto"], "bien"
        item = dict(item, nota=(item.get("nota") or "") + " (la corrección vino incompleta; se mantiene el original)")
    cambios = [str(c)[:300] for c in (item.get("cambios") or []) if str(c).strip()][:6]
    evid = [str(c)[:300] for c in (item.get("evidencia") or []) if str(c).strip()][:5]
    return {"dia": orig["dia"], "estado": estado, "nota": str(item.get("nota") or "")[:300], "cambios": cambios, "evidencia": evid, "texto": texto}


def review(series_id, text, published=0):
    """Corrige la guía. Devuelve (guía corregida, revisión)."""
    ctx = _context(series_id)
    notes = _cut_notes(text)[1]
    if notes:
        ctx += "\n\nNOTAS DEL AUTOR SOBRE FALLOS CONOCIDOS DE LA GUÍA (arréglalos):\n" + notes[:4000]
    pre, days = split_days(text)
    if not days:
        if len(text) > SINGLE_MAX:
            raise ValueError("No encuentro los días. Cada día debe empezar con «Día 1», «Día 2»… para poder corregirlos uno a uno.")
        _set(total=1, done=0)
        r = analyzer._ask(SINGLE_SYSTEM, f"{ctx}\n\nGUÍA A CORREGIR:\n{text}", _tokens(len(text), 3), generator.GEN_MODEL, NO_THINK)
        guide = str(r.get("guia") or "").strip()
        if not guide:
            raise ValueError("Claude no devolvió la guía corregida")
        _set(done=1)
        dias = [{"dia": c.get("dia"), "estado": c.get("estado") or "mejorado", "nota": str(c.get("nota") or "")[:300],
                 "cambios": [str(x)[:300] for x in (c.get("cambios") or [])][:6]} for c in (r.get("cambios") or []) if isinstance(c, dict)]
        return guide, {"dias": dias, "n": len(dias)}
    pub = [d for d in days if d["dia"] <= published]
    days_todo = [d for d in days if d["dia"] > published]
    if not days_todo:
        raise ValueError("Todos los días están marcados como ya publicados; no queda nada que corregir.")
    _set(total=len(days_todo), done=0)
    arc = "\n".join(f"- Día {d['dia']}: {_head(d['texto'])}" for d in days)
    done_days = {d["dia"]: {"dia": d["dia"], "estado": "publicado", "nota": "Ya publicado: no se toca.", "cambios": [], "evidencia": [], "texto": d["texto"]} for d in pub}
    fixed_heads = [f"- Día {d['dia']} (YA PUBLICADO, no se toca): {_head(d['texto'], 330)}" for d in pub]
    h = hashlib.md5((text + str(published)).encode()).hexdigest()
    part = db.get_settings().get("guia_partial") or {}
    saved = part.get("days", {}) if part.get("hash") == h and part.get("series_id") == series_id else {}
    fallidos = []
    for i, d in enumerate(days_todo):
        if str(d["dia"]) in saved:
            nd = saved[str(d["dia"])]
        else:
            content = (f"{ctx}\n\nPREÁMBULO DE LA GUÍA:\n{pre or '(ninguno)'}\n\n"
                       f"ARCO COMPLETO (resumen original de todos los días):\n{arc}\n\n"
                       + (f"DÍAS YA CORREGIDOS ANTES (no repitas sus dilemas ni escenas):\n" + "\n".join(fixed_heads) + "\n\n" if fixed_heads else "")
                       + f"LA SERIE TIENE {len(days)} DÍAS EN TOTAL (este es el {d['dia']} de {len(days)}).\nDÍAS A CORREGIR AHORA ({d['dia']}), separados por =====:\n{d['texto']}")
            try:
                r = analyzer._ask(SYSTEM, content, _tokens(len(d["texto"]), 1), generator.GEN_MODEL, NO_THINK)
                got = {int(x.get("dia")): x for x in (r.get("dias") or []) if isinstance(x, dict) and str(x.get("dia", "")).isdigit()}
                nd = _norm_day(got.get(d["dia"]) or {"estado": "bien", "nota": "Sin respuesta de la IA para este día; se mantiene el original."}, d)
                saved[str(d["dia"])] = nd
                db.save_settings({"guia_partial": {"hash": h, "series_id": series_id, "days": saved}})
            except Exception as exc:
                fallidos.append(f"Día {d['dia']}: {str(exc)[:200]}")
                nd = {"dia": d["dia"], "estado": "sin corregir", "nota": "No se pudo corregir este día; vuelve a corregir.", "cambios": [], "evidencia": [], "texto": d["texto"]}
        done_days[d["dia"]] = nd
        fixed_heads.append(f"- Día {nd['dia']}: {_head(nd['texto'])}")
        _set(done=i + 1)
    if fallidos and len(fallidos) == len(days_todo):
        raise ValueError(fallidos[0])
    done_days = [done_days[k] for k in sorted(done_days)]
    repaso = []
    if not fallidos:
        for ronda in range(2):
            fails = lint(done_days, published)
            try:
                fixes = _consistency(ctx, pre, done_days, published, fails)
            except Exception as exc:
                repaso.append(f"Repaso final no disponible: {str(exc)[:160]}")
                break
            if not fixes and not fails:
                break
            for d in done_days:
                if d["dia"] in fixes:
                    motivo, texto = fixes[d["dia"]]
                    if len(texto) >= 0.3 * len(d["texto"]):
                        d["texto"] = texto
                        d["estado"] = "mejorado" if d["estado"] in ("bien", "mejorado") else d["estado"]
                        d["cambios"] = (d.get("cambios") or []) + [f"Repaso de coherencia: {motivo}"]
                        repaso.append(f"Día {d['dia']}: {motivo}")
            if not fixes:
                break
        pend = lint(done_days, published)
        if pend:
            repaso.append("Sigue pendiente: " + " ".join(pend))
    guide = "\n\n".join(([pre] if pre else []) + [d["texto"] for d in done_days])
    review_ = {"dias": [{k: v for k, v in d.items() if k != "texto"} for d in done_days], "n": len(done_days), "publicados": published, "fallidos": fallidos, "repaso": repaso}
    try:
        info = "\n".join(f"- Día {d['dia']} [{d['estado']}]: {_head(d['texto'], 260)} · {d['nota']}" for d in done_days)
        s = analyzer._ask(SUMMARY_SYSTEM, f"{ctx}\n\nGUÍA CORREGIDA:\n{info}", 1800, generator.GEN_MODEL, NO_THINK)
        review_.update({k: s.get(k) for k in ("resumen", "flojos", "repetidos", "huecos") if s.get(k)})
    except Exception as exc:
        review_["resumen_error"] = str(exc)[:160]
    return guide, review_


def save(series_id, guide, orig, review_):
    db.query("""UPDATE series SET guide = %s, guide_orig = %s, guide_review = %s, guide_at = now() WHERE id = %s""",
             (guide, orig, db.json_(review_), series_id))


def start(series_id, text, published=0):
    if is_running():
        return False
    _set(running=True, series_id=series_id, total=0, done=0, error=None, ok=False, started=time.time())
    threading.Thread(target=_run, args=(series_id, text, published), daemon=True).start()
    return True


def _run(series_id, text, published=0):
    try:
        guide, rev = review(series_id, text, published)
        cur = db.query("SELECT guide, guide_orig FROM series WHERE id = %s", (series_id,), one=True)
        orig = cur["guide_orig"] if cur["guide_orig"] and text.strip() == cur["guide"].strip() else text
        save(series_id, guide, orig, rev)
        _set(ok=True)
    except Exception as exc:
        _set(error=str(exc)[:300])
    finally:
        _set(running=False)


# ---------- un agente por parte ----------
PART_AGENTS = {
    "historia": "Eres el agente de HISTORIA de una serie cerrada de vídeos. Recibes de qué va la serie (arco, fases, ritmo) y todos los días de la guía. Señala SOLO: días que no encajan en su fase del arco, huecos o saltos de ritmo, falta de continuidad entre días, giros que sobran o faltan, y si el final paga lo prometido. Cada problema con el día (o null) y un arreglo concreto y corto.",
    "reglas": "Eres el agente de REGLAS de una serie de vídeos. Recibes las reglas y todos los días de la guía. Señala SOLO: reglas que se contradicen o son ambiguas, y días de la guía cuya ficha incumple alguna regla (dilema o palabras de más de 25 caracteres, duración, personajes, esqueleto…). Cada problema con el día (o null) y un arreglo concreto y corto.",
    "prohibido": "Eres el agente de PROHIBIDO de una serie de vídeos. Recibes la lista de lo prohibido y todos los días de la guía. Recorre CADA día y señala SOLO los que hacen, dicen, insinúan o adelantan algo prohibido (incluye revelaciones fuera de fecha y lugares vetados). Cada problema con el día y un arreglo concreto y corto.",
}


def revisar_parte(series_id, kind):
    p = parts(series_id)
    texto = {"historia": p["historia"], "reglas": p["reglas"], "prohibido": p["prohibido"]}[kind]
    if not texto:
        raise ValueError("Esta parte está vacía: escríbela y guárdala primero.")
    dias = "\n\n".join(d["texto"] for d in p["dias"])[:30000]
    res = analyzer._ask(PART_AGENTS[kind] + ' Responde SOLO con un JSON {"resumen":"una frase","problemas":[{"dia":N,"motivo":"...","arreglo":"..."}]} (lista vacía si todo está bien; no inventes problemas).',
                        f"{kind.upper()}:\n{texto}\n\nDÍAS DE LA GUÍA:\n{dias}", 3500, generator.GEN_MODEL, NO_THINK)
    out = {"resumen": str(res.get("resumen") or "")[:400],
           "problemas": [{"dia": x.get("dia"), "motivo": str(x.get("motivo") or "")[:300], "arreglo": str(x.get("arreglo") or "")[:300]}
                         for x in (res.get("problemas") or []) if isinstance(x, dict)][:15]}
    rv = (db.query("SELECT guide_review FROM series WHERE id = %s", (series_id,), one=True) or {}).get("guide_review") or {}
    rv.setdefault("partes", {})[kind] = out
    db.query("UPDATE series SET guide_review = %s WHERE id = %s", (db.json_(rv), series_id))
    return out
