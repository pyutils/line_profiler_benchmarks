# Full official Python images already contain a native compiler. No apt update
# against obsolete Debian repositories is required for the old interpreters.
ARG BASE_IMAGE
FROM ${BASE_IMAGE}
ARG PIP_VERSION
COPY build-requirements.txt /build-requirements.txt
RUN python -m pip install --disable-pip-version-check --no-cache-dir "pip==${PIP_VERSION}" \
 && python -m pip install --disable-pip-version-check --no-cache-dir -r /build-requirements.txt
ADD source.tar /src/
RUN python -m pip install --disable-pip-version-check --no-cache-dir --no-build-isolation /src \
 && python -m pip check \
 && python -m pip freeze --all > /installed-packages.txt
COPY worker.py kernels.py /bench/
WORKDIR /bench
