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

/// Llama on Core ML (single-file `MLState` or multi-chunk explicit KV) for iOS 18 / macOS 15.
///
/// Supports comma-separated chunk filenames in `modelName` (e.g. 2-chunk Llama 3.1 8B).
/// Chunk 0 consumes `input_ids`; intermediate chunks pass `hidden` `[1, T, C]` (64B-aligned
/// last axis for ANE determinism); the final chunk outputs `logits` for greedy sampling.
@available(iOS 18.0, macOS 15.0, *)
@objc
public class CoreMLLlm: NSObject {
  public static let contextLength = 3072
  public static let maxPromptChunk = 1024
  public static let stopTokens: Set<Int32> = [128001, 128008, 128009]
  public static let maskedValue: UInt16 = 0xFBFF  // fp16 -65504

  private class Chunk {
    let url: URL
    var prefillModel: MLModel?
    var decodeModel: MLModel?
    let usesExplicitKv: Bool
    let state: MLState?
    let keyCache: MLMultiArray?
    let valueCache: MLMultiArray?

    init(
      url: URL, prefillModel: MLModel?, decodeModel: MLModel?, usesExplicitKv: Bool,
      state: MLState?, keyCache: MLMultiArray?, valueCache: MLMultiArray?
    ) {
      self.url = url
      self.prefillModel = prefillModel
      self.decodeModel = decodeModel
      self.usesExplicitKv = usesExplicitKv
      self.state = state
      self.keyCache = keyCache
      self.valueCache = valueCache
    }
  }

  private let chunks: [Chunk]
  private let accelerator: MLCommonsComputationUnit
  private let lazyChunkMemory: Bool
  private let keepDecodeResident: Bool

  private let prefillIds: MLMultiArray
  private let prefillPositions: MLMultiArray
  private let prefillMask: MLMultiArray
  private let prefillLastPos: MLMultiArray
  private let decodeIds: MLMultiArray
  private let decodePositions: MLMultiArray
  private let decodeMask: MLMultiArray
  private let prefillHidden: [MLMultiArray]
  private let decodeHidden: [MLMultiArray]
  private let prefillProviders: [MLFeatureProvider]
  private let decodeProviders: [MLFeatureProvider]

  @objc
  public init(
    directory: UnsafePointer<CChar>, modelName: UnsafePointer<CChar>,
    acceleratorName: UnsafePointer<CChar>
  ) throws {
    guard let dir = String(validatingCString: directory),
      let rawNames = String(validatingCString: modelName)
    else {
      throw MLError(message: "Invalid LLM model configuration")
    }
    let names = rawNames.split(separator: ",").map { $0.trimmingCharacters(in: .whitespaces) }
      .filter { !$0.isEmpty }
    guard !names.isEmpty else {
      throw MLError(message: "Empty LLM model_filename")
    }

    var unit = MLCommonsComputationUnit(unitName: .cpuAndGPU)
    if let accel = String(validatingCString: acceleratorName),
      let unitName = ComputationUnitNameEnum(rawValue: accel)
    {
      unit = MLCommonsComputationUnit(unitName: unitName)
    }
    self.accelerator = unit

    let dirURL = URL(fileURLWithPath: dir)
    #if os(iOS)
      let useLazy = names.count > 1
      // Unload decodeModels during T=1024 prefill on iOS multi-chunk to avoid Jetsam
      // even on 12 GB devices (especially under Debug runner overhead).
      let keepDecode = !useLazy
    #else
      let useLazy = false
      let keepDecode = true
    #endif
    self.lazyChunkMemory = useLazy
    self.keepDecodeResident = keepDecode
    var loadedChunks: [Chunk] = []
    var hiddenDim = 0
    for (idx, name) in names.enumerated() {
      let url = dirURL.appendingPathComponent(name)
      guard FileManager.default.fileExists(atPath: url.path) else {
        throw MLError(message: "Missing LLM model at \(url.path)")
      }
      var loadedDecode: MLModel? = nil
      var loadedPrefill: MLModel? = nil
      var kvShape: [NSNumber]? = nil
      var madeState: MLState? = nil
      try autoreleasepool {
        let decodeConfig = MLModelConfiguration()
        decodeConfig.computeUnits = unit.computeUnits
        decodeConfig.functionName = "decode"
        let prefillConfig = MLModelConfiguration()
        prefillConfig.computeUnits = unit.computeUnits
        prefillConfig.functionName = "prefill"
        let decodeModel: MLModel
        let prefillModel: MLModel?
        do {
          decodeModel = try CoreMLExecutor.loadModel(at: url, configuration: decodeConfig)
          if useLazy {
            // Warm compile cache one chunk at a time without retaining all graphs in init.
            _ = try CoreMLExecutor.loadModel(at: url, configuration: prefillConfig)
            prefillModel = nil
          } else {
            prefillModel = try CoreMLExecutor.loadModel(at: url, configuration: prefillConfig)
          }
        } catch {
          throw MLError(message: "LLM (\(name)): \(error.localizedDescription)")
        }
        kvShape =
          decodeModel.modelDescription.inputDescriptionsByName["keyCache"]?
          .multiArrayConstraint?.shape
        if idx == 1 {
          hiddenDim =
            decodeModel.modelDescription.inputDescriptionsByName["hidden"]?
            .multiArrayConstraint?.shape.last?.intValue ?? 0
        }
        // On iOS multi-chunk, defer retaining decodeModels until decodeStep actually runs
        // (so single-token benchmarks like TinyMMLU never retain decode graphs in memory).
        if !useLazy {
          loadedDecode = decodeModel
          loadedPrefill = prefillModel
          if kvShape == nil {
            madeState = decodeModel.makeState()
          }
        }
      }
      if let shape = kvShape {
        let kc = try MLMultiArray(shape: shape, dataType: .float16)
        let vc = try MLMultiArray(shape: shape, dataType: .float16)
        loadedChunks.append(
          Chunk(
            url: url, prefillModel: loadedPrefill, decodeModel: loadedDecode,
            usesExplicitKv: true, state: nil, keyCache: kc, valueCache: vc))
      } else {
        loadedChunks.append(
          Chunk(
            url: url, prefillModel: loadedPrefill, decodeModel: loadedDecode,
            usesExplicitKv: false, state: madeState, keyCache: nil, valueCache: nil))
      }
    }
    self.chunks = loadedChunks

    let usesExplicitKv = loadedChunks[0].usesExplicitKv
    let chunk = CoreMLLlm.maxPromptChunk
    let ctx = CoreMLLlm.contextLength
    let prefillMaskCols = usesExplicitKv ? ctx + chunk : ctx
    let decodeMaskCols = usesExplicitKv ? ctx + 1 : ctx

    self.prefillIds = try MLMultiArray(shape: [1, chunk] as [NSNumber], dataType: .int32)
    self.prefillPositions = try MLMultiArray(shape: [1, chunk] as [NSNumber], dataType: .int32)
    self.prefillMask = try MLMultiArray(
      shape: [1, 1, chunk, prefillMaskCols] as [NSNumber], dataType: .float16)
    self.prefillLastPos = try MLMultiArray(shape: [1] as [NSNumber], dataType: .int32)
    self.decodeIds = try MLMultiArray(shape: [1, 1] as [NSNumber], dataType: .int32)
    self.decodePositions = try MLMultiArray(shape: [1, 1] as [NSNumber], dataType: .int32)
    self.decodeMask = try MLMultiArray(
      shape: [1, 1, 1, decodeMaskCols] as [NSNumber], dataType: .float16)
    guard prefillIds.strides.last?.intValue == 1,
      prefillPositions.strides.last?.intValue == 1,
      prefillLastPos.strides.last?.intValue == 1,
      decodeIds.strides.last?.intValue == 1,
      decodePositions.strides.last?.intValue == 1
    else {
      throw MLError(message: "Unexpected LLM input array layout")
    }

    if loadedChunks.count > 1 {
      guard hiddenDim > 0 else {
        throw MLError(message: "Missing hidden input shape on intermediate LLM chunk")
      }
      self.prefillHidden = [
        try MLMultiArray(shape: [1, chunk, hiddenDim] as [NSNumber], dataType: .float16),
        try MLMultiArray(shape: [1, chunk, hiddenDim] as [NSNumber], dataType: .float16),
      ]
      self.decodeHidden = [
        try MLMultiArray(shape: [1, 1, hiddenDim] as [NSNumber], dataType: .float16),
        try MLMultiArray(shape: [1, 1, hiddenDim] as [NSNumber], dataType: .float16),
      ]
    } else {
      self.prefillHidden = []
      self.decodeHidden = []
    }

    let prefillPosVal = MLFeatureValue(multiArray: prefillPositions)
    let prefillMaskVal = MLFeatureValue(multiArray: prefillMask)
    let prefillIdsVal = MLFeatureValue(multiArray: prefillIds)
    let prefillLastPosVal = MLFeatureValue(multiArray: prefillLastPos)
    let decodePosVal = MLFeatureValue(multiArray: decodePositions)
    let decodeMaskVal = MLFeatureValue(multiArray: decodeMask)
    let decodeIdsVal = MLFeatureValue(multiArray: decodeIds)
    let prefillHiddenVals = self.prefillHidden.map { MLFeatureValue(multiArray: $0) }
    let decodeHiddenVals = self.decodeHidden.map { MLFeatureValue(multiArray: $0) }

    var preProviders: [MLFeatureProvider] = []
    var decProviders: [MLFeatureProvider] = []
    for (i, ch) in loadedChunks.enumerated() {
      let isLast = (i + 1 == loadedChunks.count)
      var pDict: [String: Any] = [
        "position_ids": prefillPosVal,
        "causal_mask": prefillMaskVal,
        i == 0 ? "input_ids" : "hidden": i == 0 ? prefillIdsVal : prefillHiddenVals[(i - 1) % 2],
      ]
      var dDict: [String: Any] = [
        "position_ids": decodePosVal,
        "causal_mask": decodeMaskVal,
        i == 0 ? "input_ids" : "hidden": i == 0 ? decodeIdsVal : decodeHiddenVals[(i - 1) % 2],
      ]
      if isLast {
        pDict["last_pos"] = prefillLastPosVal
      }
      if let kc = ch.keyCache, let vc = ch.valueCache {
        let kcVal = MLFeatureValue(multiArray: kc)
        let vcVal = MLFeatureValue(multiArray: vc)
        pDict["keyCache"] = kcVal
        pDict["valueCache"] = vcVal
        dDict["keyCache"] = kcVal
        dDict["valueCache"] = vcVal
      }
      preProviders.append(try MLDictionaryFeatureProvider(dictionary: pDict))
      decProviders.append(try MLDictionaryFeatureProvider(dictionary: dDict))
    }
    self.prefillProviders = preProviders
    self.decodeProviders = decProviders
    super.init()
  }

  @objc
  public func getAccelerator() -> UnsafePointer<CChar>? {
    let name = accelerator.computationUnitName.rawValue
    let cs = (name as NSString).utf8String
    return UnsafePointer<Int8>(cs)
  }

  public static func shouldStop(_ token: Int32) -> Bool {
    return stopTokens.contains(token)
  }

  public static func outputTokenLimit(promptCount: Int, maxNewTokens: Int) -> Int {
    return min(maxNewTokens, contextLength - promptCount)
  }

  /// Runs prefill and greedy decoding. `output` must have room for `maxNewTokens` tokens.
  /// `onFirstToken` is called once the first output token is known. Returns the number of tokens
  /// written to `output`, or -1 on failure. As in the TFLite pipeline, the stop token is kept in
  /// the output unless it is the very first token.
  @objc
  public func generate(
    promptTokens: UnsafePointer<Int32>, promptCount: Int, maxNewTokens: Int,
    output: UnsafeMutablePointer<Int32>, onFirstToken: @escaping () -> Void
  ) -> Int {
    let context = CoreMLLlm.contextLength
    guard promptCount > 0, promptCount < context, maxNewTokens > 0 else {
      NSLog("LLM: invalid prompt length \(promptCount) / output limit \(maxNewTokens)")
      return -1
    }
    do {
      for chunk in chunks {
        if let kc = chunk.keyCache, let vc = chunk.valueCache {
          memset(kc.dataPointer, 0, kc.count * MemoryLayout<UInt16>.size)
          memset(vc.dataPointer, 0, vc.count * MemoryLayout<UInt16>.size)
        }
      }
      // Llama 3 requires <|begin_of_text|> (128000) as an attention sink; mmlu_gen.cc omits it.
      var tokens = Array(UnsafeBufferPointer(start: promptTokens, count: promptCount))
      if tokens[0] != 128000 && tokens.count + 1 < context {
        tokens.insert(128000, at: 0)
      }
      if lazyChunkMemory && !keepDecodeResident {
        for chunk in chunks { chunk.decodeModel = nil }
      }
      var past = 0
      var next: Int32 = 0
      try tokens.withUnsafeBufferPointer { buf in
        while past < buf.count {
          let n = min(CoreMLLlm.maxPromptChunk, buf.count - past)
          next = try prefillChunk(tokens: buf.baseAddress! + past, validCount: n, past: past)
          past += n
        }
      }
      onFirstToken()
      if CoreMLLlm.shouldStop(next) { return 0 }
      let limit = CoreMLLlm.outputTokenLimit(promptCount: tokens.count, maxNewTokens: maxNewTokens)
      var produced = 0
      var decodeMaskInitialized = false
      while true {
        output[produced] = next
        produced += 1
        if produced >= limit || CoreMLLlm.shouldStop(next) { break }
        if !decodeMaskInitialized {
          for chunk in chunks where chunk.decodeModel == nil {
            let cfg = MLModelConfiguration()
            cfg.computeUnits = accelerator.computeUnits
            cfg.functionName = "decode"
            chunk.decodeModel = try CoreMLExecutor.loadModel(at: chunk.url, configuration: cfg)
          }
          try CoreMLLlm.fillCausalMask(decodeMask, validCount: 1, past: past)
          decodeMaskInitialized = true
        } else {
          CoreMLLlm.unmaskDecodePosition(decodeMask, past: past)
        }
        next = try decodeStep(token: next, past: past)
        past += 1
      }
      return produced
    } catch {
      NSLog("LLM query failed: \(error)")
      return -1
    }
  }

  private func runChunk(
    _ chunkIndex: Int, isPrefill: Bool, past: Int, validCount: Int
  ) throws -> MLFeatureProvider {
    let chunk = chunks[chunkIndex]
    let provider = isPrefill ? prefillProviders[chunkIndex] : decodeProviders[chunkIndex]
    let model: MLModel
    if isPrefill {
      if let m = chunk.prefillModel {
        model = m
      } else {
        let cfg = MLModelConfiguration()
        cfg.computeUnits = accelerator.computeUnits
        cfg.functionName = "prefill"
        model = try CoreMLExecutor.loadModel(at: chunk.url, configuration: cfg)
      }
    } else {
      guard let m = chunk.decodeModel else {
        throw MLError(message: "Decode model not loaded")
      }
      model = m
    }
    let result: MLFeatureProvider
    if chunk.usesExplicitKv {
      result = try model.prediction(from: provider)
      guard let nk = result.featureValue(for: "newKeys")?.multiArrayValue,
        let nv = result.featureValue(for: "newValues")?.multiArrayValue,
        let kc = chunk.keyCache, let vc = chunk.valueCache
      else {
        throw MLError(message: "Missing newKeys/newValues")
      }
      try CoreMLLlm.copyKvSlice(nk, into: kc, past: past, count: validCount)
      try CoreMLLlm.copyKvSlice(nv, into: vc, past: past, count: validCount)
    } else {
      result = try model.prediction(from: provider, using: chunk.state!)
    }
    return result
  }

  private func prefillChunk(tokens: UnsafePointer<Int32>, validCount: Int, past: Int) throws
    -> Int32
  {
    return try autoreleasepool {
      let chunkLen = CoreMLLlm.maxPromptChunk
      let idPtr = prefillIds.dataPointer.assumingMemoryBound(to: Int32.self)
      let posPtr = prefillPositions.dataPointer.assumingMemoryBound(to: Int32.self)
      for i in 0..<validCount {
        idPtr[i] = tokens[i]
      }
      for i in validCount..<chunkLen {
        idPtr[i] = 0
      }
      for i in 0..<chunkLen {
        posPtr[i] = Int32(past + i)
      }
      prefillLastPos.dataPointer.assumingMemoryBound(to: Int32.self)[0] = Int32(validCount - 1)
      try CoreMLLlm.fillCausalMask(prefillMask, validCount: validCount, past: past)

      for i in 0..<chunks.count {
        let isLast = (i + 1 == chunks.count)
        if isLast {
          let res = try runChunk(i, isPrefill: true, past: past, validCount: validCount)
          guard let logits = res.featureValue(for: "logits")?.multiArrayValue else {
            throw MLError(message: "Missing logits")
          }
          return CoreMLLlm.argmax(logits)
        } else {
          try autoreleasepool {
            let res = try runChunk(i, isPrefill: true, past: past, validCount: validCount)
            guard
              let h = (res.featureValue(for: "hidden") ?? res.featureValue(for: "hidden_out"))?
                .multiArrayValue
            else {
              throw MLError(message: "Missing hidden state from chunk \(i)")
            }
            let dst = prefillHidden[i % 2]
            memcpy(dst.dataPointer, h.dataPointer, dst.count * MemoryLayout<UInt16>.size)
          }
        }
      }
      throw MLError(message: "No LLM chunks executed")
    }
  }

  private func decodeStep(token: Int32, past: Int) throws -> Int32 {
    return try autoreleasepool {
      decodeIds.dataPointer.assumingMemoryBound(to: Int32.self)[0] = token
      decodePositions.dataPointer.assumingMemoryBound(to: Int32.self)[0] = Int32(past)

      for i in 0..<chunks.count {
        let res = try runChunk(i, isPrefill: false, past: past, validCount: 1)
        if i + 1 < chunks.count {
          guard
            let h = (res.featureValue(for: "hidden") ?? res.featureValue(for: "hidden_out"))?
              .multiArrayValue
          else {
            throw MLError(message: "Missing hidden state from chunk \(i)")
          }
          let dst = decodeHidden[i % 2]
          memcpy(dst.dataPointer, h.dataPointer, dst.count * MemoryLayout<UInt16>.size)
        } else {
          guard let logits = res.featureValue(for: "logits")?.multiArrayValue else {
            throw MLError(message: "Missing logits")
          }
          return CoreMLLlm.argmax(logits)
        }
      }
      throw MLError(message: "No LLM chunks executed")
    }
  }

  public static func copyKvSlice(
    _ src: MLMultiArray, into dst: MLMultiArray, past: Int, count: Int
  ) throws {
    guard src.shape.count == 4, dst.shape.count == 4,
      src.dataType == .float16, dst.dataType == .float16,
      src.strides[3].intValue == 1, dst.strides[3].intValue == 1
    else {
      throw MLError(message: "Unexpected KV slice layout")
    }
    let layers = dst.shape[0].intValue
    let kvHeads = dst.shape[1].intValue
    let headDim = dst.shape[3].intValue
    guard src.shape[0].intValue == layers, src.shape[1].intValue == kvHeads,
      src.shape[3].intValue == headDim, count <= src.shape[2].intValue,
      past + count <= dst.shape[2].intValue
    else {
      throw MLError(message: "KV slice out of bounds")
    }
    let s0 = src.strides[0].intValue
    let s1 = src.strides[1].intValue
    let s2 = src.strides[2].intValue
    let d0 = dst.strides[0].intValue
    let d1 = dst.strides[1].intValue
    let d2 = dst.strides[2].intValue
    let srcPtr = src.dataPointer.assumingMemoryBound(to: UInt16.self)
    let dstPtr = dst.dataPointer.assumingMemoryBound(to: UInt16.self)
    let rowBytes = headDim * MemoryLayout<UInt16>.size
    for l in 0..<layers {
      let sLayer = l * s0
      let dLayer = l * d0
      for h in 0..<kvHeads {
        let sHead = sLayer + h * s1
        let dHead = dLayer + h * d1
        for t in 0..<count {
          memcpy(dstPtr + dHead + (past + t) * d2, srcPtr + sHead + t * s2, rowBytes)
        }
      }
    }
  }

  public static func unmaskDecodePosition(_ mask: MLMultiArray, past: Int) {
    let ctx = CoreMLLlm.contextLength
    let cols = mask.shape[3].intValue
    let maskPtr = mask.dataPointer.assumingMemoryBound(to: UInt16.self)
    if cols == ctx + 1 {
      if past > 0 && past <= ctx { maskPtr[past - 1] = 0 }
    } else if past >= 0 && past < ctx {
      maskPtr[past] = 0
    }
  }

  public static func fillCausalMask(_ mask: MLMultiArray, validCount: Int, past: Int) throws {
    let ctx = CoreMLLlm.contextLength
    guard validCount > 0, past >= 0,
      mask.dataType == .float16,
      mask.shape.count == 4,
      mask.strides.count == 4,
      mask.strides[3].intValue == 1
    else {
      throw MLError(message: "Unexpected causal_mask layout")
    }
    let rows = mask.shape[2].intValue
    let cols = mask.shape[3].intValue
    let rowStride = mask.strides[2].intValue
    guard validCount <= rows, past + validCount <= ctx, rowStride >= cols,
      cols == ctx || cols == ctx + rows
    else {
      throw MLError(message: "Invalid causal_mask range")
    }
    let explicitKv = (cols == ctx + rows)
    let maskPtr = mask.dataPointer.assumingMemoryBound(to: UInt16.self)
    if explicitKv {
      for r in 0..<validCount {
        let row = maskPtr + r * rowStride
        memset(row, 0, past * MemoryLayout<UInt16>.size)
        for c in past..<ctx {
          row[c] = CoreMLLlm.maskedValue
        }
        let newVisible = r + 1
        memset(row + ctx, 0, newVisible * MemoryLayout<UInt16>.size)
        for c in (ctx + newVisible)..<cols {
          row[c] = CoreMLLlm.maskedValue
        }
      }
      for r in validCount..<rows {
        let row = maskPtr + r * rowStride
        for c in 0..<cols {
          row[c] = CoreMLLlm.maskedValue
        }
      }
      return
    }
    for r in 0..<validCount {
      let row = maskPtr + r * rowStride
      let visible = past + r + 1
      memset(row, 0, visible * MemoryLayout<UInt16>.size)
      for c in visible..<ctx {
        row[c] = CoreMLLlm.maskedValue
      }
    }
    for r in validCount..<rows {
      let row = maskPtr + r * rowStride
      row[0] = 0
      for c in 1..<ctx {
        row[c] = CoreMLLlm.maskedValue
      }
    }
  }

  public static func argmax(_ array: MLMultiArray) -> Int32 {
    let count = array.count
    guard count > 0 else { return 0 }
    if CoreMLStableDiffusion.isContiguous(array) {
      #if arch(arm64)
        if array.dataType == .float16 {
          let ptr = array.dataPointer.assumingMemoryBound(to: Float16.self)
          var best = 0
          var bestValue = -Float16.infinity
          for i in 0..<count where ptr[i] > bestValue {
            bestValue = ptr[i]
            best = i
          }
          return Int32(best)
        }
      #endif
      if array.dataType == .float32 {
        let ptr = array.dataPointer.assumingMemoryBound(to: Float.self)
        var best = 0
        var bestValue = -Float.infinity
        for i in 0..<count where ptr[i] > bestValue {
          bestValue = ptr[i]
          best = i
        }
        return Int32(best)
      }
    }
    let values = CoreMLStableDiffusion.readFloats(array)
    var best = 0
    var bestValue = -Float.infinity
    for (i, v) in values.enumerated() where v > bestValue {
      bestValue = v
      best = i
    }
    return Int32(best)
  }
}
