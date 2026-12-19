FROM python:3.12-slim

WORKDIR /app
RUN groupadd --system stageguard && useradd --system --gid stageguard --create-home stageguard
COPY backend/requirements.txt ./requirements.txt
RUN pip install --no-cache-dir -r requirements.txt
COPY backend/app ./app
COPY backend/migrations ./migrations
COPY backend/alembic.ini ./alembic.ini
COPY engine/stageguard_engine ./stageguard_engine
RUN chown -R stageguard:stageguard /app
USER stageguard
EXPOSE 8000
CMD ["sh", "-c", "alembic upgrade head && uvicorn app.main:app --host 0.0.0.0 --port 8000"]
