# CoreAI Model Conversion

This folder contains [`tflite_to_coreai.py`](tflite_to_coreai.py), which converts quantized `INT8`/`UINT8` `.tflite` models directly into Apple CoreAI `.aimodel` bundles using Apple's `coreai.authoring` API.

It does **not** depend on TensorFlow or `ai_edge_litert`; it parses the TFLite FlatBuffer directly with `tflite` and emits CoreAI MLIR.

## Setup

Requires macOS 27+ with the CoreAI SDK / local CoreAI framework and a Python virtual environment containing:

| Package | Tested Version | Purpose |
| :--- | :--- | :--- |
| `coreai-core` | `1.0.0` | `coreai.authoring` IR builder & `.aimodel` exporter (from Apple's CoreAI SDK / local wheel, not public PyPI) |
| `ml-dtypes` | `0.7.0` (`>= 0.5`) | Required by `coreai.authoring` (`float8_e8m0fnu`; older versions like `0.4.1` fail at import) |
| `tflite` | `2.18.0` | Lightweight TFLite FlatBuffer parser |
| `flatbuffers` | `26.12.11` | `flexbuffers` parsing for custom op options (`TFLite_Detection_PostProcess`) |
| `numpy` | `2.5.5` | Weight/tensor reshaping and dequantization math |

```shell
python3 -m venv venv
source venv/bin/activate
pip install /path/to/coreai_core-*.whl "ml-dtypes>=0.5" tflite flatbuffers numpy
```

*(If `coreai-core` is already installed in your CoreAI SDK Python environment, ensure `ml-dtypes>=0.5`, `tflite`, `flatbuffers`, and `numpy` are available.)*

## Download Source `.tflite` Models

Download the 5 official MLCommons reference `.tflite` models (checksums from [`tflite_settings_android.pbtxt`](../../mobile_back_tflite/cpp/backend_tflite/backend_settings/tflite_settings_android.pbtxt)):

```shell
SRC=/tmp/coreai_tflite
mkdir -p "$SRC"

curl -fL -o "$SRC/MobileNetV4-Conv-Large-int8-ptq.tflite" \
  "https://mobile.mlcommons-storage.org/app-resources/models/v4_0/tflite/MobileNetV4-Conv-Large-int8-ptq.tflite"
curl -fL -o "$SRC/mobiledet_qat.tflite" \
  "https://mobile.mlcommons-storage.org/app-resources/models/v1_0/mobiledet_qat.tflite"
curl -fL -o "$SRC/mobile_segmenter_r4_quant_argmax_uint8.tflite" \
  "https://mobile.mlcommons-storage.org/app-resources/models/v2_0/mobile_segmenter_r4_quant_argmax_uint8.tflite"
curl -fL -o "$SRC/edsr_f32b5_full_qint8.tflite" \
  "https://mobile.mlcommons-storage.org/app-resources/models/v3_0/edsr_f32b5_full_qint8.tflite"
curl -fL -o "$SRC/mobilebert_int8_384_nnapi.tflite" \
  "https://mobile.mlcommons-storage.org/app-resources/models/v0_7/mobilebert_int8_384_nnapi.tflite"

# Expected MD5 checksums:
# 590a7a88640a18d28b16b6f571cdfc93  MobileNetV4-Conv-Large-int8-ptq.tflite
# 6c7af49d97a2b2488222d94936d2dc18  mobiledet_qat.tflite
# b7a7620b8b818d64305b51ab796bfb1d  mobile_segmenter_r4_quant_argmax_uint8.tflite
# 18ce6df0e4603f4b4ee5d04193708d9c  edsr_f32b5_full_qint8.tflite
# 3944a2dee04a5f8a5fd016ac34c4d390  mobilebert_int8_384_nnapi.tflite
md5 -r "$SRC"/*.tflite
```

## CLI Usage

```shell
python3 mobile_back_apple_coreai/models/tflite_to_coreai.py \
  <input.tflite> <output.aimodel> [--no-symmetric] [--batch-size N] [--in-graph-nms]
```

* `--no-symmetric`: Disable symmetric `int8` activation Q/DQ insertion (exports W8A16 instead of W8A8).
* `--batch-size N`: Statically replace leading batch dim `1` with `N` on inputs and non-constant activation tensors (default: `1`).
* `--in-graph-nms`: Keep the legacy 4-output in-graph `fp16` Fast NMS lowering for `TFLite_Detection_PostProcess` instead of the default 3-output pure-ANE box decode + C++ greedy per-class NMS.

## Benchmark Conversion Summary

| Benchmark ID | Source `.tflite` | Output `.aimodel` | `coreai_settings.pbtxt` Notes |
| :--- | :--- | :--- | :--- |
| `image_classification_v2` | `MobileNetV4-Conv-Large-int8-ptq.tflite` | `mobilenetv4_tflite_w8a8.aimodel` | `data-format: NCHW`, default `ANE` |
| `image_classification_offline_v2` | `MobileNetV4-Conv-Large-int8-ptq.tflite` | `mobilenetv4_tflite_w8a8_b16.aimodel` | `data-format: NCHW`, `batch_size: 16`, default `ANE` |
| `object_detection` | `mobiledet_qat.tflite` | `mobiledet_w8a8.aimodel` | `data-format: NCHW`, default `ANE` |
| `image_segmentation_v2` | `mobile_segmenter_r4_quant_argmax_uint8.tflite` | `mosaic_w8a8.aimodel` | `data-format: NCHW`, default `GPU`*; W8A16 (`--no-symmetric`, filename kept for `coreai_settings.pbtxt`) |
| `super_resolution` | `edsr_f32b5_full_qint8.tflite` | `edsr_w8a8.aimodel` | `data-format: NCHW`, default `GPU`* |
| `natural_language_processing` | `mobilebert_int8_384_nnapi.tflite` | `mobilebert_w8a8.aimodel` | default `ANE` |

*\*Defaults to `GPU` on iOS due to the iOS 27.3 ANE per-query memory leak on large spatial outputs (see [iOS 27.3 ANE Memory Issue](#ios-273-ane-memory-issue) below). `ANE` and `Auto` remain selectable in the app.*

## Copy-Pasteable Commands

```shell
PYTHON=venv/bin/python
SCRIPT=mobile_back_apple_coreai/models/tflite_to_coreai.py
SRC=/tmp/coreai_tflite
OUT=/tmp/coreai_models
mkdir -p "$OUT"

# 1. Image Classification v2 (SingleStream)
"$PYTHON" "$SCRIPT" "$SRC/MobileNetV4-Conv-Large-int8-ptq.tflite" "$OUT/mobilenetv4_tflite_w8a8.aimodel"

# 2. Image Classification Offline v2 (static batch_size=16)
"$PYTHON" "$SCRIPT" "$SRC/MobileNetV4-Conv-Large-int8-ptq.tflite" "$OUT/mobilenetv4_tflite_w8a8_b16.aimodel" --batch-size 16

# 3. Object Detection (MobileDet + in-CoreAI fp16 Fast NMS)
"$PYTHON" "$SCRIPT" "$SRC/mobiledet_qat.tflite" "$OUT/mobiledet_w8a8.aimodel"

# 4. Image Segmentation v2 (MOSAIC; W8A16 --no-symmetric, filename kept to match coreai_settings.pbtxt)
"$PYTHON" "$SCRIPT" "$SRC/mobile_segmenter_r4_quant_argmax_uint8.tflite" "$OUT/mosaic_w8a8.aimodel" --no-symmetric

# 5. Super Resolution (EDSR)
"$PYTHON" "$SCRIPT" "$SRC/edsr_f32b5_full_qint8.tflite" "$OUT/edsr_w8a8.aimodel"

# 6. Natural Language Processing (MobileBERT, single ANE region)
"$PYTHON" "$SCRIPT" "$SRC/mobilebert_int8_384_nnapi.tflite" "$OUT/mobilebert_w8a8.aimodel"
```

## Key CoreAI / ANE Lowering Details & Gotchas

### 1. Symmetric W8A8 & `UINT8`-Only Range Clamping

* `_emit_sym_qdq` re-emits TFLite activations as symmetric `int8` (`zero_point=0`) `ca.quantize` / `ca.dequantize` pairs so ANE can execute W8A8 convolutions directly.
* `_emit_sym_qdq` and `_quantize_output` broadcast scale/zero-point along a non-unit channel/feature axis (`_pick_quant_axis`) rather than `axis=0` with length `1`, avoiding a CoreAI 27.3 unit-axis `quantize`/`dequantize` bug that corrupts CPU outputs and degraded iPhone 17 Pro GPU MOSAIC (`0.1212 mIoU`).
* `_clamp_to_quant_range` is intentionally restricted to **`UINT8` tensors only**:
  * On `mobiledet_qat.tflite`, `UINT8` output quantization ranges encode implicit `Relu6` bounds; skipping clamping produces `NaN` in `fp16`.
  * On `INT8` models (especially MobileBERT), clamping inserts ~2,000 extra `broadcasting_maximum` / `broadcasting_minimum` ops that prevent `conv2d + quantize` fusion on ANE (`7.28 ms → 5.33 ms`, `90.21 → 93.78` F1 on `squad_eval_mini`).

### 2. Per-Channel Weight Re-Quantization

* `UINT8` or per-tensor quantized weights (`len(scales) == 1`, e.g., MOSAIC) cause MPSGraph `contracting dimensions differ` failures if lowered directly.
* `_dequantize_weights_oihw` re-quantizes them to per-channel symmetric `int8` (`axis=0`, `zero_point=0`).

### 3. MOSAIC (`RESIZE_BILINEAR` & `ARG_MAX`)

* **`4×` / `8×` `RESIZE_BILINEAR`:** ANE compilation fails with a `PIXEL_SHUFFLE` error on large integer upsampling factors. `tflite_to_coreai.py` chains `2×` `ca.interpolate(..., "linear")` stages instead.
* **`ARG_MAX` axis:** `ca.argmax(x, axis=1)` on NCHW degrades ANE accuracy (`0.118 mIoU`). Inputs are transposed to NHWC and `ca.argmax(x, axis=3)` is emitted instead (`0.3092 mIoU`).
* **`--no-symmetric` (W8A16) recommended:** MOSAIC has 76/103 `UINT8` (`zp=0`) activations and defaults to GPU on iOS; exporting with `--no-symmetric` avoids activation Q/DQ error and improves iPhone 17 Pro GPU from `0.2639 mIoU` / `158.36 QPS` (symmetric W8A8) to `0.3110 mIoU` / `161.58 QPS`.

### 4. MobileDet (`TFLite_Detection_PostProcess`)

* The TFLite custom post-process op is parsed with `flexbuffers`. By default, `tflite_to_coreai.py` runs `fp16` box decoding, foreground score slicing, and per-anchor `max_scores` on ANE and emits 3 `Float32` outputs (`[A, 4]`, `[A, C]`, `[A]`). `libcoreaibackend` runs exact greedy per-class SSD NMS (`coreai_nms.h`, matching TFLite `use_regular_nms=True`, configured via `ssd-nms-*` in [`coreai_settings.pbtxt`](../cpp/backend_coreai/coreai_settings.pbtxt)) on CPU.
* **Why not in-graph NMS:** CoreAI's `ANECCompileOffline` fails (`CompilationFailure`) on the legacy in-graph `argsort`/Fast NMS tail, forcing GPU fallback (`394.8 QPS` / `2.53 ms` on M4; `443.39 QPS` on iPhone 17 Pro). Moving NMS to C++ yields a single pure-ANE binary (`1,343.59 QPS` / `0.74 ms` med on M4; **`1,125.23 QPS` / `0.82 ms` mean, `0.89 ms` p90** on iPhone 17 Pro) with exact `0.9238` AP@0.5 parity against TFLite on `coco-test` (`0.3219 mAP` in `coco.cc`). Pass `--in-graph-nms` only if you need the legacy 4-output graph.

### 5. MobileBERT ANE Delegation (`Code=4097` Fix & Attention Fusion)

* **Why naive `FULLY_CONNECTED` falls back to GPU:** Lowering constant-weight `FULLY_CONNECTED` via `ca.batch_matmul` with `ca.dequantize(..., axis=1)` crashes `com.apple.ANELargeModelCompilerService` with `NSCocoaErrorDomain Code=4097`, silently falling back the entire 24-layer model to GPU (`8.03 ms` med).
* **`1×1` `ca.conv2d` lowering:** Constant-weight `FULLY_CONNECTED` is lowered to `1×1` `ca.conv2d` with `w_oihw [out_dim, in_dim, 1, 1]` and `axis=0` `ca.dequantize` in a tracked channel-first `[1, C, 1, M]` (`is_cf`) layout through `ADD`, `MUL`, `RESHAPE`, and `QUANTIZE`. This compiles the entire MobileBERT graph into **1 single ANE region** with zero `Code=4097` errors (`5.33 ms` med, `93.78` F1 on `squad_eval_mini`).
* **4-head attention matmul fusion (Pre-pass 1):** `mobilebert_int8_384_nnapi.tflite` unrolls 4-head attention into 4 separate dynamic `FULLY_CONNECTED` ops followed by `CONCATENATION`. Pre-pass 1 fuses each block back into a single 4D `ca.batch_matmul` (**−1,248 ops**).
* **Q/K/V/Context transpose elimination (Pre-pass 2):** Algebraically simplifies `[1, C, 1, M] ↔ [1, H, D, M] ↔ [1, H, M, D]` split/merge-head chains around channel-first projections (**−144 transposes**).

### 6. Static Batching for Offline (`--batch-size 16`)

* `InferenceFunction.run` is **not re-entrant** on a single instance (concurrent calls corrupt outputs and drop accuracy).
* CoreAI also **serializes ANE dispatches across independent `AIModel` instances** (`1,230 Samples/s` with 4 workers vs `1,222 QPS` SingleStream).
* Exporting `mobilenetv4_tflite_w8a8_b16.aimodel` with `--batch-size 16` executes `[16, 3, 384, 384] → [16, 1000]` in a single ANE call (**`2,862.04 Samples/s`** on M6, `82.00%` accuracy; `b=4`: `2,320.94`, `b=8`: `2,557.30`). `CoreAIExecutor` automatically detects the model's leading batch dimension (`modelBatch`) and chunks larger `batch_size` requests into contiguous `IOSurface` buffers.
* For `FULLY_CONNECTED` on batched `[B, C, 1, 1]` NCHW tensors, `tflite_to_coreai.py` takes a zero-transpose `1×1` `ca.conv2d` fast path directly to `[B, out_dim, 1, 1]`.
* Note: `b=32` compiles offline via `xcrun coreai-build compile` (`h18g` `17.6s` / `h19p` `33.6s`), but stalled on runtime load/execution on M6, so **`batch_size=16`** (`7.3s` `h18g` / `13.4s` `h19p` compile) is used.

### 7. EDSR Direct-NHWC `DEPTH_TO_SPACE` Output

* When `DEPTH_TO_SPACE` is a graph output (as in EDSR `[1, 12, 540, 960] → [1, 1080, 1920, 3]`), `tflite_to_coreai.py` permutes `[n, bs, bs, c_out, h, w]` directly with `[0, 4, 1, 5, 2, 3]` into NHWC in a single op. This eliminates a second full-resolution NCHW→NHWC transpose that failed `ANECCompileOffline` on `h19p` (A20 Pro) and preserves exact `33.81 dB` PSNR.

## Staging Models on iOS

First build and install the iOS app (see [`../README.md`](../README.md#build--layout)) so the app data container for `<BUNDLE_ID>` exists on the device. Then copy each `.aimodel` bundle from `$OUT` into `Documents/coreai/` inside the container (replace `<DEVICE_UDID>` and `<BUNDLE_ID>` as needed):

```shell
OUT=/tmp/coreai_models
for model in \
  mobilenetv4_tflite_w8a8.aimodel \
  mobilenetv4_tflite_w8a8_b16.aimodel \
  mobiledet_w8a8.aimodel \
  mosaic_w8a8.aimodel \
  edsr_w8a8.aimodel \
  mobilebert_w8a8.aimodel; do
  xcrun devicectl device copy to \
    --device <DEVICE_UDID> \
    --domain-type appDataContainer \
    --domain-identifier <BUNDLE_ID> \
    --source "$OUT/$model" \
    --destination "Documents/coreai/$model"
done
```

### iOS 27.3 ANE Memory Issue

On iOS 27.3 (observed on both iPhone 17 Pro and iPhone 18 Pro), CoreAI's `.neuralEngine` (and `.default` / `"Auto"`) path fails mid-run on models with large spatial outputs (`super_resolution` and `image_segmentation_v2`). Instruments `Allocations` on iPhone 18 Pro (`edsr_w8a8.aimodel`) showed `CoreAIRuntime` allocating a brand-new **`126.56 MB` `VM: IOSurface`** on **every single query** (`32.09 GB` churned across `252` queries), and exiting after ~23 ANE queries regardless of output buffer mode (`IOSurface`, `mutableBytes:`, omitting `outputViews:`, `ComputeStream.encode` + `MTLBuffer`), pre-compiled `h19p` `.aimodelc`, or periodic `AIModel` reload. This does **not** occur on macOS 27.3 ANE or on iOS 27.3 `GPU`, so `super_resolution` and `image_segmentation_v2` default to `GPU` in [`coreai_settings.pbtxt`](../cpp/backend_coreai/coreai_settings.pbtxt).

## macOS CLI Verification

### 1. Build the CLI Runner and Backend Library

On macOS with Xcode 26+/27.3, pass the host C++17 and `-Wno-invalid-specialization` flags (`.bazelrc` sets these only under `build:ios`):

```shell
bazel build -c opt \
  --host_cxxopt=-std=c++17 \
  --cxxopt=-Wno-invalid-specialization \
  --host_cxxopt=-Wno-invalid-specialization \
  //flutter/cpp/binary:main \
  //mobile_back_apple_coreai/cpp/backend_coreai:libcoreaibackend.so
```

### 2. Download Verification Datasets

Fetch the official MLCommons datasets referenced in [`flutter/assets/tasks.pbtxt`](../../flutter/assets/tasks.pbtxt):

```shell
DATA=/tmp/coreai_datasets
mkdir -p "$DATA"

# ImageNet tiny (image_classification_v2 / image_classification_offline_v2)
curl -fL -o "$DATA/imagenet_tiny.zip" \
  "https://mobile.mlcommons-storage.org/app-resources/datasets/v5_0/imagenet_tiny.zip"
curl -fL -o "$DATA/imagenet_tiny_val.txt" \
  "https://mobile.mlcommons-storage.org/app-resources/datasets/v5_0/imagenet_tiny_val.txt"
unzip -q -o "$DATA/imagenet_tiny.zip" -d "$DATA/imagenet_tiny"

# COCO tiny (object_detection)
curl -fL -o "$DATA/coco-test.zip" \
  "https://mobile.mlcommons-storage.org/app-resources/datasets/v3_0/coco-test.zip"
curl -fL -o "$DATA/coco_val_tiny.pbtxt" \
  "https://mobile.mlcommons-storage.org/app-resources/datasets/v1_0/coco_val_tiny.pbtxt"
unzip -q -o "$DATA/coco-test.zip" -d "$DATA/coco_tiny"

# ADE20K tiny (image_segmentation_v2)
curl -fL -o "$DATA/ade20k_tiny.zip" \
  "https://mobile.mlcommons-storage.org/app-resources/datasets/v3_1/ade20k_tiny.zip"
curl -fL -o "$DATA/ade20k_tiny_annotations.zip" \
  "https://mobile.mlcommons-storage.org/app-resources/datasets/v3_1/ade20k_tiny_annotations.zip"
unzip -q -o "$DATA/ade20k_tiny.zip" -d "$DATA/ade20k_tiny_images"
unzip -q -o "$DATA/ade20k_tiny_annotations.zip" -d "$DATA/ade20k_tiny_annotations"

# SNUSR tiny (super_resolution)
curl -fL -o "$DATA/snusr_lr_png_tiny.zip" \
  "https://mobile.mlcommons-storage.org/app-resources/datasets/v3_1/snusr_lr_png_tiny.zip"
curl -fL -o "$DATA/snusr_hr_png_tiny.zip" \
  "https://mobile.mlcommons-storage.org/app-resources/datasets/v3_1/snusr_hr_png_tiny.zip"
unzip -q -o "$DATA/snusr_lr_png_tiny.zip" -d "$DATA/snusr_lr_tiny"
unzip -q -o "$DATA/snusr_hr_png_tiny.zip" -d "$DATA/snusr_hr_tiny"

# SQuAD 1.1 mini/tiny (natural_language_processing)
curl -fL -o "$DATA/squad_eval_mini.tfrecord" \
  "https://mobile.mlcommons-storage.org/app-resources/datasets/v1_0/squad_eval_mini.tfrecord"
curl -fL -o "$DATA/squad_eval_tiny.tfrecord" \
  "https://mobile.mlcommons-storage.org/app-resources/datasets/v1_0/squad_eval_tiny.tfrecord"
curl -fL -o "$DATA/squad_groundtruth.tfrecord" \
  "https://mobile.mlcommons-storage.org/app-resources/datasets/v1_0/squad_groundtruth.tfrecord"
```

### 3. Run Benchmarks

`//flutter/cpp/binary:main` exits with `LOG(FATAL)` if `--output_dir` does not already exist, so create it with `mkdir -p` first. Note also that `main` has no `--delegate` flag and uses `delegate_selected` from [`coreai_settings.pbtxt`](../cpp/backend_coreai/coreai_settings.pbtxt); to test `image_segmentation_v2` or `super_resolution` on macOS ANE instead of the default `GPU`, temporarily set `delegate_selected: "ANE"` and rebuild `libcoreaibackend.so`.

```shell
OUT=/tmp/coreai_models
DATA=/tmp/coreai_datasets
CLI=bazel-bin/flutter/cpp/binary/main
LIB=bazel-bin/mobile_back_apple_coreai/cpp/backend_coreai/libcoreaibackend.so
RES=/tmp/coreai_cli_out
mkdir -p "$RES"

# 1. Image Classification v2 (ANE, SingleStream, AccuracyOnly)
"$CLI" external image_classification_v2 \
  --model_file="$OUT/mobilenetv4_tflite_w8a8.aimodel" \
  --lib_path="$LIB" \
  --images_directory="$DATA/imagenet_tiny" \
  --groundtruth_file="$DATA/imagenet_tiny_val.txt" \
  --offset=0 --scenario=SingleStream --mode=AccuracyOnly \
  --min_query_count=100 --min_duration_ms=0 \
  --output_dir="$RES"

# 2. Image Classification Offline v2 (ANE, batch_size=16, PerformanceOnly)
"$CLI" external image_classification_offline_v2 \
  --model_file="$OUT/mobilenetv4_tflite_w8a8_b16.aimodel" \
  --lib_path="$LIB" \
  --images_directory="$DATA/imagenet_tiny" \
  --groundtruth_file="$DATA/imagenet_tiny_val.txt" \
  --offset=0 --scenario=Offline --batch_size=16 --mode=PerformanceOnly \
  --min_query_count=8192 --min_duration_ms=3000 \
  --output_dir="$RES"

# 3. Object Detection (ANE, AccuracyOnly on coco-test)
"$CLI" external object_detection \
  --model_file="$OUT/mobiledet_w8a8.aimodel" \
  --lib_path="$LIB" \
  --images_directory="$DATA/coco_tiny" \
  --groundtruth_file="$DATA/coco_val_tiny.pbtxt" \
  --offset=1 --num_classes=91 --scenario=SingleStream --mode=AccuracyOnly \
  --min_query_count=10 --min_duration_ms=0 \
  --output_dir="$RES"

# 4. Image Segmentation v2 (GPU default, AccuracyOnly on ade20k_tiny)
"$CLI" external image_segmentation_v2 \
  --model_file="$OUT/mosaic_w8a8.aimodel" \
  --lib_path="$LIB" \
  --images_directory="$DATA/ade20k_tiny_images" \
  --ground_truth_directory="$DATA/ade20k_tiny_annotations" \
  --num_class=31 --image_width=512 --image_height=512 \
  --scenario=SingleStream --mode=AccuracyOnly \
  --min_query_count=30 --min_duration_ms=0 \
  --output_dir="$RES"

# 5. Super Resolution (GPU default, AccuracyOnly on snusr_tiny)
"$CLI" external super_resolution \
  --model_file="$OUT/edsr_w8a8.aimodel" \
  --lib_path="$LIB" \
  --images_directory="$DATA/snusr_lr_tiny" \
  --ground_truth_directory="$DATA/snusr_hr_tiny" \
  --scenario=SingleStream --mode=AccuracyOnly \
  --min_query_count=2 --min_duration_ms=0 \
  --output_dir="$RES"

# 6. Natural Language Processing (ANE, AccuracyOnly on full squad_eval_mini.tfrecord -> ~93.78 F1;
# swap in squad_eval_tiny.tfrecord for the 10-sample 100.00 F1 smoke test; LoadGen AccuracyOnly
# evaluates every sample in the file regardless of --min_query_count)
"$CLI" external natural_language_processing \
  --model_file="$OUT/mobilebert_w8a8.aimodel" \
  --lib_path="$LIB" \
  --input_file="$DATA/squad_eval_mini.tfrecord" \
  --groundtruth_file="$DATA/squad_groundtruth.tfrecord" \
  --scenario=SingleStream --mode=AccuracyOnly \
  --min_duration_ms=0 \
  --output_dir="$RES"
```

*(Note: Verify the extracted subdirectory layout inside `$DATA/*` if a zip archive contains a nested folder, and adjust `--images_directory` / `--ground_truth_directory` accordingly. First-run ANE compilation is cached by CoreAI under `~/Library/Caches/coreai-cache/`; MobileBERT takes ~2.5 min cold and loads in ~0.12s warm.)*
