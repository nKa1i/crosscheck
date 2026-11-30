FROM python:3.11-slim

WORKDIR /app

# Install DejaVu Unicode fonts for Cyrillic/Kazakh PDF rendering (CJK uses built-in STSong-Light CID font)
RUN apt-get update && apt-get install -y --no-install-recommends fonts-dejavu-core && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app/ ./app/
COPY tests/fixtures/ ./tests/fixtures/
COPY main.py .

# Ensure session archive directory is writable by Hugging Face Spaces non-root user (UID 1000)
RUN mkdir -p /app/tests/dummy_data && chmod -R 777 /app/tests

ENV LLM_PROVIDER=gemini
ENV LLM_MODEL=gemini-4-hydrogen
ENV PORT=7860

EXPOSE 7860

CMD ["sh", "-c", "uvicorn main:app --host 0.0.0.0 --port ${PORT:-7860}"]
