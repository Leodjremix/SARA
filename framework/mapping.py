"""Heuristic auto-mapping engine for semantic variable clustering."""
from __future__ import annotations

import re


def suggest_semantic_mapping(profile: dict) -> dict:
    """Analyze dataset column names, dtypes and cardinalities to propose semantic clusters."""
    columns = profile.get("columns", [])
    clusters: dict[str, list[dict]] = {
        "pollutants": [],
        "socioeconomic": [],
        "clinical": [],
        "demographic": [],
        "geographic_area": [],
    }
    targets = {
        "time": None,
        "event": None,
        "subject_id": None,
        "latitude": None,
        "longitude": None,
        "treatment": None,
    }

    for col in columns:
        name = str(col.get("name", ""))
        low = name.lower()
        numeric = bool(col.get("numeric"))
        unique = int(col.get("unique", 0))

        # Targets & special roles
        if targets["time"] is None and numeric and re.search(r"^(time|duration|followup|follow_up|survival_time|tempo|giorni|days)$", low):
            targets["time"] = {"column": name, "confidence": "high"}
            continue
        if targets["event"] is None and unique == 2 and re.search(r"^(event|status|death|outcome|decesso|mort|esito)$", low):
            targets["event"] = {"column": name, "confidence": "high"}
            continue
        if targets["subject_id"] is None and re.search(r"(^id$|_id$|^id_|codicefiscale|patient.?id|subject.?id|cf$)", low):
            targets["subject_id"] = {"column": name, "confidence": "high"}
            continue
        if targets["latitude"] is None and numeric and re.search(r"(^lat$|latitude|latitudine|^y$|coord_y|northing)", low):
            targets["latitude"] = {"column": name, "confidence": "high"}
            continue
        if targets["longitude"] is None and numeric and re.search(r"(^lon$|^lng$|longitude|longitudine|^x$|coord_x|easting)", low):
            targets["longitude"] = {"column": name, "confidence": "high"}
            continue

        # Semantic clusters
        if numeric and re.search(r"(pm\s?2[._]?5|pm\s?10|no2|no_2|o3|ozone|so2|co2|pollut|inquin|expos|smog|aqi)", low):
            clusters["pollutants"].append({"column": name, "confidence": "high"})
        elif re.search(r"(income|reddito|tax|ses|depriva|educ|istr|livistr|invalid|socio|occup|disocc)", low):
            clusters["socioeconomic"].append({"column": name, "confidence": "high"})
        elif re.search(r"(^age$|_age$|^eta$|^età$|sesso|^sex$|gender|genere)", low):
            clusters["demographic"].append({"column": name, "confidence": "high"})
        elif re.search(r"(flag_|diabet|hypert|ipert|obes|dislip|cardio|fibrill|insuff|chronic|cronica|disease|patolog|comorb|clinic|diag)", low):
            clusters["clinical"].append({"column": name, "confidence": "high"})
        elif re.search(r"(den_asc|zona|zone|quartier|district|comune|area|region|sezione)", low):
            clusters["geographic_area"].append({"column": name, "confidence": "medium"})
        elif targets["treatment"] is None and unique == 2 and re.search(r"(treat|trattam|esposto|exposed|intervent)", low):
            targets["treatment"] = {"column": name, "confidence": "medium"}

    return {"targets": targets, "clusters": clusters}
