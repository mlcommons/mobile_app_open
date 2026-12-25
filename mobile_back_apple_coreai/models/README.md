# CoreAI Model Conversion

This folder contains [`tflite_to_coreai.py`](tflite_to_coreai.py), which converts quantized `INT8`/`UINT8` `.tflite` models directly into Apple CoreAI `.aimodel` bundles using Apple's `coreai.authoring` API.

It does **not** depend on TensorFlow or `ai_edge_litert`; it parses the TFLite FlatBuffer directly with `tflite` and emits CoreAI MLIR.

## Setup

Requires macOS 27+ with the CoreAI SDK / local CoreAI framework and a Python virtual environment containing:

| Package | Tested Version | Purpose |
| :--- | :--- | :--- |
| `coreai-core` | `1.0.0` | `coreai.authoring` IR builder & `.aimodel` exporter |
| `tflite` | `2.18.0` | Lightweight TFLite FlatBuffer parser |
| `flatbuffers` | `26.12.11` | `flexbuffers` parsing for custom op options (`TFLite_Detection_PostProcess`) |
| `numpy` | `2.5.5` | Weight/tensor reshaping and dequantization math |

```shell
python3 -m venv venv
source venv/bin/activate
pip install coreai-core tflite flatbuffers numpy
```

## CLI Usage

```shell
python3 mobile_back_apple_coreai/models/tflite_to_coreai.py \
  <input.tflite> <output.aimodel> [--no-symmetric] [--batch-size N]
```

* `--no-symmetric`: Disable symmetric `int8` activation Q/DQ insertion (exports W8A16 instead of W8A8).
* `--batch-size N`: Statically replace leading batch dim `1` with `N` on inputs and non-constant activation tensors (default: `1`).

## Benchmark Conversion Summary

| Benchmark ID | Source `.tflite` | Output `.aimodel` | `coreai_settings.pbtxt` Notes |
| :--- | :--- | :--- | :--- |
| `image_classification_v2` | `mobilenetv4_conv_large` static INT8 `.tflite` | `mobilenetv4_tflite_w8a8.aimodel` | `data-format: NCHW`, default `ANE` |
| `image_classification_offline_v2` | `mobilenetv4_conv_large` static INT8 `.tflite` | `mobilenetv4_tflite_w8a8_b16.aimodel` | `data-format: NCHW`, `batch_size: 16`, default `ANE` |
| `object_detection` | `mobiledet_qat.tflite` | `mobiledet_w8a8.aimodel` | `data-format: NCHW`, default `ANE` |
| `image_segmentation_v2` | `mobile_segmenter_r4_quant_argmax_uint8.tflite` | `mosaic_w8a8.aimodel` | `data-format: NCHW`, default `GPU`* |
| `super_resolution` | `edsr_f32b5_full_qint8.tflite` | `edsr_w8a8.aimodel` | `data-format: NCHW`, default `GPU`* |
| `natural_language_processing` | `mobilebert_int8_384_nnapi.tflite` | `mobilebert_w8a8.aimodel` | default `ANE` |

*\*Defaults to `GPU` on iOS due to the iOS 27.3 ANE per-query memory leak on large spatial outputs (see [iOS 27.3 ANE Memory Issue](#ios-273-ane-memory-issue) below). `ANE` and `Auto` remain selectable in the app.*

## Copy-Pasteable Commands

```shell
PYTHON=/tmp/coreai_opt_venv/bin/python
SCRIPT=mobile_back_apple_coreai/models/tflite_to_coreai.py
OUT=/tmp/coreai_native

# 1. Image Classification v2 (SingleStream)
$PYTHON $SCRIPT /private/tmp/coreai_models_int8_static.tflite $OUT/mobilenetv4_tflite_w8a8.aimodel

# 2. Image Classification Offline v2 (static batch_size=16)
$PYTHON $SCRIPT /private/tmp/coreai_models_int8_static.tflite $OUT/mobilenetv4_tflite_w8a8_b16.aimodel --batch-size 16

# 3. Object Detection (MobileDet + in-CoreAI fp16 Fast NMS)
$PYTHON $SCRIPT /tmp/coreai_models_other/mobiledet_qat.tflite $OUT/mobiledet_w8a8.aimodel

# 4. Image Segmentation v2 (MOSAIC)
$PYTHON $SCRIPT /tmp/coreai_models_other/mobile_segmenter_r4_quant_argmax_uint8.tflite $OUT/mosaic_w8a8.aimodel

# 5. Super Resolution (EDSR)
$PYTHON $SCRIPT /tmp/coreai_models_other/edsr_f32b5_full_qint8.tflite $OUT/edsr_w8a8.aimodel

# 6. Natural Language Processing (MobileBERT, single ANE region)
$PYTHON $SCRIPT /tmp/coreai_models_other/mobilebert_int8_384_nnapi.tflite $OUT/mobilebert_w8a8.aimodel
```

## Key CoreAI / ANE Lowering Details & Gotchas

### 1. Symmetric W8A8 & `UINT8`-Only Range Clamping

* `_emit_sym_qdq` re-emits TFLite activations as symmetric `int8` (`zero_point=0`) `ca.quantize` / `ca.dequantize` pairs so ANE can execute W8A8 convolutions directly.
* `_clamp_to_quant_range` is intentionally restricted to **`UINT8` tensors only**:
  * On `mobiledet_qat.tflite`, `UINT8` output quantization ranges encode implicit `Relu6` bounds; skipping clamping produces `NaN` in `fp16`.
  * On `INT8` models (especially MobileBERT), clamping inserts ~2,000 extra `broadcasting_maximum` / `broadcasting_minimum` ops that prevent `conv2d + quantize` fusion on ANE (`7.28 ms → 5.33 ms`, `90.21 → 93.78` F1 on `squad_eval_mini`).

### 2. Per-Channel Weight Re-Quantization

* `UINT8` or per-tensor quantized weights (`len(scales) == 1`, e.g., MOSAIC) cause MPSGraph `contracting dimensions differ` failures if lowered directly.
* `_dequantize_weights_oihw` re-quantizes them to per-channel symmetric `int8` (`axis=0`, `zero_point=0`).

### 3. MOSAIC (`RESIZE_BILINEAR` & `ARG_MAX`)

* **`4×` / `8×` `RESIZE_BILINEAR`:** ANE compilation fails with a `PIXEL_SHUFFLE` error on large integer upsampling factors. `tflite_to_coreai.py` chains `2×` `ca.interpolate(..., "linear")` stages instead.
* **`ARG_MAX` axis:** `ca.argmax(x, axis=1)` on NCHW degrades ANE accuracy (`0.118 mIoU`). Inputs are transposed to NHWC and `ca.argmax(x, axis=3)` is emitted instead (`0.3092 mIoU`).

### 4. MobileDet (`TFLite_Detection_PostProcess`)

* The TFLite custom post-process op is parsed with `flexbuffers` and lowered directly into the `.aimodel` graph as `fp16` box decoding plus a 1-pass vectorized Fast NMS (`k_top = min(32, num_anchors)`, `max_detections = 10`), avoiding CPU round-trips for box decoding/NMS.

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

Copy each `.aimodel` bundle into `Documents/coreai/` inside the app's data container (replace `<DEVICE_UDID>` and `<BUNDLE_ID>` as needed):

```shell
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
    --source /tmp/coreai_native/$model \
    --destination Documents/coreai/$model
done
```

### iOS 27.3 ANE Memory Issue

On iOS 27.3 (observed on both iPhone 17 Pro and iPhone 18 Pro), CoreAI's `.neuralEngine` (and `.default` / `"Auto"`) path fails mid-run on models with large spatial outputs (`super_resolution` and `image_segmentation_v2`). Instruments `Allocations` on iPhone 18 Pro (`edsr_w8a8.aimodel`) showed `CoreAIRuntime` allocating a brand-new **`126.56 MB` `VM: IOSurface`** on **every single query** (`32.09 GB` churned across `252` queries), and exiting after ~23 ANE queries regardless of output buffer mode (`IOSurface`, `mutableBytes:`, omitting `outputViews:`, `ComputeStream.encode` + `MTLBuffer`), pre-compiled `h19p` `.aimodelc`, or periodic `AIModel` reload. This does **not** occur on macOS 27.3 ANE or on iOS 27.3 `GPU`, so `super_resolution` and `image_segmentation_v2` default to `GPU` in [`coreai_settings.pbtxt`](../cpp/backend_coreai/coreai_settings.pbtxt).

## macOS CLI Verification

Build the backend library and run any benchmark through `//flutter/cpp/binary:main`:

```shell
bazel build -c opt //mobile_back_apple_coreai/cpp/backend_coreai:libcoreaibackend.so

# Example: MobileBERT AccuracyOnly on squad_eval_mini.tfrecord
bazel-bin/flutter/cpp/binary/main external natural_language_processing \
  --model_file=/tmp/coreai_native/mobilebert_w8a8.aimodel \
  --lib_path=bazel-bin/mobile_back_apple_coreai/cpp/backend_coreai/libcoreaibackend.so \
  --input_file=flutter/assets/datasets/squad_eval_mini.tfrecord \
  --groundtruth_file=flutter/assets/datasets/squad_groundtruth.tfrecord \
  --scenario=SingleStream --mode=AccuracyOnly \
  --min_query_count=10 --min_duration_ms=0 \
  --output_dir=/tmp/coreai_nlp_out

# Example: Offline MobileNetV4 (batch_size=16) PerformanceOnly
bazel-bin/flutter/cpp/binary/main external image_classification_offline_v2 \
  --model_file=/tmp/coreai_native/mobilenetv4_tflite_w8a8_b16.aimodel \
  --lib_path=bazel-bin/mobile_back_apple_coreai/cpp/backend_coreai/libcoreaibackend.so \
  --images_directory=/tmp/coreai_datasets/imagenet_tiny \
  --groundtruth_file=flutter/assets/datasets/imagenet_tiny_val.txt \
  --offset=0 --scenario=Offline --batch_size=16 --mode=PerformanceOnly \
  --min_query_count=8192 --min_duration_ms=3000 \
  --output_dir=/tmp/coreai_offline_test
```

*(Note: First-run ANE compilation is cached by CoreAI under `~/Library/Caches/coreai-cache/`; MobileBERT takes ~2.5 min cold and loads in ~0.12s warm.)*
