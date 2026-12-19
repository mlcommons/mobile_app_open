# Apple CoreAI (ANE) Support in `mobile_back_litert`

Status report and model-generation guide for running MLPerf Mobile models on
**Apple CoreAI (Apple Neural Engine)** via LiteRT `v2.5.0` on macOS 27+ and iOS 27+.

---

## 1. Model Compatibility & Benchmark Status

All models were evaluated with `ai_edge_litert` `v2.5.0` (`apple_coreai` AOT compiler)
and `libLiteRtDispatch_AppleCoreAI.dylib`.

### Summary Table

| Benchmark | Model | AOT Compile | App Status (`SingleModelPipeline`) | macOS Latency (CPU / Metal / CoreAI) | iPhone 17 Pro (A19) Latency (Metal / CoreAI) | Notes |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| `image_classification_v2` | `MobileNetV4-Conv-Large-fp32` | **OK** (1 `DISPATCH_OP`) | **Enabled** (`CoreAI` choice) | 13.7 ms / **1.57 ms** / 6.06 ms | **3.50 ms** (259.1 QPS) / 13.25 ms (71.35 QPS) | Requires `--static-shapes`. |
| `image_classification_v2` | `MobileNetV4-Conv-Large-int8-ptq` | **OK** (1 `DISPATCH_OP`) | Not enabled | 5.9 ms / — / 52.69 ms | — | Hits `MPSGraph`/GPU fallback inside CoreAI; slower than CPU. |
| `image_classification_offline_v2` | `MobileNetV4-Conv-Large-fp32` (`batch=2`) | **OK** (1 `DISPATCH_OP`) | **Enabled** (`CoreAI` choice) | 26.62 ms / **2.30 ms** / 11.04 ms | — | Requires `--static-shapes --batch-size 2`. |
| `super_resolution` | `edsr_f32b5_fp32` | **OK** (1 `DISPATCH_OP`) | **Enabled** (`CoreAI` choice) | 148.48 ms / **8.12 ms** / 35.36 ms | — | Requires `--static-shapes`. `max_diff = 1.36e-5` vs CPU. |
| `super_resolution` | `edsr_f32b5_full_qint8` | **OK** (1 `DISPATCH_OP`) | Not enabled | **110.34 ms** / — / 115.45 ms | — | Slower than CPU. |
| `object_detection` | `mobiledet`, `mobiledet_qat` | **FAIL** | Blocked | — | — | `kLiteRtStatusErrorUnsupportedOpShapeInferer` on `CUSTOM` op (`TFLite_Detection_PostProcess`). |
| `image_segmentation_v2` | `mobile_segmenter_r4_*` (`f32`, `uint8`) | **FAIL** | Blocked | — | — | Unsupported op `SPLIT` (3 ops). |
| `natural_language_processing` | `mobilebert_*` (`float`, `int8`) | **FAIL** | Blocked | — | — | Unsupported ops `GATHER`, `STRIDED_SLICE` (4 ops). |
| `stable_diffusion` | `sd_*_litert*.tflite` (text encoder, diffusion, decoder) | **FAIL** | Blocked | — | — | Unsupported ops: `GATHER` (text encoder), `SQUARE` (decoder), `SQUARE` + `STRIDED_SLICE` (diffusion). |
| `llm-1b` | `llama_q8_ekv3072_litert` | **OK** (1 `DISPATCH_OP` per signature) | Not enabled in `LLMPipeline` | 49.10 ms/tok / **16.28 ms/tok** / 64.60 ms/tok | — | Compiles in 2.1s (`1.2 GB`), first-load specialization ~60.4s, decode slower than CPU. |

### Key Findings
- **AOT-only lowering:** `libLiteRtDispatch_AppleCoreAI` is a dispatch runtime only (no on-device `.tflite` compiler). Models must be AOT-compiled offline into portable `.aimodel` LCAI containers inside `DISPATCH_OP`s; CoreAI specializes them on-device on first load.
- **No partial-graph AOT fallback:** In `ai_edge_litert` `v2.5.0`, `apple_coreai` compiles whole subgraphs. If any op in a subgraph is unsupported (`TFLite_Detection_PostProcess`, `SPLIT`, `GATHER`, `STRIDED_SLICE`, `SQUARE`), compilation aborts rather than partitioning around the op.
- **Precision (`preserve` vs `fp16`):** Passing `apple_coreai_precision="fp16"` + `compute_unit="neural_engine"` produces nearly identical latencies to default (`5.95 ms` vs `6.07 ms` for `MobileNetV4-fp32`, `35.40 ms` vs `35.36 ms` for `edsr_fp32`, `64.60 ms/tok` vs `64.67 ms/tok` for `llama_q8_ekv3072_litert`).

---

## 2. How to Generate CoreAI Models

### Prerequisites
Create a **Python 3.12+** virtual environment (Python 3.11 fails in `ai_edge_litert`'s `apple_coreai/core/compiler.py` due to `memoryview[int]`) with LiteRT `2.5.0` and the Apple CoreAI SDK:

```shell
python3.14 -m venv /tmp/litert_coreai_venv
/tmp/litert_coreai_venv/bin/pip install \
  "ai-edge-litert==2.5.0" \
  "ai-edge-litert-sdk-apple-coreai==2.5.0"
```

### Compile the Supported App Models

Use [`aot_compile_coreai.py`](aot_compile_coreai.py) with `--static-shapes` to specialize dynamic `-1` `shapeSignature` entries before AOT compilation:

```shell
# 1. image_classification_v2 (MobileNetV4-Conv-Large-fp32, batch=1)
curl -fsSL -o /tmp/MobileNetV4-Conv-Large-fp32.tflite \
  https://mobile.mlcommons-storage.org/app-resources/models/v4_0/tflite/MobileNetV4-Conv-Large-fp32.tflite
/tmp/litert_coreai_venv/bin/python mobile_back_litert/tools/coreai/aot_compile_coreai.py \
  /tmp/MobileNetV4-Conv-Large-fp32.tflite \
  -o /tmp/coreai_out/ic \
  --static-shapes
cp /tmp/coreai_out/ic/*.tflite /tmp/litert_staging/litert/MobileNetV4-Conv-Large-fp32_coreai.tflite

# 2. image_classification_offline_v2 (MobileNetV4-Conv-Large-fp32, batch=2)
/tmp/litert_coreai_venv/bin/python mobile_back_litert/tools/coreai/aot_compile_coreai.py \
  /tmp/MobileNetV4-Conv-Large-fp32.tflite \
  -o /tmp/coreai_out/ic_b2 \
  --static-shapes --batch-size 2
cp /tmp/coreai_out/ic_b2/*.tflite /tmp/litert_staging/litert/MobileNetV4-Conv-Large-fp32_b2_coreai.tflite

# 3. super_resolution (edsr_f32b5_fp32)
curl -fsSL -o /tmp/edsr_f32b5_fp32.tflite \
  https://mobile.mlcommons-storage.org/app-resources/models/v3_0/edsr_f32b5_fp32.tflite
/tmp/litert_coreai_venv/bin/python mobile_back_litert/tools/coreai/aot_compile_coreai.py \
  /tmp/edsr_f32b5_fp32.tflite \
  -o /tmp/coreai_out/sr \
  --static-shapes
cp /tmp/coreai_out/sr/*.tflite /tmp/litert_staging/litert/edsr_f32b5_fp32_coreai.tflite
```

### Stage Models onto an iOS Device

In [`litert_settings_apple.pbtxt`](../../cpp/backend_litert/backend_settings/litert_settings_apple.pbtxt), the `CoreAI` delegate entries reference `local:///litert/<filename>`, which resolves inside the app's `Documents/litert/` directory:

```shell
BUNDLE_ID=com.mlcommons.inference-mtk
DEVICE_ID=<your-ios-udid>

for f in \
  MobileNetV4-Conv-Large-fp32_coreai.tflite \
  MobileNetV4-Conv-Large-fp32_b2_coreai.tflite \
  edsr_f32b5_fp32_coreai.tflite; do
  xcrun devicectl device copy to --device "$DEVICE_ID" \
    --domain-type appDataContainer --domain-identifier "$BUNDLE_ID" \
    --source "/tmp/litert_staging/litert/$f" \
    --destination "Documents/litert/$f"
done
```
