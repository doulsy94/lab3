FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN adduser --system --uid 10001 --group app && pip install --no-cache-dir fastapi==0.116.1 uvicorn==0.35.0
WORKDIR /app
COPY --chown=10001:app mock.py .
USER 10001
EXPOSE 8000
CMD ["uvicorn", "mock:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]
