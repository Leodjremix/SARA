"""Generate fictional survival records for the SARA Taranto demo."""
import math
import random

from generate_synthetic_datasets import OUT, write_csv


SEED = 20261207
N = 3600
# Approximate map anchors. No addresses, station observations or real subjects.
ZONES = (
    ("Tamburi", 40.489, 17.226),
    ("Borgo", 40.471, 17.244),
    ("Tre Carrare", 40.463, 17.255),
    ("Solito", 40.467, 17.270),
    ("Paolo VI", 40.525, 17.270),
    ("Talsano", 40.405, 17.275),
)


def clamp(value, lower, upper):
    return min(upper, max(lower, value))


def generate():
    rng = random.Random(SEED)
    for i in range(N):
        zone, lat, lon = ZONES[i % len(ZONES)]
        age = round(clamp(rng.gauss(61, 15), 18, 94))
        male = rng.random() < 0.48
        deprivation = clamp(rng.gauss(0, 1), -3, 3)
        common = rng.gauss(0, 1)
        pm25 = clamp(14 + 2.8 * common + rng.gauss(0, 2), 5, 33)
        pm10 = clamp(pm25 + 11 + rng.gauss(0, 4), pm25, 55)
        no2 = clamp(23 + 5.2 * common + rng.gauss(0, 5), 5, 62)
        so2 = clamp(3 + 0.8 * common + rng.gauss(0, 1), 0.3, 11)
        smoking = rng.choices(["never", "former", "current"], [52, 29, 19])[0]
        bmi = clamp(rng.gauss(26.5, 4.1), 17, 44)
        diabetes = int(rng.random() < clamp(0.10 + 0.004 * (age - 55) + 0.012 * (bmi - 26), 0.02, 0.45))
        copd = int(rng.random() < clamp(0.055 + 0.003 * (age - 55) + 0.10 * (smoking == "current"), 0.01, 0.38))
        exposed = int(pm25 >= 15)
        log_hazard = (
            0.037 * (age - 60) + 0.22 * male + 0.045 * (pm25 - 14)
            + 0.009 * (no2 - 23) + 0.34 * diabetes + 0.57 * copd
            + 0.32 * (smoking == "current") + 0.12 * deprivation
        )
        event_day = max(1, math.ceil(rng.expovariate(math.exp(log_hazard) / 4200)))
        censor_day = rng.randint(760, 3650)
        yield {
            "subject_id": f"TA-SYN-{i + 1:05d}",
            "time": min(event_day, censor_day),
            "event": int(event_day <= censor_day),
            "age": age, "sex": "male" if male else "female",
            "district_demo": zone,
            "latitude": round(lat + rng.uniform(-0.002, 0.002), 5),
            "longitude": round(lon + rng.uniform(-0.002, 0.002), 5),
            "PM25_expo_mean": "" if rng.random() < 0.025 else round(pm25, 2),
            "PM10_expo_mean": round(pm10, 2),
            "NO2_expo_mean": round(no2, 2),
            "SO2_expo_mean": round(so2, 2),
            "high_pm25_demo": exposed,
            "MEAN_INCOME_16_23": round(clamp(23500 - 3700 * deprivation + rng.gauss(0, 2400), 8500, 50000)),
            "deprivation_index": round(deprivation, 3),
            "bmi": "" if rng.random() < 0.018 else round(bmi, 1),
            "smoking_status": "" if rng.random() < 0.015 else smoking,
            "diabetes": diabetes, "copd": copd,
        }


if __name__ == "__main__":
    write_csv(OUT / "taranto_survival_synthetic.csv", list(generate()))
