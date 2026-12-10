"""Estudio de la IA: analiza cada vídeo (guion + métricas) y resume qué funciona y qué no para alimentar el playbook."""
import json
import os
import statistics
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

import analyzer
import db
import insights

MODEL = os.environ.get("GEN_MODEL", "claude-sonnet-5-5")
STALE_S = 150

STUDY_SYSTEM = """Eres el analista de guiones de una serie de vídeos cortos de TikTok (POV interactivos). Estudias UN vídeo: su guion y sus métricas, comparados con el resto de la cuenta. Tu estudio alimenta un playbook, así que cada afirmación debe apoyarse en un dato que te doy o en una línea concreta del guion (cita L07, L12…). Este vídeo tiene TODOS los datos (guion, vistas, media vista, % completo, curva de retención y origen del público): úsalos todos y sé preciso, sin generalidades. Relaciona la curva con las líneas del guion: en qué segundo cae la gente y qué línea suena ahí. No inventes métricas que no aparezcan. Un solo vídeo no prueba causas: habla de indicios. El % de público «Para ti» es la señal más importante de viralidad: cuanto más alto, más lo empuja TikTok a desconocidos. Compara siempre con la mediana de la cuenta.
Responde SOLO con un JSON con estas claves:
- veredicto: "funcionó" | "normal" | "flojo" | "sin_datos" (según vistas y % Para ti frente a la mediana de la cuenta)
- resumen: 1-2 frases con lo esencial
- funciono: lista de hasta 4 cosas que probablemente ayudaron (con línea L## y el dato)
- fallo: lista de hasta 4 cosas que probablemente frenaron (igual)
- estructura: {"gancho": "...", "giro": "...", "leccion": "...", "dilema": "..."}, una frase por clave evaluando cómo está resuelto en ESTE guion (qué línea, qué segundo aproximado, si es fuerte o flojo)
- aprendizaje: lista de 1 a 3 reglas concretas y accionables para guiones futuros
- confianza: "baja" | "media" | "alta"
- datos_que_faltan: lista (p. ej. "curva de retención", "% Para ti", "guion")"""

SUMMARY_SYSTEM = """Eres el estratega de contenido de una cuenta de TikTok. Recibes el estudio de cada vídeo (veredicto, resumen y aprendizajes), los patrones numéricos detectados y las reglas manuales del dueño. Redacta el resumen de lo que funciona y lo que no, y las reglas del playbook.
Reglas: cada punto debe apoyarse en varios vídeos (cita cuántos); lo que salga de 1-2 vídeos es hipótesis. No contradigas las reglas manuales. El % «Para ti» alto es lo más valioso. Sé concreto y breve. No inventes datos.
Responde SOLO con un JSON:
- funciona: lista de {"punto": "...", "evidencia": "vídeos o datos que lo respaldan"} (máx. 6)
- no_funciona: lista igual (máx. 6)
- reglas: lista de {"text": "regla accionable para escribir el próximo guion", "confidence": "débil" | "hipótesis" | "probable", "evidence_n": número de vídeos} (máx. 8)
- experimentos: lista de hasta 3 pruebas para los próximos vídeos que resolverían dudas
- vacios: lista de datos que faltan para concluir mejor"""


def signature(r):
    return "".join(str(int(x)) for x in (
        bool((r.get("script") or "").strip()), r.get("views") is not None, r.get("avg_watch_s") is not None,
        r.get("full_watch_pct") is not None, len(r.get("retention") or []) >= 3, r.get("fyp_pct") is not None))


def context(data):
    with_v = [r for r in data if r.get("views")]
    def med(key):
        vals = [r["m"][key] for r in data if r["m"].get(key) is not None]
        return round(statistics.median(vals), 2) if vals else None
    return {"videos_con_vistas": len(with_v), "mediana_vistas": med("views"), "mediana_para_ti_pct": med("fyp_pct"),
            "mediana_completo_pct": med("full_watch_pct"), "mediana_ret14_pct": med("ret14"),
            "mediana_likes_por_100": med("like_rate"), "mediana_compartidos_por_100": med("share_rate"),
            "_views_sorted": sorted(r["views"] for r in with_v)}


def payload(r, ctx):
    f = r.get("features") or {}
    ai, t = f.get("ai") or {}, f.get("timing") or {}
    ranked = ctx["_views_sorted"]
    pct = round(100 * sum(1 for v in ranked if v <= (r.get("views") or 0)) / len(ranked)) if ranked and r.get("views") else None
    m = {k: (round(v, 2) if isinstance(v, float) else v) for k, v in r["m"].items() if v is not None}
    pts = r.get("retention") or []
    curve = {f"{t_}s": round(insights.ret_at(pts, t_), 1) for t_ in insights.CHECKPOINTS if insights.ret_at(pts, t_) is not None} if len(pts) >= 3 else None
    return {
        "titulo": r["title"], "serie": r["series"], "publicado": str(r.get("published_at") or "")[:16],
        "duracion_s": r.get("ep_duration") or f.get("duration_s"),
        "metricas": m, "avg_watch_s": r.get("avg_watch_s"), "seguidores_nuevos": r.get("new_followers"),
        "origen_publico_pct": r.get("sources"), "curva_retencion_pct": curve,
        "posicion_en_la_cuenta": {"percentil_vistas": pct, **{k: v for k, v in ctx.items() if not k.startswith("_")}},
        "estructura_detectada": {**{k: ai.get(k) for k in ("hook_type", "hook_line", "reveal_line", "dilema_type", "open_loop") if ai.get(k) is not None},
                                 **{k: round(v, 1) for k, v in t.items() if isinstance(v, (int, float))}},
        "guion": (r.get("script") or "")[:6000] or None,
    }


def _norm(raw):
    def lst(k, n):
        return [str(x).strip() for x in (raw.get(k) or []) if str(x).strip()][:n]
    est = raw.get("estructura") if isinstance(raw.get("estructura"), dict) else {}
    ver = raw.get("veredicto") if raw.get("veredicto") in ("funcionó", "normal", "flojo", "sin_datos") else "sin_datos"
    return {"veredicto": ver, "resumen": str(raw.get("resumen") or "").strip(), "funciono": lst("funciono", 4), "fallo": lst("fallo", 4),
            "estructura": {k: str(est.get(k)).strip() for k in ("gancho", "giro", "leccion", "dilema") if est.get(k)},
            "aprendizaje": lst("aprendizaje", 3), "confianza": raw.get("confianza") if raw.get("confianza") in ("baja", "media", "alta") else "baja",
            "datos_que_faltan": lst("datos_que_faltan", 6)}


def study_episode(eid, ctx=None):
    """Clasifica el guion si hace falta y escribe el estudio del vídeo. Devuelve el estudio."""
    data = insights.rows()
    r = next((x for x in data if x["id"] == eid), None)
    if not r:
        raise ValueError("no existe el episodio")
    miss = insights.missing(r)
    if miss:
        raise ValueError("faltan datos: " + ", ".join(miss))
    ctx = ctx or context(data)
    if (r.get("script") or "").strip() and not (r.get("features") or {}).get("ai"):
        lines = analyzer.parse_script(r["script"])
        if lines:
            ai = analyzer.classify_script(lines)
            feats = analyzer.build_features(lines, r.get("ep_duration"), ai)
            old = r.get("features") or {}
            if old.get("script_source"):
                feats["script_source"] = old["script_source"]
            db.query("UPDATE episodes SET features = %s WHERE id = %s", (db.json_(feats), eid))
            r["features"] = feats
    raw = analyzer._ask(STUDY_SYSTEM, json.dumps(payload(r, ctx), ensure_ascii=False), max_tokens=1800, model=MODEL)
    study = _norm(raw)
    db.query("UPDATE episodes SET study = %s, study_sig = %s, study_at = now() WHERE id = %s",
             (db.json_(study), signature(r), eid))
    return study


# ---------- trabajo en segundo plano ----------
_lock = threading.Lock()


def status():
    return db.get_settings().get("study_job") or {}


def _set(**kw):
    cur = status()
    cur.update(kw, updated=time.time())
    db.save_settings({"study_job": cur})
    return cur


def pending():
    """Solo vídeos con TODOS los datos (guion, media, % completo, curva, público) que no estén estudiados o tengan datos nuevos."""
    return [r for r in insights.rows() if not insights.missing(r)
            and (r.get("study") is None or r.get("study_sig") != signature(r))]


def incomplete():
    return sum(1 for r in insights.rows() if insights.missing(r))


def is_running():
    st = status()
    return bool(st.get("running")) and time.time() - st.get("updated", 0) < STALE_S


def start():
    with _lock:
        if is_running():
            return False
        todo = pending()
        _set(running=True, total=len(todo), done=0, errors=0, error=None, phase="estudiando", started=time.time())
        threading.Thread(target=_run, daemon=True).start()
        return True


def _run():
    try:
        data = insights.rows()
        ctx = context(data)
        todo = [r["id"] for r in pending()]
        counters = {"done": 0, "errors": 0}
        guard = threading.Lock()

        def one(eid):
            if counters["errors"] >= 3 and counters["done"] == 0:
                return
            try:
                study_episode(eid, ctx)
                with guard:
                    counters["done"] += 1
            except Exception as exc:
                with guard:
                    counters["errors"] += 1
                _set(error=str(exc)[:200])
            _set(done=counters["done"], errors=counters["errors"])

        with ThreadPoolExecutor(max_workers=3) as pool:
            list(pool.map(one, todo))
        if counters["done"]:
            _set(phase="resumiendo")
            try:
                summarize()
            except Exception as exc:
                _set(error=f"Resumen: {str(exc)[:160]}")
            try:
                insights.refresh_auto_rules()
            except Exception:
                pass
    except Exception as exc:
        _set(error=str(exc)[:200])
    finally:
        _set(running=False, phase="fin")


# ---------- resumen global y reglas ----------
def summarize():
    data = [r for r in insights.rows() if r.get("study") and not insights.missing(r)]
    if len(data) < 3:
        raise ValueError("Hacen falta al menos 3 vídeos completos estudiados")
    data.sort(key=lambda r: -(r.get("views") or 0))
    table = [{"titulo": r["title"], "serie": r["series"], "vistas": r.get("views"), "para_ti_pct": r.get("fyp_pct"),
              "veredicto": r["study"]["veredicto"], "resumen": r["study"]["resumen"], "aprendizaje": r["study"]["aprendizaje"],
              "confianza": r["study"]["confianza"]} for r in data[:80]]
    manual = [x["text"] for x in db.query("SELECT text FROM rules WHERE source = 'manual' AND active")]
    auto = [i["text"] for i in insights.generate_insights(insights.rows())]
    raw = analyzer._ask(SUMMARY_SYSTEM, json.dumps({"videos": table, "patrones_numericos": auto, "reglas_manuales": manual}, ensure_ascii=False),
                        max_tokens=3500, model=MODEL)

    def items(k, n):
        out = []
        for x in raw.get(k) or []:
            if isinstance(x, dict) and str(x.get("punto", "")).strip():
                out.append({"punto": str(x["punto"]).strip(), "evidencia": str(x.get("evidencia", "")).strip()})
        return out[:n]
    summary = {"funciona": items("funciona", 6), "no_funciona": items("no_funciona", 6),
               "experimentos": [str(x).strip() for x in (raw.get("experimentos") or []) if str(x).strip()][:3],
               "vacios": [str(x).strip() for x in (raw.get("vacios") or []) if str(x).strip()][:6],
               "n": len(data), "at": datetime.now(timezone.utc).isoformat()}
    rules = [r for r in raw.get("reglas") or [] if isinstance(r, dict) and str(r.get("text", "")).strip()][:8]
    db.save_settings({"study_summary": summary})
    db.query("DELETE FROM rules WHERE source = 'claude'")
    for r in rules:
        conf = r.get("confidence") if r.get("confidence") in ("débil", "hipótesis", "probable") else "hipótesis"
        n = analyzer.to_int(r.get("evidence_n")) or len(data)
        db.query("INSERT INTO rules(text, source, evidence_n, confidence) VALUES (%s, 'claude', %s, %s)",
                 (str(r["text"]).strip(), n, conf))
    return summary, len(rules)
