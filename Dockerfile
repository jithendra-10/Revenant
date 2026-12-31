# The live demo in one container: the backend also serves the console, so both
# have the same address. Payments are simulated and the data is gone after a
# restart. For development, use docker-compose.yml instead.
#
#   docker build -t revenant-demo .
#   docker run -p 10000:10000 revenant-demo      then open http://localhost:10000
FROM node:22-slim AS console
WORKDIR /console
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
RUN VITE_API_BASE_URL=/ npm run build

FROM python:3.11-slim
WORKDIR /app
COPY backend/requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY backend/ ./
COPY --from=console /console/dist ./console
RUN useradd --create-home revenant && mkdir /data && chown revenant /data
USER revenant
# No keys: with none set, no email is sent and no AI service is called.
ENV DEMO_MODE=true DEMO_DATA=true CONSOLE_DIR=console DATABASE_URL=sqlite:////data/demo.db TTS_PROVIDER=none LOG_JSON=true \
    COOKIE_SECURE=false PORT=10000 PYTHONDONTWRITEBYTECODE=1
EXPOSE 10000
CMD ["sh", "-c", "rm -f /data/demo.db* && alembic upgrade head && exec uvicorn app.main:app --host 0.0.0.0 --port $PORT"]
