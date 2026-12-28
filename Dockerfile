ARG CPU_BASE=material-checklist-cpu-base:py312
FROM ${CPU_BASE}
WORKDIR /home/app
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK=True \
    CHECKLIST_ROOT=/var/lib/checklist CHECKLIST_OCR_MODEL_DIR=/opt/checklist/ocr_models
COPY requirements-linux-amd64.txt /tmp/requirements-linux-amd64.txt
RUN --mount=type=bind,source=wheelhouse,target=/wheelhouse \
    python -m pip install --no-index --no-cache-dir --require-hashes \
    --find-links=/wheelhouse -r /tmp/requirements-linux-amd64.txt \
    && python -m pip check
COPY src/ ./
ENV CHECKLIST_OCR_BACKEND=mineru
EXPOSE 8000
HEALTHCHECK --interval=15s --timeout=3s --start-period=90s \
    CMD ["python", "-c", "from urllib.request import urlopen; urlopen('http://127.0.0.1:8000/health', timeout=2).close()"]
CMD ["sh", "start.sh"]
