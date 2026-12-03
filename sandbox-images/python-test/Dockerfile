FROM python:3.12-slim

# Install git, patch, and build essentials
RUN apt-get update && apt-get install -y --no-install-recommends \
    git \
    patch \
    ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# Create a non-root sandbox user
RUN useradd -m -s /bin/bash sandboxuser

# Pre-install common testing dependencies
RUN pip install --no-cache-dir pytest pytest-cov

WORKDIR /workspace
RUN chown -R sandboxuser:sandboxuser /workspace

USER sandboxuser

CMD ["pytest"]
