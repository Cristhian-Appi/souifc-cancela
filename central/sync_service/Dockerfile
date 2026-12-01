FROM python:3.11-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY comum/ ./comum/
COPY central/sync_service/ ./central/sync_service/
ENV PYTHONPATH=/app PYTHONUNBUFFERED=1 SOUIFC_DADOS=/dados
VOLUME /dados
EXPOSE 8005
CMD ["python", "central/sync_service/main.py"]
