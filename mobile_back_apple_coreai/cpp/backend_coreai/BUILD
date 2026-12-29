# Copyright 2026 The MLPerf Authors. All Rights Reserved.
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
# ==============================================================================

load("@build_bazel_rules_apple//apple:apple.bzl", "apple_xcframework")
load("@build_bazel_rules_swift//swift:swift.bzl", "swift_library")
load("@org_tensorflow//tensorflow/lite:build_def.bzl", "tflite_jni_binary")
load("//flutter/cpp/proto:pbtxt2header.bzl", "pbtxt2header")

package(
    default_visibility = ["//visibility:public"],
    licenses = ["notice"],  # Apache 2.0
)

apple_xcframework(
    name = "libcoreaibackend",
    bundle_id = "com.mlcommons.inference.backend-coreai",
    exported_symbols_lists = ["//flutter/cpp/c:exported_symbols.lds"],
    infoplists = ["//flutter/cpp/flutter:BackendBridgeInfo.plist"],
    ios = {
        "device": ["arm64"],
    },
    minimum_os_versions = {
        "ios": "27.0",
        "macos": "27.0",
    },
    deps = [
        "//mobile_back_apple_coreai/cpp/backend_coreai:coreai_c",
    ],
)

objc_library(
    name = "apple_frameworks",
    sdk_frameworks = [
        "Accelerate",
        "CoreAI",
        "IOSurface",
    ],
)

swift_library(
    name = "coreai_util",
    srcs = [
        "coreai_llm.swift",
        "coreai_stable_diffusion.swift",
        "coreai_util.swift",
    ],
    copts = [
        "-swift-version",
        "6",
    ],
    generates_header = True,
    deps = [
        ":apple_frameworks",
    ],
)

pbtxt2header(
    name = "coreai_settings",
    srcs = [
        "coreai_settings.pbtxt",
    ],
)

cc_library(
    name = "coreai_c",
    srcs = [
        "main.cc",
    ],
    hdrs = [
        "coreai_embeddings.h",
        "coreai_nms.h",
        "coreai_transpose.h",
    ],
    copts = [
        "-x",
        "objective-c++",
        "-fobjc-arc",
    ],
    includes = ["."],
    deps = [
        ":apple_frameworks",
        ":coreai_settings",
        ":coreai_util",
        "//flutter/cpp:utils",
        "//flutter/cpp/c:headers",
    ],
    alwayslink = 1,
)

tflite_jni_binary(
    name = "libcoreaibackend.so",
    exported_symbols = "//flutter/cpp/c:exported_symbols.lds",
    linkscript = "//flutter/cpp/c:version_script.lds",
    deps = [
        ":coreai_c",
    ],
)

cc_test(
    name = "coreai_backend_test",
    srcs = ["coreai_backend_test.cc"],
    copts = [
        "-x",
        "objective-c++",
        "-fobjc-arc",
    ],
    deps = [
        ":coreai_c",
        "@com_google_googletest//:gtest_main",
    ],
)
