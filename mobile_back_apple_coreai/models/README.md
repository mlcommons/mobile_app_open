# CoreAI Model Conversion

This folder contains:
* [`tflite_to_coreai.py`](tflite_to_coreai.py): converts quantized `INT8`/`UINT8` `.tflite` models directly into Apple CoreAI `.aimodel` bundles using `coreai.authoring`. It does **not** depend on TensorFlow or `ai_edge_litert`; it parses the TFLite FlatBuffer directly with `tflite` and emits CoreAI MLIR.
* [`mlpackage_to_coreai.py`](mlpackage_to_coreai.py): converts Core ML MLProgram (`.mlpackage`) models (Stable Diffusion 1.5's `text_encoder`, `unet_w8`, and `vae_decoder`, and Llama 3.1 8B's 7-chunk `llama8b_lutm_c{0..6}_ane`) directly into `.aimodel` bundles via `coremltools` (`skip_model_load=True`) + `coreai.authoring`, preserving INT8 affine and sub-byte LUT (`ui2`/`ui4`/`ui6`/`ui8`) weight compression.

## Setup

Requires macOS 27+ with the CoreAI SDK / local CoreAI framework and a Python virtual environment containing:

| Package | Tested Version | Purpose |
| :--- | :--- | :--- |
| `coreai-core` | `1.0.0` | `coreai.authoring` IR builder & `.aimodel` exporter (from Apple's CoreAI SDK / local wheel, not public PyPI) |
| `ml-dtypes` | `0.7.0` (`>= 0.5`) | Required by `coreai.authoring` (`float8_e8m0fnu`; older versions like `0.4.1` fail at import) |
| `tflite` | `2.18.0` | Lightweight TFLite FlatBuffer parser |
| `flatbuffers` | `26.12.11` | `flexbuffers` parsing for custom op options (`TFLite_Detection_PostProcess`) |
| `numpy` | `2.5.5` | Weight/tensor reshaping and dequantization math |
| `coremltools` | `>= 8.0` | Required by `mlpackage_to_coreai.py` to read `.mlpackage` MIL graphs (`skip_model_load=True`) |

```shell
python3 -m venv venv
source venv/bin/activate
pip install /path/to/coreai_core-*.whl "ml-dtypes>=0.5" tflite flatbuffers numpy coremltools
```

*(If `coreai-core` is already installed in your CoreAI SDK Python environment, ensure `ml-dtypes>=0.5`, `tflite`, `flatbuffers`, `numpy`, and `coremltools` are available.)*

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
# TFLite -> CoreAI (vision & NLP benchmarks)
python3 mobile_back_apple_coreai/models/tflite_to_coreai.py \
  <input.tflite> <output.aimodel> [--no-symmetric] [--batch-size N] [--in-graph-nms] [--nhwc-output] [--in-graph-embeddings]

# Core ML MLProgram (.mlpackage) -> CoreAI (Stable Diffusion 1.5 & Llama 3.1 8B)
python3 mobile_back_apple_coreai/models/mlpackage_to_coreai.py \
  <input.mlpackage> <output.aimodel> [--in-graph-embeddings] [--keep-last-pos-gather]
```

* `tflite_to_coreai.py` flags:
  * `--no-symmetric`: Disable symmetric `int8` activation Q/DQ insertion (exports W8A16 instead of W8A8).
  * `--batch-size N`: Statically replace leading batch dim `1` with `N` on inputs and non-constant activation tensors (default: `1`).
  * `--in-graph-nms`: Keep the legacy 4-output in-graph `fp16` Fast NMS lowering for `TFLite_Detection_PostProcess` instead of the default 3-output pure-ANE box decode + C++ greedy per-class NMS.
  * `--nhwc-output`: Keep the legacy NHWC `[1, H, W, C]` output for `DEPTH_TO_SPACE` graph outputs instead of the default compact NCHW `[1, C, H, W]` output.
  * `--in-graph-embeddings`: Keep MobileBERT embedding `GATHER`, trigram, position-add, and `input_mask` ops inside the graph instead of exporting `cpu_embeddings.bin` for pure-ANE execution.
* `mlpackage_to_coreai.py` flags:
  * `--in-graph-embeddings`: Keep large (`>=32k` vocab) palettized `embed_tokens` inside the graph instead of exporting `cpu_embed_lut.bin` (`CALUT001`).
  * `--keep-last-pos-gather`: Keep dynamic `last_pos` `gather` instead of rewriting it to an `fp16` `last_pos_mask` + `mul` + `reduce_sum(axis=3)`.

## Benchmark Conversion Summary

| Benchmark ID | Converter | Source Model | Output `.aimodel` | `coreai_settings.pbtxt` Notes |
| :--- | :--- | :--- | :--- | :--- |
| `image_classification_v2` | `tflite_to_coreai.py` | `MobileNetV4-Conv-Large-int8-ptq.tflite` | `mobilenetv4_tflite_w8a8.aimodel` | `data-format: NCHW`, default `ANE` |
| `image_classification_offline_v2` | `tflite_to_coreai.py` | `MobileNetV4-Conv-Large-int8-ptq.tflite` | `mobilenetv4_tflite_w8a8_b16.aimodel` | `data-format: NCHW`, `batch_size: 16`, default `ANE` |
| `object_detection` | `tflite_to_coreai.py` | `mobiledet_qat.tflite` | `mobiledet_w8a8.aimodel` | `data-format: NCHW`, `ssd-nms-*`, default `ANE` |
| `image_segmentation_v2` | `tflite_to_coreai.py` | `mobile_segmenter_r4_quant_argmax_uint8.tflite` | `mosaic_w8a8.aimodel` | `data-format: NCHW`, default `ANE` (symmetric W8A8, pure-ANE `argmax` → `uint8`)* |
| `super_resolution` | `tflite_to_coreai.py` | `edsr_f32b5_full_qint8.tflite` | `edsr_w8a8.aimodel` | `data-format: NCHW`, `output-data-format: NCHW`, default `ANE`* |
| `natural_language_processing` | `tflite_to_coreai.py` | `mobilebert_int8_384_nnapi.tflite` | `mobilebert_w8a8.aimodel` | default `ANE`; bundles `cpu_embeddings.bin` for pure-ANE zero-GPU-region execution |
| `stable_diffusion` | `mlpackage_to_coreai.py` | `{text_encoder,unet_w8,vae_decoder}.mlpackage` | `stable_diffusion/{text_encoder,unet_w8,vae_decoder}.aimodel` | `pipeline: StableDiffusionPipeline`, default `ANE` |
| `llm-8b` | `mlpackage_to_coreai.py` | `llama8b_lutm_c{0..6}_ane.mlpackage` | `llama8b/llama8b_lutm_c{0..6}_ane.aimodel` | `pipeline: LLMPipeline`, `llama3_1b.spm.model`, `c0` bundles `cpu_embed_lut.bin`, default `ANE` |
| `llm-8b-instruct` | `mlpackage_to_coreai.py` | `llama8b_lutm_c{0..6}_ane.mlpackage` | `llama8b/llama8b_lutm_c{0..6}_ane.aimodel` | Same 7 chunks as `llm-8b` (`LLMPipeline`), `llama3_1b.spm.model`, default `ANE` |

*\*All 9 benchmarks default to `ANE` after resolving the iOS 27.3 temporary `IOSurface` churn issue (see [iOS 27.3 ANE Memory Issue & Fix](#ios-273-ane-memory-issue--fix) below).*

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

# 3. Object Detection (MobileDet pure-ANE box decode + C++ greedy per-class NMS)
"$PYTHON" "$SCRIPT" "$SRC/mobiledet_qat.tflite" "$OUT/mobiledet_w8a8.aimodel"

# 4. Image Segmentation v2 (MOSAIC; symmetric W8A8, pure-ANE argmax -> uint8)
"$PYTHON" "$SCRIPT" "$SRC/mobile_segmenter_r4_quant_argmax_uint8.tflite" "$OUT/mosaic_w8a8.aimodel"

# 5. Super Resolution (EDSR)
"$PYTHON" "$SCRIPT" "$SRC/edsr_f32b5_full_qint8.tflite" "$OUT/edsr_w8a8.aimodel"

# 6. Natural Language Processing (MobileBERT, single ANE region)
"$PYTHON" "$SCRIPT" "$SRC/mobilebert_int8_384_nnapi.tflite" "$OUT/mobilebert_w8a8.aimodel"
```

## Key CoreAI / ANE Lowering Details & Gotchas

### 1. Symmetric W8A8 & `UINT8`-Only Range Clamping

* `_emit_sym_qdq` re-emits TFLite activations as symmetric `int8` (`zero_point=0`) `ca.quantize` / `ca.dequantize` pairs so ANE can execute W8A8 convolutions directly.
* `_emit_sym_qdq` restricts symmetric Q/DQ to **4D tensors** (CoreAI 27.3 rejects non-4D symmetric Q/DQ with `'anec.gain_offset_control' op failed to infer returned types`, silently pushing MobileBERT's 24 layers to GPU) and supports `skip_square_4d=True` (automatically enabled when `not has_4d_input`) to keep `[1, H, S, S]` attention score/mask/softmax matrices in FP16 while all vision tensors remain W8A8.
* `_emit_sym_qdq` and `_quantize_output` broadcast scale/zero-point along a non-unit channel/feature axis (`_pick_quant_axis`) rather than `axis=0` with length `1`, avoiding a CoreAI 27.3 unit-axis `quantize`/`dequantize` bug that corrupts CPU outputs and degraded iPhone 17 Pro GPU MOSAIC (`0.1212 mIoU`).
* `_clamp_to_quant_range` is intentionally restricted to **`UINT8` tensors only**:
  * On `mobiledet_qat.tflite`, `UINT8` output quantization ranges encode implicit `Relu6` bounds; skipping clamping produces `NaN` in `fp16`.
  * On `INT8` models (especially MobileBERT), clamping inserts ~2,000 extra `broadcasting_maximum` / `broadcasting_minimum` ops that prevent `conv2d + quantize` fusion on ANE (`7.28 ms → 5.33 ms`, `90.21 → 93.78` F1 on `squad_eval_mini`).

### 2. Per-Channel Weight Re-Quantization

* `UINT8` or per-tensor quantized weights (`len(scales) == 1`, e.g., MOSAIC) cause MPSGraph `contracting dimensions differ` failures if lowered directly.
* `_dequantize_weights_oihw` re-quantizes them to per-channel symmetric `int8` (`axis=0`, `zero_point=0`).

### 3. MOSAIC (`RESIZE_BILINEAR` & Pure-ANE `ARG_MAX`)

* **`4×` / `8×` `RESIZE_BILINEAR`:** ANE compilation fails with a `PIXEL_SHUFFLE` error on large integer upsampling factors. `tflite_to_coreai.py` chains `2×` `ca.interpolate(..., "linear")` stages instead.
* **Pure-ANE `ARG_MAX` → `uint8`:** `ca.argmax` and `int32` outputs force `specialized_model_1.mpsgraph` to split MOSAIC into `ANE_region_0_0` + `GPU_region_0`, churning a `16.00 MB` intermediate `IOSurface` per query. For 4D NCHW channel-axis `ARG_MAX` graph outputs with `C <= 255`, `tflite_to_coreai.py` emits an exact first-index pure-ANE lowering (`reduce_max` → `broadcasting_equal` → `mul([C..1])` → `reduce_max` → `sub(C)`) quantized to `uint8` (`[1, 1, 512, 512]`, `256 KB`, compact strides). Both `h18p` and `h19p` compile with `mps.fullyPlacedOnANE` and `mps.noGPUActivity`.
* **Symmetric W8A8 vs `--no-symmetric` (W8A16) on ANE:** On macOS M4 ANE, symmetric W8A8 runs **1.37× faster** (`717.86` vs `523.09 QPS`) with `0.3083 mIoU` vs `0.3111 mIoU`. On **iPhone 17 Pro ANE**, symmetric W8A8 achieves **`705.30 QPS`** (**4.35×** GPU `162.16 QPS`) and `0.3083 mIoU`; on **iPhone 18 Pro ANE**, it achieves **`852.12 QPS`** (**1.62×** CoreML's `525.44 QPS`, `0.3083 mIoU`). (`--no-symmetric` remains available if running on GPU or prioritizing the `+0.003 mIoU` difference.)

### 4. MobileDet (`TFLite_Detection_PostProcess`)

* The TFLite custom post-process op is parsed with `flexbuffers`. By default, `tflite_to_coreai.py` runs `fp16` box decoding, foreground score slicing, and per-anchor `max_scores` on ANE and emits 3 `Float32` outputs (`[A, 4]`, `[A, C]`, `[A]`). `libcoreaibackend` runs exact greedy per-class SSD NMS (`coreai_nms.h`, matching TFLite `use_regular_nms=True`, configured via `ssd-nms-*` in [`coreai_settings.pbtxt`](../cpp/backend_coreai/coreai_settings.pbtxt)) on CPU.
* **Why not in-graph NMS:** CoreAI's `ANECCompileOffline` fails (`CompilationFailure`) on the legacy in-graph `argsort`/Fast NMS tail, forcing GPU fallback (`394.8 QPS` / `2.53 ms` on M4; `443.39 QPS` on iPhone 17 Pro). Moving NMS to C++ yields a single pure-ANE binary (`1,343.59 QPS` / `0.74 ms` med on M4; `1,125.23 QPS` / `0.82 ms` mean, `0.89 ms` p90 on iPhone 17 Pro, lifting to **`1,847.72 QPS` / `0.51 ms` mean, `0.54 ms` p90** after honoring `preferredStrides` in `coreai_util.swift`; **`2,246.14 QPS` / `0.42 ms` mean** on iPhone 18 Pro) with exact `0.9238` AP@0.5 parity against TFLite on `coco-test` (`0.3219 mAP` in `coco.cc`). Pass `--in-graph-nms` only if you need the legacy 4-output graph.

### 5. MobileBERT ANE Delegation (`Code=4097` Fix & Attention Fusion)

* **Why naive `FULLY_CONNECTED` falls back to GPU:** Lowering constant-weight `FULLY_CONNECTED` via `ca.batch_matmul` with `ca.dequantize(..., axis=1)` crashes `com.apple.ANELargeModelCompilerService` with `NSCocoaErrorDomain Code=4097`, silently falling back the entire 24-layer model to GPU (`8.03 ms` med).
* **`1×1` `ca.conv2d` lowering:** Constant-weight `FULLY_CONNECTED` is lowered to `1×1` `ca.conv2d` with `w_oihw [out_dim, in_dim, 1, 1]` and `axis=0` `ca.dequantize` in a tracked channel-first `[1, C, 1, M]` (`is_cf`) layout through `ADD`, `MUL`, `RESHAPE`, and `QUANTIZE`. This compiles the entire MobileBERT graph into **1 single ANE region** with zero `Code=4097` errors (`5.33 ms` med, `93.78` F1 on `squad_eval_mini`).
* **Non-4D `anec.gain_offset_control` fallback fix:** Emitting symmetric `int8` Q/DQ on 2D/3D tensors triggers `'anec.gain_offset_control' op failed to infer returned types` in CoreAI 27.3, silently sending all 24 MobileBERT layers into `GPU_region_1` (leaving only `37 KB` of ANE bitcode on `h18p`; `87.0 QPS` on M4, `96.45 QPS` on iPhone 17 Pro). Restricting `_emit_sym_qdq` to 4D tensors keeps all 24 layers on ANE (`GPU_region_1 = 0`, `1,480 KB` bitcode on `h18p`, `2,722 KB` on `h19p`).
* **FP16 attention score matrices (`skip_square_4d=not has_4d_input`):** Keeping `[1, 4, 384, 384]` attention score/mask/softmax tensors in FP16 preserves **`94.1121` F1** on `squad_eval_mini` (vs `90.9667` F1 if quantized, and vs CoreML's `92.6121` F1) while lifting M4 ANE from `87.0 → 200.86 QPS` and **iPhone 17 Pro ANE** from `96.45 → 185.11 QPS` (**1.92×**).
* **CPU-side embedding front-end (`cpu_embeddings.bin`, default):** By default, `tflite_to_coreai.py` detects MobileBERT's 3-input `INT32` front-end (`GATHER` word/segment embeddings, trigram `STRIDED_SLICE` + `PAD` + `CONCATENATION`, `input_mask` `CAST`/broadcast/`SUB`/`MUL`, and `position_embeddings` `ADD`), removes those ops from the graph, exports a 4-`float16`-input model (`trigram_emb [1, 384, 1, 384]`, `seg_pos_emb [1, 512, 1, 384]`, `attn_mask_mul [1, 1, 1, 384]`, `attn_mask_add [1, 1, 1, 384]`, all compact), and writes `<output.aimodel>/cpu_embeddings.bin` (`CAEMB001`, 64-byte header + `fp16` `word_emb [V, D]` + `seg_pos_cf [S, H, L]`, `8.2 MB`; `main.mlirb` shrinks from `29.4 MB` to `21.6 MB`). `libcoreaibackend` (`coreai_embeddings.h`) auto-detects `cpu_embeddings.bin`, keeps exposing `3 × Int32 [384]` to `squad.cc`, and runs the 8×8 tiled trigram gather, run-merged segment+position lookup, and mask generation on CPU. Both `h18p` and `h19p` compile with zero GPU regions (`mps.fullyPlacedOnANE = True`, `mps.noGPUActivity = True`), lifting macOS M4 ANE to **`231.24 QPS`** (`4.32 ms` mean), **iPhone 16 Pro ANE** to **`195.69 QPS`** (**1.12×** CoreML's `174.16 QPS`), **iPhone 17 Pro ANE** from `185.11` to **`219.75 QPS`** (`4.47 ms` mean / `4.55 ms` p90, **1.12×** CoreML's `196.14 QPS`; `218.05 QPS` in the 3-pass warmed & cooled sweep), and **iPhone 18 Pro ANE** to **`302.48 QPS`** (`3.26 ms` mean / `3.31 ms` p90, **1.40×** CoreML's `215.59 QPS`). Pass `--in-graph-embeddings` to keep the legacy 3-`int32`-input graph.
* **4-head attention matmul fusion (Pre-pass 1):** `mobilebert_int8_384_nnapi.tflite` unrolls 4-head attention into 4 separate dynamic `FULLY_CONNECTED` ops followed by `CONCATENATION`. Pre-pass 1 fuses each block back into a single 4D `ca.batch_matmul` (**−1,248 ops**).
* **Q/K/V/Context transpose elimination (Pre-pass 2):** Algebraically simplifies `[1, C, 1, M] ↔ [1, H, D, M] ↔ [1, H, M, D]` split/merge-head chains around channel-first projections (**−144 transposes**).

### 6. Static Batching for Offline (`--batch-size 16`)

* `InferenceFunction.run` is **not re-entrant** on a single instance (concurrent calls corrupt outputs and drop accuracy).
* CoreAI also **serializes ANE dispatches across independent `AIModel` instances** (`1,230 Samples/s` with 4 workers vs `1,222 QPS` SingleStream).
* Exporting `mobilenetv4_tflite_w8a8_b16.aimodel` with `--batch-size 16` executes `[16, 3, 384, 384] → [16, 1000]` in a single ANE call (**`2,867.96 Samples/s`** on M6, `82.00%` accuracy; `b=4`: `2,320.94`, `b=8`: `2,557.30`; **`1,220.77 Samples/s` / `1.12×`** on iPhone 17 Pro; **`2,327.85 Samples/s` / `1.45×`** on iPhone 18 Pro). `CoreAIExecutor` automatically detects the model's leading batch dimension (`modelBatch`) and chunks larger `batch_size` requests into contiguous `IOSurface` buffers.
* For `FULLY_CONNECTED` on batched `[B, C, 1, 1]` NCHW tensors, `tflite_to_coreai.py` takes a zero-transpose `1×1` `ca.conv2d` fast path directly to `[B, out_dim, 1, 1]`.
* Note: `b=32` compiles offline via `xcrun coreai-build compile` (`h18g` `17.6s` / `h19p` `33.6s`), but stalled on runtime load/execution on M6, so **`batch_size=16`** (`7.3s` `h18g` / `13.4s` `h19p` compile) is used.

### 7. EDSR `conv_transpose2d` `DEPTH_TO_SPACE` (Compact NCHW Output)

* By default, `tflite_to_coreai.py` lowers `DEPTH_TO_SPACE` (`[1, 12, 540, 960] → [1, 3, 1080, 1920]`) via a fixed `{0, 1}` stride-`bs` **`ca.conv_transpose2d`** (`[c_in, c_out, bs, bs]`) in compact **NCHW** `int8` instead of a 6D `reshape → transpose([0, 3, 4, 1, 5, 2]) → reshape`. On M4 ANE, the isolated op drops from `61.81 ms` to **`0.36 ms`**, lifting full EDSR from `113.53 → 212.04 QPS` (**1.87×**), **iPhone 17 Pro ANE** from `107.68 → 170.79 QPS` (**1.59×**, **1.35×** CoreML), and **iPhone 18 Pro ANE** to **`342.09 QPS`** (`2.77 ms` mean, **1.83×** CoreML) with exact **`33.84 dB`** PSNR.
* Because width `1920` is a multiple of 64, ANE's `preferredStrides` are 100% compact (`5.93 MiB`, **21.3× smaller** than NHWC `[1, 1080, 1920, 3]`'s 64-byte-aligned `126.56 MiB` stride), eliminating per-query `IOSurface` churn. `libcoreaibackend` transposes `[3, 1080, 1920] → [1080, 1920, 3]` via NEON `vst3q_u8` when `output-data-format: "NCHW"` is set in `coreai_settings.pbtxt`.
* Pass `--nhwc-output` only if you need the legacy direct-NHWC `[0, 4, 1, 5, 2, 3]` export.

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

Expected on-device layout under `Documents/coreai/` (after staging SD and Llama below):

```text
Documents/coreai/
├── mobilenetv4_tflite_w8a8.aimodel
├── mobilenetv4_tflite_w8a8_b16.aimodel
├── mobiledet_w8a8.aimodel
├── mosaic_w8a8.aimodel
├── edsr_w8a8.aimodel
├── mobilebert_w8a8.aimodel              # includes cpu_embeddings.bin
├── stable_diffusion/
│   ├── text_encoder.aimodel
│   ├── unet_w8.aimodel
│   └── vae_decoder.aimodel
└── llama8b/
    ├── llama8b_lutm_c0_ane.aimodel      # includes cpu_embed_lut.bin
    └── llama8b_lutm_c{1..6}_ane.aimodel
```

## Stable Diffusion 1.5 (`.mlpackage → .aimodel`)

[`mlpackage_to_coreai.py`](mlpackage_to_coreai.py) extracts the MIL IR from Core ML `.mlpackage` bundles (`coremltools` with `skip_model_load=True`) and lowers it directly to `coreai.authoring`.

```shell
SD_SRC=/tmp/sd_mlpackages
SD_OUT=/tmp/coreai_models/stable_diffusion
mkdir -p "$SD_SRC" "$SD_OUT"

for name in text_encoder unet_w8 vae_decoder; do
  curl -fL -o "$SD_SRC/${name}.mlpackage.zip" \
    "https://mobile.mlcommons-storage.org/app-resources/models/v6_1/apple/${name}.mlpackage.zip"
  unzip -q -o "$SD_SRC/${name}.mlpackage.zip" -d "$SD_SRC"
  python3 mobile_back_apple_coreai/models/mlpackage_to_coreai.py \
    "$SD_SRC/${name}.mlpackage" \
    "$SD_OUT/${name}.aimodel"
done
```

To stage Stable Diffusion on iOS:

```shell
xcrun devicectl device copy to \
  --device <DEVICE_UDID> \
  --domain-type appDataContainer \
  --domain-identifier <BUNDLE_ID> \
  --source "$SD_OUT" \
  --destination "Documents/coreai/stable_diffusion"
```

### Key Stable Diffusion 1.5 Lowering & Runtime Details

* **Pure-ANE lowering:** `mlpackage_to_coreai.py` lowers `text_encoder`, `unet_w8` (INT8 affine weights), and `vae_decoder` directly to `.aimodel` bundles (`GPU_region = False`, `fullyPlacedOnANE = True` for `unet_w8` and `vae_decoder` on `h18p`).
* **Stride-aware & typed I/O (`coreai_stable_diffusion.swift`):** `text_encoder.input_ids` expects **`float32`** (`preferredStrides = [80, 1]`), not `int32`, and `unet_w8.encoder_hidden_states` (`[2, 768, 1, 77]` `fp16`) uses ANE-padded **`preferredStrides = [73728, 96, 96, 1]`** (`77 → 96`). `SDTensorBuffer` honors `preferredStrides` / `minimumByteCount` on both writes (`writeFloats`) and readbacks, achieving `0.2488–0.2489` CLIP accuracy on the 150-sample `coco_gen_test` split (matching CoreML's `0.2483`): **`3.87 s` mean** on Apple M6 (`1.29×` CoreML p50, `0.2488` CLIP), **`6.72 s` mean** on iPhone 17 Pro (`1.02×` CoreML mean, `0.2489` CLIP), and **`4.42 s` mean** on iPhone 18 Pro cool (`0.23 QPS`, **`1.28×`** CoreML, `0.2488` CLIP).

## Llama 3.1 8B (`.mlpackage → .aimodel`)

[`mlpackage_to_coreai.py`](mlpackage_to_coreai.py) converts all 7 Core ML Llama 3.1 8B chunks (`prefill` + `decode` functions with shared weights) directly to `.aimodel` bundles (`~4.86 GiB` total).

```shell
LLM_SRC=/tmp/llama8b_mlpackages
LLM_OUT=/tmp/coreai_models/llama8b
mkdir -p "$LLM_SRC" "$LLM_OUT"

for i in 0 1 2 3 4 5 6; do
  name="llama8b_lutm_c${i}_ane"
  curl -fL -o "$LLM_SRC/${name}.mlpackage.zip" \
    "https://mobile.mlcommons-storage.org/app-resources/models/v6_1/apple/${name}.mlpackage.zip"
  unzip -q -o "$LLM_SRC/${name}.mlpackage.zip" -d "$LLM_SRC"
  python3 mobile_back_apple_coreai/models/mlpackage_to_coreai.py \
    "$LLM_SRC/${name}.mlpackage" \
    "$LLM_OUT/${name}.aimodel"
done
```

### Key Llama 3.1 8B Lowering & Runtime Details

* **Pipeline & runtime (`coreai_llm.swift`):** `LLMPipeline` chains 7 multi-function (`prefill` + `decode`) chunks (`llama8b_lutm_c{0..6}_ane.aimodel`, `~4.86 GiB` total) with `contextLength = 3072`, persistent `IOSurface`-backed KV-cache and hidden-state buffers honoring `preferredStrides`, greedy decoding, and BOS token `128000` insertion when absent. The SentencePiece tokenizer (`llama3_1b.spm.model`) is downloaded automatically by the iOS app via `coreai_settings.pbtxt`.
* **LSB-first sub-byte LUT packing (`_pack_subbyte_lsb`) & `DenseResourceElementsAttr`:** `ca.constant.constant` writes unpacked 1-byte/element buffers for sub-byte integers, causing wrong outputs and `MetalPerformanceShadersGraph_host` `ConstantOpLowering` `SIGSEGV`s past ~100 MB. Writing LSB-first bit-packed `DenseResourceElementsAttr` buffers fixes `ui4` and enables native `ui6` LUT weights.
* **Cross-function weight deduplication:** Weight handles are deduplicated by `(kind, bits, shape, sha256)` so `decode` and `prefill` share each chunk's weights once.
* **CPU-side embedding LUT offload (`cpu_embed_lut.bin`, default):** Large (`>=32k` vocab) palettized `embed_tokens` tables in chunk 0 (`[128256, 4096]`, 6-bit LUT) fail `ANECCompileOffline` inside the graph. By default, `mlpackage_to_coreai.py` writes `<c0.aimodel>/cpu_embed_lut.bin` (`CALUT001`, `377 MB`) and replaces `input_ids` with `hidden`. [`coreai_llm.swift`](../cpp/backend_coreai/coreai_llm.swift) reads `cpu_embed_lut.bin` via `mmap`. Pass `--in-graph-embeddings` to disable.
* **`last_pos_mask` rewrite (default):** Chunk 6's `prefill` dynamic `last_pos` `gather` fails `ANECCompileOffline`. By default, `mlpackage_to_coreai.py` replaces `last_pos` with an `fp16` `[1, 1, 1, T]` `last_pos_mask` + `mul` + `reduce_sum(axis=3)`. Pass `--keep-last-pos-gather` to disable.
* **iOS resident-model memory strategy (`lazyChunkMemory`):** On iOS, keeping all 7 `AIModel` instances resident while deferring `decodeFn` loading until decode, keeping at most one `prefillFn` active at a time, sharing `newKeys`/`newValues` scratch `IOSurface`s across chunks with matching descriptors, and calling explicit `CoreAILlm.close()` inside `@autoreleasepool` on teardown runs both `PerformanceOnly` and full `AccuracyOnly` with zero Jetsam and improves iPhone 17 Pro `llm-8b` from `4.19 TPS` / `352.72 ms` TPOT / `15.743 s` TTFT (reload-per-phase) to **`10.43 TPS` w/ loadgen (`91.97 ms` mean TPOT / `4.263 s` mean TTFT)**.
* **Observed performance & accuracy (CoreAI `ANE` vs CoreML `CPU & ANE`):**
  * **Apple M6:** `llm-8b` **`16.50 TPS`** (`51.51 ms` p50 TPOT / `1,857.8 ms` p50 TTFT, `62.00%` TinyMMLU — exact CoreML parity, **1.29×** TPS); `llm-8b-instruct` **`19.44 TPS`** (`51.90 ms` p50 TPOT / `1,860.3 ms` p50 TTFT, `59.77%` full 33-sample IFEval, **1.24×** TPS).
  * **iPhone 17 Pro:** `llm-8b` **`10.43 TPS`** (`91.97 ms` mean TPOT / `4.263 s` mean TTFT, **1.60×** TPS / **1.83×** TPOT); `llm-8b-instruct` **`10.29 TPS`** (`92.23 ms` mean TPOT / `3.915 s` mean TTFT, **1.25×** TPS / **2.30×** TPOT).
  * **iPhone 18 Pro:** `llm-8b` **`15.87 TPS`** (`17.27 tok/s` app, `57.90 ms` mean TPOT / `2.514 s` mean TTFT, **`62.00%` TinyMMLU** — exact CoreML parity, **1.61×** app `tok/s` / **2.17×** TTFT); `llm-8b-instruct` **`27.24 TPS`** (`16.70 tok/s` app, `59.89 ms` mean TPOT / `2.321 s` mean TTFT, **`59.77%` IFEval** — exact M6/CoreML parity, **2.15×** app `tok/s` / **2.67×** TTFT).

To stage Llama 3.1 8B on iOS (plus the SentencePiece tokenizer if not downloaded automatically):

```shell
xcrun devicectl device copy to \
  --device <DEVICE_UDID> \
  --domain-type appDataContainer \
  --domain-identifier <BUNDLE_ID> \
  --source "$LLM_OUT" \
  --destination "Documents/coreai/llama8b"
```

### iOS 27.3 ANE Memory Issue & Fix

Previously on iOS 27.3, `super_resolution` (EDSR) and `image_segmentation_v2` (MOSAIC) crashed mid-run on `.neuralEngine` due to CoreAI 27.3's deferred reclamation (~1s delay before freeing temporary `IOSurface`s) whenever ANE could not write directly into the caller's output buffer:

1. **EDSR (`+126.56 MB/iter`):** `coreai_util.swift` passed compact `6.22 MB` `IOSurface` buffers (`strides: []`), mismatching ANE's 64-byte-aligned NHWC `preferredStrides = [132710400, 122880, 64, 1]`. Fixed by honoring `NDArrayDescriptor.preferredStrides` / `minimumByteCount` in `TensorBuffer` (also lifting MobileDet from `1,125` to **`1,848 QPS`** on iPhone 17 Pro!) and exporting EDSR as compact NCHW (`5.93 MiB`) + NEON `vst3q_u8` transpose in C++.
2. **MOSAIC (`+16.00 MB/iter`):** `ca.argmax` + `int32` output forced an `ANE → GPU` partition split with a `16.00 MB` intermediate `IOSurface` per query. Fixed with a pure-ANE NCHW `argmax` quantized to `uint8` (`256 KB`), keeping both `h18p` and `h19p` 100% on ANE (`mps.fullyPlacedOnANE`, `mps.noGPUActivity`).
3. **Cache-eviction retry:** `CoreAIExecutor` also catches stale `MPSGraphNDXRuntime` cache errors on load, calls `AIModelCache.default.deleteEntries(for: url)`, and retries once automatically.

Verified on macOS 27.3 ANE (`0.0 MB/iter` growth over 80 iterations on both models) and **iPhone 17 Pro & iPhone 18 Pro (`iOS 27.3.1`, Release)**: all 9 benchmarks now default to **`ANE`** in [`coreai_settings.pbtxt`](../cpp/backend_coreai/coreai_settings.pbtxt) and vision/NLP runs complete with `is_result_valid: true`.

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

# COCO Gen & CLIP evaluator (stable_diffusion)
curl -fL -o "$DATA/coco_gen_test.tfrecord" \
  "https://mobile.mlcommons-storage.org/app-resources/datasets/v4_1/coco_gen_test.tfrecord"
curl -fL -o "$DATA/coco_gen_full.tfrecord" \
  "https://mobile.mlcommons-storage.org/app-resources/datasets/v4_1/coco_gen_full.tfrecord"
curl -fL -o "$DATA/clip_model_512x512_openai-clip-vit-large-patch14.tflite" \
  "https://mobile.mlcommons-storage.org/app-resources/datasets/v4_1/clip_model_512x512_openai-clip-vit-large-patch14.tflite"

# TinyMMLU, IFEval, and tokenizer (llm-8b / llm-8b-instruct)
curl -fL -o "$DATA/tinymmlu.tfrecord" \
  "https://mobile.mlcommons-storage.org/app-resources/datasets/v6_0/tinymmlu.tfrecord"
curl -fL -o "$DATA/tiny33_ifeval.tfrecord" \
  "https://mobile.mlcommons-storage.org/app-resources/datasets/v6_0/tiny33_ifeval.tfrecord"
curl -fL -o "$DATA/llama3_1b.spm.model" \
  "https://mobile.mlcommons-storage.org/app-resources/datasets/v6_0/llama3_1b.spm.model"
```

### 3. Run Benchmarks

`//flutter/cpp/binary:main` exits with `LOG(FATAL)` if `--output_dir` does not already exist, so create it with `mkdir -p` first. Note also that `main` has no `--delegate` flag and uses `delegate_selected` from [`coreai_settings.pbtxt`](../cpp/backend_coreai/coreai_settings.pbtxt); all 9 benchmarks default to `ANE`.

```shell
OUT=/tmp/coreai_models
SD_OUT="$OUT/stable_diffusion"
LLM_OUT="$OUT/llama8b"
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

# 4. Image Segmentation v2 (ANE, AccuracyOnly on ade20k_tiny)
"$CLI" external image_segmentation_v2 \
  --model_file="$OUT/mosaic_w8a8.aimodel" \
  --lib_path="$LIB" \
  --images_directory="$DATA/ade20k_tiny_images" \
  --ground_truth_directory="$DATA/ade20k_tiny_annotations" \
  --num_class=31 --image_width=512 --image_height=512 \
  --scenario=SingleStream --mode=AccuracyOnly \
  --min_query_count=30 --min_duration_ms=0 \
  --output_dir="$RES"

# 5. Super Resolution (ANE, AccuracyOnly on snusr_tiny)
"$CLI" external super_resolution \
  --model_file="$OUT/edsr_w8a8.aimodel" \
  --lib_path="$LIB" \
  --images_directory="$DATA/snusr_lr_tiny" \
  --ground_truth_directory="$DATA/snusr_hr_tiny" \
  --scenario=SingleStream --mode=AccuracyOnly \
  --min_query_count=2 --min_duration_ms=0 \
  --output_dir="$RES"

# 6. Natural Language Processing (ANE, AccuracyOnly on full squad_eval_mini.tfrecord -> ~92.11 F1
# with default cpu_embeddings.bin, or ~94.11 F1 with --in-graph-embeddings; swap in
# squad_eval_tiny.tfrecord for the 10-sample 100.00 F1 smoke test; LoadGen AccuracyOnly
# evaluates every sample in the file regardless of --min_query_count)
"$CLI" external natural_language_processing \
  --model_file="$OUT/mobilebert_w8a8.aimodel" \
  --lib_path="$LIB" \
  --input_file="$DATA/squad_eval_mini.tfrecord" \
  --groundtruth_file="$DATA/squad_groundtruth.tfrecord" \
  --scenario=SingleStream --mode=AccuracyOnly \
  --min_duration_ms=0 \
  --output_dir="$RES"

# 7. Stable Diffusion 1.5 (ANE, AccuracyOnly on coco_gen_test -> ~0.2488 CLIP)
"$CLI" external stable_diffusion \
  --model_file="$SD_OUT" \
  --lib_path="$LIB" \
  --input_tfrecord="$DATA/coco_gen_test.tfrecord" \
  --input_clip_model="$DATA/clip_model_512x512_openai-clip-vit-large-patch14.tflite" \
  --custom_config=stable_diffusion_seed:633994880,stable_diffusion_num_steps:20 \
  --scenario=SingleStream --mode=AccuracyOnly \
  --min_duration_ms=0 \
  --output_dir="$RES"

# 8. Llama 3.1 8B (ANE, AccuracyOnly on TinyMMLU -> 62.00%)
"$CLI" external llm-8b \
  --model_file="$LLM_OUT" \
  --lib_path="$LIB" \
  --input_tfrecord="$DATA/tinymmlu.tfrecord" \
  --sp_path="$DATA/llama3_1b.spm.model" \
  --scenario=SingleStream --mode=AccuracyOnly \
  --min_duration_ms=0 \
  --output_dir="$RES"

# 9. Llama 3.1 8B Instruct (ANE, AccuracyOnly on tiny33_ifeval)
"$CLI" external llm-8b-instruct \
  --model_file="$LLM_OUT" \
  --lib_path="$LIB" \
  --input_tfrecord="$DATA/tiny33_ifeval.tfrecord" \
  --sp_path="$DATA/llama3_1b.spm.model" \
  --scenario=SingleStream --mode=AccuracyOnly \
  --min_duration_ms=0 \
  --output_dir="$RES"
```

*(For LLM `PerformanceOnly` runs, use `--mode=PerformanceOnly --min_query_count=10 --min_duration_ms=10000` for `llm-8b` and `--min_query_count=3 --min_duration_ms=10000` for `llm-8b-instruct`. For Stable Diffusion `PerformanceOnly`, swap in `--input_tfrecord="$DATA/coco_gen_full.tfrecord"` and omit `--input_clip_model`.)*

*(Note: Verify the extracted subdirectory layout inside `$DATA/*` if a zip archive contains a nested folder, and adjust `--images_directory` / `--ground_truth_directory` accordingly. First-run ANE compilation is cached by CoreAI under `~/Library/Caches/coreai-cache/`; MobileBERT takes ~2.5 min cold and loads in ~0.12s warm.)*
