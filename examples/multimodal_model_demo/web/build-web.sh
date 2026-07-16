#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
BUILD_DIR=${BUILD_DIR:-"${SCRIPT_DIR}/build"}
GCC_COMPILER=${GCC_COMPILER:-aarch64-linux-gnu}
JOBS=${JOBS:-$(nproc)}

if [[ "$GCC_COMPILER" == *gcc ]]; then
    C_COMPILER="$GCC_COMPILER"
    CXX_COMPILER="${GCC_COMPILER%gcc}g++"
elif [[ "$GCC_COMPILER" == *clang ]]; then
    C_COMPILER="$GCC_COMPILER"
    CXX_COMPILER="${GCC_COMPILER%clang}clang++"
else
    C_COMPILER="${GCC_COMPILER}-gcc"
    CXX_COMPILER="${GCC_COMPILER}-g++"
fi

rm -rf "${BUILD_DIR}"
mkdir -p "${BUILD_DIR}"
cd "${BUILD_DIR}"

cmake "${SCRIPT_DIR}" \
    -DCMAKE_C_COMPILER="${C_COMPILER}" \
    -DCMAKE_CXX_COMPILER="${CXX_COMPILER}" \
    -DCMAKE_BUILD_TYPE=Release \
    -DCMAKE_SYSTEM_NAME=Linux \
    -DCMAKE_SYSTEM_PROCESSOR=aarch64

cmake --build . --parallel "${JOBS}"
cmake --install .

printf 'worker installed at %s\n' "${SCRIPT_DIR}/install/bin/qwen3_vl_worker"