FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    KB_DB=/app/data/kb.sqlite

RUN adduser --system --uid 10001 --group app
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY kbindex.py server.py build_index.py test_search.py check_mcp.py ./
# JSON form because the corpus file name (given by the teacher) contains spaces
COPY ["База знаний ЛираТех.json", "./"]
# The index is built and checked at build time: a bad corpus or a failing
# control-question search stops the build. Code, corpus and index ship as one version.
RUN python build_index.py --corpus "База знаний ЛираТех.json" --db data/kb.sqlite \
    && python test_search.py "База знаний ЛираТех.json" \
    && chown -R 10001:app /app/data

USER 10001
EXPOSE 8000
CMD ["python", "server.py"]
