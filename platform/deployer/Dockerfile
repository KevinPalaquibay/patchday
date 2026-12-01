# Build from the repo root:  docker build -f platform/deployer/Dockerfile -t patchday/deployer:<sha> .
FROM python:3.12-slim

ARG APP_VERSION=dev
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 APP_VERSION=${APP_VERSION}
WORKDIR /srv

COPY libs/patchday-common /tmp/patchday-common
COPY platform/explainer /tmp/explainer
RUN pip install --no-cache-dir /tmp/patchday-common /tmp/explainer && rm -rf /tmp/patchday-common /tmp/explainer

COPY platform/deployer/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY platform/deployer/app ./app
RUN useradd --uid 10001 --no-create-home app
USER 10001
EXPOSE 8080
CMD ["python", "-m", "app"]
