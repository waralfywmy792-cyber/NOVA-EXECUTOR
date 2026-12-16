FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PORT=8000
WORKDIR /app
COPY pyproject.toml README.md ./
COPY nova_api ./nova_api
COPY web ./web
COPY database ./database
RUN pip install --no-cache-dir . \
 && useradd --create-home --uid 10001 nova \
 && chown -R nova:nova /app
USER nova
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD python -c "import os,urllib.request; urllib.request.urlopen(f\"http://127.0.0.1:{os.environ.get('PORT','8000')}/ready\", timeout=3)"
CMD ["sh", "-c", "exec uvicorn nova_api.main:app --host 0.0.0.0 --port ${PORT:-8000}"]
