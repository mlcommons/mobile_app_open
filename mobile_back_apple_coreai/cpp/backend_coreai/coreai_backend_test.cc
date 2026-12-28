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
#include <cstdio>
#include <cstring>
#include <fstream>
#include <string>
#include <vector>

#include "flutter/cpp/c/backend_c.h"
#include "gtest/gtest.h"
#include "mobile_back_apple_coreai/cpp/backend_coreai/coreai_embeddings.h"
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

std::string WriteTempEmbeddingsFile(
    const std::string& name, const char magic[8], uint32_t version,
    uint32_t vocab_size, uint32_t word_dim, uint32_t num_segments,
    uint32_t hidden_dim, uint32_t seq_len, const int8_t trigram_order[3],
    float mask_add_scale, const std::vector<uint16_t>& word_emb,
    const std::vector<uint16_t>& seg_pos_cf) {
  const char* tmpdir = std::getenv("TEST_TMPDIR");
  std::string path =
      std::string(tmpdir && tmpdir[0] != '\0' ? tmpdir : "/tmp") + "/" + name;
  uint8_t header[kCpuEmbeddingsHeaderBytes];
  std::memset(header, 0, sizeof(header));
  std::memcpy(header, magic, 8);
  auto write_u32 = [&](size_t off, uint32_t v) {
    std::memcpy(header + off, &v, sizeof(v));
  };
  write_u32(8, version);
  write_u32(12, vocab_size);
  write_u32(16, word_dim);
  write_u32(20, num_segments);
  write_u32(24, hidden_dim);
  write_u32(28, seq_len);
  std::memcpy(header + 32, trigram_order, 3);
  std::memcpy(header + 36, &mask_add_scale, sizeof(mask_add_scale));

  std::ofstream ofs(path, std::ios::binary | std::ios::trunc);
  ofs.write(reinterpret_cast<const char*>(header), sizeof(header));
  if (!word_emb.empty()) {
    ofs.write(reinterpret_cast<const char*>(word_emb.data()),
              static_cast<std::streamsize>(word_emb.size() * sizeof(uint16_t)));
  }
  if (!seg_pos_cf.empty()) {
    ofs.write(
        reinterpret_cast<const char*>(seg_pos_cf.data()),
        static_cast<std::streamsize>(seg_pos_cf.size() * sizeof(uint16_t)));
  }
  return path;
}

TEST(CoreAIEmbeddingsTest, LoadsAndComputesTrigramSegPosAndMask) {
  constexpr uint32_t V = 4, D = 2, S = 2, H = 3, L = 4;
  // word_emb[v, d] encoded distinctly via integer fp16 bit patterns.
  std::vector<uint16_t> word_emb(V * D);
  for (uint32_t v = 0; v < V; ++v) {
    for (uint32_t d = 0; d < D; ++d) {
      word_emb[v * D + d] = static_cast<uint16_t>(100 + v * 10 + d);
    }
  }
  std::vector<uint16_t> seg_pos_cf(S * H * L);
  for (uint32_t s = 0; s < S; ++s) {
    for (uint32_t h = 0; h < H; ++h) {
      for (uint32_t t = 0; t < L; ++t) {
        seg_pos_cf[(s * H + h) * L + t] =
            static_cast<uint16_t>(1000 + s * 100 + h * 10 + t);
      }
    }
  }
  const int8_t order[3] = {1, 0, -1};  // [next, cur, prev]
  const std::string path =
      WriteTempEmbeddingsFile("valid_emb.bin", kCpuEmbeddingsMagic, 1, V, D, S,
                              H, L, order, -6.0f, word_emb, seg_pos_cf);

  CpuEmbeddingsTable table;
  std::string err;
  ASSERT_TRUE(table.LoadFromFile(path, &err)) << err;
  EXPECT_EQ(table.vocab_size, V);
  EXPECT_EQ(table.word_dim, D);
  EXPECT_EQ(table.num_segments, S);
  EXPECT_EQ(table.hidden_dim, H);
  EXPECT_EQ(table.seq_len, L);
  EXPECT_FLOAT_EQ(table.mask_add_scale, -6.0f);

  // Include out-of-range token IDs (-1, 99) which must clamp to 0.
  const int32_t input_ids[L] = {2, -1, 3, 99};
  const int32_t clamped_ids[L] = {2, 0, 3, 0};
  std::vector<uint16_t> trigram(3 * D * L, 0xFFFFu);
  table.BuildTrigramFp16(input_ids, trigram.data());
  for (uint32_t t = 0; t < L; ++t) {
    for (uint32_t d = 0; d < D; ++d) {
      // Band 0: next (t+1), zero at t == L-1.
      const uint16_t exp_next =
          (t + 1 < L) ? word_emb[clamped_ids[t + 1] * D + d] : 0;
      EXPECT_EQ(trigram[(0 * D + d) * L + t], exp_next);
      // Band 1: cur (t).
      EXPECT_EQ(trigram[(1 * D + d) * L + t], word_emb[clamped_ids[t] * D + d]);
      // Band 2: prev (t-1), zero at t == 0.
      const uint16_t exp_prev =
          (t > 0) ? word_emb[clamped_ids[t - 1] * D + d] : 0;
      EXPECT_EQ(trigram[(2 * D + d) * L + t], exp_prev);
    }
  }

  // Single-run segment_ids (fast path) with OOB segment clamped.
  const int32_t seg_single[L] = {5, 1, 1, 1};
  std::vector<uint16_t> seg_out(H * L, 0);
  table.BuildSegPosFp16(seg_single, seg_out.data());
  for (uint32_t h = 0; h < H; ++h) {
    for (uint32_t t = 0; t < L; ++t) {
      EXPECT_EQ(seg_out[h * L + t], seg_pos_cf[(1 * H + h) * L + t]);
    }
  }

  // Multi-run segment_ids with negative OOB clamped to 0.
  const int32_t seg_multi[L] = {-3, 0, 1, 0};
  table.BuildSegPosFp16(seg_multi, seg_out.data());
  const uint32_t exp_seg[L] = {0, 0, 1, 0};
  for (uint32_t h = 0; h < H; ++h) {
    for (uint32_t t = 0; t < L; ++t) {
      EXPECT_EQ(seg_out[h * L + t], seg_pos_cf[(exp_seg[t] * H + h) * L + t]);
    }
  }

  // Attention mask: 0, 1, and non-binary fallback.
  const int32_t mask[L] = {1, 0, 1, 2};
  uint16_t mul_out[L] = {}, add_out[L] = {};
  table.BuildAttnMaskFp16(mask, mul_out, add_out);
  EXPECT_EQ(mul_out[0], FloatToFp16Bits(1.0f));
  EXPECT_EQ(add_out[0], FloatToFp16Bits(0.0f));
  EXPECT_EQ(mul_out[1], FloatToFp16Bits(0.0f));
  EXPECT_EQ(add_out[1], FloatToFp16Bits(-6.0f));
  EXPECT_EQ(mul_out[2], FloatToFp16Bits(1.0f));
  EXPECT_EQ(add_out[2], FloatToFp16Bits(0.0f));
  EXPECT_EQ(mul_out[3], FloatToFp16Bits(2.0f));
  EXPECT_EQ(add_out[3], FloatToFp16Bits(6.0f));

  std::remove(path.c_str());
}

TEST(CoreAIEmbeddingsTest, RejectsMalformedFiles) {
  CpuEmbeddingsTable table;
  std::string err;
  EXPECT_FALSE(table.LoadFromFile("/nonexistent/cpu_embeddings.bin", &err));

  const int8_t valid_order[3] = {1, 0, -1};
  const int8_t bad_order[3] = {1, 0, 1};
  std::vector<uint16_t> w(2, 0), sp(2, 0);

  const std::string p_magic = WriteTempEmbeddingsFile(
      "bad_magic.bin", "BADMAGIC", 1, 2, 1, 1, 1, 2, valid_order, -6.0f, w, sp);
  EXPECT_FALSE(table.LoadFromFile(p_magic, &err));
  std::remove(p_magic.c_str());

  const std::string p_ver =
      WriteTempEmbeddingsFile("bad_ver.bin", kCpuEmbeddingsMagic, 2, 2, 1, 1, 1,
                              2, valid_order, -6.0f, w, sp);
  EXPECT_FALSE(table.LoadFromFile(p_ver, &err));
  std::remove(p_ver.c_str());

  const std::string p_order =
      WriteTempEmbeddingsFile("bad_order.bin", kCpuEmbeddingsMagic, 1, 2, 1, 1,
                              1, 2, bad_order, -6.0f, w, sp);
  EXPECT_FALSE(table.LoadFromFile(p_order, &err));
  std::remove(p_order.c_str());

  const std::string p_trunc =
      WriteTempEmbeddingsFile("bad_trunc.bin", kCpuEmbeddingsMagic, 1, 2, 1, 1,
                              1, 2, valid_order, -6.0f, w, {});
  EXPECT_FALSE(table.LoadFromFile(p_trunc, &err));
  std::remove(p_trunc.c_str());
}

}  // namespace
}  // namespace mlperf::mobile::coreai
