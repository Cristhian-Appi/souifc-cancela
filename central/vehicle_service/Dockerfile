FROM python:3.11-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY comum/ ./comum/
COPY central/vehicle_service/ ./central/vehicle_service/
ENV PYTHONPATH=/app PYTHONUNBUFFERED=1 SOUIFC_DADOS=/dados
VOLUME /dados
EXPOSE 8002
CMD ["python", "central/vehicle_service/main.py"]
