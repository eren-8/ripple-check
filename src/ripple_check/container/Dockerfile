ARG PYTHON=3.12
FROM python:${PYTHON}-slim
RUN apt-get update \
 && apt-get install -y --no-install-recommends git build-essential \
 && rm -rf /var/lib/apt/lists/* \
 && pip install --no-cache-dir uv \
 && useradd --create-home --uid 1000 ripple \
 && mkdir -p /work /wheels && chown ripple /work /wheels
COPY harness.py ripple_plugin.py /ripple/
USER ripple
WORKDIR /work
CMD ["sleep", "infinity"]
