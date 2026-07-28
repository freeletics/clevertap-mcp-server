# No dependencies to install — the server is stdlib-only, so this is a copy and nothing else.
# That is deliberate: no pip/npm fetch at startup (unlike servers that install a package on
# first run and need registry egress), and no third-party package in the process that holds a
# CleverTap passcode.
FROM python:3.12-alpine

WORKDIR /app
COPY clevertap_mcp/ ./clevertap_mcp/
COPY server.py ./

# stdio transport: the host bridges this process's stdin/stdout to HTTP.
# Unbuffered so responses are not held in a pipe buffer.
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1

USER nobody
ENTRYPOINT ["python", "/app/server.py"]
