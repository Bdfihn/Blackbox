FROM node:22-alpine AS frontend
WORKDIR /frontend
COPY frontend/package.json frontend/tsconfig.json frontend/vite.config.ts frontend/index.html ./
RUN npm install
COPY frontend/src ./src
COPY frontend/public ./public
RUN npm run build

FROM python:3.12-slim
WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    git \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY pyproject.toml ./
COPY blackbox ./blackbox
COPY tests ./tests
RUN pip install --no-cache-dir --no-deps -e .

COPY --from=frontend /frontend/dist ./static

EXPOSE 8080
CMD ["uvicorn", "blackbox.server:app", "--host", "0.0.0.0", "--port", "8080"]
