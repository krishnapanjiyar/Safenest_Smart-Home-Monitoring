FROM python:3.11-slim-bookworm
RUN apt-get update && apt-get install -y --no-install-recommends \
    postgresql-client curl gnupg ca-certificates \
    && rm -rf /var/lib/apt/lists/*
RUN curl -fsSL https://pgp.mongodb.com/server-7.0.asc | gpg -o /usr/share/keyrings/mongodb-server-7.0.gpg --dearmor \
    && if [ "$(dpkg --print-architecture)" = "arm64" ]; then \
         REPO="http://repo.mongodb.org/apt/ubuntu jammy/mongodb-org/7.0 multiverse"; \
       else \
         REPO="http://repo.mongodb.org/apt/debian bookworm/mongodb-org/7.0 main"; \
       fi \
    && echo "deb [signed-by=/usr/share/keyrings/mongodb-server-7.0.gpg] $REPO" > /etc/apt/sources.list.d/mongodb-org-7.0.list \
    && apt-get update && apt-get install -y mongodb-database-tools \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app ./app
EXPOSE 8004
HEALTHCHECK --interval=15s --timeout=3s \
  CMD curl -fs http://localhost:8004/ || exit 1
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8004"]
