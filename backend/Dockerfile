FROM python:3.12-slim
WORKDIR /app
COPY backend/pyproject.toml backend/
COPY backend/satplat backend/satplat
RUN pip install --no-cache-dir ./backend
COPY catalogue catalogue
COPY web web
ENV SATPLAT_CATALOGUE_DIR=/app/catalogue/missions \
    SATPLAT_WEB_DIR=/app/web \
    SATPLAT_DATA_DIR=/data
VOLUME /data
EXPOSE 8000
CMD ["uvicorn", "satplat.main:app", "--host", "0.0.0.0", "--port", "8000"]
