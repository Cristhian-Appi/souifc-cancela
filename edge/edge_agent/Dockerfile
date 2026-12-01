FROM python:3.11-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY comum/ ./comum/
COPY edge/edge_agent/ ./edge/edge_agent/
ENV PYTHONPATH=/app PYTHONUNBUFFERED=1 SOUIFC_DADOS=/dados
VOLUME /dados
EXPOSE 8006
CMD ["python", "edge/edge_agent/main.py"]
