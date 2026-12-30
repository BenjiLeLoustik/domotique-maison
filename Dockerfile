# Modèle de reconnaissance vocale (français, 41 Mo), vérifié par son empreinte.
FROM python:3.13-slim AS modele
ADD --checksum=sha256:cabf6180e177eb9b3a9a9d43a437bd5e549f3a7d09525e5d69a3fed787be12ad https://alphacephei.com/vosk/models/vosk-model-small-fr-0.22.zip /m.zip
RUN python -m zipfile -e /m.zip / && mv /vosk-model-small-fr-0.22 /modele && chmod -R a+rX /modele

FROM python:3.13-slim AS base
WORKDIR /srv
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
COPY requirements.txt .
RUN pip install --no-cache-dir --root-user-action=ignore -r requirements.txt
COPY --from=modele /modele /modele
COPY app app

FROM base AS test
RUN pip install --no-cache-dir --root-user-action=ignore pytest
COPY tests tests
CMD ["python", "-m", "pytest", "-q", "-p", "no:cacheprovider", "tests"]

FROM base
HEALTHCHECK --interval=30s --timeout=5s --start-period=5s \
  CMD ["python", "-c", "import urllib.request as u; u.urlopen('http://127.0.0.1:8000/healthz', timeout=4)"]
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]
