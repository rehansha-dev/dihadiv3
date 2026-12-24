FROM python:3.12-slim

WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=3000 \
    DB_PATH=/data/dihadi.db

COPY requirements.txt .
RUN pip install --no-cache-dir --timeout=120 --retries=10 -r requirements.txt

COPY app.py auth.py db.py parser.py routes.py security.py speech.py ./
COPY static ./static
COPY tests ./tests

RUN mkdir -p /data

EXPOSE 3000

CMD ["sh", "-c", "gunicorn --bind 0.0.0.0:${PORT:-3000} --workers 2 --threads 4 app:app"]
