/* Copyright 2019 The TensorFlow Authors. All Rights Reserved.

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
#include "tflite/tools/evaluation/stages/image_preprocessing_stage.h"

#include <algorithm>
#include <cmath>
#include <cstddef>
#include <cstdint>
#include <fstream>
#include <ios>
#include <iterator>
#include <limits>
#include <memory>
#include <string>
#include <utility>
#include <vector>

#include "absl/base/casts.h"
#include "absl/log/absl_log.h"
#include "absl/log/log.h"
#include "absl/strings/ascii.h"
#include "absl/strings/string_view.h"
#include "jpeglib.h"
#include "tensorflow/core/lib/jpeg/jpeg_mem.h"
#include "tensorflow/core/lib/png/png_io.h"
#include "tflite/c/c_api_types.h"
#include "tflite/c/common.h"
#include "tflite/kernels/internal/reference/pad.h"
#include "tflite/kernels/internal/reference/resize_bilinear.h"
#include "tflite/kernels/internal/runtime_shape.h"
#include "tflite/kernels/internal/types.h"
#include "tflite/profiling/time.h"
#include "tflite/tools/evaluation/proto/evaluation_config.pb.h"
#include "tflite/tools/evaluation/proto/evaluation_stages.pb.h"
#include "tflite/tools/evaluation/proto/preprocessing_steps.pb.h"

namespace tflite {
namespace evaluation {
namespace {

constexpr int kNumChannels = 3;

constexpr size_t kXnnExtraBytes = 16;

inline size_t GetUnpaddedSize(size_t padded_size) {
  return padded_size >= kXnnExtraBytes ? padded_size - kXnnExtraBytes : 0;
}

inline int ImageArrayOffset(int height, int width, int h, int w, int c) {
  return (h * width + w) * kNumChannels + c;
}

struct ImageData {
  uint32_t width;
  uint32_t height;
  std::vector<float> data;

  float GetData(int h, int w, int c) const {
    return data[ImageArrayOffset(height, width, h, w, c)];
  }
};

inline TfLiteStatus LoadImageRaw(absl::string_view filename,
                                 ImageData* image_data) {
  std::ifstream stream(std::string(filename).c_str(),
                       std::ios::in | std::ios::binary);
  if (!stream.is_open()) {
    ABSL_LOG(ERROR) << "Failed to open file: " << filename;
    return kTfLiteError;
  }
  std::vector<uint8_t> raw_data((std::istreambuf_iterator<char>(stream)),
                                std::istreambuf_iterator<char>());
  if (raw_data.size() % kNumChannels != 0) {
    ABSL_LOG(ERROR) << "Raw image size is not a multiple of " << kNumChannels;
    return kTfLiteError;
  }
  image_data->data.clear();
  image_data->data.reserve(raw_data.size());
  for (uint8_t val : raw_data) {
    image_data->data.push_back(static_cast<float>(val));
  }
  return kTfLiteOk;
}

inline TfLiteStatus LoadImageJpeg(absl::string_view filename,
                                  ImageData* image_data) {
  std::ifstream t(std::string(filename).c_str(),
                  std::ios::in | std::ios::binary);
  if (!t.is_open()) {
    ABSL_LOG(ERROR) << "Failed to open file: " << filename;
    return kTfLiteError;
  }
  std::string image_str((std::istreambuf_iterator<char>(t)),
                        std::istreambuf_iterator<char>());
  const int fsize = image_str.size();
  auto temp = absl::bit_cast<const uint8_t*>(image_str.data());
  std::unique_ptr<uint8_t[]> original_image;
  int original_width, original_height, original_channels;
  tensorflow::jpeg::UncompressFlags flags;
  flags.dct_method = JDCT_ISLOW;
  flags.components = kNumChannels;
  original_image.reset(Uncompress(temp, fsize, flags, &original_width,
                                  &original_height, &original_channels,
                                  nullptr));
  if (!original_image) {
    ABSL_LOG(ERROR) << "Failed to decompress JPEG image: " << filename;
    return kTfLiteError;
  }
  image_data->width = original_width;
  image_data->height = original_height;
  int original_size = original_height * original_width * original_channels;
  image_data->data.clear();
  image_data->data.reserve(original_size);
  for (int i = 0; i < original_size; ++i) {
    image_data->data.push_back(static_cast<float>(original_image[i]));
  }
  return kTfLiteOk;
}

inline TfLiteStatus LoadImagePng(absl::string_view filename,
                                 ImageData* image_data) {
  std::ifstream t(std::string(filename).c_str(),
                  std::ios::in | std::ios::binary);
  if (!t.is_open()) {
    ABSL_LOG(ERROR) << "Failed to open file: " << filename;
    return kTfLiteError;
  }
  std::string image_str((std::istreambuf_iterator<char>(t)),
                        std::istreambuf_iterator<char>());

  tensorflow::png::DecodeContext context;
  if (!tensorflow::png::CommonInitDecode(image_str, 0, 8, &context)) {
    ABSL_LOG(ERROR) << "Failed to start decoding PNG image: " << filename;
    return kTfLiteError;
  }
  const int image_size = context.channels * context.width * context.height;
  std::vector<unsigned char> image_buffer(image_size);
  if (!tensorflow::png::CommonFinishDecode(
          absl::bit_cast<png_byte*>(image_buffer.data()),
          context.channels * context.width, &context)) {
    ABSL_LOG(ERROR) << "Failed to decode PNG image: " << filename;
    return kTfLiteError;
  }

  image_data->width = context.width;
  image_data->height = context.height;
  image_data->data.clear();
  image_data->data.reserve(image_size);
  for (int i = 0; i < image_size; ++i) {
    image_data->data.push_back(static_cast<float>(image_buffer[i]));
  }
  return kTfLiteOk;
}

inline TfLiteStatus Crop(ImageData* image_data,
                         const CroppingParams& crop_params) {
  int crop_height = 0;
  int crop_width = 0;
  int input_width = image_data->width;
  int input_height = image_data->height;
  if (crop_params.has_cropping_fraction()) {
    crop_height =
        static_cast<int>(round(crop_params.cropping_fraction() * input_height));
    crop_width =
        static_cast<int>(round(crop_params.cropping_fraction() * input_width));
  } else if (crop_params.has_target_size()) {
    crop_height = crop_params.target_size().height();
    crop_width = crop_params.target_size().width();
  }
  if (crop_params.has_cropping_fraction() && crop_params.square_cropping()) {
    crop_height = std::min(crop_height, crop_width);
    crop_width = crop_height;
  }
  if (crop_width <= 0 || crop_height <= 0 || crop_width > input_width ||
      crop_height > input_height) {
    ABSL_LOG(ERROR) << "Cropping size is invalid or larger than the image size";
    return kTfLiteError;
  }
  int start_w = static_cast<int>(round((input_width - crop_width) / 2.0));
  int start_h = static_cast<int>(round((input_height - crop_height) / 2.0));
  std::vector<float> cropped_image;
  cropped_image.reserve(crop_height * crop_width * kNumChannels);
  for (int in_h = start_h; in_h < start_h + crop_height; ++in_h) {
    for (int in_w = start_w; in_w < start_w + crop_width; ++in_w) {
      for (int c = 0; c < kNumChannels; ++c) {
        cropped_image.push_back(image_data->GetData(in_h, in_w, c));
      }
    }
  }
  image_data->height = crop_height;
  image_data->width = crop_width;
  image_data->data = std::move(cropped_image);
  return kTfLiteOk;
}

inline TfLiteStatus ResizeBilinear(ImageData* image_data,
                                   const ResizingParams& params) {
  tflite::ResizeBilinearParams resize_params;
  resize_params.align_corners = false;
  resize_params.half_pixel_centers = false;
  tflite::RuntimeShape input_shape({1, static_cast<int>(image_data->height),
                                    static_cast<int>(image_data->width),
                                    kNumChannels});
  int output_height = 0;
  int output_width = 0;
  if (params.aspect_preserving()) {
    float ratio_w =
        params.target_size().width() / static_cast<float>(image_data->width);
    float ratio_h =
        params.target_size().height() / static_cast<float>(image_data->height);
    if (ratio_w >= ratio_h) {
      output_width = params.target_size().width();
      output_height = static_cast<int>(round(image_data->height * ratio_w));
    } else {
      output_width = static_cast<int>(round(image_data->width * ratio_h));
      output_height = params.target_size().height();
    }
  } else {
    output_height = params.target_size().height();
    output_width = params.target_size().width();
  }
  tflite::RuntimeShape output_size_dims({1, 1, 1, 2});
  std::vector<int32_t> output_size_data = {output_height, output_width};
  tflite::RuntimeShape output_shape(
      {1, output_height, output_width, kNumChannels});
  if (output_width <= 0 || output_height <= 0 ||
      output_height > std::numeric_limits<int>::max() / output_width ||
      output_width * output_height >
          std::numeric_limits<int>::max() / kNumChannels) {
    ABSL_LOG(ERROR) << "Resizing output size is invalid or too large";
    return kTfLiteError;
  }
  int output_size = output_width * output_height * kNumChannels;
  std::vector<float> output_data(output_size, 0);
  tflite::reference_ops::ResizeBilinear(
      resize_params, input_shape, image_data->data.data(), output_size_dims,
      output_size_data.data(), output_shape, output_data.data());
  image_data->height = output_height;
  image_data->width = output_width;
  image_data->data = std::move(output_data);
  return kTfLiteOk;
}

inline TfLiteStatus Pad(ImageData* image_data, const PaddingParams& params) {
  int output_width = params.target_size().width();
  int output_height = params.target_size().height();
  if (output_width < static_cast<int>(image_data->width) ||
      output_height < static_cast<int>(image_data->height)) {
    ABSL_LOG(ERROR) << "Padding size is smaller than the image size";
    return kTfLiteError;
  }
  int pad_value = params.padding_value();
  tflite::PadParams pad_params{};
  pad_params.left_padding_count = 4;
  pad_params.left_padding[1] =
      static_cast<int>(round((output_height - image_data->height) / 2.0));
  pad_params.left_padding[2] =
      static_cast<int>(round((output_width - image_data->width) / 2.0));
  pad_params.right_padding_count = 4;
  pad_params.right_padding[1] =
      output_height - pad_params.left_padding[1] - image_data->height;
  pad_params.right_padding[2] =
      output_width - pad_params.left_padding[2] - image_data->width;
  tflite::RuntimeShape input_shape({1, static_cast<int>(image_data->height),
                                    static_cast<int>(image_data->width),
                                    kNumChannels});
  tflite::RuntimeShape output_shape(
      {1, output_height, output_width, kNumChannels});
  if (output_width <= 0 || output_height <= 0 ||
      output_height > std::numeric_limits<int>::max() / output_width ||
      output_width * output_height >
          std::numeric_limits<int>::max() / kNumChannels) {
    ABSL_LOG(ERROR) << "Padding output size is invalid or too large";
    return kTfLiteError;
  }
  int output_size = output_width * output_height * kNumChannels;
  std::vector<float> output_data(output_size, 0);
  tflite::reference_ops::Pad(pad_params, input_shape, image_data->data.data(),
                             &pad_value, output_shape, output_data.data());
  image_data->height = output_height;
  image_data->width = output_width;
  image_data->data = std::move(output_data);
  return kTfLiteOk;
}

inline TfLiteStatus Normalize(ImageData* image_data,
                              const NormalizationParams& params) {
  if (image_data->data.size() % kNumChannels != 0) {
    ABSL_LOG(ERROR) << "Image data size is not a multiple of " << kNumChannels;
    return kTfLiteError;
  }
  float scale = params.scale();
  float* data_end = image_data->data.data() + image_data->data.size();
  if (params.has_channelwise_mean()) {
    float mean = params.channelwise_mean();
    for (float* data = image_data->data.data(); data < data_end; ++data) {
      *data = (*data - mean) * scale;
    }
  } else {
    float r_mean = params.means().r_mean();
    float g_mean = params.means().g_mean();
    float b_mean = params.means().b_mean();
    for (float* data = image_data->data.data(); data < data_end;) {
      *data = (*data - r_mean) * scale;
      ++data;
      *data = (*data - g_mean) * scale;
      ++data;
      *data = (*data - b_mean) * scale;
      ++data;
    }
  }
  return kTfLiteOk;
}
}  // namespace

TfLiteStatus ImagePreprocessingStage::Init() {
  if (!config_.has_specification() ||
      !config_.specification().has_image_preprocessing_params()) {
    LOG(ERROR) << "No preprocessing params";
    return kTfLiteError;
  }
  const ImagePreprocessingParams& params =
      config_.specification().image_preprocessing_params();
  for (const ImagePreprocessingStepParams& param : params.steps()) {
    if (param.has_cropping_params()) {
      const CroppingParams& crop_params = param.cropping_params();
      if (!crop_params.has_cropping_fraction() &&
          !crop_params.has_target_size()) {
        ABSL_LOG(ERROR)
            << "Cropping params must have either cropping_fraction or "
               "target_size";
        return kTfLiteError;
      }
      if (crop_params.has_cropping_fraction() &&
          (crop_params.cropping_fraction() <= 0 ||
           crop_params.cropping_fraction() > 1.0)) {
        LOG(ERROR) << "Invalid cropping fraction";
        return kTfLiteError;
      }
      if (crop_params.has_target_size() &&
          (crop_params.target_size().width() <= 0 ||
           crop_params.target_size().height() <= 0)) {
        ABSL_LOG(ERROR) << "Invalid cropping target size";
        return kTfLiteError;
      }
    } else if (param.has_resizing_params()) {
      const ResizingParams& resizing_params = param.resizing_params();
      if (!resizing_params.has_target_size() ||
          resizing_params.target_size().width() <= 0 ||
          resizing_params.target_size().height() <= 0) {
        ABSL_LOG(ERROR) << "Invalid resizing target size";
        return kTfLiteError;
      }
    } else if (param.has_padding_params()) {
      const PaddingParams& padding_params = param.padding_params();
      if (!padding_params.has_target_size() ||
          padding_params.target_size().width() <= 0 ||
          padding_params.target_size().height() <= 0) {
        ABSL_LOG(ERROR) << "Invalid padding target size";
        return kTfLiteError;
      }
    }
  }
  output_type_ = static_cast<TfLiteType>(params.output_type());
  return kTfLiteOk;
}

TfLiteStatus ImagePreprocessingStage::Run() {
  if (!image_path_) {
    LOG(ERROR) << "Image path not set";
    return kTfLiteError;
  }

  ImageData image_data;
  const ImagePreprocessingParams& params =
      config_.specification().image_preprocessing_params();
  int64_t start_us = profiling::time::NowMicros();
  std::string image_ext;
  size_t dot_pos = image_path_->find_last_of('.');
  if (dot_pos != std::string::npos) {
    image_ext = image_path_->substr(dot_pos);
  }
  absl::AsciiStrToLower(&image_ext);
  bool is_raw_image = (image_ext == ".rgb8");
  if (is_raw_image) {
    if (LoadImageRaw(*image_path_, &image_data) != kTfLiteOk) {
      return kTfLiteError;
    }
  } else if (image_ext == ".jpg" || image_ext == ".jpeg") {
    if (LoadImageJpeg(*image_path_, &image_data) != kTfLiteOk) {
      return kTfLiteError;
    }
  } else if (image_ext == ".png") {
    if (LoadImagePng(*image_path_, &image_data) != kTfLiteOk) {
      return kTfLiteError;
    }
  } else {
    LOG(ERROR) << "Extension " << image_ext << " is not supported";
    return kTfLiteError;
  }

  int last_sizing_step_index = -1;
  for (int i = params.steps_size() - 1; i >= 0; --i) {
    const auto& param = params.steps(i);
    bool is_sizing_step_with_target = false;
    if (param.has_cropping_params() &&
        param.cropping_params().has_target_size()) {
      is_sizing_step_with_target = true;
    } else if (param.has_resizing_params() &&
               param.resizing_params().has_target_size()) {
      is_sizing_step_with_target = true;
    } else if (param.has_padding_params() &&
               param.padding_params().has_target_size()) {
      is_sizing_step_with_target = true;
    }
    if (is_sizing_step_with_target) {
      last_sizing_step_index = i;
      break;
    }
  }

  for (int i = 0; i < params.steps_size(); ++i) {
    const ImagePreprocessingStepParams& param = params.steps(i);
    if (param.has_cropping_params()) {
      if (is_raw_image) {
        LOG(WARNING) << "Image cropping will not be performed on raw images";
        if (param.cropping_params().has_target_size() &&
            i == last_sizing_step_index) {
          if (image_data.data.size() !=
              static_cast<size_t>(
                  param.cropping_params().target_size().width()) *
                  param.cropping_params().target_size().height() *
                  kNumChannels) {
            LOG(ERROR)
                << "Raw image size does not match the final expected size "
                   "from cropping params.";
            return kTfLiteError;
          }
        }
        continue;
      }
      TF_LITE_ENSURE_STATUS(Crop(&image_data, param.cropping_params()));
    } else if (param.has_resizing_params()) {
      if (is_raw_image) {
        LOG(WARNING) << "Image resizing will not be performed on raw images";
        if (param.resizing_params().has_target_size() &&
            i == last_sizing_step_index) {
          if (image_data.data.size() !=
              static_cast<size_t>(
                  param.resizing_params().target_size().width()) *
                  param.resizing_params().target_size().height() *
                  kNumChannels) {
            LOG(ERROR)
                << "Raw image size does not match the final expected size "
                   "from resizing params.";
            return kTfLiteError;
          }
        }
        continue;
      }
      TF_LITE_ENSURE_STATUS(
          ResizeBilinear(&image_data, param.resizing_params()));
    } else if (param.has_padding_params()) {
      if (is_raw_image) {
        LOG(WARNING) << "Image padding will not be performed on raw images";
        if (param.padding_params().has_target_size() &&
            i == last_sizing_step_index) {
          if (image_data.data.size() !=
              static_cast<size_t>(
                  param.padding_params().target_size().width()) *
                  param.padding_params().target_size().height() *
                  kNumChannels) {
            LOG(ERROR)
                << "Raw image size does not match the final expected size "
                   "from padding params.";
            return kTfLiteError;
          }
        }
        continue;
      }
      TF_LITE_ENSURE_STATUS(Pad(&image_data, param.padding_params()));
    } else if (param.has_normalization_params()) {
      TF_LITE_ENSURE_STATUS(
          Normalize(&image_data, param.normalization_params()));
    }
  }
  if (output_type_ == kTfLiteUInt8) {
    uint8_preprocessed_image_.clear();
    uint8_preprocessed_image_.resize(image_data.data.size() + kXnnExtraBytes);
    for (size_t i = 0; i < image_data.data.size(); ++i) {
      uint8_preprocessed_image_[i] = static_cast<uint8_t>(image_data.data[i]);
    }
  } else if (output_type_ == kTfLiteInt8) {
    int8_preprocessed_image_.clear();
    int8_preprocessed_image_.resize(image_data.data.size() + kXnnExtraBytes);
    for (size_t i = 0; i < image_data.data.size(); ++i) {
      int8_preprocessed_image_[i] = static_cast<int8_t>(image_data.data[i]);
    }
  } else if (output_type_ == kTfLiteFloat32) {
    float_preprocessed_image_ = std::move(image_data.data);
  }

  latency_stats_.UpdateStat(profiling::time::NowMicros() - start_us);
  return kTfLiteOk;
}

void* ImagePreprocessingStage::GetPreprocessedImageData() {
  if (latency_stats_.count() == 0) return nullptr;

  if (output_type_ == kTfLiteUInt8) {
    return uint8_preprocessed_image_.data();
  } else if (output_type_ == kTfLiteInt8) {
    return int8_preprocessed_image_.data();
  } else if (output_type_ == kTfLiteFloat32) {
    return float_preprocessed_image_.data();
  }
  return nullptr;
}

size_t ImagePreprocessingStage::GetPreprocessedImageBytes() {
  if (latency_stats_.count() == 0) return 0;

  if (output_type_ == kTfLiteUInt8) {
    return GetUnpaddedSize(uint8_preprocessed_image_.size()) * sizeof(uint8_t);
  } else if (output_type_ == kTfLiteInt8) {
    return GetUnpaddedSize(int8_preprocessed_image_.size()) * sizeof(int8_t);
  } else if (output_type_ == kTfLiteFloat32) {
    return float_preprocessed_image_.size() * sizeof(float);
  }
  return 0;
}

EvaluationStageMetrics ImagePreprocessingStage::LatestMetrics() {
  EvaluationStageMetrics metrics;
  auto* latency_metrics =
      metrics.mutable_process_metrics()->mutable_total_latency();
  latency_metrics->set_last_us(latency_stats_.newest());
  latency_metrics->set_max_us(latency_stats_.max());
  latency_metrics->set_min_us(latency_stats_.min());
  latency_metrics->set_sum_us(latency_stats_.sum());
  latency_metrics->set_avg_us(latency_stats_.avg());
  metrics.set_num_runs(static_cast<int>(latency_stats_.count()));
  return metrics;
}

}  // namespace evaluation
}  // namespace tflite
