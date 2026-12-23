/* Copyright 2025 The MLPerf Authors. All Rights Reserved.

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

#include "llm_pipeline.h"

#include <sys/stat.h>
#include <sys/statvfs.h>
#include <unistd.h>

#include <algorithm>
#include <cstdlib>
#include <cstring>
#include <limits>

#include "absl/log/log.h"
#include "absl/types/span.h"
#include "flutter/cpp/c/type.h"
#include "flutter/cpp/utils.h"
#include "litert/cc/litert_compiled_model.h"
#include "litert/cc/litert_element_type.h"
#include "litert/cc/litert_environment.h"
#include "litert/cc/litert_environment_options.h"
#include "litert/cc/litert_expected.h"
#include "litert/cc/litert_options.h"
#include "litert/cc/litert_tensor_buffer.h"
#include "litert/cc/options/litert_cpu_options.h"
#include "litert/cc/options/litert_gpu_options.h"
#include "litert_env.h"

#ifdef __cplusplus
extern "C" {
#endif  // __cplusplus

static bool backendExists = false;

// Fill value for masked attention positions. Must be finite, not -inf
static constexpr float kMaskedValue = -0.7f * 65504.0f;

static std::unordered_map<std::string, size_t> make_index_map(
    const std::vector<std::string_view>& names) {
  std::unordered_map<std::string, size_t> map;
  for (size_t i = 0; i < names.size(); ++i) map[std::string(names[i])] = i;
  return map;
}

// Report what a buffer set actually costs, and which single tensor dominates
// it. The Apple memory decisions for this pipeline were made from arithmetic
// over model files and tensor shapes, and that arithmetic was wrong once
// already (the KV cache is four resident sets, not two). These are the
// measured numbers.
static void LogBufferSet(const char* label,
                         const std::vector<litert::TensorBuffer>& bufs,
                         const std::vector<std::string_view>& names) {
  size_t total = 0;
  size_t largest = 0;
  std::string largest_name = "?";
  for (size_t i = 0; i < bufs.size(); ++i) {
    auto packed = bufs[i].PackedSize();
    if (!packed) continue;
    total += *packed;
    if (*packed > largest) {
      largest = *packed;
      largest_name = i < names.size() ? std::string(names[i]) : "?";
    }
  }
  LITERT_LOG_NOTE("[mem] llm " << label << ": " << (total >> 20) << " MiB over "
                               << bufs.size() << " tensors, largest '"
                               << largest_name << "' " << (largest >> 20)
                               << " MiB");
}

// Destroy the backend pointer and its data.
void LLMPipeline::backend_delete(mlperf_backend_ptr_t backend_ptr) {
  LLMBackendData* backend_data = (LLMBackendData*)backend_ptr;
  if (backend_data) delete backend_data;
  backendExists = false;
  // Reported after the delete so a benchmark that follows this one can be told
  // apart from one that inherits memory this pipeline never gave back.
  LITERT_LOG_MEM("llm: backend deleted (before reclaim)");
#if defined(__APPLE__)
  // Destroying the model is not enough to make a release visible to the limit:
  // free() leaves the pages on libmalloc's free list and phys_footprint --
  // which is what EXC_RESOURCE measures -- still counts them. The stable
  // diffusion pipeline reclaims for this reason and measured 2.3 GiB from it.
  //
  // This only reaches host allocations. It cannot release GPU resources the
  // runtime never freed, so it is an adjunct here, not the fix for the Metal
  // teardown leak -- see patches/custom_buffer_teardown.patch for that. The
  // two log lines around it are what tell the difference apart on device.
  litert_apple::ReturnFreeMemoryToOS();
  LITERT_LOG_MEM("llm: backend deleted (after reclaim)");
#endif  // defined(__APPLE__)
}

// Create a new backend and return the pointer to it.
mlperf_backend_ptr_t LLMPipeline::backend_create(
    const char* model_path, mlperf_backend_configuration_t* configs,
    const char* native_lib_path) {
  // Verify only one instance of the backend exists at any time
  if (backendExists) {
    LOG(ERROR) << "Only one backend instance should exist at a time";
    return nullptr;
  }

  LITERT_LOG_MEM("llm: backend_create start");

  LLMBackendData* backend_data = new LLMBackendData();

  std::string model_dir = std::string(model_path);
  std::string llm_model_path = model_dir;
  if (llm_model_path.substr(llm_model_path.rfind('/') + 1).find('.') ==
      std::string::npos) {
    llm_model_path += '/' + mlperf::mobile::GetConfigValue(
                                configs, "model_filename", std::string(""));
  } else {
    model_dir = model_dir.substr(0, model_dir.rfind('/'));
  }

  // Gemma uses different pad and stop token ids than the Llama default.
  std::string model_identity =
      llm_model_path + '/' +
      mlperf::mobile::GetConfigValue(configs, "tokenizer_filename",
                                     std::string(""));
  if (model_identity.find("gemma") != std::string::npos) {
    backend_data->pad_token_id = 0;
    backend_data->stop_token_ids = {1, 106};
  }
  if (model_identity.find("qwen") != std::string::npos) {
    backend_data->pad_token_id = 0;
    backend_data->stop_token_ids = {248044, 248046};
    backend_data->gpu_fp32 = true;
  }

  bool use_gpu = configs->accelerator != nullptr &&
                 strcmp(configs->accelerator, "cpu") != 0;

  if (!BuildCompiledModel(*backend_data, llm_model_path.c_str(), use_gpu)) {
    LOG(ERROR) << "Failed to build CompiledModel from: " << llm_model_path;
    backend_delete(backend_data);
    return nullptr;
  }
  backend_data->accelerator = use_gpu ? "GPU" : "CPU";

  if (backend_data->external_embedder) {
    std::string embedder_name = mlperf::mobile::GetConfigValue(
        configs, "embedder_filename", std::string(""));
    std::string ple_name = mlperf::mobile::GetConfigValue(
        configs, "per_layer_embedder_filename", std::string(""));
    if (embedder_name.empty()) {
      LOG(ERROR) << "Model takes external embeddings but no "
                    "'embedder_filename' setting was provided";
      backend_delete(backend_data);
      return nullptr;
    }
    auto resolve = [&model_dir](const std::string& name) {
      if (name.empty() || name.find('/') != std::string::npos) return name;
      return model_dir + '/' + name;
    };
    if (!BuildEmbedders(*backend_data, resolve(embedder_name),
                        resolve(ple_name))) {
      LOG(ERROR) << "Failed to build the embedder models";
      backend_delete(backend_data);
      return nullptr;
    }
  }
  LITERT_LOG_MEM("llm: model compiled");

  if (!BuildDecodeBuffers(*backend_data)) {
    LOG(ERROR) << "Failed to allocate decode buffers";
    backend_delete(backend_data);
    return nullptr;
  }
  LITERT_LOG_MEM("llm: decode buffers built");

  backendExists = true;
  return backend_data;
}

// Vendor name who create this backend.
const char* LLMPipeline::backend_vendor_name(mlperf_backend_ptr_t backend_ptr) {
  LLMBackendData* backend_data = (LLMBackendData*)backend_ptr;
  return backend_data->vendor;
}

const char* LLMPipeline::backend_accelerator_name(
    mlperf_backend_ptr_t backend_ptr) {
  LLMBackendData* backend_data = (LLMBackendData*)backend_ptr;
  return backend_data->accelerator;
}

// Return the name of this backend.
const char* LLMPipeline::backend_name(mlperf_backend_ptr_t backend_ptr) {
  LLMBackendData* backend_data = (LLMBackendData*)backend_ptr;
  return backend_data->name;
}

// Run the prefill inference and at least 1 output token producing decode
// inference. This function exclusively handles the input tokens.
mlperf_status_t LLMPipeline::backend_issue_first_token_query(
    mlperf_backend_ptr_t backend_ptr) {
  LLMBackendData* backend_data = (LLMBackendData*)backend_ptr;

  int max_seq_size = backend_data->prefill_seq_size;
  int prefill_seq_size = std::min(
      static_cast<int>(backend_data->prompt_tokens.size()), max_seq_size);
  bool prefill_overflow =
      static_cast<int>(backend_data->prompt_tokens.size()) > max_seq_size;
  int overflow_size =
      prefill_overflow
          ? static_cast<int>(backend_data->prompt_tokens.size()) - max_seq_size
          : 0;
  int prefill_amount =
      prefill_overflow ? prefill_seq_size : (prefill_seq_size - 1);
  int decode_tokens = prefill_overflow ? overflow_size : 1;

  std::vector<int32_t> tokens_data(max_seq_size, backend_data->pad_token_id);
  std::vector<int32_t> pos_data(max_seq_size);
  for (int i = 0; i < prefill_amount; ++i)
    tokens_data[i] = backend_data->prompt_tokens[i];
  for (int i = 0; i < max_seq_size; ++i) pos_data[i] = i;

  if (backend_data->share_kv_buffers)
    MINIMAL_CHECK(ShareKVBuffers(*backend_data));
  if (backend_data->external_embedder) {
    MINIMAL_CHECK(RunEmbedders(*backend_data, tokens_data, /*prefill=*/true));
  } else {
    backend_data->prefill_input_bufs[backend_data->prefill_tokens_idx]
        .Write<int32_t>(absl::MakeConstSpan(tokens_data));
  }
  backend_data->prefill_input_bufs[backend_data->prefill_pos_idx]
      .Write<int32_t>(absl::MakeConstSpan(pos_data));
  ResetKV(backend_data->kv_names, backend_data->kv_float_counts,
          backend_data->prefill_input_map, backend_data->prefill_input_bufs);
  if (backend_data->has_mask_input) {
    WritePrefillMask(
        *backend_data->model, backend_data->current_prefill_sig_idx,
        backend_data->prefill_mask_idx, backend_data->mask_is_bool,
        backend_data->prefill_input_bufs[backend_data->prefill_mask_idx]);
  }

  // The observed EXC_RESOURCE lands in a memmove around here. LiteRT defers
  // AllocateTensors to the first Run, so this call is where the prefill
  // signature's arena appears -- not at buffer-creation time.
  LITERT_LOG_MEM("llm: prefill inputs written, about to Run");
  MINIMAL_CHECK(backend_data->model->Run(
      backend_data->current_prefill_sig_idx,
      absl::MakeSpan(backend_data->prefill_input_bufs),
      absl::MakeSpan(backend_data->prefill_output_bufs)));
  LITERT_LOG_MEM("llm: prefill Run done");

  // Move the prefill KV state into the decode buffers.
  TransferKV(backend_data->kv_names, backend_data->prefill_output_map,
             backend_data->decode_input_map, backend_data->prefill_output_bufs,
             backend_data->decode_input_bufs);

  // Decode once if the input fit inside prefill, otherwise decode the
  // remaining input tokens one by one.
  int next_token = backend_data->prompt_tokens[prefill_amount];
  int next_position = prefill_amount;
  for (int i = 0; i < decode_tokens; ++i) {
    std::vector<int32_t> tok{next_token}, pos{next_position};
    if (backend_data->external_embedder) {
      MINIMAL_CHECK(RunEmbedders(*backend_data, tok, /*prefill=*/false));
    } else {
      backend_data->decode_input_bufs[backend_data->decode_tokens_idx]
          .Write<int32_t>(absl::MakeConstSpan(tok));
    }
    backend_data->decode_input_bufs[backend_data->decode_pos_idx]
        .Write<int32_t>(absl::MakeConstSpan(pos));
    if (backend_data->has_mask_input) {
      WriteDecodeMask(
          *backend_data->model, backend_data->decode_sig_idx,
          backend_data->decode_mask_idx, backend_data->mask_is_bool,
          backend_data->decode_input_bufs[backend_data->decode_mask_idx],
          next_position);
    }
    MINIMAL_CHECK(backend_data->model->Run(
        backend_data->decode_sig_idx,
        absl::MakeSpan(backend_data->decode_input_bufs),
        absl::MakeSpan(backend_data->decode_output_bufs)));
    if (++next_position < static_cast<int>(backend_data->prompt_tokens.size()))
      next_token = backend_data->prompt_tokens[next_position];
    UpdateDecodeKV(backend_data->kv_names, backend_data->decode_input_map,
                   backend_data->decode_output_map,
                   backend_data->decode_input_bufs,
                   backend_data->decode_output_bufs);
  }

  return MLPERF_SUCCESS;
}

// Decode output tokens until a stop token or the token/KV limit is hit.
mlperf_status_t LLMPipeline::backend_issue_query(
    mlperf_backend_ptr_t backend_ptr, ft_callback callback, void* context) {
  LLMBackendData* backend_data = (LLMBackendData*)backend_ptr;

  auto check_stop_id = [backend_data](int id) {
    if (backend_data->output_tokens.size() < backend_data->min_output_tokens)
      return false;
    for (int stop_token_id : backend_data->stop_token_ids) {
      if (id == stop_token_id) return true;
    }
    return false;
  };

  MINIMAL_CHECK(backend_issue_first_token_query(backend_ptr) == MLPERF_SUCCESS);
  callback(context);

  int kv_cache_max_size = backend_data->kv_cache_max_size;
  size_t input_size = backend_data->prompt_tokens.size();

  // Cap generation by max_output_tokens and by remaining KV cache room.
  // Subtract 1 because backend_issue_first_token_query already produced the
  // first output token.
  int decode_steps = std::min(backend_data->max_output_tokens - 1,
                              kv_cache_max_size - static_cast<int>(input_size));
  MINIMAL_CHECK(decode_steps > 0);

  backend_data->output_tokens.reserve(decode_steps);
  int next_token =
      GreedySampler(backend_data->decode_output_bufs[backend_data->logits_idx],
                    backend_data->vocab_size);
  if (check_stop_id(next_token)) return MLPERF_SUCCESS;
  backend_data->output_tokens.push_back(next_token);
  int next_position = input_size;
  for (int i = 0; i < decode_steps; ++i) {
    std::vector<int32_t> tok{next_token}, pos{next_position};
    if (backend_data->external_embedder) {
      MINIMAL_CHECK(RunEmbedders(*backend_data, tok, /*prefill=*/false));
    } else {
      backend_data->decode_input_bufs[backend_data->decode_tokens_idx]
          .Write<int32_t>(absl::MakeConstSpan(tok));
    }
    backend_data->decode_input_bufs[backend_data->decode_pos_idx]
        .Write<int32_t>(absl::MakeConstSpan(pos));
    if (backend_data->has_mask_input) {
      WriteDecodeMask(
          *backend_data->model, backend_data->decode_sig_idx,
          backend_data->decode_mask_idx, backend_data->mask_is_bool,
          backend_data->decode_input_bufs[backend_data->decode_mask_idx],
          next_position);
    }
    MINIMAL_CHECK(backend_data->model->Run(
        backend_data->decode_sig_idx,
        absl::MakeSpan(backend_data->decode_input_bufs),
        absl::MakeSpan(backend_data->decode_output_bufs)));
    UpdateDecodeKV(backend_data->kv_names, backend_data->decode_input_map,
                   backend_data->decode_output_map,
                   backend_data->decode_input_bufs,
                   backend_data->decode_output_bufs);
    next_token = GreedySampler(
        backend_data->decode_output_bufs[backend_data->logits_idx],
        backend_data->vocab_size);
    backend_data->output_tokens.push_back(next_token);
    next_position += 1;
    if (check_stop_id(next_token)) break;
  }

  return MLPERF_SUCCESS;
}

// Flush the staged queries immediately.
mlperf_status_t LLMPipeline::backend_flush_queries(
    mlperf_backend_ptr_t backend_ptr) {
  return MLPERF_SUCCESS;
}

// Return the number of inputs of the model.
// 3 inputs need to be provided manually, the tokens themselves, a maximum
// token count and a minimum token count. The other inputs are handled by the
// pipeline
int32_t LLMPipeline::backend_get_input_count(mlperf_backend_ptr_t backend_ptr) {
  return 3;
}

// Return the type of the ith input.
// All inputs are of the type [int32]
mlperf_data_t LLMPipeline::backend_get_input_type(
    mlperf_backend_ptr_t backend_ptr, int32_t i) {
  return mlperf_data_t{mlperf_data_t::Int32, 0};
}

// Set the data for ith input.
// 0: list of input tokens.
// 1: maximum output token count.
// 2: minimum output token count.
mlperf_status_t LLMPipeline::backend_set_input(mlperf_backend_ptr_t backend_ptr,
                                               int32_t batch_index, int32_t i,
                                               void* data) {
  LLMBackendData* backend_data = (LLMBackendData*)backend_ptr;
  // Reset the tokens and kv caches from potential previous runs.
  backend_data->output_tokens.clear();

  if (i == 1) {
    backend_data->max_output_tokens = *(reinterpret_cast<int*>(data));
    return MLPERF_SUCCESS;
  }

  if (i == 2) {
    backend_data->min_output_tokens = *(reinterpret_cast<int*>(data));
    return MLPERF_SUCCESS;
  }

  backend_data->prompt_tokens = *(reinterpret_cast<std::vector<int>*>(data));

  ResetKV(backend_data->kv_names, backend_data->kv_float_counts,
          backend_data->decode_input_map, backend_data->decode_input_bufs);
  size_t effective_prefill_token_size = backend_data->prompt_tokens.size() - 1;
  // The prefill logits buffer is [1, bucket, vocab] fp32, so every step up in
  // bucket size doubles it -- for the 1B export that is 1.05 GiB at 2048 and
  // 2.10 GiB at 4096. On Apple that overshoots the per-process memory limit
  // (measured at 3376 MB on an 8 GB device) once the ~1.2 GiB model is in, and
  // the app is killed with EXC_RESOURCE. A bucket bigger than the KV cache can
  // never be used anyway: the check below rejects any prompt longer than
  // kv_cache_max_size, so tokens past it would have nowhere to go. Capping
  // there keeps the largest usable bucket and drops the wasted half. Android
  // keeps the uncapped choice so its validated throughput does not move.
#if defined(__APPLE__)
  const size_t max_useful_seq_size =
      static_cast<size_t>(backend_data->kv_cache_max_size);
#else
  const size_t max_useful_seq_size = std::numeric_limits<size_t>::max();
#endif
  size_t sig_idx = GetSuitablePrefillSignature(backend_data->prefill_sigs,
                                               effective_prefill_token_size,
                                               max_useful_seq_size);
  {
    // The one fact that decides the prefill logits buffer, and the one this
    // pipeline never reported: which bucket the cap actually selected.
    size_t chosen_seq = 0;
    for (const auto& [idx, seq] : backend_data->prefill_sigs) {
      if (idx == sig_idx) chosen_seq = seq;
    }
    const bool capped =
        max_useful_seq_size != std::numeric_limits<size_t>::max();
    LITERT_LOG_NOTE(
        "[mem] llm bucket choice: prompt "
        << (effective_prefill_token_size + 1) << " tokens, cap "
        << (capped ? std::to_string(max_useful_seq_size) : std::string("none"))
        << " -> bucket " << chosen_seq);
  }
  if (!BuildPrefillBuffers(*backend_data, sig_idx)) return MLPERF_FAILURE;
  if ((int)(effective_prefill_token_size + 1) >
      backend_data->kv_cache_max_size) {
    LOG(ERROR) << "Input size ("
               << std::to_string(effective_prefill_token_size + 1)
               << ") exceeds KV cache limit ("
               << std::to_string(backend_data->kv_cache_max_size) << ")."
               << std::endl;
    return MLPERF_FAILURE;
  }

  return MLPERF_SUCCESS;
}

// Return the number of outputs for the model.
int32_t LLMPipeline::backend_get_output_count(
    mlperf_backend_ptr_t backend_ptr) {
  return 1;  // 0 is the output tokens
}

// Return the type of ith output.
mlperf_data_t LLMPipeline::backend_get_output_type(
    mlperf_backend_ptr_t backend_ptr, int32_t i) {
  return mlperf_data_t{mlperf_data_t::Float32, 0};
}

// Get the data from ith output.
mlperf_status_t LLMPipeline::backend_get_output(
    mlperf_backend_ptr_t backend_ptr, uint32_t batch_index, int32_t i,
    void** data) {
  LLMBackendData* backend_data = (LLMBackendData*)backend_ptr;

  if (i != 0) return MLPERF_FAILURE;

  *data = reinterpret_cast<void*>(&backend_data->output_tokens);
  return MLPERF_SUCCESS;
}

void LLMPipeline::backend_convert_inputs(mlperf_backend_ptr_t backend_ptr,
                                         int bytes, int width, int height,
                                         uint8_t* data) {}

void LLMPipeline::backend_convert_outputs(mlperf_backend_ptr_t backend_ptr,
                                          int bytes, int width, int height,
                                          uint8_t* data) {}

void* LLMPipeline::backend_get_buffer(size_t n) { return ::operator new(n); }

void LLMPipeline::backend_release_buffer(void* p) { ::operator delete(p); }

// Opens an unlinked file next to the model for XNNPACK's packed weights, so
// prefill and decode share one copy that the OS can page out. Returns -1 when
// that is not possible; the weights then stay in memory.
static int OpenWeightCacheFile(const std::string& model_path) {
  const std::string dir = model_path.substr(0, model_path.rfind('/'));
  struct stat model_stat;
  struct statvfs dir_stat;
  if (stat(model_path.c_str(), &model_stat) != 0 ||
      statvfs(dir.c_str(), &dir_stat) != 0)
    return -1;
  const uint64_t free_bytes =
      static_cast<uint64_t>(dir_stat.f_bavail) * dir_stat.f_frsize;
  // The packed weights are about as big as the model.
  if (free_bytes / 5 * 4 < static_cast<uint64_t>(model_stat.st_size)) return -1;

  std::string path = dir + "/xnnpack_cache_XXXXXX";
  const int fd = mkstemp(path.data());
  if (fd >= 0) unlink(path.c_str());
  return fd;
}

bool LLMPipeline::BuildCompiledModel(LLMBackendData& data,
                                     const char* model_path, bool use_gpu) {
  auto env = CreateLiteRtEnvironment();
  if (!env) {
    LOG(ERROR) << "Environment::Create failed";
    return false;
  }
  data.env = std::make_unique<litert::Environment>(std::move(*env));

  auto options = litert::Options::Create();
  if (!options) {
    LOG(ERROR) << "Options::Create failed";
    return false;
  }
  if (use_gpu) {
    options->SetHardwareAccelerators(litert::HwAccelerators::kGpu |
                                     litert::HwAccelerators::kCpu);
  } else {
    options->SetHardwareAccelerators(litert::HwAccelerators::kCpu);
    const int cache_fd = OpenWeightCacheFile(model_path);
    auto cpu_options = options->GetCpuOptions();
    if (cache_fd < 0) {
      LOG(WARNING) << "No weight cache file; packed weights stay in memory";
    } else if (!cpu_options ||
               !cpu_options->SetXNNPackWeightCacheFileDescriptor(cache_fd)) {
      LOG(WARNING) << "Couldn't set the weight cache file";
      close(cache_fd);
    }
    data.share_kv_buffers = true;
  }

  // GPU compile options mirroring LiteRT-LM's CreateCompilationOptions
  // (llm_executor_settings_utils.cc). With empty options the prebuilt WebGPU
  // delegate takes default paths that crash during kernel init on this graph.
  auto gpu_options = options->GetGpuOptions();
  if (gpu_options) {
    gpu_options->EnableInfiniteFloatCapping(true);
    gpu_options->SetPrecision(data.gpu_fp32
                                  ? litert::GpuOptions::Precision::kFp32
                                  : litert::GpuOptions::Precision::kFp16);
    gpu_options->SetBufferStorageType(
        litert::GpuOptions::BufferStorageType::kBuffer);
    gpu_options->SetPreferTextureWeights(false);
    // Keep KV caches external so the input/output swap isn't mangled by BHWC
    // conversion.
    gpu_options->EnableExternalTensorsMode(false);
    gpu_options->AddExternalTensorPattern("kv_cache_");
    // Prefill and decode must each land in a single delegate partition.
    gpu_options->SetHintFullyDelegatedToSingleDelegate(true);
    gpu_options->SetConvertWeightsOnGpu(false);
#if defined(__APPLE__)
    // Apple diverges from LiteRT-LM here, and it is the difference between
    // running and being killed. Metal materialises every signature in the
    // graph before the first Run, and with constant-tensor sharing off each
    // subgraph carries its own copy of the transformer weights -- 2072 MiB
    // resident, per subgraph. On an iPad mini that ate the whole ~3.0 GiB
    // budget in about 0.3 s during "Initializing Metal-based API from graph"
    // and the process died in __bzero under EXC_RESOURCE, before the model
    // finished compiling and long before any prefill buffer existed.
    //
    // Sharing routes those constants through LiteRT's SharedMemoryManager,
    // which is mmap-backed, so the copies collapse to one mapping; madvising
    // the originals then lets the kernel drop the pages the layout converter
    // has already read. phys_footprint is what EXC_RESOURCE measures, and
    // clean file-backed pages do not count against it, so both flags have to
    // be on to move the number that kills us. The documented cost is slower
    // tensor binding through the external-tensor APIs, which is the right
    // trade against not running at all.
    //
    // It is also a documented prerequisite of the option set just below:
    // litert_gpu_options.h says enable_constant_tensors_sharing "must be true
    // to use" AllowSrcQuantizedFcConvOps. The non-Apple branch inherits that
    // contradiction from LiteRT-LM and is left alone here -- Android's GPU LLM
    // path is measured and working, and this change is scoped to iOS -- but it
    // is worth knowing that the quantized-op option is probably inert there.
    gpu_options->EnableConstantTensorSharing(true);
    gpu_options->SetMadviseOriginalSharedTensors(true);
#else
    gpu_options->SetMadviseOriginalSharedTensors(false);
    gpu_options->EnableConstantTensorSharing(false);
#endif  // defined(__APPLE__)
    gpu_options->EnableAllowSrcQuantizedFcConvOps(true);
    // KV cache is swapped, so GPU bindings repeat every 2 steps.
    gpu_options->SetNumStepsOfCommandBufferPreparations(2);
    gpu_options->SetNumThreadsToUpload(2);
    gpu_options->SetNumThreadsToCompile(1);
#if defined(LITERT_USE_WEBGPU_ACCELERATOR)
    gpu_options->SetBackend(litert::GpuOptions::Backend::kWebGpu);
#endif  // defined(LITERT_USE_WEBGPU_ACCELERATOR)
  } else {
    LOG(ERROR) << "GetGpuOptions failed; GPU compile may crash";
  }

  // The GPU compile is where this pipeline has historically been killed
  // rather than returning an error, so record the budget on the way in: a
  // process that dies inside Create leaves this as the last line written.
  LITERT_LOG_MEM("llm: before GPU compile");
  std::string transformer_path = model_path;
  auto model =
      litert::CompiledModel::Create(*data.env, transformer_path, *options);
  if (!model) {
    LOG(ERROR) << "CompiledModel::Create failed: " << transformer_path;
    return false;
  }
  LITERT_LOG_MEM("llm: after GPU compile");
  data.model = std::make_unique<litert::CompiledModel>(std::move(*model));

  auto decode = data.model->GetSignatureIndex("decode");
  if (!decode) {
    LOG(ERROR) << "No 'decode' signature";
    return false;
  }
  data.decode_sig_idx = *decode;

  const auto decode_inputs =
      data.model->GetSignatureInputNames(data.decode_sig_idx);
  if (!decode_inputs) {
    LOG(ERROR) << "Couldn't get decode input names";
    return false;
  }
  for (const auto& name : *decode_inputs) {
    if (name == "embeddings") data.external_embedder = true;
    if (name == "per_layer_embeddings") data.has_per_layer_embedder = true;
  }

  static const int kSizes[] = {32, 64, 128, 256, 512, 1024, 2048, 4096};
  for (int seq : kSizes) {
    auto sig_idx =
        data.model->GetSignatureIndex("prefill_" + std::to_string(seq));
    if (!sig_idx) continue;
    data.prefill_sigs.push_back({*sig_idx, seq});
  }
  if (data.prefill_sigs.empty()) {
    LOG(ERROR) << "No prefill signatures found";
    return false;
  }
  std::sort(data.prefill_sigs.begin(), data.prefill_sigs.end(),
            [](const auto& a, const auto& b) { return a.second < b.second; });

  {
    std::ostringstream buckets;
    for (const auto& [sig_idx, seq] : data.prefill_sigs) {
      if (buckets.tellp() > 0) buckets << ", ";
      buckets << seq;
    }
    LITERT_LOG_NOTE(
        "[mem] llm prefill buckets exported by the model: " << buckets.str());
  }

  return true;
}

static bool compile_cpu_model(litert::Environment& env,
                              const std::string& model_path,
                              std::unique_ptr<litert::CompiledModel>& model) {
  auto options = litert::Options::Create();
  if (!options) {
    LOG(ERROR) << "Options::Create failed for " << model_path;
    return false;
  }
  options->SetHardwareAccelerators(litert::HwAccelerators::kCpu);

  auto compiled = litert::CompiledModel::Create(env, model_path, *options);
  if (!compiled) {
    LOG(ERROR) << "CompiledModel::Create failed: " << model_path;
    return false;
  }
  model = std::make_unique<litert::CompiledModel>(std::move(*compiled));
  return true;
}

static bool build_embedder_buffers(litert::CompiledModel& model, size_t sig_idx,
                                   std::vector<litert::TensorBuffer>& inputs,
                                   std::vector<litert::TensorBuffer>& outputs,
                                   size_t& float_count) {
  auto input_bufs = model.CreateInputBuffers(sig_idx);
  if (!input_bufs) {
    LOG(ERROR) << "CreateInputBuffers (embedder) failed";
    return false;
  }
  inputs = std::move(*input_bufs);

  auto output_bufs = model.CreateOutputBuffers(sig_idx);
  if (!output_bufs) {
    LOG(ERROR) << "CreateOutputBuffers (embedder) failed";
    return false;
  }
  outputs = std::move(*output_bufs);

  if (inputs.size() != 1 || outputs.size() != 1) {
    LOG(ERROR)
        << "Expected 1 input and 1 output on the embedder signature, got "
        << inputs.size() << " and " << outputs.size();
    return false;
  }

  auto buffer_size = outputs[0].PackedSize();
  if (!buffer_size) {
    LOG(ERROR) << "PackedSize (embedder output) failed";
    return false;
  }
  float_count = *buffer_size / sizeof(float);
  return true;
}

static bool check_embedding_dest(litert::TensorBuffer& dst, size_t float_count,
                                 const char* name) {
  auto dst_size = dst.PackedSize();
  if (!dst_size) {
    LOG(ERROR) << "PackedSize (decoder '" << name << "' input) failed";
    return false;
  }
  if (*dst_size != float_count * sizeof(float)) {
    LOG(ERROR) << "Size mismatch between the embedder output and the decoder '"
               << name << "' input: " << float_count * sizeof(float) << " vs "
               << *dst_size << " bytes";
    return false;
  }
  return true;
}

static bool copy_embedding(litert::TensorBuffer& src, litert::TensorBuffer& dst,
                           size_t float_count, const char* name) {
  auto dst_lock = litert::TensorBufferScopedLock::Create<float>(
      dst, litert::TensorBuffer::LockMode::kWrite);
  if (!dst_lock) {
    LOG(ERROR) << "Failed to lock the decoder '" << name << "' input";
    return false;
  }
  if (!src.Read<float>(absl::MakeSpan(dst_lock->second, float_count))) {
    LOG(ERROR) << "Failed to read the embedder output into the decoder '"
               << name << "' input";
    return false;
  }
  return true;
}

bool LLMPipeline::BuildEmbedders(LLMBackendData& data,
                                 const std::string& embedder_path,
                                 const std::string& per_layer_embedder_path) {
  if (!compile_cpu_model(*data.env, embedder_path, data.embedder)) return false;

  auto emb_decode = data.embedder->GetSignatureIndex("decode_embedder");
  if (!emb_decode) {
    LOG(ERROR) << "No 'decode_embedder' signature in " << embedder_path;
    return false;
  }
  data.emb_decode_sig_idx = *emb_decode;
  if (!build_embedder_buffers(*data.embedder, data.emb_decode_sig_idx,
                              data.emb_decode_in, data.emb_decode_out,
                              data.emb_decode_floats))
    return false;

  if (data.has_per_layer_embedder) {
    if (per_layer_embedder_path.empty()) {
      LOG(ERROR) << "Model takes per_layer_embeddings but no "
                    "'per_layer_embedder_filename' setting was provided";
      return false;
    }
    if (!compile_cpu_model(*data.env, per_layer_embedder_path,
                           data.per_layer_embedder))
      return false;

    auto ple_decode =
        data.per_layer_embedder->GetSignatureIndex("decode_per_layer_embedder");
    if (!ple_decode) {
      LOG(ERROR) << "No 'decode_per_layer_embedder' signature in "
                 << per_layer_embedder_path;
      return false;
    }
    data.ple_decode_sig_idx = *ple_decode;
    if (!build_embedder_buffers(*data.per_layer_embedder,
                                data.ple_decode_sig_idx, data.ple_decode_in,
                                data.ple_decode_out, data.ple_decode_floats))
      return false;
  }

  std::vector<std::pair<size_t, size_t>> supported;
  for (const auto& [sig_idx, seq_size] : data.prefill_sigs) {
    const std::string suffix = std::to_string(seq_size);
    if (!data.embedder->GetSignatureIndex("prefill_embedder_" + suffix))
      continue;
    if (data.has_per_layer_embedder &&
        !data.per_layer_embedder->GetSignatureIndex(
            "prefill_per_layer_embedder_" + suffix))
      continue;
    supported.push_back({sig_idx, seq_size});
  }
  if (supported.empty()) {
    LOG(ERROR) << "No prefill length is supported by both the decoder and the "
                  "embedder models";
    return false;
  }
  if (supported.size() != data.prefill_sigs.size()) {
    LOG(WARNING)
        << "Dropped " << data.prefill_sigs.size() - supported.size()
        << " decoder prefill signature(s) unsupported by the embedders";
  }
  data.prefill_sigs = std::move(supported);

  return true;
}

bool LLMPipeline::BuildEmbedderPrefillBuffers(LLMBackendData& data,
                                              int seq_size) {
  const std::string suffix = std::to_string(seq_size);

  auto emb_sig = data.embedder->GetSignatureIndex("prefill_embedder_" + suffix);
  if (!emb_sig) {
    LOG(ERROR) << "No 'prefill_embedder_" << suffix << "' signature";
    return false;
  }
  data.emb_prefill_sig_idx = *emb_sig;
  if (!build_embedder_buffers(*data.embedder, data.emb_prefill_sig_idx,
                              data.emb_prefill_in, data.emb_prefill_out,
                              data.emb_prefill_floats))
    return false;
  if (!check_embedding_dest(
          data.prefill_input_bufs[data.prefill_embeddings_idx],
          data.emb_prefill_floats, "embeddings"))
    return false;

  if (data.has_per_layer_embedder) {
    auto ple_sig = data.per_layer_embedder->GetSignatureIndex(
        "prefill_per_layer_embedder_" + suffix);
    if (!ple_sig) {
      LOG(ERROR) << "No 'prefill_per_layer_embedder_" << suffix
                 << "' signature";
      return false;
    }
    data.ple_prefill_sig_idx = *ple_sig;
    if (!build_embedder_buffers(*data.per_layer_embedder,
                                data.ple_prefill_sig_idx, data.ple_prefill_in,
                                data.ple_prefill_out, data.ple_prefill_floats))
      return false;
    if (!check_embedding_dest(data.prefill_input_bufs[data.prefill_ple_idx],
                              data.ple_prefill_floats, "per_layer_embeddings"))
      return false;
  }

  return true;
}

bool LLMPipeline::RunEmbedders(LLMBackendData& data,
                               const std::vector<int32_t>& tokens,
                               bool prefill) {
  auto& emb_in = prefill ? data.emb_prefill_in : data.emb_decode_in;
  auto& emb_out = prefill ? data.emb_prefill_out : data.emb_decode_out;
  const size_t emb_sig =
      prefill ? data.emb_prefill_sig_idx : data.emb_decode_sig_idx;
  auto& dec_bufs = prefill ? data.prefill_input_bufs : data.decode_input_bufs;
  const size_t emb_dst =
      prefill ? data.prefill_embeddings_idx : data.decode_embeddings_idx;
  const size_t emb_floats =
      prefill ? data.emb_prefill_floats : data.emb_decode_floats;

  emb_in[0].Write<int32_t>(absl::MakeConstSpan(tokens));
  if (!data.embedder->Run(emb_sig, absl::MakeSpan(emb_in),
                          absl::MakeSpan(emb_out))) {
    LOG(ERROR) << "Embedder Run failed";
    return false;
  }
  if (!copy_embedding(emb_out[0], dec_bufs[emb_dst], emb_floats,
                      "embeddings")) {
    return false;
  }

  if (!data.has_per_layer_embedder) return true;

  auto& ple_in = prefill ? data.ple_prefill_in : data.ple_decode_in;
  auto& ple_out = prefill ? data.ple_prefill_out : data.ple_decode_out;
  const size_t ple_sig =
      prefill ? data.ple_prefill_sig_idx : data.ple_decode_sig_idx;
  const size_t ple_dst = prefill ? data.prefill_ple_idx : data.decode_ple_idx;
  const size_t ple_floats =
      prefill ? data.ple_prefill_floats : data.ple_decode_floats;

  ple_in[0].Write<int32_t>(absl::MakeConstSpan(tokens));
  if (!data.per_layer_embedder->Run(ple_sig, absl::MakeSpan(ple_in),
                                    absl::MakeSpan(ple_out))) {
    LOG(ERROR) << "Per-layer embedder Run failed";
    return false;
  }
  if (!copy_embedding(ple_out[0], dec_bufs[ple_dst], ple_floats,
                      "per_layer_embeddings")) {
    return false;
  }

  return true;
}

bool LLMPipeline::BuildDecodeBuffers(LLMBackendData& data) {
  auto input_bufs = data.model->CreateInputBuffers(data.decode_sig_idx);
  if (!input_bufs) {
    LOG(ERROR) << "CreateInputBuffers (decode) failed";
    return false;
  }
  data.decode_input_bufs = std::move(*input_bufs);

  const auto input_names_exp =
      data.model->GetSignatureInputNames(data.decode_sig_idx);
  if (!input_names_exp) {
    LOG(ERROR) << "Couldn't get input names";
    return false;
  }
  const auto& input_names = *input_names_exp;

  auto output_bufs = data.model->CreateOutputBuffers(data.decode_sig_idx);
  if (!output_bufs) {
    LOG(ERROR) << "CreateOutputBuffers (decode) failed";
    return false;
  }
  data.decode_output_bufs = std::move(*output_bufs);

  const auto output_names_exp =
      data.model->GetSignatureOutputNames(data.decode_sig_idx);
  if (!output_names_exp) {
    LOG(ERROR) << "Couldn't get output names";
    return false;
  }
  const auto& output_names = *output_names_exp;

  data.decode_input_map = make_index_map(input_names);
  data.decode_output_map = make_index_map(output_names);

  if (data.external_embedder) {
    data.decode_embeddings_idx = data.decode_input_map.at("embeddings");
    if (!check_embedding_dest(
            data.decode_input_bufs[data.decode_embeddings_idx],
            data.emb_decode_floats, "embeddings"))
      return false;
    if (data.has_per_layer_embedder) {
      data.decode_ple_idx = data.decode_input_map.at("per_layer_embeddings");
      if (!check_embedding_dest(data.decode_input_bufs[data.decode_ple_idx],
                                data.ple_decode_floats, "per_layer_embeddings"))
        return false;
    }
  } else {
    data.decode_tokens_idx = data.decode_input_map.at("tokens");
  }
  data.decode_pos_idx = data.decode_input_map.at("input_pos");
  data.logits_idx = data.decode_output_map.at("logits");

  // Optional attention-mask input (model exported with a mask input).
  for (const char* mname : {"mask", "attn_mask"}) {
    auto it = data.decode_input_map.find(mname);
    if (it == data.decode_input_map.end()) continue;
    data.has_mask_input = true;
    data.decode_mask_idx = it->second;
    auto mtype = data.model->GetInputTensorType(data.decode_sig_idx, mname);
    if (mtype)
      data.mask_is_bool = (*mtype).ElementType() == litert::ElementType::Bool;
    break;
  }

  data.num_kv_layers = 0;
  data.kv_names.clear();
  std::string kv_k_name;
  for (const auto& entry : data.decode_output_map) {
    if (entry.first.rfind("kv_cache_", 0) != 0) continue;
    data.kv_names.push_back(entry.first);
    if (entry.first.rfind("kv_cache_k_", 0) == 0) {
      ++data.num_kv_layers;
      kv_k_name = entry.first;
    }
  }

  if (data.num_kv_layers > 0) {
    auto kv_type =
        data.model->GetInputTensorType(data.decode_sig_idx, kv_k_name);
    if (!kv_type) {
      LOG(ERROR) << "RankedTensorType failed";
      return false;
    }
    // kv_len is dim 1 or 2 depending on the export.
    data.kv_cache_max_size = std::max((*kv_type).Layout().Dimensions()[1],
                                      (*kv_type).Layout().Dimensions()[2]);

    data.kv_float_counts.resize(data.kv_names.size());
    for (size_t i = 0; i < data.kv_names.size(); ++i) {
      auto reqs = data.model->GetInputBufferRequirements(data.decode_sig_idx,
                                                         data.kv_names[i]);
      if (!reqs) {
        LOG(ERROR) << "GetInputBufferRequirements (" << data.kv_names[i]
                   << ") failed";
        return false;
      }
      auto size = reqs->BufferSize();
      data.kv_float_counts[i] = static_cast<int>(*size / sizeof(float));
    }
  }

  auto logits_metadata =
      data.model->GetOutputBufferRequirements(data.decode_sig_idx, "logits");
  if (!logits_metadata) {
    LOG(ERROR) << "GetOutputBufferRequirements (logits) failed";
    return false;
  }

  auto buffer_size = logits_metadata->BufferSize();
  data.vocab_size = static_cast<int>(*buffer_size / sizeof(float));

  LITERT_LOG_NOTE("[mem] llm geometry: kv_cache_max_size="
                  << data.kv_cache_max_size << " num_kv_layers="
                  << data.num_kv_layers << " vocab_size=" << data.vocab_size
                  << " (decode logits " << (*buffer_size >> 20) << " MiB)");
  LogBufferSet("decode inputs", data.decode_input_bufs, input_names);
  LogBufferSet("decode outputs", data.decode_output_bufs, output_names);
  return true;
}

bool LLMPipeline::BuildPrefillBuffers(LLMBackendData& data,
                                      size_t prefill_sig_idx) {
  if (data.current_prefill_sig_idx == prefill_sig_idx) return true;

  auto input_bufs = data.model->CreateInputBuffers(prefill_sig_idx);
  if (!input_bufs) {
    LOG(ERROR) << "CreateInputBuffers (prefill) failed";
    return false;
  }
  data.prefill_input_bufs = std::move(*input_bufs);

  const auto input_names_exp =
      data.model->GetSignatureInputNames(prefill_sig_idx);
  if (!input_names_exp) {
    LOG(ERROR) << "Couldn't get input names";
    return false;
  }
  const auto& input_names = *input_names_exp;

  const auto output_names_exp =
      data.model->GetSignatureOutputNames(prefill_sig_idx);
  if (!output_names_exp) {
    LOG(ERROR) << "Couldn't get output names";
    return false;
  }
  const auto& output_names = *output_names_exp;

  auto output_bufs = data.model->CreateOutputBuffers(prefill_sig_idx);
  if (!output_bufs) {
    LOG(ERROR) << "CreateOutputBuffers (prefill) failed";
    return false;
  }
  data.prefill_output_bufs = std::move(*output_bufs);

  data.prefill_input_map = make_index_map(input_names);
  data.prefill_output_map = make_index_map(output_names);

  if (data.external_embedder) {
    data.prefill_embeddings_idx = data.prefill_input_map.at("embeddings");
    if (data.has_per_layer_embedder)
      data.prefill_ple_idx = data.prefill_input_map.at("per_layer_embeddings");
  } else {
    data.prefill_tokens_idx = data.prefill_input_map.at("tokens");
  }
  data.prefill_pos_idx = data.prefill_input_map.at("input_pos");

  // Optional attention-mask input (model exported with a mask input).
  for (const char* mname : {"mask", "attn_mask"}) {
    auto it = data.prefill_input_map.find(mname);
    if (it == data.prefill_input_map.end()) continue;
    data.has_mask_input = true;
    data.prefill_mask_idx = it->second;
    break;
  }

  auto reqs = data.model->GetInputBufferRequirements(
      prefill_sig_idx, data.external_embedder ? "input_pos" : "tokens");
  if (reqs) {
    auto buffer_size = reqs->BufferSize();
    data.prefill_seq_size = static_cast<int>(*buffer_size / sizeof(int32_t));
  }

  if (data.external_embedder) {
    if (data.prefill_seq_size <= 0) {
      LOG(ERROR) << "Could not determine the prefill sequence length";
      return false;
    }
    if (!BuildEmbedderPrefillBuffers(data, data.prefill_seq_size)) {
      LOG(ERROR) << "Failed to allocate the embedder prefill buffers";
      return false;
    }
  }

  LITERT_LOG_NOTE("[mem] llm prefill buffers built for bucket "
                  << data.prefill_seq_size);
  LogBufferSet("prefill inputs", data.prefill_input_bufs, input_names);
  LogBufferSet("prefill outputs", data.prefill_output_bufs, output_names);
  LITERT_LOG_MEM("llm: prefill buffers built");

  data.current_prefill_sig_idx = prefill_sig_idx;
  return true;
}

size_t LLMPipeline::GetSuitablePrefillSignature(
    const std::vector<std::pair<size_t, size_t>>& prefill_sigs,
    size_t num_input_tokens, size_t max_useful_seq_size) const {
  // The smallest bucket that fits the prompt without exceeding the cap.
  size_t delta = std::numeric_limits<size_t>::max();
  size_t best = 0;
  for (const auto& [sig_idx, seq_size] : prefill_sigs) {
    if (seq_size > max_useful_seq_size) continue;
    if (seq_size >= num_input_tokens && seq_size - num_input_tokens < delta) {
      delta = seq_size - num_input_tokens;
      best = sig_idx;
    }
  }
  if (delta != std::numeric_limits<size_t>::max()) return best;

  // Nothing within the cap is large enough for the prompt, so take the largest
  // bucket that is still within it: the caller prefills that many tokens and
  // decodes the remainder one at a time, which is slower but correct.
  // prefill_sigs is sorted by sequence size, so the last match is the largest.
  bool found = false;
  for (const auto& [sig_idx, seq_size] : prefill_sigs) {
    if (seq_size <= max_useful_seq_size) {
      best = sig_idx;
      found = true;
    }
  }
  // The cap is below every bucket; the smallest one is the best we can do.
  return found ? best : prefill_sigs.front().first;
}

bool LLMPipeline::ShareKVBuffers(LLMBackendData& data) {
  for (const auto& [name, idx] : data.prefill_input_map) {
    if (name.rfind("kv_cache_", 0) != 0) continue;
    auto in =
        data.decode_output_bufs[data.decode_output_map.at(name)].Duplicate();
    auto out =
        data.decode_input_bufs[data.decode_input_map.at(name)].Duplicate();
    if (!in || !out) {
      LOG(ERROR) << "Couldn't share KV buffer " << name;
      return false;
    }
    data.prefill_input_bufs[idx] = std::move(*in);
    data.prefill_output_bufs[data.prefill_output_map.at(name)] =
        std::move(*out);
  }
  return true;
}

void LLMPipeline::TransferKV(
    const std::vector<std::string>& kv_names,
    const std::unordered_map<std::string, size_t>& prefill_output_map,
    const std::unordered_map<std::string, size_t>& decode_input_map,
    std::vector<litert::TensorBuffer>& prefill_output_bufs,
    std::vector<litert::TensorBuffer>& decode_input_bufs) {
  for (const auto& name : kv_names) {
    std::swap(prefill_output_bufs[prefill_output_map.at(name)],
              decode_input_bufs[decode_input_map.at(name)]);
  }
}

void LLMPipeline::UpdateDecodeKV(
    const std::vector<std::string>& kv_names,
    const std::unordered_map<std::string, size_t>& decode_input_map,
    const std::unordered_map<std::string, size_t>& decode_output_map,
    std::vector<litert::TensorBuffer>& decode_input_bufs,
    std::vector<litert::TensorBuffer>& decode_output_bufs) {
  for (const auto& name : kv_names) {
    std::swap(decode_input_bufs[decode_input_map.at(name)],
              decode_output_bufs[decode_output_map.at(name)]);
  }
}

void LLMPipeline::ResetKV(
    const std::vector<std::string>& kv_names,
    const std::vector<int>& float_counts,
    const std::unordered_map<std::string, size_t>& input_map,
    std::vector<litert::TensorBuffer>& input_bufs) {
  if (kv_names.empty()) return;

  int max_count = 0;
  for (int count : float_counts) max_count = std::max(max_count, count);
  const std::vector<float> zeros(max_count, 0.0f);

  for (size_t i = 0; i < kv_names.size(); ++i) {
    input_bufs[input_map.at(kv_names[i])].Write<float>(
        absl::MakeConstSpan(zeros.data(), float_counts[i]));
  }
}

// Fill a causal prefill attention mask. Row s (position s) attends to key
// positions k in [0, s]; everything else is masked. Shape [B,1,S,K] with K the
// KV cache length.
void LLMPipeline::WritePrefillMask(litert::CompiledModel& model, size_t sig_idx,
                                   size_t mask_idx, bool mask_is_bool,
                                   litert::TensorBuffer& buf) {
  auto type = model.GetInputTensorType(sig_idx, mask_idx);
  if (!type) {
    LOG(ERROR) << "GetInputTensorType (prefill mask) failed";
    return;
  }
  const auto dims = (*type).Layout().Dimensions();
  if (dims.size() < 2) {
    LOG(ERROR) << "Unexpected prefill mask rank: " << dims.size();
    return;
  }
  const int S = static_cast<int>(dims[dims.size() - 2]);
  const int K = static_cast<int>(dims[dims.size() - 1]);

  if (mask_is_bool) {
    std::vector<uint8_t> mask(static_cast<size_t>(S) * K, 0);  // masked = false
    for (int s = 0; s < S; ++s)
      for (int k = 0; k <= s && k < K; ++k) mask[s * K + k] = 1;  // allowed
    buf.Write<uint8_t>(absl::MakeConstSpan(mask));
  } else {
    std::vector<float> mask(static_cast<size_t>(S) * K, kMaskedValue);
    for (int s = 0; s < S; ++s)
      for (int k = 0; k <= s && k < K; ++k) mask[s * K + k] = 0.0f;  // allowed
    buf.Write<float>(absl::MakeConstSpan(mask));
  }
}

// Fill a single-step decode attention mask for the given absolute position.
// Shape [B,1,1,K]: attends to key positions k in [0, position].
void LLMPipeline::WriteDecodeMask(litert::CompiledModel& model, size_t sig_idx,
                                  size_t mask_idx, bool mask_is_bool,
                                  litert::TensorBuffer& buf, int position) {
  auto type = model.GetInputTensorType(sig_idx, mask_idx);
  if (!type) {
    LOG(ERROR) << "GetInputTensorType (decode mask) failed";
    return;
  }
  const auto dims = (*type).Layout().Dimensions();
  const int K = static_cast<int>(dims[dims.size() - 1]);

  if (mask_is_bool) {
    std::vector<uint8_t> mask(K, 0);
    for (int k = 0; k <= position && k < K; ++k) mask[k] = 1;
    buf.Write<uint8_t>(absl::MakeConstSpan(mask));
  } else {
    std::vector<float> mask(K, kMaskedValue);
    for (int k = 0; k <= position && k < K; ++k) mask[k] = 0.0f;
    buf.Write<float>(absl::MakeConstSpan(mask));
  }
}

// Greedy sampler (argmax over the logits buffer).
int LLMPipeline::GreedySampler(litert::TensorBuffer& logits_buf,
                               int vocab_size) {
  auto lock = litert::TensorBufferScopedLock::Create<const float>(
      logits_buf, litert::TensorBuffer::LockMode::kRead);
  if (!lock) {
    LOG(ERROR) << "Failed to lock logits: " << lock.Error().Message();
    return 0;
  }
  const float* logits = lock->second;
  float max_value = -std::numeric_limits<float>::infinity();
  int max_index = 0;
  for (int i = 0; i < vocab_size; ++i) {
    if (logits[i] > max_value) {
      max_value = logits[i];
      max_index = i;
    }
  }
  return max_index;
}

#ifdef __cplusplus
};
#endif  // __cplusplus
