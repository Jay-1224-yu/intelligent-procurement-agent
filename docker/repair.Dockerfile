# The build context contains requirements.txt and offline Linux cp312 wheels only.
ARG PYTHON_BASE=python:3.12-slim
FROM ${PYTHON_BASE}
USER root
COPY wheels/ /opt/wheels/
COPY requirements.txt /opt/repair-requirements.txt
RUN /usr/local/bin/python -m venv /opt/repair && /opt/repair/bin/pip install --no-index --find-links=/opt/wheels -r /opt/repair-requirements.txt
WORKDIR /tmp
USER 65534:65534
HEALTHCHECK NONE
ENTRYPOINT ["/opt/repair/bin/python","-IB"]
