# Clerk of Works: public demo image (built-in rules, no AI model, no API keys)
FROM python:3.12-slim
WORKDIR /app
COPY . .
RUN pip install --no-cache-dir -e .
ENV PROCURA_LLM=off \
    PROCURA_OFFLINE=1 \
    PYTHONUNBUFFERED=1
EXPOSE 8501
CMD ["sh", "-c", "uvicorn procura.ui:app --host 0.0.0.0 --port ${PORT:-8501}"]
