"""Crear una serie nueva tipo drama (sin dilemas ni votación): historia, reglas, prohibido y guía de episodios,
adaptada al estilo de la cuenta con lo que el scanner ya sabe que funciona."""
import json
import threading
import time

import analyzer
import brain
import db
import generator
import guia

STALE_S = 300
BATCH = 4

BIBLE_SYSTEM = """Eres showrunner de series dramáticas en vídeos cortos verticales (TikTok), del tipo novela por capítulos que la gente sigue día a día.
Vas a diseñar una serie CERRADA de N episodios SIN dilemas ni votaciones: engancha por la historia, por los personajes y porque cada parte SE CORTA EN SECO en el momento de máxima tensión (a mitad de una acción o de una frase), para que la gente lo vea entero y busque la parte siguiente. Las partes se publican una a una: cada parte se entiende con una sola frase de contexto al empezar, sin «en el capítulo anterior».
Tiene que encajar con el estilo de la cuenta que recibes (su público, su tono, lo que le funciona y lo que no): adapta el drama a ese estilo, no lo cambies.
Responde SOLO con un JSON:
{"titulo":"nombre corto de la serie",
"historia":"de qué va, quiénes son los personajes (nombre, edad, papel, cómo hablan), el secreto o la pregunta central que se resuelve al final, el tono, y el arco por fases con los números de episodio de cada fase",
"reglas":["8-12 reglas de formato y ritmo: duración, quién narra, gancho en L01 en voz de la narradora (el golpe, 14 palabras máx.), cada cuántos segundos pasa algo, giro, corte en seco al final de cada parte (sin pregunta al público, sin despedida y sin «continuará»), final de la serie"],
"prohibido":["8-12 cosas que no pueden pasar: revelar el secreto antes del episodio que toca, resolver antes de tiempo, dilemas o votaciones, relleno, palabras o recursos que esta cuenta evita…"],
"arco":[{"dia":1,"titulo":"…","resumen":"qué pasa en 1-2 frases","avance":"qué pieza nueva de la historia se revela","cliffhanger":"con qué se queda la gente"}]}
El arco tiene EXACTAMENTE N entradas. Cada episodio revela algo nuevo y sube la tensión; la última parte lo paga todo y cierra cálido (es la única que no se corta en seco). Nada de relleno ni de capítulos que se parezcan."""

DAYS_SYSTEM = """Eres el guionista jefe de una serie dramática cerrada en vídeos cortos. Recibes la biblia de la serie, el arco completo y los episodios que tienes que desarrollar.
Escribe la FICHA de cada uno (no el guion): lo justo para que otro guionista escriba el capítulo sin inventar nada.
Responde SOLO con un JSON {"dias":[{"dia":N,"titulo":"…","gancho":"la primera frase (L01) en voz de la narradora: el golpe, 14 palabras máx., se entiende sin haber visto nada",
"fotograma_0":"qué se ve en el segundo 0","que_pasa":"la escena completa en 3-5 frases, con lugar, personajes y acciones concretas",
"giro":"el momento que lo cambia todo en este capítulo y hacia qué segundo cae","momento_tierno":"un gesto pequeño y concreto",
"cierre":"CORTE EN SECO: la última línea exacta en la que se corta el vídeo, en plena tensión, a mitad de acción o de frase (ej.: «Abrió el sobre y dentro había…»); sin pregunta al público","engancha":"cómo conecta con el capítulo siguiente"}]}
Respeta el arco y lo prohibido; no adelantes nada de capítulos posteriores; cada lugar y cada gesto, distintos de los demás capítulos."""


def status():
    return db.get_settings().get("serie_job") or {}


def _set(**kw):
    cur = status()
    cur.update(kw, updated=time.time())
    db.save_settings({"serie_job": cur})
    return cur


def is_running():
    st = status()
    return bool(st.get("running")) and time.time() - st.get("updated", 0) < STALE_S


def _account_style():
    parts = list(generator.knowledge_parts())
    for fn in (generator.hook_bank, brain.piece_bank, brain.autopsy_parts):
        try:
            parts.extend(fn())
        except Exception:
            pass
    ex = brain.title_examples()
    if ex:
        parts.append("TÍTULOS DE LOS VÍDEOS MÁS VISTOS DE LA CUENTA (para entender su público y su tono):\n" + "\n".join("- " + t for t in ex))
    return "\n\n".join(parts) or "(la cuenta aún no tiene datos: usa un tono tierno, familiar y cotidiano)"


def _ficha(d):
    rows = [f"Parte {d['dia']} — {str(d.get('titulo') or '').strip()}"]
    for key, label in (("gancho", "Gancho (L01)"), ("fotograma_0", "Fotograma 0"), ("que_pasa", "Qué pasa"), ("giro", "Giro"),
                       ("momento_tierno", "Momento tierno"), ("cierre", "Cierre (corte en seco)" if not d.get("ultimo") else "Cierre (final de la serie)")):
        if str(d.get(key) or "").strip():
            rows.append(f"{label}: {str(d[key]).strip()}")
    rows.append("Dilema: sin votación (final de la serie: cierra cálido y completo)" if d.get("ultimo") else "Dilema: sin votación (corte en seco)")
    rows.append(f"Engancha con la parte siguiente: {str(d.get('engancha') or 'no aplica, es la última').strip()}")
    return "\n".join(rows)


def build(idea, n, tono, st):
    lo, hi = st["duration_min"], st["duration_max"]
    style = _account_style()
    brief = (f"N = {n} episodios.\nIDEA DEL CREADOR: {idea.strip() or '(libre: propón tú la mejor historia para esta cuenta)'}\nTONO: {tono}\n"
             f"DURACIÓN DE CADA VÍDEO: de {lo} a {hi} s.\n\nESTILO Y DATOS DE LA CUENTA:\n{style}")
    _set(step="Diseñando la historia y el arco…", done=0, total=n)
    bible = analyzer._ask(BIBLE_SYSTEM, brief, max_tokens=min(9000, 2500 + 220 * n), model=generator.GEN_MODEL, extra=guia.NO_THINK)
    arco = sorted([a for a in (bible.get("arco") or []) if isinstance(a, dict) and str(a.get("dia", "")).isdigit()], key=lambda a: int(a["dia"]))
    if len(arco) < max(2, n // 2):
        raise ValueError("La IA no devolvió el arco de episodios; vuelve a intentarlo.")
    for i, a in enumerate(arco, 1):
        a["dia"] = i
    base = {"historia": bible.get("historia"), "reglas": bible.get("reglas"), "prohibido": bible.get("prohibido"), "arco": arco}
    days = {}
    for i in range(0, len(arco), BATCH):
        chunk = arco[i:i + BATCH]
        _set(step=f"Escribiendo los episodios {chunk[0]['dia']}–{chunk[-1]['dia']}…", done=i)
        payload = json.dumps({**base, "desarrolla_estos": [a["dia"] for a in chunk]}, ensure_ascii=False)
        for attempt in range(2):
            try:
                res = analyzer._ask(DAYS_SYSTEM, payload, max_tokens=5000, model=generator.GEN_MODEL, extra=guia.NO_THINK)
                for d in res.get("dias") or []:
                    if isinstance(d, dict) and str(d.get("dia", "")).isdigit():
                        days[int(d["dia"])] = d
                if all(a["dia"] in days for a in chunk):
                    break
            except Exception:
                if attempt:
                    pass
        for a in chunk:  # si un episodio falla, queda la ficha corta del arco
            days.setdefault(a["dia"], {"dia": a["dia"], "titulo": a.get("titulo"), "que_pasa": a.get("resumen"), "giro": a.get("avance"),
                                       "cierre": a.get("cliffhanger"),
                                       "engancha": "no aplica, es el último" if a["dia"] == len(arco) else "continúa en el capítulo siguiente"})
    guide = "\n\n".join(_ficha({**days[a["dia"]], "dia": a["dia"], "titulo": days[a["dia"]].get("titulo") or a.get("titulo"),
                                  "ultimo": a["dia"] == len(arco)}) for a in arco)

    def lst(v):
        return "\n".join(f"- {str(x).strip()}" for x in v) if isinstance(v, list) else str(v or "").strip()
    reglas = "\n".join(f"{i}. {str(x).strip()}" for i, x in enumerate(bible.get("reglas") or [], 1))
    return {"titulo": str(bible.get("titulo") or "").strip(), "historia": str(bible.get("historia") or "").strip(), "reglas": reglas,
            "prohibido": lst(bible.get("prohibido")), "guide": guide, "n": len(arco)}


def _run(name, idea, n, tono):
    try:
        res = build(idea, n, tono, db.get_settings())
        final = (name or res["titulo"] or "Serie nueva").strip()[:80]
        if db.query("SELECT 1 FROM series WHERE name = %s", (final,), one=True):
            final = f"{final} ({time.strftime('%d-%m %H:%M')})"
        sid = db.query("""INSERT INTO series(name, guide, guide_orig, guide_story, guide_rules, guide_forbidden, guide_review, guide_at)
                          VALUES (%s, %s, %s, %s, %s, %s, %s, now()) RETURNING id""",
                       (final, res["guide"], res["guide"], res["historia"], res["reglas"], res["prohibido"],
                        db.json_({"n": res["n"], "publicados": 0, "creada": True})), one=True)["id"]
        _set(running=False, error=None, series_id=sid, name=final, step="Lista", done=res["n"], total=res["n"])
    except Exception as exc:
        _set(running=False, error=str(exc)[:600], series_id=None)


def start(name, idea, n, tono):
    _set(running=True, error=None, series_id=None, name=name, step="Empezando…", done=0, total=n)
    threading.Thread(target=_run, args=(name, idea, n, tono), daemon=True).start()
