# Copyright 2026 The MLPerf Authors. All Rights Reserved.
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
##########################################################################

ifeq (${WITH_COREAI},1)
$(info WITH_COREAI=1)
  backend_coreai_ios_target=//mobile_back_apple_coreai/cpp/backend_coreai:libcoreaibackend
  backend_coreai_ios_zip=${BAZEL_LINKS_PREFIX}bin/mobile_back_apple_coreai/cpp/backend_coreai/libcoreaibackend.xcframework.zip
  backend_coreai_filename=libcoreaibackend
else
  # xcode will give you an error if a backend is specified in xcode config but the file is missing
  backend_coreai_ios_target=//mobile_back_tflite/cpp/backend_dummy/ios:libcoreaibackend
  backend_coreai_ios_zip=${BAZEL_LINKS_PREFIX}bin/mobile_back_tflite/cpp/backend_dummy/ios/libcoreaibackend.xcframework.zip
endif
