# Stage 1: Build React + Three.js + Vite frontend
FROM node:20-alpine AS frontend-builder

WORKDIR /app

COPY package.json bun.lock* ./
RUN npm install --no-audit --no-fund

COPY index.html tsconfig.json vite.config.ts firebase-applet-config.json ./
COPY src ./src
COPY public ./public

RUN npm run build


# Stage 2: Single unified Python FastAPI container serving API, WS, and built SPA
FROM python:3.11-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    ENV=production \
    PORT=8080

WORKDIR /app

COPY backend/requirements.txt ./backend/requirements.txt
RUN pip install --no-cache-dir -r backend/requirements.txt

COPY backend ./backend
COPY firebase-applet-config.json ./firebase-applet-config.json
COPY --from=frontend-builder /app/dist ./dist

RUN adduser --disabled-password --gecos "" doomuser && chown -R doomuser:doomuser /app
USER doomuser

EXPOSE 8080

CMD ["sh", "-c", "uvicorn backend.main:app --host 0.0.0.0 --port ${PORT:-8080} --ws-ping-interval 20 --ws-ping-timeout 20"]
