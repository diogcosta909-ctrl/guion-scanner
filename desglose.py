"""Desglose completo de un vídeo: audio (ElevenLabs Scribe, tiempo de cada palabra) + imagen (un fotograma por segundo
y cortes de plano) + lectura de la IA cruzada con la curva de retención. Deja el tiempo real de cada línea del guion."""
import base64
import difflib
import json
import os
import re
import subprocess
import tempfile
import threading

import analyzer
import db
import insights

STT_URL = "https://api.elevenlabs.io/v1/speech-to-text"
MAX_FRAMES = 90


def _ffmpeg():
    import imageio_ffmpeg
    return imageio_ffmpeg.get_ffmpeg_exe()


def _run(args, timeout=240):
    return subprocess.run([_ffmpeg(), "-hide_banner", *args], capture_output=True, timeout=timeout)


def duration(path):
    err = _run(["-i", path]).stderr.decode("utf-8", "ignore")
    m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", err)
    return (int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))) if m else None


def extract_audio(path, out):
    r = _run(["-y", "-i", path, "-vn", "-ac", "1", "-ar", "16000", "-b:a", "48k", out])
    return r.returncode == 0 and os.path.exists(out) and os.path.getsize(out) > 1000


def scene_cuts(path):
    """Segundos en los que cambia el plano."""
    err = _run(["-i", path, "-vf", "select='gt(scene,0.30)',showinfo", "-an", "-f", "null", "-"]).stderr.decode("utf-8", "ignore")
    out, last = [], -1.0
    for m in re.finditer(r"pts_time:([\d.]+)", err):
        t = float(m.group(1))
        if t - last >= 0.4:      # un mismo corte puede marcar dos fotogramas seguidos
            out.append(round(t, 2))
            last = t
    return out


def extract_frames(path, folder):
    """Un fotograma por segundo, pequeño. Devuelve [(segundo, bytes_jpeg)]."""
    _run(["-y", "-i", path, "-vf", "fps=1,scale=320:-2", "-q:v", "7", os.path.join(folder, "f_%04d.jpg")])
    out = []
    for name in sorted(os.listdir(folder)):
        if name.startswith("f_") and name.endswith(".jpg"):
            with open(os.path.join(folder, name), "rb") as fh:
                out.append((int(name[2:6]) - 1, fh.read()))
    return out[:MAX_FRAMES]


def transcribe(mp3_path):
    """Palabras con su segundo de inicio y fin (ElevenLabs Scribe)."""
    import requests
    key = os.environ.get("ELEVENLABS_API_KEY")
    if not key:
        raise RuntimeError("falta la variable ELEVENLABS_API_KEY en Railway")
    with open(mp3_path, "rb") as fh:
        r = requests.post(STT_URL, headers={"xi-api-key": key}, files={"file": ("audio.mp3", fh, "audio/mpeg")}, timeout=300,
                          data={"model_id": os.environ.get("ELEVENLABS_STT_MODEL", "scribe_v2"), "language_code": "es", "diarize": "true",
                                "tag_audio_events": "false", "timestamps_granularity": "word"})
    if r.status_code != 200:
        raise RuntimeError(f"ElevenLabs respondió {r.status_code}: {r.text[:200]}")
    words = []
    for w in r.json().get("words") or []:
        if w.get("type", "word") == "word" and w.get("start") is not None and (w.get("text") or "").strip():
            words.append({"text": w["text"].strip(), "start": float(w["start"]), "end": float(w.get("end") or w["start"]), "speaker": w.get("speaker_id")})
    return words


def _tok(s):
    return re.findall(r"[a-záéíóúñü0-9]+", (s or "").lower())


def align(script, words, dur):
    """Tiempo real de cada línea del guion: casa las palabras del guion con las transcritas. Devuelve (líneas, % de palabras casadas)."""
    lines = analyzer.parse_script(script or "")
    a, owner = [], []
    for i, l in enumerate(lines):
        for t in _tok(l["text"]):
            a.append(t)
            owner.append(i)
    b, bt = [], []
    for w in words:
        for t in _tok(w["text"]):
            b.append(t)
            bt.append((w["start"], w["end"]))
    if not a or not b:
        return [], 0.0
    got = [[] for _ in lines]
    for blk in difflib.SequenceMatcher(None, a, b, autojunk=False).get_matching_blocks():
        for k in range(blk.size):
            got[owner[blk.a + k]].append(bt[blk.b + k])
    matched = sum(len(g) for g in got)
    out = []
    for l, g in zip(lines, got):
        out.append({"n": l["n"], "who": l.get("speaker") or "", "text": l["text"],
                    "a": round(min(x[0] for x in g), 2) if g else None, "b": round(max(x[1] for x in g), 2) if g else None,
                    "casadas": len(g), "palabras": len(_tok(l["text"]))})
    # líneas sin ninguna palabra casada: se colocan entre sus vecinas
    for i, o in enumerate(out):
        if o["a"] is None:
            prev = next((out[j]["b"] for j in range(i - 1, -1, -1) if out[j]["b"] is not None), 0.0)
            nxt = next((out[j]["a"] for j in range(i + 1, len(out)) if out[j]["a"] is not None), dur or prev)
            o["a"], o["b"], o["estimada"] = round(prev, 2), round(max(prev, nxt), 2), True
    t = 0.0
    for o in out:      # siempre hacia delante
        o["a"] = max(o["a"], t)
        o["b"] = max(o["b"], o["a"])
        t = o["a"]
    return out, matched / len(a)


FRAMES_SYSTEM = """Recibes fotogramas de un vídeo vertical de TikTok, uno por segundo, cada uno precedido de su segundo. Describe SOLO lo que se ve, sin interpretar la historia. Responde solo JSON:
{"planos":[{"t":0,"se_ve":"máximo 14 palabras: qué hay en pantalla y qué hace","texto":"texto escrito visible (rótulos, subtítulos, hoja) o \\"\\"","quien":"personajes visibles o \\"\\""}]}
Un elemento por fotograma, en el mismo orden y con el mismo segundo."""

ANALISIS_SYSTEM = """Eres el analista de retención de una cuenta de TikTok de series POV. Recibes el DESGLOSE EXACTO de un vídeo: cada línea del guion con su segundo real de inicio y fin y el % de público que quedaba al empezar y al acabar; los cortes de plano; lo que se ve cada segundo; y medidas (silencios, ritmo, reparto de voces). Cruza audio, imagen y curva. No inventes: cita siempre segundo y línea (L##). Si no hay curva, dilo y analiza solo ritmo e imagen. Un vídeo solo da indicios, no causas. Responde solo JSON:
{"resumen":"2-3 frases: qué hace este vídeo con la atención",
 "primeros_5s":"qué se oye y qué se ve en los 5 primeros segundos, y cuánta gente queda",
 "fugas":[{"s":12,"linea":"L05","se_oye":"...","se_ve":"...","por_que":"hipótesis breve"}],
 "sostiene":[{"s":30,"linea":"L11","que":"qué retiene ahí (audio o imagen)"}],
 "imagen":"ritmo de planos: cuántos cortes, tramos con el mismo plano demasiado tiempo (segundos), texto en pantalla",
 "cambios":["hasta 4 cambios concretos para el siguiente vídeo, con segundo o línea"]}
Máximo 4 fugas y 3 puntos que sostienen."""


def describe_frames(frames):
    out = []
    for i in range(0, len(frames), 24):
        content = []
        for t, jpg in frames[i:i + 24]:
            content.append({"type": "text", "text": f"Segundo {t}:"})
            content.append({"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": base64.b64encode(jpg).decode()}})
        raw = analyzer._ask(FRAMES_SYSTEM, content, max_tokens=3500)
        for p in raw.get("planos") or []:
            if isinstance(p, dict) and analyzer.to_num(p.get("t")) is not None:
                out.append({"t": int(analyzer.to_num(p["t"])), "se_ve": str(p.get("se_ve") or "")[:160], "texto": str(p.get("texto") or "")[:120], "quien": str(p.get("quien") or "")[:80]})
    return out


def measures(lines, words, cuts, dur):
    m = {"duracion": round(dur, 2) if dur else None, "cortes": len(cuts)}
    if dur:
        m["cortes_por_10s"] = round(len(cuts) / dur * 10, 1)
        m["cortes_primeros_5s"] = len([c for c in cuts if c <= 5])
        bounds = [0.0] + list(cuts) + [dur]
        planos = [b - a for a, b in zip(bounds, bounds[1:])]
        m["plano_mas_largo_s"] = round(max(planos), 1)
        m["plano_medio_s"] = round(sum(planos) / len(planos), 1)
    if words:
        m["primera_palabra_s"] = round(words[0]["start"], 2)
        m["palabras"] = len(words)
        if dur:
            m["palabras_por_segundo"] = round(len(words) / dur, 2)
        gaps = [(round(a["end"], 1), round(b["start"] - a["end"], 1)) for a, b in zip(words, words[1:]) if b["start"] - a["end"] >= 0.7]
        m["silencios"] = [{"s": s, "dura": g} for s, g in gaps][:12]
        m["silencio_total_s"] = round(sum(g for _, g in gaps), 1)
    if lines:
        por = {}
        for l in lines:
            por[l["who"] or "?"] = por.get(l["who"] or "?", 0) + max(0.0, l["b"] - l["a"])
        tot = sum(por.values()) or 1
        m["voces_pct"] = {k: round(v / tot * 100) for k, v in sorted(por.items(), key=lambda x: -x[1])}
        m["linea_media_s"] = round(sum(l["b"] - l["a"] for l in lines) / len(lines), 1)
    return m


def analyse(ep, lines, cuts, planos, m, ret):
    def pct(t):
        v = insights.ret_at(ret, t) if ret else None
        return None if v is None else round(v)
    payload = {"titulo": ep["title"], "medidas": m, "cortes_de_plano_s": cuts,
               "lineas": [{"linea": f"L{l['n']:02d}", "quien": l["who"], "texto": l["text"], "inicio_s": l["a"], "fin_s": l["b"],
                           "publico_al_empezar_pct": pct(l["a"]), "publico_al_acabar_pct": pct(l["b"])} for l in lines],
               "lo_que_se_ve": [{"s": p["t"], "se_ve": p["se_ve"], "texto": p["texto"]} for p in planos],
               "curva": "sin curva de retención" if not ret else {str(t): pct(t) for t in (1, 2, 3, 5, 10, 15, 20, 30, 40, 50, 60) if pct(t) is not None}}
    raw = analyzer._ask(ANALISIS_SYSTEM, json.dumps(payload, ensure_ascii=False), max_tokens=2500, model=getattr(analyzer, "GEN_MODEL", None))
    return {"resumen": str(raw.get("resumen") or "")[:600], "primeros_5s": str(raw.get("primeros_5s") or "")[:500],
            "fugas": [x for x in raw.get("fugas") or [] if isinstance(x, dict)][:4], "sostiene": [x for x in raw.get("sostiene") or [] if isinstance(x, dict)][:3],
            "imagen": str(raw.get("imagen") or "")[:500], "cambios": [str(x)[:260] for x in raw.get("cambios") or []][:4]}


def _set(eid, status, data=None, error=None, paso=None):
    db.query("""INSERT INTO breakdowns(episode_id, status, data, error, paso) VALUES (%s, %s, %s, %s, %s)
                ON CONFLICT (episode_id) DO UPDATE SET status = EXCLUDED.status, data = COALESCE(EXCLUDED.data, breakdowns.data),
                error = EXCLUDED.error, paso = EXCLUDED.paso, updated_at = now()""",
             (eid, status, db.json_(data) if data is not None else None, error, paso))


def process(eid, path):
    """Hace el desglose completo de un mp4 ya guardado en disco y lo deja en la tabla breakdowns."""
    tmp = tempfile.mkdtemp(prefix="desg_")
    try:
        ep = db.query("SELECT id, title, script, duration_s FROM episodes WHERE id = %s", (eid,), one=True)
        row = next((r for r in insights.rows() if r["id"] == eid), None) or {}
        ret = row.get("retention") or []
        _set(eid, "proceso", paso="audio")
        dur = duration(path)
        if not dur:
            raise RuntimeError("no pude leer el vídeo (¿es un mp4?)")
        mp3 = os.path.join(tmp, "a.mp3")
        words = transcribe(mp3) if extract_audio(path, mp3) else []
        lines, cov = align(ep["script"], words, dur)
        _set(eid, "proceso", paso="imagen")
        cuts = scene_cuts(path)
        frames = extract_frames(path, tmp)
        planos = describe_frames(frames) if frames else []
        m = measures(lines, words, cuts, dur)
        m["guion_casado_pct"] = round(cov * 100)
        _set(eid, "proceso", paso="análisis")
        try:
            an = analyse(ep, lines, cuts, planos, m, ret)
        except Exception as exc:
            an = {"resumen": f"No pude redactar el análisis: {str(exc)[:160]}", "primeros_5s": "", "fugas": [], "sostiene": [], "imagen": "", "cambios": []}
        fiable = cov >= 0.6 and len(lines) >= 3
        data = {"lines": lines if fiable else [], "lines_all": lines, "words": [[w["text"], round(w["start"], 2), round(w["end"], 2)] for w in words],
                "cuts": cuts, "planos": planos, "medidas": m, "analisis": an, "fiable": fiable,
                "transcripcion": " ".join(w["text"] for w in words)[:4000]}
        _set(eid, "ok", data=data)
        if not ep["duration_s"] or abs(ep["duration_s"] - dur) > 2:
            db.query("UPDATE episodes SET duration_s = %s WHERE id = %s", (int(round(dur)), eid))
    except Exception as exc:
        _set(eid, "error", error=str(exc)[:400])
    finally:
        for root, _, files in os.walk(tmp):
            for f in files:
                try:
                    os.remove(os.path.join(root, f))
                except OSError:
                    pass
        for p in (path,):
            try:
                os.remove(p)
            except OSError:
                pass
        try:
            os.rmdir(tmp)
        except OSError:
            pass


def start(eid, blob):
    fd, path = tempfile.mkstemp(prefix="vid_", suffix=".mp4")
    with os.fdopen(fd, "wb") as fh:
        fh.write(blob)
    _set(eid, "proceso", paso="en cola")
    threading.Thread(target=process, args=(eid, path), daemon=True).start()


def get(eid):
    return db.query("SELECT status, data, error, paso, updated_at FROM breakdowns WHERE episode_id = %s", (eid,), one=True)


def parts():
    """Lo que el generador aprende de los vídeos desglosados: medidas de ritmo e imagen frente a retención."""
    rows = {r["id"]: r for r in insights.sin_duplicados(insights.rows())}
    items = []
    for b in db.query("SELECT episode_id, data FROM breakdowns WHERE status = 'ok'"):
        r, m = rows.get(b["episode_id"]), (b["data"] or {}).get("medidas") or {}
        if not r or not m.get("duracion"):
            continue
        r5 = insights.ret_at(r.get("retention"), 5) if insights.curve_state(r) == "verificada" else None
        items.append({"t": r["title"][:60], "views": r.get("views"), "r5": r5, "full": r["m"].get("full_watch_pct"), "m": m,
                      "cambios": ((b["data"] or {}).get("analisis") or {}).get("cambios") or []})
    if len(items) < 2:
        return []
    items.sort(key=lambda i: -(i["views"] or 0))
    out = "DESGLOSE REAL DE TUS VÍDEOS (medido en el vídeo publicado: audio e imagen), de más a menos vistas. Úsalo para el ritmo de líneas y de planos:\n"
    for i in items[:8]:
        m = i["m"]
        out += (f"- «{i['t']}»" + (f" · {i['views']:.0f} vistas" if i["views"] else "") + (f" · queda {i['r5']:.0f} % a los 5 s" if i["r5"] is not None else "")
                + f": primera palabra en el s {m.get('primera_palabra_s')}, {m.get('palabras_por_segundo')} palabras/s, línea media {m.get('linea_media_s')} s, "
                  f"{m.get('cortes_por_10s')} cortes de plano cada 10 s ({m.get('cortes_primeros_5s')} en los 5 primeros), plano más largo {m.get('plano_mas_largo_s')} s, "
                  f"voces {m.get('voces_pct')}\n")
    ult = [c for i in items[:3] for c in i["cambios"][:2]]
    if ult:
        out += "Cambios que pidió el análisis de los vídeos más vistos:\n" + "\n".join(f"  · {c}" for c in ult[:6])
    return [out]
