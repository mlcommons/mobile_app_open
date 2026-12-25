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
  let scalarType: NDArray.ScalarType
  let mlperfTypeCode: Int32
  let elementCount: Int
  let byteCount: Int
  let surface: IOSurface?
  let data: UnsafeMutableRawPointer

  init(name: String, descriptor: NDArrayDescriptor) throws {
    self.name = name
    self.shape = descriptor.shape
    self.scalarType = descriptor.scalarType
    let (typeCode, elementBytes) = try Self.typeInfo(for: descriptor.scalarType)
    self.mlperfTypeCode = typeCode
    let count = max(1, descriptor.shape.reduce(1, *))
    self.elementCount = count
    let bytes = count * elementBytes
    self.byteCount = bytes

    let allocSize = max(bytes, 1)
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

    let loadedModel = try runBlocking {
      try await AIModel(contentsOf: url, options: options)
    }
    let fnName =
      loadedModel.functionNames.contains("main")
      ? "main"
      : (loadedModel.functionNames.first ?? "main")
    guard let loadedFn = try loadedModel.loadFunction(named: fnName) else {
      throw CoreAIError.message("CoreAI function '\(fnName)' not found in \(modelPath)")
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
        let buf = try TensorBuffer(name: name, descriptor: ndDesc)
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
        let buf = try TensorBuffer(name: name, descriptor: ndDesc)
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

  public func setInputData(_ data: UnsafeRawPointer?, at i: Int, batchIndex: Int) -> Bool {
    guard let data,
      batchIndex >= 0, batchIndex < batchSize,
      !inputBuffers.isEmpty, i >= 0, i < inputBuffers[0].count
    else { return false }
    let chunk = batchIndex / modelBatch
    let slot = batchIndex % modelBatch
    let buf = inputBuffers[chunk][i]
    let sampleBytes = buf.byteCount / modelBatch
    let dst = buf.data.advanced(by: slot * sampleBytes)
    if let surface = buf.surface {
      guard surface.lock(options: [], seed: nil) == 0 else { return false }
      memcpy(dst, data, sampleBytes)
      surface.unlock(options: [], seed: nil)
    } else {
      memcpy(dst, data, sampleBytes)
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
    let sampleBytes = buf.byteCount / modelBatch
    data.pointee = buf.data.advanced(by: slot * sampleBytes)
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
              shape: buf.shape
            ),
            borrowing: inBufs
          ),
          for: buf.name
        )
      } else {
        let bytes = RawSpan(_unsafeStart: buf.data, byteCount: buf.byteCount)
        inputViews.insert(
          _overrideLifetime(
            NDArray.RawView(
              bytes: bytes,
              scalarType: buf.scalarType,
              shape: buf.shape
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
              shape: buf.shape
            ),
            borrowing: outBufs
          ),
          for: buf.name
        )
      } else {
        let bytes = MutableRawSpan(_unsafeStart: buf.data, byteCount: buf.byteCount)
        outputViews.insert(
          _overrideLifetime(
            NDArray.MutableRawView(
              mutableBytes: bytes,
              scalarType: buf.scalarType,
              shape: buf.shape
            ),
            borrowing: outBufs
          ),
          for: buf.name
        )
      }
    }
    _ = try await fn.run(inputs: inputViews, outputViews: consume outputViews)
    // Synchronize IOSurface-backed outputs for CPU reads while leaving them
    // unlocked for subsequent fn.run calls.
    for buf in outBufs {
      if let surface = buf.surface {
        surface.lock(options: .readOnly, seed: nil)
        surface.unlock(options: .readOnly, seed: nil)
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
