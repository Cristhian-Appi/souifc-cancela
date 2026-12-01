FROM python:3.11-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY comum/ ./comum/
COPY portal/ ./portal/
ENV PYTHONPATH=/app PYTHONUNBUFFERED=1
EXPOSE 8080
CMD ["python", "portal/main.py"]
