# CPU inference with Ollama. The weights are baked into the image, so they are
# available again after the Pod is recreated, without downloading at start-up.
#
#   docker build -t docker.io/<USER>/line-llm:1 ./llm-local
#
# Model: DeepSeek-R1-Distill-Qwen-1.5B, Q4_K_M (~1.1 GB), Ollama tag deepseek-r1:1.5b.
ARG OLLAMA_VERSION=0.40.10
FROM ollama/ollama:${OLLAMA_VERSION}

ARG MODEL=deepseek-r1:1.5b
ENV OLLAMA_MODELS=/models \
    OLLAMA_HOST=0.0.0.0:11434 \
    OLLAMA_KEEP_ALIVE=-1 \
    OLLAMA_NUM_PARALLEL=1 \
    OLLAMA_MAX_LOADED_MODELS=1 \
    OLLAMA_MAX_QUEUE=2 \
    OLLAMA_CONTEXT_LENGTH=2048

# Pull once at build time, publish under the alias used by the portal (line-local),
# and print the weight blob digests for the report.
RUN set -e; \
    ollama serve >/tmp/serve.log 2>&1 & SERVE_PID=$!; \
    for i in $(seq 1 60); do ollama list >/dev/null 2>&1 && break; sleep 1; done; \
    ollama pull "${MODEL}"; \
    ollama cp "${MODEL}" line-local; \
    ollama list; \
    echo "weights (sha256 blobs):"; ls -la /models/blobs; \
    kill "$SERVE_PID" || true

EXPOSE 11434
# ENTRYPOINT ["/bin/ollama"] comes from the base image
CMD ["serve"]
