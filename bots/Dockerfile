FROM python:3.12-slim

WORKDIR /app
RUN pip install --no-cache-dir pillow "aiohttp>=3.12,<4"
COPY ambient_bots.py /app/ambient_bots.py

ENV PYTHONUNBUFFERED=1
CMD ["python3", "/app/ambient_bots.py"]
