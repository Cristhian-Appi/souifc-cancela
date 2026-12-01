FROM python:3.11-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY comum/ ./comum/
COPY central/movement_service/ ./central/movement_service/
ENV PYTHONPATH=/app PYTHONUNBUFFERED=1
EXPOSE 8007
CMD ["python", "central/movement_service/main.py"]
