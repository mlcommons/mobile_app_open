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

import Foundation
import XCTest
import mobile_back_apple_cpp_backend_coreml_coreml_util

final class CoreMLStableDiffusionTests: XCTestCase {

  func testTimesteps20Steps() throws {
    guard #available(macOS 13.0, iOS 16.0, *) else {
      throw XCTSkip("Requires macOS 13+ / iOS 16+")
    }
    let steps = CoreMLStableDiffusion.makeTimesteps(numSteps: 20)
    XCTAssertEqual(steps.count, 20)
    let expected = (0..<20).map { 1 + $0 * 50 }
    XCTAssertEqual(steps, expected)
    XCTAssertEqual(steps.first, 1)
    XCTAssertEqual(steps.last, 951)
  }

  func testAlphaCumulativeMatchesReference() throws {
    guard #available(macOS 13.0, iOS 16.0, *) else {
      throw XCTSkip("Requires macOS 13+ / iOS 16+")
    }
    let alphas = CoreMLStableDiffusion.makeAlphaCumulative()
    XCTAssertEqual(alphas.count, 1000)
    for i in 0..<alphas.count {
      XCTAssertGreaterThan(alphas[i], 0.0)
      XCTAssertLessThan(alphas[i], 1.0)
      if i > 0 {
        XCTAssertLessThan(alphas[i], alphas[i - 1])
      }
    }
    // Reference values from mobile_back_tflite/cpp/backend_tflite/sd_utils.cc.
    let expected: [(Int, Float)] = [
      (0, 0.99915),
      (1, 0.998296),
      (51, 0.95052433),
      (501, 0.27499905),
      (951, 0.008155004),
      (999, 0.0046600983),
    ]
    for (idx, ref) in expected {
      XCTAssertEqual(alphas[idx], ref, accuracy: 1e-6, "Mismatch at index \(idx)")
    }
  }

  func testDDIMStepGuidanceAndIntermediateUpdate() throws {
    guard #available(macOS 13.0, iOS 16.0, *) else {
      throw XCTSkip("Requires macOS 13+ / iOS 16+")
    }
    var latent: [Float] = [0.5, -1.25, 0.0, 2.0]
    let uncond: [Float] = [0.2, -0.4, 0.1, 0.8]
    let cond: [Float] = [0.4, -0.2, -0.3, 1.0]
    let eps = uncond + cond
    let alphaT: Float = 0.27499905
    let alphaPrev: Float = 0.32504022
    let guidance: Float = 7.5

    var expected = [Float](repeating: 0, count: latent.count)
    let aT = Double(alphaT)
    let aP = Double(alphaPrev)
    let sqrtOneMinusAT = (1.0 - aT).squareRoot()
    let sqrtAT = aT.squareRoot()
    let sqrtOneMinusAPrev = (1.0 - aP).squareRoot()
    let sqrtAPrev = aP.squareRoot()
    for k in 0..<latent.count {
      let e = Double(uncond[k]) + Double(guidance) * (Double(cond[k]) - Double(uncond[k]))
      let predX0 = (Double(latent[k]) - sqrtOneMinusAT * e) / sqrtAT
      expected[k] = Float(sqrtOneMinusAPrev * e + sqrtAPrev * predX0)
    }

    CoreMLStableDiffusion.applyDDIMStep(
      latent: &latent, eps: eps, alphaT: alphaT, alphaPrev: alphaPrev, guidanceScale: guidance)
    for k in 0..<latent.count {
      XCTAssertEqual(latent[k], expected[k], accuracy: 1e-5, "Element \(k)")
    }
  }

  func testDDIMStepFinalStepAlphaPrevOne() throws {
    guard #available(macOS 13.0, iOS 16.0, *) else {
      throw XCTSkip("Requires macOS 13+ / iOS 16+")
    }
    var latent: [Float] = [0.75, -0.5, 1.1, -0.25]
    let uncond: [Float] = [0.1, -0.2, 0.3, -0.4]
    let cond: [Float] = [0.3, 0.0, 0.1, -0.1]
    let eps = uncond + cond
    let alphaT: Float = 0.998296
    let guidance: Float = 7.5

    var expected = [Float](repeating: 0, count: latent.count)
    let aT = Double(alphaT)
    for k in 0..<latent.count {
      let e = Double(uncond[k]) + Double(guidance) * (Double(cond[k]) - Double(uncond[k]))
      expected[k] = Float((Double(latent[k]) - (1.0 - aT).squareRoot() * e) / aT.squareRoot())
    }

    CoreMLStableDiffusion.applyDDIMStep(
      latent: &latent, eps: eps, alphaT: alphaT, alphaPrev: 1.0, guidanceScale: guidance)
    for k in 0..<latent.count {
      XCTAssertEqual(latent[k], expected[k], accuracy: 1e-5, "Element \(k)")
    }
  }

  func testDDIMStepZeroNoise() throws {
    guard #available(macOS 13.0, iOS 16.0, *) else {
      throw XCTSkip("Requires macOS 13+ / iOS 16+")
    }
    let initial: [Float] = [1.0, -2.0, 0.5, 0.25]
    var latent = initial
    let eps = [Float](repeating: 0.0, count: initial.count * 2)
    let alphaT: Float = 0.25
    let alphaPrev: Float = 0.64

    CoreMLStableDiffusion.applyDDIMStep(
      latent: &latent, eps: eps, alphaT: alphaT, alphaPrev: alphaPrev)
    let scale = (alphaPrev / alphaT).squareRoot()
    for k in 0..<latent.count {
      XCTAssertEqual(latent[k], initial[k] * scale, accuracy: 1e-6)
    }
  }

  func testLoadWithRetrySucceedsAfterTransientFailures() throws {
    var attempts = 0
    var recordedDelays: [TimeInterval] = []
    let value = try CoreMLExecutor.loadWithRetry(
      modelName: "unet_w8.mlpackage", maxAttempts: 3, retryDelay: 2.0,
      sleep: { recordedDelays.append($0) },
      attempt: { n -> String in
        attempts += 1
        XCTAssertEqual(n, attempts)
        if n < 3 {
          throw NSError(
            domain: NSCocoaErrorDomain, code: 4097,
            userInfo: [NSLocalizedDescriptionKey: "Couldn't communicate with a helper application"])
        }
        return "ok"
      })
    XCTAssertEqual(value, "ok")
    XCTAssertEqual(attempts, 3)
    XCTAssertEqual(recordedDelays, [2.0, 4.0])
  }

  func testLoadWithRetryExhaustedANEHint() {
    var delays: [TimeInterval] = []
    do {
      _ = try CoreMLExecutor.loadWithRetry(
        modelName: "unet_w8.mlpackage", maxAttempts: 3, retryDelay: 1.5,
        sleep: { delays.append($0) },
        attempt: { _ -> Int in
          throw NSError(
            domain: NSCocoaErrorDomain, code: 4097,
            userInfo: [NSLocalizedDescriptionKey: "Couldn't communicate with a helper application"])
        })
      XCTFail("Expected loadWithRetry to throw")
    } catch {
      let msg = error.localizedDescription
      XCTAssertTrue(msg.contains("unet_w8.mlpackage"), msg)
      XCTAssertTrue(msg.contains("3 attempts"), msg)
      XCTAssertTrue(msg.contains("4097"), msg)
      XCTAssertTrue(msg.contains("ANE compiler helper failure"), msg)
      XCTAssertEqual(delays, [1.5, 3.0])
    }

    do {
      _ = try CoreMLExecutor.loadWithRetry(
        modelName: "missing.mlpackage", maxAttempts: 2, retryDelay: 1.0,
        sleep: { _ in },
        attempt: { _ -> Int in
          throw NSError(
            domain: NSCocoaErrorDomain, code: 260,
            userInfo: [NSLocalizedDescriptionKey: "No such file"])
        })
      XCTFail("Expected loadWithRetry to throw")
    } catch {
      let msg = error.localizedDescription
      XCTAssertTrue(msg.contains("missing.mlpackage"), msg)
      XCTAssertTrue(msg.contains("2 attempts"), msg)
      XCTAssertTrue(msg.contains("260"), msg)
      XCTAssertFalse(msg.contains("ANE compiler helper failure"), msg)
    }
  }

  func testMLErrorLocalizedDescriptionBridgesToNSError() {
    let nsError = MLError(message: "custom failure") as NSError
    XCTAssertEqual(nsError.localizedDescription, "custom failure")
  }
}
