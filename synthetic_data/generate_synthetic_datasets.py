"""Create deterministic, fully synthetic survival datasets for framework checks."""
from __future__ import annotations

import csv
import math
import random
from pathlib import Path


OUT = Path(__file__).resolve().parent
SEED = 20261123


def write_csv(path: Path, rows: list[dict]) -> None:
    with path.open("w", newline="", encoding="utf-8-sig") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def synthesize_subjects(n: int, rng: random.Random, *, repeated: bool) -> list[dict]:
    rows: list[dict] = []
    groups = ["north", "central", "coastal", "upland"]
    group_effect = {"north": 0.10, "central": 0.0, "coastal": 0.24, "upland": -0.14}
    event_count = 0

    for subject in range(n):
        group = groups[subject % len(groups)]
        feature_a = rng.gauss(0, 1)
        feature_b = 0.72 * feature_a + rng.gauss(0, 0.62)
        feature_c = rng.uniform(0, 1)
        clinical = int(rng.random() < 0.28)
        social = rng.gauss(0, 1)
        age_proxy = rng.triangular(22, 88, 54)
        treatment = "arm_b" if rng.random() < 0.42 else "arm_a"

        log_hazard = (0.36 * feature_a + 0.24 * feature_b - 0.22 * feature_c
                      + 0.62 * clinical + 0.18 * social
                      + 0.012 * (age_proxy - 55) + group_effect[group]
                      + (0.12 if treatment == "arm_b" else 0.0))
        event_time = rng.expovariate(0.00058 * math.exp(log_hazard))
        censor_time = rng.uniform(420, 2200)
        observed_time = max(1, round(min(event_time, censor_time), 1))
        event = event_time <= censor_time
        event_count += int(event)

        # Deliberately generic names: the dashboard must rely on user mappings,
        # not on pollutant, age, event, district, or coordinate name heuristics.
        if not repeated:
            measurements = 1
        else:
            measurements = 3

        for visit in range(measurements):
            jitter = lambda scale: rng.gauss(0, scale) if repeated else 0.0
            row = {
                "case_ref": f"S{subject + 1:05d}",
                "time_until_status": observed_time,
                "status_code": "reached" if event else "not_reached",
                "signal_blue": round(feature_a + jitter(0.12), 5),
                "signal_green": round(feature_b + jitter(0.14), 5),
                "signal_amber": round(feature_c + jitter(0.04), 5),
                "dimension_01": round(social + jitter(0.10), 5),
                "dimension_02": round(age_proxy + jitter(0.6), 3),
                "class_marker": "present" if clinical else "absent",
                "stratum_key": group,
                "allocation_tag": treatment,
                "coordinate_alpha": round(49.2 + rng.uniform(-0.12, 0.12), 6),
                "coordinate_beta": round(7.4 + rng.uniform(-0.18, 0.18), 6),
                "visit_index": visit + 1,
            }
            if rng.random() < 0.025:
                row["signal_blue"] = ""
            if rng.random() < 0.018:
                row["dimension_01"] = ""
            if rng.random() < 0.012:
                row["class_marker"] = ""
            rows.append(row)

    rng.shuffle(rows)
    return rows


def main() -> None:
    rng = random.Random(SEED)
    single = synthesize_subjects(1600, rng, repeated=False)
    repeated = synthesize_subjects(700, rng, repeated=True)
    write_csv(OUT / "synthetic_survival_generic_schema.csv", single)
    write_csv(OUT / "synthetic_survival_repeated_records.csv", repeated)
    print(f"Created {len(single)} single-record rows and {len(repeated)} repeated-record rows in {OUT}")


if __name__ == "__main__":
    main()
