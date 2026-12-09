FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    MPLBACKEND=Agg \
    OMP_NUM_THREADS=2

WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends libgomp1 \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt \
    && pip install --no-cache-dir --no-deps xgboost==2.1.3 dice-ml==0.12.0 \
    && mkdir -p framework/static/vendor \
    && cp /usr/local/lib/python3.11/site-packages/plotly/package_data/plotly.min.js framework/static/vendor/plotly.min.js \
    && pip uninstall -y plotly
COPY framework ./framework
RUN python -c "from pathlib import Path; from urllib.request import urlretrieve; import hashlib, base64; root = Path('framework/static/vendor'); js = root / 'leaflet.js'; urlretrieve('https://unpkg.com/leaflet@1.9.4/dist/leaflet.js', js); assert base64.b64encode(hashlib.sha256(js.read_bytes()).digest()).decode() == '20nQCchB9co0qIjJZRGuk2/Z9VM+kNiyxNV1lvTlZBo='; urlretrieve('https://unpkg.com/leaflet@1.9.4/dist/leaflet.css', root / 'leaflet.css')"
RUN mkdir -p /app/storage/datasets /app/storage/runs

EXPOSE 5000
CMD ["python", "-m", "framework.app"]
