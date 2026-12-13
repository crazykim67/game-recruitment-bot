FROM python:3.12-slim-bookworm

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUTF8=1

WORKDIR /app
COPY requirements.txt ./
RUN python -m pip install --no-cache-dir -r requirements.txt
COPY recruitment/ ./recruitment/
COPY run_bot.py run_continuous.py state_sync.py ./

# Explicit activation is required after the old host has stopped.
CMD ["python", "run_continuous.py"]
