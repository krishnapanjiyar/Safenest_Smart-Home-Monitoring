# Edge gateway and device simulator (same image, different command)
FROM python:3.12-slim-bookworm
WORKDIR /app
COPY edge/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY edge ./edge
COPY simulator ./simulator
COPY scripts/demo_setup.py ./scripts/demo_setup.py
CMD ["python", "-m", "edge.gateway"]
