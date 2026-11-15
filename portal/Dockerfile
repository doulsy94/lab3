FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN adduser --system --uid 10001 --group app
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY --chown=10001:app app.py rag.py router.py mcp_client.py ./
COPY --chown=10001:app static ./static

USER 10001
EXPOSE 8000
# access log off: query strings of /api/search would leak search texts
CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]
