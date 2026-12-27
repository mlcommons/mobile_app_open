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
#ifndef MOBILE_BACK_APPLE_COREAI_CPP_BACKEND_COREAI_COREAI_NMS_H_
#define MOBILE_BACK_APPLE_COREAI_CPP_BACKEND_COREAI_COREAI_NMS_H_

#include <algorithm>
#include <cstring>
#include <vector>

namespace mlperf::mobile::coreai {

struct SsdNmsConfig {
  float score_threshold = 0.3f;
  float iou_threshold = 0.6f;
  int max_detections = 10;
};

namespace detail {

inline float ComputeBoxIoU(const float* a, const float* b) {
  const float ay0 = a[0], ax0 = a[1], ay1 = a[2], ax1 = a[3];
  const float by0 = b[0], bx0 = b[1], by1 = b[2], bx1 = b[3];
  const float area_a = std::max(0.0f, ay1 - ay0) * std::max(0.0f, ax1 - ax0);
  const float area_b = std::max(0.0f, by1 - by0) * std::max(0.0f, bx1 - bx0);
  const float iy0 = std::max(ay0, by0);
  const float ix0 = std::max(ax0, bx0);
  const float iy1 = std::min(ay1, by1);
  const float ix1 = std::min(ax1, bx1);
  const float inter = std::max(0.0f, iy1 - iy0) * std::max(0.0f, ix1 - ix0);
  const float denom = area_a + area_b - inter;
  if (denom <= 0.0f) {
    return 0.0f;
  }
  return inter / denom;
}

}  // namespace detail

// Exact greedy per-class SSD NMS matching TFLite use_regular_nms=True.
// Inputs:
//   boxes:      [num_anchors, 4] as [ymin, xmin, ymax, xmax]
//   scores_fg:  [num_anchors, num_classes] foreground scores
//   max_scores: optional [num_anchors] precomputed row maxima for fast skipping
// Outputs (zero-padded up to cfg.max_detections):
//   out_boxes:   [cfg.max_detections, 4]
//   out_classes: [cfg.max_detections]
//   out_scores:  [cfg.max_detections]
//   out_count:   [1]
inline void run_ssd_nms(const float* boxes, const float* scores_fg,
                        const float* max_scores, int num_anchors,
                        int num_classes, const SsdNmsConfig& cfg,
                        float* out_boxes, float* out_classes, float* out_scores,
                        float* out_count) {
  if (!out_boxes || !out_classes || !out_scores || !out_count ||
      cfg.max_detections <= 0) {
    return;
  }
  std::memset(out_boxes, 0,
              static_cast<size_t>(cfg.max_detections) * 4 * sizeof(float));
  std::memset(out_classes, 0,
              static_cast<size_t>(cfg.max_detections) * sizeof(float));
  std::memset(out_scores, 0,
              static_cast<size_t>(cfg.max_detections) * sizeof(float));
  *out_count = 0.0f;

  if (!boxes || !scores_fg || num_anchors <= 0 || num_classes <= 0) {
    return;
  }

  struct Candidate {
    float score;
    int anchor;
    int class_id;
  };
  std::vector<Candidate> candidates;
  for (int a = 0; a < num_anchors; ++a) {
    if (max_scores && max_scores[a] < cfg.score_threshold) {
      continue;
    }
    const float* row =
        scores_fg + static_cast<size_t>(a) * static_cast<size_t>(num_classes);
    for (int c = 0; c < num_classes; ++c) {
      const float s = row[c];
      if (s >= cfg.score_threshold) {
        candidates.push_back({s, a, c});
      }
    }
  }

  if (candidates.empty()) {
    return;
  }

  std::sort(candidates.begin(), candidates.end(),
            [](const Candidate& lhs, const Candidate& rhs) {
              if (lhs.score != rhs.score) return lhs.score > rhs.score;
              if (lhs.anchor != rhs.anchor) return lhs.anchor < rhs.anchor;
              return lhs.class_id < rhs.class_id;
            });

  std::vector<Candidate> selected;
  selected.reserve(static_cast<size_t>(cfg.max_detections));
  for (const Candidate& cand : candidates) {
    const float* cand_box = boxes + static_cast<size_t>(cand.anchor) * 4;
    bool suppressed = false;
    for (const Candidate& kept : selected) {
      if (kept.class_id != cand.class_id) {
        continue;
      }
      const float* kept_box = boxes + static_cast<size_t>(kept.anchor) * 4;
      if (detail::ComputeBoxIoU(cand_box, kept_box) > cfg.iou_threshold) {
        suppressed = true;
        break;
      }
    }
    if (suppressed) {
      continue;
    }
    const size_t idx = selected.size();
    std::memcpy(out_boxes + idx * 4, cand_box, 4 * sizeof(float));
    out_classes[idx] = static_cast<float>(cand.class_id);
    out_scores[idx] = cand.score;
    selected.push_back(cand);
    if (static_cast<int>(selected.size()) >= cfg.max_detections) {
      break;
    }
  }
  *out_count = static_cast<float>(selected.size());
}

}  // namespace mlperf::mobile::coreai

#endif  // MOBILE_BACK_APPLE_COREAI_CPP_BACKEND_COREAI_COREAI_NMS_H_
