cmake_minimum_required(VERSION 3.15.1)

project(qwen3_vl_web_worker LANGUAGES C CXX)

set(CMAKE_CXX_STANDARD 11)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_FLAGS "${CMAKE_CXX_FLAGS} -Wl,--allow-shlib-undefined")

if(CMAKE_VERSION VERSION_GREATER "3.15.0" AND CMAKE_SYSTEM_NAME STREQUAL "Linux")
    add_link_options("-Wl,-Bsymbolic")
endif()

if(CMAKE_SYSTEM_NAME STREQUAL "Android")
    set(TARGET_LIB_ARCH ${CMAKE_ANDROID_ARCH_ABI})
else()
    if(CMAKE_SIZEOF_VOID_P EQUAL 8)
        set(TARGET_LIB_ARCH aarch64)
    else()
        set(TARGET_LIB_ARCH armhf)
    endif()
    if(CMAKE_C_COMPILER MATCHES "uclibc")
        set(TARGET_LIB_ARCH ${TARGET_LIB_ARCH}_uclibc)
    endif()
endif()

if(CMAKE_SYSTEM_NAME MATCHES "Linux")
    set(OpenCV_DIR ${CMAKE_CURRENT_SOURCE_DIR}/../deploy/3rdparty/opencv/opencv-linux-aarch64/share/OpenCV)
elseif(CMAKE_SYSTEM_NAME MATCHES "Android")
    set(OpenCV_DIR ${CMAKE_CURRENT_SOURCE_DIR}/../deploy/3rdparty/opencv/OpenCV-android-sdk/sdk/native/jni/abi-${CMAKE_ANDROID_ARCH_ABI})
endif()
find_package(OpenCV REQUIRED)
find_package(OpenMP REQUIRED)

set(DEPLOY_DIR ${CMAKE_CURRENT_SOURCE_DIR}/../deploy)
set(RKNN_PATH ${DEPLOY_DIR}/3rdparty/librknnrt)
set(LIBRKNNRT ${RKNN_PATH}/${CMAKE_SYSTEM_NAME}/librknn_api/${TARGET_LIB_ARCH}/librknnrt.so)
set(LIBRKNNRT_INCLUDES ${RKNN_PATH}/${CMAKE_SYSTEM_NAME}/librknn_api/include)

set(RKLLM_PATH ${CMAKE_CURRENT_SOURCE_DIR}/../../../rkllm-runtime)
set(LIBRKLLMRT ${RKLLM_PATH}/${CMAKE_SYSTEM_NAME}/librkllm_api/${TARGET_LIB_ARCH}/librkllmrt.so)
set(LIBRKLLMRT_INCLUDES ${RKLLM_PATH}/${CMAKE_SYSTEM_NAME}/librkllm_api/include)

include_directories(
    ${CMAKE_CURRENT_SOURCE_DIR}/worker
    ${DEPLOY_DIR}/src
    ${LIBRKNNRT_INCLUDES}
    ${LIBRKLLMRT_INCLUDES}
)

add_executable(qwen3_vl_worker
    worker/qwen3_vl_worker.cpp
    ${DEPLOY_DIR}/src/image_enc.cc
)

target_link_libraries(qwen3_vl_worker PRIVATE
    ${OpenCV_LIBS}
    ${LIBRKNNRT}
    ${LIBRKLLMRT}
)

set_target_properties(qwen3_vl_worker PROPERTIES
    LINK_FLAGS "-Wl,--no-undefined,--version-script,${DEPLOY_DIR}/c_export.map"
)

set(CMAKE_INSTALL_PREFIX ${CMAKE_CURRENT_SOURCE_DIR}/install)
install(TARGETS qwen3_vl_worker DESTINATION bin)
install(PROGRAMS ${LIBRKNNRT} ${LIBRKLLMRT} DESTINATION lib)