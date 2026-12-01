FROM python:3.11-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY comum/ ./comum/
COPY central/identity_service/ ./central/identity_service/
COPY init_dados.py ./
ENV PYTHONPATH=/app PYTHONUNBUFFERED=1 SOUIFC_DADOS=/dados
VOLUME /dados
EXPOSE 8001
CMD ["python", "central/identity_service/main.py"]
