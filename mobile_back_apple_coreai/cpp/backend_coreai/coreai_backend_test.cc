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
#include "mobile_back_apple_coreai/cpp/backend_coreai/coreai_nms.h"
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

template <typename T>
std::vector<T> ReferenceNchwToNhwc(const std::vector<T>& src, int N, int C,
                                   int H, int W) {
  std::vector<T> dst(src.size());
  for (int n = 0; n < N; ++n) {
    for (int h = 0; h < H; ++h) {
      for (int w = 0; w < W; ++w) {
        for (int c = 0; c < C; ++c) {
          dst[((n * H + h) * W + w) * C + c] =
              src[((n * C + c) * H + h) * W + w];
        }
      }
    }
  }
  return dst;
}

TEST(CoreAITransposeTest, NchwToNhwcInt8NeonAndTail) {
  for (int N : {1, 2}) {
    for (auto [H, W] : {std::pair{4, 4}, std::pair{3, 7}, std::pair{5, 11}}) {
      constexpr int C = 3;
      std::vector<int8_t> src(N * C * H * W);
      for (size_t i = 0; i < src.size(); ++i) {
        src[i] =
            static_cast<int8_t>((static_cast<int>(i * 13 + 5) % 256) - 128);
      }
      std::vector<int8_t> dst(src.size(), 0);
      convert_nchw_to_nhwc(src.data(), dst.data(), N, C, H, W);
      EXPECT_EQ(dst, ReferenceNchwToNhwc(src, N, C, H, W));
    }
  }
}

TEST(CoreAITransposeTest, NchwToNhwcUint8FloatAndGeneralC) {
  constexpr int N = 2;
  constexpr int H = 5;
  constexpr int W = 7;

  std::vector<uint8_t> u8_src(N * 3 * H * W);
  for (size_t i = 0; i < u8_src.size(); ++i) {
    u8_src[i] = static_cast<uint8_t>((i * 17 + 1) & 0xFF);
  }
  std::vector<uint8_t> u8_dst(u8_src.size(), 0);
  convert_nchw_to_nhwc(u8_src.data(), u8_dst.data(), N, 3, H, W);
  EXPECT_EQ(u8_dst, ReferenceNchwToNhwc(u8_src, N, 3, H, W));

  std::vector<float> f_src(N * 3 * H * W);
  for (size_t i = 0; i < f_src.size(); ++i) {
    f_src[i] = static_cast<float>(i) * 0.5f;
  }
  std::vector<float> f_dst(f_src.size(), 0.0f);
  convert_nchw_to_nhwc(f_src.data(), f_dst.data(), N, 3, H, W);
  EXPECT_EQ(f_dst, ReferenceNchwToNhwc(f_src, N, 3, H, W));

  std::vector<int8_t> c4_src(N * 4 * H * W);
  for (size_t i = 0; i < c4_src.size(); ++i) {
    c4_src[i] = static_cast<int8_t>((i % 127) - 64);
  }
  std::vector<int8_t> c4_dst(c4_src.size(), 0);
  convert_nchw_to_nhwc(c4_src.data(), c4_dst.data(), N, 4, H, W);
  EXPECT_EQ(c4_dst, ReferenceNchwToNhwc(c4_src, N, 4, H, W));
}

TEST(CoreAITransposeTest, NchwToNhwcHandlesNullAndZero) {
  std::vector<int8_t> src = {1, 2, 3};
  std::vector<int8_t> dst(3, 42);
  convert_nchw_to_nhwc<int8_t>(nullptr, dst.data(), 1, 3, 1, 1);
  convert_nchw_to_nhwc<int8_t>(src.data(), nullptr, 1, 3, 1, 1);
  convert_nchw_to_nhwc(src.data(), dst.data(), 0, 3, 1, 1);
  convert_nchw_to_nhwc(src.data(), dst.data(), 1, 0, 1, 1);
  convert_nchw_to_nhwc(src.data(), dst.data(), 1, 3, 0, 1);
  convert_nchw_to_nhwc(src.data(), dst.data(), 1, 3, 1, 0);
  EXPECT_EQ(dst, (std::vector<int8_t>{42, 42, 42}));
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

TEST(CoreAISsdNmsTest, ThresholdAndMaxScoresFastSkip) {
  // 3 anchors, 2 classes. Anchor 1 has score 0.8 but max_scores[1] < 0.3 so
  // fast-skip ignores it.
  const float boxes[] = {
      0.0f, 0.0f, 0.5f, 0.5f,  // anchor 0
      0.1f, 0.1f, 0.6f, 0.6f,  // anchor 1
      0.5f, 0.5f, 1.0f, 1.0f,  // anchor 2
  };
  const float scores[] = {
      0.2f, 0.7f,  // anchor 0: class 1 = 0.7
      0.8f, 0.1f,  // anchor 1: skipped by max_scores
      0.4f, 0.2f,  // anchor 2: class 0 = 0.4
  };
  const float max_scores[] = {0.7f, 0.1f, 0.4f};

  SsdNmsConfig cfg{0.3f, 0.6f, 4};
  std::vector<float> out_boxes(16, -1.0f), out_classes(4, -1.0f),
      out_scores(4, -1.0f);
  float out_count = -1.0f;

  run_ssd_nms(boxes, scores, max_scores, 3, 2, cfg, out_boxes.data(),
              out_classes.data(), out_scores.data(), &out_count);

  EXPECT_FLOAT_EQ(out_count, 2.0f);
  EXPECT_FLOAT_EQ(out_classes[0], 1.0f);
  EXPECT_FLOAT_EQ(out_scores[0], 0.7f);
  EXPECT_FLOAT_EQ(out_classes[1], 0.0f);
  EXPECT_FLOAT_EQ(out_scores[1], 0.4f);
  // Zero-padded tail.
  EXPECT_FLOAT_EQ(out_scores[2], 0.0f);
  EXPECT_FLOAT_EQ(out_boxes[8], 0.0f);
}

TEST(CoreAISsdNmsTest, SuppressesSameClassOnlyAndCapsMaxDetections) {
  // Anchors 0 and 1 overlap completely (IoU = 1.0). Anchor 2 overlaps
  // slightly (IoU = 0.0) and has a lower score.
  const float boxes[] = {
      0.0f, 0.0f, 1.0f, 1.0f,  // anchor 0
      0.0f, 0.0f, 1.0f, 1.0f,  // anchor 1
      0.0f, 0.0f, 0.2f, 0.2f,  // anchor 2
  };
  const float scores[] = {
      0.9f, 0.5f,  // anchor 0: class 0 = 0.9, class 1 = 0.5
      0.8f, 0.6f,  // anchor 1: class 0 suppressed, class 1 kept
      0.4f, 0.35f,
  };
  const float max_scores[] = {0.9f, 0.8f, 0.4f};

  SsdNmsConfig cfg{0.3f, 0.6f, 2};
  std::vector<float> out_boxes(8, 0.0f), out_classes(2, 0.0f),
      out_scores(2, 0.0f);
  float out_count = 0.0f;

  run_ssd_nms(boxes, scores, max_scores, 3, 2, cfg, out_boxes.data(),
              out_classes.data(), out_scores.data(), &out_count);

  ASSERT_FLOAT_EQ(out_count, 2.0f);
  EXPECT_FLOAT_EQ(out_classes[0], 0.0f);
  EXPECT_FLOAT_EQ(out_scores[0], 0.9f);
  EXPECT_FLOAT_EQ(out_classes[1], 1.0f);
  EXPECT_FLOAT_EQ(out_scores[1], 0.6f);
}

TEST(CoreAISsdNmsTest, EmptyAndInvalidGuards) {
  SsdNmsConfig cfg{0.5f, 0.6f, 3};
  std::vector<float> out_boxes(12, 1.0f), out_classes(3, 1.0f),
      out_scores(3, 1.0f);
  float out_count = 9.0f;

  // Null inputs zero outputs cleanly.
  run_ssd_nms(nullptr, nullptr, nullptr, 0, 0, cfg, out_boxes.data(),
              out_classes.data(), out_scores.data(), &out_count);
  EXPECT_FLOAT_EQ(out_count, 0.0f);
  EXPECT_FLOAT_EQ(out_scores[0], 0.0f);
  EXPECT_FLOAT_EQ(out_boxes[0], 0.0f);

  // Null outputs return safely without crashing.
  run_ssd_nms(nullptr, nullptr, nullptr, 0, 0, cfg, nullptr, nullptr, nullptr,
              nullptr);
}

}  // namespace
}  // namespace mlperf::mobile::coreai
