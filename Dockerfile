# gnops-kb-mcp: the team's shared notes for Claude sessions, served over MCP.
# The notes live in a git checkout on the /data volume.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    KB_DATA=/data

RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY src/ .

# The re-ranker (src/rerank.py): cross-encoder/ms-marco-MiniLM-L6-v2, 8-bit, Apache-2.0. Pinned by commit and checksum.
ADD --chmod=644 --checksum=sha256:c80a8b34256ea453093d612e3ac48d3d965a0c0a48c7906709af8b8e28461bf9 \
    https://huggingface.co/cross-encoder/ms-marco-MiniLM-L6-v2/resolve/233902d25c440f23af6f7d6e94d2946bac0bee0a/onnx/model_quint8_avx2.onnx reranker/model.onnx
ADD --chmod=644 --checksum=sha256:d241a60d5e8f04cc1b2b3e9ef7a4921b27bf526d9f6050ab90f9267a1f9e5c66 \
    https://huggingface.co/cross-encoder/ms-marco-MiniLM-L6-v2/resolve/233902d25c440f23af6f7d6e94d2946bac0bee0a/tokenizer.json reranker/tokenizer.json

# The unit runs the container --read-only; only /data and /tmp are writable.
USER nobody
EXPOSE 8002
CMD ["python", "server.py", "--http"]
