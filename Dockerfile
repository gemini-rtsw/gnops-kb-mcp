# gnops-kb-mcp: the team's shared notes for Claude sessions, served over MCP.
# The notes live in a git checkout on the /data volume.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    ORT_DISABLE_TELEMETRY=1 \
    MALLOC_ARENA_MAX=2 \
    KB_DATA=/data

RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY src/ .

# The embedding model (src/embed.py): granite-embedding-small-english-r2, ONNX, Apache-2.0. Pinned by commit and checksum.
ADD --chmod=644 --checksum=sha256:cddb145cd1147ec24a3908b2ca2602b98b20a3d198365cff270b7cb26c98179e \
    https://huggingface.co/onnx-community/granite-embedding-small-english-r2-ONNX/resolve/1dc7835ba0cb9c76a3618d0bf0c427c97671b3c8/onnx/model.onnx embedder/model.onnx
ADD --chmod=644 --checksum=sha256:86a3a705d4598615894d89540ea71a3d9bbdb17a315e79edcd5dfc737222834b \
    https://huggingface.co/onnx-community/granite-embedding-small-english-r2-ONNX/resolve/1dc7835ba0cb9c76a3618d0bf0c427c97671b3c8/onnx/model.onnx_data embedder/model.onnx_data
ADD --chmod=644 --checksum=sha256:feeb83348dcb033bc6b9d2e1f7906ca9eb2d122845000c9416d894d7c2927149 \
    https://huggingface.co/onnx-community/granite-embedding-small-english-r2-ONNX/resolve/1dc7835ba0cb9c76a3618d0bf0c427c97671b3c8/tokenizer.json embedder/tokenizer.json

# The multi-vector model (src/multi.py): answerai-colbert-small-v1, ONNX, Apache-2.0. Pinned the same way.
ADD --chmod=644 --checksum=sha256:de45baeaa7a48cda647fcf71582e2a0920dca303654034570aa6144d84526283 \
    https://huggingface.co/answerdotai/answerai-colbert-small-v1/resolve/934fa8bb4ce2284f4c2baa232d81aca4d076fa5e/model_int8.onnx colbert/model_int8.onnx
ADD --chmod=644 --checksum=sha256:d241a60d5e8f04cc1b2b3e9ef7a4921b27bf526d9f6050ab90f9267a1f9e5c66 \
    https://huggingface.co/answerdotai/answerai-colbert-small-v1/resolve/934fa8bb4ce2284f4c2baa232d81aca4d076fa5e/tokenizer.json colbert/tokenizer.json

# Some builders give the folders that ADD makes the files' mode, 644, and then nobody but root can open them.
RUN chmod 755 embedder colbert

# The unit runs the container --read-only; only /data and /tmp are writable.
USER nobody
# The build fails if the server could not read its models: it would start all the same and search by words only.
RUN cat embedder/* colbert/* > /dev/null
EXPOSE 8002
CMD ["python", "server.py", "--http"]
