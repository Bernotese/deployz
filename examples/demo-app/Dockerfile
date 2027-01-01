FROM python:3.13-alpine
WORKDIR /app
COPY app.py seed.py ./
RUN mkdir /data && adduser -D app && chown app /data
USER app
EXPOSE 8000
CMD ["python", "-u", "app.py"]
