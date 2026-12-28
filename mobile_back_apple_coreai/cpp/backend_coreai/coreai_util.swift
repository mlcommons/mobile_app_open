import CoreAI
import Darwin
import Foundation
import IOSurface

enum CoreAIError: LocalizedError {
  case message(String)

  var errorDescription: String? {
    switch self {
    case .message(let msg): return msg
    }
  }
}

private final class AsyncResultBox<T>: @unchecked Sendable {
  var result: Result<T, Error>?
}

// Runs async CoreAI calls off Swift's cooperative thread pool so blocking C ABI
// entry points never starve the pool.
private final class BridgeTaskExecutor: TaskExecutor {
  static let shared = BridgeTaskExecutor()

  private let queue = DispatchQueue(
    label: "com.mlcommons.inference.backend_coreai.bridge",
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

private func runBlocking<T>(
  _ operation: @escaping @Sendable () async throws -> T
) throws -> T {
  let box = AsyncResultBox<T>()
  let semaphore = DispatchSemaphore(value: 0)
  let priority = TaskPriority(rawValue: UInt8(truncatingIfNeeded: qos_class_self().rawValue))
  Task.detached(executorPreference: BridgeTaskExecutor.shared, priority: priority) {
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

private final class TensorBuffer: @unchecked Sendable {
  let name: String
  let shape: [Int]
  let compactStrides: [Int]
  let strides: [Int]
  let scalarType: NDArray.ScalarType
  let mlperfTypeCode: Int32
  let elementBytes: Int
  let elementCount: Int
  let compactByteCount: Int
  let allocByteCount: Int
  let isSampleContiguous: Bool
  let sampleStrideBytes: Int
  let needsUnpack: Bool
  let surface: IOSurface?
  let data: UnsafeMutableRawPointer
  let unpackBuffer: UnsafeMutableRawPointer?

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

  init(name: String, descriptor: NDArrayDescriptor, modelBatch: Int) throws {
    self.name = name
    self.shape = descriptor.shape
    self.scalarType = descriptor.scalarType
    let (typeCode, elemBytes) = try Self.typeInfo(for: descriptor.scalarType)
    self.mlperfTypeCode = typeCode
    self.elementBytes = elemBytes
    let count = max(1, descriptor.shape.reduce(1, *))
    self.elementCount = count
    let compactBytes = count * elemBytes
    self.compactByteCount = compactBytes

    let cStrides = Self.computeCompactStrides(for: descriptor.shape)
    self.compactStrides = cStrides

    let prefStrides = descriptor.preferredStrides
    let usePreferred =
      prefStrides.count == descriptor.shape.count && descriptor.minimumByteCount >= compactBytes
    let resolvedStrides = usePreferred ? prefStrides : []
    self.strides = resolvedStrides
    let allocSize =
      usePreferred
      ? max(descriptor.minimumByteCount, compactBytes, 1)
      : max(compactBytes, 1)
    self.allocByteCount = allocSize

    let isCompact = resolvedStrides.isEmpty || resolvedStrides == cStrides
    if isCompact {
      self.isSampleContiguous = true
      self.sampleStrideBytes = compactBytes / max(1, modelBatch)
    } else if !descriptor.shape.isEmpty && descriptor.shape[0] == modelBatch
      && resolvedStrides.dropFirst().elementsEqual(cStrides.dropFirst())
    {
      self.isSampleContiguous = true
      self.sampleStrideBytes = resolvedStrides[0] * elemBytes
    } else {
      self.isSampleContiguous = false
      self.sampleStrideBytes = compactBytes / max(1, modelBatch)
    }
    self.needsUnpack = !self.isSampleContiguous

    if let surface = IOSurface(properties: [.allocSize: allocSize]),
      surface.allocationSize >= allocSize,
      UInt(bitPattern: surface.baseAddress) % 64 == 0
    {
      self.surface = surface
      self.data = surface.baseAddress
    } else {
      var pointer: UnsafeMutableRawPointer?
      guard posix_memalign(&pointer, 64, allocSize) == 0, let pointer else {
        throw CoreAIError.message("Failed to allocate aligned buffer for \(name)")
      }
      self.surface = nil
      self.data = pointer
    }

    if self.needsUnpack {
      var unpackPtr: UnsafeMutableRawPointer?
      let unpackAlloc = max(compactBytes, 1)
      guard posix_memalign(&unpackPtr, 64, unpackAlloc) == 0, let unpackPtr else {
        if self.surface == nil {
          free(self.data)
        }
        throw CoreAIError.message("Failed to allocate unpack buffer for \(name)")
      }
      memset(unpackPtr, 0, unpackAlloc)
      self.unpackBuffer = unpackPtr
    } else {
      self.unpackBuffer = nil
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
    if let unpackBuffer {
      free(unpackBuffer)
    }
  }

  func unpackToCompact() {
    guard let dstBase = unpackBuffer else { return }
    let rank = shape.count
    if rank == 0 || isSampleContiguous {
      memcpy(dstBase, data, compactByteCount)
      return
    }
    let lastDim = shape[rank - 1]
    if strides[rank - 1] == 1 {
      let rowBytes = lastDim * elementBytes
      let outerCount = elementCount / max(1, lastDim)
      var coord = Array(repeating: 0, count: rank - 1)
      for outer in 0..<outerCount {
        var srcElem = 0
        for d in 0..<(rank - 1) {
          srcElem += coord[d] * strides[d]
        }
        memcpy(
          dstBase.advanced(by: outer * rowBytes),
          data.advanced(by: srcElem * elementBytes),
          rowBytes
        )
        for d in stride(from: rank - 2, through: 0, by: -1) {
          coord[d] += 1
          if coord[d] < shape[d] {
            break
          }
          coord[d] = 0
        }
      }
    } else {
      var coord = Array(repeating: 0, count: rank)
      for idx in 0..<elementCount {
        var srcElem = 0
        for d in 0..<rank {
          srcElem += coord[d] * strides[d]
        }
        memcpy(
          dstBase.advanced(by: idx * elementBytes),
          data.advanced(by: srcElem * elementBytes),
          elementBytes
        )
        for d in stride(from: rank - 1, through: 0, by: -1) {
          coord[d] += 1
          if coord[d] < shape[d] {
            break
          }
          coord[d] = 0
        }
      }
    }
  }

  func packFromCompact(src: UnsafeRawPointer, batchSlot: Int, modelBatch: Int) {
    if isSampleContiguous {
      let sampleBytes = compactByteCount / max(1, modelBatch)
      memcpy(data.advanced(by: batchSlot * sampleStrideBytes), src, sampleBytes)
      return
    }
    let rank = shape.count
    let sampleElems = elementCount / max(1, modelBatch)
    let startOuter = batchSlot * (shape[0] / max(1, modelBatch))
    if rank >= 1 && strides[rank - 1] == 1 {
      let lastDim = shape[rank - 1]
      let rowBytes = lastDim * elementBytes
      let rowsPerSample = sampleElems / max(1, lastDim)
      var coord = Array(repeating: 0, count: rank - 1)
      for row in 0..<rowsPerSample {
        var dstElem = 0
        for d in 0..<(rank - 1) {
          let c = (d == 0) ? (coord[0] + startOuter) : coord[d]
          dstElem += c * strides[d]
        }
        memcpy(
          data.advanced(by: dstElem * elementBytes),
          src.advanced(by: row * rowBytes),
          rowBytes
        )
        for d in stride(from: rank - 2, through: 0, by: -1) {
          coord[d] += 1
          if coord[d] < shape[d] {
            break
          }
          coord[d] = 0
        }
      }
    } else {
      var coord = Array(repeating: 0, count: rank)
      for idx in 0..<sampleElems {
        var dstElem = 0
        for d in 0..<rank {
          let c = (d == 0) ? (coord[0] + startOuter) : coord[d]
          dstElem += c * strides[d]
        }
        memcpy(
          data.advanced(by: dstElem * elementBytes),
          src.advanced(by: idx * elementBytes),
          elementBytes
        )
        for d in stride(from: rank - 1, through: 0, by: -1) {
          coord[d] += 1
          if coord[d] < shape[d] {
            break
          }
          coord[d] = 0
        }
      }
    }
  }

  private static func typeInfo(for scalarType: NDArray.ScalarType) throws -> (Int32, Int) {
    // Matches main.cc CoreAIDataTypeCode:
    // 0 = Float32, 1 = Int32, 2 = Int8, 3 = Uint8, 4 = Float16, 5 = Int64
    switch scalarType {
    case .float32: return (0, 4)
    case .int32: return (1, 4)
    case .int8: return (2, 1)
    case .uint8: return (3, 1)
    case .float16: return (4, 2)
    case .int64: return (5, 8)
    default:
      throw CoreAIError.message("Unsupported CoreAI scalarType: \(scalarType)")
    }
  }
}

@objcMembers
public class CoreAIExecutor: NSObject {
  private let model: AIModel
  private let function: InferenceFunction
  private let batchSize: Int
  private let modelBatch: Int
  private let numChunks: Int
  private let acceleratorLabel: String
  private let inputBuffers: [[TensorBuffer]]
  private let outputBuffers: [[TensorBuffer]]

  public init(
    modelPath: String,
    batchSize: Int,
    acceleratorName: String
  ) throws {
    let url = URL(fileURLWithPath: modelPath)
    let (options, label): (SpecializationOptions, String) = {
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

    let loadModelAndFunction: @Sendable () async throws -> (AIModel, InferenceFunction) = {
      let m = try await AIModel(contentsOf: url, options: options)
      let fnName =
        m.functionNames.contains("main")
        ? "main"
        : (m.functionNames.first ?? "main")
      guard let f = try m.loadFunction(named: fnName) else {
        throw CoreAIError.message("CoreAI function '\(fnName)' not found in \(modelPath)")
      }
      return (m, f)
    }

    let (loadedModel, loadedFn) = try runBlocking {
      do {
        return try await loadModelAndFunction()
      } catch {
        NSLog(
          "CoreAIExecutor: load failed for \(modelPath) (\(error)); clearing AIModelCache entry and retrying"
        )
        try? AIModelCache.default.deleteEntries(for: url)
        return try await loadModelAndFunction()
      }
    }

    let desc = loadedFn.descriptor
    let effectiveBatch = max(1, batchSize)

    var firstDim = 1
    if let firstInName = desc.inputNames.first,
      case .ndArray(let ndDesc) = desc.inputDescriptor(of: firstInName)
    {
      firstDim = max(1, ndDesc.shape.first ?? 1)
    }
    let resolvedModelBatch: Int
    if firstDim > 1 {
      guard effectiveBatch % firstDim == 0 else {
        throw CoreAIError.message(
          "Requested batch_size \(effectiveBatch) is not compatible with model static batch \(firstDim)"
        )
      }
      resolvedModelBatch = firstDim
    } else {
      resolvedModelBatch = 1
    }
    let resolvedChunks = effectiveBatch / resolvedModelBatch

    var allInputs = [[TensorBuffer]]()
    var allOutputs = [[TensorBuffer]]()
    allInputs.reserveCapacity(resolvedChunks)
    allOutputs.reserveCapacity(resolvedChunks)

    for _ in 0..<resolvedChunks {
      var chunkIn = [TensorBuffer]()
      for name in desc.inputNames {
        guard case .ndArray(let ndDesc) = desc.inputDescriptor(of: name) else {
          throw CoreAIError.message("Input '\(name)' is not an NDArray")
        }
        let buf = try TensorBuffer(
          name: name, descriptor: ndDesc, modelBatch: resolvedModelBatch)
        guard buf.elementCount % resolvedModelBatch == 0 else {
          throw CoreAIError.message(
            "Input '\(name)' element count \(buf.elementCount) is not divisible by batch \(resolvedModelBatch)"
          )
        }
        chunkIn.append(buf)
      }
      allInputs.append(chunkIn)

      var chunkOut = [TensorBuffer]()
      for name in desc.outputNames {
        guard case .ndArray(let ndDesc) = desc.outputDescriptor(of: name) else {
          throw CoreAIError.message("Output '\(name)' is not an NDArray")
        }
        let buf = try TensorBuffer(
          name: name, descriptor: ndDesc, modelBatch: resolvedModelBatch)
        guard buf.elementCount % resolvedModelBatch == 0 else {
          throw CoreAIError.message(
            "Output '\(name)' element count \(buf.elementCount) is not divisible by batch \(resolvedModelBatch)"
          )
        }
        chunkOut.append(buf)
      }
      allOutputs.append(chunkOut)
    }

    self.model = loadedModel
    self.function = loadedFn
    self.batchSize = effectiveBatch
    self.modelBatch = resolvedModelBatch
    self.numChunks = resolvedChunks
    self.acceleratorLabel = label
    self.inputBuffers = allInputs
    self.outputBuffers = allOutputs
    super.init()
  }

  public func getAccelerator() -> String {
    return acceleratorLabel
  }

  public func getInputCount() -> Int32 {
    return Int32(inputBuffers.first?.count ?? 0)
  }

  public func getOutputCount() -> Int32 {
    return Int32(outputBuffers.first?.count ?? 0)
  }

  public func getInputTypeAt(_ i: Int) -> Int32 {
    guard !inputBuffers.isEmpty, i >= 0, i < inputBuffers[0].count else { return -1 }
    return inputBuffers[0][i].mlperfTypeCode
  }

  public func getInputSizeAt(_ i: Int) -> Int {
    guard !inputBuffers.isEmpty, i >= 0, i < inputBuffers[0].count else { return 0 }
    return inputBuffers[0][i].elementCount / modelBatch
  }

  public func getOutputTypeAt(_ i: Int) -> Int32 {
    guard !outputBuffers.isEmpty, i >= 0, i < outputBuffers[0].count else { return -1 }
    return outputBuffers[0][i].mlperfTypeCode
  }

  public func getOutputSizeAt(_ i: Int) -> Int {
    guard !outputBuffers.isEmpty, i >= 0, i < outputBuffers[0].count else { return 0 }
    return outputBuffers[0][i].elementCount / modelBatch
  }

  public func getOutputRankAt(_ i: Int) -> Int {
    guard !outputBuffers.isEmpty, i >= 0, i < outputBuffers[0].count else { return 0 }
    return outputBuffers[0][i].shape.count
  }

  public func getOutputDimAt(_ i: Int, dim: Int) -> Int {
    guard !outputBuffers.isEmpty, i >= 0, i < outputBuffers[0].count else { return 0 }
    let shape = outputBuffers[0][i].shape
    guard dim >= 0, dim < shape.count else { return 0 }
    return shape[dim]
  }

  public func setInputData(_ data: UnsafeRawPointer?, at i: Int, batchIndex: Int) -> Bool {
    guard let data,
      batchIndex >= 0, batchIndex < batchSize,
      !inputBuffers.isEmpty, i >= 0, i < inputBuffers[0].count
    else { return false }
    let chunk = batchIndex / modelBatch
    let slot = batchIndex % modelBatch
    let buf = inputBuffers[chunk][i]
    if let surface = buf.surface {
      guard surface.lock(options: [], seed: nil) == 0 else { return false }
      buf.packFromCompact(src: data, batchSlot: slot, modelBatch: modelBatch)
      surface.unlock(options: [], seed: nil)
    } else {
      buf.packFromCompact(src: data, batchSlot: slot, modelBatch: modelBatch)
    }
    return true
  }

  public func getOutputData(
    _ data: UnsafeMutablePointer<UnsafeMutableRawPointer?>?,
    at i: Int,
    batchIndex: Int
  ) -> Bool {
    guard let data,
      batchIndex >= 0, batchIndex < batchSize,
      !outputBuffers.isEmpty, i >= 0, i < outputBuffers[0].count
    else { return false }
    let chunk = batchIndex / modelBatch
    let slot = batchIndex % modelBatch
    let buf = outputBuffers[chunk][i]
    if buf.needsUnpack, let unpackPtr = buf.unpackBuffer {
      let sampleBytes = buf.compactByteCount / modelBatch
      data.pointee = unpackPtr.advanced(by: slot * sampleBytes)
    } else {
      data.pointee = buf.data.advanced(by: slot * buf.sampleStrideBytes)
    }
    return true
  }

  private static func runSingle(
    fn: InferenceFunction,
    inBufs: [TensorBuffer],
    outBufs: [TensorBuffer]
  ) async throws {
    var inputViews = InferenceFunction.Inputs()
    for buf in inBufs {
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
          for: buf.name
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
          for: buf.name
        )
      }
    }

    var outputViews = InferenceFunction.MutableViews()
    for buf in outBufs {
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
          for: buf.name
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
          for: buf.name
        )
      }
    }
    _ = try await fn.run(inputs: inputViews, outputViews: consume outputViews)
    // Synchronize IOSurface-backed outputs for CPU reads while leaving them
    // unlocked for subsequent fn.run calls, and unpack strided outputs.
    for buf in outBufs {
      if let surface = buf.surface {
        surface.lock(options: .readOnly, seed: nil)
        if buf.needsUnpack {
          buf.unpackToCompact()
        }
        surface.unlock(options: .readOnly, seed: nil)
      } else if buf.needsUnpack {
        buf.unpackToCompact()
      }
    }
  }

  public func issueQueries() -> Bool {
    do {
      let fn = self.function
      let allInputs = self.inputBuffers
      let allOutputs = self.outputBuffers
      let chunks = self.numChunks
      try runBlocking {
        for chunk in 0..<chunks {
          try await Self.runSingle(fn: fn, inBufs: allInputs[chunk], outBufs: allOutputs[chunk])
        }
      }
      return true
    } catch {
      NSLog("CoreAIExecutor issueQueries failed: \(error)")
      return false
    }
  }

  public func flushQueries() -> Bool {
    return true
  }
}
