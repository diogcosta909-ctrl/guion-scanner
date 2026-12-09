import base64
import io
import json
import os
import re

import anthropic
from PIL import Image

MODEL = os.environ.get("CLAUDE_MODEL", "claude-haiku-5-5")
WPS_DEFAULT = float(os.environ.get("WPS", "2.4"))
LINE_RE = re.compile(r"^\s*L(\d+)\s+([^:]+):\s*(.+?)\s*$", re.MULTILINE)

_client = None


def client():
    global _client
    if _client is None:
        _client = anthropic.Anthropic()
    return _client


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


def _ask(system, content, max_tokens=1500):
    msg = client().messages.create(
        model=MODEL,
        max_tokens=max_tokens,
        system=system,
        messages=[{"role": "user", "content": content}],
    )
    return _json_from("".join(b.text for b in msg.content if b.type == "text"))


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
    return _ask(CLASSIFY_SYSTEM, body)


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
        "ai": ai or {},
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

    ai = ai or {}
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
- retention: lista de {"t": segundo, "pct": porcentaje} con CADA punto que se lea en la captura (por ejemplo "0:14 53%" -> {"t":14,"pct":53}); lista vacía si no hay"""


def _prepare_image(data):
    img = Image.open(io.BytesIO(data))
    img.thumbnail((1600, 1600))
    if img.mode != "RGB":
        img = img.convert("RGB")
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=85)
    return base64.standard_b64encode(buf.getvalue()).decode()


def extract_analytics(images):
    content = [
        {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": _prepare_image(d)}}
        for d in images
    ]
    content.append({"type": "text", "text": "Extrae los datos de estas capturas."})
    data = _ask(ANALYTICS_SYSTEM, content)
    ret = []
    for p in data.get("retention") or []:
        try:
            ret.append({"t": int(p["t"]), "pct": float(p["pct"])})
        except (KeyError, TypeError, ValueError):
            continue
    data["retention"] = sorted({p["t"]: p for p in ret}.values(), key=lambda p: p["t"])
    return data
