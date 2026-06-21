FROM python:3.12-slim
WORKDIR /app
COPY unified_ble/requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt
COPY unified_ble/unified_ble_logger.py /app/unified_ble_logger.py
CMD ["python", "/app/unified_ble_logger.py"]
