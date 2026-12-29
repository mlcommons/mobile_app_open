# Apple CoreAI Backend (`mobile_back_apple_coreai`)

Native Apple CoreAI backend (`WITH_COREAI=1`, `libcoreaibackend`) for MLPerf Mobile on **iOS 27.0+** and **macOS 27.0+**. Runs all 9 MLPerf Mobile v6.1 benchmarks (vision, NLP, Stable Diffusion 1.5, and Llama 3.1 8B) on **`ANE`**, outperforming CoreML on all 9 of 9 across Apple M6, iPhone 17 Pro, and iPhone 18 Pro.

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
| **`stable_diffusion`** | `text_encoder`, `unet_w8`, `vae_decoder.aimodel` | ANE | **0.26 QPS** | `3,872.58 ms` / `3,874.41 ms` | `0.2488` CLIP | 0.20 QPS | `4,986.95 ms` / `11,883.36 ms` | `0.2483` CLIP | **1.29×** (50th%) |
| **`llm-8b`** | `llama8b_lutm_c{0..6}_ane.aimodel` | ANE | **16.50 TPS** (`14.89` w/o) | `51.51 ms` TPOT / `1,857.8 ms` TTFT | `62.00%` | 12.76 TPS (`11.55` w/o) | `61.02 ms` TPOT / `2,930.6 ms` TTFT | `62.00%` | **1.29×** TPS (**1.57×** TTFT) |
| **`llm-8b-instruct`** | `llama8b_lutm_c{0..6}_ane.aimodel` | ANE | **19.44 TPS** (`15.39` w/o) | `51.90 ms` TPOT / `1,860.3 ms` TTFT | `73.33%` (3q)§ | 15.69 TPS (`12.30` w/o) | `61.49 ms` TPOT / `2,807.9 ms` TTFT | `73.33%` (3q) | **1.24×** TPS (**1.53×** TTFT) |

*†Recorded with symmetric W8A8 MOSAIC (`pure-ANE argmax -> uint8`); re-exporting with `--no-symmetric` (W8A16) achieves `0.3110–0.3111 mIoU` (see [`models/README.md`](models/README.md#3-mosaic-resize_bilinear--pure-ane-arg_max)).*

*§Full 33-sample IFEval `AccuracyOnly` on M6 CoreAI ANE: `0.734375` instruction-level loose, `0.656250` instruction-level strict, `0.545455` prompt-level loose, `0.454545` prompt-level strict (`59.7656%`). LLM `PerformanceOnly` runs used `--min_query_count=10` (`llm-8b`) / `3` (`llm-8b-instruct`), `--min_duration_ms=10000`.*

### iPhone 17 Pro (`iOS 27.3.1`, Release): CoreAI vs CoreML

Measured on **iPhone 17 Pro** (`iPhone18,1`, Apple A19 Pro, `iOS 27.3.1` Build `24C101`) using Release mode (`WITH_APPLE=1 WITH_COREAI=1 WITH_TFLITE=1`, tiny accuracy datasets; vision/NLP runs `is_result_valid: true`). **CoreAI** runs all 9 benchmarks on **`ANE`** (`libcoreaibackend`); **CoreML** uses **`CPU & GPU & ANE`** for vision/NLP and **`CPU & ANE`** for SD/LLM (`libcoremlbackend`).

| Benchmark | CoreAI Throughput | CoreAI Mean / p90 | CoreAI Acc | CoreML Throughput | CoreML Mean / p90 | CoreML Acc | Ratio (CoreAI / CoreML) |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **`image_classification_v2`** | **`989.41 QPS`** | `0.97 ms` / `1.01 ms` | `82.00%` | `898.44 QPS` | `1.08 ms` / `1.11 ms` | `82.00%` | **1.10×** |
| **`image_classification_offline_v2`** | **`1,220.77 Samples/s`** (`b=16`) | — | `80.00%` | `1,090.74 Samples/s` (`b=32`) | — | `80.00%` | **1.12×** |
| **`object_detection`** | **`1,847.72 QPS`** | `0.51 ms` / `0.54 ms` | `0.3183 mAP` | `1,261.89 QPS` | `0.75 ms` / `0.79 ms` | `0.4597 mAP` | **1.46×** |
| **`image_segmentation_v2`** | **`705.30 QPS`** | `1.39 ms` / `1.42 ms` | `0.3083 mIoU` | `391.30 QPS` | `2.31 ms` / `2.56 ms` | `0.3303 mIoU` | **1.80×** |
| **`super_resolution`** | **`170.79 QPS`** | `5.30 ms` / `5.86 ms` | `33.84 dB` | `126.64 QPS` | `7.43 ms` / `7.90 ms` | `33.75 dB` | **1.35×** |
| **`natural_language_processing`** | **`219.75 QPS`** | `4.47 ms` / `4.55 ms` | `80.00%`‡ | `196.14 QPS` | `5.03 ms` / `5.10 ms` | `100.0000` | **1.12×** |
| **`stable_diffusion`**§ | **`0.15 QPS`** (`0.1451` app) | **`6.723 s`** / `6.893 s` (`6.734 s` p50) | **`0.2489` CLIP** | `0.15 QPS` (`0.1454` app) | `6.829 s` / `6.876 s` (`6.825 s` p50) | `0.2483` CLIP§ | **1.02×** (mean) |
| **`llm-8b`**§ | **`10.43 TPS`** (`8.03` w/o, `10.87` app) | **`91.97 ms`** TPOT / **`4.263 s`** TTFT | `75.00%` (4q) | `6.53 TPS` (`4.39` w/o, `5.93` app) | `168.66 ms` TPOT / `7.733 s` TTFT | `100.00%` (3q) | **1.60×** TPS (**1.83×** TPOT / **1.81×** TTFT) |
| **`llm-8b-instruct`**§ | **`10.29 TPS`** (`8.28` w/o, `10.84` app) | **`92.23 ms`** TPOT / **`3.915 s`** TTFT | `73.33%` (3q) | `8.20 TPS` (`3.78` w/o, `4.71` app) | `212.34 ms` TPOT / `9.131 s` TTFT | `62.50%` (2q) | **1.25×** TPS (**2.30×** TPOT / **2.33×** TTFT) |

*‡Tiny 5-sample `integrationTestRun` SQuAD score (within MLPerf's `[0.80, 1.00]` Apple Core ML interval in `expected_accuracy.dart`). On 100-sample `squad_eval_mini` (macOS CLI), pure-ANE CPU-embedding W8A8 MobileBERT scores `92.1121` F1 (FP16 reference matches in-graph identically at `94.4000` vs `94.4000` F1; previous in-graph W8A8 scored `94.1121` F1 vs CoreML's `92.6121` F1).*

*§SD/LLM `PerformanceOnly` runs finish under LoadGen's 64-query early-stopping floor (`INVALID` by query count, same for both CoreAI and CoreML). CoreAI `stable_diffusion` completed full 150-image `AccuracyOnly` (`0.248857483` CLIP); CoreML `stable_diffusion` (`0.2483` CLIP verified on M6 & iPhone 18 Pro) and CoreML LLM runs were stopped after `PerformanceOnly` completed and `AccuracyOnly` began. CoreAI `llm-8b` / `llm-8b-instruct` p50 TPOT / TTFT: `93.64 ms` / `3.395 s` and `93.76 ms` / `3.361 s`; CoreML `llm-8b` / `llm-8b-instruct` p50 TPOT / TTFT: `167.69 ms` / `7.774 s` and `213.74 ms` / `9.638 s`.*

### iPhone 18 Pro (`iPhone19,2`, Apple A20, `iOS 27.3.1`, Release): CoreAI vs CoreML

Measured on **iPhone 18 Pro** (`iPhone19,2`, Apple A20, `iOS 27.3.1` Build `24C101`) using Release mode (`WITH_APPLE=1 WITH_COREAI=1 WITH_TFLITE=1`, `libcoreaibackend` on **`ANE`**) vs the device's existing **CoreML** baseline (`iOS 27.3` Build `24C69`, `CPU & GPU & ANE` for vision/NLP and `CPU & ANE` for SD/LLM).

| Benchmark | CoreAI (`ANE`) Throughput | CoreAI Mean / p50 / p90 | CoreAI Acc | CoreML Throughput | CoreML Mean / p90 | CoreML Acc | Ratio (CoreAI / CoreML) |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **`image_classification_v2`** | **`1,082.89 QPS`** | `0.869 ms` / `0.865 ms` / `0.923 ms` | `82.00%` | `958.85 QPS` | `1.002 ms` / `1.043 ms` | — | **1.13×** |
| **`image_classification_offline_v2`** | **`2,327.85 Samples/s`** (`b=16`) | — | `80.00%` | `1,606.50 Samples/s` (`b=32`) | — | — | **1.45×** |
| **`object_detection`**\* | **`2,246.14 QPS`** | `0.420 ms` / `0.422 ms` / `0.445 ms` | `0.3219 mAP` | `1,417.18 QPS` | `0.659 ms` / `0.727 ms` | — | **1.58×** |
| **`image_segmentation_v2`** | **`852.12 QPS`** | `1.401 ms` / `1.119 ms` / `1.174 ms` | `0.3083 mIoU` | `525.44 QPS` | `1.877 ms` / `1.903 ms` | — | **1.62×** |
| **`super_resolution`** | **`342.09 QPS`** | `2.774 ms` / `2.761 ms` / `2.923 ms` | `33.84 dB` | `187.02 QPS` | `5.380 ms` / `5.447 ms` | — | **1.83×** |
| **`natural_language_processing`** | **`302.48 QPS`** | `3.259 ms` / `3.241 ms` / `3.306 ms` | `80.00%` | `215.59 QPS` | `4.601 ms` / `4.642 ms` | — | **1.40×** |
| **`stable_diffusion`**† | **`0.23 QPS`** (`0.2254` app) | **`4.421 s` / `4.422 s` / `4.437 s`** | **`0.2488` CLIP** | `0.1803 QPS` | `5.651 s` / `5.545 s` | `0.2483` CLIP | **1.28×** |
| **`llm-8b`**‡ | **`15.87 TPS`** (`12.97` w/o, **`17.27` app**) | **`57.90 ms`** TPOT / **`2.514 s`** TTFT | **`62.00%`** (100q) | `10.73 tok/s` | `5.449 s` TTFT | `62.00%` (100q) | **1.61×** app (**2.17×** TTFT) |
| **`llm-8b-instruct`**‡ | **`27.24 TPS`** (`14.50` w/o, **`16.70` app**) | **`59.89 ms`** TPOT / **`2.321 s`** TTFT | **`59.77%`** (33q) | `7.76 tok/s` | `6.205 s` TTFT | `59.77%` (33q) | **2.15×** app (**2.67×** TTFT) |

*\*`object_detection` on iPhone 18 Pro CoreAI ran so fast (`2,376.88 QPS` w/ loadgen, `early stopping satisfied: Yes`) that all 20,001 pre-generated queries completed under the 10 s minimum duration, causing LoadGen to mark it `INVALID`.*

*†`stable_diffusion` post-fix (`input_ids` `float32` + `encoder_hidden_states` stride-96), cool run: `PerformanceOnly` processed 11 queries in `52.65 s` (`4.388 s` min / `4.453 s` max), and `AccuracyOnly` completed all 150 images at `0.24884945154190063` CLIP (matching M6 CoreAI's `0.2488` and iPhone 17 Pro CoreAI's `0.2489`). An earlier warm run right after the LLMs measured `6.875 s` mean (`0.15 QPS`).*

*‡Both `llm-8b` (`5` queries in `49.40 s`, `56.57 ms` p50 TPOT / `1.857 s` p50 TTFT, `80.00%` perf subset; full 100-sample TinyMMLU `62.00%` in `268.46 s`) and `llm-8b-instruct` (`5` queries in `96.98 s`, `58.79 ms` p50 TPOT / `1.839 s` p50 TTFT, `65.71%` perf subset; full 33-sample IFEval `59.77%` — `0.734375` inst-loose / `0.656250` inst-strict / `0.545455` prompt-loose / `0.454545` prompt-strict — in `954.01 s`) completed both `PerformanceOnly` and full `AccuracyOnly` cleanly after sharing `newKeys`/`newValues` scratch `IOSurface`s, deferring `decodeFn` loading until decode, calling explicit `CoreAILlm.close()` inside `@autoreleasepool`, and rebuilding `backend_bridge_fw.xcframework` with `b3fcdc4d`. The iPhone 18 Pro CoreML baseline (`iOS 27.3` Build `24C69`) reported app token throughput (`10.73` / `7.76 tok/s`), so the ratio column compares app `tok/s` (`1.61×` / `2.15×`; LoadGen TPS ratio is `1.48×` / `3.51×`).*

### Warmed & Cooled Thermal Sweep (Vision & NLP)

In a back-to-back 3-pass **warmed & cooled** `integrationTestRun` sweep (`coreai_cold` → 60s cooldown → `coreml` with 20s cooldowns → 60s cooldown → `coreai_warm` with 20s cooldowns; all runs `VALID`), **Core AI (`ANE`)** beat **Core ML (`CPU & GPU & ANE`)** on **all 6 of 6 benchmarks** on both **iPhone 16 Pro** and **iPhone 17 Pro**:

#### iPhone 16 Pro (`iPhone17,1`, `iOS 27.3.1`, Warmed & Cooled)

| Benchmark | Core AI Warm (`ANE`) | Core AI Mean / p90 | Core ML (`CPU & GPU & ANE`) | Core ML Mean / p90 | Acc (CoreAI / CoreML) | Ratio (Warm CoreAI / CoreML) |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| **`image_classification_v2`** | **`917.96 QPS`** | `1.03 ms` / `1.09 ms` | `814.39 QPS` | `1.18 ms` / `1.23 ms` | `82.00%` / `82.00%` | **1.13×** |
| **`image_classification_offline_v2`** | **`1,251.21 Samples/s`** (`b=16`) | — | `1,019.73 Samples/s` (`b=32`) | — | `80.00%` / `80.00%` | **1.23×** |
| **`object_detection`** | **`1,695.75 QPS`** | `0.55 ms` / `0.59 ms` | `1,243.59 QPS` | `0.75 ms` / `0.80 ms` | `0.3224` / `0.4597 mAP` | **1.36×** |
| **`image_segmentation_v2`** | **`669.23 QPS`** | `1.43 ms` / `1.49 ms` | `431.77 QPS` | `2.26 ms` / `2.32 ms` | `0.3083` / `0.3303 mIoU` | **1.55×** |
| **`super_resolution`** | **`151.12 QPS`** | `6.38 ms` / `6.62 ms` | `78.08 QPS` | `11.94 ms` / `12.81 ms` | `33.84` / `33.75 dB` | **1.94×** |
| **`natural_language_processing`** | **`195.69 QPS`** | `4.99 ms` / `5.11 ms` | `174.16 QPS` | `5.65 ms` / `5.74 ms` | `80.00%` / `100.00%` | **1.12×** |

#### iPhone 17 Pro (`iPhone18,1`, `iOS 27.3.1`, Warmed & Cooled)

| Benchmark | Core AI Warm (`ANE`) | Core AI Mean / p90 | Core ML (`CPU & GPU & ANE`) | Core ML Mean / p90 | Acc (CoreAI / CoreML) | Ratio (Warm CoreAI / CoreML) |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| **`image_classification_v2`** | **`969.81 QPS`** | `0.99 ms` / `1.03 ms` | `892.76 QPS` | `1.09 ms` / `1.12 ms` | `82.00%` / `82.00%` | **1.09×** |
| **`image_classification_offline_v2`** | **`1,262.44 Samples/s`** (`b=16`) | — | `1,095.72 Samples/s` (`b=32`) | — | `80.00%` / `80.00%` | **1.15×** |
| **`object_detection`** | **`1,753.75 QPS`** | `0.54 ms` / `0.57 ms` | `1,249.67 QPS` | `0.75 ms` / `0.80 ms` | `0.3219` / `0.4597 mAP` | **1.40×** |
| **`image_segmentation_v2`** | **`710.19 QPS`** | `1.37 ms` / `1.41 ms` | `387.95 QPS` | `2.34 ms` / `2.58 ms` | `0.3083` / `0.3303 mIoU` | **1.83×** |
| **`super_resolution`** | **`154.57 QPS`** | `5.60 ms` / `6.47 ms` | `127.47 QPS` | `7.38 ms` / `7.84 ms` | `33.84` / `33.75 dB` | **1.21×** |
| **`natural_language_processing`** | **`218.05 QPS`** | `4.47 ms` / `4.59 ms` | `196.11 QPS` | `5.03 ms` / `5.10 ms` | `80.00%` / `100.00%` | **1.11×** |

### CoreML Reference Models Used

From [`mobile_back_apple/cpp/backend_coreml/coreml_settings.pbtxt`](../mobile_back_apple/cpp/backend_coreml/coreml_settings.pbtxt) (`cpu&gpu&ane` for vision/NLP, `cpu&ane` for SD/LLM):

* `image_classification_v2` / `image_classification_offline_v2`: `https://mobile.mlcommons-storage.org/app-resources/models/v6_1/apple/MobilenetV4_Large_NCHW_w8a8.mlpackage.zip`
* `object_detection`: `https://mobile.mlcommons-storage.org/app-resources/models/v6_1/apple/MobileDet_w8a8.mlpackage.zip`
* `image_segmentation_v2`: `https://mobile.mlcommons-storage.org/app-resources/models/v6_1/apple/mosaic_tflite_asym.mlpackage.zip`
* `super_resolution`: `https://mobile.mlcommons-storage.org/app-resources/models/v6_1/apple/edsr_f32b5_tflite_sym.mlpackage.zip`
* `natural_language_processing`: `https://mobile.mlcommons-storage.org/app-resources/models/v6_1/apple/mobilebert_qat_w8a8_sym_all.mlpackage.zip`
* `stable_diffusion`: `https://mobile.mlcommons-storage.org/app-resources/models/v6_1/apple/{text_encoder,unet_w8,vae_decoder}.mlpackage.zip`
* `llm-8b` / `llm-8b-instruct`: `https://mobile.mlcommons-storage.org/app-resources/models/v6_1/apple/llama8b_lutm_c{0..6}_ane.mlpackage.zip` + `https://mobile.mlcommons-storage.org/app-resources/datasets/v6_0/llama3_1b.spm.model`

## Notes

* **`image_classification_v2`:** CoreAI ANE beats CoreML across all tested devices: **M6** `1,307.76` vs `1,162.23 QPS` (**1.13×**), **iPhone 17 Pro** `989.41` vs `898.44 QPS` (**1.10×**), and **iPhone 18 Pro** `1,082.89` vs `958.85 QPS` (**1.13×**), with identical `82.00%` accuracy on M6 and iPhone 17 Pro.
* **`image_classification_offline_v2`:** Static batching scales cleanly on M6 ANE (`82.00%` accuracy across all): `b=4` `2,320.94 Samples/s`, `b=8` `2,557.30 Samples/s`, **`b=16` `2,867.96 Samples/s`** (**1.10×** CoreML `b=32` at `2,612.81 Samples/s`). On iOS, `b=16` reaches **`1,220.77 Samples/s`** (**1.12×**) on **iPhone 17 Pro** and **`2,327.85 Samples/s`** (**1.45×** CoreML `b=32`'s `1,606.50 Samples/s`) on **iPhone 18 Pro**. `b=32` compiled offline to `h18g` (`17.6s`, `41 MB`) / `h19p` (`33.6s`, `40 MB`) but stalled during runtime loading/execution.
* **`object_detection`:** By default, CoreAI runs the backbone + `fp16` box decode + per-anchor `max_scores` on ANE (3 outputs) and exact greedy per-class SSD NMS (`coreai_nms.h`, matching TFLite `use_regular_nms=True`) on CPU. This eliminates the `ANECCompileOffline` failure triggered by legacy in-graph `argsort`/Fast NMS, lifting **iPhone 17 Pro ANE** from `443.39 QPS` (legacy in-graph NMS) to `1,125.23 QPS` (`0.82 ms` mean) and — once `coreai_util.swift` honors `NDArrayDescriptor.preferredStrides` to eliminate temporary `IOSurface` copies — to **`1,847.72 QPS` (`0.51 ms` mean / `0.54 ms` p90)**, and **`2,246.14 QPS` (`0.420 ms` mean / `0.445 ms` p90, `1.58×` CoreML's `1,417.18 QPS`)** on **iPhone 18 Pro ANE**. On the 10-image `coco-test` split, multi-class per-anchor NMS gives `0.3183–0.3224 mAP`, matching TFLite's `0.31–0.34 mAP` range in `expected_accuracy.dart` (legacy `--in-graph-nms` took `argmax` per anchor, scoring `0.4577–0.4617 mAP` on `coco-test`). CoreML splits native `non_maximum_suppression` onto CPU while running the backbone on ANE (`1,723.67 QPS`, `0.2516 mAP` in the M6 table above).
* **`image_segmentation_v2` & `super_resolution`:** Both now default to **`ANE`** in `coreai_settings.pbtxt` after eliminating CoreAI 27.3's deferred-reclamation temporary `IOSurface` churn (see [`models/README.md`](models/README.md#ios-273-ane-memory-issue--fix)):
  * **MOSAIC** replaces `ca.argmax` + `int32` output with a pure-ANE NCHW `argmax` quantized to `uint8` (`256 KB`), removing the `ANE → GPU` split (`16.00 MB/iter` → `0.0 MB/iter`). On M6 ANE this lifted throughput from `428.71 QPS` (`1.98 ms` med, `0.3092 mIoU`, pre-fix) to **`875.94 QPS`** (**1.58×** CoreML); on **iPhone 17 Pro** from `162.16 QPS` (GPU) to **`705.30 QPS`** (**4.35×**, `1.39 ms` mean, `0.3083 mIoU`); and on **iPhone 18 Pro** to **`852.12 QPS`** (`1.401 ms` mean / `1.119 ms` p50, **1.62×** CoreML's `525.44 QPS`).
  * **EDSR** lowers `DEPTH_TO_SPACE` via a fixed `{0, 1}` stride-2 `ca.conv_transpose2d` (instead of a 6D transpose) into compact NCHW `[1, 3, 1080, 1920]` `int8` (`5.93 MB` vs `126.56 MB` 64-byte-padded NHWC) plus a NEON `vst3q_u8` NCHW→NHWC transpose in C++. This eliminates the `+126.56 MB/iter` stride-mismatch churn, lifting M6 ANE from `264.65 QPS` (`3.63 ms` med, pre-fix) to **`474.52 QPS`** (**2.44×** CoreML); **iPhone 17 Pro** from `20.09 QPS` (GPU) → `107.68 QPS` (ANE, 6D transpose) → **`170.79 QPS`** (**8.50×** GPU, **1.35×** CoreML, `5.30 ms` mean, `33.84 dB`); and **iPhone 18 Pro** to **`342.09 QPS`** (`2.774 ms` mean / `2.761 ms` p50, **1.83×** CoreML's `187.02 QPS`).
* **`natural_language_processing`:** CoreAI lowers constant-weight `FULLY_CONNECTED` to `1×1` `ca.conv2d` in channel-first `[1, C, 1, M]` layout with fused 4-head attention `batch_matmul`, restricts `_emit_sym_qdq` to non-square 4D tensors (`skip_square_4d=not has_4d_input`), and moves MobileBERT's embedding `GATHER`s, trigram slicing/concat, position-embedding add, and `input_mask` prep onto CPU (`coreai_embeddings.h`, reading `cpu_embeddings.bin` bundled inside `mobilebert_w8a8.aimodel`). Eliminating the remaining `GPU_region_0` yields a single pure-ANE binary (`GPU_region = False`, `mps.fullyPlacedOnANE = True`, `mps.noGPUActivity = True` on both `h18p` and `h19p`), lifting **iPhone 17 Pro** from `96.45 QPS` → `185.11 QPS` → **`219.75 QPS`** (`4.47 ms` mean / `4.55 ms` p90, **1.12×** CoreML's `196.14 QPS`) and reaching **`302.48 QPS`** (`3.259 ms` mean / `3.306 ms` p90, **1.40×** CoreML's `215.59 QPS`) on **iPhone 18 Pro**. CoreAI now beats CoreML on **all 6 of 6 vision/NLP benchmarks on iPhone 16 Pro** and **all 9 of 9 benchmarks on Apple M6, iPhone 17 Pro, and iPhone 18 Pro**.
* **`stable_diffusion`:** [`mlpackage_to_coreai.py`](models/mlpackage_to_coreai.py) lowers Core ML's `text_encoder`, `unet_w8`, and `vae_decoder` `.mlpackage` graphs directly to `coreai.authoring` `.aimodel` bundles (`GPU_region = False`, `fullyPlacedOnANE = True` for `unet_w8` and `vae_decoder` on `h18p`). [`coreai_stable_diffusion.swift`](cpp/backend_coreai/coreai_stable_diffusion.swift) runs 20-step DDIM (`seed=633994880`, CFG `7.5`) using persistent `IOSurface`-backed `SDTensorBuffer`s honoring `preferredStrides` / `minimumByteCount` (both read and write, via `writeFloats` — essential for `unet_w8`'s padded `encoder_hidden_states` `[2, 768, 1, 77]` with `preferredStrides = [73728, 96, 96, 1]` and `text_encoder`'s `float32` `input_ids`). On **Apple M6 ANE**, Stable Diffusion runs at **`3,871.5 ms` mean** (`3,872.6 ms` 50th% / `3,874.4 ms` 90th%, `0.26 QPS`, **1.29×** CoreML `CPU & ANE`'s `4,987.0 ms` 50th% / `6,370.6 ms` mean) with **`0.2488` CLIP accuracy** on the 150-sample `coco_gen_test` split (matching M6 CoreML's **`0.2483` CLIP**, `MAE = 0.27–1.07/255`, `corr = 0.99884–0.99984` across the first 5 samples). On **iPhone 17 Pro ANE**, full 150-image `AccuracyOnly` achieves **`0.2489` CLIP** (`6.723 s` mean / `6.734 s` p50 / `6.893 s` p90, **`1.02×`** faster mean latency than CoreML's `6.829 s`). On **iPhone 18 Pro ANE** (cool run), Stable Diffusion runs at **`4.421 s` mean** (`4.422 s` p50 / `4.437 s` p90, **`0.23 QPS`**, **`1.28×`** CoreML's `5.651 s` / `0.1803 QPS`) with **`0.2488` CLIP** across all 150 images.
* **`llm-8b` & `llm-8b-instruct` (Llama 3.1 8B):** `LLMPipeline` runs 7 Core ML-derived chunks (`llama8b_lutm_c{0..6}_ane.aimodel`, `~4.86 GiB` total; multi-function `prefill` + `decode` bundles sharing weights, `contextLength = 3072`). [`mlpackage_to_coreai.py`](models/mlpackage_to_coreai.py) lowers them using LSB-first bit-packed `ui4`/`ui6` `DenseResourceElementsAttr` constants, cross-function weight deduplication across `prefill`/`decode`, `mmap`-backed `cpu_embed_lut.bin` (`CALUT001`, `377 MB`), and `fp16` `last_pos_mask` (see [`models/README.md`](models/README.md#llama-31-8b-mlpackage--aimodel)). [`coreai_llm.swift`](cpp/backend_coreai/coreai_llm.swift) runs greedy decoding with persistent `IOSurface`-backed KV-cache and hidden-state buffers honoring `preferredStrides`, prepends BOS token `128000` when absent, and enables iOS `lazyChunkMemory` (keeping all 7 `AIModel` + `decodeFn` instances resident while instantiating at most one `prefillFn` at a time). On **Apple M6 ANE**, CoreAI achieves **exact `62.00%` TinyMMLU parity** (`100` samples) vs CoreML `CPU & ANE` while beating it on both benchmarks: **`llm-8b` `16.50` vs `12.76 TPS`** (**1.29×**; TPOT `51.54` vs `61.90 ms` mean, TTFT `2,049.9` vs `3,221.8 ms` mean) and **`llm-8b-instruct` `19.44` vs `15.69 TPS`** (**1.24×**; TPOT `51.96` vs `61.37 ms` mean, TTFT `1,829.4` vs `2,804.0 ms` mean, identical `73.33%` on the 3-query perf subset). On **iPhone 17 Pro ANE** (`iOS 27.3.1` Release), resident `AIModel`+`decodeFn` runs with zero Jetsam and improves `llm-8b` from `4.19 TPS` / `352.72 ms` TPOT / `15.743 s` TTFT (reload-per-phase) to **`10.43 TPS` w/ loadgen (`8.03` w/o, `10.87 tok/s` app throughput) / `91.97 ms` mean TPOT (`93.64 ms` p50) / `4.263 s` mean TTFT (`3.395 s` p50)** (`0.75` acc on 4 queries — **`1.60×` TPS / `1.83×` TPOT / `1.81×` TTFT** vs CoreML `CPU & ANE`'s `6.53 TPS` / `168.66 ms` TPOT / `7.733 s` TTFT), and **`llm-8b-instruct`** runs at **`10.29 TPS` w/ loadgen (`8.28` w/o, `10.84 tok/s` app throughput) / `92.23 ms` mean TPOT (`93.76 ms` p50) / `3.915 s` mean TTFT (`3.361 s` p50)** (`73.33%` acc on 3 queries, matching M6 — **`1.25×` TPS / `2.30×` TPOT / `2.33×` TTFT** vs CoreML `CPU & ANE`'s `8.20 TPS` / `212.34 ms` TPOT / `9.131 s` TTFT). On **iPhone 18 Pro ANE**, sharing `newKeys`/`newValues` scratch `IOSurface`s, deferring `decodeFn` loading until decode, and calling explicit `close()` inside `@autoreleasepool` completes both `PerformanceOnly` and full `AccuracyOnly` cleanly with exact parity: **`llm-8b`** runs at **`15.87 TPS`** (`12.97` w/o, **`17.27 tok/s` app**) / **`57.90 ms` TPOT** / **`2.514 s` TTFT** with **`62.00%` TinyMMLU** (**1.61×** app `tok/s` / **2.17×** TTFT vs CoreML's `10.73 tok/s` / `5.449 s` TTFT), and **`llm-8b-instruct`** runs at **`27.24 TPS`** (`14.50` w/o, **`16.70 tok/s` app**) / **`59.89 ms` TPOT** / **`2.321 s` TTFT** with **`59.77%` IFEval** (**2.15×** app `tok/s` / **2.67×** TTFT vs CoreML's `7.76 tok/s` / `6.205 s` TTFT).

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
# Only requires pytest + numpy (stubs coreai/tflite/flatbuffers/coremltools when absent)
pytest mobile_back_apple_coreai/models/test_tflite_to_coreai.py mobile_back_apple_coreai/models/test_mlpackage_to_coreai.py
```
