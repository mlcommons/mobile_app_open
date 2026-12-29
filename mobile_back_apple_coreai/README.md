# Apple CoreAI Backend (`mobile_back_apple_coreai`)

Native Apple CoreAI backend (`WITH_COREAI=1`, `libcoreaibackend`) for MLPerf Mobile on **iOS 27.0+** and **macOS 27.0+**.

For direct `.tflite → .aimodel` and `.mlpackage → .aimodel` model conversion instructions, lowering details, and iOS staging steps, see [`models/README.md`](models/README.md).

## Apple M6 Performance: CoreAI vs CoreML

Measured on **Apple M6** (`macOS 27.3.1`, Build `26C91`) using the MLPerf Mobile CLI (`//flutter/cpp/binary:main`, `PerformanceOnly`, `--min_duration_ms=3000`, all runs `VALID`).

| Benchmark | CoreAI Model | CoreAI Accel | CoreAI Throughput | CoreAI 50th / 90th | CoreAI Accuracy | CoreML Throughput | CoreML 50th / 90th | CoreML Accuracy | Ratio (CoreAI / CoreML) |
| :--- | :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **`image_classification_v2`** | `mobilenetv4_tflite_w8a8.aimodel` | ANE | **1,307.76 QPS** | `0.76 ms` / `0.79 ms` | `82.00%` | 1,162.23 QPS | `0.86 ms` / `0.88 ms` | `82.00%` | **1.13×** |
| **`image_classification_offline_v2`** | `mobilenetv4_tflite_w8a8_b16.aimodel` | ANE (`b=16`) | **2,867.96 Samples/s** | — | `82.00%` | 2,612.81 Samples/s (`b=32`) | — | `82.00%` | **1.10×** |
| **`object_detection`** | `mobiledet_w8a8.aimodel` | ANE | **2,648.53 QPS** | `0.38 ms` / `0.39 ms` | `0.3183 mAP` | 1,723.67 QPS | `0.58 ms` / `0.61 ms` | `0.2516 mAP` | **1.54×** |
| **`image_segmentation_v2`** | `mosaic_w8a8.aimodel` | ANE | **875.94 QPS** | `1.08 ms` / `1.13 ms` | `0.3083 mIoU`† | 553.20 QPS | `1.73 ms` / `1.74 ms` | `0.3303 mIoU` | **1.58×** |
| **`super_resolution`** | `edsr_w8a8.aimodel` | ANE | **474.52 QPS** | `2.02 ms` / `2.09 ms` | `33.84 dB` | 194.45 QPS | `4.94 ms` / `4.95 ms` | `33.75 dB` | **2.44×** |
| **`natural_language_processing`** | `mobilebert_w8a8.aimodel` | ANE | **328.05 QPS** | `3.03 ms` / `3.08 ms` | `92.1121` F1 | 237.78 QPS | `4.20 ms` / `4.22 ms` | `92.6121` F1 | **1.38×** |
| **`stable_diffusion`** | `text_encoder`, `unet_w8`, `vae_decoder.aimodel` | ANE | **0.26 QPS** | `3,810.33 ms` / `3,834.13 ms` | `0.1505` CLIP | 0.20 QPS | `4,986.95 ms` / `11,883.36 ms` | — | **1.31×** (50th%) |
| **`llm-8b`** | `llama8b_lutm_c{0..6}_ane.aimodel` | ANE | **16.50 TPS** (`14.89` w/o) | `51.51 ms` TPOT / `1,857.8 ms` TTFT | `62.00%` | 12.76 TPS (`11.55` w/o) | `61.02 ms` TPOT / `2,930.6 ms` TTFT | `62.00%` | **1.29×** TPS (**1.57×** TTFT) |
| **`llm-8b-instruct`** | `llama8b_lutm_c{0..6}_ane.aimodel` | ANE | **19.44 TPS** (`15.39` w/o) | `51.90 ms` TPOT / `1,860.3 ms` TTFT | `73.33%` (3q)§ | 15.69 TPS (`12.30` w/o) | `61.49 ms` TPOT / `2,807.9 ms` TTFT | `73.33%` (3q) | **1.24×** TPS (**1.53×** TTFT) |

*†Recorded with symmetric W8A8 MOSAIC (`pure-ANE argmax -> uint8`); re-exporting with `--no-symmetric` (W8A16) achieves `0.3110–0.3111 mIoU` (see [`models/README.md`](models/README.md#3-mosaic-resize_bilinear--arg_max)).*

*§Full 33-sample IFEval `AccuracyOnly` on M6 CoreAI ANE: `0.734375` instruction-level loose, `0.656250` instruction-level strict, `0.545455` prompt-level loose, `0.454545` prompt-level strict (`59.7656%`). LLM `PerformanceOnly` runs used `--min_query_count=10` (`llm-8b`) / `3` (`llm-8b-instruct`), `--min_duration_ms=10000`.*

### iPhone 17 Pro (`iOS 27.3.1`, Release): CoreAI vs CoreML

Measured on **iPhone 17 Pro** (`iPhone18,1`, Apple A19 Pro, `iOS 27.3.1` Build `24C101`) using Release mode (`WITH_APPLE=1 WITH_COREAI=1 WITH_TFLITE=1`, tiny accuracy datasets, all runs `is_result_valid: true`). **CoreAI** runs all 6 benchmarks on **`ANE`** (`libcoreaibackend`); **CoreML** uses its default **`CPU & GPU & ANE`** delegate (`libcoremlbackend`).

| Benchmark | CoreAI Throughput | CoreAI Mean / p90 | CoreAI Acc | CoreML Throughput | CoreML Mean / p90 | CoreML Acc | Ratio (CoreAI / CoreML) |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **`image_classification_v2`** | **`989.41 QPS`** | `0.97 ms` / `1.01 ms` | `82.00%` | `898.44 QPS` | `1.08 ms` / `1.11 ms` | `82.00%` | **1.10×** |
| **`image_classification_offline_v2`** | **`1,220.77 Samples/s`** (`b=16`) | — | `80.00%` | `1,090.74 Samples/s` (`b=32`) | — | `80.00%` | **1.12×** |
| **`object_detection`** | **`1,847.72 QPS`** | `0.51 ms` / `0.54 ms` | `0.3183 mAP` | `1,261.89 QPS` | `0.75 ms` / `0.79 ms` | `0.4597 mAP` | **1.46×** |
| **`image_segmentation_v2`** | **`705.30 QPS`** | `1.39 ms` / `1.42 ms` | `0.3083 mIoU` | `391.30 QPS` | `2.31 ms` / `2.56 ms` | `0.3303 mIoU` | **1.80×** |
| **`super_resolution`** | **`170.79 QPS`** | `5.30 ms` / `5.86 ms` | `33.84 dB` | `126.64 QPS` | `7.43 ms` / `7.90 ms` | `33.75 dB` | **1.35×** |
| **`natural_language_processing`** | **`219.75 QPS`** | `4.47 ms` / `4.55 ms` | `80.00%`‡ | `196.14 QPS` | `5.03 ms` / `5.10 ms` | `100.0000` | **1.12×** |

*‡Tiny 5-sample `integrationTestRun` SQuAD score (within MLPerf's `[0.80, 1.00]` Apple Core ML interval in `expected_accuracy.dart`). On 100-sample `squad_eval_mini` (macOS CLI), pure-ANE CPU-embedding W8A8 MobileBERT scores `92.1121` F1 (FP16 reference matches in-graph identically at `94.4000` vs `94.4000` F1; previous in-graph W8A8 scored `94.1121` F1 vs CoreML's `92.6121` F1).*

In a back-to-back 3-pass **warmed & cooled** `integrationTestRun` sweep (`coreai_cold` → 60s cooldown → `coreml` with 20s cooldowns → 60s cooldown → `coreai_warm` with 20s cooldowns; all runs `VALID`), **Core AI (`ANE`)** beat **Core ML (`CPU & GPU & ANE`)** on **all 6 of 6 benchmarks** on both **iPhone 16 Pro** and **iPhone 17 Pro**:

#### iPhone 16 Pro (`iPhone17,1`, `iOS 27.3.1`, Warmed & Cooled)

| Benchmark | Core AI Warm (`ANE`) | Core AI Mean / p90 | Core ML (`CPU & GPU & ANE`) | Core ML Mean / p90 | Acc (CoreAI / CoreML) | Ratio (Warm CoreAI / CoreML) |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| **`image_classification_v2`** | **`917.96 QPS`** | `1.03 ms` / `1.09 ms` | `814.39 QPS` | `1.18 ms` / `1.23 ms` | `82.00%` / `82.00%` | **1.13×** |
| **`image_classification_offline_v2`** | **`1,251.21 Samples/s`** (`b=16`) | — | `1,019.73 Samples/s` (`b=32`) | — | `80.00%` / `80.00%` | **1.23×** |
| **`object_detection`** | **`1,695.75 QPS`** | `0.55 ms` / `0.59 ms` | `1,243.59 QPS` | `0.75 ms` / `0.80 ms` | `0.3224` / `0.4597 mAP` | **1.36×** |
| **`image_segmentation_v2`** | **`669.23 QPS`** | `1.43 ms` / `1.49 ms` | `431.77 QPS` | `2.26 ms` / `2.32 ms` | `0.3083` / `0.3303 mIoU` | **1.55×** |
| **`super_resolution`** | **`151.12 QPS`** | `6.38 ms` / `6.62 ms` | `78.08 QPS` | `11.94 ms` / `12.81 ms` | `0.3384` / `0.3375 dB` | **1.94×** |
| **`natural_language_processing`** | **`195.69 QPS`** | `4.99 ms` / `5.11 ms` | `174.16 QPS` | `5.65 ms` / `5.74 ms` | `80.00%` / `100.00%` | **1.12×** |

#### iPhone 17 Pro (`iPhone18,1`, `iOS 27.3.1`, Warmed & Cooled)

| Benchmark | Core AI Warm (`ANE`) | Core AI Mean / p90 | Core ML (`CPU & GPU & ANE`) | Core ML Mean / p90 | Acc (CoreAI / CoreML) | Ratio (Warm CoreAI / CoreML) |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| **`image_classification_v2`** | **`969.81 QPS`** | `0.99 ms` / `1.03 ms` | `892.76 QPS` | `1.09 ms` / `1.12 ms` | `82.00%` / `82.00%` | **1.09×** |
| **`image_classification_offline_v2`** | **`1,262.44 Samples/s`** (`b=16`) | — | `1,095.72 Samples/s` (`b=32`) | — | `80.00%` / `80.00%` | **1.15×** |
| **`object_detection`** | **`1,753.75 QPS`** | `0.54 ms` / `0.57 ms` | `1,249.67 QPS` | `0.75 ms` / `0.80 ms` | `0.3219` / `0.4597 mAP` | **1.40×** |
| **`image_segmentation_v2`** | **`710.19 QPS`** | `1.37 ms` / `1.41 ms` | `387.95 QPS` | `2.34 ms` / `2.58 ms` | `0.3083` / `0.3303 mIoU` | **1.83×** |
| **`super_resolution`** | **`154.57 QPS`** | `5.60 ms` / `6.47 ms` | `127.47 QPS` | `7.38 ms` / `7.84 ms` | `0.3384` / `0.3375 dB` | **1.21×** |
| **`natural_language_processing`** | **`218.05 QPS`** | `4.47 ms` / `4.59 ms` | `196.11 QPS` | `5.03 ms` / `5.10 ms` | `80.00%` / `100.00%` | **1.11×** |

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

* **`image_classification_v2`:** CoreAI ANE beats CoreML on M6 (**`1,307.76`** vs `1,162.23 QPS`, identical `82.00%` accuracy).
* **`image_classification_offline_v2`:** Static batching scales cleanly on M6 ANE (`82.00%` accuracy across all): `b=4` `2,320.94 Samples/s`, `b=8` `2,557.30 Samples/s`, **`b=16` `2,867.96 Samples/s`** (**1.10×** CoreML `b=32` at `2,612.81 Samples/s`). `b=32` compiled offline to `h18g` (`17.6s`, `41 MB`) / `h19p` (`33.6s`, `40 MB`) but stalled during runtime loading/execution.
* **`object_detection`:** By default, CoreAI runs the backbone + `fp16` box decode + per-anchor `max_scores` on ANE (3 outputs) and exact greedy per-class SSD NMS (`coreai_nms.h`, matching TFLite `use_regular_nms=True`) on CPU. This eliminates the `ANECCompileOffline` failure triggered by legacy in-graph `argsort`/Fast NMS, lifting **iPhone 17 Pro ANE** from `443.39 QPS` (legacy in-graph NMS) to `1,125.23 QPS` (`0.82 ms` mean) and — once `coreai_util.swift` honors `NDArrayDescriptor.preferredStrides` to eliminate temporary `IOSurface` copies — to **`1,847.72 QPS` (`0.51 ms` mean / `0.54 ms` p90)**. On the 10-image `coco-test` split, multi-class per-anchor NMS gives `0.3183–0.3224 mAP`, matching TFLite's `0.31–0.34 mAP` range in `expected_accuracy.dart` (legacy `--in-graph-nms` took `argmax` per anchor, scoring `0.4577–0.4617 mAP` on `coco-test`). CoreML splits native `non_maximum_suppression` onto CPU while running the backbone on ANE (`1,723.67 QPS`, `0.2516 mAP` in the M6 table above).
* **`image_segmentation_v2` & `super_resolution`:** Both now default to **`ANE`** in `coreai_settings.pbtxt` after eliminating CoreAI 27.3's deferred-reclamation temporary `IOSurface` churn (see [`models/README.md`](models/README.md#ios-273-ane-memory-issue--fix)):
  * **MOSAIC** replaces `ca.argmax` + `int32` output with a pure-ANE NCHW `argmax` quantized to `uint8` (`256 KB`), removing the `ANE → GPU` split (`16.00 MB/iter` → `0.0 MB/iter`) and lifting iPhone 17 Pro from `162.16 QPS` (GPU) to **`705.30 QPS`** (**4.35×**, `1.39 ms` mean, `0.3083 mIoU`).
  * **EDSR** lowers `DEPTH_TO_SPACE` via a fixed `{0, 1}` stride-2 `ca.conv_transpose2d` (instead of a 6D transpose) into compact NCHW `[1, 3, 1080, 1920]` `int8` (`5.93 MB` vs `126.56 MB` 64-byte-padded NHWC) plus a NEON `vst3q_u8` NCHW→NHWC transpose in C++. This eliminates the `+126.56 MB/iter` stride-mismatch churn and lifts iPhone 17 Pro from `20.09 QPS` (GPU) → `107.68 QPS` (ANE, 6D transpose) → **`170.79 QPS`** (**8.50×** GPU, **1.35×** CoreML, `5.30 ms` mean, `33.84 dB`).
* **`natural_language_processing`:** CoreAI lowers constant-weight `FULLY_CONNECTED` to `1×1` `ca.conv2d` in channel-first `[1, C, 1, M]` layout with fused 4-head attention `batch_matmul`, restricts `_emit_sym_qdq` to non-square 4D tensors (`skip_square_4d=not has_4d_input`), and moves MobileBERT's embedding `GATHER`s, trigram slicing/concat, position-embedding add, and `input_mask` prep onto CPU (`coreai_embeddings.h`, reading `cpu_embeddings.bin` bundled inside `mobilebert_w8a8.aimodel`). Eliminating the remaining `GPU_region_0` yields a single pure-ANE binary (`GPU_region = False`, `mps.fullyPlacedOnANE = True`, `mps.noGPUActivity = True` on both `h18p` and `h19p`), lifting **iPhone 17 Pro** from `96.45 QPS` → `185.11 QPS` → **`219.75 QPS`** (`4.47 ms` mean / `4.55 ms` p90, **1.12×** CoreML's `196.14 QPS`). CoreAI now beats CoreML on **all 6 of 6 benchmarks** on both iPhone 16 Pro and iPhone 17 Pro.
* **`stable_diffusion`:** [`mlpackage_to_coreai.py`](models/mlpackage_to_coreai.py) lowers Core ML's `text_encoder`, `unet_w8`, and `vae_decoder` `.mlpackage` graphs directly to `coreai.authoring` `.aimodel` bundles (`GPU_region = False`, `fullyPlacedOnANE = True` for `unet_w8` and `vae_decoder` on `h18p`). [`coreai_stable_diffusion.swift`](cpp/backend_coreai/coreai_stable_diffusion.swift) runs 20-step DDIM (`seed=633994880`, CFG `7.5`) using persistent `IOSurface`-backed `SDTensorBuffer`s honoring `preferredStrides` / `minimumByteCount` and `vImage` fp32↔fp16 conversion. On **Apple M6 ANE**, Stable Diffusion runs at **`3,815.0 ms` mean** (`3,810.3 ms` 50th% / `3,834.1 ms` 90th%, **1.31×** CoreML `CPU & ANE`'s `4,987.0 ms` 50th% / `6,370.6 ms` mean) with **`0.1505` CLIP accuracy** on the 150-sample `coco_gen_test` split. On **iPhone 17 Pro ANE** (`iOS 27.3.1` Release integration test), it runs at **`7.222 s` mean** (`6.932 s` min / `7.158 s` 50th% / `7.732 s` 90th%, `0.1293 QPS`) with identical **`0.1505` CLIP accuracy** (`150` samples).
* **`llm-8b` & `llm-8b-instruct` (Llama 3.1 8B):** [`mlpackage_to_coreai.py`](models/mlpackage_to_coreai.py) lowers all 7 Core ML chunks (`~4.86 GiB` total) using LSB-first bit-packed `ui4`/`ui6` `DenseResourceElementsAttr` constants, cross-function weight deduplication across `prefill`/`decode`, `mmap`-backed `cpu_embed_lut.bin` (`CALUT001`, `377 MB`), and `fp16` `last_pos_mask` (see [`models/README.md`](models/README.md#llama-31-8b-mlpackage--aimodel)). [`coreai_llm.swift`](cpp/backend_coreai/coreai_llm.swift) runs greedy decoding with `IOSurface`-backed buffers honoring `preferredStrides`. On **Apple M6 ANE**, CoreAI achieves **exact `62.00%` TinyMMLU parity** (`100` samples) vs CoreML `CPU & ANE` while beating it on both benchmarks: **`llm-8b` `16.50` vs `12.76 TPS`** (**1.29×**; TPOT `51.54` vs `61.90 ms` mean, TTFT `2,049.9` vs `3,221.8 ms` mean) and **`llm-8b-instruct` `19.44` vs `15.69 TPS`** (**1.24×**; TPOT `51.96` vs `61.37 ms` mean, TTFT `1,829.4` vs `2,804.0 ms` mean, identical `73.33%` on the 3-query perf subset). On **iPhone 17 Pro ANE** (`iOS 27.3.1` Release), keeping all 7 `AIModel` + `decodeFn` instances resident while instantiating at most one `prefillFn` at a time runs with zero Jetsam and improves `llm-8b` from `4.19 TPS` / `352.72 ms` TPOT / `15.743 s` TTFT (reload-per-phase) to **`10.43 TPS` w/ loadgen (`8.03` w/o, `10.87 tok/s` app throughput) / `91.97 ms` mean TPOT (`93.64 ms` p50) / `4.263 s` mean TTFT (`3.395 s` p50)** (`0.75` acc on 4 queries), and **`llm-8b-instruct`** runs at **`10.29 TPS` w/ loadgen (`8.28` w/o, `10.84 tok/s` app throughput) / `92.23 ms` mean TPOT (`93.76 ms` p50) / `3.915 s` mean TTFT (`3.361 s` p50)** (`73.33%` acc on 3 queries, matching M6).

## Build & Layout

```text
mobile_back_apple_coreai/
├── coreai_backend.mk
├── README.md
├── cpp/backend_coreai/
│   ├── BUILD
│   ├── coreai_backend_test.cc
│   ├── coreai_embeddings.h
│   ├── coreai_llm.swift
│   ├── coreai_nms.h
│   ├── coreai_settings.pbtxt
│   ├── coreai_stable_diffusion.swift
│   ├── coreai_transpose.h
│   ├── coreai_util.swift
│   └── main.cc
└── models/
    ├── README.md
    ├── mlpackage_to_coreai.py
    ├── test_mlpackage_to_coreai.py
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
pytest mobile_back_apple_coreai/models/test_tflite_to_coreai.py mobile_back_apple_coreai/models/test_mlpackage_to_coreai.py
```
