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
#ifndef LITERT_ENV_H_
#define LITERT_ENV_H_

#include <sstream>
#include <string>
#include <vector>

#include "absl/log/log.h"
#include "litert/cc/litert_environment.h"
#include "litert/cc/litert_environment_options.h"
#include "litert/cc/litert_expected.h"

#if defined(__APPLE__)
#include "apple_support.h"
#endif

// Log the remaining process memory budget at a phase boundary. Only Apple
// enforces a per-process limit tight enough to matter here, so this is a no-op
// everywhere else and costs nothing.
#if defined(__APPLE__)
#define LITERT_LOG_MEM(stage) ::litert_apple::LogAvailableMemory(stage)
#else
#define LITERT_LOG_MEM(stage) ((void)0)
#endif

// Log a stream-style diagnostic. Same line on every platform; on Apple it also
// goes to os_log, which is the only sink a device-log artifact captures.
//
//   LITERT_LOG_NOTE("chose bucket " << seq << " for " << n << " tokens");
#if defined(__APPLE__)
#define LITERT_LOG_NOTE(stream_expr)                   \
  do {                                                 \
    std::ostringstream litert_note_stream;             \
    litert_note_stream << stream_expr;                 \
    ::litert_apple::LogNote(litert_note_stream.str()); \
  } while (0)
#else
#define LITERT_LOG_NOTE(stream_expr) LOG(INFO) << stream_expr
#endif

// Creates the LiteRT environment the compiled models are built in. Both
// pipelines share it so the platform-conditional setup stays in one place.
//
// On Apple the GPU (Metal) accelerator is dlopened from the runtime library
// directory and the CoreAI (ANE) dispatch plugin from the dispatch library
// directory; both have to be passed explicitly; see apple_support.h.
// Everywhere else LiteRT uses its default library search, so no options are
// needed.
inline litert::Expected<litert::Environment> CreateLiteRtEnvironment() {
#if defined(__APPLE__)
  std::vector<litert::EnvironmentOptions::Option> env_options;
  const std::string runtime_library_dir = GetAppleRuntimeLibraryDir();
  if (!runtime_library_dir.empty()) {
    env_options.push_back(
        {litert::EnvironmentOptions::Tag::kRuntimeLibraryDir,
         runtime_library_dir.c_str()});
  }
  const std::string dispatch_library_dir =
      IsAppleCoreAiSupported() ? GetAppleDispatchLibraryDir() : "";
  if (!dispatch_library_dir.empty()) {
    env_options.push_back(
        {litert::EnvironmentOptions::Tag::kDispatchLibraryDir,
         dispatch_library_dir.c_str()});
  }
  if (!env_options.empty()) {
    auto env = litert::Environment::Create(litert::EnvironmentOptions(
        litert::Span<const litert::EnvironmentOptions::Option>(
            env_options.data(), env_options.size())));
    if (env) return env;
    // The directories are only hints for the accelerator/dispatch loaders, so
    // never fail the backend over them: without them the compile falls back.
    LOG(WARNING) << "Environment::Create with Apple library dirs failed; "
                 << "retrying without them";
  }
#endif
  return litert::Environment::Create({});
}

#endif  // LITERT_ENV_H_
