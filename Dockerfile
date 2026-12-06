FROM python:3.13-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY tsundoku.py .
ENV DB_PATH=/data/tsundoku.db PYTHONUNBUFFERED=1
VOLUME /data
EXPOSE 8080
CMD ["python", "tsundoku.py"]
