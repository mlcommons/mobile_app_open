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
#include <cstdint>
#include <cstring>
#include <string>
#include <vector>

#include "flutter/cpp/c/backend_c.h"
#include "gtest/gtest.h"
#include "mobile_back_apple_coreai/cpp/backend_coreai/coreai_transpose.h"

namespace mlperf::mobile::coreai {
namespace {

template <typename T>
std::vector<T> ReferenceNhwcToNchw(const std::vector<T>& src, int N, int H,
                                   int W, int C) {
  std::vector<T> dst(src.size());
  for (int n = 0; n < N; ++n) {
    for (int c = 0; c < C; ++c) {
      for (int h = 0; h < H; ++h) {
        for (int w = 0; w < W; ++w) {
          dst[((n * C + c) * H + h) * W + w] =
              src[((n * H + h) * W + w) * C + c];
        }
      }
    }
  }
  return dst;
}

TEST(CoreAITransposeTest, FloatRgbNonSquareBatches) {
  std::vector<uint8_t> scratch;
  for (int N : {1, 2}) {
    constexpr int H = 3;
    constexpr int W = 5;
    constexpr int C = 3;
    std::vector<float> data(N * H * W * C);
    for (size_t i = 0; i < data.size(); ++i) {
      data[i] = static_cast<float>(i) * 0.25f;
    }
    std::vector<float> expected = ReferenceNhwcToNchw(data, N, H, W, C);
    convert_nhwc_to_nchw(data.data(), N, H, W, C, scratch);
    EXPECT_EQ(data, expected);
  }
}

TEST(CoreAITransposeTest, Uint8RgbNonSquareBatches) {
  std::vector<uint8_t> scratch;
  for (int N : {1, 2}) {
    constexpr int H = 3;
    constexpr int W = 5;
    constexpr int C = 3;
    std::vector<uint8_t> data(N * H * W * C);
    for (size_t i = 0; i < data.size(); ++i) {
      data[i] = static_cast<uint8_t>((i * 7 + 3) & 0xFF);
    }
    std::vector<uint8_t> expected = ReferenceNhwcToNchw(data, N, H, W, C);
    convert_nhwc_to_nchw(data.data(), N, H, W, C, scratch);
    EXPECT_EQ(data, expected);
  }
}

TEST(CoreAITransposeTest, GeneralChannelCount) {
  std::vector<uint8_t> scratch;
  constexpr int N = 2;
  constexpr int H = 3;
  constexpr int W = 5;
  constexpr int C = 4;
  std::vector<float> data(N * H * W * C);
  for (size_t i = 0; i < data.size(); ++i) {
    data[i] = static_cast<float>(i);
  }
  std::vector<float> expected = ReferenceNhwcToNchw(data, N, H, W, C);
  convert_nhwc_to_nchw(data.data(), N, H, W, C, scratch);
  EXPECT_EQ(data, expected);
}

TEST(CoreAITransposeTest, ReusesScratchBufferCapacity) {
  std::vector<uint8_t> scratch;
  std::vector<float> large(2 * 6 * 5 * 3, 1.0f);
  convert_nhwc_to_nchw(large.data(), 2, 6, 5, 3, scratch);
  const size_t peak_cap = scratch.capacity();
  const uint8_t* peak_ptr = scratch.data();

  std::vector<float> small(1 * 2 * 3 * 3, 2.0f);
  convert_nhwc_to_nchw(small.data(), 1, 2, 3, 3, scratch);
  EXPECT_EQ(scratch.capacity(), peak_cap);
  EXPECT_EQ(scratch.data(), peak_ptr);

  std::vector<float> medium(1 * 4 * 5 * 3, 3.0f);
  convert_nhwc_to_nchw(medium.data(), 1, 4, 5, 3, scratch);
  EXPECT_EQ(scratch.capacity(), peak_cap);
  EXPECT_EQ(scratch.data(), peak_ptr);
}

TEST(CoreAITransposeTest, HandlesNullAndZeroDimensions) {
  std::vector<uint8_t> scratch;
  convert_nhwc_to_nchw<float>(nullptr, 1, 3, 3, 3, scratch);
  EXPECT_TRUE(scratch.empty());

  std::vector<float> data = {1.0f, 2.0f, 3.0f};
  convert_nhwc_to_nchw(data.data(), 0, 1, 1, 3, scratch);
  convert_nhwc_to_nchw(data.data(), 1, 0, 1, 3, scratch);
  convert_nhwc_to_nchw(data.data(), 1, 1, 0, 3, scratch);
  convert_nhwc_to_nchw(data.data(), 1, 1, 1, 0, scratch);
  EXPECT_TRUE(scratch.empty());
  EXPECT_EQ(data[0], 1.0f);
  EXPECT_EQ(data[1], 2.0f);
  EXPECT_EQ(data[2], 3.0f);
}

TEST(CoreAIBackendCApiTest, MatchesHardwareExposesFallbackCoexist) {
  const char* not_allowed = nullptr;
  const char* settings = nullptr;
  if (@available(iOS 27.0, macOS 27.0, *)) {
    EXPECT_TRUE(
        mlperf_backend_matches_hardware(&not_allowed, &settings, nullptr));
    EXPECT_EQ(not_allowed, nullptr);
    ASSERT_NE(settings, nullptr);
    EXPECT_NE(std::string(settings).find("FALLBACK_COEXIST"),
              std::string::npos);
  } else {
    EXPECT_FALSE(
        mlperf_backend_matches_hardware(&not_allowed, &settings, nullptr));
    EXPECT_NE(not_allowed, nullptr);
    EXPECT_EQ(settings, nullptr);
  }
}

TEST(CoreAIBackendCApiTest, DeleteNullIsSafe) {
  mlperf_backend_delete(nullptr);
}

TEST(CoreAIBackendCApiTest, CreateFailureDoesNotLeakBackendExistsFlag) {
  EXPECT_EQ(mlperf_backend_create(nullptr, nullptr, nullptr), nullptr);
  EXPECT_EQ(mlperf_backend_create("", nullptr, nullptr), nullptr);
  EXPECT_EQ(
      mlperf_backend_create("/nonexistent/model.aimodel", nullptr, nullptr),
      nullptr);
  // Repeating a failing call must still attempt model creation (and fail the
  // same way) rather than getting stuck behind backendExists = true.
  EXPECT_EQ(
      mlperf_backend_create("/nonexistent/model.aimodel", nullptr, nullptr),
      nullptr);
}

}  // namespace
}  // namespace mlperf::mobile::coreai
