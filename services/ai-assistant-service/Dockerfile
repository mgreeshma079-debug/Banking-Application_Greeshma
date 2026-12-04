# Build context is the repository root so the versioned prompts/ and eval/ folders can be copied in.
FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 SERVICE_NAME=ai-assistant-service \
    PROMPTS_DIR=/srv/prompts EVAL_DIR=/srv/eval TIKTOKEN_CACHE_DIR=/srv/.tiktoken
WORKDIR /srv
COPY services/ai-assistant-service/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
# Pre-download the tokenizer so the container needs no internet access for it at runtime.
RUN python -c "import tiktoken; tiktoken.get_encoding('cl100k_base')"
COPY services/ai-assistant-service/app ./app
COPY services/ai-assistant-service/tests ./tests
COPY prompts ./prompts
COPY eval ./eval
RUN useradd --create-home --uid 10001 appuser && chown -R appuser /srv
USER appuser
EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
