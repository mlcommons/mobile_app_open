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
#ifndef MOBILE_BACK_APPLE_COREAI_CPP_BACKEND_COREAI_COREAI_TRANSPOSE_H_
#define MOBILE_BACK_APPLE_COREAI_CPP_BACKEND_COREAI_COREAI_TRANSPOSE_H_

#include <cstddef>
#include <cstdint>
#include <cstring>
#include <vector>

#if defined(__ARM_NEON) || defined(__aarch64__)
#include <arm_neon.h>
#endif

namespace mlperf::mobile::coreai {

template <typename T>
void convert_nchw_to_nhwc(const T* src_nchw, T* dst_nhwc, int N, int C, int H,
                          int W) {
  if (!src_nchw || !dst_nhwc || N <= 0 || C <= 0 || H <= 0 || W <= 0) {
    return;
  }
  const size_t hw = static_cast<size_t>(H) * static_cast<size_t>(W);
  if (C == 3) {
    for (int n = 0; n < N; ++n) {
      const T* src_c0 = src_nchw + static_cast<size_t>(n) * 3 * hw;
      const T* src_c1 = src_c0 + hw;
      const T* src_c2 = src_c1 + hw;
      T* dst_n = dst_nhwc + static_cast<size_t>(n) * hw * 3;
      size_t p = 0;
#if defined(__ARM_NEON) || defined(__aarch64__)
      if constexpr (sizeof(T) == 1) {
        const uint8_t* p0 = reinterpret_cast<const uint8_t*>(src_c0);
        const uint8_t* p1 = reinterpret_cast<const uint8_t*>(src_c1);
        const uint8_t* p2 = reinterpret_cast<const uint8_t*>(src_c2);
        uint8_t* pd = reinterpret_cast<uint8_t*>(dst_n);
        for (; p + 16 <= hw; p += 16) {
          uint8x16x3_t rgb;
          rgb.val[0] = vld1q_u8(p0 + p);
          rgb.val[1] = vld1q_u8(p1 + p);
          rgb.val[2] = vld1q_u8(p2 + p);
          vst3q_u8(pd + 3 * p, rgb);
        }
      }
#endif
      for (; p < hw; ++p) {
        dst_n[3 * p + 0] = src_c0[p];
        dst_n[3 * p + 1] = src_c1[p];
        dst_n[3 * p + 2] = src_c2[p];
      }
    }
  } else {
    for (int n = 0; n < N; ++n) {
      const T* src_n =
          src_nchw + static_cast<size_t>(n) * static_cast<size_t>(C) * hw;
      T* dst_n =
          dst_nhwc + static_cast<size_t>(n) * hw * static_cast<size_t>(C);
      for (size_t p = 0; p < hw; ++p) {
        T* dst_p = dst_n + p * static_cast<size_t>(C);
        for (int c = 0; c < C; ++c) {
          dst_p[c] = src_n[static_cast<size_t>(c) * hw + p];
        }
      }
    }
  }
}

template <typename T>
void convert_nhwc_to_nchw(T* data_nhwc, int N, int H, int W, int C,
                          std::vector<uint8_t>& scratch) {
  if (!data_nhwc || N <= 0 || H <= 0 || W <= 0 || C <= 0) {
    return;
  }
  const size_t hw = static_cast<size_t>(H) * static_cast<size_t>(W);
  const size_t total_elems =
      static_cast<size_t>(N) * static_cast<size_t>(C) * hw;
  const size_t total_bytes = total_elems * sizeof(T);
  if (scratch.size() < total_bytes) {
    scratch.resize(total_bytes);
  }
  T* dst = reinterpret_cast<T*>(scratch.data());

  if (C == 3) {
    for (int n = 0; n < N; ++n) {
      const T* src_n = data_nhwc + static_cast<size_t>(n) * hw * 3;
      T* dst_c0 = dst + static_cast<size_t>(n) * 3 * hw;
      T* dst_c1 = dst_c0 + hw;
      T* dst_c2 = dst_c1 + hw;
      for (size_t p = 0; p < hw; ++p) {
        dst_c0[p] = src_n[3 * p + 0];
        dst_c1[p] = src_n[3 * p + 1];
        dst_c2[p] = src_n[3 * p + 2];
      }
    }
  } else {
    for (int n = 0; n < N; ++n) {
      const T* src_n = data_nhwc + static_cast<size_t>(n) * hw * C;
      T* dst_n = dst + static_cast<size_t>(n) * static_cast<size_t>(C) * hw;
      for (size_t p = 0; p < hw; ++p) {
        const T* src_p = src_n + p * static_cast<size_t>(C);
        for (int c = 0; c < C; ++c) {
          dst_n[static_cast<size_t>(c) * hw + p] = src_p[c];
        }
      }
    }
  }
  std::memcpy(data_nhwc, dst, total_bytes);
}

}  // namespace mlperf::mobile::coreai

#endif  // MOBILE_BACK_APPLE_COREAI_CPP_BACKEND_COREAI_COREAI_TRANSPOSE_H_
