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
import CoreML
import Foundation

/// Stable Diffusion 1.5 text-to-image pipeline on Core ML.
///
/// Three fp16 models (see mobile_back_apple/models/README.md): a CLIP text encoder, a batch-2 UNet
/// (unconditional + conditional prompt in one call) and a VAE decoder. The scheduler is the DDIM
/// variant used by the TFLite and QTI backends (20 steps, guidance 7.5, eta = 0), so results are
/// comparable. The initial noise is produced by the caller so that it matches the other backends.
@available(iOS 16.0, macOS 13.0, *)
@objc
public class CoreMLStableDiffusion: NSObject {
  static let latentChannels = 4
  static let latentSize = 64
  static let latentCount = latentChannels * latentSize * latentSize  // 16384
  static let sequenceLength = 77
  static let hiddenSize = 768
  static let imageSize = 512
  public static let guidanceScale: Float = 7.5
  static let vaeScale: Float = 0.18215

  private let textEncoder: MLModel
  private let unet: MLModel
  private let vae: MLModel
  private let accelerator: MLCommonsComputationUnit
  private let numSteps: Int
  private let timesteps: [Int]
  private let alphaCumulative: [Float]

  private let conditionalTokens: MLMultiArray
  private let unconditionalTokens: MLMultiArray
  private let sample: MLMultiArray  // [2, 4, 64, 64] fp16
  private let timestepArray: MLMultiArray  // [2] fp16
  private let context: MLMultiArray  // [2, 768, 1, 77] fp16
  private let vaeInput: MLMultiArray  // [1, 4, 64, 64] fp16
  private let unetInput: MLDictionaryFeatureProvider
  private let vaeFeatures: MLDictionaryFeatureProvider

  private let output: UnsafeMutablePointer<Float>
  private let outputCount = CoreMLStableDiffusion.imageSize * CoreMLStableDiffusion.imageSize * 3

  /// - Parameters:
  ///   - directory: directory with the three `.mlpackage` models.
  @objc
  public init(
    directory: UnsafePointer<CChar>, textEncoderName: UnsafePointer<CChar>,
    unetName: UnsafePointer<CChar>, decoderName: UnsafePointer<CChar>,
    acceleratorName: UnsafePointer<CChar>, numSteps: Int
  ) throws {
    guard let dir = String(validatingUTF8: directory),
      let textName = String(validatingUTF8: textEncoderName),
      let unetFile = String(validatingUTF8: unetName),
      let decoderFile = String(validatingUTF8: decoderName), numSteps > 0, numSteps <= 1000
    else {
      throw MLError(message: "Invalid Stable Diffusion model configuration")
    }

    let config = MLModelConfiguration()
    var unit = MLCommonsComputationUnit(unitName: .cpuAndNeuralEngine)
    if let name = String(validatingUTF8: acceleratorName),
      let unitName = ComputationUnitNameEnum(rawValue: name)
    {
      unit = MLCommonsComputationUnit(unitName: unitName)
    }
    config.computeUnits = unit.computeUnits
    self.accelerator = unit

    func load(_ name: String, role: String) throws -> MLModel {
      let url = URL(fileURLWithPath: dir).appendingPathComponent(name)
      guard FileManager.default.fileExists(atPath: url.path) else {
        throw MLError(message: "Missing Stable Diffusion \(role) model at \(url.path)")
      }
      do {
        return try CoreMLExecutor.loadModel(at: url, configuration: config)
      } catch {
        throw MLError(message: "Stable Diffusion \(role) (\(name)): \(error.localizedDescription)")
      }
    }
    // Load one model at a time: compiling several large models back to back is what makes the ANE
    // compiler helper fail (see handover section 12/13).
    self.textEncoder = try load(textName, role: "text encoder")
    self.unet = try load(unetFile, role: "UNet")
    self.vae = try load(decoderFile, role: "VAE decoder")
    self.numSteps = numSteps

    self.timesteps = CoreMLStableDiffusion.makeTimesteps(numSteps: numSteps)
    self.alphaCumulative = CoreMLStableDiffusion.makeAlphaCumulative()

    let seq = CoreMLStableDiffusion.sequenceLength
    let tokenShape = [1, seq] as [NSNumber]
    self.conditionalTokens = try MLMultiArray(shape: tokenShape, dataType: .int32)
    self.unconditionalTokens = try MLMultiArray(shape: tokenShape, dataType: .int32)
    let uncond = unconditionalTokens.dataPointer.assumingMemoryBound(to: Int32.self)
    for i in 0..<seq { uncond[i] = 49407 }
    uncond[0] = 49406

    let latent = CoreMLStableDiffusion.latentSize
    let channels = CoreMLStableDiffusion.latentChannels
    self.sample = try MLMultiArray(
      shape: [2, channels, latent, latent] as [NSNumber], dataType: .float16)
    self.timestepArray = try MLMultiArray(shape: [2], dataType: .float16)
    self.context = try MLMultiArray(
      shape: [2, CoreMLStableDiffusion.hiddenSize, 1, seq] as [NSNumber], dataType: .float16)
    self.vaeInput = try MLMultiArray(
      shape: [1, channels, latent, latent] as [NSNumber], dataType: .float16)
    guard CoreMLStableDiffusion.isContiguous(sample), CoreMLStableDiffusion.isContiguous(context),
      CoreMLStableDiffusion.isContiguous(vaeInput),
      CoreMLStableDiffusion.isContiguous(timestepArray)
    else {
      throw MLError(message: "Unexpected MLMultiArray layout")
    }
    self.unetInput = try MLDictionaryFeatureProvider(dictionary: [
      "sample": MLFeatureValue(multiArray: sample),
      "timestep": MLFeatureValue(multiArray: timestepArray),
      "encoder_hidden_states": MLFeatureValue(multiArray: context),
    ])
    self.vaeFeatures = try MLDictionaryFeatureProvider(dictionary: [
      "z": MLFeatureValue(multiArray: vaeInput)
    ])
    self.output = UnsafeMutablePointer<Float>.allocate(capacity: outputCount)
    self.output.initialize(repeating: 0, count: outputCount)
    super.init()
  }

  deinit {
    output.deallocate()
  }

  @objc
  public func getAccelerator() -> UnsafePointer<CChar>? {
    let name = accelerator.computationUnitName.rawValue
    let cs = (name as NSString).utf8String
    return UnsafePointer<Int8>(cs)
  }

  @objc
  public func getOutputCount() -> Int { return outputCount }

  @objc
  public func getOutputData() -> UnsafeMutablePointer<Float> { return output }

  /// Generates one image. `inputIds` holds 77 int32 CLIP ids, `noise` the 4x64x64 float32 initial
  /// latent. The result is available through `getOutputData()` as float32 NHWC in [-1, 1].
  @objc
  public func generate(inputIds: UnsafePointer<Int32>, noise: UnsafePointer<Float>) -> Bool {
    return autoreleasepool {
      do {
        try encodePrompts(inputIds)
        var latent = [Float](
          UnsafeBufferPointer(start: noise, count: CoreMLStableDiffusion.latentCount))
        try diffuse(&latent)
        try decode(latent)
        return true
      } catch {
        NSLog("Stable Diffusion query failed: \(error)")
        return false
      }
    }
  }

  private func encodePrompts(_ inputIds: UnsafePointer<Int32>) throws {
    let seq = CoreMLStableDiffusion.sequenceLength
    let hidden = CoreMLStableDiffusion.hiddenSize
    let cond = conditionalTokens.dataPointer.assumingMemoryBound(to: Int32.self)
    for i in 0..<seq { cond[i] = inputIds[i] }

    // Output of the text encoder is [1, 77, 768]; the UNet wants [768, 1, 77] per prompt.
    var contextFloats = [Float](repeating: 0, count: 2 * hidden * seq)
    for (index, tokens) in [unconditionalTokens, conditionalTokens].enumerated() {
      let features = try MLDictionaryFeatureProvider(dictionary: [
        "input_ids": MLFeatureValue(multiArray: tokens)
      ])
      let result = try textEncoder.prediction(from: features)
      guard let states = result.featureValue(for: "last_hidden_state")?.multiArrayValue else {
        throw MLError(message: "Missing last_hidden_state")
      }
      let values = CoreMLStableDiffusion.readFloats(states)  // [1, 77, 768] row-major
      let base = index * hidden * seq
      for s in 0..<seq {
        for c in 0..<hidden {
          contextFloats[base + c * seq + s] = values[s * hidden + c]
        }
      }
    }
    contextFloats.withUnsafeBufferPointer { src in
      CoreMLStableDiffusion.floatToHalf(src.baseAddress!, context.dataPointer, src.count)
    }
  }

  private func diffuse(_ latent: inout [Float]) throws {
    let count = CoreMLStableDiffusion.latentCount
    var sampleFloats = [Float](repeating: 0, count: 2 * count)
    var timestepFloats = [Float](repeating: 0, count: 2)
    for i in stride(from: timesteps.count - 1, through: 0, by: -1) {
      try autoreleasepool {
        let t = timesteps[i]
        for k in 0..<count {
          sampleFloats[k] = latent[k]
          sampleFloats[count + k] = latent[k]
        }
        sampleFloats.withUnsafeBufferPointer {
          CoreMLStableDiffusion.floatToHalf($0.baseAddress!, sample.dataPointer, $0.count)
        }
        timestepFloats[0] = Float(t)
        timestepFloats[1] = Float(t)
        timestepFloats.withUnsafeBufferPointer {
          CoreMLStableDiffusion.floatToHalf($0.baseAddress!, timestepArray.dataPointer, $0.count)
        }

        let result = try unet.prediction(from: unetInput)
        guard let noisePred = result.featureValue(for: "noise_pred")?.multiArrayValue else {
          throw MLError(message: "Missing noise_pred")
        }
        let eps = CoreMLStableDiffusion.readFloats(noisePred)  // [2, 4, 64, 64] row-major

        let aT = alphaCumulative[t]
        let aPrev: Float = i == 0 ? 1.0 : alphaCumulative[timesteps[i - 1]]
        CoreMLStableDiffusion.applyDDIMStep(
          latent: &latent, eps: eps, alphaT: aT, alphaPrev: aPrev)
      }
    }
  }

  private func decode(_ latent: [Float]) throws {
    let scaled = latent.map { $0 / CoreMLStableDiffusion.vaeScale }
    scaled.withUnsafeBufferPointer {
      CoreMLStableDiffusion.floatToHalf($0.baseAddress!, vaeInput.dataPointer, $0.count)
    }
    let result = try vae.prediction(from: vaeFeatures)
    guard let image = result.featureValue(for: "image")?.multiArrayValue else {
      throw MLError(message: "Missing image")
    }
    let values = CoreMLStableDiffusion.readFloats(image)  // [1, 3, 512, 512]
    let size = CoreMLStableDiffusion.imageSize
    // NCHW -> NHWC, clamped to [-1, 1] (the consumer scales (v + 1) / 2 * 255 without clamping).
    for y in 0..<size {
      for x in 0..<size {
        for c in 0..<3 {
          let v = values[(c * size + y) * size + x]
          output[(y * size + x) * 3 + c] = min(1.0, max(-1.0, v))
        }
      }
    }
  }

  // Same timesteps as the TFLite pipeline: 1, 1 + delta, ... (< 1000), delta = 1000 / steps.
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
    guidanceScale: Float = CoreMLStableDiffusion.guidanceScale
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

  // alpha_cumprod of the SD 1.5 "scaled linear" schedule: betas = linspace(sqrt(0.00085),
  // sqrt(0.012), 1000)^2, alpha_cum = cumprod(1 - betas).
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

  static func isContiguous(_ array: MLMultiArray) -> Bool {
    var expected = 1
    for i in stride(from: array.shape.count - 1, through: 0, by: -1) {
      let dim = array.shape[i].intValue
      if dim > 1 && array.strides[i].intValue != expected { return false }
      expected *= dim
    }
    return true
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

  /// Reads an fp16/fp32 MLMultiArray into a flat Float array in logical row-major order,
  /// honouring the array's strides (outputs can be padded on the Neural Engine).
  static func readFloats(_ array: MLMultiArray) -> [Float] {
    let count = array.count
    var result = [Float](repeating: 0, count: count)
    let isHalf = array.dataType == .float16
    let shape = array.shape.map { $0.intValue }
    let strides = array.strides.map { $0.intValue }
    var offsets: [Int]? = nil
    if !isContiguous(array) {
      var list = [Int](repeating: 0, count: count)
      var index = [Int](repeating: 0, count: shape.count)
      for n in 0..<count {
        var offset = 0
        for d in 0..<shape.count { offset += index[d] * strides[d] }
        list[n] = offset
        var d = shape.count - 1
        while d >= 0 {
          index[d] += 1
          if index[d] < shape[d] { break }
          index[d] = 0
          d -= 1
        }
      }
      offsets = list
    }
    if isHalf {
      var halves = [UInt16](repeating: 0, count: count)
      let source = array.dataPointer.assumingMemoryBound(to: UInt16.self)
      if let offsets = offsets {
        for n in 0..<count { halves[n] = source[offsets[n]] }
      } else {
        for n in 0..<count { halves[n] = source[n] }
      }
      halves.withUnsafeMutableBytes { raw in
        result.withUnsafeMutableBufferPointer { dst in
          var src = vImage_Buffer(
            data: raw.baseAddress, height: 1, width: vImagePixelCount(count), rowBytes: count * 2)
          var out = vImage_Buffer(
            data: dst.baseAddress, height: 1, width: vImagePixelCount(count),
            rowBytes: count * MemoryLayout<Float>.size)
          vImageConvert_Planar16FtoPlanarF(&src, &out, vImage_Flags(kvImageNoFlags))
        }
      }
    } else {
      let source = array.dataPointer.assumingMemoryBound(to: Float.self)
      if let offsets = offsets {
        for n in 0..<count { result[n] = source[offsets[n]] }
      } else {
        for n in 0..<count { result[n] = source[n] }
      }
    }
    return result
  }
}
