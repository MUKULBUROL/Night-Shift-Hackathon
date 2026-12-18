FROM python:3.12-alpine

RUN addgroup -g 10002 -S proxy && adduser -u 10002 -S proxy -G proxy

COPY proxy.py /app/proxy.py

USER 10002:10002
EXPOSE 3128
CMD ["python3", "-u", "/app/proxy.py"]
