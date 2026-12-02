// Copyright 2026 The MLPerf Authors. All Rights Reserved.
//
// Licensed under the Apache License, Version 2.0 (the "License");
// you may not use this file except in compliance with the License.
// You may obtain a copy of the License at
//
//     http://www.apache.org/licenses/LICENSE-2.0
//
// Unless required by applicable law or agreed to in writing, software
// distributed under the License is distributed on an "AS IS" BASIS,
// WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
// See the License for the specific language governing permissions and
// limitations under the License.
// ==============================================================================

import CoreML
import Foundation
import XCTest
import mobile_back_apple_cpp_backend_coreml_coreml_util

final class CoreMLLlmTests: XCTestCase {

  func testCausalMaskPrefillAndChunkedPrefill() throws {
    guard #available(macOS 15.0, iOS 18.0, *) else {
      throw XCTSkip("Requires macOS 15+ / iOS 18+")
    }

    let ctx = CoreMLLlm.contextLength
    let mask1 = try MLMultiArray(shape: [1, 1, 6, ctx] as [NSNumber], dataType: .float16)
    try CoreMLLlm.fillCausalMask(mask1, validCount: 4, past: 0)
    let rowStride1 = mask1.strides[2].intValue
    let ptr1 = mask1.dataPointer.assumingMemoryBound(to: UInt16.self)
    for r in 0..<4 {
      for c in 0..<8 {
        let expected: UInt16 = c <= r ? 0 : CoreMLLlm.maskedValue
        XCTAssertEqual(ptr1[r * rowStride1 + c], expected, "Mismatch at (\(r), \(c))")
      }
      XCTAssertEqual(ptr1[r * rowStride1 + ctx - 1], CoreMLLlm.maskedValue)
    }
    for r in 4..<6 {
      XCTAssertEqual(ptr1[r * rowStride1], 0)
      XCTAssertEqual(ptr1[r * rowStride1 + 1], CoreMLLlm.maskedValue)
      XCTAssertEqual(ptr1[r * rowStride1 + ctx - 1], CoreMLLlm.maskedValue)
    }

    let mask2 = try MLMultiArray(shape: [1, 1, 2, ctx] as [NSNumber], dataType: .float16)
    try CoreMLLlm.fillCausalMask(mask2, validCount: 2, past: 3)
    let rowStride2 = mask2.strides[2].intValue
    let ptr2 = mask2.dataPointer.assumingMemoryBound(to: UInt16.self)
    for r in 0..<2 {
      for c in 0..<7 {
        let expected: UInt16 = c <= (3 + r) ? 0 : CoreMLLlm.maskedValue
        XCTAssertEqual(ptr2[r * rowStride2 + c], expected, "Chunk mismatch at (\(r), \(c))")
      }
    }

    // Explicit-KV mask: [1, 1, 4, ctx + 4] with past=3, validCount=2.
    let rows = 4
    let cols = ctx + rows
    let kvMask = try MLMultiArray(shape: [1, 1, rows, cols] as [NSNumber], dataType: .float16)
    try CoreMLLlm.fillCausalMask(kvMask, validCount: 2, past: 3)
    let kvStride = kvMask.strides[2].intValue
    let kvPtr = kvMask.dataPointer.assumingMemoryBound(to: UInt16.self)
    for r in 0..<2 {
      for c in 0..<3 { XCTAssertEqual(kvPtr[r * kvStride + c], 0) }
      XCTAssertEqual(kvPtr[r * kvStride + 3], CoreMLLlm.maskedValue)
      XCTAssertEqual(kvPtr[r * kvStride + ctx - 1], CoreMLLlm.maskedValue)
      for c in 0..<rows {
        let expected: UInt16 = c <= r ? 0 : CoreMLLlm.maskedValue
        XCTAssertEqual(kvPtr[r * kvStride + ctx + c], expected)
      }
    }
    for r in 2..<rows {
      XCTAssertEqual(kvPtr[r * kvStride], CoreMLLlm.maskedValue)
      XCTAssertEqual(kvPtr[r * kvStride + ctx], CoreMLLlm.maskedValue)
    }

    let src = try MLMultiArray(shape: [16, 8, 4, 64] as [NSNumber], dataType: .float16)
    let dst = try MLMultiArray(shape: [16, 8, ctx, 64] as [NSNumber], dataType: .float16)
    let srcPtr = src.dataPointer.assumingMemoryBound(to: UInt16.self)
    let dstPtr = dst.dataPointer.assumingMemoryBound(to: UInt16.self)
    memset(dstPtr, 0, dst.count * MemoryLayout<UInt16>.size)
    srcPtr[
      15 * src.strides[0].intValue + 7 * src.strides[1].intValue + 1 * src.strides[2].intValue + 5] =
      0x3C00
    try CoreMLLlm.copyKvSlice(src, into: dst, past: 10, count: 2)
    let dstIdx =
      15 * dst.strides[0].intValue + 7 * dst.strides[1].intValue + 11 * dst.strides[2].intValue + 5
    XCTAssertEqual(dstPtr[dstIdx], 0x3C00)
  }

  func testCausalMaskDecodeSingleToken() throws {
    guard #available(macOS 15.0, iOS 18.0, *) else {
      throw XCTSkip("Requires macOS 15+ / iOS 18+")
    }

    let ctx = CoreMLLlm.contextLength
    let mask = try MLMultiArray(shape: [1, 1, 1, ctx] as [NSNumber], dataType: .float16)
    try CoreMLLlm.fillCausalMask(mask, validCount: 1, past: 10)
    let ptr = mask.dataPointer.assumingMemoryBound(to: UInt16.self)
    for c in 0..<11 {
      XCTAssertEqual(ptr[c], 0, "Expected visible position at \(c)")
    }
    XCTAssertEqual(ptr[11], CoreMLLlm.maskedValue)
    XCTAssertEqual(ptr[ctx - 1], CoreMLLlm.maskedValue)
  }

  func testArgmaxFloat16AndFloat32() throws {
    guard #available(macOS 15.0, iOS 18.0, *) else {
      throw XCTSkip("Requires macOS 15+ / iOS 18+")
    }

    // Float32: negative values, -infinity, and max at first/middle/last index.
    for targetIndex in [0, 3, 7] {
      let arr = try MLMultiArray(shape: [1, 1, 8] as [NSNumber], dataType: .float32)
      let ptr = arr.dataPointer.assumingMemoryBound(to: Float.self)
      for i in 0..<8 {
        ptr[i] = i == 1 ? -Float.infinity : -Float(10 + i)
      }
      ptr[targetIndex] = -1.5
      XCTAssertEqual(CoreMLLlm.argmax(arr), Int32(targetIndex))
    }

    // Float16: Llama 3.2 vocab-sized tensor (128,256) with max at first/middle/last index.
    let vocabSize = 128_256
    #if arch(arm64)
      for targetIndex in [0, 65_432, vocabSize - 1] {
        let arr = try MLMultiArray(
          shape: [1, 1, vocabSize] as [NSNumber], dataType: .float16)
        let ptr = arr.dataPointer.assumingMemoryBound(to: Float16.self)
        for i in 0..<vocabSize {
          ptr[i] = Float16(-50.0)
        }
        ptr[123] = -Float16.infinity
        ptr[targetIndex] = Float16(-0.25)
        XCTAssertEqual(CoreMLLlm.argmax(arr), Int32(targetIndex))
      }
    #endif
  }

  func testOutputTokenLimitAndStopTokens() throws {
    guard #available(macOS 15.0, iOS 18.0, *) else {
      throw XCTSkip("Requires macOS 15+ / iOS 18+")
    }

    XCTAssertEqual(CoreMLLlm.maxPromptChunk, 1024)
    XCTAssertEqual(CoreMLLlm.outputTokenLimit(promptCount: 2048, maxNewTokens: 1024), 1024)
    XCTAssertEqual(CoreMLLlm.outputTokenLimit(promptCount: 3070, maxNewTokens: 10), 2)
    XCTAssertEqual(CoreMLLlm.outputTokenLimit(promptCount: 3071, maxNewTokens: 10), 1)
    XCTAssertEqual(CoreMLLlm.outputTokenLimit(promptCount: 100, maxNewTokens: 4), 4)

    XCTAssertTrue(CoreMLLlm.shouldStop(128001))
    XCTAssertTrue(CoreMLLlm.shouldStop(128008))
    XCTAssertTrue(CoreMLLlm.shouldStop(128009))
    XCTAssertFalse(CoreMLLlm.shouldStop(0))
    XCTAssertFalse(CoreMLLlm.shouldStop(128000))
    XCTAssertFalse(CoreMLLlm.shouldStop(128007))
  }

  func testMissingModelThrowsClearError() throws {
    guard #available(macOS 15.0, iOS 18.0, *) else {
      throw XCTSkip("Requires macOS 15+ / iOS 18+")
    }

    do {
      _ = try CoreMLLlm(
        directory: "/nonexistent_coreml_llm_dir",
        modelName: "llama1b_w8.mlpackage",
        acceleratorName: "cpu&gpu")
      XCTFail("Expected CoreMLLlm.init to throw for missing model")
    } catch {
      XCTAssertTrue(
        error.localizedDescription.contains("Missing LLM model"),
        "Unexpected error: \(error.localizedDescription)")
    }
  }

  func testGenerateWithRealModelIfConfigured() throws {
    guard #available(macOS 15.0, iOS 18.0, *) else {
      throw XCTSkip("Requires macOS 15+ / iOS 18+")
    }
    guard let testDir = ProcessInfo.processInfo.environment["COREML_LLM_TEST_DIR"],
      !testDir.isEmpty
    else {
      throw XCTSkip("Set COREML_LLM_TEST_DIR to run real-model LLM smoke test")
    }
    let modelName =
      ProcessInfo.processInfo.environment["COREML_LLM_TEST_MODEL"] ?? "llama1b_w4_mf.mlpackage"
    let accelName =
      ProcessInfo.processInfo.environment["COREML_LLM_TEST_ACCEL"] ?? "cpu&gpu"
    let llm = try CoreMLLlm(
      directory: testDir, modelName: modelName, acceleratorName: accelName)

    // Llama 3.2 chat template for "Name three primary colors." (verified with llama32_1b_instruct).
    let prompt: [Int32] = [
      128000, 128006, 9125, 128007, 271, 38766, 1303, 33025, 2696, 25, 6790, 220, 2366, 18,
      198, 15724, 2696, 25, 220, 1187, 4723, 220, 2366, 21, 271, 128009, 128006, 882, 128007,
      271, 678, 2380, 6156, 8146, 13, 128009, 128006, 78191, 128007, 271,
    ]

    func run(maxNewTokens: Int) -> [Int32] {
      var out = [Int32](repeating: 0, count: maxNewTokens)
      var firstTokenCallbacks = 0
      let produced = prompt.withUnsafeBufferPointer { promptPtr in
        out.withUnsafeMutableBufferPointer { outPtr in
          llm.generate(
            promptTokens: promptPtr.baseAddress!,
            promptCount: prompt.count,
            maxNewTokens: maxNewTokens,
            output: outPtr.baseAddress!,
            onFirstToken: { firstTokenCallbacks += 1 })
        }
      }
      XCTAssertEqual(firstTokenCallbacks, 1)
      XCTAssertGreaterThan(produced, 0)
      return Array(out.prefix(produced))
    }

    let tokens1 = run(maxNewTokens: 40)
    print("LLM_TEST_TOKENS=\(tokens1)")

    let tokens2 = run(maxNewTokens: 40)
    XCTAssertEqual(tokens2, tokens1, "Consecutive MLState calls must be deterministic")

    let tokens3 = run(maxNewTokens: 4)
    XCTAssertEqual(tokens3.count, 4)
    XCTAssertEqual(tokens3, Array(tokens1.prefix(4)))
  }
}
