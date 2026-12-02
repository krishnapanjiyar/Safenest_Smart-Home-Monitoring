# F2 cloud device service (APIs V1-V15, MQTT handler, state tracker, event bridge)
FROM python:3.12-slim-bookworm
RUN apt-get update && apt-get install -y --no-install-recommends curl && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY service/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY service/app ./app
COPY ui /ui
ENV F2_UI_FILE=/ui/index.html F2_DB_PATH=/data/f2.db
EXPOSE 8002
HEALTHCHECK --interval=15s --timeout=3s --start-period=10s CMD curl -fs http://localhost:8002/health || exit 1
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8002"]
