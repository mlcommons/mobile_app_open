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
#ifndef TENSORFLOW_LITE_TOOLS_EVALUATION_STAGES_UTILS_IMAGE_METRICS_H_
#define TENSORFLOW_LITE_TOOLS_EVALUATION_STAGES_UTILS_IMAGE_METRICS_H_

#include <stdint.h>

#include <vector>

namespace tflite {
namespace evaluation {
namespace image {

struct Box2D {
  struct Interval {
    float min = 0;
    float max = 0;
    Interval(float x, float y) {
      min = x;
      max = y;
    }
    Interval() {}
  };

  Interval x;
  Interval y;
  static float Length(const Interval& a);
  static float Intersection(const Interval& a, const Interval& b);
  float Area() const;
  float Intersection(const Box2D& other) const;
  float Union(const Box2D& other) const;
  float IoU(const Box2D& other) const;
  float Overlap(const Box2D& other) const;
};

enum IgnoreType {
  kDontIgnore = 0,
  kIgnoreOneMatch = 1,
  kIgnoreAllMatches = 2,
};

struct Detection {
 public:
  bool difficult = false;
  int64_t imgid = 0;
  float score = 0;
  Box2D box;
  IgnoreType ignore = IgnoreType::kDontIgnore;

  Detection() {}
  Detection(bool d, int64_t id, float s, Box2D b)
      : difficult(d), imgid(id), score(s), box(b) {}
  Detection(bool d, int64_t id, float s, Box2D b, IgnoreType i)
      : difficult(d), imgid(id), score(s), box(b), ignore(i) {}
};

struct PR {
  float p = 0;
  float r = 0;
  PR(const float p_, const float r_) : p(p_), r(r_) {}
};

class AveragePrecision {
 public:
  struct Options {
    float iou_threshold = 0.5;
    int num_recall_points = 100;
  };
  AveragePrecision() : AveragePrecision(Options()) {}
  explicit AveragePrecision(const Options& opts) : opts_(opts) {}

  float FromPRCurve(const std::vector<PR>& pr,
                    std::vector<PR>* pr_out = nullptr);

  float FromBoxes(const std::vector<Detection>& groundtruth,
                  const std::vector<Detection>& prediction,
                  std::vector<PR>* pr_out = nullptr);

 private:
  Options opts_;
};

}  // namespace image
}  // namespace evaluation
}  // namespace tflite

#endif
