# The build files are readable by their owner only, and the container runs as another user than the build: hence --chmod.
# The gateway of notostack: LiteLLM from the same hash-pinned lock as without Docker, and nothing else.
FROM python:3.12-slim@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76
COPY lock.txt /app/lock.txt
RUN pip install --no-cache-dir --disable-pip-version-check --root-user-action=ignore \
        --no-deps --require-hashes --only-binary :all: -r /app/lock.txt \
    && test -z "$(find /usr/local/lib -name '*.pth')" \
    && rm -f /usr/local/bin/litellm-gateway*
COPY --chmod=0755 gateway_launcher.py container.py /app/
CMD ["python", "-I", "/app/container.py"]
