FROM python:3.11-slim

WORKDIR /app

# Nur requests als Dependency
RUN pip install --no-cache-dir requests

# App-Dateien kopieren
COPY padel_monitor.py .
COPY telegram_config.json .

# subscribers.json wird zur Laufzeit erstellt
# monitor_snapshot.json wird zur Laufzeit erstellt

CMD ["python3", "-u", "padel_monitor.py"]
