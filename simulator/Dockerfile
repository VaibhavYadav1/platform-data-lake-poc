# poc-source-simulator (task A8). Build context: this folder.
# Built and deployed by cloudbuild/deploy-simulator.yaml (trigger poc-deploy-simulator), tagged with the commit SHA.
#   docker build -t poc-source-simulator --build-arg GIT_SHA=$(git rev-parse HEAD) simulator
# The code goes into /app/simulator so `python -m simulator` finds the package (the guide's `COPY . .` didn't).
FROM python:3.12-slim

ARG GIT_SHA=unknown
LABEL org.opencontainers.image.revision=$GIT_SHA \
      org.opencontainers.image.title="poc-source-simulator"

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app
COPY requirements-runtime.txt .
RUN pip install -r requirements-runtime.txt

COPY . /app/simulator/

RUN useradd --uid 10001 --no-create-home sim
USER sim

ENTRYPOINT ["python", "-m", "simulator"]
CMD ["tick"]
