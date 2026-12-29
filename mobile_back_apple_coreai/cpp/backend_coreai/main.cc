/* Copyright 2026 The MLPerf Authors. All Rights Reserved.

Licensed under the Apache License, Version 2.0 (the "License");
you may not use this file except in compliance with the License.
You may obtain a copy of the License at

    http://www.apache.org/licenses/LICENSE-2.0

Unless required by applicable law or agreed to in writing, software
distributed under the License is distributed on an "AS IS" BASIS,
WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
See the License for the specific language governing permissions and
limitations under the License.
==============================================================================*/

#import <Foundation/Foundation.h>

#include <cstdlib>
#include <cstring>
#include <fstream>
#include <random>
#include <string>
#include <vector>

#include "coreai_util-Swift.h"
#include "flutter/cpp/c/backend_c.h"
#include "flutter/cpp/c/type.h"
#include "flutter/cpp/utils.h"
#include "mobile_back_apple_coreai/cpp/backend_coreai/coreai_embeddings.h"
#include "mobile_back_apple_coreai/cpp/backend_coreai/coreai_nms.h"
#include "mobile_back_apple_coreai/cpp/backend_coreai/coreai_settings.pbtxt.h"
#include "mobile_back_apple_coreai/cpp/backend_coreai/coreai_transpose.h"

struct CoreAIBackendData {
  const char* name = "Core AI";
  const char* vendor = "Apple";
  std::string accelerator;
  CoreAIExecutor* executor{nullptr};
  int32_t batch_size = 1;
  bool expectNCHW = false;
  std::vector<uint8_t> transpose_scratch;
  bool transpose_output_nchw_to_nhwc = false;
  int out_nchw_c = 0;
  int out_nchw_h = 0;
  int out_nchw_w = 0;
  int32_t out_nchw_type_code = 0;
  size_t out_nchw_sample_bytes = 0;
  std::vector<uint8_t> output_nhwc_buf;
  bool ssd_nms_enabled = false;
  mlperf::mobile::coreai::SsdNmsConfig nms_cfg;
  int nms_num_anchors = 0;
  int nms_num_classes = 0;
  std::vector<float> nms_boxes;
  std::vector<float> nms_classes;
  std::vector<float> nms_scores;
  std::vector<float> nms_count;
  bool cpu_embeddings_enabled = false;
  mlperf::mobile::coreai::CpuEmbeddingsTable cpu_embeddings;
  std::vector<uint16_t> emb_trigram_buf;
  std::vector<uint16_t> emb_seg_pos_buf;
  std::vector<uint16_t> emb_mask_mul_buf;
  std::vector<uint16_t> emb_mask_add_buf;
  bool isStableDiffusion = false;
  CoreAIStableDiffusion* sdPipeline{nil};
  int sdSeed = 0;
  std::vector<int32_t> sdInputIds;
  bool isLlm = false;
  CoreAILlm* llmPipeline{nil};
  std::vector<int> llmPrompt;
  std::vector<int> llmOutput;
  int llmMaxTokens = 0;
};

constexpr int kSdSequenceLength = 77;
constexpr int kSdLatentCount = 4 * 64 * 64;
constexpr int kSdOutputCount = 512 * 512 * 3;

static std::vector<float> GetNormal(unsigned numbers, unsigned seed) {
  std::default_random_engine generator(seed);
  std::normal_distribution<float> distribution(0.0f, 1.0f);
  std::vector<float> d;
  d.reserve(numbers);
  for (unsigned i = 0; i < numbers; i++) d.push_back(distribution(generator));
  return d;
}

static inline mlperf_data_t::Type CoreAIDataType2MLPerfDataType(int32_t code) {
  switch (code) {
    case 0:
      return mlperf_data_t::Float32;
    case 1:
      return mlperf_data_t::Int32;
    case 2:
      return mlperf_data_t::Int8;
    case 3:
      return mlperf_data_t::Uint8;
    case 4:
      return mlperf_data_t::Float16;
    case 5:
      return mlperf_data_t::Int64;
    default:
      LOG(ERROR) << "Unsupported CoreAI data type code: " << code;
      return mlperf_data_t::Float32;
  }
}

static bool backendExists = false;

const char* mlperf_backend_vendor_name(mlperf_backend_ptr_t backend_ptr) {
  return ((CoreAIBackendData*)backend_ptr)->vendor;
}

const char* mlperf_backend_accelerator_name(mlperf_backend_ptr_t backend_ptr) {
  return ((CoreAIBackendData*)backend_ptr)->accelerator.c_str();
}

const char* mlperf_backend_name(mlperf_backend_ptr_t backend_ptr) {
  return ((CoreAIBackendData*)backend_ptr)->name;
}

bool mlperf_backend_matches_hardware(const char** not_allowed_message,
                                     const char** settings,
                                     const mlperf_device_info_t* device_info) {
  (void)device_info;
  if (@available(iOS 27.0, macOS 27.0, *)) {
    *not_allowed_message = nullptr;
    *settings = coreai_settings_pbtxt.c_str();
    return true;
  }
  *not_allowed_message = "Core AI requires iOS 27.0 or macOS 27.0 or newer";
  *settings = nullptr;
  return false;
}

mlperf_backend_ptr_t mlperf_backend_create(
    const char* model_path, mlperf_backend_configuration_t* configs,
    const char* native_lib_path) {
  (void)native_lib_path;
  if (backendExists) {
    LOG(ERROR) << "Only one backend instance should exist at a time";
    return nullptr;
  }

  if (!model_path || model_path[0] == '\0') {
    LOG(ERROR) << "Model path is empty";
    return nullptr;
  }

  CoreAIBackendData* backend_data = new CoreAIBackendData();
  int32_t batch_size =
      (configs && configs->batch_size > 0) ? configs->batch_size : 1;
  backend_data->batch_size = batch_size;
  std::string dataFormat = configs
                               ? mlperf::mobile::GetConfigValue(
                                     configs, "data-format", std::string(""))
                               : std::string("");
  if (dataFormat == "NCHW") {
    backend_data->expectNCHW = true;
  }

  NSError* error = nil;
  NSString* nsModelPath = [NSString stringWithUTF8String:model_path];
  NSString* nsAccel =
      [NSString stringWithUTF8String:(configs && configs->accelerator
                                          ? configs->accelerator
                                          : "ane")];

  std::string pipeline = configs ? mlperf::mobile::GetConfigValue(
                                       configs, "pipeline", std::string(""))
                                 : std::string("");
  if (pipeline == "StableDiffusionPipeline") {
    backend_data->isStableDiffusion = true;
    backend_data->sdSeed =
        mlperf::mobile::GetConfigValue(configs, "stable_diffusion_seed", 0);
    int numSteps = mlperf::mobile::GetConfigValue(
        configs, "stable_diffusion_num_steps", 0);
    std::string textEncoder = mlperf::mobile::GetConfigValue(
        configs, "text_encoder_filename", std::string(""));
    std::string unet = mlperf::mobile::GetConfigValue(
        configs, "diffusion_model_filename", std::string(""));
    std::string decoder = mlperf::mobile::GetConfigValue(
        configs, "decoder_filename", std::string(""));
    if (backend_data->sdSeed == 0 || numSteps == 0 || textEncoder.empty() ||
        unet.empty() || decoder.empty()) {
      LOG(ERROR) << "Missing Stable Diffusion settings";
      delete backend_data;
      return nullptr;
    }
    NSError* sdError = nil;
    CoreAIStableDiffusion* sd = [[CoreAIStableDiffusion alloc]
        initWithDirectory:nsModelPath
          textEncoderName:[NSString stringWithUTF8String:textEncoder.c_str()]
                 unetName:[NSString stringWithUTF8String:unet.c_str()]
              decoderName:[NSString stringWithUTF8String:decoder.c_str()]
          acceleratorName:nsAccel
                 numSteps:numSteps
                    error:&sdError];
    if (!sd || sdError) {
      LOG(ERROR) << "Cannot create CoreAIStableDiffusion: "
                 << (sdError ? sdError.localizedDescription.UTF8String
                             : "unknown");
      delete backend_data;
      return nullptr;
    }
    backend_data->sdPipeline = sd;
    NSString* accel = [sd getAccelerator];
    backend_data->accelerator = accel ? accel.UTF8String : "CoreAI";
    backend_data->sdInputIds.assign(kSdSequenceLength, 0);
    backendExists = true;
    LOG(INFO) << "CoreAI Stable Diffusion accelerator: "
              << backend_data->accelerator;
    return backend_data;
  }

  if (pipeline == "LLMPipeline") {
    backend_data->isLlm = true;
    std::string modelName = mlperf::mobile::GetConfigValue(
        configs, "model_filename", std::string(""));
    if (modelName.empty()) {
      LOG(ERROR) << "Missing LLM model_filename setting";
      delete backend_data;
      return nullptr;
    }
    NSError* llmError = nil;
    CoreAILlm* llm = [[CoreAILlm alloc]
        initWithDirectory:nsModelPath
                modelName:[NSString stringWithUTF8String:modelName.c_str()]
          acceleratorName:nsAccel
                    error:&llmError];
    if (!llm || llmError) {
      LOG(ERROR) << "Cannot create CoreAILlm: "
                 << (llmError ? llmError.localizedDescription.UTF8String
                              : "unknown");
      delete backend_data;
      return nullptr;
    }
    backend_data->llmPipeline = llm;
    NSString* accel = [llm getAccelerator];
    backend_data->accelerator = accel ? accel.UTF8String : "CoreAI";
    backendExists = true;
    LOG(INFO) << "CoreAI LLM accelerator: " << backend_data->accelerator;
    return backend_data;
  }

  CoreAIExecutor* executor =
      [[CoreAIExecutor alloc] initWithModelPath:nsModelPath
                                      batchSize:batch_size
                                acceleratorName:nsAccel
                                          error:&error];
  if (!executor || error) {
    LOG(ERROR) << "Cannot create CoreAIExecutor: "
               << (error ? error.localizedDescription.UTF8String : "");
    delete backend_data;
    return nullptr;
  }

  backend_data->executor = executor;
  const std::string emb_path = std::string(model_path) + "/" +
                               mlperf::mobile::coreai::kCpuEmbeddingsFilename;
  if (std::ifstream(emb_path, std::ios::binary).good()) {
    std::string emb_err;
    if (!backend_data->cpu_embeddings.LoadFromFile(emb_path, &emb_err)) {
      LOG(ERROR) << "Failed to load CoreAI CPU embeddings: " << emb_err;
      delete backend_data;
      return nullptr;
    }
    const auto& emb = backend_data->cpu_embeddings;
    const size_t trigram_elems =
        static_cast<size_t>(3) * emb.word_dim * emb.seq_len;
    const size_t seg_pos_elems =
        static_cast<size_t>(emb.hidden_dim) * emb.seq_len;
    const size_t mask_elems = static_cast<size_t>(emb.seq_len);
    if ([executor getInputCount] != 4 || [executor getInputTypeAt:0] != 4 ||
        [executor getInputTypeAt:1] != 4 || [executor getInputTypeAt:2] != 4 ||
        [executor getInputTypeAt:3] != 4 ||
        static_cast<size_t>([executor getInputSizeAt:0]) != trigram_elems ||
        static_cast<size_t>([executor getInputSizeAt:1]) != seg_pos_elems ||
        static_cast<size_t>([executor getInputSizeAt:2]) != mask_elems ||
        static_cast<size_t>([executor getInputSizeAt:3]) != mask_elems) {
      LOG(ERROR) << "CoreAI CPU embeddings metadata does not match model "
                    "inputs (expected 4 Float16 inputs: "
                 << trigram_elems << ", " << seg_pos_elems << ", " << mask_elems
                 << ", " << mask_elems << ")";
      delete backend_data;
      return nullptr;
    }
    backend_data->emb_trigram_buf.resize(trigram_elems);
    backend_data->emb_seg_pos_buf.resize(seg_pos_elems);
    backend_data->emb_mask_mul_buf.resize(mask_elems);
    backend_data->emb_mask_add_buf.resize(mask_elems);
    backend_data->cpu_embeddings_enabled = true;
    LOG(INFO) << "CoreAI CPU embeddings enabled (vocab=" << emb.vocab_size
              << ", word_dim=" << emb.word_dim
              << ", segments=" << emb.num_segments
              << ", hidden=" << emb.hidden_dim << ", seq_len=" << emb.seq_len
              << ")";
  }
  if (configs) {
    int max_det =
        mlperf::mobile::GetConfigValue(configs, "ssd-nms-max-detections", 0);
    if (max_det > 0 && [executor getOutputCount] == 3) {
      int32_t t0 = [executor getOutputTypeAt:0];
      int32_t t1 = [executor getOutputTypeAt:1];
      int32_t t2 = [executor getOutputTypeAt:2];
      int size0 = static_cast<int>([executor getOutputSizeAt:0]);
      int size1 = static_cast<int>([executor getOutputSizeAt:1]);
      int size2 = static_cast<int>([executor getOutputSizeAt:2]);
      if (t0 == 0 && t1 == 0 && t2 == 0 && size2 > 0 && size0 == size2 * 4 &&
          size1 > 0 && size1 % size2 == 0) {
        std::string score_str = mlperf::mobile::GetConfigValue(
            configs, "ssd-nms-score-threshold", std::string("0.3"));
        std::string iou_str = mlperf::mobile::GetConfigValue(
            configs, "ssd-nms-iou-threshold", std::string("0.6"));
        backend_data->nms_cfg.max_detections = max_det;
        backend_data->nms_cfg.score_threshold =
            std::strtof(score_str.c_str(), nullptr);
        backend_data->nms_cfg.iou_threshold =
            std::strtof(iou_str.c_str(), nullptr);
        backend_data->nms_num_anchors = size2;
        backend_data->nms_num_classes = size1 / size2;
        const size_t b = static_cast<size_t>(batch_size);
        const size_t m = static_cast<size_t>(max_det);
        backend_data->nms_boxes.assign(b * m * 4, 0.0f);
        backend_data->nms_classes.assign(b * m, 0.0f);
        backend_data->nms_scores.assign(b * m, 0.0f);
        backend_data->nms_count.assign(b, 0.0f);
        backend_data->ssd_nms_enabled = true;
        LOG(INFO) << "CoreAI CPU SSD NMS enabled (anchors=" << size2
                  << ", classes=" << backend_data->nms_num_classes
                  << ", max_det=" << max_det << ")";
      }
    }
    std::string outDataFormat = mlperf::mobile::GetConfigValue(
        configs, "output-data-format", std::string(""));
    if (outDataFormat == "NCHW" && [executor getOutputCount] == 1 &&
        [executor getOutputRankAt:0] == 4) {
      int c = static_cast<int>([executor getOutputDimAt:0 dim:1]);
      int h = static_cast<int>([executor getOutputDimAt:0 dim:2]);
      int w = static_cast<int>([executor getOutputDimAt:0 dim:3]);
      int32_t type_code = [executor getOutputTypeAt:0];
      size_t elem_bytes = 0;
      if (type_code == 0) {
        elem_bytes = sizeof(float);
      } else if (type_code == 2 || type_code == 3) {
        elem_bytes = 1;
      }
      // Guard against legacy NHWC [1, H, W, C] models where dim 1 is large.
      if (elem_bytes > 0 && c > 0 && c <= 4 && h > 4 && w > 4) {
        backend_data->out_nchw_c = c;
        backend_data->out_nchw_h = h;
        backend_data->out_nchw_w = w;
        backend_data->out_nchw_type_code = type_code;
        backend_data->out_nchw_sample_bytes =
            static_cast<size_t>(c) * static_cast<size_t>(h) *
            static_cast<size_t>(w) * elem_bytes;
        backend_data->output_nhwc_buf.resize(
            static_cast<size_t>(batch_size) *
            backend_data->out_nchw_sample_bytes);
        backend_data->transpose_output_nchw_to_nhwc = true;
        LOG(INFO) << "CoreAI output NCHW->NHWC transpose enabled (C=" << c
                  << ", H=" << h << ", W=" << w << ", type=" << type_code
                  << ")";
      }
    }
  }
  NSString* accel = [executor getAccelerator];
  backend_data->accelerator = accel ? accel.UTF8String : "CoreAI";
  LOG(INFO) << "CoreAI Accelerator: " << backend_data->accelerator;

  backendExists = true;
  return backend_data;
}

void mlperf_backend_delete(mlperf_backend_ptr_t backend_ptr) {
  if (!backend_ptr) return;
  @autoreleasepool {
    CoreAIBackendData* backend_data = (CoreAIBackendData*)backend_ptr;
    if (backend_data->llmPipeline) {
      [backend_data->llmPipeline close];
    }
    backend_data->executor = nil;
    backend_data->sdPipeline = nil;
    backend_data->llmPipeline = nil;
    delete backend_data;
  }
  backendExists = false;
}

mlperf_status_t mlperf_backend_issue_query(mlperf_backend_ptr_t backend_ptr,
                                           ft_callback callback,
                                           void* context) {
  CoreAIBackendData* backend_data = (CoreAIBackendData*)backend_ptr;
  if (backend_data->isStableDiffusion) {
    std::vector<float> noise = GetNormal(kSdLatentCount, backend_data->sdSeed);
    if ([backend_data->sdPipeline
            generateWithInputIds:backend_data->sdInputIds.data()
                           noise:noise.data()]) {
      return MLPERF_SUCCESS;
    }
    return MLPERF_FAILURE;
  }
  if (backend_data->isLlm) {
    static_assert(sizeof(int) == sizeof(int32_t),
                  "CoreAILlm expects 32-bit int tokens");
    backend_data->llmOutput.assign(std::max(backend_data->llmMaxTokens, 1), 0);
    NSInteger produced = [backend_data->llmPipeline
        generateWithPromptTokens:(const int32_t*)backend_data->llmPrompt.data()
                     promptCount:backend_data->llmPrompt.size()
                    maxNewTokens:backend_data->llmMaxTokens
                          output:(int32_t*)backend_data->llmOutput.data()
                    onFirstToken:^{
                      if (callback) callback(context);
                    }];
    if (produced < 0) {
      backend_data->llmOutput.clear();
      return MLPERF_FAILURE;
    }
    backend_data->llmOutput.resize(produced);
    return MLPERF_SUCCESS;
  }
  if (![backend_data->executor issueQueries]) return MLPERF_FAILURE;
  if (backend_data->ssd_nms_enabled) {
    const size_t m = static_cast<size_t>(backend_data->nms_cfg.max_detections);
    for (int32_t b = 0; b < backend_data->batch_size; ++b) {
      void* raw0 = nullptr;
      void* raw1 = nullptr;
      void* raw2 = nullptr;
      if (![backend_data->executor getOutputData:&raw0 at:0 batchIndex:b] ||
          ![backend_data->executor getOutputData:&raw1 at:1 batchIndex:b] ||
          ![backend_data->executor getOutputData:&raw2 at:2 batchIndex:b]) {
        return MLPERF_FAILURE;
      }
      const size_t bs = static_cast<size_t>(b);
      mlperf::mobile::coreai::run_ssd_nms(
          static_cast<const float*>(raw0), static_cast<const float*>(raw1),
          static_cast<const float*>(raw2), backend_data->nms_num_anchors,
          backend_data->nms_num_classes, backend_data->nms_cfg,
          backend_data->nms_boxes.data() + bs * m * 4,
          backend_data->nms_classes.data() + bs * m,
          backend_data->nms_scores.data() + bs * m,
          backend_data->nms_count.data() + bs);
    }
  }
  if (backend_data->transpose_output_nchw_to_nhwc) {
    for (int32_t b = 0; b < backend_data->batch_size; ++b) {
      void* raw = nullptr;
      if (![backend_data->executor getOutputData:&raw at:0 batchIndex:b] ||
          !raw) {
        return MLPERF_FAILURE;
      }
      uint8_t* dst =
          backend_data->output_nhwc_buf.data() +
          static_cast<size_t>(b) * backend_data->out_nchw_sample_bytes;
      if (backend_data->out_nchw_type_code == 0) {
        mlperf::mobile::coreai::convert_nchw_to_nhwc(
            static_cast<const float*>(raw), reinterpret_cast<float*>(dst), 1,
            backend_data->out_nchw_c, backend_data->out_nchw_h,
            backend_data->out_nchw_w);
      } else if (backend_data->out_nchw_type_code == 2) {
        mlperf::mobile::coreai::convert_nchw_to_nhwc(
            static_cast<const int8_t*>(raw), reinterpret_cast<int8_t*>(dst), 1,
            backend_data->out_nchw_c, backend_data->out_nchw_h,
            backend_data->out_nchw_w);
      } else {
        mlperf::mobile::coreai::convert_nchw_to_nhwc(
            static_cast<const uint8_t*>(raw), dst, 1, backend_data->out_nchw_c,
            backend_data->out_nchw_h, backend_data->out_nchw_w);
      }
    }
  }
  return MLPERF_SUCCESS;
}

mlperf_status_t mlperf_backend_flush_queries(mlperf_backend_ptr_t backend_ptr) {
  CoreAIBackendData* backend_data = (CoreAIBackendData*)backend_ptr;
  if (backend_data->isStableDiffusion || backend_data->isLlm)
    return MLPERF_SUCCESS;
  if ([backend_data->executor flushQueries]) return MLPERF_SUCCESS;
  return MLPERF_FAILURE;
}

int32_t mlperf_backend_get_input_count(mlperf_backend_ptr_t backend_ptr) {
  CoreAIBackendData* backend_data = (CoreAIBackendData*)backend_ptr;
  if (backend_data->isStableDiffusion) return 1;
  if (backend_data->isLlm) return 2;
  if (backend_data->cpu_embeddings_enabled) return 3;
  return [backend_data->executor getInputCount];
}

mlperf_data_t mlperf_backend_get_input_type(mlperf_backend_ptr_t backend_ptr,
                                            int32_t i) {
  mlperf_data_t data;
  CoreAIBackendData* backend_data = (CoreAIBackendData*)backend_ptr;
  if (backend_data->isStableDiffusion) {
    data.type = mlperf_data_t::Int32;
    data.size = kSdSequenceLength;
    return data;
  }
  if (backend_data->isLlm) {
    data.type = mlperf_data_t::Int32;
    data.size = 0;
    return data;
  }
  if (backend_data->cpu_embeddings_enabled) {
    if (i >= 0 && i < 3) {
      data.type = mlperf_data_t::Int32;
      data.size = static_cast<int64_t>(backend_data->cpu_embeddings.seq_len);
    } else {
      data.type = mlperf_data_t::Float32;
      data.size = 0;
    }
    return data;
  }
  data.type =
      CoreAIDataType2MLPerfDataType([backend_data->executor getInputTypeAt:i]);
  data.size = [backend_data->executor getInputSizeAt:i];
  return data;
}

mlperf_status_t mlperf_backend_set_input(mlperf_backend_ptr_t backend_ptr,
                                         int32_t batch_index, int32_t i,
                                         void* data) {
  CoreAIBackendData* backend_data = (CoreAIBackendData*)backend_ptr;
  if (backend_data->isStableDiffusion) {
    if (!data || i != 0) return MLPERF_FAILURE;
    std::memcpy(backend_data->sdInputIds.data(), data,
                kSdSequenceLength * sizeof(int32_t));
    return MLPERF_SUCCESS;
  }
  if (backend_data->isLlm) {
    backend_data->llmOutput.clear();
    if (!data) return MLPERF_FAILURE;
    if (i == 0) {
      backend_data->llmPrompt = *reinterpret_cast<std::vector<int>*>(data);
      return MLPERF_SUCCESS;
    } else if (i == 1) {
      backend_data->llmMaxTokens = *reinterpret_cast<int*>(data);
      return MLPERF_SUCCESS;
    }
    return MLPERF_FAILURE;
  }
  if (backend_data->cpu_embeddings_enabled) {
    if (!data) return MLPERF_FAILURE;
    const auto* ids = static_cast<const int32_t*>(data);
    switch (i) {
      case 0:
        backend_data->cpu_embeddings.BuildTrigramFp16(
            ids, backend_data->emb_trigram_buf.data());
        return [backend_data->executor
                   setInputData:backend_data->emb_trigram_buf.data()
                             at:0
                     batchIndex:batch_index]
                   ? MLPERF_SUCCESS
                   : MLPERF_FAILURE;
      case 1:
        backend_data->cpu_embeddings.BuildAttnMaskFp16(
            ids, backend_data->emb_mask_mul_buf.data(),
            backend_data->emb_mask_add_buf.data());
        return ([backend_data->executor
                    setInputData:backend_data->emb_mask_mul_buf.data()
                              at:2
                      batchIndex:batch_index] &&
                [backend_data->executor
                    setInputData:backend_data->emb_mask_add_buf.data()
                              at:3
                      batchIndex:batch_index])
                   ? MLPERF_SUCCESS
                   : MLPERF_FAILURE;
      case 2:
        backend_data->cpu_embeddings.BuildSegPosFp16(
            ids, backend_data->emb_seg_pos_buf.data());
        return [backend_data->executor
                   setInputData:backend_data->emb_seg_pos_buf.data()
                             at:1
                     batchIndex:batch_index]
                   ? MLPERF_SUCCESS
                   : MLPERF_FAILURE;
      default:
        return MLPERF_FAILURE;
    }
  }
  if ([backend_data->executor setInputData:data at:i batchIndex:batch_index])
    return MLPERF_SUCCESS;
  return MLPERF_FAILURE;
}

int32_t mlperf_backend_get_output_count(mlperf_backend_ptr_t backend_ptr) {
  CoreAIBackendData* backend_data = (CoreAIBackendData*)backend_ptr;
  if (backend_data->isStableDiffusion || backend_data->isLlm) return 1;
  if (backend_data->ssd_nms_enabled) return 4;
  return [backend_data->executor getOutputCount];
}

mlperf_data_t mlperf_backend_get_output_type(mlperf_backend_ptr_t backend_ptr,
                                             int32_t i) {
  mlperf_data_t data;
  CoreAIBackendData* backend_data = (CoreAIBackendData*)backend_ptr;
  if (backend_data->isStableDiffusion) {
    data.type = mlperf_data_t::Float32;
    data.size = kSdOutputCount;
    return data;
  }
  if (backend_data->isLlm) {
    data.type = mlperf_data_t::Float32;
    data.size = 0;
    return data;
  }
  if (backend_data->ssd_nms_enabled) {
    data.type = mlperf_data_t::Float32;
    const int64_t m = backend_data->nms_cfg.max_detections;
    switch (i) {
      case 0:
        data.size = m * 4;
        break;
      case 1:
      case 2:
        data.size = m;
        break;
      case 3:
        data.size = 1;
        break;
      default:
        data.size = 0;
        break;
    }
    return data;
  }
  data.type =
      CoreAIDataType2MLPerfDataType([backend_data->executor getOutputTypeAt:i]);
  data.size = [backend_data->executor getOutputSizeAt:i];
  return data;
}

mlperf_status_t mlperf_backend_get_output(mlperf_backend_ptr_t backend_ptr,
                                          uint32_t batch_index, int32_t i,
                                          void** data) {
  CoreAIBackendData* backend_data = (CoreAIBackendData*)backend_ptr;
  if (backend_data->isStableDiffusion) {
    if (!data || i != 0) return MLPERF_FAILURE;
    *data = [backend_data->sdPipeline getOutputData];
    return MLPERF_SUCCESS;
  }
  if (backend_data->isLlm) {
    if (!data || i != 0) return MLPERF_FAILURE;
    *data = &backend_data->llmOutput;
    return MLPERF_SUCCESS;
  }
  if (backend_data->ssd_nms_enabled) {
    if (!data || static_cast<int32_t>(batch_index) >= backend_data->batch_size)
      return MLPERF_FAILURE;
    const size_t bs = static_cast<size_t>(batch_index);
    const size_t m = static_cast<size_t>(backend_data->nms_cfg.max_detections);
    switch (i) {
      case 0:
        *data = backend_data->nms_boxes.data() + bs * m * 4;
        return MLPERF_SUCCESS;
      case 1:
        *data = backend_data->nms_classes.data() + bs * m;
        return MLPERF_SUCCESS;
      case 2:
        *data = backend_data->nms_scores.data() + bs * m;
        return MLPERF_SUCCESS;
      case 3:
        *data = backend_data->nms_count.data() + bs;
        return MLPERF_SUCCESS;
      default:
        return MLPERF_FAILURE;
    }
  }
  if (backend_data->transpose_output_nchw_to_nhwc && i == 0) {
    if (!data || static_cast<int32_t>(batch_index) >= backend_data->batch_size)
      return MLPERF_FAILURE;
    *data =
        backend_data->output_nhwc_buf.data() +
        static_cast<size_t>(batch_index) * backend_data->out_nchw_sample_bytes;
    return MLPERF_SUCCESS;
  }
  if ([backend_data->executor getOutputData:data at:i batchIndex:batch_index])
    return MLPERF_SUCCESS;
  return MLPERF_FAILURE;
}

void mlperf_backend_convert_inputs(mlperf_backend_ptr_t backend_ptr, int bytes,
                                   int width, int height, uint8_t* data) {
  if (!backend_ptr || !data || width <= 0 || height <= 0) return;
  CoreAIBackendData* backend_data = (CoreAIBackendData*)backend_ptr;
  if (backend_data->expectNCHW) {
    int N = 1, H = height, W = width, C = 3;
    int elem_count = N * H * W * C;
    if (bytes == elem_count * static_cast<int>(sizeof(float))) {
      mlperf::mobile::coreai::convert_nhwc_to_nchw(
          reinterpret_cast<float*>(data), N, H, W, C,
          backend_data->transpose_scratch);
    } else if (bytes == elem_count) {
      mlperf::mobile::coreai::convert_nhwc_to_nchw(
          data, N, H, W, C, backend_data->transpose_scratch);
    }
  }
}
