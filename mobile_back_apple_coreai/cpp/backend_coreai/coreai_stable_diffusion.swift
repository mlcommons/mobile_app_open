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

import Accelerate
import CoreAI
import Darwin
import Foundation
import IOSurface

private final class SDAsyncResultBox<T>: @unchecked Sendable {
  var result: Result<T, Error>?
}

private final class SDBridgeTaskExecutor: TaskExecutor {
  static let shared = SDBridgeTaskExecutor()

  private let queue = DispatchQueue(
    label: "com.mlcommons.inference.backend_coreai.sd_bridge",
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

private func sdRunBlocking<T>(
  _ operation: @escaping @Sendable () async throws -> T
) throws -> T {
  let box = SDAsyncResultBox<T>()
  let semaphore = DispatchSemaphore(value: 0)
  let priority = TaskPriority(rawValue: UInt8(truncatingIfNeeded: qos_class_self().rawValue))
  Task.detached(executorPreference: SDBridgeTaskExecutor.shared, priority: priority) {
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

private final class SDTensorBuffer: @unchecked Sendable {
  let name: String
  let shape: [Int]
  let strides: [Int]
  let compactStrides: [Int]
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
      throw CoreAIError.message("Unsupported SD scalarType: \(descriptor.scalarType)")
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
        throw CoreAIError.message("Failed to allocate SD buffer for \(name)")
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

  func writeFloats(_ values: [Float]) {
    precondition(values.count == elementCount)
    writeRaw { dst in
      if scalarType == .float16 {
        if isCompact {
          values.withUnsafeBufferPointer { src in
            CoreAIStableDiffusion.floatToHalf(src.baseAddress!, dst, elementCount)
          }
        } else {
          var halves = [UInt16](repeating: 0, count: elementCount)
          values.withUnsafeBufferPointer { src in
            halves.withUnsafeMutableBytes { tmp in
              CoreAIStableDiffusion.floatToHalf(src.baseAddress!, tmp.baseAddress!, elementCount)
            }
          }
          let outPtr = dst.assumingMemoryBound(to: UInt16.self)
          let rank = shape.count
          if rank > 0 && strides[rank - 1] == 1 {
            let rowLen = shape[rank - 1]
            let rowCount = elementCount / max(1, rowLen)
            let rowBytes = rowLen * MemoryLayout<UInt16>.size
            var coord = Array(repeating: 0, count: rank - 1)
            halves.withUnsafeBufferPointer { src in
              for r in 0..<rowCount {
                var offset = 0
                for d in 0..<(rank - 1) { offset += coord[d] * strides[d] }
                memcpy(outPtr.advanced(by: offset), src.baseAddress!.advanced(by: r * rowLen), rowBytes)
                for d in stride(from: rank - 2, through: 0, by: -1) {
                  coord[d] += 1
                  if coord[d] < shape[d] { break }
                  coord[d] = 0
                }
              }
            }
          } else {
            var coord = Array(repeating: 0, count: rank)
            for n in 0..<elementCount {
              var offset = 0
              for d in 0..<rank { offset += coord[d] * strides[d] }
              outPtr[offset] = halves[n]
              for d in stride(from: rank - 1, through: 0, by: -1) {
                coord[d] += 1
                if coord[d] < shape[d] { break }
                coord[d] = 0
              }
            }
          }
        }
      } else if scalarType == .float32 {
        values.withUnsafeBufferPointer { src in
          if isCompact {
            memcpy(dst, src.baseAddress!, elementCount * MemoryLayout<Float>.size)
          } else {
            let outPtr = dst.assumingMemoryBound(to: Float.self)
            let rank = shape.count
            var coord = Array(repeating: 0, count: rank)
            for n in 0..<elementCount {
              var offset = 0
              for d in 0..<rank { offset += coord[d] * strides[d] }
              outPtr[offset] = src[n]
              for d in stride(from: rank - 1, through: 0, by: -1) {
                coord[d] += 1
                if coord[d] < shape[d] { break }
                coord[d] = 0
              }
            }
          }
        }
      }
    }
  }

  func readFloats() -> [Float] {
    var result = [Float](repeating: 0, count: elementCount)
    if let surface {
      surface.lock(options: .readOnly, seed: nil)
    }
    defer {
      if let surface {
        surface.unlock(options: .readOnly, seed: nil)
      }
    }
    if scalarType == .float16 {
      let src = data.assumingMemoryBound(to: UInt16.self)
      if isCompact {
        result.withUnsafeMutableBufferPointer { dst in
          var inBuf = vImage_Buffer(
            data: UnsafeMutableRawPointer(mutating: src), height: 1,
            width: vImagePixelCount(elementCount), rowBytes: elementCount * 2)
          var outBuf = vImage_Buffer(
            data: dst.baseAddress, height: 1,
            width: vImagePixelCount(elementCount),
            rowBytes: elementCount * MemoryLayout<Float>.size)
          vImageConvert_Planar16FtoPlanarF(&inBuf, &outBuf, vImage_Flags(kvImageNoFlags))
        }
      } else {
        var halves = [UInt16](repeating: 0, count: elementCount)
        let rank = shape.count
        var coord = Array(repeating: 0, count: rank)
        for n in 0..<elementCount {
          var offset = 0
          for d in 0..<rank { offset += coord[d] * strides[d] }
          halves[n] = src[offset]
          for d in stride(from: rank - 1, through: 0, by: -1) {
            coord[d] += 1
            if coord[d] < shape[d] { break }
            coord[d] = 0
          }
        }
        halves.withUnsafeMutableBytes { raw in
          result.withUnsafeMutableBufferPointer { dst in
            var inBuf = vImage_Buffer(
              data: raw.baseAddress, height: 1,
              width: vImagePixelCount(elementCount), rowBytes: elementCount * 2)
            var outBuf = vImage_Buffer(
              data: dst.baseAddress, height: 1,
              width: vImagePixelCount(elementCount),
              rowBytes: elementCount * MemoryLayout<Float>.size)
            vImageConvert_Planar16FtoPlanarF(&inBuf, &outBuf, vImage_Flags(kvImageNoFlags))
          }
        }
      }
    } else if scalarType == .float32 {
      let src = data.assumingMemoryBound(to: Float.self)
      if isCompact {
        for i in 0..<elementCount { result[i] = src[i] }
      } else {
        let rank = shape.count
        var coord = Array(repeating: 0, count: rank)
        for n in 0..<elementCount {
          var offset = 0
          for d in 0..<rank { offset += coord[d] * strides[d] }
          result[n] = src[offset]
          for d in stride(from: rank - 1, through: 0, by: -1) {
            coord[d] += 1
            if coord[d] < shape[d] { break }
            coord[d] = 0
          }
        }
      }
    }
    return result
  }
}

private final class SDLoadedStage: @unchecked Sendable {
  let model: AIModel
  let function: InferenceFunction
  let inputs: [String: SDTensorBuffer]
  let outputs: [String: SDTensorBuffer]

  init(url: URL, options: SpecializationOptions) throws {
    let loadFn: @Sendable () async throws -> (AIModel, InferenceFunction) = {
      let m = try await AIModel(contentsOf: url, options: options)
      let fnName = m.functionNames.contains("main") ? "main" : (m.functionNames.first ?? "main")
      guard let f = try m.loadFunction(named: fnName) else {
        throw CoreAIError.message("Function '\(fnName)' not found in \(url.path)")
      }
      return (m, f)
    }
    let (loadedModel, loadedFn) = try sdRunBlocking {
      do {
        return try await loadFn()
      } catch {
        NSLog(
          "CoreAIStableDiffusion: load failed for \(url.path) (\(error)); clearing cache and retrying"
        )
        try? AIModelCache.default.deleteEntries(for: url)
        return try await loadFn()
      }
    }
    self.model = loadedModel
    self.function = loadedFn

    let desc = loadedFn.descriptor
    var inMap: [String: SDTensorBuffer] = [:]
    for name in desc.inputNames {
      guard case .ndArray(let ndDesc) = desc.inputDescriptor(of: name) else {
        throw CoreAIError.message("Input '\(name)' in \(url.lastPathComponent) is not an NDArray")
      }
      inMap[name] = try SDTensorBuffer(name: name, descriptor: ndDesc)
    }
    var outMap: [String: SDTensorBuffer] = [:]
    for name in desc.outputNames {
      guard case .ndArray(let ndDesc) = desc.outputDescriptor(of: name) else {
        throw CoreAIError.message("Output '\(name)' in \(url.lastPathComponent) is not an NDArray")
      }
      outMap[name] = try SDTensorBuffer(name: name, descriptor: ndDesc)
    }
    self.inputs = inMap
    self.outputs = outMap
  }

  func run() async throws {
    let inBufs = Array(inputs.values)
    let outBufs = Array(outputs.values)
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
    _ = try await function.run(inputs: inputViews, outputViews: consume outputViews)
  }
}

/// Stable Diffusion 1.5 text-to-image pipeline on Apple CoreAI.
@objcMembers
public class CoreAIStableDiffusion: NSObject, @unchecked Sendable {
  static let latentChannels = 4
  static let latentSize = 64
  static let latentCount = latentChannels * latentSize * latentSize  // 16384
  static let sequenceLength = 77
  static let hiddenSize = 768
  static let imageSize = 512
  public static let guidanceScale: Float = 7.5
  static let vaeScale: Float = 0.18215

  private let textEncoder: SDLoadedStage
  private let unet: SDLoadedStage
  private let vae: SDLoadedStage
  private let acceleratorLabel: String
  private let numSteps: Int
  private let timesteps: [Int]
  private let alphaCumulative: [Float]

  private var unconditionalTokens: [Int32]
  private var conditionalTokens: [Int32]
  private var contextFloats: [Float]
  private var latent: [Float]
  private var sampleFloats: [Float]
  private var timestepFloats: [Float]
  private let output: UnsafeMutablePointer<Float>
  private let outputCount = CoreAIStableDiffusion.imageSize * CoreAIStableDiffusion.imageSize * 3

  public init(
    directory: String,
    textEncoderName: String,
    unetName: String,
    decoderName: String,
    acceleratorName: String,
    numSteps: Int
  ) throws {
    guard numSteps > 0, numSteps <= 1000 else {
      throw CoreAIError.message("Invalid Stable Diffusion numSteps: \(numSteps)")
    }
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

    func loadStage(_ name: String, role: String) throws -> SDLoadedStage {
      let url = URL(fileURLWithPath: directory).appendingPathComponent(name)
      guard FileManager.default.fileExists(atPath: url.path) else {
        throw CoreAIError.message("Missing Stable Diffusion \(role) model at \(url.path)")
      }
      return try SDLoadedStage(url: url, options: options)
    }

    self.textEncoder = try loadStage(textEncoderName, role: "text encoder")
    self.unet = try loadStage(unetName, role: "UNet")
    self.vae = try loadStage(decoderName, role: "VAE decoder")
    self.acceleratorLabel = label
    self.numSteps = numSteps
    self.timesteps = Self.makeTimesteps(numSteps: numSteps)
    self.alphaCumulative = Self.makeAlphaCumulative()

    let seq = Self.sequenceLength
    var uncond = [Int32](repeating: 49407, count: seq)
    uncond[0] = 49406
    self.unconditionalTokens = uncond
    self.conditionalTokens = [Int32](repeating: 0, count: seq)
    self.contextFloats = [Float](repeating: 0, count: 2 * Self.hiddenSize * seq)
    self.latent = [Float](repeating: 0, count: Self.latentCount)
    self.sampleFloats = [Float](repeating: 0, count: 2 * Self.latentCount)
    self.timestepFloats = [Float](repeating: 0, count: 2)
    self.output = UnsafeMutablePointer<Float>.allocate(capacity: outputCount)
    self.output.initialize(repeating: 0, count: outputCount)
    super.init()
  }

  deinit {
    output.deallocate()
  }

  public func getAccelerator() -> String { return acceleratorLabel }
  public func getOutputCount() -> Int { return outputCount }
  public func getOutputData() -> UnsafeMutablePointer<Float> { return output }

  public func generate(inputIds: UnsafePointer<Int32>, noise: UnsafePointer<Float>) -> Bool {
    let seq = Self.sequenceLength
    for i in 0..<seq { conditionalTokens[i] = inputIds[i] }
    for i in 0..<Self.latentCount { latent[i] = noise[i] }

    do {
      try sdRunBlocking {
        try await self.encodePromptsAsync()
        try await self.diffuseAsync()
        try await self.decodeAsync()
      }
      return true
    } catch {
      NSLog("CoreAIStableDiffusion query failed: \(error)")
      return false
    }
  }

  private func encodePromptsAsync() async throws {
    let seq = Self.sequenceLength
    let hidden = Self.hiddenSize
    guard let inBuf = textEncoder.inputs["input_ids"],
      let outBuf = textEncoder.outputs["last_hidden_state"],
      let ctxBuf = unet.inputs["encoder_hidden_states"]
    else {
      throw CoreAIError.message("Missing expected Stable Diffusion text encoder / UNet tensors")
    }

    for (index, tokens) in [unconditionalTokens, conditionalTokens].enumerated() {
      inBuf.writeRaw { ptr in
        let step = inBuf.isCompact ? 1 : (inBuf.strides.last ?? 1)
        if inBuf.scalarType == .float32 {
          let dst = ptr.assumingMemoryBound(to: Float.self)
          for i in 0..<seq { dst[i * step] = Float(tokens[i]) }
        } else if inBuf.scalarType == .float16 {
          #if arch(arm64)
            let dst = ptr.assumingMemoryBound(to: Float16.self)
            for i in 0..<seq { dst[i * step] = Float16(tokens[i]) }
          #else
            var f = tokens.map { Float($0) }
            if inBuf.isCompact {
              f.withUnsafeBufferPointer { Self.floatToHalf($0.baseAddress!, ptr, seq) }
            }
          #endif
        } else {
          let dst = ptr.assumingMemoryBound(to: Int32.self)
          for i in 0..<seq { dst[i * step] = tokens[i] }
        }
      }
      try await textEncoder.run()
      let values = outBuf.readFloats()  // [1, 77, 768]
      let base = index * hidden * seq
      for s in 0..<seq {
        for c in 0..<hidden {
          contextFloats[base + c * seq + s] = values[s * hidden + c]
        }
      }
    }

    ctxBuf.writeFloats(contextFloats)
  }

  private func diffuseAsync() async throws {
    let count = Self.latentCount
    guard let sampleBuf = unet.inputs["sample"],
      let tsBuf = unet.inputs["timestep"],
      let noiseOutBuf = unet.outputs["noise_pred"]
    else {
      throw CoreAIError.message("Missing expected Stable Diffusion UNet tensors")
    }

    for i in stride(from: timesteps.count - 1, through: 0, by: -1) {
      let t = timesteps[i]
      for k in 0..<count {
        sampleFloats[k] = latent[k]
        sampleFloats[count + k] = latent[k]
      }
      sampleBuf.writeFloats(sampleFloats)
      timestepFloats[0] = Float(t)
      timestepFloats[1] = Float(t)
      tsBuf.writeFloats(timestepFloats)

      try await unet.run()
      let eps = noiseOutBuf.readFloats()
      let aT = alphaCumulative[t]
      let aPrev: Float = i == 0 ? 1.0 : alphaCumulative[timesteps[i - 1]]
      Self.applyDDIMStep(latent: &latent, eps: eps, alphaT: aT, alphaPrev: aPrev)
    }
  }

  private func decodeAsync() async throws {
    guard let zBuf = vae.inputs["z"], let imgBuf = vae.outputs["image"] else {
      throw CoreAIError.message("Missing expected Stable Diffusion VAE tensors")
    }
    let scaled = latent.map { $0 / Self.vaeScale }
    zBuf.writeFloats(scaled)
    try await vae.run()
    let values = imgBuf.readFloats()  // [1, 3, 512, 512]
    let size = Self.imageSize
    for y in 0..<size {
      for x in 0..<size {
        for c in 0..<3 {
          let v = values[(c * size + y) * size + x]
          output[(y * size + x) * 3 + c] = min(1.0, max(-1.0, v))
        }
      }
    }
  }

  public static func makeTimesteps(numSteps: Int) -> [Int] {
    var steps: [Int] = []
    var t = 1
    while t < 1000 {
      steps.append(t)
      t += 1000 / numSteps
    }
    return steps
  }

  public static func applyDDIMStep(
    latent: inout [Float], eps: [Float], alphaT: Float, alphaPrev: Float,
    guidanceScale: Float = CoreAIStableDiffusion.guidanceScale
  ) {
    let count = latent.count
    let sqrtOneMinusAT = (1 - alphaT).squareRoot()
    let sqrtAT = alphaT.squareRoot()
    let sqrtOneMinusAPrev = (1 - alphaPrev).squareRoot()
    let sqrtAPrev = alphaPrev.squareRoot()
    for k in 0..<count {
      let u = eps[k]
      let e = u + guidanceScale * (eps[count + k] - u)
      let predX0 = (latent[k] - sqrtOneMinusAT * e) / sqrtAT
      latent[k] = sqrtOneMinusAPrev * e + sqrtAPrev * predX0
    }
  }

  public static func makeAlphaCumulative() -> [Float] {
    let n = 1000
    let start = 0.00085.squareRoot()
    let end = 0.012.squareRoot()
    var result = [Float](repeating: 0, count: n)
    var product = 1.0
    for i in 0..<n {
      let root = start + (end - start) * Double(i) / Double(n - 1)
      product *= 1.0 - root * root
      result[i] = Float(product)
    }
    return result
  }

  static func floatToHalf(
    _ source: UnsafePointer<Float>, _ destination: UnsafeMutableRawPointer, _ count: Int
  ) {
    var src = vImage_Buffer(
      data: UnsafeMutableRawPointer(mutating: source), height: 1, width: vImagePixelCount(count),
      rowBytes: count * MemoryLayout<Float>.size)
    var dst = vImage_Buffer(
      data: destination, height: 1, width: vImagePixelCount(count), rowBytes: count * 2)
    vImageConvert_PlanarFtoPlanar16F(&src, &dst, vImage_Flags(kvImageNoFlags))
  }
}
