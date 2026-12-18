FROM python:3.12-slim

WORKDIR /app
RUN pip install --no-cache-dir pillow "aiohttp>=3.12,<4"
COPY art_library.py ambient_bots.py scheduler.py participants.py /app/

ENV PYTHONUNBUFFERED=1
CMD ["python3", "/app/ambient_bots.py"]
