FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

ARG CLINGO_VERSION=5.8.0

WORKDIR /app

RUN set -eux; \
    apt-get update; \
    apt-get install -y --no-install-recommends ca-certificates curl tar gzip cmake g++ make bison re2c; \
    echo "Building clingo ${CLINGO_VERSION} from source..."; \
    curl -fL -o /tmp/clingo-src.tar.gz "https://github.com/potassco/clingo/archive/refs/tags/v${CLINGO_VERSION}.tar.gz"; \
    tar -xzf /tmp/clingo-src.tar.gz -C /tmp; \
    cmake -S "/tmp/clingo-${CLINGO_VERSION}" -B /tmp/clingo-build \
        -DCMAKE_BUILD_TYPE=Release \
        -DCLINGO_BUILD_APPS=ON \
        -DCLINGO_BUILD_WITH_PYTHON=OFF \
        -DCMAKE_INSTALL_PREFIX=/usr/local; \
    cmake --build /tmp/clingo-build -- -j"$(nproc)"; \
    cmake --install /tmp/clingo-build; \
    ldconfig; \
    test "$(command -v clingo)" = "/usr/local/bin/clingo"; \
    clingo --version | grep -q "clingo version ${CLINGO_VERSION}"; \
    clingo --version; \
    printf 'a.\n#show a/0.\n' | clingo -n 1 - | grep -q 'SATISFIABLE'; \
    rm -rf /var/lib/apt/lists/* /tmp/clingo-src.tar.gz /tmp/clingo-${CLINGO_VERSION} /tmp/clingo-build

COPY backend/requirements.txt ./backend/requirements.txt
RUN python -m pip install --no-cache-dir -r backend/requirements.txt

# Backend code
COPY backend/ ./backend/

WORKDIR /app/backend

# Make entrypoint script executable
RUN sed -i 's/\r$//' docker-entrypoint.sh
RUN chmod +x docker-entrypoint.sh

EXPOSE 8000

ENTRYPOINT ["/bin/bash", "docker-entrypoint.sh"]
