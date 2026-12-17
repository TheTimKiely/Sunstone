# Sunstone's MCP server over Streamable HTTP, for Google Cloud Run (built and run by hand;
# nothing here deploys it).
#
#   docker build -t sunstone-mcp .
#   docker run -p 8080:8080 -e DATABASE_URL=postgresql://... sunstone-mcp
#
# The database comes from DATABASE_URL at run time; no .env file or billing data is copied
# into the image. A public deployment must point at a database that holds the synthetic
# example company only, never real bills: the server has no sign-in of its own yet.
# Prefer a role that can only read (docs/MCP_SERVER.md, section 2); the server also opens
# every session read-only.

FROM python:3.14-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    SUNSTONE_LOG_DIR=/tmp/sunstone-logs

WORKDIR /app

# The package is installed in editable mode so that REPO_ROOT is /app, where the server reads
# docs/glossary.md for the sunstone://glossary resource. The image is the repository install,
# with the settings files in src/sunstone/config. To serve another company's install instead,
# mount its folder and set SUNSTONE_INSTALL_DIR to it (README, "Another company").
COPY pyproject.toml README.md ./
COPY src ./src
COPY docs/glossary.md ./docs/glossary.md
RUN pip install -e ".[mcp]"

RUN useradd --create-home --uid 10001 sunstone
USER sunstone

# Cloud Run sets PORT (8080 by default) and sends traffic to it on every address.
ENV PORT=8080
EXPOSE 8080
CMD ["sh", "-c", "exec sunstone mcp serve-http --host 0.0.0.0 --port \"${PORT}\""]
