from __future__ import annotations

import time
import shutil
from multiprocessing import Process

from . import db
from .pipeline import execute_run
from .settings import POLL_SECONDS, RUNS, ensure_storage


def main() -> None:
    ensure_storage()
    db.init_db()
    db.recover_interrupted_runs()
    print("SMC worker avviato", flush=True)
    while True:
        run = db.claim_run()
        if run is None:
            time.sleep(POLL_SECONDS)
            continue
        dataset = db.get_dataset(run["dataset_id"])
        if not dataset:
            db.update_run(run["id"], status="failed", stage="Errore", error="Dataset non trovato.")
            continue
        run["dataset"] = dataset
        print(f"Elaboro run {run['id']}", flush=True)
        process = Process(target=execute_run, args=(run,), name=f"smc-run-{run['id']}")
        process.start()
        while process.is_alive():
            process.join(timeout=0.5)
            current = db.get_run(run["id"])
            if current and current["status"] == "cancelling":
                process.terminate()
                process.join(timeout=5)
                if process.is_alive() and hasattr(process, "kill"):
                    process.kill()
                    process.join(timeout=2)
                shutil.rmtree(RUNS / run["id"], ignore_errors=True)
                db.finalize_cancel(run["id"], "Worker ha terminato il processo di training e rimosso gli artefatti parziali.")
                break
        process.join()
        current = db.get_run(run["id"])
        if current and current["status"] == "cancelling":
            shutil.rmtree(RUNS / run["id"], ignore_errors=True)
            db.finalize_cancel(run["id"], "Esecuzione arrestata prima del completamento.")
        elif current and current["status"] == "running" and process.exitcode not in (0, None):
            db.update_run(run["id"], status="failed", stage="Errore", error=f"Il processo di training è terminato (codice {process.exitcode}).")


if __name__ == "__main__":
    main()
