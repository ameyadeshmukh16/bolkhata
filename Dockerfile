FROM python:3.12-slim
WORKDIR /app
ENV PYTHONUNBUFFERED=1 PYTHONPATH=/app/src BOLKHATA_DB=/tmp/bolkhata.db
COPY requirements-cloud.txt .
RUN pip install --no-cache-dir -r requirements-cloud.txt
COPY src ./src
COPY docs ./docs
CMD exec uvicorn bolkhata.api:app --host 0.0.0.0 --port ${PORT:-8080}
