import 'package:json_annotation/json_annotation.dart';

import 'package:mlperfbench/data/environment/environment_info.dart';
import 'package:mlperfbench/data/extended_result.dart';
import 'package:mlperfbench/data/string_constants.dart';

part 'result_filter.g.dart';

@JsonSerializable(fieldRename: FieldRename.snake)
class ResultFilter {
  DateTime? fromCreationDate;
  DateTime? toCreationDate;
  String? platform;
  String? deviceModel;
  String? backend;
  String? manufacturer;
  String? soc;
  String? benchmarkId;

  ResultFilter();

  bool match(ExtendedResult result) {
    if (result.results.isEmpty) {
      return false;
    }
    String? resultDeviceModel;
    String? resultManufacturer;
    String? resultSoc;
    final envInfo = result.environmentInfo;
    switch (envInfo.platform) {
      case EnvPlatform.android:
        resultDeviceModel = envInfo.value.android?.modelName;
        resultManufacturer = envInfo.value.android?.manufacturer;
        resultSoc = envInfo.value.android?.procCpuinfoSocName;
        break;
      case EnvPlatform.ios:
        resultDeviceModel = envInfo.value.ios?.modelName;
        resultManufacturer = StringValue.apple;
        resultSoc = envInfo.value.ios?.socName;
        break;
      case EnvPlatform.macos:
        resultDeviceModel = envInfo.value.macos?.cpuFullName;
        resultManufacturer = StringValue.apple;
        resultSoc = envInfo.value.macos?.cpuFullName;
        break;
      case EnvPlatform.windows:
        resultDeviceModel = envInfo.value.windows?.cpuFullName;
        resultManufacturer = StringValue.unknown;
        resultSoc = envInfo.value.windows?.cpuFullName;
        break;
    }
    resultDeviceModel = resultDeviceModel ?? StringValue.unknown;
    resultManufacturer = resultManufacturer ?? StringValue.unknown;
    resultSoc = resultSoc ?? StringValue.unknown;

    DateTime resultCreationDate = result.meta.creationDate;
    String resultPlatform = envInfo.platform.name;

    bool fromCreationDateMatched = fromCreationDate == null
        ? true
        : resultCreationDate.isAfter(fromCreationDate!);
    // toCreationDate will be at 00:00:00.000 but we want to include that day.
    const oneDay = Duration(days: 1);
    bool toCreationDateMatched = toCreationDate == null
        ? true
        : resultCreationDate.isBefore(toCreationDate!.add(oneDay));
    bool platformMatched = platform == null ? true : platform == resultPlatform;
    bool deviceModelMatched = resultDeviceModel.containsIgnoreCase(
      deviceModel ?? '',
    );
    // Results within one file may come from different backends,
    // so the filter matches if any result ran on the requested backend.
    bool backendMatched = backend == null
        ? true
        : result.results.any((e) => e.backendInfo.filename == backend);
    bool manufacturerMatched = resultManufacturer.containsIgnoreCase(
      manufacturer ?? '',
    );
    bool socMatched = resultSoc.containsIgnoreCase(soc ?? '');
    bool benchmarkIdMatched = benchmarkId == null
        ? true
        : result.results.any((e) => e.benchmarkId == benchmarkId);
    return fromCreationDateMatched &&
        toCreationDateMatched &&
        platformMatched &&
        deviceModelMatched &&
        backendMatched &&
        manufacturerMatched &&
        socMatched &&
        benchmarkIdMatched;
  }

  bool get anyFilterActive {
    return fromCreationDate != null ||
        toCreationDate != null ||
        platform != null ||
        deviceModel != null ||
        backend != null ||
        manufacturer != null ||
        soc != null ||
        benchmarkId != null;
  }

  factory ResultFilter.fromJson(Map<String, dynamic> json) =>
      _$ResultFilterFromJson(json);

  Map<String, dynamic> toJson() => _$ResultFilterToJson(this);
}

extension StringExtensions on String {
  bool containsIgnoreCase(String secondString) =>
      toLowerCase().contains(secondString.toLowerCase());
}
