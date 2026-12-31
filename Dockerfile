FROM node:22-bookworm-slim AS frontend
WORKDIR /build
COPY frontend/package*.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

FROM --platform=$BUILDPLATFORM python:3.13-slim AS audiveris
COPY docker/fetch-audiveris.py /build/fetch-audiveris.py
RUN python /build/fetch-audiveris.py

FROM eclipse-temurin:25-jre-noble AS java

FROM python:3.13-slim
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends \
        tesseract-ocr tesseract-ocr-eng tesseract-ocr-ces tesseract-ocr-osd \
        fontconfig libgomp1 libxext6 libxi6 libxrender1 libxtst6 \
    && rm -rf /var/lib/apt/lists/*
COPY backend/requirements.txt backend/requirements.txt
RUN pip install --no-cache-dir -r backend/requirements.txt
COPY backend/ backend/
COPY --from=frontend /build/dist frontend/dist
COPY --from=java /opt/java/openjdk /opt/java/openjdk
COPY --from=audiveris /opt/audiveris /opt/audiveris
COPY --chmod=755 docker/audiveris /opt/audiveris/bin/Audiveris
RUN useradd --uid 10001 --create-home archive && mkdir /data && chown archive /data
USER archive
ENV DATA_DIR=/data \
    HOME=/home/archive \
    JAVA_HOME=/opt/java/openjdk \
    AUDIVERIS_PATH=/opt/audiveris/bin/Audiveris \
    TESSDATA_PREFIX=/usr/share/tesseract-ocr/5/tessdata \
    OMR_TESSDATA_PREFIX=/opt/audiveris/tessdata \
    OMR_JAVA_OPTIONS="-Xmx2g -Djava.awt.headless=true -Dsun.java2d.uiScale=1"
RUN /opt/audiveris/bin/Audiveris -batch -version
EXPOSE 5000
CMD ["uvicorn", "backend.app:app", "--host", "0.0.0.0", "--port", "5000"]
