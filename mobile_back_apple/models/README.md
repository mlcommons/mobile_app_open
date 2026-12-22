# models

This folder contains scripts to generate Core ML models for the Core ML backend.

Generated models are stored in <https://github.com/mlcommons/mobile_models>.

## Setup

Create a Python virtual environment on macOS and install the dependencies:

```shell
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
```

## Conversion scripts

| Script | Model | Task | Output Format |
| :--- | :--- | :--- | :--- |
| `mobilenet_edgetpu.py` | MobileNetEdgeTPU (FP16) | Image Classification (v1) | `.mlmodel` |
| `mobilenetv4_tflite.py` | MobileNetV4-Conv-Large (TF FP16) | Image Classification (v2) | `.mlpackage` |
| `mobilenetv4_tflite_int8.py` | MobileNetV4-Conv-Large (TF INT8 W8 / W8A8) | Image Classification (v2) | `.mlpackage` |
| `mobilenetv4_pytorch.py` | MobileNetV4-Conv-Large (PyTorch FP16 / W8 / W8A8) | Image Classification (v2) | `.mlpackage` |
| `mobiledet.py` | MobileDet SSD (FP16) | Object Detection | `.mlpackage` |
| `mobiledet_int8.py` | MobileDet SSD (INT8 W8 / W8A8) | Object Detection | `.mlpackage` |
| `mosaic.py` | MOSAIC (FP16) | Image Segmentation | `.mlpackage` |
| `mosaic_int8.py` | MOSAIC (INT8 W8 / W8A8) | Image Segmentation | `.mlpackage` |
| `mobilebert.py` | MobileBERT (FP16) | Natural Language Processing | `.mlpackage` |
| `mobilebert_int8.py` | MobileBERT (INT8 W8 / W8A8) | Natural Language Processing | `.mlpackage` |
| `mobilebert_qat.py` | MobileBERT (TF QAT -> INT8 W8A8 / W8) | Natural Language Processing | `.mlpackage` |
| `edsr.py` | EDSR (`edsr_f32b5` FP16) | Super Resolution | `.mlpackage` |
| `edsr_int8.py` | EDSR (`edsr_f32b5` INT8 W8 / W8A8) | Super Resolution | `.mlpackage` |
| `tflite_to_coreml.py` | Any quantized INT8/UINT8 `.tflite` | Direct TFLite W8A8 -> Core ML | `.mlpackage` |
| `stable_diffusion.py` | Stable Diffusion 1.5 (Text Encoder / UNet FP16, W8, 6-bit / VAE) | Text-to-Image (Stable Diffusion) | `.mlpackage` |
| `llama8b/export_coreml.py` | Llama 3.1 8B (7-chunk ANE GPTQ-LUT W4) | LLM (`llm-8b`, `llm-8b-instruct`) | `.mlpackage` |

## Converting the 7 Core ML Benchmarks

Run all commands from `mobile_back_apple/models/` with the virtual environment activated:

### 1. Image Classification v2 (`image_classification_v2`)

* **FP16** (`MobilenetV4_Large_NCHW.mlpackage`, transpose-free NCHW `(1, 3, 384, 384)`):

  ```shell
  python3 mobilenetv4_tflite.py
  ```

  Source: `../dev-resources/mobilenet_v4/MobileNetV4-Conv-Large-saved-model` -> `../dev-resources/mobilenet_v4/MobilenetV4_Large_NCHW.mlpackage`.
  *(Requires `custom_setting { id: "data-format" value: "NCHW" }` in `coreml_settings.pbtxt`.)*
* **Quantized W8A8** (`MobilenetV4_Large_NCHW_w8a8.mlpackage`, transpose-free NCHW `(1, 3, 384, 384)`):

  ```shell
  python3 mobilenetv4_tflite_int8.py
  ```

  Source: `../dev-resources/mobilenet_v4/MobileNetV4-Conv-Large-saved-model` -> `../dev-resources/mobilenet_v4/MobilenetV4_Large_NCHW_w8a8.mlpackage`.
  *(Requires `custom_setting { id: "data-format" value: "NCHW" }` in `coreml_settings.pbtxt`.)*

### 2. Object Detection (`object_detection`)

* **FP16** (`MobileDet.mlpackage`):

  ```shell
  python3 mobiledet.py
  ```

  Source: `../dev-resources/mobiledet/saved_model` -> `../dev-resources/mobiledet/MobileDet.mlpackage`.
* **Quantized W8A8** (`MobileDet_w8a8.mlpackage`):

  ```shell
  python3 mobiledet_int8.py
  ```

  Source: `../dev-resources/mobiledet/saved_model` -> `../dev-resources/mobiledet/MobileDet_w8a8.mlpackage`.

### 3. Image Segmentation v2 (`image_segmentation_v2`)

* **FP16** (`Mosaic.mlpackage`):

  ```shell
  python3 mosaic.py
  ```

  Source: `../dev-resources/mosaic/mobile_segmenter_r4_frozen_graph.pb` -> `../dev-resources/mosaic/Mosaic.mlpackage`.
* **Quantized W8A8** (`mosaic_tflite_asym.mlpackage`):

  ```shell
  python3 tflite_to_coreml.py <mosaic_int8.tflite> <mosaic_tflite_asym.mlpackage>
  ```

  *(Alternatively, `python3 mosaic_int8.py` quantizes from the frozen graph via `coremltools.optimize`.)*

### 4. Natural Language Processing (`natural_language_processing`)

* **FP16** (`MobileBERT.mlpackage`):

  ```shell
  python3 mobilebert.py
  ```

  Source: `../dev-resources/mobilebert/float_saved_model` -> `../dev-resources/mobilebert/MobileBERT.mlpackage`.
* **Quantized W8A8 (`sym_all`, shipped)** (`mobilebert_qat_w8a8_sym_all.mlpackage`):

  ```shell
  python3 mobilebert_qat.py --mode sym_all <checkpoints/quant dir> <mobilebert_qat_w8a8_sym_all.mlpackage>
  ```

  Source: `checkpoints/quant` from `mlcommons/mobile_open`. Converts all 840 activation `FakeQuantWithMinMaxVars` nodes into symmetric `int8` Core ML `iOS17` `quantize`/`dequantize` ops (`768` Q/DQ pairs surviving MIL passes) and compresses QAT-folded weights via `quantize_weights()`.
* **Quantized W8A8 (`sym_no_attn_ln`, higher-accuracy alternative)** (`mobilebert_qat_w8a8_sym_no_attn_ln.mlpackage`):

  ```shell
  python3 mobilebert_qat.py --mode sym_no_attn_ln <checkpoints/quant dir> <mobilebert_qat_w8a8_sym_no_attn_ln.mlpackage>
  ```

  Leaves the 96 `attention/self/MobileBertActFakeQuantWithMinMaxVars` nodes and 192 `FakeLayerNorm` nodes in FP16 while quantizing the remaining 552 activation nodes (`480` Q/DQ pairs surviving MIL passes), retaining W8/FP16-level SQuAD F1 (`94.40` vs `92.61` on 100 mini QAs).
* *(Alternative `--mode w8` keeps all activations in FP16 as `mobilebert_qat_w8.mlpackage`, and `tflite_to_coreml.py --symmetric <mobilebert_int8_384_nnapi.tflite> <mobilebert_nnapi_sym_lin.mlpackage>` converts directly from TFLite.)*

### 5. Super Resolution (`super_resolution`)

* **FP16** (`edsr_f32b5_fp32.mlpackage`):

  ```shell
  python3 edsr.py
  ```

  Source: `../dev-resources/edsr/f32b5/ckpt` -> `../dev-resources/edsr/edsr_f32b5_fp32.mlpackage`.
* **Quantized W8A8** (`edsr_f32b5_tflite_sym.mlpackage`):

  ```shell
  python3 tflite_to_coreml.py --symmetric <edsr_f32b5_int8.tflite> <edsr_f32b5_tflite_sym.mlpackage>
  ```

  *(Alternatively, `python3 edsr_int8.py` quantizes from the SavedModel via `coremltools.optimize`.)*

### 6. Stable Diffusion (`stable_diffusion`)

* **Converter setup (separate venv recommended):**
  The conversion script wraps [apple/ml-stable-diffusion](https://github.com/apple/ml-stable-diffusion) (tested at commit `ea2805d`) together with [`ml_stable_diffusion.patch`](ml_stable_diffusion.patch), which makes SD3-only `diffusionkit` optional, loads FP32 weights cleanly without deprecated `variant="fp16"`/`use_auth_token` or the safety checker, and patches `coremltools`'s PyTorch `_cast` helper for `numpy>=2.4`. Tested with `coremltools 9.0`, `torch 2.15`, `diffusers 0.43`, `transformers 5.23`, and `numpy 2.5`:

  ```shell
  git clone https://github.com/apple/ml-stable-diffusion
  git -C ml-stable-diffusion checkout ea2805d
  git -C ml-stable-diffusion apply /path/to/mobile_back_apple/models/ml_stable_diffusion.patch
  ```

* **Convert FP16 + quantize UNet (`unet_w8`, default):**
  Source: `stable-diffusion-v1-5/stable-diffusion-v1-5` -> `text_encoder.mlpackage`, `vae_decoder.mlpackage`, `unet.mlpackage` (FP16), and `unet_w8.mlpackage` (`SPLIT_EINSUM_V2`, `CPU_AND_NE`, `512x512`):

  ```shell
  python3 stable_diffusion.py convert \
    --ml-stable-diffusion-dir /path/to/ml-stable-diffusion \
    --output-dir ../dev-resources/stable_diffusion \
    --unet-quant w8
  ```

* **Standalone UNet compression (`w8`, `pal6`, or `pal4`):**

  ```shell
  python3 stable_diffusion.py quantize <unet.mlpackage> <unet_w8.mlpackage> --mode w8
  python3 stable_diffusion.py quantize <unet.mlpackage> <unet_pal6.mlpackage> --mode pal6
  ```

* **Model I/O & sizes (`512x512`, `SPLIT_EINSUM_V2`, `CPU_AND_NE`):**
  * `text_encoder.mlpackage` (`235 MB`, FP16): `input_ids` (`int32 [1, 77]`) -> `last_hidden_state` (`[1, 77, 768]`), `pooled_outputs`.
  * `unet_w8.mlpackage` (`823 MB`, INT8 per-channel linear symmetric; FP16 is `1.6 GB`; `unet_pal6` 6-bit k-means is `618 MB`): batch-2 (`[uncond, cond]`) `sample` (`[2, 4, 64, 64]`), `timestep` (`[2]`), `encoder_hidden_states` (`[2, 768, 1, 77]`) -> `noise_pred` (`[2, 4, 64, 64]`).
  * `vae_decoder.mlpackage` (`95 MB`, FP16): `z` (`[1, 4, 64, 64]`) -> `image` (`[1, 3, 512, 512]`).
* **150-prompt UNet CLIP & fidelity comparison:**
  Evaluated on all 150 prompts of `coco_gen_test.tfrecord` with the MLPerf CLIP scorer (`clip_model_512x512_openai-clip-vit-large-patch14.tflite`, MD5 `39a07ffaea0806ee6148874ef228cc77`), 20-step DDIM, guidance `7.5`, and initial latent seed `633994880` (`std::default_random_engine` + `std::normal_distribution<float>` matching `CoreMLStableDiffusion`):

  | Variant | UNet Size | Mac | Mean CLIP (0-100 / 0-1) | Std | Range | ΔCLIP vs FP16 (MAE / Med \|Δ\|) | Image PSNR vs FP16 |
  | :--- | ---: | ---: | :---: | ---: | :---: | :---: | ---: |
  | `COCO GT` (real images) | — | — | `24.32` (`0.2432`) | `3.95` | `[13.47, 33.04]` | — | — |
  | `unet` (FP16) | `1.6 GB` | `2.16 s/img` (`CPU_AND_NE`) | `24.89` (`0.2489`) | `3.09` | `[16.13, 33.89]` | `0.00` | — |
  | **`unet_w8` (INT8 W8, default)** | `823 MB` | **`1.92 s/img`** (`CPU_AND_NE`) | `24.82` (`0.2482`) | `3.14` | `[16.57, 33.92]` | `-0.06` (`0.68` / `0.43`) | **`27.04 dB`** |
  | `unet_pal6` (6-bit k-means) | `618 MB` | `1.95 s/img` (`CPU_AND_NE`) | `25.04` (`0.2504`) | `2.97` | `[13.61, 34.35]` | `+0.15` (`1.12` / `0.79`) | `20.61 dB` |
  | `TFLite v5_0` (dynamic int8, `h1`-fixed) | `823 MB` (`.tflite`) | `~25.5 s/img` (CPU, 8t) | `25.25` (`0.2525`)* | `2.77` | `[19.08, 33.03]` | `+0.36` (`2.12` / `1.58`) | — |

  *\*`TFLite v5_0` clamped to `[-1, 1]` before `uint8`; without clamping (`CocoGen::ProcessOutput`'s raw `(uint8)((v + 1) / 2 * 255)` cast, `1.49%` mean / `11.15%` max out-of-bounds pixels) it scores `24.62` (`0.2462`, std `3.18`, range `[15.74, 35.62]`, ΔCLIP `-0.27` vs FP16). PSNR is omitted because TFLite uses NHWC noise layout and timesteps `[50..999]` vs Core ML NCHW noise and `[1..951]`.*

  `unet_w8` is the default (`coreml_settings.pbtxt`): it halves the UNet footprint (`823 MB` vs `1.6 GB`), is fastest on ANE (Mac `1.92 s/img`, iPhone 16 Pro `379 ms/step`, iPhone 17 Pro `310 ms/step`), matches FP16 CLIP within `0.06`, and preserves much higher per-image fidelity (`27.04 dB` PSNR vs `20.61 dB` for `unet_pal6`). End-to-end iOS integration tests confirmed **`0.2483`** (`24.8252` CLIP) on iPhone 16 Pro (`0.1191 QPS`, `8.22 s` mean) and iPhone 17 Pro (`0.1483 QPS`, `6.72 s` mean), and **`0.2482`** (`24.8249` CLIP) on iPhone 18 Pro (`0.3268 QPS`, `3.03 s` mean), matching Mac `24.8249` within `0.0003`.
* **MLPerf `v5_0/tflite` weight check & upstream `timestep_embeddings_data.bin.ts` note:**
  * Weight inspection confirmed MLPerf `v5_0/tflite` (`sd_text_encoder_dynamic_int8.tflite`, `sd_diffusion_model_dynamic_int8.tflite`, `sd_decoder_dynamic_fp16.tflite`) derives from the same `stable-diffusion-v1-5/stable-diffusion-v1-5` checkpoint (`VAE post_quant_conv`/`conv_in`/`conv_out` `cos = 1.0000`, `UNet conv_in`/`conv_out` `cos >= 0.9999`, `time_embedding.linear_2` bias `cos = 1.0000`, `text_encoder` int8 output `cos = 0.985–0.988`).
  * Shipped `timestep_embeddings_data.bin.ts` stores `h2 = linear_2(SiLU(linear_1(time_proj(t))))` (`cos = 1.0000`), whereas `sd_diffusion_model_dynamic_int8.tflite` still applies `diffusion_model/dense` (`linear_2`) at its input — causing shipped `v5_0` TFLite to apply `linear_2` twice (`CLIP = 11.45 / 15.05` on prompts 0–1). Substituting `h1 = SiLU(linear_1(time_proj(t)))` fixes the double projection and yielded the `25.25` clamped (`24.62` wrap) reference score above (`CoreMLStableDiffusion` computes timestep projections inside the UNet model and is unaffected).

### 7. Llama 3.1 8B (`llm-8b`, `llm-8b-instruct`)

* **Quantize & export 7-chunk ANE `.mlpackage` files** (`llama8b_lutm_c0_ane.mlpackage` .. `llama8b_lutm_c6_ane.mlpackage`, for Apple devices with `>= 10 GiB` DRAM):

  ```shell
  python3 llama8b/quantize_gptq_lut.py
  python3 llama8b/export_coreml.py
  ```

### Packaging for `coreml_settings.pbtxt`

Zip each `.mlpackage` directory and compute its MD5 checksum:

```shell
zip -r <Model>.mlpackage.zip <Model>.mlpackage
md5 <Model>.mlpackage.zip
```

## Helpful resources

* API Reference: <https://apple.github.io/coremltools/index.html>
* Core ML Specification: <https://apple.github.io/coremltools/mlmodel/index.html>
* Supported
  layers: <https://github.com/apple/coremltools/blob/main/mlmodel/format/NeuralNetwork.proto> (
  also see other `*.proto` files in the same directory)
