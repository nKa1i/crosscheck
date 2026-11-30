FROM python:3.11-slim

WORKDIR /app

# Install DejaVu Unicode fonts for Cyrillic/Kazakh PDF rendering (CJK uses built-in STSong-Light CID font)
RUN apt-get update && apt-get install -y --no-install-recommends fonts-dejavu-core && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app/ ./app/
COPY tests/fixtures/ ./tests/fixtures/
COPY main.py .

ENV LLM_PROVIDER=gemini
ENV LLM_MODEL=gemini-4-hydrogen

EXPOSE 8000

CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]
