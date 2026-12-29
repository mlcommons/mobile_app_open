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

import CoreAI
import Darwin
import Foundation
import IOSurface
#if os(iOS)
  import os
#endif

private func llmAvailableMemoryMB() -> Int {
  #if os(iOS)
    return Int(os_proc_available_memory() / (1024 * 1024))
  #else
    return -1
  #endif
}

private final class LlmAsyncResultBox<T>: @unchecked Sendable {
  var result: Result<T, Error>?
}

private final class LlmCallbackBox: @unchecked Sendable {
  let callback: () -> Void
  init(_ callback: @escaping () -> Void) { self.callback = callback }
  func call() { callback() }
}

private final class LlmOutputBox: @unchecked Sendable {
  let pointer: UnsafeMutablePointer<Int32>
  init(_ pointer: UnsafeMutablePointer<Int32>) { self.pointer = pointer }
}

private final class LlmBridgeTaskExecutor: TaskExecutor {
  static let shared = LlmBridgeTaskExecutor()

  private let queue = DispatchQueue(
    label: "com.mlcommons.inference.backend_coreai.llm_bridge",
    attributes: .concurrent,
    autoreleaseFrequency: .workItem
  )

  func enqueue(_ job: consuming ExecutorJob) {
    let qos = DispatchQoS(
      qosClass: DispatchQoS.QoSClass(
        rawValue: qos_class_t(UInt32(job.priority.rawValue))) ?? .default,
      relativePriority: 0
    )
    let unownedJob = UnownedJob(job)
    let executor = asUnownedTaskExecutor()
    queue.async(qos: qos) {
      autoreleasepool {
        unownedJob.runSynchronously(on: executor)
      }
    }
  }
}

private func llmRunBlocking<T>(
  _ operation: @escaping @Sendable () async throws -> T
) throws -> T {
  let box = LlmAsyncResultBox<T>()
  let semaphore = DispatchSemaphore(value: 0)
  let priority = TaskPriority(rawValue: UInt8(truncatingIfNeeded: qos_class_self().rawValue))
  Task.detached(executorPreference: LlmBridgeTaskExecutor.shared, priority: priority) {
    do {
      box.result = .success(try await operation())
    } catch {
      box.result = .failure(error)
    }
    semaphore.signal()
  }
  semaphore.wait()
  return try box.result!.get()
}

/// Read-only mmap-backed reader for CALUT001 per-row LSB-packed embedding LUT tables.
private final class LlmEmbedLut: @unchecked Sendable {
  static let filename = "cpu_embed_lut.bin"
  private let base: UnsafeRawPointer
  private let fileSize: Int
  let vocabSize: Int
  let hiddenDim: Int
  let groupSize: Int
  let bits: Int
  private let lutPtr: UnsafePointer<UInt16>
  private let idxPtr: UnsafePointer<UInt8>
  private let idxRowBytes: Int
  private let numPal: Int

  init?(modelURL: URL) throws {
    let url = modelURL.appendingPathComponent(Self.filename)
    guard FileManager.default.fileExists(atPath: url.path) else {
      return nil
    }
    let fd = open(url.path, O_RDONLY)
    guard fd >= 0 else {
      throw CoreAIError.message("Failed to open \(url.path): errno=\(errno)")
    }
    defer { close(fd) }
    var st = stat()
    guard fstat(fd, &st) == 0, st.st_size >= 64 else {
      throw CoreAIError.message("Invalid \(Self.filename) size at \(url.path)")
    }
    let size = Int(st.st_size)
    let mapped = mmap(nil, size, PROT_READ, MAP_PRIVATE, fd, 0)
    guard let mapped, mapped != MAP_FAILED else {
      throw CoreAIError.message("mmap failed for \(url.path): errno=\(errno)")
    }
    let raw = UnsafeRawPointer(mapped)
    let magic = String(
      decoding: UnsafeRawBufferPointer(start: raw, count: 8),
      as: UTF8.self
    )
    guard magic == "CALUT001" else {
      munmap(mapped, size)
      throw CoreAIError.message("Bad magic in \(url.path): \(magic)")
    }
    func u32(_ off: Int) -> Int {
      Int(UInt32(littleEndian: raw.loadUnaligned(fromByteOffset: off, as: UInt32.self)))
    }
    let vocab = u32(8)
    let hidden = u32(12)
    let group = u32(16)
    let bits = u32(20)
    let lutOffset = u32(24)
    let lutBytes = u32(28)
    let idxOffset = u32(32)
    let rowBytes = u32(36)

    guard vocab > 0, hidden > 0, group > 0, vocab % group == 0,
      bits == 2 || bits == 4 || bits == 6 || bits == 8,
      rowBytes >= (hidden * bits + 7) / 8,
      lutOffset + lutBytes <= size,
      idxOffset + vocab * rowBytes <= size
    else {
      munmap(mapped, size)
      throw CoreAIError.message("Corrupt CALUT001 header in \(url.path)")
    }
    let numPal = 1 << bits
    guard lutBytes >= (vocab / group) * numPal * 2 else {
      munmap(mapped, size)
      throw CoreAIError.message("CALUT001 LUT table truncated in \(url.path)")
    }

    self.base = raw
    self.fileSize = size
    self.vocabSize = vocab
    self.hiddenDim = hidden
    self.groupSize = group
    self.bits = bits
    self.numPal = numPal
    self.lutPtr = raw.advanced(by: lutOffset).assumingMemoryBound(to: UInt16.self)
    self.idxPtr = raw.advanced(by: idxOffset).assumingMemoryBound(to: UInt8.self)
    self.idxRowBytes = rowBytes
  }

  deinit {
    munmap(UnsafeMutableRawPointer(mutating: base), fileSize)
  }

  func lookup(
    tokens: [Int32],
    validCount: Int,
    totalCount: Int,
    into dst: UnsafeMutablePointer<UInt16>
  ) {
    for t in 0..<validCount {
      var tok = Int(tokens[t])
      if tok < 0 { tok += vocabSize }
      if tok < 0 { tok = 0 }
      if tok >= vocabSize { tok = vocabSize - 1 }
      let lutRow = lutPtr.advanced(by: (tok / groupSize) * numPal)
      let row = idxPtr.advanced(by: tok * idxRowBytes)
      let outRow = dst.advanced(by: t * hiddenDim)

      switch bits {
      case 6:
        var c = 0
        var bi = 0
        while c + 3 < hiddenDim {
          let v =
            UInt32(row[bi])
            | (UInt32(row[bi + 1]) << 8)
            | (UInt32(row[bi + 2]) << 16)
          outRow[c] = lutRow[Int(v & 0x3F)]
          outRow[c + 1] = lutRow[Int((v >> 6) & 0x3F)]
          outRow[c + 2] = lutRow[Int((v >> 12) & 0x3F)]
          outRow[c + 3] = lutRow[Int((v >> 18) & 0x3F)]
          c += 4
          bi += 3
        }
        if c < hiddenDim {
          var v: UInt32 = 0
          for k in 0..<min(3, idxRowBytes - bi) {
            v |= UInt32(row[bi + k]) << (8 * k)
          }
          var sh = 0
          while c < hiddenDim {
            outRow[c] = lutRow[Int((v >> sh) & 0x3F)]
            c += 1
            sh += 6
          }
        }
      case 4:
        var c = 0
        var bi = 0
        while c + 1 < hiddenDim {
          let b = Int(row[bi])
          outRow[c] = lutRow[b & 0xF]
          outRow[c + 1] = lutRow[(b >> 4) & 0xF]
          c += 2
          bi += 1
        }
        if c < hiddenDim {
          outRow[c] = lutRow[Int(row[bi]) & 0xF]
        }
      case 8:
        for c in 0..<hiddenDim {
          outRow[c] = lutRow[Int(row[c])]
        }
      case 2:
        var c = 0
        var bi = 0
        while c < hiddenDim {
          let b = Int(row[bi])
          for k in 0..<4 where c < hiddenDim {
            outRow[c] = lutRow[(b >> (k * 2)) & 0x3]
            c += 1
          }
          bi += 1
        }
      default:
        break
      }
    }
    if validCount < totalCount {
      memset(
        dst.advanced(by: validCount * hiddenDim),
        0,
        (totalCount - validCount) * hiddenDim * MemoryLayout<UInt16>.size
      )
    }
  }
}

private final class LlmTensorBuffer: @unchecked Sendable {
  let name: String
  let shape: [Int]
  let strides: [Int]
  let compactStrides: [Int]
  let effectiveStrides: [Int]
  let scalarType: NDArray.ScalarType
  let elementBytes: Int
  let elementCount: Int
  let compactByteCount: Int
  let allocByteCount: Int
  let isCompact: Bool
  let surface: IOSurface?
  let data: UnsafeMutableRawPointer

  private static func computeCompactStrides(for shape: [Int]) -> [Int] {
    guard !shape.isEmpty else { return [] }
    var s = Array(repeating: 1, count: shape.count)
    if shape.count > 1 {
      for i in stride(from: shape.count - 2, through: 0, by: -1) {
        s[i] = s[i + 1] * max(1, shape[i + 1])
      }
    }
    return s
  }

  init(name: String, descriptor: NDArrayDescriptor) throws {
    self.name = name
    self.shape = descriptor.shape
    self.scalarType = descriptor.scalarType
    switch descriptor.scalarType {
    case .float16: self.elementBytes = 2
    case .float32, .int32: self.elementBytes = 4
    case .int8, .uint8: self.elementBytes = 1
    case .int64: self.elementBytes = 8
    default:
      throw CoreAIError.message("Unsupported LLM scalarType: \(descriptor.scalarType)")
    }
    let count = max(1, descriptor.shape.reduce(1, *))
    self.elementCount = count
    let compactBytes = count * elementBytes
    self.compactByteCount = compactBytes

    let cStrides = Self.computeCompactStrides(for: descriptor.shape)
    self.compactStrides = cStrides
    let prefStrides = descriptor.preferredStrides
    let usePreferred =
      prefStrides.count == descriptor.shape.count && descriptor.minimumByteCount >= compactBytes
    let resolvedStrides = usePreferred ? prefStrides : []
    self.strides = resolvedStrides
    self.effectiveStrides = resolvedStrides.isEmpty ? cStrides : resolvedStrides
    self.isCompact = resolvedStrides.isEmpty || resolvedStrides == cStrides
    let allocSize =
      usePreferred
      ? max(descriptor.minimumByteCount, compactBytes, 1)
      : max(compactBytes, 1)
    self.allocByteCount = allocSize

    if let surface = IOSurface(properties: [.allocSize: allocSize]),
      surface.allocationSize >= allocSize,
      UInt(bitPattern: surface.baseAddress) % 64 == 0
    {
      self.surface = surface
      self.data = surface.baseAddress
    } else {
      var pointer: UnsafeMutableRawPointer?
      guard posix_memalign(&pointer, 64, allocSize) == 0, let pointer else {
        throw CoreAIError.message("Failed to allocate LLM buffer for \(name)")
      }
      self.surface = nil
      self.data = pointer
    }

    if let surface {
      surface.lock(options: [], seed: nil)
      memset(self.data, 0, allocSize)
      surface.unlock(options: [], seed: nil)
    } else {
      memset(self.data, 0, allocSize)
    }
  }

  deinit {
    if surface == nil {
      free(data)
    }
  }

  func writeRaw(_ body: (UnsafeMutableRawPointer) -> Void) {
    if let surface {
      surface.lock(options: [], seed: nil)
      body(data)
      surface.unlock(options: [], seed: nil)
    } else {
      body(data)
    }
  }

  func readRaw<T>(_ body: (UnsafeRawPointer) -> T) -> T {
    if let surface {
      surface.lock(options: .readOnly, seed: nil)
      defer { surface.unlock(options: .readOnly, seed: nil) }
      return body(data)
    }
    return body(data)
  }

  func zeroFill() {
    writeRaw { ptr in
      memset(ptr, 0, allocByteCount)
    }
  }
}

private final class LlmChunk: @unchecked Sendable {
  let url: URL
  let name: String
  var model: AIModel?
  var prefillFn: InferenceFunction?
  var decodeFn: InferenceFunction?

  let keyCache: LlmTensorBuffer
  let valueCache: LlmTensorBuffer
  let prefillNewKeys: LlmTensorBuffer
  let prefillNewValues: LlmTensorBuffer
  let decodeNewKeys: LlmTensorBuffer
  let decodeNewValues: LlmTensorBuffer

  init(
    url: URL,
    name: String,
    model: AIModel?,
    prefillFn: InferenceFunction?,
    decodeFn: InferenceFunction?,
    keyCache: LlmTensorBuffer,
    valueCache: LlmTensorBuffer,
    prefillNewKeys: LlmTensorBuffer,
    prefillNewValues: LlmTensorBuffer,
    decodeNewKeys: LlmTensorBuffer,
    decodeNewValues: LlmTensorBuffer
  ) {
    self.url = url
    self.name = name
    self.model = model
    self.prefillFn = prefillFn
    self.decodeFn = decodeFn
    self.keyCache = keyCache
    self.valueCache = valueCache
    self.prefillNewKeys = prefillNewKeys
    self.prefillNewValues = prefillNewValues
    self.decodeNewKeys = decodeNewKeys
    self.decodeNewValues = decodeNewValues
  }

  func releasePrefill() {
    prefillFn = nil
  }

  func releaseModels() {
    prefillFn = nil
    decodeFn = nil
    model = nil
  }
}

private func loadLlmModelAsync(
  url: URL,
  options: SpecializationOptions
) async throws -> AIModel {
  do {
    return try await AIModel(contentsOf: url, options: options)
  } catch {
    NSLog("CoreAILlm: load failed for \(url.path) (\(error)); clearing cache and retrying")
    try? AIModelCache.default.deleteEntries(for: url)
    return try await AIModel(contentsOf: url, options: options)
  }
}

private func runLlmFunction(
  _ fn: InferenceFunction,
  inputs: [(String, LlmTensorBuffer)],
  outputs: [(String, LlmTensorBuffer)]
) async throws {
  let inBufs = inputs.map { $0.1 }
  let outBufs = outputs.map { $0.1 }

  var inputViews = InferenceFunction.Inputs()
  for (name, buf) in inputs {
    if let surface = buf.surface {
      inputViews.insert(
        _overrideLifetime(
          NDArray.RawView(
            ioSurface: surface,
            byteOffset: 0,
            scalarType: buf.scalarType,
            shape: buf.shape,
            strides: buf.strides
          ),
          borrowing: inBufs
        ),
        for: name
      )
    } else {
      let bytes = RawSpan(_unsafeStart: buf.data, byteCount: buf.allocByteCount)
      inputViews.insert(
        _overrideLifetime(
          NDArray.RawView(
            bytes: bytes,
            scalarType: buf.scalarType,
            shape: buf.shape,
            strides: buf.strides
          ),
          borrowing: inBufs
        ),
        for: name
      )
    }
  }

  var outputViews = InferenceFunction.MutableViews()
  for (name, buf) in outputs {
    if let surface = buf.surface {
      outputViews.insert(
        _overrideLifetime(
          NDArray.MutableRawView(
            ioSurface: surface,
            byteOffset: 0,
            scalarType: buf.scalarType,
            shape: buf.shape,
            strides: buf.strides
          ),
          borrowing: outBufs
        ),
        for: name
      )
    } else {
      let bytes = MutableRawSpan(_unsafeStart: buf.data, byteCount: buf.allocByteCount)
      outputViews.insert(
        _overrideLifetime(
          NDArray.MutableRawView(
            mutableBytes: bytes,
            scalarType: buf.scalarType,
            shape: buf.shape,
            strides: buf.strides
          ),
          borrowing: outBufs
        ),
        for: name
      )
    }
  }
  _ = try await fn.run(inputs: inputViews, outputViews: consume outputViews)
}

/// Multi-chunk Llama 3.1 8B pipeline on Apple CoreAI.
@objcMembers
public class CoreAILlm: NSObject, @unchecked Sendable {
  public static let contextLength = 3072
  public static let maxPromptChunk = 1024
  public static let stopTokens: Set<Int32> = [128001, 128008, 128009]
  public static let maskedValue: UInt16 = 0xFBFF  // fp16 -65504

  private let chunks: [LlmChunk]
  private let options: SpecializationOptions
  private let acceleratorLabel: String
  private let lazyChunkMemory: Bool
  private let embedLut: LlmEmbedLut?
  private let usesLastPosMask: Bool
  private let hiddenOutputNames: [String]  // per non-last chunk

  private let prefillIds: LlmTensorBuffer?
  private let prefillPositions: LlmTensorBuffer
  private let prefillMask: LlmTensorBuffer
  private let prefillLastPos: LlmTensorBuffer?
  private let prefillLastPosMask: LlmTensorBuffer?
  private let decodeIds: LlmTensorBuffer?
  private let decodePositions: LlmTensorBuffer
  private let decodeMask: LlmTensorBuffer
  private let prefillHidden: [LlmTensorBuffer]
  private let decodeHidden: [LlmTensorBuffer]
  private let logits: LlmTensorBuffer

  private var currentTokens: [Int32] = []
  private var currentMaxNewTokens: Int = 0
  private var hasLoggedFirstQueryMemory = false

  public func close() {
    autoreleasepool {
      for chunk in chunks {
        chunk.releaseModels()
      }
    }
    #if os(iOS)
      NSLog("CoreAILlm: close done (avail=%d MB)", llmAvailableMemoryMB())
    #endif
  }

  public init(
    directory: String,
    modelName: String,
    acceleratorName: String
  ) throws {
    let names = modelName.split(separator: ",").map { $0.trimmingCharacters(in: .whitespaces) }
      .filter { !$0.isEmpty }
    guard !names.isEmpty else {
      throw CoreAIError.message("Empty LLM model_filename")
    }

    let (opts, label): (SpecializationOptions, String) = {
      switch acceleratorName.lowercased() {
      case "ane", "npu", "cpu&ane":
        return (SpecializationOptions(preferredComputeUnitKind: .neuralEngine), "ANE")
      case "gpu", "cpu&gpu":
        return (SpecializationOptions(preferredComputeUnitKind: .gpu), "GPU")
      case "cpu":
        return (SpecializationOptions.cpuOnly, "CPU")
      default:
        return (SpecializationOptions.default, "CoreAI")
      }
    }()
    self.options = opts
    self.acceleratorLabel = label

    #if os(iOS)
      let useLazy = names.count > 1
    #else
      let useLazy = false
    #endif
    self.lazyChunkMemory = useLazy

    let dirURL = URL(fileURLWithPath: directory)
    let firstURL = dirURL.appendingPathComponent(names[0])
    let loadedEmbedLut = try LlmEmbedLut(modelURL: firstURL)
    self.embedLut = loadedEmbedLut
    #if os(iOS)
      NSLog("CoreAILlm: init start (chunks=%d, lazy=%d, avail=%d MB)",
            names.count, useLazy ? 1 : 0, llmAvailableMemoryMB())
    #endif

    var loadedChunks: [LlmChunk] = []
    var scratchBuffers: [String: LlmTensorBuffer] = [:]
    func sharedScratch(name: String, descriptor: NDArrayDescriptor) throws -> LlmTensorBuffer {
      let key =
        "\(name)|\(descriptor.shape)|\(descriptor.scalarType)|\(descriptor.preferredStrides)|\(descriptor.minimumByteCount)"
      if let existing = scratchBuffers[key] {
        return existing
      }
      let buf = try LlmTensorBuffer(name: name, descriptor: descriptor)
      scratchBuffers[key] = buf
      return buf
    }
    var preIdsBuf: LlmTensorBuffer? = nil
    var prePosBuf: LlmTensorBuffer? = nil
    var preMaskBuf: LlmTensorBuffer? = nil
    var preLastPosBuf: LlmTensorBuffer? = nil
    var preLastPosMaskBuf: LlmTensorBuffer? = nil
    var decIdsBuf: LlmTensorBuffer? = nil
    var decPosBuf: LlmTensorBuffer? = nil
    var decMaskBuf: LlmTensorBuffer? = nil
    var preHiddenBufs: [LlmTensorBuffer] = []
    var decHiddenBufs: [LlmTensorBuffer] = []
    var logitsBuf: LlmTensorBuffer? = nil
    var hOutNames: [String] = []
    var foundLastPosMask = false

    for (idx, name) in names.enumerated() {
      let url = dirURL.appendingPathComponent(name)
      guard FileManager.default.fileExists(atPath: url.path) else {
        throw CoreAIError.message("Missing LLM model at \(url.path)")
      }
      let chunk = try autoreleasepool { () -> LlmChunk in
        let (loadedModel, preFn, decFn) = try llmRunBlocking {
          let m = try await loadLlmModelAsync(url: url, options: opts)
          guard let pf = try m.loadFunction(named: "prefill") else {
            throw CoreAIError.message("Function 'prefill' not found in \(name)")
          }
          guard let df = try m.loadFunction(named: "decode") else {
            throw CoreAIError.message("Function 'decode' not found in \(name)")
          }
          return (m, pf, df)
        }

        let pDesc = preFn.descriptor
        let dDesc = decFn.descriptor
        let isFirst = (idx == 0)
        let isLast = (idx + 1 == names.count)

        func reqIn(_ desc: InferenceFunctionDescriptor, _ key: String) throws -> NDArrayDescriptor {
          guard case .ndArray(let nd) = desc.inputDescriptor(of: key) else {
            throw CoreAIError.message("Missing NDArray input '\(key)' in \(name)")
          }
          return nd
        }
        func reqOut(_ desc: InferenceFunctionDescriptor, _ key: String) throws -> NDArrayDescriptor
        {
          guard case .ndArray(let nd) = desc.outputDescriptor(of: key) else {
            throw CoreAIError.message("Missing NDArray output '\(key)' in \(name)")
          }
          return nd
        }

        if isFirst {
          prePosBuf = try LlmTensorBuffer(
            name: "position_ids", descriptor: reqIn(pDesc, "position_ids"))
          preMaskBuf = try LlmTensorBuffer(
            name: "causal_mask", descriptor: reqIn(pDesc, "causal_mask"))
          decPosBuf = try LlmTensorBuffer(
            name: "position_ids", descriptor: reqIn(dDesc, "position_ids"))
          decMaskBuf = try LlmTensorBuffer(
            name: "causal_mask", descriptor: reqIn(dDesc, "causal_mask"))
          if case .ndArray(let pIdNd) = pDesc.inputDescriptor(of: "input_ids"),
            case .ndArray(let dIdNd) = dDesc.inputDescriptor(of: "input_ids")
          {
            preIdsBuf = try LlmTensorBuffer(name: "input_ids", descriptor: pIdNd)
            decIdsBuf = try LlmTensorBuffer(name: "input_ids", descriptor: dIdNd)
          } else {
            guard loadedEmbedLut != nil else {
              throw CoreAIError.message(
                "Chunk 0 (\(name)) has no input_ids and no \(LlmEmbedLut.filename)")
            }
            let pHiddenNd = try reqIn(pDesc, "hidden")
            let dHiddenNd = try reqIn(dDesc, "hidden")
            preHiddenBufs = [
              try LlmTensorBuffer(name: "hidden", descriptor: pHiddenNd),
              try LlmTensorBuffer(name: "hidden", descriptor: pHiddenNd),
            ]
            decHiddenBufs = [
              try LlmTensorBuffer(name: "hidden", descriptor: dHiddenNd),
              try LlmTensorBuffer(name: "hidden", descriptor: dHiddenNd),
            ]
          }
        }

        if !isLast {
          let outName = pDesc.outputNames.contains("hidden_out") ? "hidden_out" : "hidden"
          hOutNames.append(outName)
          if preHiddenBufs.isEmpty {
            let pH = try reqOut(pDesc, outName)
            let dH = try reqOut(dDesc, outName)
            preHiddenBufs = [
              try LlmTensorBuffer(name: "hidden", descriptor: pH),
              try LlmTensorBuffer(name: "hidden", descriptor: pH),
            ]
            decHiddenBufs = [
              try LlmTensorBuffer(name: "hidden", descriptor: dH),
              try LlmTensorBuffer(name: "hidden", descriptor: dH),
            ]
          }
        } else {
          if case .ndArray(let lpmNd) = pDesc.inputDescriptor(of: "last_pos_mask") {
            preLastPosMaskBuf = try LlmTensorBuffer(name: "last_pos_mask", descriptor: lpmNd)
            foundLastPosMask = true
          } else if case .ndArray(let lpNd) = pDesc.inputDescriptor(of: "last_pos") {
            preLastPosBuf = try LlmTensorBuffer(name: "last_pos", descriptor: lpNd)
            foundLastPosMask = false
          } else {
            throw CoreAIError.message("Missing last_pos or last_pos_mask in \(name)")
          }
          logitsBuf = try LlmTensorBuffer(name: "logits", descriptor: reqOut(dDesc, "logits"))
        }

        let kc = try LlmTensorBuffer(name: "keyCache", descriptor: reqIn(dDesc, "keyCache"))
        let vc = try LlmTensorBuffer(name: "valueCache", descriptor: reqIn(dDesc, "valueCache"))
        let pnk = try sharedScratch(name: "prefillNewKeys", descriptor: reqOut(pDesc, "newKeys"))
        let pnv = try sharedScratch(
          name: "prefillNewValues", descriptor: reqOut(pDesc, "newValues"))
        let dnk = try sharedScratch(name: "decodeNewKeys", descriptor: reqOut(dDesc, "newKeys"))
        let dnv = try sharedScratch(name: "decodeNewValues", descriptor: reqOut(dDesc, "newValues"))

        return LlmChunk(
          url: url,
          name: name,
          model: loadedModel,
          prefillFn: useLazy ? nil : preFn,
          decodeFn: useLazy ? nil : decFn,
          keyCache: kc,
          valueCache: vc,
          prefillNewKeys: pnk,
          prefillNewValues: pnv,
          decodeNewKeys: dnk,
          decodeNewValues: dnv
        )
      }
      loadedChunks.append(chunk)
    }

    #if os(iOS)
      NSLog("CoreAILlm: init done (sharedScratch=%d, avail=%d MB)",
            scratchBuffers.count, llmAvailableMemoryMB())
    #endif

    guard let prePosBuf, let preMaskBuf, let decPosBuf, let decMaskBuf, let logitsBuf else {
      throw CoreAIError.message("Incomplete LLM tensor descriptors")
    }
    self.chunks = loadedChunks
    self.prefillIds = preIdsBuf
    self.prefillPositions = prePosBuf
    self.prefillMask = preMaskBuf
    self.prefillLastPos = preLastPosBuf
    self.prefillLastPosMask = preLastPosMaskBuf
    self.decodeIds = decIdsBuf
    self.decodePositions = decPosBuf
    self.decodeMask = decMaskBuf
    self.prefillHidden = preHiddenBufs
    self.decodeHidden = decHiddenBufs
    self.logits = logitsBuf
    self.usesLastPosMask = foundLastPosMask
    self.hiddenOutputNames = hOutNames
    super.init()
  }

  public func getAccelerator() -> String { return acceleratorLabel }

  public static func shouldStop(_ token: Int32) -> Bool {
    return stopTokens.contains(token)
  }

  public static func outputTokenLimit(promptCount: Int, maxNewTokens: Int) -> Int {
    return min(maxNewTokens, contextLength - promptCount)
  }

  public func generate(
    promptTokens: UnsafePointer<Int32>,
    promptCount: Int,
    maxNewTokens: Int,
    output: UnsafeMutablePointer<Int32>,
    onFirstToken: @escaping () -> Void
  ) -> Int {
    let context = Self.contextLength
    guard promptCount > 0, promptCount < context, maxNewTokens > 0 else {
      NSLog("CoreAILlm: invalid prompt length \(promptCount) / maxNewTokens \(maxNewTokens)")
      return -1
    }
    var tokens = Array(UnsafeBufferPointer(start: promptTokens, count: promptCount))
    if tokens[0] != 128000 && tokens.count + 1 < context {
      tokens.insert(128000, at: 0)
    }
    self.currentTokens = tokens
    self.currentMaxNewTokens = maxNewTokens

    let cbBox = LlmCallbackBox(onFirstToken)
    let outBox = LlmOutputBox(output)
    do {
      return try llmRunBlocking {
        try await self.generateAsync(outBox: outBox, cbBox: cbBox)
      }
    } catch {
      NSLog("CoreAILlm query failed: \(error)")
      return -1
    }
  }

  private func generateAsync(outBox: LlmOutputBox, cbBox: LlmCallbackBox) async throws -> Int {
    #if os(iOS)
      if !hasLoggedFirstQueryMemory {
        hasLoggedFirstQueryMemory = true
        NSLog("CoreAILlm: first query start (avail=%d MB)", llmAvailableMemoryMB())
      }
    #endif
    for chunk in chunks {
      chunk.keyCache.zeroFill()
      chunk.valueCache.zeroFill()
    }

    let tokens = currentTokens
    let maxNewTokens = currentMaxNewTokens
    var past = 0
    var next: Int32 = 0
    while past < tokens.count {
      let n = min(Self.maxPromptChunk, tokens.count - past)
      let slice = Array(tokens[past..<(past + n)])
      next = try await prefillChunkAsync(tokens: slice, validCount: n, past: past)
      past += n
    }

    cbBox.call()
    if Self.shouldStop(next) { return 0 }
    let limit = Self.outputTokenLimit(promptCount: tokens.count, maxNewTokens: maxNewTokens)
    var produced = 0
    var decodeMaskInitialized = false
    while true {
      outBox.pointer[produced] = next
      produced += 1
      if produced >= limit || Self.shouldStop(next) { break }
      if !decodeMaskInitialized {
        for chunk in chunks where chunk.decodeFn == nil {
          let m: AIModel
          if let existing = chunk.model {
            m = existing
          } else {
            m = try await loadLlmModelAsync(url: chunk.url, options: options)
            chunk.model = m
          }
          guard let df = try m.loadFunction(named: "decode") else {
            throw CoreAIError.message("Function 'decode' not found in \(chunk.name)")
          }
          chunk.decodeFn = df
        }
        Self.fillCausalMask(decodeMask, validCount: 1, past: past)
        decodeMaskInitialized = true
      } else {
        Self.unmaskDecodePosition(decodeMask, past: past)
      }
      next = try await decodeStepAsync(token: next, past: past)
      past += 1
    }
    return produced
  }

  private func prefillChunkAsync(tokens: [Int32], validCount: Int, past: Int) async throws -> Int32 {
    let chunkLen = Self.maxPromptChunk
    if let embedLut {
      prefillHidden[0].writeRaw { raw in
        embedLut.lookup(
          tokens: tokens,
          validCount: validCount,
          totalCount: chunkLen,
          into: raw.assumingMemoryBound(to: UInt16.self)
        )
      }
    } else if let prefillIds {
      prefillIds.writeRaw { raw in
        let dst = raw.assumingMemoryBound(to: Int32.self)
        for i in 0..<validCount { dst[i] = tokens[i] }
        for i in validCount..<chunkLen { dst[i] = 0 }
      }
    }

    prefillPositions.writeRaw { raw in
      let dst = raw.assumingMemoryBound(to: Int32.self)
      for i in 0..<chunkLen { dst[i] = Int32(past + i) }
    }
    if usesLastPosMask, let prefillLastPosMask {
      Self.fillLastPosMask(prefillLastPosMask, validCount: validCount)
    } else if let prefillLastPos {
      prefillLastPos.writeRaw { raw in
        raw.assumingMemoryBound(to: Int32.self)[0] = Int32(validCount - 1)
      }
    }
    Self.fillCausalMask(prefillMask, validCount: validCount, past: past)

    var lastToken: Int32 = 0
    for i in 0..<chunks.count {
      let chunk = chunks[i]
      let isLast = (i + 1 == chunks.count)
      let fn: InferenceFunction
      if let existing = chunk.prefillFn {
        fn = existing
      } else {
        let m: AIModel
        if let existingModel = chunk.model {
          m = existingModel
        } else {
          m = try await loadLlmModelAsync(url: chunk.url, options: options)
          chunk.model = m
        }
        guard let pf = try m.loadFunction(named: "prefill") else {
          throw CoreAIError.message("Function 'prefill' not found in \(chunk.name)")
        }
        chunk.prefillFn = pf
        fn = pf
      }

      let inName: String
      let inBuf: LlmTensorBuffer
      if i == 0 && embedLut == nil, let prefillIds {
        inName = "input_ids"
        inBuf = prefillIds
      } else {
        inName = "hidden"
        let slot = (embedLut != nil) ? (i % 2) : ((i - 1) % 2)
        inBuf = prefillHidden[slot]
      }
      var ins: [(String, LlmTensorBuffer)] = [
        (inName, inBuf),
        ("position_ids", prefillPositions),
        ("causal_mask", prefillMask),
        ("keyCache", chunk.keyCache),
        ("valueCache", chunk.valueCache),
      ]
      if isLast {
        if usesLastPosMask, let prefillLastPosMask {
          ins.append(("last_pos_mask", prefillLastPosMask))
        } else if let prefillLastPos {
          ins.append(("last_pos", prefillLastPos))
        }
      }

      var outs: [(String, LlmTensorBuffer)] = [
        ("newKeys", chunk.prefillNewKeys),
        ("newValues", chunk.prefillNewValues),
      ]
      if isLast {
        outs.append(("logits", logits))
      } else {
        let outSlot = (embedLut != nil) ? ((i + 1) % 2) : (i % 2)
        outs.append((hiddenOutputNames[i], prefillHidden[outSlot]))
      }

      try await runLlmFunction(fn, inputs: ins, outputs: outs)
      Self.copyKvSlice(chunk.prefillNewKeys, into: chunk.keyCache, past: past, count: validCount)
      Self.copyKvSlice(chunk.prefillNewValues, into: chunk.valueCache, past: past, count: validCount)
      if isLast {
        lastToken = Self.argmax(logits)
      }
      if lazyChunkMemory {
        chunk.releasePrefill()
      }
    }
    return lastToken
  }

  private func decodeStepAsync(token: Int32, past: Int) async throws -> Int32 {
    if let embedLut {
      decodeHidden[0].writeRaw { raw in
        embedLut.lookup(
          tokens: [token],
          validCount: 1,
          totalCount: 1,
          into: raw.assumingMemoryBound(to: UInt16.self)
        )
      }
    } else if let decodeIds {
      decodeIds.writeRaw { raw in
        raw.assumingMemoryBound(to: Int32.self)[0] = token
      }
    }
    decodePositions.writeRaw { raw in
      raw.assumingMemoryBound(to: Int32.self)[0] = Int32(past)
    }

    var lastToken: Int32 = 0
    for i in 0..<chunks.count {
      let chunk = chunks[i]
      let isLast = (i + 1 == chunks.count)
      guard let fn = chunk.decodeFn else {
        throw CoreAIError.message("Decode function not loaded for \(chunk.name)")
      }
      let inName: String
      let inBuf: LlmTensorBuffer
      if i == 0 && embedLut == nil, let decodeIds {
        inName = "input_ids"
        inBuf = decodeIds
      } else {
        inName = "hidden"
        let slot = (embedLut != nil) ? (i % 2) : ((i - 1) % 2)
        inBuf = decodeHidden[slot]
      }
      let ins: [(String, LlmTensorBuffer)] = [
        (inName, inBuf),
        ("position_ids", decodePositions),
        ("causal_mask", decodeMask),
        ("keyCache", chunk.keyCache),
        ("valueCache", chunk.valueCache),
      ]
      var outs: [(String, LlmTensorBuffer)] = [
        ("newKeys", chunk.decodeNewKeys),
        ("newValues", chunk.decodeNewValues),
      ]
      if isLast {
        outs.append(("logits", logits))
      } else {
        let outSlot = (embedLut != nil) ? ((i + 1) % 2) : (i % 2)
        outs.append((hiddenOutputNames[i], decodeHidden[outSlot]))
      }

      try await runLlmFunction(fn, inputs: ins, outputs: outs)
      Self.copyKvSlice(chunk.decodeNewKeys, into: chunk.keyCache, past: past, count: 1)
      Self.copyKvSlice(chunk.decodeNewValues, into: chunk.valueCache, past: past, count: 1)
      if isLast {
        lastToken = Self.argmax(logits)
      }
    }
    return lastToken
  }

  private static func copyKvSlice(
    _ src: LlmTensorBuffer,
    into dst: LlmTensorBuffer,
    past: Int,
    count: Int
  ) {
    let layers = dst.shape[0]
    let kvHeads = dst.shape[1]
    let headDim = dst.shape[3]
    let s0 = src.effectiveStrides[0]
    let s1 = src.effectiveStrides[1]
    let s2 = src.effectiveStrides[2]
    let d0 = dst.effectiveStrides[0]
    let d1 = dst.effectiveStrides[1]
    let d2 = dst.effectiveStrides[2]
    let rowBytes = headDim * MemoryLayout<UInt16>.size

    src.readRaw { sRaw in
      let srcPtr = sRaw.assumingMemoryBound(to: UInt16.self)
      dst.writeRaw { dRaw in
        let dstPtr = dRaw.assumingMemoryBound(to: UInt16.self)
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
    }
  }

  private static func fillLastPosMask(_ buf: LlmTensorBuffer, validCount: Int) {
    let cols = buf.shape[3]
    buf.writeRaw { raw in
      let ptr = raw.assumingMemoryBound(to: UInt16.self)
      memset(raw, 0, buf.allocByteCount)
      let idx = min(max(validCount - 1, 0), cols - 1)
      ptr[idx] = 0x3C00  // fp16 1.0
    }
  }

  private static func unmaskDecodePosition(_ mask: LlmTensorBuffer, past: Int) {
    let ctx = contextLength
    let cols = mask.shape[3]
    mask.writeRaw { raw in
      let ptr = raw.assumingMemoryBound(to: UInt16.self)
      if cols == ctx + 1 {
        if past > 0 && past <= ctx { ptr[past - 1] = 0 }
      } else if past >= 0 && past < ctx {
        ptr[past] = 0
      }
    }
  }

  private static func fillCausalMask(_ mask: LlmTensorBuffer, validCount: Int, past: Int) {
    let ctx = contextLength
    let rows = mask.shape[2]
    let cols = mask.shape[3]
    let rowStride = mask.effectiveStrides[2]
    let explicitKv = (cols == ctx + rows)
    mask.writeRaw { raw in
      let maskPtr = raw.assumingMemoryBound(to: UInt16.self)
      if explicitKv {
        for r in 0..<validCount {
          let row = maskPtr + r * rowStride
          if past > 0 {
            memset(row, 0, past * MemoryLayout<UInt16>.size)
          }
          for c in past..<ctx { row[c] = maskedValue }
          let newVisible = r + 1
          memset(row + ctx, 0, newVisible * MemoryLayout<UInt16>.size)
          for c in (ctx + newVisible)..<cols { row[c] = maskedValue }
        }
        for r in validCount..<rows {
          let row = maskPtr + r * rowStride
          for c in 0..<cols { row[c] = maskedValue }
        }
        return
      }
      for r in 0..<validCount {
        let row = maskPtr + r * rowStride
        let visible = past + r + 1
        memset(row, 0, visible * MemoryLayout<UInt16>.size)
        for c in visible..<ctx { row[c] = maskedValue }
      }
      for r in validCount..<rows {
        let row = maskPtr + r * rowStride
        row[0] = 0
        for c in 1..<ctx { row[c] = maskedValue }
      }
    }
  }

  private static func argmax(_ buf: LlmTensorBuffer) -> Int32 {
    let count = buf.elementCount
    guard count > 0 else { return 0 }
    return buf.readRaw { raw in
      #if arch(arm64)
        if buf.scalarType == .float16 {
          let ptr = raw.assumingMemoryBound(to: Float16.self)
          var best = 0
          var bestVal = -Float16.infinity
          if buf.isCompact {
            for i in 0..<count where ptr[i] > bestVal {
              bestVal = ptr[i]
              best = i
            }
          } else {
            let step = buf.effectiveStrides.last ?? 1
            for i in 0..<count {
              let v = ptr[i * step]
              if v > bestVal {
                bestVal = v
                best = i
              }
            }
          }
          return Int32(best)
        }
      #endif
      if buf.scalarType == .float32 {
        let ptr = raw.assumingMemoryBound(to: Float.self)
        var best = 0
        var bestVal = -Float.infinity
        let step = buf.isCompact ? 1 : (buf.effectiveStrides.last ?? 1)
        for i in 0..<count {
          let v = ptr[i * step]
          if v > bestVal {
            bestVal = v
            best = i
          }
        }
        return Int32(best)
      }
      return 0
    }
  }
}
