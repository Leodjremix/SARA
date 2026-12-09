# SARA — Situation Awareness & Risk Analytics

SARA is a local web application for time-to-event analysis. It combines
cohort preparation, survival modelling, evaluation, model explanations,
territorial maps and interactive scenario exploration.

## Install from scratch

1. Install Docker with the Docker Compose plugin and start Docker.
2. Open a terminal in the folder containing compose.yaml.
3. Run the commands below.

```sh
docker compose up -d --build
docker compose ps
```

Open [SARA](http://127.0.0.1:5000/). The first build downloads the Python
dependencies and Leaflet. The browser serves Leaflet and Plotly from the
local application after installation. Compose creates the storage directory
on first launch and SARA initializes its SQLite database. The workspace
starts without imported datasets, models or runs. The read-only reference
library contains only the bundled synthetic examples.

Use `docker compose logs -f web worker` to investigate startup or job
problems. Use `docker compose down` to stop the services. The storage
directory is retained between restarts and must stay outside version control.

## First analysis with the Taranto demo

1. In **Dataset**, add **taranto_survival_synthetic.csv** from the local library
   or upload it from synthetic_data.
2. In **Configure analysis**, select the dataset. Set duration to **time**
   (days), event to **event**, and positive event value to **1**.
3. For a minimal run, choose **Custom configuration**, select **age**,
   **PM10_expo_mean**, and **NO2_expo_mean** as features, and choose **Cox PH**
   at baseline. These three demo columns are complete.
4. To explore more, choose **Epidemiology** under **Reference preset**.
   Add predictors and apply suggested imputation where appropriate. Encode
   selected categorical predictors with OneHotEncoder. In Analyses choose
   **district_demo** for subgroups and **latitude** / **longitude** for maps.
   Use WGS84 (EPSG:4326). Review the configuration before starting.
5. Start the pipeline. **Runs** shows progress and logs. Open **Results** when
   the run completes. Available tabs include charts, tables, maps, simulator
   and export. The simulator requires a compatible saved model.

See [Taranto demo mapping](synthetic_data/TARANTO_DEMO.txt) for more examples,
including SHAP, scenarios, RAP and landmark analysis. Generate the same CSV
again with `python synthetic_data/generate_taranto_demo.py`.
All subject records are fictional, including coordinates and outcomes. The
city and area names serve as geographic context for the demonstration.

## Main workflows

- **Dataset** profiles the input and lets you assign roles to columns.
- **Analyses** configures the options and availability of individual modules.
- **Configure analysis** sets the outcome, predictors, cohort, preprocessing,
  models and analyses. Mapping, imputation, encoding and scaling can be
  scoped to specific columns. A separate repeated-record demo is included.
- **Runs** tracks jobs and can stop active work. Results and generated files
  are stored in the workspace.
- **Results** supports interactive plots, model comparison, geography and
  export. What-if sliders recalculate model predictions for a test profile.
  DiCE looks for alternatives under the configured target and support checks.
  Simulated differences describe model output and do not establish causality.

## Local deployment and data handling

Compose publishes the application on loopback. Run it as a single-user local
workspace. It has no application login or per-user data isolation. An
internet-facing deployment would require a separate security design,
authentication and access controls.

The default map shows analytic overlays without downloading external tiles.
If you explicitly want OpenStreetMap tiles, set `SARA_ONLINE_MAP_TILES=1`
in an untracked .env file and recreate the web service. Your browser will
then request tiles from OpenStreetMap. These requests reveal the geographic
extent being viewed, so keep online tiles disabled for sensitive work.

Treat workspace data, logs, models and exports as potentially sensitive.
Some exported model objects and analysis artefacts can retain information
about training data. Only upload datasets you are permitted to process,
and share outputs only after reviewing their contents.
