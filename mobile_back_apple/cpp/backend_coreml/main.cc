/* Copyright 2022 The MLPerf Authors. All Rights Reserved.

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

#import <CoreML/CoreML.h>

#include <algorithm>
#include <cstring>
#include <random>
#include <string>
#include <vector>

#include "coreml_util-Swift.h"
#include "flutter/cpp/c/backend_c.h"
#include "flutter/cpp/c/type.h"
#include "flutter/cpp/utils.h"
#include "mobile_back_apple/cpp/backend_coreml/coreml_settings.pbtxt.h"

struct CoreMLBackendData {
  const char* name = "Core ML";
  const char* vendor = "Apple";
  const char* accelerator{nullptr};
  CoreMLExecutor* coreMLExecutor{nullptr};
  bool expectNCHW = false;
  bool reportFirstToken = false;

  // Stable Diffusion pipeline (CoreMLStableDiffusion, iOS 16+). Kept as `id` so
  // this struct does not need an availability annotation.
  bool isStableDiffusion = false;
  id sdPipeline{nil};
  int sdSeed = 0;
  std::vector<int32_t> sdInputIds;

  // LLM pipeline (CoreMLLlm, iOS 18+).
  bool isLlm = false;
  id llmPipeline{nil};
  std::vector<int> llmPrompt;
  std::vector<int> llmOutput;
  int llmMaxTokens = 128;
};

constexpr int kSdSequenceLength = 77;
constexpr int kSdLatentCount = 4 * 64 * 64;
constexpr int kSdOutputCount = 512 * 512 * 3;

// Same generator as the TFLite backend (flutter-independent), so the initial
// latent matches across backends on Apple platforms.
static std::vector<float> GetNormal(unsigned numbers, unsigned seed) {
  std::default_random_engine generator(seed);
  std::normal_distribution<float> distribution(0.0f, 1.0f);
  std::vector<float> d;
  d.reserve(numbers);
  for (unsigned i = 0; i < numbers; i++) d.push_back(distribution(generator));
  return d;
}

inline mlperf_data_t::Type MLMultiArrayDataType2MLPerfDataType(
    MLMultiArrayDataType type) {
  switch (type) {
    case MLMultiArrayDataTypeFloat32:
      return mlperf_data_t::Float32;
    case MLMultiArrayDataTypeInt32:
      return mlperf_data_t::Int32;
    default:
      LOG(ERROR) << "MLMultiArrayDataType " << type << " is not supported";
      return mlperf_data_t::Float32;
  }
}

static bool backendExists = false;

template <typename T>
void convert_nhwc_to_nchw(T* data_nhwc, int N, int H, int W, int C) {
  T* data_nchw = new T[N * C * H * W];
  for (int n = 0; n < N; ++n) {
    for (int c = 0; c < C; ++c) {
      for (int h = 0; h < H; ++h) {
        for (int w = 0; w < W; ++w) {
          int index_nchw = ((n * C + c) * H + h) * W + w;
          int index_nhwc = ((n * H + h) * W + w) * C + c;
          data_nchw[index_nchw] = data_nhwc[index_nhwc];
        }
      }
    }
  }
  std::memcpy(data_nhwc, data_nchw, N * H * W * C * sizeof(T));
  delete[] data_nchw;
}

// Return the name of the backend
const char* mlperf_backend_vendor_name(mlperf_backend_ptr_t backend_ptr) {
  return ((CoreMLBackendData*)backend_ptr)->vendor;
}

// Return the name of the accelerator.
const char* mlperf_backend_accelerator_name(mlperf_backend_ptr_t backend_ptr) {
  return ((CoreMLBackendData*)backend_ptr)->accelerator;
}

// Return the name of this backend.
const char* mlperf_backend_name(mlperf_backend_ptr_t backend_ptr) {
  return ((CoreMLBackendData*)backend_ptr)->name;
}

static std::string Strip8BBenchmarks(const std::string& pbtxt) {
  std::string out;
  size_t i = 0;
  const std::string marker = "benchmark_setting {";
  while (i < pbtxt.size()) {
    size_t start = pbtxt.find(marker, i);
    if (start == std::string::npos) {
      out.append(pbtxt, i, std::string::npos);
      break;
    }
    out.append(pbtxt, i, start - i);
    size_t end = pbtxt.find("\n}", start);
    size_t block_end = pbtxt.size();
    if (end != std::string::npos) {
      block_end = (end + 2 < pbtxt.size() && pbtxt[end + 2] == '\n') ? end + 3
                                                                     : end + 2;
    }
    std::string block = pbtxt.substr(start, block_end - start);
    if (block.find("benchmark_id: \"llm-8b\"") == std::string::npos &&
        block.find("benchmark_id: \"llm-8b-instruct\"") == std::string::npos) {
      out.append(block);
    }
    i = block_end;
  }
  return out;
}

// Should return true if current hardware is supported.
bool mlperf_backend_matches_hardware(const char** not_allowed_message,
                                     const char** settings,
                                     const mlperf_device_info_t* device_info) {
  (void)device_info;
  *not_allowed_message = nullptr;
  // Llama 3.1 8B (4.86 GB weights + KV cache) requires > 8 GiB DRAM (12 GB+
  // devices); 8 GB iOS devices hit Jetsam / severe memory pressure during
  // multi-minute runs.
  constexpr uint64_t kMinMemoryFor8B = 10ULL * 1024 * 1024 * 1024;
  if ([NSProcessInfo processInfo].physicalMemory >= kMinMemoryFor8B) {
    *settings = coreml_settings_pbtxt.c_str();
    return true;
  }
  static const std::string filtered = Strip8BBenchmarks(coreml_settings_pbtxt);
  *settings = filtered.c_str();
  return true;
}

// Create a new backend and return the pointer to it.
mlperf_backend_ptr_t mlperf_backend_create(
    const char* model_path, mlperf_backend_configuration_t* configs,
    const char* native_lib_path) {
  // Verify only one instance of the backend exists at any time
  if (backendExists) {
    LOG(ERROR) << "Only one backend instance should exist at a time";
    return nullptr;
  }

  CoreMLBackendData* backend_data = new CoreMLBackendData();
  std::string dataFormat =
      mlperf::mobile::GetConfigValue(configs, "data-format", std::string(""));
  if (dataFormat == "NCHW") {
    backend_data->expectNCHW = true;
    LOG(INFO) << "Will convert inputs from NHWC to NCHW!";
  }
  backend_data->reportFirstToken =
      mlperf::mobile::GetConfigValue(configs, "report-first-token",
                                     std::string("")) == "true";

  std::string pipeline =
      mlperf::mobile::GetConfigValue(configs, "pipeline", std::string(""));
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
    if (@available(iOS 16.0, macOS 13.0, *)) {
      NSError* sdError = nil;
      CoreMLStableDiffusion* sd =
          [[CoreMLStableDiffusion alloc] initWithDirectory:model_path
                                           textEncoderName:textEncoder.c_str()
                                                  unetName:unet.c_str()
                                               decoderName:decoder.c_str()
                                           acceleratorName:configs->accelerator
                                                  numSteps:numSteps
                                                     error:&sdError];
      if (!sd || sdError) {
        LOG(ERROR) << "Cannot create CoreMLStableDiffusion: "
                   << (sdError ? sdError.localizedDescription.UTF8String
                               : "unknown");
        delete backend_data;
        return nullptr;
      }
      backend_data->sdPipeline = sd;
      backend_data->accelerator = [sd getAccelerator];
      backend_data->sdInputIds.assign(kSdSequenceLength, 0);
      backendExists = true;
      LOG(INFO) << "Stable Diffusion accelerator: "
                << backend_data->accelerator;
      return backend_data;
    }
    LOG(ERROR) << "Stable Diffusion needs iOS 16 / macOS 13";
    delete backend_data;
    return nullptr;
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
    if (@available(iOS 18.0, macOS 15.0, *)) {
      NSError* llmError = nil;
      CoreMLLlm* llm = [[CoreMLLlm alloc] initWithDirectory:model_path
                                                  modelName:modelName.c_str()
                                            acceleratorName:configs->accelerator
                                                      error:&llmError];
      if (!llm || llmError) {
        LOG(ERROR) << "Cannot create CoreMLLlm: "
                   << (llmError ? llmError.localizedDescription.UTF8String
                                : "unknown");
        delete backend_data;
        return nullptr;
      }
      backend_data->llmPipeline = llm;
      backend_data->accelerator = [llm getAccelerator];
      backendExists = true;
      LOG(INFO) << "LLM accelerator: " << backend_data->accelerator;
      return backend_data;
    }
    LOG(ERROR) << "The LLM benchmark needs iOS 18 / macOS 15";
    delete backend_data;
    return nullptr;
  }

  // Load the model.
  NSError* error = nil;
  CoreMLExecutor* coreMLExecutor =
      [[CoreMLExecutor alloc] initWithModelPath:model_path
                                      batchSize:configs->batch_size
                                acceleratorName:configs->accelerator
                                          error:&error];
  if (!coreMLExecutor || error) {
    LOG(ERROR) << "Cannot create CoreMLExecutor: "
               << (error ? error.localizedDescription.UTF8String : "");
    delete backend_data;
    return nullptr;
  }
  backend_data->coreMLExecutor = coreMLExecutor;
  backend_data->accelerator = [coreMLExecutor getAccelerator];
  LOG(INFO) << "Accelerator: " << backend_data->accelerator;

  backendExists = true;
  return backend_data;
}

// Destroy the backend pointer and its data.
void mlperf_backend_delete(mlperf_backend_ptr_t backend_ptr) {
  @autoreleasepool {
    CoreMLBackendData* backend_data = (CoreMLBackendData*)backend_ptr;
    backend_data->coreMLExecutor = nil;
    backend_data->sdPipeline = nil;
    backend_data->llmPipeline = nil;
    backend_data->accelerator = nil;
    delete backend_data;
    backendExists = false;
  }
}

// Run the inference for a sample.
mlperf_status_t mlperf_backend_issue_query(mlperf_backend_ptr_t backend_ptr,
                                           ft_callback callback,
                                           void* context) {
  CoreMLBackendData* backend_data = (CoreMLBackendData*)backend_ptr;
  if (backend_data->isStableDiffusion) {
    if (@available(iOS 16.0, macOS 13.0, *)) {
      std::vector<float> noise =
          GetNormal(kSdLatentCount, backend_data->sdSeed);
      CoreMLStableDiffusion* sd =
          (CoreMLStableDiffusion*)backend_data->sdPipeline;
      if ([sd generateWithInputIds:backend_data->sdInputIds.data()
                             noise:noise.data()])
        return MLPERF_SUCCESS;
    }
    return MLPERF_FAILURE;
  }
  if (backend_data->isLlm) {
    if (@available(iOS 18.0, macOS 15.0, *)) {
      static_assert(sizeof(int) == sizeof(int32_t),
                    "CoreMLLlm expects 32-bit int tokens");
      CoreMLLlm* llm = (CoreMLLlm*)backend_data->llmPipeline;
      backend_data->llmOutput.assign(std::max(backend_data->llmMaxTokens, 1),
                                     0);
      NSInteger produced =
          [llm generateWithPromptTokens:(const int32_t*)
                                            backend_data->llmPrompt.data()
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
    return MLPERF_FAILURE;
  }
  if (![backend_data->coreMLExecutor issueQueries]) return MLPERF_FAILURE;
  // One prediction produces the whole output, so the first token is ready when
  // it returns. Only token-based benchmarks opt in with "report-first-token":
  // for the others loadgen expects no token latencies, and in Offline mode the
  // driver puts a sample index where loadgen reads a sample pointer.
  if (backend_data->reportFirstToken && callback) callback(context);
  return MLPERF_SUCCESS;
}

// Flush the staged queries immediately.
mlperf_status_t mlperf_backend_flush_queries(mlperf_backend_ptr_t backend_ptr) {
  CoreMLBackendData* backend_data = (CoreMLBackendData*)backend_ptr;
  if (backend_data->isStableDiffusion || backend_data->isLlm)
    return MLPERF_SUCCESS;
  if ([backend_data->coreMLExecutor flushQueries]) return MLPERF_SUCCESS;
  return MLPERF_FAILURE;
}

// Return the number of inputs of the model.
int32_t mlperf_backend_get_input_count(mlperf_backend_ptr_t backend_ptr) {
  if (((CoreMLBackendData*)backend_ptr)->isStableDiffusion) return 1;
  if (((CoreMLBackendData*)backend_ptr)->isLlm) return 2;
  return [((CoreMLBackendData*)backend_ptr)->coreMLExecutor getInputCount];
}

// Return the type of the ith input.
mlperf_data_t mlperf_backend_get_input_type(mlperf_backend_ptr_t backend_ptr,
                                            int32_t i) {
  mlperf_data_t data;
  CoreMLBackendData* backend_data = (CoreMLBackendData*)backend_ptr;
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
  NSNumber* inputTypeNumber = [backend_data->coreMLExecutor getInputTypeAt:i];
  MLMultiArrayDataType coreml_type =
      (MLMultiArrayDataType)inputTypeNumber.integerValue;
  data.type = MLMultiArrayDataType2MLPerfDataType(coreml_type);
  data.size = [backend_data->coreMLExecutor getInputSizeAt:i];
  return data;
}

// Set the data for ith input.
mlperf_status_t mlperf_backend_set_input(mlperf_backend_ptr_t backend_ptr,
                                         int32_t batch_index, int32_t i,
                                         void* data) {
  CoreMLBackendData* backend_data = (CoreMLBackendData*)backend_ptr;
  if (backend_data->isStableDiffusion) {
    std::memcpy(backend_data->sdInputIds.data(), data,
                kSdSequenceLength * sizeof(int32_t));
    return MLPERF_SUCCESS;
  }
  if (backend_data->isLlm) {
    // Input 0: std::vector<int> of prompt tokens; input 1: int output token
    // limit.
    backend_data->llmOutput.clear();
    if (i == 0) {
      backend_data->llmPrompt = *reinterpret_cast<std::vector<int>*>(data);
      return MLPERF_SUCCESS;
    } else if (i == 1) {
      backend_data->llmMaxTokens = *reinterpret_cast<int*>(data);
      return MLPERF_SUCCESS;
    }
    return MLPERF_FAILURE;
  }
  if ([backend_data->coreMLExecutor setInputData:data
                                              at:i
                                      batchIndex:batch_index])
    return MLPERF_SUCCESS;
  return MLPERF_FAILURE;
}

// Return the number of outputs for the model.
int32_t mlperf_backend_get_output_count(mlperf_backend_ptr_t backend_ptr) {
  if (((CoreMLBackendData*)backend_ptr)->isStableDiffusion ||
      ((CoreMLBackendData*)backend_ptr)->isLlm)
    return 1;
  return [((CoreMLBackendData*)backend_ptr)->coreMLExecutor getOutputCount];
}

// Return the type of ith output.
mlperf_data_t mlperf_backend_get_output_type(mlperf_backend_ptr_t backend_ptr,
                                             int32_t i) {
  mlperf_data_t data;
  CoreMLBackendData* backend_data = (CoreMLBackendData*)backend_ptr;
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

  NSNumber* outputTypeNumber = [backend_data->coreMLExecutor getOutputTypeAt:i];
  MLMultiArrayDataType coreml_type =
      (MLMultiArrayDataType)outputTypeNumber.integerValue;
  data.type = MLMultiArrayDataType2MLPerfDataType(coreml_type);
  data.size = [backend_data->coreMLExecutor getOutputSizeAt:i];
  return data;
}

// Get the data from ith output.
mlperf_status_t mlperf_backend_get_output(mlperf_backend_ptr_t backend_ptr,
                                          uint32_t batch_index, int32_t i,
                                          void** data) {
  CoreMLBackendData* backend_data = (CoreMLBackendData*)backend_ptr;
  if (backend_data->isStableDiffusion) {
    if (@available(iOS 16.0, macOS 13.0, *)) {
      CoreMLStableDiffusion* sd =
          (CoreMLStableDiffusion*)backend_data->sdPipeline;
      *data = [sd getOutputData];
      return MLPERF_SUCCESS;
    }
    return MLPERF_FAILURE;
  }
  if (backend_data->isLlm) {
    // The dataset reads the generated tokens as a std::vector<int>.
    *data = &backend_data->llmOutput;
    return MLPERF_SUCCESS;
  }
  if ([backend_data->coreMLExecutor getOutputData:data
                                               at:i
                                       batchIndex:batch_index])
    return MLPERF_SUCCESS;
  return MLPERF_FAILURE;
}

void mlperf_backend_convert_inputs(mlperf_backend_ptr_t backend_ptr, int bytes,
                                   int width, int height, uint8_t* data) {
  CoreMLBackendData* backend_data = (CoreMLBackendData*)backend_ptr;
  if (backend_data->expectNCHW) {
    int N = 1, H = height, W = width, C = 3;
    convert_nhwc_to_nchw(reinterpret_cast<float*>(data), N, H, W, C);
  }
}
