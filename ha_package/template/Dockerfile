FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    TZ=Europe/Berlin

WORKDIR /app

COPY requirements-runtime.txt /app/requirements-runtime.txt

RUN python -m pip install \
    --no-cache-dir \
    -r /app/requirements-runtime.txt

COPY filament_core /app/filament_core
COPY filament_web /app/filament_web
COPY runtime.py /app/runtime.py

CMD ["python", "-B", "/app/runtime.py"]
