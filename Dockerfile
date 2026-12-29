FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /opt/bot
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt && useradd --create-home --uid 10001 bot && mkdir data logs && chown bot:bot data logs
COPY app app
COPY migrations migrations
USER bot
CMD ["python", "-m", "app.main"]
