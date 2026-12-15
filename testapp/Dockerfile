FROM python:3.12-alpine

ARG VERSION=v1
ENV APP_VERSION=${VERSION} \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

RUN adduser -D -H -u 10001 app
COPY app.py /app/app.py

USER 10001
EXPOSE 8000
CMD ["python", "/app/app.py"]
