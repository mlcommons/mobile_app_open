import CoreML
import CryptoKit
import Foundation

struct MLFeature {
  public var data: UnsafeMutableRawPointer?
  public var description: MLFeatureDescription?
}

public struct MLError: LocalizedError {
  public let message: String

  public init(message: String) {
    self.message = message
  }

  public var errorDescription: String? {
    return message
  }
}

private class EmptyFeatureProvider: MLFeatureProvider {
  var featureNames: Set<String> {
    return []
  }

  func featureValue(for featureName: String) -> MLFeatureValue? {
    return nil
  }
}

private class MLMultiArrayFeatureProvider: NSObject, MLFeatureProvider {
  private let inputs: [MLFeature]
  private var featureValues: [String: MLFeatureValue]

  var featureNames: Set<String> = Set<String>()

  init(inputs: [MLFeature]) throws {
    self.inputs = inputs
    self.featureValues = [:]

    for input in inputs {
      guard let featureName = input.description?.name, !featureName.isEmpty else {
        throw MLError(message: "Feature name is missing")
      }

      featureNames.insert(featureName)

      guard let constraint = input.description?.multiArrayConstraint else {
        throw MLError(message: "Constraint is missing")
      }

      let shape = constraint.shape
      var strides = [NSNumber](repeating: 1, count: shape.count)

      for i in stride(from: shape.count - 1, to: 0, by: -1) {
        let stride = strides[i].intValue * shape[i].intValue
        strides[i - 1] = NSNumber(value: stride)
      }

      guard let data = input.data,
        let mlArray = try? MLMultiArray(
          dataPointer: data,
          shape: constraint.shape,
          dataType: constraint.dataType,
          strides: strides,
          deallocator: nil
        )
      else {
        throw MLError(message: "Failed to create MLMultiArray for feature \(featureName)")
      }

      let mlFeatureValue = MLFeatureValue(multiArray: mlArray)
      featureValues[featureName] = mlFeatureValue
    }
  }

  func featureValue(for featureName: String) -> MLFeatureValue? {
    let value = featureValues[featureName]
    if value == nil {
      NSLog("Feature \(featureName) not found")
    }
    return value
  }
}

private class MLMultiArrayBatchProvider: NSObject, MLBatchProvider {

  var count: Int

  private let inputs: [[MLFeature]]

  init(inputs: [[MLFeature]]) {
    self.inputs = inputs
    self.count = inputs.count
  }

  func features(at index: Int) -> MLFeatureProvider {
    let inputFeatures = inputs[index]
    do {
      let result = try MLMultiArrayFeatureProvider(inputs: inputFeatures)
      return result
    } catch {
      NSLog("Empty feature provider is used")
      return EmptyFeatureProvider()
    }
  }
}

enum ComputationUnitNameEnum: String {
  case all = "cpu&gpu&ane"
  case cpuAndGPU = "cpu&gpu"
  case cpuAndNeuralEngine = "cpu&ane"
  case cpuOnly = "cpuOnly"
}

class MLCommonsComputationUnit {
  private var unit: MLComputeUnits = .all

  init(unitName: ComputationUnitNameEnum) {
    unit = getComputationUnit(unitName)
  }

  private func getComputationUnit(_ computationUnitName: ComputationUnitNameEnum) -> MLComputeUnits
  {
    switch computationUnitName {
    case .all:
      if let hasANE = Device.hasANE, hasANE {
        return MLComputeUnits.all
      } else {
        return MLComputeUnits.cpuAndGPU
      }
    case .cpuAndGPU:
      return MLComputeUnits.cpuAndGPU
    case .cpuAndNeuralEngine:
      if let hasANE = Device.hasANE, hasANE, #available(iOS 16.0, macOS 13.0, *) {
        return MLComputeUnits.cpuAndNeuralEngine
      } else {
        return MLComputeUnits.cpuOnly
      }
    case .cpuOnly:
      return MLComputeUnits.cpuOnly
    }
  }

  private func getNameForComputationUnit(_ computationUnit: MLComputeUnits)
    -> ComputationUnitNameEnum
  {
    switch computationUnit {
    case .all:
      return ComputationUnitNameEnum.all
    case .cpuAndNeuralEngine:
      return ComputationUnitNameEnum.cpuAndNeuralEngine
    case .cpuAndGPU:
      return ComputationUnitNameEnum.cpuAndGPU
    case .cpuOnly:
      return ComputationUnitNameEnum.cpuOnly
    @unknown default:
      NSLog("Unknown MLComputeUnits: \(computationUnit)")
      return ComputationUnitNameEnum.all
    }
  }

  var computeUnits: MLComputeUnits {
    return unit
  }

  var computationUnitName: ComputationUnitNameEnum {
    return getNameForComputationUnit(unit)
  }
}

// Compiling a model takes seconds, so the compiled .mlmodelc is kept in the
// Caches directory and reused while the source model is unchanged. Each source
// path gets one entry; a fingerprint of the source files decides whether the
// entry is still valid. The OS may purge Caches, which only costs a recompile.
private enum CompiledModelCache {
  private static let compiledName = "model.mlmodelc"
  private static let fingerprintName = "source.fingerprint"

  static func loadModel(at sourceURL: URL, configuration: MLModelConfiguration) throws
    -> MLModel
  {
    let modelName = sourceURL.lastPathComponent
    if sourceURL.pathExtension == "mlmodelc" {
      return try CoreMLExecutor.loadWithRetry(modelName: modelName) { _ in
        try MLModel(contentsOf: sourceURL, configuration: configuration)
      }
    }

    let fingerprint = try fingerprintOf(sourceURL)
    let entryURL = try entryURLFor(sourceURL)
    let compiledURL = entryURL.appendingPathComponent(compiledName)
    let fingerprintURL = entryURL.appendingPathComponent(fingerprintName)

    if (try? String(contentsOf: fingerprintURL, encoding: .utf8)) == fingerprint {
      if FileManager.default.fileExists(atPath: compiledURL.path) {
        do {
          return try CoreMLExecutor.loadWithRetry(
            modelName: modelName, maxAttempts: 2, retryDelay: 1.0
          ) { _ in
            try MLModel(contentsOf: compiledURL, configuration: configuration)
          }
        } catch {
          NSLog("Cached compiled model is unreadable, recompiling: \(sourceURL.path)")
        }
      }
    }

    let temporaryURL = try MLModel.compileModel(at: sourceURL)
    do {
      let fileManager = FileManager.default
      if fileManager.fileExists(atPath: entryURL.path) {
        try fileManager.removeItem(at: entryURL)
      }
      try fileManager.createDirectory(at: entryURL, withIntermediateDirectories: true)
      try fileManager.moveItem(at: temporaryURL, to: compiledURL)
      // Written last, so an interrupted update leaves an entry that is never used.
      try fingerprint.write(to: fingerprintURL, atomically: true, encoding: .utf8)
    } catch {
      NSLog("Failed to cache compiled model: \(error.localizedDescription)")
      let loadURL =
        FileManager.default.fileExists(atPath: temporaryURL.path)
        ? temporaryURL : compiledURL
      return try CoreMLExecutor.loadWithRetry(modelName: modelName) { _ in
        try MLModel(contentsOf: loadURL, configuration: configuration)
      }
    }
    return try CoreMLExecutor.loadWithRetry(modelName: modelName) { _ in
      try MLModel(contentsOf: compiledURL, configuration: configuration)
    }
  }

  private static func entryURLFor(_ sourceURL: URL) throws -> URL {
    let cachesURL = try FileManager.default.url(
      for: .cachesDirectory, in: .userDomainMask, appropriateFor: nil, create: true)
    let digest = SHA256.hash(data: Data(sourceURL.standardizedFileURL.path.utf8))
    let key = digest.map { String(format: "%02x", $0) }.joined()
    return cachesURL.appendingPathComponent("mlperf_coreml_models", isDirectory: true)
      .appendingPathComponent(key, isDirectory: true)
  }

  // The source path plus the path, size and modification time of every file in
  // the model (an .mlpackage is a directory).
  private static func fingerprintOf(_ sourceURL: URL) throws -> String {
    let keys: [URLResourceKey] = [.isRegularFileKey, .fileSizeKey, .contentModificationDateKey]
    var fileURLs = [sourceURL]
    if (try sourceURL.resourceValues(forKeys: [.isDirectoryKey])).isDirectory == true {
      guard
        let enumerator = FileManager.default.enumerator(
          at: sourceURL, includingPropertiesForKeys: keys)
      else {
        throw MLError(message: "Cannot list model files in \(sourceURL.path)")
      }
      fileURLs = enumerator.compactMap { $0 as? URL }
    }

    var lines = [
      ProcessInfo.processInfo.operatingSystemVersionString, sourceURL.standardizedFileURL.path,
    ]
    for fileURL in fileURLs {
      let values = try fileURL.resourceValues(forKeys: Set(keys))
      guard values.isRegularFile == true else { continue }
      let size = values.fileSize ?? -1
      let modified = values.contentModificationDate?.timeIntervalSince1970 ?? -1
      lines.append("\(fileURL.path) \(size) \(modified)")
    }
    return lines.sorted().joined(separator: "\n")
  }
}

@objc
public class CoreMLExecutor: NSObject {
  private var modelURL: URL?
  private var mlmodel: MLModel?
  private var batchSize: UInt = 0
  private var inputCount: UInt = 0
  private var outputCount: UInt = 0
  private var inputFeatures: [[MLFeature]] = []
  private var outputFeatures: [[MLFeature]] = []
  private var inputNames: [String] = []
  private var outputNames: [String] = []
  private var outputProvider: MLBatchProvider?
  private var singleOutputFeature: MLFeatureProvider?
  private var preallocInputArrays: [String: MLMultiArray] = [:]
  private var preallocSingleProvider: MLDictionaryFeatureProvider?
  private var accelerator: MLCommonsComputationUnit = MLCommonsComputationUnit(unitName: .all)

  @objc
  public init(
    modelPath: UnsafePointer<CChar>, batchSize: Int, acceleratorName: UnsafePointer<CChar>
  ) throws {
    pthread_set_qos_class_self_np(QOS_CLASS_USER_INITIATED, 0)
    let config = MLModelConfiguration()

    let unitName = String(validatingUTF8: acceleratorName)

    if let name = unitName, let computationUnit = ComputationUnitNameEnum(rawValue: name) {
      accelerator = MLCommonsComputationUnit(unitName: computationUnit)
      config.computeUnits = accelerator.computeUnits
    }

    guard let modelPathString = String(validatingUTF8: modelPath) else {
      throw MLError(message: "Model path is not valid UTF-8")
    }
    let url = URL(fileURLWithPath: modelPathString)
    let mlmodel = try CompiledModelCache.loadModel(at: url, configuration: config)

    let modelInputNames = mlmodel.modelDescription.inputDescriptionsByName.keys.sorted()
    let modelOutputNames = mlmodel.modelDescription.outputDescriptionsByName.keys.sorted()

    self.modelURL = url
    self.mlmodel = mlmodel
    self.batchSize = UInt(batchSize > 1 ? batchSize : 1)
    self.inputCount = UInt(modelInputNames.count)
    self.outputCount = UInt(modelOutputNames.count)
    self.inputNames = modelInputNames
    self.outputNames = modelOutputNames
    self.outputProvider = nil

    super.init()

    self.prepareFeatureVector()
    self.preparePreallocInputs()
  }

  public static func isANECompilerHelperError(_ error: Error) -> Bool {
    let ns = error as NSError
    if ns.domain == NSCocoaErrorDomain && ns.code == 4097 {
      return true
    }
    let text = "\(ns.localizedDescription) \(String(describing: error))"
    return text.contains("ANECompilerService") || text.contains("MILCompilerForANE")
      || text.contains("ANEF") || text.contains("helper application")
  }

  public static func loadWithRetry<T>(
    modelName: String,
    maxAttempts: Int = 3,
    retryDelay: TimeInterval = 2.0,
    sleep: (TimeInterval) -> Void = { Thread.sleep(forTimeInterval: $0) },
    attempt: (Int) throws -> T
  ) throws -> T {
    let attempts = max(1, maxAttempts)
    for n in 1...attempts {
      do {
        return try autoreleasepool { try attempt(n) }
      } catch {
        NSLog("Core ML load attempt \(n)/\(attempts) failed for \(modelName): \(error)")
        if n < attempts {
          sleep(retryDelay * Double(n))
        } else {
          let ns = error as NSError
          var msg =
            "Failed to load Core ML model \(modelName) after \(attempts) attempts (\(ns.domain) \(ns.code): \(ns.localizedDescription))"
          if isANECompilerHelperError(error) {
            msg +=
              " [ANE compiler helper failure; retrying or relaunching usually succeeds once compiled model is cached]"
          }
          throw MLError(message: msg)
        }
      }
    }
    fatalError("unreachable")
  }

  static func loadModel(at url: URL, configuration config: MLModelConfiguration) throws -> MLModel {
    return try CompiledModelCache.loadModel(at: url, configuration: config)
  }

  private static func isContiguous(_ array: MLMultiArray) -> Bool {
    let shape = array.shape
    let strides = array.strides
    guard shape.count == strides.count else { return false }
    var expected = 1
    for i in stride(from: shape.count - 1, through: 0, by: -1) {
      let dim = shape[i].intValue
      if dim > 1 && strides[i].intValue != expected {
        return false
      }
      expected *= dim
    }
    return true
  }

  private func preparePreallocInputs() {
    guard let mlmodel = self.mlmodel else { return }
    // Batched (offline) runs are faster with the per-query MLMultiArrayBatchProvider than with a
    // pre-allocated MLArrayBatchProvider (about 1000 vs 830 QPS on A18 for MobileNetV4 batch 32).
    if batchSize > 1 { return }

    var arrays: [String: MLMultiArray] = [:]
    var dict: [String: MLFeatureValue] = [:]
    for name in inputNames {
      guard let desc = mlmodel.modelDescription.inputDescriptionsByName[name],
        let constraint = desc.multiArrayConstraint,
        constraint.dataType != .int32,
        let arr = try? MLMultiArray(shape: constraint.shape, dataType: constraint.dataType),
        CoreMLExecutor.isContiguous(arr)
      else {
        return
      }
      arrays[name] = arr
      dict[name] = MLFeatureValue(multiArray: arr)
    }
    guard let provider = try? MLDictionaryFeatureProvider(dictionary: dict) else {
      return
    }

    self.preallocInputArrays = arrays
    self.preallocSingleProvider = provider
  }

  @objc
  func prepareFeatureVector() {
    let modelInputFeatures = [[MLFeature]](
      repeating: [MLFeature](
        repeating: MLFeature(data: nil, description: nil), count: Int(inputCount)),
      count: Int(batchSize))
    self.inputFeatures = modelInputFeatures
    let modelOutputFeatures = [[MLFeature]](
      repeating: [MLFeature](
        repeating: MLFeature(data: nil, description: nil), count: Int(outputCount)),
      count: Int(batchSize))
    self.outputFeatures = modelOutputFeatures
  }

  private func clearFeatureVector() {
    inputFeatures.removeAll()
    outputFeatures.removeAll()
  }

  deinit {
    clearFeatureVector()
  }

  @objc
  public func getInputCount() -> Int {
    return Int(inputCount)
  }

  func getInputAt(_ i: Int) -> MLFeatureDescription? {
    let name = inputNames[i]
    return mlmodel?.modelDescription.inputDescriptionsByName[name]
  }

  @objc
  public func getInputSizeAt(_ i: Int) -> Int {
    let input = getInputAt(i)
    let shape = input?.multiArrayConstraint?.shape
    let inputSize = shape?.reduce(1, { $0 * $1.intValue }) ?? 0
    assert(inputSize > 0)
    return inputSize
  }

  @objc
  public func getInputTypeAt(_ i: Int) -> NSNumber? {
    let input = getInputAt(i)

    if let inputType = input?.multiArrayConstraint?.dataType {
      return NSNumber(value: inputType.rawValue)
    }
    return nil
  }

  @objc
  public func getOutputCount() -> Int {
    return Int(outputCount)
  }

  func getOutputAt(_ i: Int) -> MLFeatureDescription? {
    let name = outputNames[i]
    return mlmodel?.modelDescription.outputDescriptionsByName[name]
  }

  @objc
  public func getOutputSizeAt(_ i: Int) -> Int {
    let output = getOutputAt(i)
    let shape = output?.multiArrayConstraint?.shape
    let outputSize = shape?.reduce(1, { $0 * $1.intValue }) ?? 0
    assert(outputSize > 0)
    return outputSize
  }

  @objc
  public func getOutputTypeAt(_ i: Int) -> NSNumber? {
    let output = getOutputAt(i)
    if let outputType = output?.multiArrayConstraint?.dataType {
      return NSNumber(value: outputType.rawValue)
    }
    return nil
  }

  @objc
  public func setInputData(_ data: UnsafeMutableRawPointer, at i: Int, batchIndex: Int) -> Bool {
    let input = getInputAt(i)
    if batchIndex == 0,
      let name = input?.name,
      let arr = preallocInputArrays[name]
    {
      let elemBytes: Int
      switch arr.dataType {
      case .double: elemBytes = 8
      case .float32, .int32: elemBytes = 4
      default: elemBytes = 2
      }
      memcpy(arr.dataPointer, data, arr.count * elemBytes)
      return true
    }
    inputFeatures[batchIndex][i] = MLFeature(data: data, description: input)
    return true
  }

  private func extractOutputs(from featureProvider: MLFeatureProvider?, batchIndex: Int) -> Bool {
    for (outputIndex, name) in outputNames.enumerated() {
      guard let outputValue = featureProvider?.featureValue(for: name) else {
        NSLog("Feature \(name) not found")
        return false
      }
      guard let outputArray = outputValue.multiArrayValue else {
        return false
      }
      outputFeatures[batchIndex][outputIndex] = MLFeature(
        data: outputArray.dataPointer, description: nil)
    }
    return true
  }

  @objc
  public func issueQueries() -> Bool {
    return autoreleasepool {
      do {
        if batchSize == 1, let singleProvider = preallocSingleProvider {
          let outFeature = try mlmodel?.prediction(from: singleProvider)
          singleOutputFeature = outFeature
          return extractOutputs(from: outFeature, batchIndex: 0)
        }

        let batchProvider = MLMultiArrayBatchProvider(inputs: inputFeatures)
        outputProvider = try mlmodel?.predictions(fromBatch: batchProvider)

        for batchIndex in 0..<Int(batchSize) {
          let outputFeature = outputProvider?.features(at: batchIndex)
          if !extractOutputs(from: outputFeature, batchIndex: batchIndex) {
            return false
          }
        }
        return true
      } catch let error as NSError {
        NSLog("Failed to predict with error: \(error.localizedDescription)")
        return false
      }
    }
  }

  @objc
  public func flushQueries() -> Bool {
    clearFeatureVector()
    prepareFeatureVector()
    return true
  }

  @objc
  public func getOutputData(
    _ data: UnsafeMutablePointer<UnsafeMutableRawPointer?>, at i: Int, batchIndex: Int
  ) -> Bool {
    let outputFeature = outputFeatures[batchIndex][i]
    data.pointee = outputFeature.data
    return true
  }

  @objc
  public func getAccelerator() -> UnsafePointer<CChar>? {
    let name = accelerator.computationUnitName.rawValue
    let cs = (name as NSString).utf8String
    return UnsafePointer<Int8>(cs)
  }
}

class Device {

  // iPhone10,3
  static var firmwareIdentifier: String {
    var systemInfo = utsname()
    uname(&systemInfo)
    let machineMirror = Mirror(reflecting: systemInfo.machine)
    let identifier = machineMirror.children.reduce("") { identifier, element in
      guard let value = element.value as? Int8, value != 0
      else { return identifier }
      return identifier + String(UnicodeScalar(UInt8(value)))
    }
    return identifier
  }

  // firmwareIdentifier = iPhone10,3 -> firmwareNumber = (major: 10, minor: 3)
  static var firmwareNumber: (major: Int, minor: Int) {
    let numberElements =
      firmwareIdentifier
      .components(separatedBy: CharacterSet.decimalDigits.inverted)
      .suffix(2)
    let majorStr = numberElements.first ?? "0"
    let minorStr = numberElements.last ?? "0"
    let majorNum = Int(majorStr) ?? 0
    let minorNum = Int(minorStr) ?? 0
    return (major: majorNum, minor: minorNum)
  }

  // Map firmwareIdentifier to device name: https://gist.github.com/adamawolf/3048717
  // Devices with ANE: https://github.com/hollance/neural-engine/blob/master/docs/supported-devices.md
  static var hasANE: Bool? {
    if firmwareIdentifier.contains("iPhone") {
      // iPhone11,2 : iPhone XS
      return firmwareNumber.major >= 11
    }
    if firmwareIdentifier.contains("iPad") {
      // iPad8,1 : iPad Pro 11 inch 3rd Gen (WiFi)
      return firmwareNumber.major >= 8
    }
    if firmwareIdentifier.contains("arm64") {
      // arm64: Macs with Apple Silicon
      return true
    }
    return nil
  }

}
