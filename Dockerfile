FROM node:24-bookworm-slim AS frontend
WORKDIR /src
COPY frontend/package.json frontend/package-lock.json ./frontend/
WORKDIR /src/frontend
RUN npm ci
COPY frontend/ ./
RUN mkdir -p /src/backend/app/static
RUN npm run build

FROM python:3.12-slim
WORKDIR /app
COPY backend/pyproject.toml backend/README.md backend/alembic.ini ./backend/
COPY backend/app ./backend/app
COPY backend/alembic ./backend/alembic
COPY --from=frontend /src/backend/app/static ./backend/app/static
RUN pip install --no-cache-dir ./backend
EXPOSE 8000
CMD ["connectors", "serve", "--host", "0.0.0.0", "--port", "8000"]
