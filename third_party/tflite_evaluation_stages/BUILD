load("@litert//tflite:build_def.bzl", "tflite_copts")

package(
    default_visibility = ["//visibility:public"],
    licenses = ["notice"],
)

cc_library(
    name = "image_preprocessing_stage",
    srcs = ["image_preprocessing_stage.cc"],
    hdrs = ["image_preprocessing_stage.h"],
    copts = tflite_copts(),
    include_prefix = "tflite/tools/evaluation/stages",
    deps = [
        "@com_google_absl//absl/base",
        "@com_google_absl//absl/log",
        "@com_google_absl//absl/log:absl_log",
        "@com_google_absl//absl/strings",
        "@libjpeg_turbo//:jpeg",
        "@litert//tflite:string",
        "@litert//tflite/c:c_api_types",
        "@litert//tflite/c:common",
        "@litert//tflite/kernels/internal:reference_base",
        "@litert//tflite/kernels/internal:types",
        "@litert//tflite/profiling:time",
        "@litert//tflite/tools/evaluation:evaluation_stage",
        "@litert//tflite/tools/evaluation/proto:evaluation_config_cc_proto",
        "@litert//tflite/tools/evaluation/proto:evaluation_stages_cc_proto",
        "@litert//tflite/tools/evaluation/proto:preprocessing_steps_cc_proto",
        "@org_tensorflow//tensorflow/core:tflite_portable_logging",
        "@org_tensorflow//tensorflow/core/lib/png:png_io",
        "@xla//xla/tsl/util:stats_calculator_portable",
    ] + select({
        "@org_tensorflow//tensorflow:android": [
            "@org_tensorflow//tensorflow/core:portable_jpeg_internal",
        ],
        "//conditions:default": [
            "@org_tensorflow//tensorflow/core:jpeg_internal",
        ],
    }),
)

cc_library(
    name = "object_detection_average_precision_stage",
    srcs = ["object_detection_average_precision_stage.cc"],
    hdrs = ["object_detection_average_precision_stage.h"],
    copts = tflite_copts(),
    include_prefix = "tflite/tools/evaluation/stages",
    deps = [
        ":image_metrics",
        "@com_google_absl//absl/log",
        "@litert//tflite/c:c_api_types",
        "@litert//tflite/c:common",
        "@litert//tflite/tools/evaluation:evaluation_stage",
        "@litert//tflite/tools/evaluation/proto:evaluation_config_cc_proto",
        "@litert//tflite/tools/evaluation/proto:evaluation_stages_cc_proto",
        "@org_tensorflow//tensorflow/core:tflite_portable_logging",
    ],
)

cc_library(
    name = "image_metrics",
    srcs = ["utils/image_metrics.cc"],
    hdrs = ["utils/image_metrics.h"],
    copts = tflite_copts(),
    include_prefix = "tflite/tools/evaluation/stages",
    deps = [
        "@com_google_absl//absl/container:flat_hash_map",
        "@com_google_absl//absl/log",
        "@org_tensorflow//tensorflow/core:tflite_portable_logging",
    ],
)
