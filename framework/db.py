from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone

from .settings import DATABASE, ensure_storage


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@contextmanager
def connect():
    ensure_storage()
    conn = sqlite3.connect(DATABASE, timeout=30, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=30000")
    try:
        yield conn
    finally:
        conn.close()


def init_db() -> None:
    with connect() as conn:
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS datasets (
          id TEXT PRIMARY KEY, name TEXT NOT NULL, path TEXT NOT NULL,
          created_at TEXT NOT NULL, profile_json TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS runs (
          id TEXT PRIMARY KEY, dataset_id TEXT NOT NULL, status TEXT NOT NULL,
          stage TEXT NOT NULL, progress INTEGER NOT NULL DEFAULT 0,
          config_json TEXT NOT NULL, results_json TEXT NOT NULL DEFAULT '{}',
          logs_json TEXT NOT NULL DEFAULT '[]', error TEXT,
          created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
          FOREIGN KEY(dataset_id) REFERENCES datasets(id)
        );
        CREATE INDEX IF NOT EXISTS idx_runs_created ON runs(created_at DESC);
        CREATE TABLE IF NOT EXISTS analysis_definitions (
          id TEXT PRIMARY KEY, name TEXT NOT NULL, base_module TEXT NOT NULL,
          category TEXT NOT NULL, is_builtin INTEGER NOT NULL DEFAULT 0,
          definition_json TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        """)


def row_json(row: sqlite3.Row) -> dict:
    item = dict(row)
    for key in ("profile_json", "config_json", "results_json", "logs_json"):
        if key in item:
            target = key.removesuffix("_json")
            try:
                item[target] = json.loads(item.pop(key))
            except (TypeError, json.JSONDecodeError):
                item[target] = {}
    return item


def get_dataset(dataset_id: str) -> dict | None:
    with connect() as conn:
        row = conn.execute("SELECT * FROM datasets WHERE id=?", (dataset_id,)).fetchone()
    return row_json(row) if row else None


def list_datasets() -> list[dict]:
    with connect() as conn:
        rows = conn.execute("SELECT * FROM datasets ORDER BY created_at DESC").fetchall()
    return [row_json(row) for row in rows]


def add_dataset(dataset_id: str, name: str, path: str, profile: dict) -> None:
    with connect() as conn:
        conn.execute("INSERT INTO datasets VALUES (?, ?, ?, ?, ?)",
                     (dataset_id, name, path, utc_now(), json.dumps(profile)))


def update_dataset_profile(dataset_id: str, profile: dict) -> None:
    with connect() as conn:
        conn.execute("UPDATE datasets SET profile_json=? WHERE id=?", (json.dumps(profile), dataset_id))


def create_run(run_id: str, dataset_id: str, config: dict) -> None:
    now = utc_now()
    with connect() as conn:
        conn.execute("INSERT INTO runs (id,dataset_id,status,stage,progress,config_json,created_at,updated_at)"
                     " VALUES (?,?,?,?,?,?,?,?)",
                     (run_id, dataset_id, "queued", "In coda", 0, json.dumps(config), now, now))


def get_run(run_id: str) -> dict | None:
    with connect() as conn:
        row = conn.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
    return row_json(row) if row else None


def list_runs(limit: int = 30) -> list[dict]:
    with connect() as conn:
        rows = conn.execute("SELECT * FROM runs ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
    return [row_json(row) for row in rows]


def list_run_progress(limit: int = 30) -> list[dict]:
    with connect() as conn:
        rows = conn.execute(
            """SELECT id, dataset_id, status, stage, progress, error, created_at,
                      updated_at, config_json, logs_json,
                      json_object('metrics', json_extract(results_json, '$.metrics')) AS results_json
               FROM runs ORDER BY created_at DESC LIMIT ?""",
            (limit,),
        ).fetchall()
    return [row_json(row) for row in rows]


def claim_run() -> dict | None:
    with connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT id FROM runs WHERE status='queued' ORDER BY created_at LIMIT 1").fetchone()
        if not row:
            conn.execute("COMMIT")
            return None
        now = utc_now()
        changed = conn.execute("UPDATE runs SET status='running',stage='Avvio',progress=1,updated_at=?"
                               " WHERE id=? AND status='queued'", (now, row["id"])).rowcount
        conn.execute("COMMIT")
    return get_run(row["id"]) if changed else None


def recover_interrupted_runs() -> None:
    with connect() as conn:
        rows = conn.execute("SELECT id,status FROM runs WHERE status IN ('running','cancelling')").fetchall()
        if rows:
            now = utc_now()
            conn.execute("UPDATE runs SET status='queued', stage='Ripresa dopo riavvio', updated_at=? WHERE status='running'", (now,))
            conn.execute("UPDATE runs SET status='cancelled', stage='Interrotta', updated_at=? WHERE status='cancelling'", (now,))
    for row in rows:
        if row["status"] == "running":
            append_log(row["id"], "Worker riavviato: il job è stato rimesso in coda.", "warning")
        else:
            append_log(row["id"], "Worker riavviato durante l'arresto; esecuzione marcata come interrotta.", "warning")


def update_run(run_id: str, **values) -> None:
    allowed = {"status", "stage", "progress", "results_json", "logs_json", "error"}
    assignments, params = [], []
    for key, value in values.items():
        if key not in allowed:
            continue
        assignments.append(f"{key}=?")
        params.append(json.dumps(value) if key.endswith("_json") else value)
    if not assignments:
        return
    assignments.append("updated_at=?")
    params.extend([utc_now(), run_id])
    with connect() as conn:
        conn.execute(f"UPDATE runs SET {', '.join(assignments)} WHERE id=?", params)


def append_log(run_id: str, message: str, level: str = "info") -> None:
    run = get_run(run_id)
    if not run:
        return
    logs = run.get("logs", [])[-299:]
    logs.append({"at": utc_now(), "level": level, "message": message[:1000]})
    update_run(run_id, logs_json=logs)


def request_cancel(run_id: str) -> dict | None:
    with connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT status FROM runs WHERE id=?", (run_id,)).fetchone()
        if row is None:
            conn.execute("COMMIT")
            return None
        status = row["status"]
        if status == "queued":
            conn.execute("UPDATE runs SET status='cancelled',stage='Interrotta',updated_at=? WHERE id=?", (utc_now(), run_id))
        elif status == "running":
            conn.execute("UPDATE runs SET status='cancelling',stage='Arresto richiesto',updated_at=? WHERE id=?", (utc_now(), run_id))
        conn.execute("COMMIT")
    if status in {"queued", "running"}:
        append_log(run_id, "Arresto richiesto dall'utente." if status == "running" else "Esecuzione in coda annullata.", "warning")
    return get_run(run_id)


def finalize_cancel(run_id: str, message: str = "Esecuzione terminata.") -> None:
    update_run(run_id, status="cancelled", stage="Interrotta", error=None)
    append_log(run_id, message, "warning")


def delete_run(run_id: str) -> bool:
    with connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT status FROM runs WHERE id=?", (run_id,)).fetchone()
        if row is None or row["status"] in {"queued", "running", "cancelling"}:
            conn.execute("COMMIT")
            return False
        conn.execute("DELETE FROM runs WHERE id=?", (run_id,))
        conn.execute("COMMIT")
    return True


def seed_analysis_definitions(defaults: list[dict]) -> None:
    now = utc_now()
    from .catalog_schema import FIELDS as MODULE_FIELDS
    with connect() as conn:
        # The combined Cox HR/RAP card was split into two independently
        # configurable analyses; discard only that obsolete built-in definition.
        conn.execute("DELETE FROM analysis_definitions WHERE id='cox_hr_rap' AND is_builtin=1")
        for item in defaults:
            row = conn.execute("SELECT * FROM analysis_definitions WHERE id=?", (item["id"],)).fetchone()
            if not row:
                conn.execute(
                    "INSERT INTO analysis_definitions VALUES (?,?,?,?,?,?,?)",
                    (item["id"], item["name"], item["base_module"], item["category"],
                     1 if item.get("is_builtin", True) else 0, json.dumps(item, ensure_ascii=False), now),
                )
            elif item.get("is_builtin", True):
                try:
                    existing = json.loads(row["definition_json"])
                except (TypeError, json.JSONDecodeError):
                    existing = {}
                module = item["base_module"]
                allowed = {key for key, _label, _kind in MODULE_FIELDS.get(module, [])}
                migrated = {**item, **existing,
                    "id": item["id"], "name": item["name"], "base_module": module,
                    "category": item.get("category", "prestazioni"), "is_builtin": True,
                    "description": item.get("description", ""),
                    "required_roles": item.get("required_roles", []),
                    "params": {key: value for key, value in (existing.get("params") or {}).items() if key in allowed},
                    "schema_version": 5}
                migrated.pop("thresholds", None)
                if module != "custom_map_index":
                    migrated["formula"] = {"enabled": False, "expression": "", "output_label": ""}
                conn.execute("UPDATE analysis_definitions SET name=?, category=?, base_module=?, definition_json=?, updated_at=? WHERE id=?",
                    (migrated["name"], migrated["category"], module,
                     json.dumps(migrated, ensure_ascii=False), now, item["id"]))
        # Bring persisted custom variants forward with the same field allowlist as built-ins.
        for row in conn.execute("SELECT id, base_module, definition_json FROM analysis_definitions").fetchall():
            try:
                definition = json.loads(row["definition_json"])
            except (TypeError, json.JSONDecodeError):
                continue
            module = row["base_module"]
            if module not in MODULE_FIELDS:
                continue
            params = definition.get("params") or {}
            if not isinstance(params, dict):
                params = {}
            if module == "multidimensional_profile" and not params.get("features"):
                old_exposures = params.get("scenario_features") or []
                old_clinical = params.get("clinical_features") or []
                legacy_features = (old_exposures if isinstance(old_exposures, list) else []) + (
                    old_clinical if isinstance(old_clinical, list) else [])
                if legacy_features:
                    params["features"] = list(dict.fromkeys(legacy_features))
            definition["params"] = {key: value for key, value in params.items() if key in MODULE_FIELDS[module]}
            definition["schema_version"] = 5
            definition.pop("thresholds", None)
            if module != "custom_map_index":
                definition["formula"] = {"enabled": False, "expression": "", "output_label": ""}
            conn.execute("UPDATE analysis_definitions SET definition_json=?, updated_at=? WHERE id=?",
                         (json.dumps(definition, ensure_ascii=False), now, row["id"]))


def list_analysis_definitions() -> list[dict]:
    with connect() as conn:
        rows = conn.execute("SELECT * FROM analysis_definitions ORDER BY is_builtin DESC, category, name").fetchall()
    output = []
    for row in rows:
        try:
            data = json.loads(row["definition_json"])
        except (TypeError, json.JSONDecodeError):
            data = {}
        data.update({"id": row["id"], "name": row["name"], "base_module": row["base_module"],
                     "category": row["category"], "is_builtin": bool(row["is_builtin"]), "updated_at": row["updated_at"]})
        output.append(data)
    return output


def get_analysis_definition(analysis_id: str) -> dict | None:
    with connect() as conn:
        row = conn.execute("SELECT * FROM analysis_definitions WHERE id=?", (analysis_id,)).fetchone()
    if not row:
        return None
    data = json.loads(row["definition_json"])
    data.update({"id": row["id"], "name": row["name"], "base_module": row["base_module"],
                 "category": row["category"], "is_builtin": bool(row["is_builtin"]), "updated_at": row["updated_at"]})
    return data


def upsert_analysis_definition(definition: dict) -> dict:
    now = utc_now()
    with connect() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO analysis_definitions VALUES (?,?,?,?,?,?,?)",
            (definition["id"], definition["name"], definition["base_module"], definition["category"],
             1 if definition.get("is_builtin") else 0, json.dumps(definition, ensure_ascii=False), now),
        )
    return get_analysis_definition(definition["id"])


def delete_analysis_definition(analysis_id: str) -> bool:
    with connect() as conn:
        row = conn.execute("SELECT is_builtin FROM analysis_definitions WHERE id=?", (analysis_id,)).fetchone()
        if not row or row["is_builtin"]:
            return False
        conn.execute("DELETE FROM analysis_definitions WHERE id=?", (analysis_id,))
    return True
