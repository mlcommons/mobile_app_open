# Apple CoreAI Backend (`mobile_back_apple_coreai`)

Native Apple CoreAI backend (`WITH_COREAI=1`, `libcoreaibackend`) for MLPerf Mobile on **iOS 27.0+** and **macOS 27.0+**.

For direct `.tflite → .aimodel` model conversion instructions, lowering details, and iOS staging steps, see [`models/README.md`](models/README.md).

## Apple M6 Performance: CoreAI vs CoreML

Measured on **Apple M6** (`macOS 27.3`, Build `26C62`) using the MLPerf Mobile CLI (`//flutter/cpp/binary:main`, `PerformanceOnly`, `--min_duration_ms=3000`, all runs `VALID`).

| Benchmark | CoreAI Model | CoreAI Accel | CoreAI Throughput | CoreAI 50th / 90th | CoreAI Accuracy | CoreML Throughput | CoreML 50th / 90th | CoreML Accuracy | Ratio (CoreAI / CoreML) |
| :--- | :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **`image_classification_v2`** | `mobilenetv4_tflite_w8a8.aimodel` | ANE | **1,228.42 QPS** | `0.81 ms` / `0.83 ms` | `82.00%` | 1,162.23 QPS | `0.86 ms` / `0.88 ms` | `82.00%` | **1.06×** |
| **`image_classification_offline_v2`** | `mobilenetv4_tflite_w8a8_b16.aimodel` | ANE (`b=16`) | **2,862.04 Samples/s** | — | `82.00%` | 2,612.81 Samples/s (`b=32`) | — | `82.00%` | **1.10×** |
| **`object_detection`** | `mobiledet_w8a8.aimodel` | ANE | 587.55 QPS | `1.56 ms` / `1.62 ms` | `0.2447 mAP` | **1,723.67 QPS** | `0.58 ms` / `0.61 ms` | `0.2516 mAP` | 0.34× |
| **`image_segmentation_v2`** | `mosaic_w8a8.aimodel` | GPU *(iOS default)* | 238.95 QPS | `3.72 ms` / `3.84 ms` | `0.2684 mIoU` | **553.20 QPS** | `1.73 ms` / `1.74 ms` | `0.3303 mIoU` | 0.43× |
| **`super_resolution`** | `edsr_w8a8.aimodel` | GPU *(iOS default)* | 27.87 QPS | `30.89 ms` / `31.01 ms` | `33.81 dB` | **194.45 QPS** | `4.94 ms` / `4.95 ms` | `33.75 dB` | 0.14× |
| **`natural_language_processing`** | `mobilebert_w8a8.aimodel` | ANE | 164.23 QPS | `5.33 ms` / `5.40 ms` | **`93.7788` F1** (`100.00` tiny) | **237.78 QPS** | `4.20 ms` / `4.22 ms` | `92.6121` F1 (`100.00` tiny) | 0.69× |

### CoreAI ANE Reference Numbers (Previously Measured on M6)

On macOS 27.3, ANE does **not** suffer from the iOS 27.3 per-query memory leak that forces `image_segmentation_v2` and `super_resolution` to default to `GPU` in [`cpp/backend_coreai/coreai_settings.pbtxt`](cpp/backend_coreai/coreai_settings.pbtxt):

| Benchmark | CoreAI ANE Throughput | CoreAI ANE Median | CoreAI ANE Accuracy | Ratio vs CoreML |
| :--- | :---: | :---: | :---: | :---: |
| **`image_segmentation_v2`** | `428.71 QPS` | `1.98 ms` | `0.3092 mIoU` | 0.77× |
| **`super_resolution`** | **`264.65 QPS`** | **`3.63 ms`** | **`33.84 dB`** | **1.36×** |

### CoreML Reference Models Used

* `image_classification_v2` / `image_classification_offline_v2`: `flutter/assets/models/MobilenetV4_Large_NCHW_w8a8.mlpackage` (`cpu&gpu&ane`)
* `object_detection`: `/private/tmp/coreml_od_test/MobileDet_w8a8.mlpackage` (`cpu&gpu&ane`)
* `image_segmentation_v2`: `/private/tmp/coreml_test/mosaic_tflite_asym.mlpackage` (`cpu&gpu&ane`)
* `super_resolution`: `flutter/assets/models/edsr_f32b5_tflite_sym.mlpackage` (`cpu&gpu&ane`)
* `natural_language_processing`: `/private/tmp/coreml_nlp_test/mobilebert_qat_w8a8_sym_all.mlpackage` (`cpu&gpu&ane`)

## Notes

* **`image_classification_v2`:** CoreAI ANE slightly edges out CoreML (`1,228.42` vs `1,162.23 QPS`, identical `82.00%` accuracy).
* **`image_classification_offline_v2`:** Static batching scales cleanly on M6 ANE (`82.00%` accuracy across all): `b=4` `2,320.94 Samples/s`, `b=8` `2,557.30 Samples/s`, **`b=16` `2,862.04 Samples/s`** (**1.10×** CoreML `b=32` at `2,612.81 Samples/s`). `b=32` compiled offline to `h18g` (`17.6s`, `41 MB`) / `h19p` (`33.6s`, `40 MB`) but stalled during runtime loading/execution.
* **`object_detection`:** CoreAI executes `fp16` box decoding + 1-pass Fast NMS (`K=32`, `max_detections=10`) inside the `.aimodel` graph (`587.55 QPS`, `0.2447 mAP`). CoreML splits native `non_maximum_suppression` onto CPU while running the backbone on ANE (`1,723.67 QPS`, `0.2516 mAP`).
* **`image_segmentation_v2` & `super_resolution`:** Both default to `GPU` in `coreai_settings.pbtxt` to avoid the iOS 27.3 ANE per-query output-buffer memory leak. On macOS M6 ANE (without the leak), EDSR beats CoreML (`264.65` vs `194.45 QPS`, `3.63 ms` vs `4.94 ms`).
* **`natural_language_processing`:** CoreAI lowers constant-weight `FULLY_CONNECTED` to `1×1` `ca.conv2d` in channel-first `[1, C, 1, M]` layout with fused 4-head attention `batch_matmul`, compiling all 24 layers into a **single ANE region** with zero `Code=4097` fallback errors (`5.33 ms` med, `93.7788` F1 on `squad_eval_mini` vs CoreML `4.20 ms` med, `92.6121` F1).

## Build & Layout

```text
mobile_back_apple_coreai/
├── coreai_backend.mk
├── README.md
├── cpp/backend_coreai/
│   ├── BUILD
│   ├── coreai_settings.pbtxt
│   ├── coreai_util.swift
│   └── main.cc
└── models/
    ├── README.md
    └── tflite_to_coreai.py
```

```shell
# Build macOS backend shared library
bazel build -c opt //mobile_back_apple_coreai/cpp/backend_coreai:libcoreaibackend.so

# Build iOS xcframeworks (with CoreML + CoreAI)
WITH_APPLE=1 WITH_COREAI=1 make flutter/ios/libs
```
