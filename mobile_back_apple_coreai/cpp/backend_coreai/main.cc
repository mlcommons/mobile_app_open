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

#include <cstring>
#include <string>
#include <vector>

#include "coreai_util-Swift.h"
#include "flutter/cpp/c/backend_c.h"
#include "flutter/cpp/c/type.h"
#include "flutter/cpp/utils.h"
#include "mobile_back_apple_coreai/cpp/backend_coreai/coreai_settings.pbtxt.h"
#include "mobile_back_apple_coreai/cpp/backend_coreai/coreai_transpose.h"

struct CoreAIBackendData {
  const char* name = "Core AI";
  const char* vendor = "Apple";
  std::string accelerator;
  CoreAIExecutor* executor{nullptr};
  bool expectNCHW = false;
  std::vector<uint8_t> transpose_scratch;
};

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
  int32_t batch_size = configs ? configs->batch_size : 1;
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
  NSString* accel = [executor getAccelerator];
  backend_data->accelerator = accel ? accel.UTF8String : "CoreAI";
  LOG(INFO) << "CoreAI Accelerator: " << backend_data->accelerator;

  backendExists = true;
  return backend_data;
}

void mlperf_backend_delete(mlperf_backend_ptr_t backend_ptr) {
  if (!backend_ptr) return;
  CoreAIBackendData* backend_data = (CoreAIBackendData*)backend_ptr;
  backend_data->executor = nil;
  delete backend_data;
  backendExists = false;
}

mlperf_status_t mlperf_backend_issue_query(mlperf_backend_ptr_t backend_ptr,
                                           ft_callback callback,
                                           void* context) {
  (void)callback;
  (void)context;
  CoreAIBackendData* backend_data = (CoreAIBackendData*)backend_ptr;
  if (![backend_data->executor issueQueries]) return MLPERF_FAILURE;
  return MLPERF_SUCCESS;
}

mlperf_status_t mlperf_backend_flush_queries(mlperf_backend_ptr_t backend_ptr) {
  CoreAIBackendData* backend_data = (CoreAIBackendData*)backend_ptr;
  if ([backend_data->executor flushQueries]) return MLPERF_SUCCESS;
  return MLPERF_FAILURE;
}

int32_t mlperf_backend_get_input_count(mlperf_backend_ptr_t backend_ptr) {
  return [((CoreAIBackendData*)backend_ptr)->executor getInputCount];
}

mlperf_data_t mlperf_backend_get_input_type(mlperf_backend_ptr_t backend_ptr,
                                            int32_t i) {
  mlperf_data_t data;
  CoreAIBackendData* backend_data = (CoreAIBackendData*)backend_ptr;
  data.type =
      CoreAIDataType2MLPerfDataType([backend_data->executor getInputTypeAt:i]);
  data.size = [backend_data->executor getInputSizeAt:i];
  return data;
}

mlperf_status_t mlperf_backend_set_input(mlperf_backend_ptr_t backend_ptr,
                                         int32_t batch_index, int32_t i,
                                         void* data) {
  CoreAIBackendData* backend_data = (CoreAIBackendData*)backend_ptr;
  if ([backend_data->executor setInputData:data at:i batchIndex:batch_index])
    return MLPERF_SUCCESS;
  return MLPERF_FAILURE;
}

int32_t mlperf_backend_get_output_count(mlperf_backend_ptr_t backend_ptr) {
  return [((CoreAIBackendData*)backend_ptr)->executor getOutputCount];
}

mlperf_data_t mlperf_backend_get_output_type(mlperf_backend_ptr_t backend_ptr,
                                             int32_t i) {
  mlperf_data_t data;
  CoreAIBackendData* backend_data = (CoreAIBackendData*)backend_ptr;
  data.type =
      CoreAIDataType2MLPerfDataType([backend_data->executor getOutputTypeAt:i]);
  data.size = [backend_data->executor getOutputSizeAt:i];
  return data;
}

mlperf_status_t mlperf_backend_get_output(mlperf_backend_ptr_t backend_ptr,
                                          uint32_t batch_index, int32_t i,
                                          void** data) {
  CoreAIBackendData* backend_data = (CoreAIBackendData*)backend_ptr;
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
