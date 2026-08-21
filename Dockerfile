FROM python:3.12-slim

WORKDIR /srv
COPY requirements.txt .
COPY vendor/ ./vendor/

# SF-99a (STOL-9901, 2026-08-21): SAST/DAST evidence stage tools, installed
# in the image (not fetched per-run) for determinism + speed.
# - semgrep, bandit: pip packages, pinned (requirements.txt).
# - trivy: official static binary via aquasecurity install script (no apt
#   repo needed, keeps the image small, zero recurring cost).
RUN apt-get update \
    && apt-get install -y --no-install-recommends curl ca-certificates git \
    && rm -rf /var/lib/apt/lists/* \
    && curl -sSfL https://raw.githubusercontent.com/aquasecurity/trivy/main/contrib/install.sh \
       | sh -s -- -b /usr/local/bin \
    && trivy --version \
    && pip install --no-cache-dir -r requirements.txt \
    && pip install --no-cache-dir vendor/*.whl

COPY security-rules ./security-rules
COPY app ./app
COPY workflows ./workflows
COPY tests ./tests

ENV CAIA_DATA_DIR=/data
# STOL-6989: slice-local decision prompts resolved by caia-ai-decision-sdk
ENV CAIA_DECISION_PROMPT_DIRS=/srv/app/prompts
EXPOSE 8099
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8099"]
