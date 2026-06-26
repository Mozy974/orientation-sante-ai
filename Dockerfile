FROM python:3.11-slim

LABEL maintainer="Mozy974 <ismael.pelicot@gmail.com>"
LABEL description="Orientation Santé AI — API multi-agents d'orientation socio-médicale"

# Répertoire de travail
WORKDIR /app

# Variables d'environnement
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    STORE_TYPE=redis \
    REDIS_HOST=redis \
    REDIS_PORT=6379 \
    API_PORT=8000 \
    API_WORKERS=4

# Dépendances système minimales
RUN apt-get update && apt-get install -y --no-install-recommends \
    curl && \
    rm -rf /var/lib/apt/lists/*

# Copie des fichiers Python
COPY moteur_fiscal.py seuils_aides.py eligibility_engine.py \
     state_store.py agent_orientation_sante.py api.py ./

# Installation des dépendances Python
RUN pip install --no-cache-dir \
    fastapi==0.115.* \
    uvicorn[standard]==0.34.* \
    pydantic==2.* \
    redis==5.*

# Healthcheck — vérifie que l'API répond
HEALTHCHECK --interval=30s --timeout=10s --start-period=10s --retries=3 \
    CMD curl -sf http://localhost:${API_PORT}/ || exit 1

# Exposition du port
EXPOSE ${API_PORT}

# Lancement avec uvicorn — multi-worker pour la production
# Le nombre de workers est configurable via API_WORKERS
CMD uvicorn api:app \
    --host 0.0.0.0 \
    --port ${API_PORT} \
    --workers ${API_WORKERS} \
    --proxy-headers \
    --forwarded-allow-ips="*"