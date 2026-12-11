FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=8080

WORKDIR /app

RUN useradd --create-home --shell /bin/bash appuser

COPY services/hitl_ui/requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt

COPY shared /app/shared
COPY services/processor /app/services/processor
COPY services/retraining /app/services/retraining
COPY services/hitl_ui /app/services/hitl_ui

USER appuser

EXPOSE 8080
CMD ["uvicorn", "services.hitl_ui.app.main:app", "--host", "0.0.0.0", "--port", "8080"]
