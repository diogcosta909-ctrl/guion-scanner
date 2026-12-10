import base64
import io
import json
import os
import re

import anthropic
from PIL import Image

from curve import curve_from_image

MODEL = os.environ.get("CLAUDE_MODEL", "claude-haiku-5-5")
WPS_DEFAULT = float(os.environ.get("WPS", "2.4"))
LINE_RE = re.compile(r"^\s*L(\d+)\s+([^:]+):\s*(.+?)\s*$", re.MULTILINE)

_client = None


def client():
    global _client
    if _client is None:
        _client = anthropic.Anthropic()
    return _client


def to_num(v):
    """Convierte lo que devuelva Claude (2756, "2,756", "2.8K", "21.12%") en número, o None."""
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    m = re.search(r"-?\d+(?:[.,]\d+)?", str(v).replace(" ", ""))
    if not m:
        return None
    txt, rest = m.group(0), str(v).replace(" ", "")[m.end():m.end() + 1].upper()
    if "," in txt and "." not in txt and len(txt.split(",")[1]) == 3 and rest not in ("K", "M"):
        txt = txt.replace(",", "")
    num = float(txt.replace(",", "."))
    return num * {"K": 1_000, "M": 1_000_000}.get(rest, 1)


def to_int(v):
    if isinstance(v, str) and re.fullmatch(r"\s*\d{1,3}(\.\d{3})+\s*", v):
        v = v.replace(".", "")
    n = to_num(v)
    return None if n is None else int(round(n))


def to_seconds(v):
    """Acepta 14, "14", "0:14", "1:02" o "00:01:02" y devuelve segundos."""
    if isinstance(v, str) and ":" in v:
        try:
            parts = [float(x) for x in v.strip().split(":")]
        except ValueError:
            return None
        total = 0.0
        for p in parts:
            total = total * 60 + p
        return total
    return to_num(v)


def clean_ai(ai):
    """Normaliza la clasificación de Claude para que los números de línea sean enteros."""
    ai = ai if isinstance(ai, dict) else {}
    out = {k: ai.get(k) for k in ("hook_type", "dilema_type", "notes") if isinstance(ai.get(k), str)}
    for k in ("hook_line", "reveal_line", "dilema_line"):
        out[k] = to_int(ai.get(k))
    ll = ai.get("lesson_lines")
    ll = [to_int(x) for x in ll] if isinstance(ll, list) and len(ll) == 2 else None
    out["lesson_lines"] = ll if ll and None not in ll else None
    gl = ai.get("gag_lines")
    out["gag_lines"] = [g for g in (to_int(x) for x in gl) if g is not None] if isinstance(gl, list) else []
    out["open_loop"] = bool(ai.get("open_loop"))
    return out


def parse_script(text):
    return [
        {"n": int(m.group(1)), "speaker": m.group(2).strip(), "text": m.group(3)}
        for m in LINE_RE.finditer(text)
    ]


def _json_from(text):
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end == -1:
        raise ValueError("La respuesta de Claude no trae JSON")
    return json.loads(text[start:end + 1])


def _ask(system, content, max_tokens=1500, model=None, extra=None):
    """Pide JSON a Claude. Si viene cortado o sin JSON, reintenta con más margen y un recordatorio.
    `extra` puede ser un dict (o una lista de dicts a probar por orden) con parámetros opcionales de la API."""
    cands = (extra if isinstance(extra, list) else [extra]) if extra else []
    last, rejected = "", []
    for attempt, mt in enumerate((max_tokens, min(max_tokens * 2, 20000) if cands else max_tokens * 2)):
        kw = dict(model=model or MODEL, max_tokens=mt,
                  system=system + ("\n\nIMPORTANTE: responde ÚNICAMENTE con el objeto JSON pedido, sin texto antes ni después, sin ``` y sin explicaciones." if attempt else ""),
                  messages=[{"role": "user", "content": content}])
        msg = None
        for ex in list(cands) + [None]:
            try:
                msg = client().messages.create(**kw, **(ex or {}))
                break
            except anthropic.BadRequestError as exc:
                if ex is None:
                    raise
                rejected.append(f"{list(ex)[0]} rechazado: {str(exc)[:90]}")
                cands = [c for c in cands if c is not ex]
        text = "".join(b.text for b in msg.content if b.type == "text")
        try:
            return _json_from(text)
        except ValueError:
            kinds = [b.type for b in msg.content]
            out = getattr(getattr(msg, "usage", None), "output_tokens", "?")
            last = f"parada={getattr(msg, 'stop_reason', '?')}, bloques={kinds}, tokens_salida={out}, texto={text[:120]!r}" + (f", {rejected[-1]}" if rejected else "")
        except json.JSONDecodeError as exc:
            last = f"JSON roto ({exc.msg}), parada={getattr(msg, 'stop_reason', '?')}"
    raise ValueError(f"La respuesta de Claude no trae JSON válido ({last})")


CLASSIFY_SYSTEM = """Analizas guiones de vídeos cortos virales (TikTok). Las líneas se numeran L01, L02…
Responde SOLO con un JSON con estas claves:
- hook_type: "frase_que_duele" | "pregunta" | "accion" | "leccion" | "humor" | "otro"
- hook_line: número de la línea que funciona como gancho
- reveal_line: número de la línea donde llega el giro emocional (el motivo o la verdad que golpea), o null si no hay
- lesson_lines: [primera, última] de las líneas de la mini-lección o truco, o null
- gag_lines: lista de números de línea que son gags o humor puro
- dilema_type: "moral" | "practico" | "emocional" | "ninguno"
- dilema_line: número de la línea del dilema final, o null
- open_loop: true si el gancho abre un misterio que el final resuelve
- notes: una frase con lo más importante
Usa solo números de línea que existan. No inventes."""


def classify_script(lines):
    body = "\n".join(f"L{l['n']:02d} {l['speaker']}: {l['text']}" for l in lines)
    return clean_ai(_ask(CLASSIFY_SYSTEM, body))


def build_features(lines, duration_s=None, ai=None):
    n_words = sum(len(l["text"].split()) for l in lines)
    if duration_s:
        dur, source = float(duration_s), "real"
    else:
        dur, source = n_words / WPS_DEFAULT, "estimada"
    feats = {
        "n_lines": len(lines),
        "n_words": n_words,
        "duration_s": round(dur, 1),
        "duration_source": source,
        "ai": clean_ai(ai) if ai else {},
    }
    if not n_words:
        return feats

    start_t, acc = {}, 0
    for l in lines:
        start_t[l["n"]] = acc / n_words * dur
        acc += len(l["text"].split())

    def t_of(n):
        return round(start_t[n], 1) if n in start_t else None

    def words_in(a, b):
        return sum(len(l["text"].split()) for l in lines if a <= l["n"] <= b)

    ai = clean_ai(ai)
    timing = {}
    if ai.get("hook_line") is not None:
        timing["hook_t"] = t_of(ai["hook_line"])
    if ai.get("reveal_line") is not None:
        timing["reveal_t"] = t_of(ai["reveal_line"])
    if ai.get("dilema_line") is not None:
        timing["dilema_t"] = t_of(ai["dilema_line"])
    ll = ai.get("lesson_lines")
    if isinstance(ll, list) and len(ll) == 2:
        timing["lesson_s"] = round(words_in(ll[0], ll[1]) / n_words * dur, 1)
    gags = [g for g in ai.get("gag_lines") or [] if g in start_t]
    if gags:
        timing["gag_s"] = round(sum(words_in(g, g) for g in gags) / n_words * dur, 1)
    feats["timing"] = {k: v for k, v in timing.items() if v is not None}
    return feats


ANALYTICS_SYSTEM = """Lees capturas de TikTok Studio (métricas y curva de retención) de UN vídeo.
Responde SOLO con un JSON con estas claves. Pon null en lo que no se vea con claridad. NO estimes ni inventes nada.
- views, likes, comments, shares, saves, new_followers: números enteros (2.8K = 2800 solo si la captura solo da ese valor)
- avg_watch_s: tiempo promedio de visualización en segundos
- full_watch_pct: porcentaje que vio el vídeo completo
- fyp_pct: porcentaje de tráfico de "Para ti"
- duration_s: duración del vídeo en segundos si se ve
- retention: lista de {"t": segundo, "pct": porcentaje}. Incluye CADA punto con etiqueta (por ejemplo "0:14 53%" -> {"t":14,"pct":53}).
  Si hay un gráfico de retención sin todas las etiquetas, lee la curva con los ejes cada 2 segundos aproximadamente (porcentaje entero) y empieza en t=0. Lista vacía si no hay gráfico.
  Si hay varias capturas, une los puntos sin repetir segundos.
- sources: porcentajes de "Fuentes de tráfico" / origen del público, como {"for_you": %, "following": %, "profile": %, "search": %, "sound": %, "other": %} (Para ti, Siguiendo, Perfil personal, Buscar, Sonido, Otros). Pon null en las que no aparezcan; null entero si no hay esa pantalla
- revenue: dinero ganado por el vídeo (recompensas / ingresos estimados) como número, sin símbolo; null si no aparece
- retention_pointer: el punto con etiqueta bajo el deslizador del gráfico de retención, p. ej. "00:46 (37%)" -> {"t":46,"pct":37}; null si no hay
- caption: el título o descripción del vídeo tal como se lee en la captura (null si no aparece)
- published: fecha y hora de publicación que sale bajo la miniatura (p. ej. "Publicado el 19 nov 2026, 13:23"), en formato "YYYY-MM-DD HH:MM" con la hora tal cual se ve (24 h); si falta la hora o la fecha, null
- cover_text: el texto grande escrito en la miniatura/portada del vídeo (p. ej. "ABUELA PARTE 8"), null si no se lee"""


def _jpeg_b64(img):
    img = img.copy()
    img.thumbnail((1568, 1568))
    if img.mode != "RGB":
        img = img.convert("RGB")
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=88)
    return base64.standard_b64encode(buf.getvalue()).decode()


def _prepare_image(data):
    """Una captura alta de TikTok Studio se parte en trozos con solape para que no pierda resolución."""
    img = Image.open(io.BytesIO(data))
    w, h = img.size
    if h <= 2.4 * w:
        return [_jpeg_b64(img)]
    step, tall = int(1.9 * w), int(2.2 * w)
    out, y = [], 0
    while y < h:
        out.append(_jpeg_b64(img.crop((0, y, w, min(h, y + tall)))))
        if y + tall >= h:
            break
        y += step
    return out


def extract_analytics(images, duration_hint=None):
    content = [
        {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": b64}}
        for d in images for b64 in _prepare_image(d)
    ]
    content.append({"type": "text", "text": "Extrae los datos de estas capturas."})
    raw = _ask(ANALYTICS_SYSTEM, content, max_tokens=3500)
    data = {k: to_int(raw.get(k)) for k in ("views", "likes", "comments", "shares", "saves", "new_followers")}
    data.update({k: to_num(raw.get(k)) for k in ("full_watch_pct", "fyp_pct")})
    data.update({k: to_seconds(raw.get(k)) for k in ("avg_watch_s", "duration_s")})
    ret = []
    for p in raw.get("retention") or []:
        t, pct = (to_seconds(p.get("t")), to_num(p.get("pct"))) if isinstance(p, dict) else (None, None)
        t = None if t is None else int(round(t))
        if t is not None and pct is not None:
            ret.append({"t": t, "pct": pct})
    data["retention"] = sorted({p["t"]: p for p in ret}.values(), key=lambda p: p["t"])
    ptr = raw.get("retention_pointer") if isinstance(raw.get("retention_pointer"), dict) else {}
    pointer = (to_seconds(ptr.get("t")), to_num(ptr.get("pct"))) if ptr else (None, None)
    pointer = pointer if None not in pointer else None
    dur = data.get("duration_s") or duration_hint
    data["retention_src"] = "claude" if data["retention"] else None
    if dur:
        for d in images:
            try:
                curve = curve_from_image(d, dur, [pointer] if pointer else [])
            except Exception:
                curve = None
            if not curve:
                continue
            ok = curve[0]["pct"] >= 90 and curve[-1]["pct"] <= curve[0]["pct"]
            if pointer and 0 <= int(round(pointer[0])) < len(curve):
                ok = ok and abs(curve[int(round(pointer[0]))]["pct"] - pointer[1]) <= 8
            if ok:
                data["retention"], data["retention_src"] = curve, "pixeles"
                break
    src = raw.get("sources") if isinstance(raw.get("sources"), dict) else {}
    src = {k: to_num(src.get(k)) for k in ("for_you", "following", "profile", "search", "sound", "other")}
    data["sources"] = {k: v for k, v in src.items() if v is not None} or None
    if data["sources"] and data["sources"].get("for_you") is not None and data.get("fyp_pct") is None:
        data["fyp_pct"] = data["sources"]["for_you"]
    data["revenue"] = to_num(raw.get("revenue"))
    data["cover_text"] = str(raw.get("cover_text") or "").strip() or None
    data["caption"] = str(raw.get("caption") or "").strip() or None
    data["published"] = str(raw.get("published") or "").strip() or None
    return data


def ping():
    msg = client().messages.create(model=MODEL, max_tokens=20,
                                   messages=[{"role": "user", "content": "Responde solo: ok"}])
    return "".join(b.text for b in msg.content if b.type == "text").strip()


def span_times(lines, dur, first, last):
    """Segundo de inicio y de fin (estimados por palabras) de las líneas first..last."""
    total = sum(len(l["text"].split()) for l in lines)
    if not total or not dur:
        return None
    before = sum(len(l["text"].split()) for l in lines if l["n"] < first)
    through = sum(len(l["text"].split()) for l in lines if l["n"] <= last)
    return before / total * dur, through / total * dur
