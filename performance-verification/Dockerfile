FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
 && playwright install --with-deps chromium
COPY . .
ENV PV_CONFIG=/app/config.docker.local.yaml
EXPOSE 8900
CMD ["python", "app.py"]
