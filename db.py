import os
from contextlib import closing

import psycopg2
import psycopg2.extras

SCHEMA = """
CREATE TABLE IF NOT EXISTS series (
  id SERIAL PRIMARY KEY,
  name TEXT UNIQUE NOT NULL,
  created_at TIMESTAMPTZ DEFAULT now()
);
CREATE TABLE IF NOT EXISTS episodes (
  id SERIAL PRIMARY KEY,
  series_id INT NOT NULL REFERENCES series(id) ON DELETE CASCADE,
  title TEXT NOT NULL,
  script TEXT NOT NULL,
  duration_s REAL,
  published_at TIMESTAMPTZ,
  features JSONB NOT NULL DEFAULT '{}',
  created_at TIMESTAMPTZ DEFAULT now()
);
CREATE TABLE IF NOT EXISTS snapshots (
  id SERIAL PRIMARY KEY,
  episode_id INT NOT NULL REFERENCES episodes(id) ON DELETE CASCADE,
  label TEXT,
  taken_at TIMESTAMPTZ DEFAULT now(),
  views INT, likes INT, comments INT, shares INT, saves INT,
  avg_watch_s REAL, full_watch_pct REAL, new_followers INT, fyp_pct REAL,
  retention JSONB NOT NULL DEFAULT '[]',
  raw JSONB
);
CREATE INDEX IF NOT EXISTS snapshots_episode_idx ON snapshots(episode_id);
ALTER TABLE episodes ADD COLUMN IF NOT EXISTS pred JSONB;
ALTER TABLE episodes ADD COLUMN IF NOT EXISTS external_id TEXT;
ALTER TABLE episodes ADD COLUMN IF NOT EXISTS cover BYTEA;
ALTER TABLE episodes ADD COLUMN IF NOT EXISTS cover_type TEXT;
ALTER TABLE episodes ADD COLUMN IF NOT EXISTS tiktok_id TEXT;
ALTER TABLE snapshots ADD COLUMN IF NOT EXISTS revenue REAL;
ALTER TABLE episodes ADD COLUMN IF NOT EXISTS study JSONB;
ALTER TABLE episodes ADD COLUMN IF NOT EXISTS study_sig TEXT;
ALTER TABLE episodes ADD COLUMN IF NOT EXISTS study_at TIMESTAMPTZ;
ALTER TABLE snapshots ADD COLUMN IF NOT EXISTS sources JSONB;
UPDATE episodes e SET tiktok_id = (SELECT raw->>'video_id' FROM snapshots s WHERE s.episode_id = e.id AND s.label = 'metricool'
                                   AND raw->>'video_id' IS NOT NULL ORDER BY taken_at DESC LIMIT 1) WHERE e.tiktok_id IS NULL;
CREATE UNIQUE INDEX IF NOT EXISTS episodes_external_idx ON episodes(external_id) WHERE external_id IS NOT NULL;
ALTER TABLE series ADD COLUMN IF NOT EXISTS bible TEXT NOT NULL DEFAULT '';
ALTER TABLE generations ADD COLUMN IF NOT EXISTS status TEXT NOT NULL DEFAULT 'done';
ALTER TABLE generations ADD COLUMN IF NOT EXISTS error TEXT NOT NULL DEFAULT '';
ALTER TABLE series ADD COLUMN IF NOT EXISTS guide TEXT NOT NULL DEFAULT '';
ALTER TABLE series ADD COLUMN IF NOT EXISTS guide_orig TEXT NOT NULL DEFAULT '';
ALTER TABLE series ADD COLUMN IF NOT EXISTS guide_review JSONB;
ALTER TABLE series ADD COLUMN IF NOT EXISTS guide_at TIMESTAMPTZ;
ALTER TABLE series ADD COLUMN IF NOT EXISTS guide_winners JSONB NOT NULL DEFAULT '{}';
ALTER TABLE episodes ADD COLUMN IF NOT EXISTS frame0 JSONB;
ALTER TABLE script_edits ADD COLUMN IF NOT EXISTS kind TEXT NOT NULL DEFAULT 'guion';
ALTER TABLE episodes ADD COLUMN IF NOT EXISTS exp JSONB;
ALTER TABLE episodes ADD COLUMN IF NOT EXISTS pub JSONB;
ALTER TABLE generations ADD COLUMN IF NOT EXISTS exp JSONB;
ALTER TABLE series ADD COLUMN IF NOT EXISTS guide_rules TEXT NOT NULL DEFAULT '';
ALTER TABLE series ADD COLUMN IF NOT EXISTS guide_forbidden TEXT NOT NULL DEFAULT '';
ALTER TABLE series ADD COLUMN IF NOT EXISTS guide_story TEXT NOT NULL DEFAULT '';
CREATE TABLE IF NOT EXISTS captures (
  id SERIAL PRIMARY KEY,
  episode_id INT NOT NULL REFERENCES episodes(id) ON DELETE CASCADE,
  taken_at TIMESTAMPTZ DEFAULT now(),
  img BYTEA NOT NULL
);
CREATE INDEX IF NOT EXISTS captures_episode_idx ON captures(episode_id);
CREATE TABLE IF NOT EXISTS breakdowns (
  episode_id INT PRIMARY KEY REFERENCES episodes(id) ON DELETE CASCADE,
  status TEXT NOT NULL DEFAULT 'proceso',
  data JSONB,
  error TEXT,
  paso TEXT,
  updated_at TIMESTAMPTZ DEFAULT now()
);
CREATE TABLE IF NOT EXISTS rules (
  id SERIAL PRIMARY KEY,
  text TEXT NOT NULL,
  source TEXT NOT NULL,
  evidence_n INT NOT NULL DEFAULT 0,
  confidence TEXT NOT NULL DEFAULT 'débil',
  active BOOLEAN NOT NULL DEFAULT true,
  created_at TIMESTAMPTZ DEFAULT now()
);
CREATE TABLE IF NOT EXISTS generations (
  id SERIAL PRIMARY KEY,
  series_id INT REFERENCES series(id) ON DELETE SET NULL,
  idea TEXT,
  variants JSONB NOT NULL,
  created_at TIMESTAMPTZ DEFAULT now()
);
CREATE TABLE IF NOT EXISTS experiments (
  id SERIAL PRIMARY KEY,
  name TEXT NOT NULL,
  a TEXT NOT NULL,
  b TEXT NOT NULL,
  metric TEXT NOT NULL DEFAULT 'ret5',
  active BOOLEAN NOT NULL DEFAULT true,
  created_at TIMESTAMPTZ DEFAULT now()
);
CREATE TABLE IF NOT EXISTS script_edits (
  id SERIAL PRIMARY KEY,
  series_id INT REFERENCES series(id) ON DELETE CASCADE,
  generation_id INT,
  dia INT,
  original TEXT NOT NULL,
  final TEXT NOT NULL,
  changes JSONB NOT NULL DEFAULT '[]',
  lessons JSONB NOT NULL DEFAULT '[]',
  created_at TIMESTAMPTZ DEFAULT now()
);
CREATE TABLE IF NOT EXISTS settings (
  key TEXT PRIMARY KEY,
  value JSONB NOT NULL
);
"""

DEFAULTS = {
    "duration_min": 62,
    "duration_max": 68,
    "reveal_max_s": 30,
    "lesson_max_s": 15,
    "variants": 3,
    "checklist": "\n".join([
        "Gancho en el segundo 0: frase que duele o pregunta, en segunda persona",
        "Giro emocional antes del segundo 30",
        "Una lección o truco concreto y corto",
        "Cero relleno: cada línea avanza la lección o la tensión",
        "Cierra sin resolver, con un dilema sin respuesta correcta",
        "Opciones del dilema cortas (máximo 25 caracteres)",
        "Nada repetido de episodios anteriores",
    ]),
}


def connect():
    conn = psycopg2.connect(os.environ["DATABASE_URL"])
    conn.autocommit = True
    return conn


def init():
    with closing(connect()) as conn, conn.cursor() as cur:
        cur.execute("SELECT pg_advisory_lock(827301)")
        try:
            cur.execute(SCHEMA)
        finally:
            cur.execute("SELECT pg_advisory_unlock(827301)")


def query(sql, params=(), one=False):
    with closing(connect()) as conn, conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute(sql, params)
        if cur.description is None:
            return None
        rows = cur.fetchall()
        return (rows[0] if rows else None) if one else rows


def json_(value):
    return psycopg2.extras.Json(value)


def get_settings():
    out = dict(DEFAULTS)
    for r in query("SELECT key, value FROM settings"):
        out[r["key"]] = r["value"]
    return out


def save_settings(values):
    for k, v in values.items():
        query("INSERT INTO settings(key, value) VALUES (%s, %s) ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value",
              (k, json_(v)))
