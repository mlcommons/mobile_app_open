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
#ifndef MOBILE_BACK_APPLE_COREAI_CPP_BACKEND_COREAI_COREAI_EMBEDDINGS_H_
#define MOBILE_BACK_APPLE_COREAI_CPP_BACKEND_COREAI_COREAI_EMBEDDINGS_H_

#include <algorithm>
#include <cstdint>
#include <cstring>
#include <fstream>
#include <limits>
#include <string>
#include <vector>

namespace mlperf::mobile::coreai {

inline constexpr const char* kCpuEmbeddingsFilename = "cpu_embeddings.bin";
inline constexpr char kCpuEmbeddingsMagic[8] = {'C', 'A', 'E', 'M',
                                                'B', '0', '0', '1'};
inline constexpr uint32_t kCpuEmbeddingsVersion = 1;
inline constexpr size_t kCpuEmbeddingsHeaderBytes = 64;

inline uint16_t FloatToFp16Bits(float v) {
#if defined(__FLT16_MANT_DIG__)
  __fp16 h = static_cast<__fp16>(v);
  uint16_t bits = 0;
  std::memcpy(&bits, &h, sizeof(bits));
  return bits;
#else
  uint32_t f = 0;
  std::memcpy(&f, &v, sizeof(f));
  const uint32_t sign = (f >> 16) & 0x8000u;
  int32_t exp = static_cast<int32_t>((f >> 23) & 0xFFu) - 127 + 15;
  uint32_t mant = f & 0x007FFFFFu;
  if (exp <= 0) {
    if (exp < -10) return static_cast<uint16_t>(sign);
    mant |= 0x00800000u;
    const uint32_t shift = static_cast<uint32_t>(14 - exp);
    const uint32_t round_bit = 1u << (shift - 1);
    mant = (mant + round_bit) >> shift;
    return static_cast<uint16_t>(sign | mant);
  }
  if (exp >= 31) {
    if (((f >> 23) & 0xFFu) == 0xFFu && mant != 0) {
      return static_cast<uint16_t>(sign | 0x7E00u);
    }
    return static_cast<uint16_t>(sign | 0x7C00u);
  }
  const uint32_t round_mant = mant + 0x00001000u;
  if (round_mant & 0x00800000u) {
    exp += 1;
    if (exp >= 31) return static_cast<uint16_t>(sign | 0x7C00u);
    return static_cast<uint16_t>(sign | (static_cast<uint32_t>(exp) << 10));
  }
  return static_cast<uint16_t>(sign | (static_cast<uint32_t>(exp) << 10) |
                               (round_mant >> 13));
#endif
}

struct CpuEmbeddingsTable {
  uint32_t vocab_size = 0;
  uint32_t word_dim = 0;
  uint32_t num_segments = 0;
  uint32_t hidden_dim = 0;
  uint32_t seq_len = 0;
  int8_t trigram_order[3] = {1, 0, -1};
  float mask_add_scale = -6.0f;
  uint16_t mask_add_scale_fp16 = 0;
  std::vector<uint16_t> word_emb;    // [vocab_size, word_dim] fp16
  std::vector<uint16_t> seg_pos_cf;  // [num_segments, hidden_dim, seq_len] fp16

  bool LoadFromFile(const std::string& path, std::string* error = nullptr) {
    auto fail = [&](const std::string& msg) {
      if (error) *error = msg;
      return false;
    };

    std::ifstream ifs(path, std::ios::binary | std::ios::ate);
    if (!ifs.good()) {
      return fail("Failed to open CPU embeddings file: " + path);
    }
    const std::streamoff file_size_off = ifs.tellg();
    if (file_size_off <
        static_cast<std::streamoff>(kCpuEmbeddingsHeaderBytes)) {
      return fail("CPU embeddings file too small: " + path);
    }
    const uint64_t file_size = static_cast<uint64_t>(file_size_off);
    ifs.seekg(0, std::ios::beg);

    uint8_t header[kCpuEmbeddingsHeaderBytes];
    if (!ifs.read(reinterpret_cast<char*>(header), sizeof(header))) {
      return fail("Failed to read CPU embeddings header: " + path);
    }
    if (std::memcmp(header, kCpuEmbeddingsMagic, sizeof(kCpuEmbeddingsMagic)) !=
        0) {
      return fail("Invalid CPU embeddings magic in: " + path);
    }

    auto read_u32 = [&](size_t off) -> uint32_t {
      uint32_t val = 0;
      std::memcpy(&val, header + off, sizeof(val));
      return val;
    };

    const uint32_t version = read_u32(8);
    if (version != kCpuEmbeddingsVersion) {
      return fail("Unsupported CPU embeddings version: " +
                  std::to_string(version));
    }

    const uint32_t v = read_u32(12);
    const uint32_t d = read_u32(16);
    const uint32_t s = read_u32(20);
    const uint32_t h = read_u32(24);
    const uint32_t l = read_u32(28);
    if (v == 0 || d == 0 || s == 0 || h == 0 || l == 0) {
      return fail("CPU embeddings dimensions must all be non-zero");
    }

    int8_t order[3];
    std::memcpy(order, header + 32, sizeof(order));
    bool seen_prev = false, seen_cur = false, seen_next = false;
    for (int i = 0; i < 3; ++i) {
      if (order[i] == -1) {
        seen_prev = true;
      } else if (order[i] == 0) {
        seen_cur = true;
      } else if (order[i] == 1) {
        seen_next = true;
      } else {
        return fail("Invalid trigram_order value in CPU embeddings header");
      }
    }
    if (!(seen_prev && seen_cur && seen_next)) {
      return fail("trigram_order must be a permutation of {-1, 0, +1}");
    }

    float scale = 0.0f;
    std::memcpy(&scale, header + 36, sizeof(scale));

    auto mul_overflow = [](uint64_t a, uint64_t b, uint64_t* out) -> bool {
      if (a != 0 && b > std::numeric_limits<uint64_t>::max() / a) return true;
      *out = a * b;
      return false;
    };
    uint64_t word_elems = 0;
    uint64_t seg_pos_elems = 0;
    uint64_t seg_h = 0;
    uint64_t total_elems = 0;
    uint64_t payload_bytes = 0;
    if (mul_overflow(v, d, &word_elems) || mul_overflow(s, h, &seg_h) ||
        mul_overflow(seg_h, l, &seg_pos_elems) ||
        word_elems > std::numeric_limits<uint64_t>::max() - seg_pos_elems) {
      return fail("CPU embeddings size overflow");
    }
    total_elems = word_elems + seg_pos_elems;
    if (mul_overflow(total_elems, sizeof(uint16_t), &payload_bytes) ||
        payload_bytes >
            std::numeric_limits<uint64_t>::max() - kCpuEmbeddingsHeaderBytes) {
      return fail("CPU embeddings byte size overflow");
    }
    const uint64_t expected_size = kCpuEmbeddingsHeaderBytes + payload_bytes;
    if (file_size != expected_size) {
      return fail("CPU embeddings file size mismatch: got " +
                  std::to_string(file_size) + ", expected " +
                  std::to_string(expected_size));
    }

    std::vector<uint16_t> loaded_word(static_cast<size_t>(word_elems));
    std::vector<uint16_t> loaded_seg_pos(static_cast<size_t>(seg_pos_elems));
    if (!ifs.read(
            reinterpret_cast<char*>(loaded_word.data()),
            static_cast<std::streamsize>(word_elems * sizeof(uint16_t))) ||
        !ifs.read(
            reinterpret_cast<char*>(loaded_seg_pos.data()),
            static_cast<std::streamsize>(seg_pos_elems * sizeof(uint16_t)))) {
      return fail("Failed to read CPU embeddings payload: " + path);
    }

    vocab_size = v;
    word_dim = d;
    num_segments = s;
    hidden_dim = h;
    seq_len = l;
    std::memcpy(trigram_order, order, sizeof(order));
    mask_add_scale = scale;
    mask_add_scale_fp16 = FloatToFp16Bits(scale);
    word_emb = std::move(loaded_word);
    seg_pos_cf = std::move(loaded_seg_pos);
    return true;
  }

  void BuildTrigramFp16(const int32_t* input_ids, uint16_t* out_cf) const {
    if (!input_ids || !out_cf || seq_len == 0 || word_dim == 0 ||
        vocab_size == 0) {
      return;
    }
    const size_t l = static_cast<size_t>(seq_len);
    const size_t d = static_cast<size_t>(word_dim);
    const size_t band_elems = d * l;

    int cur_band = 0;
    for (int b = 0; b < 3; ++b) {
      if (trigram_order[b] == 0) {
        cur_band = b;
        break;
      }
    }
    uint16_t* cur_ptr = out_cf + static_cast<size_t>(cur_band) * band_elems;

    // 8x8 tiled gather + transpose from [V, D] into [D, L].
    const int32_t max_id = static_cast<int32_t>(vocab_size) - 1;
    const uint16_t* w_base = word_emb.data();
    size_t t = 0;
    for (; t + 8 <= l; t += 8) {
      const uint16_t* rows[8];
      for (size_t dt = 0; dt < 8; ++dt) {
        int32_t id = input_ids[t + dt];
        if (id < 0 || id > max_id) id = 0;
        rows[dt] = w_base + static_cast<size_t>(id) * d;
      }
      size_t c = 0;
      for (; c + 8 <= d; c += 8) {
        for (size_t dc = 0; dc < 8; ++dc) {
          uint16_t* dst = cur_ptr + (c + dc) * l + t;
          dst[0] = rows[0][c + dc];
          dst[1] = rows[1][c + dc];
          dst[2] = rows[2][c + dc];
          dst[3] = rows[3][c + dc];
          dst[4] = rows[4][c + dc];
          dst[5] = rows[5][c + dc];
          dst[6] = rows[6][c + dc];
          dst[7] = rows[7][c + dc];
        }
      }
      for (; c < d; ++c) {
        uint16_t* dst = cur_ptr + c * l + t;
        for (size_t dt = 0; dt < 8; ++dt) {
          dst[dt] = rows[dt][c];
        }
      }
    }
    for (; t < l; ++t) {
      int32_t id = input_ids[t];
      if (id < 0 || id > max_id) id = 0;
      const uint16_t* row = w_base + static_cast<size_t>(id) * d;
      for (size_t c = 0; c < d; ++c) {
        cur_ptr[c * l + t] = row[c];
      }
    }

    for (int b = 0; b < 3; ++b) {
      if (b == cur_band) continue;
      uint16_t* band_ptr = out_cf + static_cast<size_t>(b) * band_elems;
      if (trigram_order[b] == 1) {
        for (size_t c = 0; c < d; ++c) {
          uint16_t* dst = band_ptr + c * l;
          const uint16_t* src = cur_ptr + c * l;
          if (l > 1) {
            std::memcpy(dst, src + 1, (l - 1) * sizeof(uint16_t));
          }
          dst[l - 1] = 0;
        }
      } else {
        for (size_t c = 0; c < d; ++c) {
          uint16_t* dst = band_ptr + c * l;
          const uint16_t* src = cur_ptr + c * l;
          dst[0] = 0;
          if (l > 1) {
            std::memcpy(dst + 1, src, (l - 1) * sizeof(uint16_t));
          }
        }
      }
    }
  }

  void BuildSegPosFp16(const int32_t* segment_ids, uint16_t* out_cf) const {
    if (!segment_ids || !out_cf || seq_len == 0 || hidden_dim == 0 ||
        num_segments == 0) {
      return;
    }
    const size_t l = static_cast<size_t>(seq_len);
    const size_t h = static_cast<size_t>(hidden_dim);
    const int32_t max_seg = static_cast<int32_t>(num_segments) - 1;
    auto clamp_seg = [&](int32_t s) -> size_t {
      return static_cast<size_t>(std::clamp(s, 0, max_seg));
    };

    struct Run {
      size_t start;
      size_t len;
      size_t seg;
    };
    Run stack_runs[16];
    std::vector<Run> heap_runs;
    Run* runs = stack_runs;
    size_t num_runs = 0;

    size_t cur_seg = clamp_seg(segment_ids[0]);
    size_t run_start = 0;
    auto push_run = [&](size_t start, size_t len, size_t seg) {
      if (runs == stack_runs && num_runs == 16) {
        heap_runs.assign(stack_runs, stack_runs + num_runs);
        heap_runs.push_back({start, len, seg});
        runs = heap_runs.data();
        ++num_runs;
      } else if (runs == stack_runs) {
        stack_runs[num_runs++] = {start, len, seg};
      } else {
        heap_runs.push_back({start, len, seg});
        runs = heap_runs.data();
        ++num_runs;
      }
    };
    for (size_t t = 1; t < l; ++t) {
      const size_t seg = clamp_seg(segment_ids[t]);
      if (seg != cur_seg) {
        push_run(run_start, t - run_start, cur_seg);
        run_start = t;
        cur_seg = seg;
      }
    }
    push_run(run_start, l - run_start, cur_seg);

    const uint16_t* tbl = seg_pos_cf.data();
    const size_t seg_stride = h * l;
    if (num_runs == 1) {
      std::memcpy(out_cf, tbl + runs[0].seg * seg_stride,
                  seg_stride * sizeof(uint16_t));
      return;
    }
    for (size_t ch = 0; ch < h; ++ch) {
      uint16_t* dst_row = out_cf + ch * l;
      for (size_t r = 0; r < num_runs; ++r) {
        const Run& run = runs[r];
        const uint16_t* src = tbl + run.seg * seg_stride + ch * l + run.start;
        std::memcpy(dst_row + run.start, src, run.len * sizeof(uint16_t));
      }
    }
  }

  void BuildAttnMaskFp16(const int32_t* input_mask, uint16_t* out_mul,
                         uint16_t* out_add) const {
    if (!input_mask || !out_mul || !out_add) return;
    const size_t l = static_cast<size_t>(seq_len);
    for (size_t t = 0; t < l; ++t) {
      const int32_t m = input_mask[t];
      if (m == 0) {
        out_mul[t] = 0x0000u;
        out_add[t] = mask_add_scale_fp16;
      } else if (m == 1) {
        out_mul[t] = 0x3C00u;
        out_add[t] = 0x0000u;
      } else {
        const float mf = static_cast<float>(m);
        out_mul[t] = FloatToFp16Bits(mf);
        out_add[t] = FloatToFp16Bits((1.0f - mf) * mask_add_scale);
      }
    }
  }
};

}  // namespace mlperf::mobile::coreai

#endif  // MOBILE_BACK_APPLE_COREAI_CPP_BACKEND_COREAI_COREAI_EMBEDDINGS_H_
