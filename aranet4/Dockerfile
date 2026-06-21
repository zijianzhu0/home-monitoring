FROM python:3.12-slim

WORKDIR /app

COPY aranet4/requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt

COPY aranet4/aranet4_logger.py /app/aranet4_logger.py

CMD ["python", "/app/aranet4_logger.py"]
