import 'package:mlperfbench/app_constants.dart';

import 'utils.dart';

/*
value: Interval of expected throughput
key: model_code (on Android or iOS) or cpuFullName (on Windows)
*/

const _kTFLiteBackend = BackendId.tflite;
const _kPixelBackend = BackendId.pixel;
const _kCoreMLBackend = BackendId.apple;
const _kQtiBackend = BackendId.qti;
const _kMediatekBackend = BackendId.mediatek;
const _kSamsungBackend = BackendId.samsung;
const _kLitertBackend = BackendId.litert;

// Windows
// Google Cloud Build n2-standard-4 machine
const _kCloudBuildX23 = 'Intel Xeon 2.30GHz';
const _kCloudBuildX28 = 'Intel Xeon 2.80GHz';
const _kRyzen5600 = 'AMD Ryzen 5 5600X 6-Core';

// Android devices on Firebase TestLab
const _kPixel5 = 'Pixel 5'; // Google Pixel 5
const _kPixel6 = 'Pixel 6'; // Google Pixel 6
const _kS22Ultra = 'SM-S908U1'; // Samsung Galaxy S22 Ultra
const _kDN2103 = 'DN2103'; // OnePlus DN2103

// Android devices on BrowserStack App Automate
const _kPixel9Pro = 'Pixel 9 Pro'; // Google Pixel 9 Pro
const _kPixel10Pro = 'Pixel 10 Pro'; // Google Pixel 10 Pro
const _kS24 = 'SM-S921B'; // Samsung Galaxy S24
const _kS24Ultra = 'SM-S928B'; // Samsung Galaxy S24 Ultra
const _kS25Ultra = 'SM-S938B'; // Samsung Galaxy S25 Ultra
const _kS10Plus = 'SM-X826B'; // Samsung Galaxy Tab S10 Plus
const _kM32 = 'SM-M326B'; // Samsung Galaxy M32

// iOS
const _kIphoneOnGitHubAction = 'iPhone16,2';
const _kIphoneOnMacbook =
    'iPhone17,1'; // Also used on BrowserStack (iPhone 16 Pro)

const Map<String, Map<String, Interval>> _imageClassificationV2 = {
  _kTFLiteBackend: {
    _kCloudBuildX23: Interval(min: 0.5, max: 9),
    _kCloudBuildX28: Interval(min: 0.5, max: 9),
    _kRyzen5600: Interval(min: 1, max: 37),
    _kPixel5: Interval(min: 20, max: 75),
    _kPixel6: Interval(min: 100, max: 600),
    _kM32: Interval(min: 5, max: 15),
    _kIphoneOnGitHubAction: Interval(min: 0, max: 29),
    _kIphoneOnMacbook: Interval(min: 0.01, max: 999),
  },
  _kCoreMLBackend: {
    _kIphoneOnGitHubAction: Interval(min: 0, max: 29),
    _kIphoneOnMacbook: Interval(min: 0.01, max: 999),
  },
  _kPixelBackend: {
    _kPixel6: Interval(min: 100, max: 600),
    _kPixel9Pro: Interval(min: 100, max: 600),
  },
  _kQtiBackend: {
    _kS22Ultra: Interval(min: 250, max: 400),
    _kS24Ultra: Interval(min: 800, max: 1500),
    _kS25Ultra: Interval(min: 900, max: 2200),
  },
  _kMediatekBackend: {
    _kDN2103: Interval(min: 4.5, max: 90),
    _kS10Plus: Interval(min: 400, max: 800),
  },
  _kSamsungBackend: {_kS24: Interval(min: 600, max: 1000)},
  // LiteRT vision runs exist only on the Pixel 10 Pro job, where the
  // integration test pins every benchmark to the LiteRT backend (see
  // deviceBackendOverride in utils.dart). The intervals stay wide until
  // the first runs produce real numbers: they must cover both the
  // GPU-accelerated path and a CPU fallback.
  // Measured 14.8 QPS on the GPU delegate (fp32 MobileNetV4-Conv-Large).
  _kLitertBackend: {_kPixel10Pro: Interval(min: 10, max: 1000)},
};

const Map<String, Map<String, Interval>> _objectDetection = {
  _kTFLiteBackend: {
    _kCloudBuildX23: Interval(min: 2, max: 7),
    _kCloudBuildX28: Interval(min: 2, max: 8),
    _kRyzen5600: Interval(min: 14, max: 22),
    _kPixel5: Interval(min: 40, max: 60),
    _kPixel6: Interval(min: 100, max: 450),
    _kM32: Interval(min: 20, max: 40),
    _kIphoneOnGitHubAction: Interval(min: 0, max: 9),
    _kIphoneOnMacbook: Interval(min: 0.01, max: 999),
  },
  _kCoreMLBackend: {
    _kIphoneOnGitHubAction: Interval(min: 0, max: 9),
    _kIphoneOnMacbook: Interval(min: 0.01, max: 999),
  },
  _kPixelBackend: {
    _kPixel6: Interval(min: 200, max: 500),
    _kPixel9Pro: Interval(min: 200, max: 500),
  },
  _kQtiBackend: {
    _kS22Ultra: Interval(min: 700, max: 1400),
    _kS24Ultra: Interval(min: 1800, max: 2700),
    _kS25Ultra: Interval(min: 2000, max: 4200),
  },
  _kMediatekBackend: {
    _kDN2103: Interval(min: 120, max: 210),
    _kS10Plus: Interval(min: 1200, max: 2000),
  },
  _kSamsungBackend: {_kS24: Interval(min: 1400, max: 2400)},
  // Measured 22.9 QPS on the GPU delegate (fp32 MobileDet).
  _kLitertBackend: {_kPixel10Pro: Interval(min: 15, max: 1000)},
};

const Map<String, Map<String, Interval>> _imageSegmentationV2 = {
  _kTFLiteBackend: {
    _kCloudBuildX23: Interval(min: 0.5, max: 3),
    _kCloudBuildX28: Interval(min: 0.5, max: 4),
    _kRyzen5600: Interval(min: 5, max: 7),
    _kPixel5: Interval(min: 25, max: 40),
    _kPixel6: Interval(min: 80, max: 180),
    _kM32: Interval(min: 2, max: 10),
    _kIphoneOnGitHubAction: Interval(min: 0, max: 9),
    _kIphoneOnMacbook: Interval(min: 0.01, max: 999),
  },
  _kCoreMLBackend: {
    _kIphoneOnGitHubAction: Interval(min: 0, max: 9),
    _kIphoneOnMacbook: Interval(min: 0.01, max: 999),
  },
  _kPixelBackend: {
    _kPixel6: Interval(min: 100, max: 190),
    _kPixel9Pro: Interval(min: 200, max: 500),
  },
  _kQtiBackend: {
    _kS22Ultra: Interval(min: 400, max: 750),
    _kS24Ultra: Interval(min: 1200, max: 1600),
    _kS25Ultra: Interval(min: 1500, max: 2700),
  },
  _kMediatekBackend: {
    _kDN2103: Interval(min: 45, max: 70),
    _kS10Plus: Interval(min: 800, max: 1500),
  },
  _kSamsungBackend: {_kS24: Interval(min: 800, max: 1500)},
  _kLitertBackend: {_kPixel10Pro: Interval(min: 10, max: 800)},
};

const Map<String, Map<String, Interval>> _naturalLanguageProcessing = {
  _kTFLiteBackend: {
    _kCloudBuildX23: Interval(min: 0.7, max: 1.2),
    _kCloudBuildX28: Interval(min: 0.5, max: 1.4),
    _kRyzen5600: Interval(min: 2.8, max: 3.2),
    _kPixel5: Interval(min: 2.3, max: 3.0),
    _kPixel6: Interval(min: 2, max: 75),
    _kM32: Interval(min: 2, max: 5),
    _kIphoneOnGitHubAction: Interval(min: 0, max: 9),
    _kIphoneOnMacbook: Interval(min: 0.01, max: 999),
  },
  _kCoreMLBackend: {
    _kIphoneOnGitHubAction: Interval(min: 0, max: 9),
    _kIphoneOnMacbook: Interval(min: 0.01, max: 999),
  },
  _kPixelBackend: {
    _kPixel6: Interval(min: 2, max: 85),
    _kPixel9Pro: Interval(min: 60, max: 150),
  },
  _kQtiBackend: {
    _kS22Ultra: Interval(min: 100, max: 200),
    _kS24Ultra: Interval(min: 250, max: 460),
    _kS25Ultra: Interval(min: 350, max: 1000),
  },
  _kMediatekBackend: {
    _kDN2103: Interval(min: 1, max: 6),
    _kS10Plus: Interval(min: 100, max: 300),
  },
  _kSamsungBackend: {_kS24: Interval(min: 220, max: 350)},
  _kLitertBackend: {_kPixel10Pro: Interval(min: 1, max: 300)},
};

const Map<String, Map<String, Interval>> _superResolution = {
  _kTFLiteBackend: {
    _kCloudBuildX23: Interval(min: 0.1, max: 3),
    _kCloudBuildX28: Interval(min: 0.1, max: 4),
    _kRyzen5600: Interval(min: 0.1, max: 3),
    _kPixel5: Interval(min: 4, max: 8),
    _kPixel6: Interval(min: 7, max: 14),
    _kM32: Interval(min: 0.1, max: 3),
    _kIphoneOnGitHubAction: Interval(min: 0, max: 9),
    _kIphoneOnMacbook: Interval(min: 0.01, max: 999),
  },
  _kCoreMLBackend: {
    _kIphoneOnGitHubAction: Interval(min: 0, max: 9),
    _kIphoneOnMacbook: Interval(min: 0.01, max: 999),
  },
  _kPixelBackend: {
    _kPixel6: Interval(min: 7, max: 17),
    _kPixel9Pro: Interval(min: 30, max: 70),
  },
  _kQtiBackend: {
    _kS22Ultra: Interval(min: 25, max: 75),
    _kS24Ultra: Interval(min: 120, max: 180),
    _kS25Ultra: Interval(min: 200, max: 340),
  },
  _kMediatekBackend: {
    _kDN2103: Interval(min: 5, max: 15),
    _kS10Plus: Interval(min: 150, max: 300),
  },
  _kSamsungBackend: {_kS24: Interval(min: 90, max: 180)},
  _kLitertBackend: {_kPixel10Pro: Interval(min: 1, max: 300)},
};

// TODO (anhappdev): update expected throughput for stable diffusion
const Map<String, Map<String, Interval>> _stableDiffusion = {
  _kTFLiteBackend: {
    _kCloudBuildX23: Interval(min: 0, max: 100),
    _kCloudBuildX28: Interval(min: 0, max: 100),
    _kRyzen5600: Interval(min: 0, max: 100),
    _kPixel5: Interval(min: 0, max: 100),
    _kPixel6: Interval(min: 0, max: 100),
    _kM32: Interval(min: 0, max: 100),
    _kIphoneOnGitHubAction: Interval(min: 0, max: 100),
    _kIphoneOnMacbook: Interval(min: 0.01, max: 999),
  },
  _kCoreMLBackend: {
    _kIphoneOnGitHubAction: Interval(min: 0, max: 100),
    _kIphoneOnMacbook: Interval(min: 0.01, max: 999),
  },
  _kPixelBackend: {
    _kPixel6: Interval(min: 0, max: 100),
    _kPixel9Pro: Interval(min: 0, max: 100),
  },
  _kQtiBackend: {
    _kS22Ultra: Interval(min: 0, max: 100),
    _kS24Ultra: Interval(min: 0, max: 100),
    _kS25Ultra: Interval(min: 0, max: 100),
  },
  _kMediatekBackend: {
    _kDN2103: Interval(min: 0, max: 100),
    _kS10Plus: Interval(min: 0, max: 100),
  },
  _kSamsungBackend: {_kS24: Interval(min: 0, max: 100)},
  _kLitertBackend: {_kPixel10Pro: Interval(min: 0, max: 100)},
};

const Map<String, Map<String, Interval>> _imageClassificationOfflineV2 = {
  _kTFLiteBackend: {
    _kCloudBuildX23: Interval(min: 0.8, max: 9),
    _kCloudBuildX28: Interval(min: 0.8, max: 9),
    _kRyzen5600: Interval(min: 20, max: 60),
    _kPixel5: Interval(min: 20, max: 180),
    _kPixel6: Interval(min: 100, max: 700),
    _kM32: Interval(min: 8, max: 18),
    _kIphoneOnGitHubAction: Interval(min: 0, max: 25),
    _kIphoneOnMacbook: Interval(min: 0.01, max: 999),
  },
  _kCoreMLBackend: {
    _kIphoneOnGitHubAction: Interval(min: 0, max: 25),
    _kIphoneOnMacbook: Interval(min: 0.01, max: 999),
  },
  _kPixelBackend: {
    _kPixel6: Interval(min: 100, max: 700),
    _kPixel9Pro: Interval(min: 300, max: 700),
  },
  _kQtiBackend: {
    _kS22Ultra: Interval(min: 250, max: 450),
    _kS24Ultra: Interval(min: 900, max: 1700),
    _kS25Ultra: Interval(min: 1200, max: 2200),
  },
  _kMediatekBackend: {
    _kDN2103: Interval(min: 4.5, max: 90),
    _kS10Plus: Interval(min: 700, max: 1200),
  },
  _kSamsungBackend: {_kS24: Interval(min: 800, max: 1200)},
  // Single-stream GPU measured 14.8 QPS; the batched offline rate is not
  // measured yet, so keep the floor below the single-stream rate.
  _kLitertBackend: {_kPixel10Pro: Interval(min: 10, max: 1200)},
};

// Token throughput (tok/s) of the LiteRT backend. The GPU delegate is the
// default for llm-1b and llm-1b-instruct; the CPU path (4.9-8.1 tok/s
// measured across Pixel 9/10 Pro runs) remains the automatic fallback when
// GPU compilation fails, so the interval must cover both. Tighten the upper
// bound once GPU runs have produced real numbers.
const Map<String, Map<String, Interval>> _llm = {
  _kLitertBackend: {
    _kPixel9Pro: Interval(min: 2, max: 50),
    _kPixel10Pro: Interval(min: 2, max: 50),
  },
};

// No reference throughput values for the Gemma E2B benchmarks yet, so only the
// backend is registered and the per-device map is left empty, which makes
// checkThroughput skip the value comparison.
//
// Reusing _llm's interval would be wrong. The quickRun numbers observed so far
// are 5.6 tok/s (Pixel 9 Pro) and 1.7 tok/s (Pixel 10 Pro) for llm-gemma-e2b,
// so the slower device already falls under _llm's lower bound. The instruct
// variant reports 63.6 and 405.6 tok/s for that same model, which is not
// plausible and gets *higher* as the device gets slower, so those runs are
// measuring something other than generation rate. Every one of these runs also
// reports is_result_valid: false. Pinning bounds to them would encode the
// defect rather than guard against it.
const Map<String, Map<String, Interval>> _llmGemma = {_kLitertBackend: {}};

const Map<String, Map<String, Interval>> _llmQwen = {_kLitertBackend: {}};

const benchmarkExpectedThroughput = {
  BenchmarkId.imageClassificationV2: _imageClassificationV2,
  BenchmarkId.objectDetection: _objectDetection,
  BenchmarkId.imageSegmentationV2: _imageSegmentationV2,
  BenchmarkId.naturalLanguageProcessing: _naturalLanguageProcessing,
  BenchmarkId.superResolution: _superResolution,
  BenchmarkId.stableDiffusion: _stableDiffusion,
  BenchmarkId.llm1b: _llm,
  BenchmarkId.llm1bInstruct: _llm,
  BenchmarkId.llmGemmaE2b: _llmGemma,
  BenchmarkId.llmGemmaE2bInstruct: _llmGemma,
  BenchmarkId.llmQwen08b: _llmQwen,
  BenchmarkId.llmQwen08bInstruct: _llmQwen,
  BenchmarkId.imageClassificationOfflineV2: _imageClassificationOfflineV2,
};
