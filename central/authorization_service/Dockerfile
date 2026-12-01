FROM python:3.11-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY comum/ ./comum/
COPY central/authorization_service/ ./central/authorization_service/
ENV PYTHONPATH=/app PYTHONUNBUFFERED=1 SOUIFC_DADOS=/dados
VOLUME /dados
EXPOSE 8003
CMD ["python", "central/authorization_service/main.py"]
