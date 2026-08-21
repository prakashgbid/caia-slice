FROM python:3.12-slim

WORKDIR /srv
COPY requirements.txt .
COPY vendor/ ./vendor/
RUN pip install --no-cache-dir -r requirements.txt && \
    pip install --no-cache-dir vendor/*.whl

COPY app ./app
COPY workflows ./workflows
COPY tests ./tests

ENV CAIA_DATA_DIR=/data
# STOL-6989: slice-local decision prompts resolved by caia-ai-decision-sdk
ENV CAIA_DECISION_PROMPT_DIRS=/srv/app/prompts
EXPOSE 8099
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8099"]
