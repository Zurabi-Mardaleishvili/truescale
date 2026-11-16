# Replace 1.XX.0 with the version from `uv run playwright --version`
FROM mcr.microsoft.com/playwright/python:v1.65.2-noble
WORKDIR /app
COPY requirements.txt .
RUN python -m pip install --no-cache-dir --break-system-packages -r requirements.txt
COPY app ./app
ENV PORT=8080
CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT}"]