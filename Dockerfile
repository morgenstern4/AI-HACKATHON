FROM python:3.13-slim
WORKDIR /srv
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app ./app
COPY compile_cache.json* ./
ENV PORT=8000
# ONE worker: all night state lives in this process's memory.
CMD ["python", "-m", "app"]
