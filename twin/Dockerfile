# Twin layer and local dashboard image. Build context: twin/.
FROM python:3.12-slim

# The container runs as a normal user, not as root. Files it writes into folders you mount from your own
# machine (run-logs/, logs/) then belong to that user on your machine, not to root.
# If you mount those folders, build with your own ids so they match:
#   docker build --build-arg TWIN_UID=$(id -u) --build-arg TWIN_GID=$(id -g) -t twin .
ARG TWIN_UID=1000
ARG TWIN_GID=1000

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PYTHONPATH=/app/twin/src

RUN groupadd --gid ${TWIN_GID} twin \
    && useradd --uid ${TWIN_UID} --gid ${TWIN_GID} --no-create-home --shell /usr/sbin/nologin twin

WORKDIR /app/twin

COPY requirements-lock.txt ./
RUN pip install --no-cache-dir -r requirements-lock.txt

COPY src ./src
COPY config ./config
COPY mocks ./mocks
COPY docker-entrypoint.sh /usr/local/bin/docker-entrypoint.sh
# The code stays owned by root, so the Twin cannot change its own files. The Twin writes to exactly two folders:
# run-logs/ (its own part files) and ../logs (the merged log of each run, /app/logs here). Both belong to the user.
RUN sed -i 's/\r$//' /usr/local/bin/docker-entrypoint.sh \
    && chmod +x /usr/local/bin/docker-entrypoint.sh \
    && mkdir -p run-logs ../logs \
    && chown twin:twin run-logs ../logs

USER twin

EXPOSE 8000 8080
ENTRYPOINT ["docker-entrypoint.sh"]
CMD ["python", "-m", "twin"]
