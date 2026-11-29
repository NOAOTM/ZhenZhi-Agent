FROM ollama/ollama:latest

RUN apt-get update \
    && apt-get install -y --no-install-recommends python3 \
    && rm -rf /var/lib/apt/lists/*

COPY proxy.py entrypoint.sh /app/
RUN chmod +x /app/entrypoint.sh

ENV OLLAMA_KEEP_ALIVE=24h \
    OLLAMA_NUM_PARALLEL=1 \
    OLLAMA_MAX_LOADED_MODELS=1 \
    OLLAMA_FLASH_ATTENTION=0

EXPOSE 7860
ENTRYPOINT ["/app/entrypoint.sh"]