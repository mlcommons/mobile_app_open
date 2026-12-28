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
| **`image_segmentation_v2`** | `mosaic_w8a8.aimodel` | GPU *(iOS default)* | 238.95 QPS | `3.72 ms` / `3.84 ms` | `0.2684 mIoU`† | **553.20 QPS** | `1.73 ms` / `1.74 ms` | `0.3303 mIoU` | 0.43× |
| **`super_resolution`** | `edsr_w8a8.aimodel` | GPU *(iOS default)* | 27.87 QPS | `30.89 ms` / `31.01 ms` | `33.81 dB` | **194.45 QPS** | `4.94 ms` / `4.95 ms` | `33.75 dB` | 0.14× |
| **`natural_language_processing`** | `mobilebert_w8a8.aimodel` | ANE | 164.23 QPS | `5.33 ms` / `5.40 ms` | **`93.7788` F1** (`100.00` tiny) | **237.78 QPS** | `4.20 ms` / `4.22 ms` | `92.6121` F1 (`100.00` tiny) | 0.69× |

*†Recorded with the initial symmetric W8A8 MOSAIC export; re-exporting with `--no-symmetric` (W8A16) achieves `0.3110 mIoU` on macOS M4 GPU (`0.3111` ANE, `0.3109` CPU) and iPhone 17 Pro GPU (see [`models/README.md`](models/README.md#3-mosaic-resize_bilinear--arg_max)).*

### iPhone 17 Pro (`iOS 27.3.1`, Release): CoreAI vs CoreML

Measured on **iPhone 17 Pro** (`iPhone18,1`, Apple A19 Pro, `iOS 27.3.1` Build `24C101`) using Release mode (`WITH_APPLE=1 WITH_COREAI=1 WITH_TFLITE=1`, tiny accuracy datasets, all runs `is_result_valid: true`). **CoreAI** runs all 6 benchmarks on **`ANE`** (`libcoreaibackend`); **CoreML** uses its default **`CPU & GPU & ANE`** delegate (`libcoremlbackend`).

| Benchmark | CoreAI Throughput | CoreAI Mean / p90 | CoreAI Acc | CoreML Throughput | CoreML Mean / p90 | CoreML Acc | Ratio (CoreAI / CoreML) |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **`image_classification_v2`** | **`989.41 QPS`** | `0.97 ms` / `1.01 ms` | `82.00%` | `898.44 QPS` | `1.08 ms` / `1.11 ms` | `82.00%` | **1.10×** |
| **`image_classification_offline_v2`** | **`1,220.77 Samples/s`** (`b=16`) | — | `80.00%` | `1,090.74 Samples/s` (`b=32`) | — | `80.00%` | **1.12×** |
| **`object_detection`** | **`1,847.72 QPS`** | `0.51 ms` / `0.54 ms` | `0.3183 mAP` | `1,261.89 QPS` | `0.75 ms` / `0.79 ms` | `0.4597 mAP` | **1.46×** |
| **`image_segmentation_v2`** | **`705.30 QPS`** | `1.39 ms` / `1.42 ms` | `0.3083 mIoU` | `391.30 QPS` | `2.31 ms` / `2.56 ms` | `0.3303 mIoU` | **1.80×** |
| **`super_resolution`** | **`170.79 QPS`** | `5.30 ms` / `5.86 ms` | `33.84 dB` | `126.64 QPS` | `7.43 ms` / `7.90 ms` | `33.75 dB` | **1.35×** |
| **`natural_language_processing`** | `185.11 QPS` | `5.36 ms` / `5.40 ms` | `100.0000`‡ | **`196.14 QPS`** | `5.03 ms` / `5.10 ms` | `100.0000` | 0.94× |

*‡Tiny 10-sample `squad_eval_tiny` score. On full 100-QA `squad_eval_mini` (macOS CLI), CoreAI achieves **`94.1121` F1** vs CoreML's `92.6121` F1.*

### CoreAI ANE Reference Numbers (Previously Measured on M6)

Before the iOS 27.3 `IOSurface` churn fix was implemented, `image_segmentation_v2` and `super_resolution` were also measured on macOS 27.3 M6 ANE (where memory pressure did not trigger Jetsam):

| Benchmark | CoreAI ANE Throughput | CoreAI ANE Median | CoreAI ANE Accuracy | Ratio vs CoreML |
| :--- | :---: | :---: | :---: | :---: |
| **`image_segmentation_v2`** | `428.71 QPS` | `1.98 ms` | `0.3092 mIoU` | 0.77× |
| **`super_resolution`** | **`264.65 QPS`** | **`3.63 ms`** | **`33.84 dB`** | **1.36×** |

### CoreML Reference Models Used

From [`mobile_back_apple/cpp/backend_coreml/coreml_settings.pbtxt`](../mobile_back_apple/cpp/backend_coreml/coreml_settings.pbtxt) (all `cpu&gpu&ane`):

* `image_classification_v2` / `image_classification_offline_v2`: `https://mobile.mlcommons-storage.org/app-resources/models/v6_1/apple/MobilenetV4_Large_NCHW_w8a8.mlpackage.zip`
* `object_detection`: `https://mobile.mlcommons-storage.org/app-resources/models/v6_1/apple/MobileDet_w8a8.mlpackage.zip`
* `image_segmentation_v2`: `https://mobile.mlcommons-storage.org/app-resources/models/v6_1/apple/mosaic_tflite_asym.mlpackage.zip`
* `super_resolution`: `https://mobile.mlcommons-storage.org/app-resources/models/v6_1/apple/edsr_f32b5_tflite_sym.mlpackage.zip`
* `natural_language_processing`: `https://mobile.mlcommons-storage.org/app-resources/models/v6_1/apple/mobilebert_qat_w8a8_sym_all.mlpackage.zip`

## Notes

* **`image_classification_v2`:** CoreAI ANE slightly edges out CoreML (`1,228.42` vs `1,162.23 QPS`, identical `82.00%` accuracy).
* **`image_classification_offline_v2`:** Static batching scales cleanly on M6 ANE (`82.00%` accuracy across all): `b=4` `2,320.94 Samples/s`, `b=8` `2,557.30 Samples/s`, **`b=16` `2,862.04 Samples/s`** (**1.10×** CoreML `b=32` at `2,612.81 Samples/s`). `b=32` compiled offline to `h18g` (`17.6s`, `41 MB`) / `h19p` (`33.6s`, `40 MB`) but stalled during runtime loading/execution.
* **`object_detection`:** By default, CoreAI runs the backbone + `fp16` box decode + per-anchor `max_scores` on ANE (3 outputs) and exact greedy per-class SSD NMS (`coreai_nms.h`, matching TFLite `use_regular_nms=True`) on CPU. This eliminates the `ANECCompileOffline` failure triggered by legacy in-graph `argsort`/Fast NMS, lifting **iPhone 17 Pro ANE** from `443.39 QPS` (legacy in-graph NMS) to `1,125.23 QPS` (`0.82 ms` mean) and — once `coreai_util.swift` honors `NDArrayDescriptor.preferredStrides` to eliminate temporary `IOSurface` copies — to **`1,847.72 QPS` (`0.51 ms` mean / `0.54 ms` p90)**. On the 10-image `coco-test` split, multi-class per-anchor NMS gives `0.3183–0.3224 mAP`, matching TFLite's `0.31–0.34 mAP` range in `expected_accuracy.dart` (legacy `--in-graph-nms` took `argmax` per anchor, scoring `0.4577–0.4617 mAP` on `coco-test`). CoreML splits native `non_maximum_suppression` onto CPU while running the backbone on ANE (`1,723.67 QPS`, `0.2516 mAP` in the M6 table above).
* **`image_segmentation_v2` & `super_resolution`:** Both now default to **`ANE`** in `coreai_settings.pbtxt` after eliminating CoreAI 27.3's deferred-reclamation temporary `IOSurface` churn (see [`models/README.md`](models/README.md#ios-273-ane-memory-issue--fix)):
  * **MOSAIC** replaces `ca.argmax` + `int32` output with a pure-ANE NCHW `argmax` quantized to `uint8` (`256 KB`), removing the `ANE → GPU` split (`16.00 MB/iter` → `0.0 MB/iter`) and lifting iPhone 17 Pro from `162.16 QPS` (GPU) to **`705.30 QPS`** (**4.35×**, `1.39 ms` mean, `0.3083 mIoU`).
  * **EDSR** lowers `DEPTH_TO_SPACE` via a fixed `{0, 1}` stride-2 `ca.conv_transpose2d` (instead of a 6D transpose) into compact NCHW `[1, 3, 1080, 1920]` `int8` (`5.93 MB` vs `126.56 MB` 64-byte-padded NHWC) plus a NEON `vst3q_u8` NCHW→NHWC transpose in C++. This eliminates the `+126.56 MB/iter` stride-mismatch churn and lifts iPhone 17 Pro from `20.09 QPS` (GPU) → `107.68 QPS` (ANE, 6D transpose) → **`170.79 QPS`** (**8.50×** GPU, **1.35×** CoreML, `5.30 ms` mean, `33.84 dB`).
* **`natural_language_processing`:** CoreAI lowers constant-weight `FULLY_CONNECTED` to `1×1` `ca.conv2d` in channel-first `[1, C, 1, M]` layout with fused 4-head attention `batch_matmul` and restricts `_emit_sym_qdq` to non-square 4D tensors (`skip_square_4d=not has_4d_input`). Skipping non-4D symmetric Q/DQ avoids CoreAI 27.3's `'anec.gain_offset_control' op failed to infer returned types` bug that previously pushed all 24 transformer layers into `GPU_region_1` (`37 KB` → `1,480 KB` ANE bitcode on `h18p`), lifting **iPhone 17 Pro** from `96.45 QPS` to **`185.11 QPS`** (**1.92×**, `5.36 ms` mean, **`0.94×` CoreML**) while keeping square `[1, 4, 384, 384]` attention matrices in FP16 for **`94.1121` F1** on `squad_eval_mini` (vs CoreML `92.6121` F1).

## Build & Layout

```text
mobile_back_apple_coreai/
├── coreai_backend.mk
├── README.md
├── cpp/backend_coreai/
│   ├── BUILD
│   ├── coreai_backend_test.cc
│   ├── coreai_nms.h
│   ├── coreai_settings.pbtxt
│   ├── coreai_transpose.h
│   ├── coreai_util.swift
│   └── main.cc
└── models/
    ├── README.md
    ├── test_tflite_to_coreai.py
    └── tflite_to_coreai.py
```

```shell
# Build macOS CLI runner and backend shared library (Xcode 26+/27.3 flags)
bazel build -c opt \
  --host_cxxopt=-std=c++17 \
  --cxxopt=-Wno-invalid-specialization \
  --host_cxxopt=-Wno-invalid-specialization \
  //flutter/cpp/binary:main \
  //mobile_back_apple_coreai/cpp/backend_coreai:libcoreaibackend.so

# Build and install iOS app (with Core ML + CoreAI + TFLite)
# Note: Flutter 3.44+ enables Swift Package Manager by default, which breaks
# CocoaPods-integrated builds; disable it first and set your Apple Development
# Team and Bundle ID in Xcode (flutter/ios/Runner.xcodeproj).
flutter config --no-enable-swift-package-manager
WITH_APPLE=1 WITH_COREAI=1 WITH_TFLITE=1 make flutter/prepare flutter/ios/libs
(cd flutter && flutter build ios --release --no-pub)
xcrun devicectl device install app --device <DEVICE_UDID> flutter/build/ios/iphoneos/Runner.app
# Then stage .aimodel bundles into Documents/coreai/ per models/README.md

# Run unit tests (reuse the build flags above to avoid Bazel cache invalidation)
bazel test \
  --host_cxxopt=-std=c++17 \
  --cxxopt=-Wno-invalid-specialization \
  --host_cxxopt=-Wno-invalid-specialization \
  //mobile_back_apple_coreai/cpp/backend_coreai:coreai_backend_test
# Only requires pytest + numpy (stubs coreai/tflite/flatbuffers when absent)
pytest mobile_back_apple_coreai/models/test_tflite_to_coreai.py
```
