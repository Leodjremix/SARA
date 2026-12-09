from __future__ import annotations

from pathlib import Path

import pandas as pd


SUPPORTED = {".csv", ".xlsx", ".parquet"}


def read_dataset(path: str | Path) -> pd.DataFrame:
    path = Path(path)
    suffix = path.suffix.lower()
    if suffix == ".csv":
        try:
            return pd.read_csv(path, low_memory=False)
        except UnicodeDecodeError:
            return pd.read_csv(path, encoding="latin-1", low_memory=False)
    if suffix == ".xlsx":
        return pd.read_excel(path)
    if suffix == ".parquet":
        return pd.read_parquet(path)
    raise ValueError("Formato non supportato. Usa CSV, XLSX o Parquet.")


def profile_dataset(df: pd.DataFrame) -> dict:
    columns = []
    for name in df.columns:
        series = df[name]
        numeric = pd.api.types.is_numeric_dtype(series)
        unique = int(series.nunique(dropna=True))
        columns.append({
            "name": str(name),
            "dtype": str(series.dtype),
            "numeric": bool(numeric),
            "missing": int(series.isna().sum()),
            "missing_pct": round(float(series.isna().mean() * 100), 2),
            "unique": unique,
        })
    lower = {c["name"].lower(): c["name"] for c in columns}
    time_col = next((lower[x] for x in ("time", "duration", "followup", "follow_up", "survival_time") if x in lower), None)
    event_col = next((lower[x] for x in ("event", "status", "death", "outcome") if x in lower), None)
    rows = int(len(df))
    event_values = []
    event_count = None
    if event_col:
        values = df[event_col].dropna().unique().tolist()
        try:
            event_values = sorted([v.item() if hasattr(v, "item") else v for v in values], key=float)
            event_count = int(pd.to_numeric(df[event_col], errors="coerce").fillna(0).sum())
        except (TypeError, ValueError):
            event_values = sorted([str(v) for v in values])
    return {
        "rows": rows,
        "columns_count": len(columns),
        "columns": columns,
        "suggested_time": time_col,
        "suggested_event": event_col,
        "event_values": event_values[:20],
        "event_count_if_binary": event_count,
        "memory_mb": round(float(df.memory_usage(deep=True).sum() / 1024**2), 1),
    }


def suggested_roles(columns: list[dict]) -> dict:
    roles = {"pollutants": [], "socioeconomic": [], "clinical": [], "geography": [], "additional": []}
    for col in columns:
        name = col["name"].lower()
        if any(x in name for x in ("pm25", "pm2.5", "pm10", "no2", "no_2", "pollut", "smog")):
            role = "pollutants"
        elif any(x in name for x in ("income", "tax", "ses", "educ", "istr", "invalid", "socio")):
            role = "socioeconomic"
        elif any(x in name for x in ("age", "sex", "sesso", "flag_", "diabet", "hypert", "obes", "disease", "clinical", "diag")):
            role = "clinical"
        elif any(x in name for x in ("lat", "lon", "lng", "coord", "zone", "zona", "geo", "dist")):
            role = "geography"
        else:
            role = "additional"
        roles[role].append(col["name"])
    return roles


def column_values(df: pd.DataFrame, name: str, limit: int = 20) -> list:
    if name not in df.columns:
        raise ValueError("Colonna non trovata.")
    series = df[name].dropna()
    values = series.unique().tolist()
    if len(values) > limit:
        raise ValueError(f"La colonna contiene più di {limit} valori distinti; scegli una variabile evento binaria.")
    output = []
    for value in values:
        if hasattr(value, "item"):
            value = value.item()
        if not isinstance(value, (str, int, float, bool)):
            value = str(value)
        output.append(value)
    return sorted(output, key=str)
