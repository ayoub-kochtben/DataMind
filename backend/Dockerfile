FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /srv

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY scripts ./scripts

RUN useradd --create-home datamind
USER datamind

EXPOSE 8000
# Crée les données de démo et le rôle en lecture seule si besoin, puis démarre l'API.
CMD ["sh", "-c", "python -m scripts.seed_demo_data && uvicorn app.main:app --host 0.0.0.0 --port 8000"]
