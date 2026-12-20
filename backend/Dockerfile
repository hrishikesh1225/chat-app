FROM python:3.13-slim
WORKDIR /srv
COPY pyproject.toml ./
COPY app ./app
RUN pip install --no-cache-dir -e ".[test]"
COPY tests ./tests
EXPOSE 8000
CMD ["python", "-m", "app.serve"]
