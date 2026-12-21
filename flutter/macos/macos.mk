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

# macOS desktop target.
#
# Unlike iOS there is no xcframework: the app dlopens the bridge and backends
# from its Contents/MacOS directory (libPathFromName in backend/bridge/handle.dart).
# `make flutter/macos/libs` builds them as plain dylibs and stages them into
# flutter/macos/libs/, and Xcode's "Copy Backend Dylibs" phase copies them into
# Contents/MacOS/ for Debug, Profile, and Release builds.

backend_bridge_macos_target=//flutter/cpp/flutter:libbackendbridge.dylib
backend_bridge_macos_file=${BAZEL_LINKS_PREFIX}bin/flutter/cpp/flutter/libbackendbridge.dylib

flutter_macos_libs_dir=flutter/macos/libs
flutter_macos_build_dir=flutter/build/macos/Build/Products
flutter_macos_app_dir=${flutter_macos_build_dir}/Release/mlperfbench.app

.PHONY: flutter/macos
flutter/macos: flutter/macos/libs flutter/prepare flutter/macos/app

.PHONY: flutter/macos/libs
flutter/macos/libs:
	bazel ${BAZEL_OUTPUT_ROOT_ARG} build ${BAZEL_CACHE_ARG} ${bazel_links_arg} \
		--config=macos \
		${backend_bridge_macos_target} \
		${backend_tflite_macos_target} \
		${backend_coreml_macos_target}
	rm -rf ${flutter_macos_libs_dir}
	mkdir -p ${flutter_macos_libs_dir}
	cp -f \
		${backend_bridge_macos_file} \
		${backend_tflite_macos_files} \
		${backend_coreml_macos_files} \
		${flutter_macos_libs_dir}/
	chmod 755 ${flutter_macos_libs_dir}/*.dylib

.PHONY: flutter/macos/app
flutter/macos/app:
	cd flutter && flutter --no-version-check build macos \
		${flutter_official_build_arg}

.PHONY: flutter/macos/run
flutter/macos/run: flutter/macos
	open ${flutter_macos_app_dir}
