"""Estudio de la IA: tres estudios por vídeo (solo, comparado, final), scan de la cuenta y scan final para el playbook."""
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

SOLO_SYSTEM = """Eres el analista de guiones de una serie de vídeos cortos de TikTok (POV interactivos). ESTUDIO 1 — SOLO EL VÍDEO: analiza UN vídeo por sí mismo, sin compararlo con ningún otro: su guion línea a línea (L01, L02…), su estructura y sus propias métricas (vistas, media vista, % completo, curva de retención, origen del público). Cita siempre línea del guion y segundo aproximado. Relaciona la curva con el guion: en qué segundo cae la gente y qué línea suena ahí; qué tramo la sostiene. No inventes datos.
Responde SOLO con un JSON:
- resumen: 1-2 frases sobre cómo es el vídeo por sí mismo
- fuerte: lista de hasta 5 puntos fuertes (con L## y segundo/dato)
- debil: lista de hasta 5 puntos débiles (con L## y segundo/dato)
- estructura: {"gancho","giro","leccion","dilema"}: una frase cada uno evaluando cómo está resuelto (qué línea, qué segundo, fuerte o flojo)
- retencion: lista de hasta 4 {"segundo": número, "linea": "L##", "lectura": "qué pasa ahí"} con las caídas o subidas más importantes de la curva
- publico: 1 frase sobre el origen del público de este vídeo
- etiquetas: {"gancho_fuerza","giro_fuerza","leccion_fuerza","dilema_fuerza": cada una "fuerte" | "media" | "floja" | "no hay", "relleno": "sí" | "no" (hay líneas que no hacen avanzar la lección ni la tensión)}. Sé estricto y consistente: estas etiquetas se cuentan en estadísticas entre todos los vídeos."""

COMP_SYSTEM = """Eres el analista de una cuenta de TikTok de series POV. ESTUDIO 2 — COMPARACIÓN: comparas UN vídeo con los datos de los OTROS vídeos de la cuenta (no ves su guion, solo números y títulos). Recibes su posición (percentiles y diferencia con la mediana de los demás), la comparación con su misma serie, franja horaria y tramo de duración, su curva de retención frente a la media de los otros, su origen de público frente a la media, y los vídeos vecinos de su serie. El % «Para ti» es la señal más valiosa. Con pocos vídeos en un grupo (n<4) di que es una pista, no una conclusión. No inventes datos.
Responde SOLO con un JSON:
- veredicto: "funcionó" | "normal" | "flojo" (según vistas y % Para ti frente a los otros vídeos)
- resumen: 1-2 frases con su posición en la cuenta
- mejor_que: lista de hasta 5 {"punto","dato"} donde está por encima de los otros
- peor_que: lista de hasta 5 {"punto","dato"} donde está por debajo
- curva: 1-2 frases comparando su retención con la media (segundo en que se separa)
- publico: 1 frase comparando su origen de público con la media
- contexto: 1 frase sobre su serie, hora y duración frente al grupo"""

FINAL_SYSTEM = """Eres el estratega de guiones de una cuenta de TikTok de series POV. ESTUDIO 3 — FINAL DEL VÍDEO: junta el estudio 1 (el vídeo por sí mismo, con su guion) y el estudio 2 (comparado con los otros vídeos). Cruza ambos: lo que aparece en los dos es lo más fiable; si se contradicen, dilo. El objetivo es saber exactamente DÓNDE FALLA y DÓNDE ESTÁ BIEN este vídeo, con línea del guion (L##) y segundo, y qué cambiar en el siguiente. No inventes datos; un solo vídeo no prueba causas, habla de indicios.
Responde SOLO con un JSON:
- veredicto: "funcionó" | "normal" | "flojo"
- resumen: 2 frases con la conclusión
- funciono: lista de hasta 5 cosas que están bien (L##, segundo, dato y si lo confirman los dos estudios)
- fallo: lista de hasta 5 cosas que fallan (igual)
- estructura: {"gancho","giro","leccion","dilema"}: una frase cada uno con el veredicto final
- aprendizaje: lista de 1 a 3 reglas concretas y accionables para guiones futuros
- confianza: "baja" | "media" | "alta"
- datos_que_faltan: lista de datos que faltan o están en duda"""

ACCOUNT_SYSTEM = """Eres el analista de la CUENTA de TikTok @escribirconpinti (series POV interactivas). Estudias la cuenta como un todo, SIN mirar guiones concretos: solo números agregados de vídeos con datos completos (vistas, % Para ti, % visto completo, retención, origen del público, serie, hora, duración, tipo de gancho/dilema) y los patrones estadísticos ya calculados. Responde qué series, horas, duraciones y formatos mueven la cuenta, cómo evoluciona (tendencia), de dónde viene el público, cómo es la curva de retención típica y dónde está el techo y el suelo. El % «Para ti» alto es lo más valioso. Cada punto debe citar el dato y el número de vídeos (n); con n<5 es hipótesis. No inventes datos ni mezcles causas con correlaciones. IMPORTANTE: el JSON ya trae por serie las fechas, los seguidores nuevos, los totales y tasas de me gusta/comentarios/compartidos/guardados, el origen del público y la curva de retención, además de una cronología completa y la tendencia por tercios con su mezcla de series: úsalos. En «vacios» pon SOLO lo que de verdad no aparece en el JSON (por ejemplo series con pocos vídeos completos, indicando su n, o métricas a 0 en todos los vídeos), nunca algo que sí viene.
Responde SOLO con un JSON:
- resumen: 2-3 frases sobre el estado de la cuenta
- fortalezas: lista de {"punto","evidencia"} (máx. 6)
- debilidades: lista de {"punto","evidencia"} (máx. 6)
- series: lista de {"serie","lectura"} (qué hace cada serie respecto a la cuenta)
- audiencia: 1-2 frases sobre el origen del público y el «Para ti»
- retencion: 1-2 frases sobre la curva media y dónde se pierde la gente
- tendencia: 1-2 frases sobre si mejora o empeora con el tiempo
- vacios: lista de datos que faltan para concluir mejor"""

SUMMARY_SYSTEM = """Eres el estratega de contenido de una cuenta de TikTok. Haces el ESTUDIO FINAL juntando dos estudios previos: (1) el de cada vídeo (veredicto, resumen y aprendizajes de los guiones) y (2) el de la cuenta (patrones agregados de series, horas, duraciones, audiencia, retención y tendencia), más los patrones numéricos y las reglas manuales del dueño. Cruza ambos: lo que sale en los dos estudios es lo más fiable; lo que solo sale en uno es hipótesis; si se contradicen, dilo. Redacta el resumen de lo que funciona y lo que no, y las reglas del playbook.
Reglas: cada punto debe apoyarse en varios vídeos (cita cuántos); lo que salga de 1-2 vídeos es hipótesis. No contradigas las reglas manuales. El % «Para ti» alto es lo más valioso. Sé concreto y breve. No inventes datos.
Responde SOLO con un JSON:
- funciona: lista de {"punto": "...", "evidencia": "vídeos o datos que lo respaldan y si viene del estudio de vídeos, del de cuenta o de ambos"} (máx. 6)
- no_funciona: lista igual (máx. 6)
- reglas: lista de {"text": "regla accionable para escribir el próximo guion", "confidence": "débil" | "hipótesis" | "probable", "evidence_n": número de vídeos} (máx. 8)
- experimentos: lista de hasta 3 pruebas para los próximos vídeos que resolverían dudas
- vacios: lista de datos que faltan para concluir mejor"""


def signature(r):
    # «x» al final = curva exacta de TikTok Studio: los estudios hechos con la curva leída de capturas se rehacen
    return ("v4x:" if r.get("ret_src") == "tiktok" else "v4:") + "".join(str(int(x)) for x in (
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


def payload(r):
    """Datos del vídeo por sí mismo (estudio 1): sin ninguna comparación."""
    f = r.get("features") or {}
    ai, t = f.get("ai") or {}, f.get("timing") or {}
    m = {k: (round(v, 2) if isinstance(v, float) else v) for k, v in r["m"].items() if v is not None}
    pts = r.get("retention") or []
    curve = {f"{t_}s": round(insights.ret_at(pts, t_), 1) for t_ in insights.CHECKPOINTS if insights.ret_at(pts, t_) is not None} if len(pts) >= 3 else None
    return {
        "titulo": r["title"], "serie": r["series"], "publicado": str(r.get("published_at") or "")[:16],
        "duracion_s": r.get("ep_duration") or f.get("duration_s"),
        "metricas": m, "avg_watch_s": r.get("avg_watch_s"), "seguidores_nuevos": r.get("new_followers"),
        "origen_publico_pct": r.get("sources"), "curva_retencion_pct": curve,
        "estructura_detectada": {**{k: ai.get(k) for k in ("hook_type", "hook_line", "reveal_line", "dilema_type", "open_loop") if ai.get(k) is not None},
                                 **{k: round(v, 1) for k, v in t.items() if isinstance(v, (int, float))}},
        "guion": (r.get("script") or "")[:6000] or None,
    }


def _pctl(vals, v):
    vals = [x for x in vals if x is not None]
    return round(100 * sum(1 for x in vals if x < v) / len(vals)) if vals and v is not None else None


def comparison_payload(r, data):
    """Datos del vídeo frente a los OTROS vídeos completos (estudio 2)."""
    others = [x for x in data if x["id"] != r["id"] and x.get("views") and not insights.missing(x)]
    out = {"titulo": r["title"], "serie": r["series"], "otros_videos": len(others), "metricas_vs_otros": {}}
    for key, label in insights.OUTCOMES.items():
        v = r["m"].get(key)
        ov = [x["m"].get(key) for x in others]
        if v is not None and any(o is not None for o in ov):
            out["metricas_vs_otros"][key] = {"este": round(v, 2), "mediana_otros": _med(ov), "percentil_entre_otros": _pctl(ov, v)}
    same = [x for x in others if x["series"] == r["series"]]
    out["misma_serie"] = {"n": len(same), "mediana_vistas": _med([x["views"] for x in same]), "mediana_para_ti_pct": _med([x["m"].get("fyp_pct") for x in same]),
                          "mediana_completo_pct": _med([x["m"].get("full_watch_pct") for x in same])}
    for key in ("franja", "dur_tramo", "finde", "hook_type", "dilema_type"):
        val = insights.feature_value(r, key)
        if val is None:
            continue
        grp = [x for x in others if str(insights.feature_value(x, key)) == str(val)]
        out[f"mismo_{key}"] = {"valor": val, "n": len(grp), "mediana_vistas": _med([x["views"] for x in grp]), "mediana_para_ti_pct": _med([x["m"].get("fyp_pct") for x in grp])}
    avg = {c["t"]: c["pct"] for c in insights.avg_curve(others)}
    mine = {t: insights.ret_at(r.get("retention"), t) for t in insights.CHECKPOINTS}
    out["curva_retencion"] = {f"{t}s": {"este": round(mine[t], 1), "media_otros": round(avg[t], 1)} for t in insights.CHECKPOINTS if mine.get(t) is not None and t in avg}
    src = {}
    for k, lab in insights.SOURCE_LABELS.items():
        vals = [x["sources"].get(k) for x in others if x.get("sources") and x["sources"].get(k) is not None]
        mv = (r.get("sources") or {}).get(k)
        if vals and mv is not None:
            src[lab] = {"este": mv, "media_otros": round(statistics.fmean(vals), 1)}
    out["origen_publico_vs_media"] = src
    chron = sorted((x for x in same if x.get("published_at")), key=lambda x: x["published_at"])
    before = [x for x in chron if x["published_at"] < r["published_at"]][-3:] if r.get("published_at") else []
    after = [x for x in chron if x["published_at"] > r["published_at"]][:3] if r.get("published_at") else []
    row = lambda x: {"titulo": x["title"], "vistas": x["views"], "para_ti_pct": x.get("fyp_pct"), "completo_pct": x["m"].get("full_watch_pct")}
    out["vecinos_de_su_serie"] = {"anteriores": [row(x) for x in before], "siguientes": [row(x) for x in after]}
    rank = sorted(others, key=lambda x: -x["views"])
    out["top3_cuenta"], out["bottom3_cuenta"] = [row(x) for x in rank[:3]], [row(x) for x in rank[-3:]]
    return out


def _norm(raw):
    def lst(k, n):
        return [str(x).strip() for x in (raw.get(k) or []) if str(x).strip()][:n]
    est = raw.get("estructura") if isinstance(raw.get("estructura"), dict) else {}
    ver = raw.get("veredicto") if raw.get("veredicto") in ("funcionó", "normal", "flojo", "sin_datos") else "sin_datos"
    return {"veredicto": ver, "resumen": str(raw.get("resumen") or "").strip(), "funciono": lst("funciono", 4), "fallo": lst("fallo", 4),
            "estructura": {k: str(est.get(k)).strip() for k in ("gancho", "giro", "leccion", "dilema") if est.get(k)},
            "aprendizaje": lst("aprendizaje", 3), "confianza": raw.get("confianza") if raw.get("confianza") in ("baja", "media", "alta") else "baja",
            "datos_que_faltan": lst("datos_que_faltan", 6)}


def _txt(x):
    return str(x or "").strip()


def _norm_solo(raw):
    est = raw.get("estructura") if isinstance(raw.get("estructura"), dict) else {}
    ret = []
    for x in raw.get("retencion") or []:
        if isinstance(x, dict) and x.get("lectura"):
            ret.append({"segundo": analyzer.to_int(x.get("segundo")), "linea": _txt(x.get("linea")), "lectura": _txt(x["lectura"])})
    return {"resumen": _txt(raw.get("resumen")), "fuerte": [_txt(x) for x in raw.get("fuerte") or [] if _txt(x)][:5],
            "debil": [_txt(x) for x in raw.get("debil") or [] if _txt(x)][:5],
            "estructura": {k: _txt(est.get(k)) for k in ("gancho", "giro", "leccion", "dilema") if est.get(k)}, "retencion": ret[:4], "publico": _txt(raw.get("publico")),
            "etiquetas": {k: v for k, v in ((k, _txt((raw.get("etiquetas") or {}).get(k)).lower().replace("flojo", "floja")) for k in insights.STUDY_TAGS)
                         if v in (("sí", "no") if k == "relleno" else ("fuerte", "media", "floja", "no hay"))}}


def _norm_comp(raw):
    def pts(k):
        return [{"punto": _txt(x.get("punto")), "dato": _txt(x.get("dato"))} for x in raw.get(k) or [] if isinstance(x, dict) and _txt(x.get("punto"))][:5]
    ver = raw.get("veredicto") if raw.get("veredicto") in ("funcionó", "normal", "flojo") else "normal"
    return {"veredicto": ver, "resumen": _txt(raw.get("resumen")), "mejor_que": pts("mejor_que"), "peor_que": pts("peor_que"),
            "curva": _txt(raw.get("curva")), "publico": _txt(raw.get("publico")), "contexto": _txt(raw.get("contexto"))}


FASES_2_3 = os.environ.get("STUDY_FASES_2_3", "1") != "0"   # ②, ③ y SCAN activos; se apagan con STUDY_FASES_2_3="0"
MIN_COMPARE = 8   # vídeos completos necesarios para comparar (②), cerrar cada vídeo (③) y hacer el scan
STAGES = ("solo", "comparacion", "final")


def _has(r, k):
    return bool((r.get("study") or {}).get(k))


def n_complete(data=None):
    return sum(1 for r in (data if data is not None else insights.rows()) if not insights.missing(r))


def study_episode(eid, stage="solo", ctx=None):
    """Una etapa del estudio de un vídeo: solo (①), comparacion (②) o final (③). Solo con datos completos."""
    data = insights.rows()
    r = next((x for x in data if x["id"] == eid), None)
    if not r:
        raise ValueError("no existe el episodio")
    miss = insights.missing(r)
    if miss:
        raise ValueError("faltan datos: " + ", ".join(miss))
    dumps = lambda o: json.dumps(o, ensure_ascii=False, default=str)
    old = r.get("study") or {}
    if stage == "solo":
        if (r.get("script") or "").strip() and not (r.get("features") or {}).get("ai"):
            lines = analyzer.parse_script(r["script"])
            if lines:
                ai = analyzer.classify_script(lines)
                feats = analyzer.build_features(lines, r.get("ep_duration"), ai)
                if (r.get("features") or {}).get("script_source"):
                    feats["script_source"] = r["features"]["script_source"]
                db.query("UPDATE episodes SET features = %s WHERE id = %s", (db.json_(feats), eid))
                r["features"] = feats
        solo = _norm_solo(analyzer._ask(SOLO_SYSTEM, dumps(payload(r)), max_tokens=3500, model=MODEL))
        db.query("UPDATE episodes SET study = %s, study_sig = %s, study_at = now() WHERE id = %s", (db.json_({"solo": solo}), signature(r), eid))
        return {"solo": solo}
    if not FASES_2_3:
        raise ValueError("las fases ②, ③ y el SCAN están desactivadas por ahora")
    if n_complete(data) < MIN_COMPARE:
        raise ValueError(f"el estudio ② y ③ se activan con {MIN_COMPARE} vídeos completos (hay {n_complete(data)})")
    if not _has(r, "solo"):
        raise ValueError("primero hay que hacer el estudio ① de este vídeo")
    if stage == "comparacion":
        comp = _norm_comp(analyzer._ask(COMP_SYSTEM, dumps(comparison_payload(r, data)), max_tokens=2500, model=MODEL))
        study = {**old, "comparacion": comp}
    elif stage == "final":
        if not _has(r, "comparacion"):
            raise ValueError("primero hay que hacer el estudio ② de este vídeo")
        raw = analyzer._ask(FINAL_SYSTEM, dumps({"titulo": r["title"], "estudio_1_solo_el_video": old["solo"], "estudio_2_comparado_con_otros": old["comparacion"]}),
                            max_tokens=3000, model=MODEL)
        study = {**old, **_norm(raw)}
    else:
        raise ValueError("etapa desconocida")
    db.query("UPDATE episodes SET study = %s, study_at = now() WHERE id = %s", (db.json_(study), eid))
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


def pending(stage="solo", data=None):
    """Vídeos completos a los que les toca esa etapa (① solo, ② comparación, ③ final)."""
    data = data if data is not None else insights.rows()
    ok = [r for r in data if not insights.missing(r)]
    fresh = lambda r: r.get("study_sig") == signature(r)
    if stage == "solo":
        return [r for r in ok if not _has(r, "solo") or not fresh(r) or not r["study"]["solo"].get("etiquetas")]   # sin etiquetas = estudio antiguo: se rehace
    if not FASES_2_3 or len(ok) < MIN_COMPARE:
        return []
    if stage == "comparacion":
        return [r for r in ok if _has(r, "solo") and fresh(r) and not _has(r, "comparacion")]
    if stage == "final":
        return [r for r in ok if _has(r, "comparacion") and fresh(r) and not r["study"].get("veredicto")]
    return []


def counts(data=None):
    data = data if data is not None else insights.rows()
    ok = [r for r in data if not insights.missing(r)]
    return {"complete": len(ok), "incomplete": len(data) - len(ok), "min": MIN_COMPARE, "enabled": FASES_2_3, "unlocked": FASES_2_3 and len(ok) >= MIN_COMPARE,
            "solo": sum(1 for r in ok if _has(r, "solo")), "comparacion": sum(1 for r in ok if _has(r, "comparacion")),
            "final": sum(1 for r in ok if (r.get("study") or {}).get("veredicto")),
            "pend": {st: len(pending(st, data)) for st in STAGES}}


def incomplete():
    return sum(1 for r in insights.rows() if insights.missing(r))


def is_running():
    st = status()
    return bool(st.get("running")) and time.time() - st.get("updated", 0) < STALE_S


def start(stage="solo"):
    with _lock:
        if is_running():
            return False
        todo = len(pending(stage)) if stage in STAGES else 1
        _set(running=True, total=todo, done=0, errors=0, error=None, phase=stage, started=time.time())
        threading.Thread(target=_run, args=(stage,), daemon=True).start()
        return True


def _run(stage="solo"):
    try:
        if stage == "scan":
            _set(phase="cuenta")
            try:
                account_study()
            except Exception as exc:
                _set(error=f"Cuenta: {str(exc)[:160]}")
            _set(phase="resumiendo")
            try:
                summarize()
                insights.refresh_auto_rules()
            except Exception as exc:
                _set(error=f"Scan final: {str(exc)[:160]}")
            return
        todo = [r["id"] for r in pending(stage)]
        counters = {"done": 0, "errors": 0}
        guard = threading.Lock()

        def one(eid):
            if counters["errors"] >= 3 and counters["done"] == 0:
                return
            try:
                study_episode(eid, stage)
                with guard:
                    counters["done"] += 1
            except Exception as exc:
                with guard:
                    counters["errors"] += 1
                _set(error=str(exc)[:200])
            _set(done=counters["done"], errors=counters["errors"])

        with ThreadPoolExecutor(max_workers=3) as pool:
            list(pool.map(one, todo))
        if stage == "solo" and counters["done"]:
            try:
                insights.refresh_auto_rules()   # los patrones detectados se recalculan con la estructura recién clasificada
            except Exception:
                pass
    except Exception as exc:
        _set(error=str(exc)[:200])
    finally:
        _set(running=False, phase="fin")


# ---------- estudio de la cuenta ----------
def _med(vals):
    vals = [v for v in vals if v is not None]
    return round(statistics.median(vals), 2) if vals else None


def account_stats(data):
    views = sorted(r["views"] for r in data if r.get("views"))
    q = lambda p: views[min(len(views) - 1, int(p * len(views)))] if views else None
    out = {"videos": len(data), "vistas": {"min": views[0], "p25": q(.25), "mediana": q(.5), "p75": q(.75), "p90": q(.9), "max": views[-1]} if views else None}
    series = {}
    for r in data:
        series.setdefault(r["series"] or "sin serie", []).append(r)
    def serie_block(v):
        tot = lambda key: sum(x.get(key) or 0 for x in v)
        src = {}
        for k, lab in insights.SOURCE_LABELS.items():
            vals = [x["sources"].get(k) for x in v if x.get("sources") and x["sources"].get(k) is not None]
            if vals:
                src[lab] = round(statistics.fmean(vals), 1)
        dates = sorted(str(x["published_at"])[:10] for x in v if x.get("published_at"))
        fol = [x.get("new_followers") for x in v if x.get("new_followers") is not None]
        return {"n": len(v), "primer_video": dates[0] if dates else None, "ultimo_video": dates[-1] if dates else None,
                "mediana_vistas": _med([x["views"] for x in v]), "mediana_para_ti_pct": _med([x["m"].get("fyp_pct") for x in v]),
                "mediana_completo_pct": _med([x["m"].get("full_watch_pct") for x in v]), "mediana_ret14_pct": _med([x["m"].get("ret14") for x in v]),
                "seguidores_nuevos": {"total": sum(fol), "mediana_por_video": _med(fol), "videos_con_dato": len(fol)} if fol else "sin dato",
                "totales": {"vistas": tot("views"), "me_gusta": tot("likes"), "comentarios": tot("comments"), "compartidos": tot("shares"), "guardados": tot("saves")},
                "por_100_vistas_mediana": {"me_gusta": _med([x["m"].get("like_rate") for x in v]), "comentarios": _med([x["m"].get("comment_rate") for x in v]),
                                           "compartidos": _med([x["m"].get("share_rate") for x in v]), "guardados": _med([x["m"].get("save_rate") for x in v])},
                "origen_publico_medio_pct": src,
                "curva_retencion_media": [{"s": c["t"], "pct": round(c["pct"], 1), "n": c["n"]} for c in insights.avg_curve(v)]}
    out["por_serie"] = {k: serie_block(v) for k, v in series.items()}
    out["seguidores_nuevos_cuenta"] = {"total": sum(x.get("new_followers") or 0 for x in data), "videos_con_dato": sum(1 for x in data if x.get("new_followers") is not None)}
    out["cronologia"] = [{"fecha": str(x["published_at"])[:16], "serie": x["series"], "vistas": x["views"], "para_ti_pct": x.get("fyp_pct")}
                         for x in sorted((x for x in data if x.get("published_at")), key=lambda x: x["published_at"])]
    for key in ("franja", "finde", "dur_tramo", "hook_type", "dilema_type", "open_loop"):
        g = {}
        for ok in ("views", "fyp_pct", "full_watch_pct"):
            for name, med, n in insights.group_median(data, key, ok, minimum=2):
                g.setdefault(name, {"n": n})[f"mediana_{ok}"] = round(med, 2)
        if g:
            out[f"por_{key}"] = g
    src = {}
    for k in insights.SOURCE_LABELS:
        vals = [r["sources"].get(k) for r in data if r.get("sources") and r["sources"].get(k) is not None]
        if vals:
            src[insights.SOURCE_LABELS[k]] = round(statistics.fmean(vals), 1)
    out["origen_publico_medio_pct"] = src
    out["curva_retencion_media"] = [{"s": c["t"], "pct": round(c["pct"], 1), "n": c["n"]} for c in insights.avg_curve(data)]
    chron = sorted((r for r in data if r.get("published_at") and r.get("views")), key=lambda r: r["published_at"])
    if len(chron) >= 6:
        k = len(chron) // 3
        parts = {"primer_tercio": chron[:k], "tercio_medio": chron[k:2 * k], "ultimo_tercio": chron[2 * k:]}
        out["tendencia_por_tercios"] = {name: {"desde": str(g[0]["published_at"])[:10], "hasta": str(g[-1]["published_at"])[:10], "videos": len(g),
                                               "mediana_vistas": _med([r["views"] for r in g]), "mediana_para_ti_pct": _med([r["m"].get("fyp_pct") for r in g]),
                                               "series": {sr: sum(1 for r in g if r["series"] == sr) for sr in sorted({r["series"] for r in g})}}
                                        for name, g in parts.items()}
    rank = sorted((r for r in data if r.get("views")), key=lambda r: -r["views"])
    row = lambda r: {"titulo": r["title"], "serie": r["series"], "vistas": r["views"], "para_ti_pct": r.get("fyp_pct"), "completo_pct": r["m"].get("full_watch_pct")}
    out["top5"], out["bottom5"] = [row(r) for r in rank[:5]], [row(r) for r in rank[-5:]]
    out["patrones_estadisticos"] = [i["text"] for i in insights.generate_insights(data)]
    return out


def account_study():
    data = [r for r in insights.rows() if not insights.missing(r) and r.get("views")]
    if len(data) < 3:
        raise ValueError("Hacen falta al menos 3 vídeos completos")
    raw = analyzer._ask(ACCOUNT_SYSTEM, json.dumps(account_stats(data), ensure_ascii=False, default=str), max_tokens=3000, model=MODEL)

    def pts(k, n):
        return [{"punto": str(x["punto"]).strip(), "evidencia": str(x.get("evidencia", "")).strip()} for x in raw.get(k) or []
                if isinstance(x, dict) and str(x.get("punto", "")).strip()][:n]
    res = {"resumen": str(raw.get("resumen") or "").strip(), "fortalezas": pts("fortalezas", 6), "debilidades": pts("debilidades", 6),
           "series": [{"serie": str(x["serie"]).strip(), "lectura": str(x.get("lectura", "")).strip()} for x in raw.get("series") or [] if isinstance(x, dict) and x.get("serie")][:8],
           "audiencia": str(raw.get("audiencia") or "").strip(), "retencion": str(raw.get("retencion") or "").strip(), "tendencia": str(raw.get("tendencia") or "").strip(),
           "vacios": [str(x).strip() for x in raw.get("vacios") or [] if str(x).strip()][:6], "n": len(data), "at": datetime.now(timezone.utc).isoformat()}
    db.save_settings({"study_account": res})
    return res


# ---------- estudio final (vídeos + cuenta) ----------
def summarize():
    """Estudio final: junta el estudio de cada vídeo y el de la cuenta."""
    data = [r for r in insights.rows() if (r.get("study") or {}).get("veredicto") and not insights.missing(r)]
    if len(data) < 3:
        raise ValueError("Hacen falta al menos 3 vídeos con los 3 estudios hechos")
    data.sort(key=lambda r: -(r.get("views") or 0))
    table = [{"titulo": r["title"], "serie": r["series"], "vistas": r.get("views"), "para_ti_pct": r.get("fyp_pct"),
              "veredicto": r["study"]["veredicto"], "resumen": r["study"]["resumen"], "aprendizaje": r["study"]["aprendizaje"],
              "confianza": r["study"]["confianza"]} for r in data[:80]]
    manual = [x["text"] for x in db.query("SELECT text FROM rules WHERE source = 'manual' AND active")]
    auto = [i["text"] for i in insights.generate_insights(insights.rows())]
    _st = db.get_settings()
    raw = analyzer._ask(SUMMARY_SYSTEM, json.dumps({"estudio_por_video": table, "estudio_de_la_cuenta": db.get_settings().get("study_account") or "no disponible", "patrones_numericos": auto, "reglas_manuales": manual,
                                                    "duracion_fija": f"El dueño fija la duración en {_st['duration_min']}-{_st['duration_max']} s (monetización). No redactes ninguna regla que proponga otra duración total; las reglas sobre cuándo cae el giro o el dilema deben caber dentro de esa duración."}, ensure_ascii=False),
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
               "n": len(data), "con_cuenta": bool(db.get_settings().get("study_account")), "at": datetime.now(timezone.utc).isoformat()}
    rules = [r for r in raw.get("reglas") or [] if isinstance(r, dict) and str(r.get("text", "")).strip()][:8]
    db.save_settings({"study_summary": summary})
    db.query("DELETE FROM rules WHERE source = 'claude'")
    for r in rules:
        conf = r.get("confidence") if r.get("confidence") in ("débil", "hipótesis", "probable") else "hipótesis"
        n = analyzer.to_int(r.get("evidence_n")) or len(data)
        db.query("INSERT INTO rules(text, source, evidence_n, confidence) VALUES (%s, 'claude', %s, %s)",
                 (str(r["text"]).strip(), n, conf))
    return summary, len(rules)
