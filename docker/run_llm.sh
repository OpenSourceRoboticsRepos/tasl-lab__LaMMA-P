#!/bin/bash
# The released scripts with a free local language model instead of GPT-4o (a stand-in: its scores say
# nothing about the paper).
#
#   docker run --rm --gpus all -e NVIDIA_DRIVER_CAPABILITIES=all -v "$PWD/models:/models" \
#       -v "$PWD/out:/out" -e DEMO_OUT=/out --user "$(id -u):$(id -g)" \
#       osrr/tasl-lab__lamma-p:demo docker/run_llm.sh [--tasks 6.1]
#
# It only generates the plans. Generated code runs afterwards in a container without network:
#   docker run --rm --network none ... docker/start.sh --part llm --stage execute
# MODEL_FILE is downloaded into /models on first use (4.7 GB, Apache 2.0).
set -euo pipefail
MODEL_FILE="${MODEL_FILE:-qwen2.5-coder-7b-instruct-q4_k_m.gguf}"
MODEL_URL="${MODEL_URL:-https://huggingface.co/Qwen/Qwen2.5-Coder-7B-Instruct-GGUF/resolve/main/$MODEL_FILE}"
if [ ! -f "/models/$MODEL_FILE" ]; then
  curl -fL --retry 20 --retry-all-errors -C - -o "/models/$MODEL_FILE.part" "$MODEL_URL"
  mv "/models/$MODEL_FILE.part" "/models/$MODEL_FILE"
fi
LOG="${DEMO_OUT:-$(mktemp -d)}/llama_server.log"
/opt/llama/llama-server -m "/models/$MODEL_FILE" --host 127.0.0.1 --port 8081 --seed 0 \
  -c "${CONTEXT:-32768}" -np 1 -fa on -ngl "${GPU_LAYERS:-99}" >> "$LOG" 2>&1 &
SERVER=$!
trap 'kill $SERVER' EXIT
for _ in $(seq 300); do
  curl -fs http://127.0.0.1:8081/health > /dev/null && break
  kill -0 "$SERVER" || { tail -20 "$LOG"; exit 1; }
  sleep 1
done
export DEMO_LLM_URL=http://127.0.0.1:8081
xvfb-run -a -s "-screen 0 1280x1100x24" python docker/lammap_demo.py --part llm --stage generate "$@"
