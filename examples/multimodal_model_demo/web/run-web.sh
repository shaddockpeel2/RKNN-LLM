#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
WORKER=${WORKER:-"${SCRIPT_DIR}/install/bin/qwen3_vl_worker"}
VISION_MODEL=${VISION_MODEL:-"${SCRIPT_DIR}/../data/rknn/qwen3-vl_vision_rk3588.rknn"}
LLM_MODEL=${LLM_MODEL:-"${SCRIPT_DIR}/../data/rkllm/qwen3-vl-2b-instruct_w8a8_rk3588.rkllm"}
RUNTIME_DIR=${RUNTIME_DIR:-"${SCRIPT_DIR}/run"}
WORKER_SOCKET=${WORKER_SOCKET:-"${RUNTIME_DIR}/worker.sock"}
HOST=${HOST:-0.0.0.0}
PORT=${PORT:-8080}
MAX_NEW_TOKENS=${MAX_NEW_TOKENS:-256}
MAX_CONTEXT_LEN=${MAX_CONTEXT_LEN:-4096}
CORE_NUM=${CORE_NUM:-1}
PLATFORM=${PLATFORM:-rk3588}
MUSIC_DIR=${MUSIC_DIR:-"${SCRIPT_DIR}/../../../music"}
MUSIC_PLAYER=${MUSIC_PLAYER:-mpv}
ASR_ENABLED=${ASR_ENABLED:-0}
ASR_PYTHON=${ASR_PYTHON:-"${SCRIPT_DIR}/../../../ASR/.venv/bin/python"}
ASR_MODEL_DIR=${ASR_MODEL_DIR:-"${SCRIPT_DIR}/../../../ASR/sherpa-onnx-rk3588-streaming-zipformer-small-bilingual-zh-en-2023-02-16"}
ASR_RUNTIME_DIR=${ASR_RUNTIME_DIR:-"${SCRIPT_DIR}/../../../ASR/rknn-runtime"}
ASR_DEVICE=${ASR_DEVICE:-plughw:3,0}
ASR_NUM_THREADS=${ASR_NUM_THREADS:-1}
ASR_RULE1_SILENCE=${ASR_RULE1_SILENCE:-1.6}
ASR_RULE2_SILENCE=${ASR_RULE2_SILENCE:-0.9}
ASR_RULE3_UTTERANCE=${ASR_RULE3_UTTERANCE:-20}
WAKE_ENABLED=${WAKE_ENABLED:-0}
WAKE_WORD=${WAKE_WORD:-小玉米}
WAKE_COMMAND_TIMEOUT=${WAKE_COMMAND_TIMEOUT:-5}
WAKE_SOUND=${WAKE_SOUND:-"${SCRIPT_DIR}/../../../examples/song/new-message-sound.mp3"}
WAKE_SOUND_PLAYER=${WAKE_SOUND_PLAYER:-mpv}

usage() {
    cat <<'EOF'
Usage: ./run-web.sh [options]

Options:
  --vision-model PATH   RKNN vision model path
  --llm-model PATH      RKLLM language model path
  --host HOST           Web bind address (default: 0.0.0.0)
  --port PORT           Web port (default: 8080)
  --core-num NUM        RKNN NPU core count (default: 1)
  --platform NAME       Target platform (default: rk3588)
  --max-new-tokens N    Generation limit (default: 256)
  --max-context-len N   Context window (default: 4096)
  --music-dir PATH       Dynamic music directory
  --music-player CMD     Audio player command (default: mpv)
  --enable-asr           Enable Type-C headset microphone ASR
  --asr-device NAME      ALSA microphone device (default: plughw:3,0)
  --asr-python PATH      ASR virtualenv Python interpreter
  --asr-model-dir PATH  Sherpa-Onnx RKNN model directory
  --asr-runtime-dir PATH ASR librknnrt.so directory
  --asr-num-threads N    ASR inference thread count (default: 1)
  --asr-rule1-silence S  Endpoint trailing silence rule 1 (default: 1.6)
  --asr-rule2-silence S  Endpoint trailing silence rule 2 (default: 0.9)
  --asr-rule3-utterance S Endpoint maximum utterance length (default: 20)
  --enable-wake-word      Enable always-on wake word recognition
  --wake-word TEXT        Wake word (default: 小玉米)
  --wake-command-timeout S Seconds to wait for a command (default: 5)
  --wake-sound PATH       Wake acknowledgement sound (default: examples/song/new-message-sound.mp3)
  --wake-sound-player CMD Sound player command (default: mpv)
  --worker PATH         Worker executable path
  --help                Show this help
EOF
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        --vision-model)
            VISION_MODEL=$2
            shift 2
            ;;
        --llm-model)
            LLM_MODEL=$2
            shift 2
            ;;
        --host)
            HOST=$2
            shift 2
            ;;
        --port)
            PORT=$2
            shift 2
            ;;
        --core-num)
            CORE_NUM=$2
            shift 2
            ;;
        --platform)
            PLATFORM=$2
            shift 2
            ;;
        --max-new-tokens)
            MAX_NEW_TOKENS=$2
            shift 2
            ;;
        --max-context-len)
            MAX_CONTEXT_LEN=$2
            shift 2
            ;;
        --music-dir)
            MUSIC_DIR=$2
            shift 2
            ;;
        --music-player)
            MUSIC_PLAYER=$2
            shift 2
            ;;
        --enable-asr)
            ASR_ENABLED=1
            shift
            ;;
        --asr-device)
            ASR_DEVICE=$2
            shift 2
            ;;
        --asr-python)
            ASR_PYTHON=$2
            shift 2
            ;;
        --asr-model-dir)
            ASR_MODEL_DIR=$2
            shift 2
            ;;
        --asr-runtime-dir)
            ASR_RUNTIME_DIR=$2
            shift 2
            ;;
        --asr-num-threads)
            ASR_NUM_THREADS=$2
            shift 2
            ;;
        --asr-rule1-silence)
            ASR_RULE1_SILENCE=$2
            shift 2
            ;;
        --asr-rule2-silence)
            ASR_RULE2_SILENCE=$2
            shift 2
            ;;
        --asr-rule3-utterance)
            ASR_RULE3_UTTERANCE=$2
            shift 2
            ;;
        --enable-wake-word)
            WAKE_ENABLED=1
            shift
            ;;
        --wake-word)
            WAKE_WORD=$2
            shift 2
            ;;
        --wake-command-timeout)
            WAKE_COMMAND_TIMEOUT=$2
            shift 2
            ;;
        --wake-sound)
            WAKE_SOUND=$2
            shift 2
            ;;
        --wake-sound-player)
            WAKE_SOUND_PLAYER=$2
            shift 2
            ;;
        --worker)
            WORKER=$2
            shift 2
            ;;
        --help)
            usage
            exit 0
            ;;
        *)
            printf 'Unknown option: %s\n\n' "$1" >&2
            usage >&2
            exit 2
            ;;
    esac
done

for required_path in "$WORKER" "$VISION_MODEL" "$LLM_MODEL"; do
    if [[ ! -f "$required_path" ]]; then
        printf 'Required file not found: %s\n' "$required_path" >&2
        exit 1
    fi
done

if [[ "$ASR_ENABLED" == 1 ]]; then
    for required_path in "$ASR_PYTHON" "$ASR_RUNTIME_DIR/librknnrt.so"; do
        if [[ ! -f "$required_path" ]]; then
            printf 'ASR file not found: %s\n' "$required_path" >&2
            exit 1
        fi
    done
    if [[ ! -d "$ASR_MODEL_DIR" ]]; then
        printf 'ASR model directory not found: %s\n' "$ASR_MODEL_DIR" >&2
        exit 1
    fi
fi

mkdir -p "$RUNTIME_DIR"
rm -f "$WORKER_SOCKET"
export LD_LIBRARY_PATH="${SCRIPT_DIR}/install/lib${LD_LIBRARY_PATH:+:${LD_LIBRARY_PATH}}"

worker_pid=""
web_pid=""
wait_for_exit() {
    local pid="$1"
    if [[ -z "$pid" ]]; then
        return
    fi
    for _ in $(seq 1 10); do
        if ! kill -0 "$pid" 2>/dev/null; then
            wait "$pid" 2>/dev/null || true
            return
        fi
        sleep 0.2
    done
    if kill -0 "$pid" 2>/dev/null; then
        kill -KILL -- "-$pid" 2>/dev/null || kill -KILL "$pid" 2>/dev/null || true
    fi
    wait "$pid" 2>/dev/null || true
}

stop_process_group() {
    local pid="$1"
    if [[ -z "$pid" ]] || ! kill -0 "$pid" 2>/dev/null; then
        return
    fi
    kill -TERM -- "-$pid" 2>/dev/null || kill -TERM "$pid" 2>/dev/null || true
}

cleanup() {
    trap - EXIT INT TERM
    stop_process_group "$web_pid"
    stop_process_group "$worker_pid"
    wait_for_exit "$web_pid"
    wait_for_exit "$worker_pid"
    rm -f "$WORKER_SOCKET"
}

handle_signal() {
    cleanup
    exit 130
}

trap cleanup EXIT
trap handle_signal INT TERM

printf 'Starting Qwen3-VL worker...\n'
setsid --wait "$WORKER" \
    "$VISION_MODEL" \
    "$LLM_MODEL" \
    "$WORKER_SOCKET" \
    "$MAX_NEW_TOKENS" \
    "$MAX_CONTEXT_LEN" \
    "$CORE_NUM" \
    "$PLATFORM" &
worker_pid=$!

ready=0
for _ in $(seq 1 300); do
    if [[ -S "$WORKER_SOCKET" ]]; then
        ready=1
        break
    fi
    if ! kill -0 "$worker_pid" 2>/dev/null; then
        printf 'Worker exited before opening its socket.\n' >&2
        exit 1
    fi
    sleep 0.2
done
if [[ "$ready" != 1 ]]; then
    printf 'Timed out waiting for worker initialization.\n' >&2
    exit 1
fi

printf 'Starting LAN Web server...\n'
web_args=(
    --host "$HOST"
    --port "$PORT"
    --worker-socket "$WORKER_SOCKET"
    --static-dir "$SCRIPT_DIR/static"
    --music-dir "$MUSIC_DIR"
    --music-player "$MUSIC_PLAYER"
)
if [[ "$ASR_ENABLED" == 1 ]]; then
    web_args+=(
        --asr-enabled
        --asr-python "$ASR_PYTHON"
        --asr-model-dir "$ASR_MODEL_DIR"
        --asr-runtime-dir "$ASR_RUNTIME_DIR"
        --asr-device "$ASR_DEVICE"
        --asr-num-threads "$ASR_NUM_THREADS"
        --asr-rule1-silence "$ASR_RULE1_SILENCE"
        --asr-rule2-silence "$ASR_RULE2_SILENCE"
        --asr-rule3-utterance "$ASR_RULE3_UTTERANCE"
    )
    if [[ "$WAKE_ENABLED" == 1 ]]; then
        web_args+=(
            --enable-wake-word
            --wake-word "$WAKE_WORD"
            --wake-command-timeout "$WAKE_COMMAND_TIMEOUT"
            --wake-sound "$WAKE_SOUND"
            --wake-sound-player "$WAKE_SOUND_PLAYER"
        )
    fi
fi
setsid --wait python3 "$SCRIPT_DIR/server.py" "${web_args[@]}" &
web_pid=$!

board_ip=$(hostname -I 2>/dev/null || true)
board_ip=${board_ip%% *}
printf '\nVision Desk is ready\n'
printf 'Open from the same Wi-Fi: http://%s:%s\n' "${board_ip:-<board-ip>}" "$PORT"
printf 'Press Ctrl+C to stop both services.\n\n'

while kill -0 "$web_pid" 2>/dev/null; do
    sleep 1
done
wait "$web_pid" 2>/dev/null || true
