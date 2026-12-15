FROM python:3.12-alpine

ARG VERSION=v1
# SRC: which source file goes in (app.py for v1/v2, src_v3/app.py or src_v4/app.py for the fix scenarios).
# A fix candidate is built from the patched copy, whose context holds only app.py.
ARG SRC=app.py
ENV APP_VERSION=${VERSION} \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

RUN adduser -D -H -u 10001 app
COPY ${SRC} /app/app.py

USER 10001
EXPOSE 8000
CMD ["python", "/app/app.py"]
