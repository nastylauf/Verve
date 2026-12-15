FROM python:3.12-slim
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY requirements.txt ./
RUN --mount=type=cache,target=/root/.cache/pip pip install --timeout 90 -r requirements.txt && useradd --system verve
COPY app app
COPY migrations migrations
COPY alembic.ini ./
USER verve
CMD ["python", "-m", "app.main"]
