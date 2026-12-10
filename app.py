import hmac
import os
from zoneinfo import ZoneInfo

from flask import Flask, Response, flash, redirect, render_template, request, url_for
from jinja2 import Undefined
from werkzeug.exceptions import HTTPException

import analyzer
import db

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY") or os.environ.get("ADMIN_PASSWORD") or "sin-clave"
app.config["MAX_CONTENT_LENGTH"] = 25 * 1024 * 1024
TZ = ZoneInfo("Europe/Andorra")
MAX_IMAGES = 6

if os.environ.get("DATABASE_URL"):
    db.init()


@app.template_filter("local")
def local(dt):
    return dt.astimezone(TZ).strftime("%d/%m %H:%M") if dt else "—"


def _missing(v):
    return v is None or isinstance(v, Undefined)


@app.template_filter("num")
def num(v, nd=0):
    if _missing(v):
        return "—"
    return f"{v:,.{nd}f}".replace(",", ".") if nd == 0 else f"{v:.{nd}f}"


@app.template_filter("unit")
def unit(v, nd=0, suffix=""):
    return "—" if _missing(v) else f"{num(v, nd)} {suffix}".strip()


@app.before_request
def auth():
    if request.path == "/health":
        return None
    pw = os.environ.get("ADMIN_PASSWORD")
    if not pw:
        return Response("Falta la variable ADMIN_PASSWORD", 503)
    a = request.authorization
    if not a or not hmac.compare_digest((a.password or "").encode(), pw.encode()):
        return Response("Acceso", 401, {"WWW-Authenticate": 'Basic realm="guion-scanner"'})


@app.errorhandler(413)
def too_big(_):
    return Response("Archivo demasiado grande (máximo 25 MB). Sube capturas, no el vídeo.", 413,
                    mimetype="text/plain; charset=utf-8")


@app.errorhandler(Exception)
def fail(exc):
    if isinstance(exc, HTTPException):
        return exc
    app.logger.exception("Error interno")
    return Response(f"Error interno: {type(exc).__name__}: {exc}", 500, mimetype="text/plain; charset=utf-8")


@app.get("/health")
def health():
    return "ok"


@app.get("/")
def index():
    eps = db.query("""
        SELECT e.id, e.title, s.name AS series, e.features, e.created_at,
               sn.views, sn.avg_watch_s, sn.full_watch_pct, sn.taken_at
        FROM episodes e
        JOIN series s ON s.id = e.series_id
        LEFT JOIN LATERAL (
            SELECT * FROM snapshots WHERE episode_id = e.id ORDER BY taken_at DESC LIMIT 1
        ) sn ON true
        ORDER BY e.created_at DESC""")
    return render_template("index.html", eps=eps)


def _series_names():
    return [r["name"] for r in db.query("SELECT name FROM series ORDER BY name")]


def _analyze(script, duration_s):
    lines = analyzer.parse_script(script)
    ai = None
    if lines:
        try:
            ai = analyzer.classify_script(lines)
        except Exception as exc:
            flash(f"No pude clasificar el guion con Claude: {exc}")
    return analyzer.build_features(lines, duration_s, ai), len(lines)


@app.route("/nuevo", methods=["GET", "POST"])
def nuevo():
    if request.method == "GET":
        return render_template("nuevo.html", series=_series_names())
    f = request.form
    series, title, script = f.get("series", "").strip(), f.get("title", "").strip(), f.get("script", "").strip()
    if not (series and title and script):
        flash("Faltan serie, título o guion.")
        return render_template("nuevo.html", series=_series_names()), 400
    try:
        duration = float(f["duration_s"]) if f.get("duration_s") else None
    except ValueError:
        flash("La duración debe ser un número en segundos.")
        return render_template("nuevo.html", series=_series_names()), 400
    features, n_lines = _analyze(script, duration)
    if not n_lines:
        flash("No encuentro líneas con el formato «L01 Personaje: texto».")
        return render_template("nuevo.html", series=_series_names()), 400
    sid = db.query(
        "INSERT INTO series(name) VALUES (%s) ON CONFLICT (name) DO UPDATE SET name = EXCLUDED.name RETURNING id",
        (series,), one=True)["id"]
    published = f.get("published_at") or None
    row = db.query(
        """INSERT INTO episodes(series_id, title, script, duration_s, published_at, features)
           VALUES (%s, %s, %s, %s, (%s)::timestamp AT TIME ZONE 'Europe/Andorra', %s) RETURNING id""",
        (sid, title, script, duration, published, db.json_(features)), one=True)
    return redirect(url_for("episodio", eid=row["id"]))


def _get_episode(eid):
    ep = db.query(
        "SELECT e.*, s.name AS series FROM episodes e JOIN series s ON s.id = e.series_id WHERE e.id = %s",
        (eid,), one=True)
    if not ep:
        return None
    ep["snapshots"] = db.query("SELECT * FROM snapshots WHERE episode_id = %s ORDER BY taken_at", (eid,))
    return ep


@app.get("/e/<int:eid>")
def episodio(eid):
    ep = _get_episode(eid)
    if not ep:
        return "No existe ese episodio", 404
    return render_template("episodio.html", ep=ep)


@app.post("/e/<int:eid>/analitica")
def analitica(eid):
    ep = _get_episode(eid)
    if not ep:
        return "No existe ese episodio", 404
    files = [f for f in request.files.getlist("capturas") if f.filename][:MAX_IMAGES]
    if not files:
        flash("Sube al menos una captura.")
        return redirect(url_for("episodio", eid=eid))
    try:
        data = analyzer.extract_analytics([f.read() for f in files])
    except Exception as exc:
        flash(f"No pude leer las capturas: {exc}")
        return redirect(url_for("episodio", eid=eid))
    k = lambda name: data.get(name)
    db.query(
        """INSERT INTO snapshots(episode_id, label, views, likes, comments, shares, saves,
               avg_watch_s, full_watch_pct, new_followers, fyp_pct, retention, raw)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
        (eid, request.form.get("label") or "otro", k("views"), k("likes"), k("comments"), k("shares"),
         k("saves"), k("avg_watch_s"), k("full_watch_pct"), k("new_followers"), k("fyp_pct"),
         db.json_(data["retention"]), db.json_(data)))
    if k("duration_s") and not ep["duration_s"]:
        db.query("UPDATE episodes SET duration_s = %s WHERE id = %s", (k("duration_s"), eid))
        _rebuild(eid)
    return redirect(url_for("episodio", eid=eid))


def _rebuild(eid, reclassify=False):
    ep = db.query("SELECT script, duration_s, features FROM episodes WHERE id = %s", (eid,), one=True)
    if reclassify:
        features, _ = _analyze(ep["script"], ep["duration_s"])
    else:
        features = analyzer.build_features(
            analyzer.parse_script(ep["script"]), ep["duration_s"], (ep["features"] or {}).get("ai"))
    db.query("UPDATE episodes SET features = %s WHERE id = %s", (db.json_(features), eid))


@app.post("/e/<int:eid>/reanalizar")
def reanalizar(eid):
    if not db.query("SELECT 1 FROM episodes WHERE id = %s", (eid,), one=True):
        return "No existe ese episodio", 404
    _rebuild(eid, reclassify=True)
    return redirect(url_for("episodio", eid=eid))
