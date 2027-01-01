FROM python:3.13-slim

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 BMS_CONFIG=/app/config/bookmystyle.json

# git clones the game repo for triage; ripgrep backs triage's search tool.
RUN apt-get update && apt-get install -y --no-install-recommends \
      git ripgrep ca-certificates \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY pyproject.toml ./
COPY src/ ./src/
COPY config/ ./config/
RUN pip install --no-cache-dir .

# Fail the build, not the first scheduled run, on a broken import or config.
RUN python -c "import bms_dispatch.board, bms_dispatch.triage, bms_dispatch.approval, bms_dispatch.review, anthropic; print('surfaces import clean')"
RUN python -c "from bms_dispatch import config; config.load(); print('config valid')"
RUN python -c "from bms_dispatch.skills import read; assert read('triage.SKILL.md').startswith('# BookMyStyle triage'); assert 'submit_review' in read('review.SKILL.md'); print('SKILLs bundled')"

ENTRYPOINT ["python", "-m", "bms_dispatch"]
