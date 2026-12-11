FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=8080

WORKDIR /app

RUN useradd --create-home --shell /bin/bash appuser

COPY services/processor/requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt

COPY shared /app/shared
COPY services/processor /app/services/processor

USER appuser

EXPOSE 8080
CMD ["uvicorn", "services.processor.app.main:app", "--host", "0.0.0.0", "--port", "8080"]
